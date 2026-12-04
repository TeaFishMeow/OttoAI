# PyInstaller 打包配置：pyinstaller ShuoDeDaoLi.spec  ->  dist\ShuoDeDaoLi\ShuoDeDaoLi.exe
import os
from PyInstaller.utils.hooks import collect_submodules

hidden = ["sdd.agents", "sdd.clicheck", "PySide6.QtTest"]   # --cli-check 需要
try:
    hidden += collect_submodules("winrt")
except Exception:
    pass

a = Analysis(
    ["launcher.py"],
    pathex=[os.path.abspath(".")],
    hiddenimports=hidden,
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.Qt3DCore",
              "PySide6.QtMultimedia", "PySide6.QtPdf"],
    datas=[("assets/icon.png", "assets")],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ShuoDeDaoLi", console=False,
          icon="assets/icon.ico", upx=False)
coll = COLLECT(exe, a.binaries, a.datas, name="ShuoDeDaoLi", upx=False)
