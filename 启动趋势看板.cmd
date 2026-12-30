@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -X utf8 scripts\趋势看板.py
if errorlevel 1 pause
