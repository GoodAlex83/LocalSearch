@echo off
setlocal
cd /d "%~dp0"

echo Installing dependencies...
python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

echo.
echo Building shared onedir payload (LocalSearch.spec)...
python -m PyInstaller --noconfirm --clean LocalSearch.spec
if errorlevel 1 exit /b 1

if exist "dist\LocalSearch_payload" rmdir /s /q "dist\LocalSearch_payload"
move /Y "dist\LocalSearch" "dist\LocalSearch_payload" >nul
if errorlevel 1 exit /b 1

echo.
echo Building root bootstrap wrappers...
python scripts\build_bootstraps.py
if errorlevel 1 exit /b 1

echo.
echo Building Updater.exe...
python -m PyInstaller --noconfirm --clean Updater.spec
if errorlevel 1 exit /b 1

echo.
echo Assembling dist\LocalSearch (wrappers + version slot)...
python scripts\assemble_dist.py --payload dist\LocalSearch_payload --wrappers dist\bootstrap_wrappers --updater dist\Updater.exe --out dist\LocalSearch
if errorlevel 1 exit /b 1

echo.
echo Size report (payload)...
python scripts\size_report.py --dir dist\LocalSearch_payload
echo.
echo Packaging release (update.zip + manifests)...
python build_release.py --no-bump --notes "LocalSearch release" --skip-publish
if errorlevel 1 exit /b 1

echo.
echo Size report (update.zip)...
python scripts\size_report.py --dir dist\LocalSearch --zip update.zip

echo.
echo Done. Binaries:
echo   dist\LocalSearch\LocalSearch.exe
echo   dist\LocalSearch\LocalSearchAgent.exe
echo   dist\LocalSearch\LocalSearchIndexer.exe
echo   dist\LocalSearch\Updater.exe
echo   update.zip / version.json / manifest.json / manifest.sig
echo.
echo Publish:  python build_release.py --no-bump --publish
echo Installer: build_installer.bat
endlocal
