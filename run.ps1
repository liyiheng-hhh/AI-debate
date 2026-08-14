$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$env:UV_CACHE_DIR = Join-Path $PSScriptRoot ".uv-cache"

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "[AI Debate] 未找到 uv。请先安装 uv：https://docs.astral.sh/uv/" -ForegroundColor Red
    exit 1
}

if (-not (Test-Path -LiteralPath ".env")) {
    Copy-Item -LiteralPath ".env.example" -Destination ".env"
    Write-Host "[AI Debate] 已创建 .env，请先填写两个 API Key。" -ForegroundColor Yellow
    Start-Process notepad.exe -ArgumentList ".env" -Wait
}

Write-Host "[AI Debate] 正在启动本地平台..." -ForegroundColor Cyan
uv run --no-managed-python python main.py
