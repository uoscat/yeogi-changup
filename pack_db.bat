@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=python"
echo [pack_db] data\startup_check_v1.sqlite -^> data\db_parts\
"%PY%" scripts\pack_db.py
echo.
echo Done. Tell Claude: pack_db finished
pause
