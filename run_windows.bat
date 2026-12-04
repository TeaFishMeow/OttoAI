@echo off
chcp 65001 >nul
REM 从源码直接运行（不打包）。首次运行会自动建虚拟环境并安装依赖。
setlocal
cd /d "%~dp0"
if exist .venv\Scripts\pythonw.exe goto :run
where uv >nul 2>nul
if errorlevel 1 goto :pyvenv
uv venv .venv --python 3.12 || goto :err
uv pip install --python .venv\Scripts\python.exe -r requirements.txt || goto :err
goto :run
:pyvenv
py -3 -m venv .venv || goto :err
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto :err
:run
REM 调试：run_windows.bat --debug 会用带控制台的 python 运行，能看到报错
if "%1"=="--debug" (
  .venv\Scripts\python.exe -m sdd --canvas
) else (
  start "" .venv\Scripts\pythonw.exe -m sdd %*
)
exit /b 0
:err
echo 安装失败
pause
exit /b 1
