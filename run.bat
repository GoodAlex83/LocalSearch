@echo off
setlocal
cd /d "%~dp0"

REM Launch GUI without a console window (pythonw).
where pythonw >nul 2>&1
if errorlevel 1 (
  where python >nul 2>&1
  if errorlevel 1 (
    echo Python not found in PATH.
    echo Install Python 3.12+ or use run_exe.bat after build.bat
    pause
    exit /b 1
  )
  start "" python -m app.main %*
  exit /b 0
)

start "" /D "%~dp0" pythonw -m app.main %*
endlocal
