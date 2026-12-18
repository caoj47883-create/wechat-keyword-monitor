@echo off
chcp 65001 >nul
python "%~dp0scan.py" --days 30 --open
if errorlevel 1 pause
