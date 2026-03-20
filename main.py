import json
import uuid
import hashlib
import secrets
import shutil
import re as _re
import httpx
from datetime import datetime, timedelta
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Depends, UploadFile, File, Request
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from jose import jwt, JWTError
from pydantic import BaseModel

# ─── 配置 ───
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = BASE_DIR / "uploads"
TRASH_DIR = BASE_DIR / "trash"
REIMBURSE_DIR = BASE_DIR / "reimburse"
REIMBURSE_OUT = BASE_DIR / "reimburse_output"
CONFIG_FILE = BASE_DIR / "config.json"

SECRET_KEY = None
ALGORITHM = "HS256"
TOKEN_EXPIRE_HOURS = 168
DEFAULT_CODE = "030405"

# Moonshot AI
MOONSHOT_API_KEY = "sk-s151zjExcU3qkzcCR91nq6Hitv4r01jLCzbCpeHMlI3AjBSF"
MOONSHOT_API_URL = "https://api.moonshot.cn/v1/chat/completions"


def load_config() -> dict:
    global SECRET_KEY
    cfg = {}
    if CONFIG_FILE.exists():
        cfg = json.loads(CONFIG_FILE.read_text("utf-8"))
    SECRET_KEY = cfg.get("secret_key")
    if not SECRET_KEY:
        SECRET_KEY = secrets.token_hex(32)
        cfg["secret_key"] = SECRET_KEY
    # 自动初始化默认认证码
    if not cfg.get("access_code"):
        cfg["access_code"] = hash_code(DEFAULT_CODE)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    return cfg


def save_config(cfg: dict):
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")


def hash_code(code: str) -> str:
    salt = secrets.token_hex(16)
    h = hashlib.sha256((salt + code).encode()).hexdigest()
    return f"{salt}:{h}"


def verify_code(code: str, stored: str) -> bool:
    salt, h = stored.split(":")
    return hashlib.sha256((salt + code).encode()).hexdigest() == h


def create_token(ip: str) -> str:
    expire = datetime.utcnow() + timedelta(hours=TOKEN_EXPIRE_HOURS)
    return jwt.encode({"sub": "user", "ip": ip, "exp": expire}, SECRET_KEY, algorithm=ALGORITHM)


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip.strip()
    return request.client.host if request.client else "unknown"


# ─── 日志系统 ───
def get_log_file() -> Path:
    return DATA_DIR / "operation_log.json"


def load_logs() -> list:
    f = get_log_file()
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    return []


def save_logs(logs: list):
    get_log_file().write_text(json.dumps(logs, ensure_ascii=False, indent=2), "utf-8")


def add_log(ip: str, action: str, detail: str = "", target_id: str = "", snapshot: dict | None = None):
    logs = load_logs()
    entry = {
        "id": uuid.uuid4().hex[:12],
        "time": datetime.now().isoformat(),
        "ip": ip,
        "action": action,
        "detail": detail,
        "target_id": target_id,
    }
    if snapshot:
        entry["snapshot"] = snapshot
    logs.append(entry)
    # 保留最近 500 条
    if len(logs) > 500:
        logs = logs[-500:]
    save_logs(logs)


# ─── 笔记数据 ───
def get_notes_file() -> Path:
    return DATA_DIR / "notes.json"


def load_notes() -> list:
    f = get_notes_file()
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    return []


def save_notes(notes: list):
    get_notes_file().write_text(json.dumps(notes, ensure_ascii=False, indent=2), "utf-8")


# ─── 回收站 ───
def get_trash_notes_file() -> Path:
    return TRASH_DIR / "notes.json"


def load_trash_notes() -> list:
    f = get_trash_notes_file()
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    return []


def save_trash_notes(items: list):
    get_trash_notes_file().write_text(json.dumps(items, ensure_ascii=False, indent=2), "utf-8")


def get_trash_files_meta() -> Path:
    return TRASH_DIR / "files.json"


def load_trash_files() -> list:
    f = get_trash_files_meta()
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    return []


def save_trash_files(items: list):
    get_trash_files_meta().write_text(json.dumps(items, ensure_ascii=False, indent=2), "utf-8")


# ─── 文件数据 ───
def get_upload_dir() -> Path:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return UPLOAD_DIR


def get_meta_file() -> Path:
    return UPLOAD_DIR / "_meta.json"


def load_file_meta() -> list:
    f = get_meta_file()
    if f.exists():
        return json.loads(f.read_text("utf-8"))
    return []


def save_file_meta(files: list):
    get_meta_file().write_text(json.dumps(files, ensure_ascii=False, indent=2), "utf-8")


# ─── 应用 ───
@asynccontextmanager
async def lifespan(app: FastAPI):
    DATA_DIR.mkdir(exist_ok=True)
    UPLOAD_DIR.mkdir(exist_ok=True)
    TRASH_DIR.mkdir(exist_ok=True)
    (TRASH_DIR / "files").mkdir(exist_ok=True)
    REIMBURSE_DIR.mkdir(exist_ok=True)
    REIMBURSE_OUT.mkdir(exist_ok=True)
    load_config()
    yield

app = FastAPI(title="电子记事本", lifespan=lifespan)

security = HTTPBearer(auto_error=False)


async def require_auth(credentials: HTTPAuthorizationCredentials = Depends(security)):
    if not credentials:
        raise HTTPException(status_code=401, detail="请先输入认证码")
    try:
        payload = jwt.decode(credentials.credentials, SECRET_KEY, algorithms=[ALGORITHM])
        if payload.get("sub") not in ("owner", "user"):
            raise HTTPException(status_code=401, detail="无效凭证")
        return payload
    except JWTError:
        raise HTTPException(status_code=401, detail="认证已过期，请重新输入认证码")


def get_ip_from_token(payload: dict) -> str:
    return payload.get("ip", "unknown")


# ─── 数据模型 ───
class CodeForm(BaseModel):
    code: str


class NoteCreate(BaseModel):
    title: str = ""
    content: str = ""


class NoteUpdate(BaseModel):
    title: str | None = None
    content: str | None = None





# ─── 认证接口 ───
@app.get("/api/status")
async def auth_status():
    cfg = load_config()
    return {"initialized": bool(cfg.get("access_code"))}


@app.post("/api/verify")
async def verify(form: CodeForm, request: Request):
    cfg = load_config()
    stored = cfg.get("access_code")
    if not stored:
        raise HTTPException(400, "系统未初始化")
    if not verify_code(form.code.strip(), stored):
        raise HTTPException(401, "认证码错误")
    ip = get_client_ip(request)
    add_log(ip, "登录", "用户通过认证码登录")
    return {"token": create_token(ip), "ip": ip}


# ─── 笔记接口 ───
@app.get("/api/notes")
async def api_list_notes(payload: dict = Depends(require_auth)):
    notes = load_notes()
    notes.sort(key=lambda n: n.get("updated", ""), reverse=True)
    return notes


@app.post("/api/notes")
async def api_create_note(note: NoteCreate, request: Request, payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    notes = load_notes()
    now = datetime.now().isoformat()
    new_note = {
        "id": uuid.uuid4().hex[:12],
        "title": note.title or "无标题",
        "content": note.content,
        "created": now,
        "updated": now,
    }
    notes.append(new_note)
    save_notes(notes)
    add_log(ip, "新建笔记", f"《{new_note['title']}》", new_note["id"])
    return new_note


@app.put("/api/notes/{note_id}")
async def api_update_note(note_id: str, note: NoteUpdate, request: Request, payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    notes = load_notes()
    for n in notes:
        if n["id"] == note_id:
            # 保存修改前快照
            old_snapshot = {"title": n["title"], "content": n["content"]}
            if note.title is not None:
                n["title"] = note.title
            if note.content is not None:
                n["content"] = note.content
            n["updated"] = datetime.now().isoformat()
            save_notes(notes)
            add_log(ip, "编辑笔记", f"《{n['title']}》", note_id, snapshot=old_snapshot)
            return n
    raise HTTPException(404, "笔记不存在")


@app.delete("/api/notes/{note_id}")
async def api_delete_note(note_id: str, request: Request, payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    notes = load_notes()
    deleted = None
    remaining = []
    for n in notes:
        if n["id"] == note_id:
            deleted = n
        else:
            remaining.append(n)
    if deleted:
        # 移入回收站
        trash = load_trash_notes()
        deleted["deleted_at"] = datetime.now().isoformat()
        deleted["deleted_by"] = ip
        trash.append(deleted)
        save_trash_notes(trash)
        save_notes(remaining)
        add_log(ip, "删除笔记", f"《{deleted['title']}》", note_id, snapshot=deleted)
    return {"ok": True}


# ─── 文件接口 ───
ALLOWED_EXTENSIONS = {
    ".txt", ".md", ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg",
    ".zip", ".rar", ".7z", ".csv", ".json",
}
MAX_FILE_SIZE = 20 * 1024 * 1024


@app.get("/api/files")
async def api_list_files(payload: dict = Depends(require_auth)):
    d = get_upload_dir()
    files = load_file_meta()
    files = [f for f in files if (d / f["stored_name"]).exists()]
    return files


@app.post("/api/files")
async def api_upload_file(request: Request, file: UploadFile = File(...), payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    if not file.filename:
        raise HTTPException(400, "文件名为空")

    ext = Path(file.filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"不支持的文件类型: {ext}")

    content = await file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(400, "文件不能超过20MB")

    d = get_upload_dir()
    stored_name = f"{uuid.uuid4().hex[:10]}{ext}"
    (d / stored_name).write_bytes(content)

    files = load_file_meta()
    file_info = {
        "id": uuid.uuid4().hex[:12],
        "original_name": file.filename,
        "stored_name": stored_name,
        "size": len(content),
        "uploaded": datetime.now().isoformat(),
    }
    files.append(file_info)
    save_file_meta(files)
    add_log(ip, "上传文件", f"{file.filename}（{len(content)} 字节）", file_info["id"])
    return file_info


@app.get("/api/files/{file_id}/download")
async def api_download_file(file_id: str, request: Request, payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    d = get_upload_dir()
    files = load_file_meta()
    for f in files:
        if f["id"] == file_id:
            filepath = d / f["stored_name"]
            if not filepath.exists():
                raise HTTPException(404, "文件不存在")
            add_log(ip, "下载文件", f"{f['original_name']}", file_id)
            return FileResponse(filepath, filename=f["original_name"])
    raise HTTPException(404, "文件不存在")


@app.delete("/api/files/{file_id}")
async def api_delete_file(file_id: str, request: Request, payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    d = get_upload_dir()
    files = load_file_meta()
    new_files = []
    for f in files:
        if f["id"] == file_id:
            fp = d / f["stored_name"]
            # 移入回收站而不是删除
            trash_path = TRASH_DIR / "files" / f["stored_name"]
            if fp.exists():
                shutil.move(str(fp), str(trash_path))
            trash = load_trash_files()
            f["deleted_at"] = datetime.now().isoformat()
            f["deleted_by"] = ip
            trash.append(f)
            save_trash_files(trash)
            add_log(ip, "删除文件", f"{f['original_name']}", file_id)
        else:
            new_files.append(f)
    save_file_meta(new_files)
    return {"ok": True}


# ─── 日志接口 ───
@app.get("/api/logs")
async def api_get_logs(payload: dict = Depends(require_auth)):
    logs = load_logs()
    logs.reverse()  # 最新在前
    return logs


# ─── 回收站接口（管理员验证） ───
@app.get("/api/trash")
async def api_get_trash(payload: dict = Depends(require_auth)):
    return {
        "notes": load_trash_notes(),
        "files": load_trash_files(),
    }


class RestoreForm(BaseModel):
    code: str
    item_type: str  # "note" / "file"
    item_id: str


@app.post("/api/restore")
async def api_restore(form: RestoreForm, request: Request, payload: dict = Depends(require_auth)):
    """恢复删除的内容，需要重新验证认证码"""
    cfg = load_config()
    if not verify_code(form.code.strip(), cfg["access_code"]):
        raise HTTPException(401, "认证码错误，无法恢复")

    ip = get_client_ip(request)

    if form.item_type == "note":
        trash = load_trash_notes()
        target = None
        remaining = []
        for item in trash:
            if item["id"] == form.item_id:
                target = item
            else:
                remaining.append(item)
        if not target:
            raise HTTPException(404, "回收站中未找到该笔记")
        # 清理回收站字段
        target.pop("deleted_at", None)
        target.pop("deleted_by", None)
        notes = load_notes()
        notes.append(target)
        save_notes(notes)
        save_trash_notes(remaining)
        add_log(ip, "恢复笔记", f"《{target['title']}》", form.item_id)
        return {"ok": True}

    elif form.item_type == "file":
        trash = load_trash_files()
        target = None
        remaining = []
        for item in trash:
            if item["id"] == form.item_id:
                target = item
            else:
                remaining.append(item)
        if not target:
            raise HTTPException(404, "回收站中未找到该文件")
        # 移回上传目录
        trash_path = TRASH_DIR / "files" / target["stored_name"]
        restore_path = UPLOAD_DIR / target["stored_name"]
        if trash_path.exists():
            shutil.move(str(trash_path), str(restore_path))
        target.pop("deleted_at", None)
        target.pop("deleted_by", None)
        files = load_file_meta()
        files.append(target)
        save_file_meta(files)
        save_trash_files(remaining)
        add_log(ip, "恢复文件", f"{target['original_name']}", form.item_id)
        return {"ok": True}

    raise HTTPException(400, "无效类型")


# ─── 报销拼版 ───
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
REIMBURSE_META = REIMBURSE_DIR / "_meta.json"


def load_reimburse_meta() -> list:
    if REIMBURSE_META.exists():
        return json.loads(REIMBURSE_META.read_text("utf-8"))
    return []


def save_reimburse_meta(items: list):
    REIMBURSE_DIR.mkdir(parents=True, exist_ok=True)
    REIMBURSE_META.write_text(json.dumps(items, ensure_ascii=False, indent=2), "utf-8")


@app.post("/api/reimburse/upload")
async def reimburse_upload(request: Request, file: UploadFile = File(...), payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    if not file.filename:
        raise HTTPException(400, "文件名为空")
    ext = Path(file.filename).suffix.lower()
    if ext not in IMAGE_EXTENSIONS:
        raise HTTPException(400, f"仅支持图片格式")
    content = await file.read()
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(400, "图片不能超过20MB")
    REIMBURSE_DIR.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid.uuid4().hex[:10]}{ext}"
    (REIMBURSE_DIR / stored_name).write_bytes(content)
    # EXIF 自动旋转
    try:
        from PIL import Image, ImageOps
        img = Image.open(REIMBURSE_DIR / stored_name)
        img = ImageOps.exif_transpose(img)
        img.save(REIMBURSE_DIR / stored_name, quality=95)
        w, h = img.size
        img.close()
    except Exception:
        w, h = 0, 0
    items = load_reimburse_meta()
    info = {
        "id": uuid.uuid4().hex[:12],
        "original_name": file.filename,
        "stored_name": stored_name,
        "size": len(content),
        "width": w,
        "height": h,
        "uploaded": datetime.now().isoformat(),
    }
    items.append(info)
    save_reimburse_meta(items)
    add_log(ip, "上传报销图片", f"{file.filename}", info["id"])
    return info


@app.get("/api/reimburse/images")
async def reimburse_list(payload: dict = Depends(require_auth)):
    return load_reimburse_meta()


@app.get("/api/reimburse/images/{image_id}/view")
async def reimburse_view(image_id: str, payload: dict = Depends(require_auth)):
    items = load_reimburse_meta()
    for item in items:
        if item["id"] == image_id:
            fp = REIMBURSE_DIR / item["stored_name"]
            if fp.exists():
                return FileResponse(fp)
    raise HTTPException(404, "图片不存在")


@app.delete("/api/reimburse/images/{image_id}")
async def reimburse_delete(image_id: str, request: Request, payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    items = load_reimburse_meta()
    new_items = []
    for item in items:
        if item["id"] == image_id:
            fp = REIMBURSE_DIR / item["stored_name"]
            if fp.exists():
                fp.unlink()
            add_log(ip, "删除报销图片", f"{item['original_name']}", image_id)
        else:
            new_items.append(item)
    save_reimburse_meta(new_items)
    return {"ok": True}


@app.post("/api/reimburse/clear")
async def reimburse_clear(request: Request, payload: dict = Depends(require_auth)):
    ip = get_client_ip(request)
    items = load_reimburse_meta()
    for item in items:
        fp = REIMBURSE_DIR / item["stored_name"]
        if fp.exists():
            fp.unlink()
    save_reimburse_meta([])
    add_log(ip, "清空报销图片", f"共 {len(items)} 张")
    return {"ok": True}


def _read_image_ratios(image_paths):
    """读取图片宽高比"""
    from PIL import Image
    ratios, valid_paths = [], []
    for p in image_paths:
        try:
            with Image.open(p) as img:
                w, h = img.size
            ratios.append(w / h if w > 0 and h > 0 else 1.0)
        except Exception:
            ratios.append(1.0)
        valid_paths.append(p)
    return ratios, valid_paths


def _algo_pack_rows(ratios, page_w, gap, max_h, min_edge):
    """贪心行填充算法"""
    rows, i, n = [], 0, len(ratios)
    while i < n:
        best_row = None
        for j in range(i + 1, n + 1):
            row_ratios = ratios[i:j]
            total_gap = gap * (len(row_ratios) - 1)
            sum_r = sum(row_ratios)
            if sum_r <= 0:
                continue
            h = (page_w - total_gap) / sum_r
            if h > max_h:
                continue
            all_ok = all(min(h * r, h) >= min_edge for r in row_ratios)
            if all_ok:
                best_row = (i, j, h)
            else:
                if best_row is not None:
                    break
                if j == i + 1:
                    best_row = (i, i + 1, min(max_h, page_w / max(row_ratios[0], 0.1)))
                    break
        if best_row is None:
            best_row = (i, i + 1, min(max_h, page_w / max(ratios[i], 0.1)))
        rows.append(best_row)
        i = best_row[1]
    return rows


async def _ai_pack_rows(ratios, page_w, page_h, gap, max_h, min_edge):
    """调用 Moonshot AI 优化排版方案"""
    n = len(ratios)
    ratio_strs = [f"图{i}: ratio={ratios[i]:.3f}" for i in range(n)]
    prompt = (
        f"你是图片排版专家。将{n}张图片排列到A4纸上（可用宽{page_w}cm，高{page_h}cm，间距{gap}cm）。\n\n"
        f"图片宽高比：\n" + "\n".join(ratio_strs) + "\n\n"
        f"规则：\n"
        f"1. 分成若干行，每行图片缩放到同一高度，总宽度不超过{page_w}cm\n"
        f"2. 每张图短边≥{min_edge}cm，行高≤{max_h}cm\n"
        f"3. 相似比例的图放同一行，用最少页数，图尽量大\n"
        f"4. 行高计算公式：h = (页宽 - 间距总数) / sum(该行所有图的宽高比)\n\n"
        f"严格返回JSON：\n"
        f'{{"rows": [{{"indices": [0,1], "row_height": 6.5}}, ...]}}\n'
        f"indices是图片编号0~{n-1}，每张只出现一次，row_height是cm。只返回JSON。"
    )
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                MOONSHOT_API_URL,
                headers={"Authorization": f"Bearer {MOONSHOT_API_KEY}", "Content-Type": "application/json"},
                json={"model": "moonshot-v1-8k", "messages": [{"role": "user", "content": prompt}], "temperature": 0.1},
            )
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            m = _re.search(r'\{[\s\S]*\}', content)
            if not m:
                return None
            plan = json.loads(m.group())
            ai_rows = plan.get("rows", [])
            if not ai_rows:
                return None
            used = set()
            packed = []
            for row in ai_rows:
                indices = row.get("indices", [])
                rh = max(2.0, min(float(row.get("row_height", 5.0)), max_h))
                if not indices:
                    continue
                for idx in indices:
                    if not isinstance(idx, int) or idx < 0 or idx >= n or idx in used:
                        return None
                    used.add(idx)
                packed.append((indices, rh))
            return packed if len(used) == n else None
    except Exception:
        return None


@app.post("/api/reimburse/generate")
async def reimburse_generate(request: Request, payload: dict = Depends(require_auth)):
    """智能排版：支持算法模式和AI模式"""
    ip = get_client_ip(request)
    items = load_reimburse_meta()
    if not items:
        raise HTTPException(400, "没有图片可以生成")
    image_paths = []
    for item in items:
        fp = REIMBURSE_DIR / item["stored_name"]
        if fp.exists():
            image_paths.append(fp)
    if not image_paths:
        raise HTTPException(400, "没有有效图片")

    from docx import Document as DocxDocument
    from docx.shared import Cm, Mm, Pt
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    # A4 安全打印区域：7mm 边距 → 可用 196mm x 283mm
    PAGE_W, PAGE_H, GAP = 19.6, 28.3, 0.15
    MAX_ROW_H, MIN_SHORT_EDGE = 8.0, 4.0

    ratios, valid_paths = _read_image_ratios(image_paths)

    # 优先 AI 排版，失败则自动回退算法
    ai_used = False
    ai_plan = await _ai_pack_rows(ratios, PAGE_W, PAGE_H, GAP, MAX_ROW_H, MIN_SHORT_EDGE)
    if ai_plan:
        ai_used = True
        packed_rows = []
        new_paths, new_ratios = [], []
        offset = 0
        for indices, rh in ai_plan:
            start = offset
            for idx in indices:
                new_paths.append(valid_paths[idx])
                new_ratios.append(ratios[idx])
                offset += 1
            packed_rows.append((start, offset, rh))
        valid_paths, ratios = new_paths, new_ratios

    if not ai_used:
        sorted_idx = sorted(range(len(ratios)), key=lambda k: ratios[k])
        ratios = [ratios[k] for k in sorted_idx]
        valid_paths = [valid_paths[k] for k in sorted_idx]
        packed_rows = _algo_pack_rows(ratios, PAGE_W, GAP, MAX_ROW_H, MIN_SHORT_EDGE)

    # 分页
    pages, cur_page, cur_h = [], [], 0.0
    for (ri, rj, row_h) in packed_rows:
        needed = row_h + (GAP if cur_page else 0)
        if cur_page and cur_h + needed > PAGE_H:
            pages.append(cur_page)
            cur_page, cur_h = [], 0.0
        cur_page.append((ri, rj, row_h))
        cur_h += row_h + (GAP if len(cur_page) > 1 else 0)
    if cur_page:
        pages.append(cur_page)

    # 生成 Word
    doc = DocxDocument()
    section = doc.sections[0]
    section.page_width = Mm(210)
    section.page_height = Mm(297)
    section.top_margin = Mm(7)
    section.bottom_margin = Mm(7)
    section.left_margin = Mm(7)
    section.right_margin = Mm(7)

    def set_no_spacing(paragraph):
        pPr = paragraph._p.get_or_add_pPr()
        spacing = OxmlElement('w:spacing')
        spacing.set(qn('w:before'), '0')
        spacing.set(qn('w:after'), '0')
        spacing.set(qn('w:line'), '240')
        spacing.set(qn('w:lineRule'), 'auto')
        pPr.append(spacing)

    for page_idx, page_rows in enumerate(pages):
        for row_idx, (ri, rj, row_h) in enumerate(page_rows):
            row_imgs = valid_paths[ri:rj]
            row_ratios = ratios[ri:rj]
            num = len(row_imgs)

            # 创建单行表格
            table = doc.add_table(rows=1, cols=num)
            table.autofit = False
            tbl = table._tbl
            tblPr = tbl.tblPr
            if tblPr is None:
                tblPr = OxmlElement('w:tblPr')
                tbl.insert(0, tblPr)

            # 无边框
            borders = OxmlElement('w:tblBorders')
            for b in ['top', 'left', 'bottom', 'right', 'insideH', 'insideV']:
                el = OxmlElement(f'w:{b}')
                el.set(qn('w:val'), 'none')
                el.set(qn('w:sz'), '0')
                el.set(qn('w:space'), '0')
                borders.append(el)
            tblPr.append(borders)

            # 零内边距
            cellMar = OxmlElement('w:tblCellMar')
            gap_twips = str(int(GAP * 0.5 * 567))  # 间距的一半作为 cell margin
            for side in ['top', 'bottom']:
                m = OxmlElement(f'w:{side}')
                m.set(qn('w:w'), '0')
                m.set(qn('w:type'), 'dxa')
                cellMar.append(m)
            for side in ['left', 'right']:
                m = OxmlElement(f'w:{side}')
                m.set(qn('w:w'), gap_twips)
                m.set(qn('w:type'), 'dxa')
                cellMar.append(m)
            tblPr.append(cellMar)

            # 行高
            tr = table.rows[0]._tr
            trPr = tr.get_or_add_trPr()
            trHeight = OxmlElement('w:trHeight')
            trHeight.set(qn('w:val'), str(int(row_h * 567)))
            trHeight.set(qn('w:hRule'), 'exact')
            trPr.append(trHeight)

            for idx, (img_path, r) in enumerate(zip(row_imgs, row_ratios)):
                cell = table.rows[0].cells[idx]
                img_w = row_h * r
                cell.width = Cm(img_w)

                # 设置列宽
                tc = cell._tc
                tcPr = tc.get_or_add_tcPr()
                tcW = OxmlElement('w:tcW')
                tcW.set(qn('w:w'), str(int(img_w * 567)))
                tcW.set(qn('w:type'), 'dxa')
                tcPr.append(tcW)

                vAlign = OxmlElement('w:vAlign')
                vAlign.set(qn('w:val'), 'center')
                tcPr.append(vAlign)

                paragraph = cell.paragraphs[0]
                paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
                set_no_spacing(paragraph)

                run = paragraph.add_run()
                run.add_picture(str(img_path), width=Cm(img_w), height=Cm(row_h))

        if page_idx < len(pages) - 1:
            doc.add_page_break()

    REIMBURSE_OUT.mkdir(parents=True, exist_ok=True)
    out_path = REIMBURSE_OUT / "报销凭证.docx"
    doc.save(str(out_path))
    add_log(ip, "生成报销文档", f"{len(valid_paths)} 张图片, {len(pages)} 页, {'AI' if ai_used else '算法'}排版")
    return {
        "ok": True,
        "images": len(valid_paths),
        "pages": len(pages),
        "mode": "ai" if ai_used else "algo",
    }


@app.get("/api/reimburse/download")
async def reimburse_download(payload: dict = Depends(require_auth)):
    out_path = REIMBURSE_OUT / "报销凭证.docx"
    if not out_path.exists():
        raise HTTPException(404, "文档未生成")
    return FileResponse(
        str(out_path),
        filename="报销凭证.docx",
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )


# ─── 前端页面 ───
@app.get("/", response_class=HTMLResponse)
async def index():
    html_file = BASE_DIR / "templates" / "index.html"
    return HTMLResponse(html_file.read_text("utf-8"))
