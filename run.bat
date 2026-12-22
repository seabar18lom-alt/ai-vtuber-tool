@echo off
setlocal
chcp 65001 > nul
cd /d "%~dp0"
title AI VTuber Tool v1.1 - Runtime

if not exist ".venv\Scripts\python.exe" (
    echo [FAILED] Virtual environment (.venv) was not found.
    powershell -NoProfile -EncodedCommand WwBDAG8AbgBzAG8AbABlAF0AOgA6AE8AdQB0AHAAdQB0AEUAbgBjAG8AZABpAG4AZwA9AFsAUwB5AHMAdABlAG0ALgBUAGUAeAB0AC4ARQBuAGMAbwBkAGkAbgBnAF0AOgA6AFUAVABGADgAOwAgAFcAcgBpAHQAZQAtAEgAbwBzAHQAIAAnAFsA5MIo010AIAAArMHAWNa9rCgALgB2AGUAbgB2ACkAdMcgAMbFtcLIsuSyLgAgAHTVsKw6ACAAPLoAyCAAaQBuAHMAdABhAGwAbAAuAGIAYQB0AETHIABUsxS+dNCtuXTVIAAkwVjOfLkgAETGzLhY1TjBlMYuACcA
    echo.
    pause
    exit /b 1
)

set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
".venv\Scripts\python.exe" runtime\run_helper.py %*
set EXIT_CODE=%ERRORLEVEL%

echo.
if not "%EXIT_CODE%"=="0" (
    echo [STOPPED] Runtime exited with code %EXIT_CODE%. Check the message and log file above.
)
echo.
pause
exit /b %EXIT_CODE%
