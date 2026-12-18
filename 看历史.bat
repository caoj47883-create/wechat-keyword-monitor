@echo off
chcp 65001 >nul
python "%~dp0query.py" %*
echo.
pause
