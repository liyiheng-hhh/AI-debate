@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title AI Debate - Local Server

echo [AI Debate] Working directory: %CD%

rem Reuse an already running healthy instance instead of starting a second server.
curl.exe --silent --fail --max-time 2 "http://127.0.0.1:8765/api/health" 2>nul | findstr /C:"\"status\":\"ok\"" >nul
if not errorlevel 1 (
  echo [AI Debate] The platform is already running.
  echo [AI Debate] Bringing the existing server console to the front...
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\focus-existing-server.ps1"
  if errorlevel 1 (
    echo [AI Debate] Could not locate the existing console window automatically.
    echo [AI Debate] Look for the window titled "AI Debate - Local Server".
  )
  if /I not "%AI_DEBATE_OPEN_BROWSER%"=="0" (
    echo [AI Debate] Opening the existing page...
    start "" "http://127.0.0.1:8765/"
  )
  echo.
  echo [AI Debate] No second server was started. Press any key to close this launcher.
  pause >nul
  exit /b 0
)

rem A listener that is not this platform should not be hidden behind Uvicorn's bind error.
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command ^
  "$client = New-Object Net.Sockets.TcpClient; try { $client.Connect('127.0.0.1', 8765); exit 0 } catch { exit 1 } finally { $client.Dispose() }" >nul 2>nul
if not errorlevel 1 (
  echo [ERROR] Port 8765 is already used by another program.
  echo Close that program or change the port in config.toml, then try again.
  goto :failed
)

if not exist ".env" (
  if not exist ".env.example" (
    echo [ERROR] Missing .env.example. Project files may be incomplete.
    goto :failed
  )
  copy /y ".env.example" ".env" >nul
  if errorlevel 1 (
    echo [ERROR] Cannot create .env. Check directory permissions.
    goto :failed
  )
  echo [AI Debate] Created .env. Fill in both API keys, save, then close Notepad.
  start "" /wait notepad.exe ".env"
)

if not exist ".venv\Scripts\python.exe" (
  echo [AI Debate] Installing dependencies for the first run...
  where uv >nul 2>nul
  if errorlevel 1 (
    echo [ERROR] uv was not found. Install it from https://docs.astral.sh/uv/
    goto :failed
  )
  set "UV_CACHE_DIR=%CD%\.uv-cache"
  uv sync --no-managed-python
  if errorlevel 1 (
    echo [ERROR] Dependency installation failed. Check the error above.
    goto :failed
  )
)

echo [AI Debate] Starting http://127.0.0.1:8765
".venv\Scripts\python.exe" main.py
set "APP_EXIT_CODE=%ERRORLEVEL%"
if not "%APP_EXIT_CODE%"=="0" (
  echo.
  echo [ERROR] The platform exited with code %APP_EXIT_CODE%.
  goto :failed
)
exit /b 0

:failed
echo.
echo Keep the error above for diagnosis. Press any key to close.
pause >nul
exit /b 1
