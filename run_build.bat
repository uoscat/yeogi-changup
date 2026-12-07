@echo off
rem Yeogi changup - real-data DB build on this PC (double-click to run).
rem Creates .venv, installs build packages, organizes Downloads into raw\, then runs a DRAFT build.
rem Everything shown on screen is also saved to work\pc_build_log.txt
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
  where python >nul 2>nul && set "PY=python"
)
if not defined PY (
  echo Python was not found. Install Python 3.11 from https://www.python.org/downloads/ and run this file again.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [setup] creating .venv ...
  %PY% -m venv .venv
)
set "RUNPY=%PY%"
if exist ".venv\Scripts\python.exe" set "RUNPY=.venv\Scripts\python.exe"

%RUNPY% -m pipeline.pc_build %*
echo.
pause
