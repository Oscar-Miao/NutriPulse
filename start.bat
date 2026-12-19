@echo off
chcp 65001 >nul
title NutriPulse Server
cd /d "%~dp0server"
echo ==============================================
echo   NutriPulse 本地服务端
echo   监听地址:   http://127.0.0.1:8787
echo   健康检查:   http://127.0.0.1:8787/api/v1/health
echo   模拟器地址: http://10.0.2.2:8787
echo   停止服务:   关闭本窗口 或 双击 end.bat
echo ==============================================
python run.py
echo.
echo 服务端已退出，按任意键关闭窗口。
pause
