@echo off
setlocal
cd /d "%~dp0"

echo Building LocalSearch_Installer.exe ...
python -m PyInstaller --clean --noconfirm installer\web_installer.spec
if errorlevel 1 exit /b 1

if exist "dist\LocalSearch_Installer.exe" (
  echo.
  echo [OK] dist\LocalSearch_Installer.exe
) else if exist "dist\web_installer\LocalSearch_Installer.exe" (
  copy /Y "dist\web_installer\LocalSearch_Installer.exe" "dist\LocalSearch_Installer.exe" >nul
  echo [OK] dist\LocalSearch_Installer.exe
) else (
  echo [!] Installer exe not found under dist\
  exit /b 1
)
endlocal
