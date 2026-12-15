@echo off
setlocal
cd /d "%~dp0"

echo Installing dependencies...
python -m pip install -r requirements.txt
if errorlevel 1 exit /b 1

echo Building LocalSearch.exe ...
python -m PyInstaller --noconfirm --clean --windowed --name LocalSearch ^
  --icon=assets\app.ico ^
  --add-data "assets\app.ico;assets" ^
  --add-data "assets\app.png;assets" ^
  --hidden-import=app.indexer.office_parser ^
  --hidden-import=app.indexer.pdf_parser ^
  --hidden-import=app.indexer.text_parser ^
  --hidden-import=pypdf ^
  --collect-all PySide6 ^
  app\main.py
if errorlevel 1 exit /b 1

echo Building LocalSearchIndexer.exe ...
python -m PyInstaller --noconfirm --clean --console --name LocalSearchIndexer ^
  --icon=assets\app.ico ^
  --hidden-import=app.indexer.office_parser ^
  --hidden-import=app.indexer.pdf_parser ^
  --hidden-import=app.indexer.text_parser ^
  --hidden-import=pypdf ^
  app\indexer\indexer.py
if errorlevel 1 exit /b 1

echo Building LocalSearchAgent.exe ...
python -m PyInstaller --noconfirm --clean --windowed --name LocalSearchAgent ^
  --icon=assets\app.ico ^
  --add-data "assets\app.ico;assets" ^
  --add-data "assets\app.png;assets" ^
  --hidden-import=app.indexer.office_parser ^
  --hidden-import=watchdog ^
  --hidden-import=watchdog.observers ^
  --hidden-import=watchdog.events ^
  --collect-all PySide6 ^
  app\agent\agent.py
if errorlevel 1 exit /b 1

echo.
echo Assembling dist\LocalSearch\ bundle ...
copy /Y "dist\LocalSearchIndexer\LocalSearchIndexer.exe" "dist\LocalSearch\LocalSearchIndexer.exe" >nul
copy /Y "dist\LocalSearchAgent\LocalSearchAgent.exe" "dist\LocalSearch\LocalSearchAgent.exe" >nul

echo.
echo Packaging release (update.zip + version.json)...
python build_release.py --notes "LocalSearch release" --skip-publish
if errorlevel 1 exit /b 1

echo.
echo Done. Binaries:
echo   dist\LocalSearch\LocalSearch.exe
echo   dist\LocalSearch\LocalSearchIndexer.exe
echo   dist\LocalSearch\LocalSearchAgent.exe
echo   update.zip / version.json
echo.
echo Publish to R2:  python build_release.py --no-bump --publish
echo Installer:      build_installer.bat
echo Run GUI:        run_exe.bat
echo Run agent:      run_agent.bat
endlocal
