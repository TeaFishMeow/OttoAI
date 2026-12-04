@echo off
chcp 65001 >nul
REM 说的道理 - Windows 构建脚本
REM 产物: dist\ShuoDeDaoLi\ShuoDeDaoLi.exe  以及  dist\ShuoDeDaoLi-win64.zip
setlocal
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 goto :pyvenv
if not exist .venv\Scripts\python.exe uv venv .venv --python 3.12 || goto :err
uv pip install --python .venv\Scripts\python.exe -c constraints-windows.txt -r requirements.txt pyinstaller pytest || goto :err
goto :deps_ok
:pyvenv
if not exist .venv\Scripts\python.exe py -3.12 -m venv .venv
if not exist .venv\Scripts\python.exe py -3 -m venv .venv || goto :err
.venv\Scripts\python.exe -m pip install -U pip || goto :err
.venv\Scripts\python.exe -m pip install -c constraints-windows.txt -r requirements.txt pyinstaller pytest || goto :err
:deps_ok

echo === 运行测试 ===
.venv\Scripts\python.exe -m pytest -q tests
if errorlevel 1 goto :err

echo === 生成图标 ===
.venv\Scripts\python.exe tools\make_icon.py || goto :err

echo === 打包 ===
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean ShuoDeDaoLi.spec || goto :err

powershell -NoProfile -Command "Compress-Archive -Force -Path dist\ShuoDeDaoLi -DestinationPath dist\ShuoDeDaoLi-win64.zip"
if errorlevel 1 goto :err
echo.
echo 完成: dist\ShuoDeDaoLi\ShuoDeDaoLi.exe
exit /b 0

:err
echo 构建失败，错误码 %errorlevel%
exit /b 1
