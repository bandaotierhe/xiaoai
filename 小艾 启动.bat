@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem 1) 项目虚拟环境
if exist "%~dp0.venv\Scripts\pythonw.exe" ( start "xiaoai" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0xiaoai.pyw" & exit /b )
if exist "%~dp0.venv\Scripts\python.exe" ( start "xiaoai" "%~dp0.venv\Scripts\python.exe" "%~dp0xiaoai.pyw" & exit /b )

rem 2) 系统 Python（py 启动器 / pythonw / python）
where pyw >nul 2>nul
if not errorlevel 1 ( start "xiaoai" pyw -3 "%~dp0xiaoai.pyw" & exit /b )
where pythonw >nul 2>nul
if not errorlevel 1 ( start "xiaoai" pythonw "%~dp0xiaoai.pyw" & exit /b )
where py >nul 2>nul
if not errorlevel 1 ( start "xiaoai" py -3 "%~dp0xiaoai.pyw" & exit /b )
where python >nul 2>nul
if not errorlevel 1 ( start "xiaoai" python "%~dp0xiaoai.pyw" & exit /b )

rem 3) 已配置的 Strata 自带 runtime python
set "SR="
for /f "usebackq delims=" %%P in (`powershell -NoProfile -Command "try{{(Get-Content -Raw -Encoding UTF8 '%~dp0settings.json'|ConvertFrom-Json).strata_control.root}}catch{{}}" 2^>nul`) do set "SR=%%P"
if defined SR if exist "%SR%\runtime\python\pythonw.exe" ( start "xiaoai" "%SR%\runtime\python\pythonw.exe" "%~dp0xiaoai.pyw" & exit /b )
if defined SR if exist "%SR%\runtime\python\python.exe" ( start "xiaoai" "%SR%\runtime\python\python.exe" "%~dp0xiaoai.pyw" & exit /b )
if defined SR if exist "%SR%\runtime\pythonw.exe" ( start "xiaoai" "%SR%\runtime\pythonw.exe" "%~dp0xiaoai.pyw" & exit /b )
if defined SR if exist "%SR%\runtime\python.exe" ( start "xiaoai" "%SR%\runtime\python.exe" "%~dp0xiaoai.pyw" & exit /b )

echo 未找到 Python 3.10+：请到 https://www.python.org/downloads/ 安装（安装时勾选 Add python.exe to PATH），
echo 或在页面的「设置」里选好 Strata 目录后重试（小艾会借用 Strata 自带的 runtime Python）。
pause
exit /b 1
