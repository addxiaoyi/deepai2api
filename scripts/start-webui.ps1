# 一键启动 Open WebUI（已接到本仓库网关）
#
#   pwsh -File scripts\start-webui.ps1
#   pwsh -File scripts\start-webui.ps1 -Port 3001 -GatewayToken mytoken
#
# 启动后：
#   界面   http://127.0.0.1:<Port>
#   网关   http://127.0.0.1:8787/pools
#
# 前置：vendor/open-webui/.venv 里已装依赖；没有就先跑
#   vendor\open-webui\.venv\Scripts\python.exe -m pip install -r vendor\open-webui\backend\requirements-slim.txt

param(
    [int]$Port = 3000,
    [string]$GatewayUrl = "http://127.0.0.1:8787",
    [string]$GatewayToken = "localtest",
    [string]$DataDir = ""
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$venv = Join-Path $root "vendor\open-webui\.venv\Scripts\python.exe"
$backend = Join-Path $root "vendor\open-webui\backend"

if (-not (Test-Path $venv)) {
    Write-Error "找不到 venv：$venv（先按 README 装依赖）"
}
if (-not (Test-Path $backend)) {
    Write-Error "找不到 backend：$backend"
}
if (-not $DataDir) {
    $DataDir = Join-Path $root "out\webui-data"
}
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

# 这些变量缺一不可，尤其 DEEPAI_GATEWAY_TOKEN：
# 少了它，/api/v1/deepai/lines 会回 400「还没配置网关管理口令」，
# 前端号池面板就拿不到线列表（表现为空白）。
$env:PYTHONIOENCODING = "utf-8"
$env:WEBUI_SECRET_KEY = "dcg-local-dev"
$env:DATA_DIR = $DataDir
$env:VECTOR_DB = "chroma"           # 装的是 chromadb；置空会报 Unsupported vector type
$env:OPENAI_API_BASE_URL = "$GatewayUrl/v1"
$env:OPENAI_API_KEY = $GatewayToken
$env:DEEPAI_GATEWAY_URL = $GatewayUrl
$env:DEEPAI_GATEWAY_TOKEN = $GatewayToken
$env:PYTHONPATH = $backend

Write-Host "网关    $GatewayUrl/pools" -ForegroundColor Cyan
Write-Host "界面    http://127.0.0.1:$Port" -ForegroundColor Cyan
Write-Host "数据    $DataDir" -ForegroundColor DarkGray
Write-Host ""

Push-Location $backend
try {
    & $venv -m uvicorn open_webui.main:app --host 127.0.0.1 --port $Port
}
finally {
    Pop-Location
}
