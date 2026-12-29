@echo off
setlocal
title DAYBOOK 通知助手
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo 没有找到 .venv\Scripts\python.exe，请先按 README 的「安装与启动」创建虚拟环境并安装依赖。
  pause
  exit /b 1
)
rem 重要：不要加 --no-worker。那只是只开网页的调试模式，会让同步线程永不启动。
".venv\Scripts\python.exe" -X utf8 -m notice_app daemon
if errorlevel 1 pause
