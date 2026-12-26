@echo off
chcp 65001 >nul
title 分享前体检 - 安装
cd /d "%~dp0"
echo.
echo  正在安装右键菜单，请稍候...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0安装右键菜单.ps1"
echo.
echo  安装窗口已关闭。装好后选中照片或文件夹右键即可看到「分享前体检」。
echo  想调整清理范围（如保留拍摄时间）请双击「打开设置.bat」。
echo.
pause
