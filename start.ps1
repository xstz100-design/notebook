Set-Location $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
python -m uvicorn main:app --host 0.0.0.0 --port 8000
