@echo off
setlocal
cd /d "%~dp0"

REM Background tray agent without console window.
where pythonw >nul 2>&1
if errorlevel 1 (
  where python >nul 2>&1
  if errorlevel 1 (
    echo Python not found in PATH.
    pause
    exit /b 1
  )
  start "" python -m app.agent %*
  exit /b 0
)

start "" /D "%~dp0" pythonw -m app.agent %*
endlocal
