@echo off
setlocal
chcp 65001 > nul
cd /d "%~dp0"
title AI VTuber Tool v1.1 - Installer

echo ============================================================
echo   AI VTuber All-in-One Tool v1.1 - Environment Installer
echo ============================================================

set "PY_CMD="

REM 1. Prefer Python Launcher py -3.11 (avoids Win11 Microsoft Store stub)
py -3.11 --version > nul 2> nul
if not errorlevel 1 (
    set "PY_CMD=py -3.11"
    goto :PY_FOUND
)

REM 2. Try py -3.10
py -3.10 --version > nul 2> nul
if not errorlevel 1 (
    set "PY_CMD=py -3.10"
    goto :PY_FOUND
)

REM 3. Verify python in PATH actually executes and is 3.10 or 3.11 (Store stub fails this check)
python -c "import sys; raise SystemExit(0 if (sys.version_info.major==3 and sys.version_info.minor in (10,11)) else 2)" > nul 2> nul
if not errorlevel 1 (
    set "PY_CMD=python"
    goto :PY_FOUND
)

REM 4. Fallback: check if python is 3.12+ (allow with warning inside setup_helper.py)
python -c "import sys; raise SystemExit(0 if (sys.version_info.major==3 and sys.version_info.minor>=10) else 2)" > nul 2> nul
if not errorlevel 1 (
    set "PY_CMD=python"
    goto :PY_FOUND
)

echo [FAILED] Python 3.11 was not found (or only Windows Store stub exists).
powershell -NoProfile -EncodedCommand WwBDAG8AbgBzAG8AbABlAF0AOgA6AE8AdQB0AHAAdQB0AEUAbgBjAG8AZABpAG4AZwA9AFsAUwB5AHMAdABlAG0ALgBUAGUAeAB0AC4ARQBuAGMAbwBkAGkAbgBnAF0AOgA6AFUAVABGADgAOwAgAFcAcgBpAHQAZQAtAEgAbwBzAHQAIAAnAFsA5MIo010AIABQAHkAdABoAG8AbgAgADMALgAxADAAfgAzAC4AMQAxAETHIAA+zMDJIAC7uojVtcLIsuSyLgAgACgAVwBpAG4AMQAxACAATQBpAGMAcgBvAHMAbwBmAHQAIABTAHQAbwByAGUAIACkwkHRQMcgAKzAqcZg1SAAGMIgAMbFtcLIsuSyLgApACAAdNWwrDoAIABoAHQAdABwAHMAOgAvAC8AdwB3AHcALgBwAHkAdABoAG8AbgAuAG8AcgBnAC8AZABvAHcAbgBsAG8AYQBkAHMALwAgANDFHMEgAFAAeQB0AGgAbwBuACAAMwAuADEAMQAuADkAIAAkwVjOIADcwiAAQQBkAGQAIABQAHkAdABoAG8AbgAgAHQAbwAgAFAAQQBUAEgAIAC0zGzQIADE1iAAaQBuAHMAdABhAGwAbAAuAGIAYQB0ACAArMfkwonVJwA=
echo.
pause
exit /b 1

:PY_FOUND
echo [INFO] Selected Python command: %PY_CMD%
%PY_CMD% --version
%PY_CMD% runtime\setup_helper.py %*
set EXIT_CODE=%ERRORLEVEL%

echo.
if not "%EXIT_CODE%"=="0" (
    echo [FAILED] Setup did not finish cleanly. See the Korean guide and log path above.
) else (
    echo [SUCCESS] Setup complete. Double-click run.bat to start.
)
echo.
pause
exit /b %EXIT_CODE%
