@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\python.exe" goto run_local
where python >nul 2>nul
if not errorlevel 1 goto run_python
where py >nul 2>nul
if not errorlevel 1 goto run_py

set "SR="
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "try{{(Get-Content -Raw -Encoding UTF8 '%~dp0settings.json'|ConvertFrom-Json).strata_control.root}}catch{{}}" 2^>nul`) do set "SR=%%P"
if defined SR if exist "%SR%\runtime\python.exe" goto run_strata
echo 未找到 Python 3.10+：请到 https://www.python.org/downloads/ 安装（安装时勾选 Add python.exe to PATH）。
pause
exit /b 1

:run_local
"%~dp0.venv\Scripts\python.exe" selftest.py --comfy
goto end
:run_python
python selftest.py --comfy
goto end
:run_py
py -3 selftest.py --comfy
goto end
:run_strata
"%SR%\runtime\python.exe" selftest.py --comfy
:end
pause
