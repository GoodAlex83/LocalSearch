@echo off
setlocal
cd /d "%~dp0"

if not exist "%~dp0dist\LocalSearch\LocalSearch.exe" (
  echo LocalSearch.exe not found. Run build.bat first.
  pause
  exit /b 1
)

REM Prefer indexer next to GUI; fall back to sibling PyInstaller folder
if not exist "%~dp0dist\LocalSearch\LocalSearchIndexer.exe" (
  if exist "%~dp0dist\LocalSearchIndexer\LocalSearchIndexer.exe" (
    copy /Y "%~dp0dist\LocalSearchIndexer\LocalSearchIndexer.exe" "%~dp0dist\LocalSearch\LocalSearchIndexer.exe" >nul
  )
)

start "" "%~dp0dist\LocalSearch\LocalSearch.exe"
endlocal
