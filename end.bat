@echo off
chcp 65001 >nul
title 关闭 NutriPulse 服务端
set "FOUND="
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8787" ^| findstr "LISTENING"') do (
    echo 正在关闭监听 8787 端口的进程 PID=%%a ...
    taskkill /F /PID %%a >nul 2>&1
    set "FOUND=1"
)
if not defined FOUND (
    echo 未发现正在运行的服务端（8787 端口无监听）。
) else (
    echo 服务端已停止。
)
echo 按任意键关闭窗口。
pause
