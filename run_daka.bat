@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

REM ============================================================
REM  csu-daka launcher (thin wrapper, keep this file ASCII-only)
REM
REM  Everything machine-specific lives in .env, not here:
REM    CSU_PYTHON        python interpreter (optional)
REM    CSU_EDGE_PATH     msedge.exe (optional, auto-detected if blank)
REM    CSU_EDGE_USER_DATA  browser profile dir (optional)
REM  Edge detection / launch is done by daka/edge.py, not by this file.
REM
REM  REM lines must stay ASCII: cmd.exe loses sync on CJK bytes when
REM  the console codepage is 65001, which truncates REM lines and
REM  breaks quote pairing in the next parenthesised block.
REM ============================================================

set "PY="
if exist ".env" (
  for /f "usebackq tokens=1,* delims==" %%A in (".env") do (
    if /i "%%A"=="CSU_PYTHON" set "PY=%%B"
  )
)
if not defined PY set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"

echo.
echo [%date% %time%] launching csu_daka.py --loop ...
"%PY%" -X utf8 "%~dp0csu_daka.py" --loop
set "RC=%errorlevel%"
echo [%date% %time%] stopped (exit code %RC%).
exit /b %RC%
