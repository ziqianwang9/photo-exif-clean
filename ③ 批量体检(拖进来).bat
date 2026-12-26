@echo off
chcp 65001 >nul
title 分享前体检
cd /d "%~dp0"
if "%~1"=="" (
  "分享前体检.exe"
) else (
  :loop
  if "%~1"=="" goto :done
  "分享前体检.exe" "%~1"
  shift
  goto :loop
  :done
)
pause
