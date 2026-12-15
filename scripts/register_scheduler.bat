@echo off
REM Fallback: register LocalSearch Indexer in Task Scheduler (every 30 minutes).
REM Preferred path: run_agent.bat / LocalSearchAgent with tray + hotkey + autostart.
setlocal
set SCRIPT_DIR=%~dp0
where pythonw >nul 2>&1
if errorlevel 1 (
  echo pythonw.exe not found in PATH
  exit /b 1
)

schtasks /Create /F /TN "LocalSearchIndexer" /SC MINUTE /MO 30 ^
  /TR "pythonw.exe -m app.indexer.indexer --scan" ^
  /RL LIMITED

echo Created task LocalSearchIndexer (fallback without tray agent).
echo Preferred: run_agent.bat and enable autostart in Settings.
echo Set task "Start in" to the project root that contains app\.
endlocal
