@echo off
chcp 65001 >nul
REM 说的道理 - 本机 Windows 构建脚本（与 .github/workflows/release.yml 做同样的事，但不签名、不上传）
REM 产物（release\ 目录）:
REM   OttoAI-<版本>-windows-x64.zip         便携版
REM   OttoAI-<版本>-windows-x64-setup.exe   安装包（需要 Inno Setup 6.3+）
REM   SHA256SUMS.txt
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

for /f %%v in ('.venv\Scripts\python.exe -c "import sdd; print(sdd.__version__)"') do set VER=%%v

echo === 运行测试 ===
.venv\Scripts\python.exe -m pytest -q tests
if errorlevel 1 goto :err

echo === 生成图标 ===
.venv\Scripts\python.exe tools\make_icon.py || goto :err

echo === 打包 %VER% ===
.venv\Scripts\python.exe tools\release.py version-info build\version_info.txt || goto :err
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean ShuoDeDaoLi.spec || goto :err
.venv\Scripts\python.exe tools\release.py licenses dist\ShuoDeDaoLi || goto :err

if exist release rmdir /s /q release
if exist stage rmdir /s /q stage
mkdir release
mkdir stage
xcopy /e /i /q dist\ShuoDeDaoLi stage\OttoAI-%VER% >nul || goto :err
powershell -NoProfile -Command "Compress-Archive -Force -Path stage\OttoAI-%VER% -DestinationPath release\OttoAI-%VER%-windows-x64.zip"
if errorlevel 1 goto :err
rmdir /s /q stage

set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if exist "%ISCC%" (
  echo === 安装包 ===
  "%ISCC%" /Q /DAppVersion=%VER% "/DSourceDir=%CD%\dist\ShuoDeDaoLi" "/DOutputDir=%CD%\release" installer\OttoAI.iss || goto :err
) else (
  echo 没有找到 Inno Setup 6，跳过安装包。
)
.venv\Scripts\python.exe tools\release.py sums release >nul || goto :err

echo.
echo 完成: release\
dir /b release
exit /b 0

:err
echo 构建失败，错误码 %errorlevel%
exit /b 1
