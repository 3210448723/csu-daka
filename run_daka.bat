@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

REM ============================================================
REM  csu-daka 常驻启动器
REM  1. 确保 Edge 以 9222 调试端口运行（未运行则拉起）
REM  2. 以 --loop 模式启动打卡脚本
REM  3. 异常退出时指数退避重启（10s -> 20s -> 40s ... 上限 1800s）
REM     避免「脚本秒崩 -> 无限重启」烧 CPU
REM ============================================================

set "EDGE=D:\software\edge\Edge\APP\msedge.exe"
set "EDGE_DATA=D:\software\edge\Edge\Data"
set "PORT=9222"

set "WAIT=10"
set "MAXWAIT=1800"

:ensure_edge
tasklist /fi "imagename eq msedge.exe" 2>nul | find /i "msedge.exe" >nul
if errorlevel 1 (
    echo [%date% %time%] Edge 未运行，正在启动...
    if not exist "%EDGE%" (
        echo [错误] 找不到 Edge：%EDGE%
        echo 请修改本文件顶部的 EDGE 路径。
        pause
        exit /b 2
    )
    start "" "%EDGE%" --remote-debugging-port=%PORT% --user-data-dir="%EDGE_DATA%"
    echo [%date% %time%] 已启动 Edge，等待 %PORT% 端口就绪...
    timeout /t 8 /nobreak >nul
) else (
    echo [%date% %time%] Edge 已在运行。
)

:loop
echo.
echo [%date% %time%] 启动打卡脚本（--loop）...
python -X utf8 "%~dp0csu_daka.py" --loop
set "RC=%errorlevel%"

if "%RC%"=="130" (
    echo [%date% %time%] 收到 Ctrl+C 中断，退出。
    goto :eof
)
if "%RC%"=="0" (
    echo [%date% %time%] 脚本正常结束。
    set "WAIT=10"
    goto :eof
)

echo [%date% %time%] 脚本异常退出（code=%RC%），%WAIT% 秒后重启...
timeout /t %WAIT% /nobreak >nul

REM 指数退避：10 -> 20 -> 40 -> 80 ... 上限 1800 秒
set /a WAIT=WAIT*2
if !WAIT! GTR %MAXWAIT% set /a WAIT=%MAXWAIT%

goto :ensure_edge
