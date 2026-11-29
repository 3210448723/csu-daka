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

set "WAIT=10"
set "MAXWAIT=1800"

:loop
echo.
echo [%date% %time%] launching csu_daka.py --loop ...
"%PY%" -X utf8 "%~dp0csu_daka.py" --loop
set "RC=%errorlevel%"

if "%RC%"=="130" goto :done
if "%RC%"=="0" goto :done

echo [%date% %time%] script exited with code %RC%, restarting in %WAIT%s ...
REM sleep without depending on a console: timeout.exe dies on redirected stdin
set /a SLPN=WAIT+1
ping -n !SLPN! 127.0.0.1 >nul

REM exponential backoff: 10 -> 20 -> 40 -> ... capped at MAXWAIT
set /a WAIT=WAIT*2
if !WAIT! GTR %MAXWAIT% set /a WAIT=%MAXWAIT%
goto :loop

:done
echo [%date% %time%] stopped (last exit code %RC%).
