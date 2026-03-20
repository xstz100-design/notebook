# 电子记事本 (Notepad Server)

基于 FastAPI + Vue 3 的在线记事本应用，支持笔记管理、文件上传和报销票据智能排版。

## 功能

- **笔记管理** — 创建、编辑、删除笔记，支持多用户（IP 区分）
- **文件管理** — 上传、下载、删除文件
- **报销排版** — 上传票据图片，AI 智能排版生成 A4 Word 文档，方便打印

## 技术栈

- **后端**: FastAPI, Uvicorn
- **前端**: Vue 3 (CDN)
- **AI**: Moonshot (Kimi) API 智能排版
- **文档生成**: python-docx + Pillow

## 快速开始

```bash
# 安装依赖
pip install -r requirements.txt
pip install httpx

# 启动服务
uvicorn main:app --host 0.0.0.0 --port 8000
```

访问 `http://localhost:8000`，输入访问码即可使用。

## 项目结构

```
main.py              # FastAPI 后端
templates/index.html # Vue 3 前端页面
requirements.txt     # Python 依赖
```

## 部署

支持 systemd 服务部署到 Linux 服务器，详见 `start.bat` / `start.ps1` 本地启动脚本。
