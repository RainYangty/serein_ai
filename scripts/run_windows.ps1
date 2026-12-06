# PowerShell launcher for Windows.
# Serein AI is an access layer: install llama.cpp separately, then point
# .env at http://127.0.0.1:8080/v1 (or set LLAMA_AUTOSTART=true and put
# llama-server.exe on PATH).
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "创建虚拟环境..."
    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -U pip setuptools wheel
    .venv\Scripts\python.exe -m pip install -e ".[server]"
}
if (-not (Test-Path ".env")) { Copy-Item ".env.example" ".env" }
Write-Host "提示: 默认 LLM_BACKEND=llama；若用外部 llama-server，请设置 LLAMA_AUTOSTART=false 和 LLM_BASE_URL"
.venv\Scripts\python.exe -m serein_ai run
