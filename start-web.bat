@echo off
setlocal
cd /d %~dp0
if exist .venv\Scripts\activate.bat call .venv\Scripts\activate.bat
set PYTHONPATH=%cd%\src;%PYTHONPATH%
if "%HOST%"=="" set HOST=0.0.0.0
if "%PORT%"=="" set PORT=8765
python scripts\start_web.py --host %HOST% --port %PORT%
