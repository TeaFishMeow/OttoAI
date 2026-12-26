# PyInstaller 打包配置：pyinstaller ShuoDeDaoLi.spec  ->  dist\ShuoDeDaoLi\ShuoDeDaoLi.exe
# 发布构建先运行 python tools/release.py version-info build/version_info.txt，文件属性里会带上版本号。
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

hidden = ["sdd.agents", "sdd.clicheck", "PySide6.QtTest"]   # --cli-check 需要
try:
    hidden += collect_submodules("winrt")
except Exception:
    pass

version_file = os.path.abspath(os.path.join("build", "version_info.txt"))

a = Analysis(
    ["launcher.py"],
    pathex=[os.path.abspath(".")],
    hiddenimports=hidden,
    excludes=["tkinter", "PySide6.QtWebEngineCore", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.Qt3DCore",
              "PySide6.QtMultimedia", "PySide6.QtPdf"],
    datas=[("assets/icon.png", "assets"), ("sdd/shaders/*.qsb", "sdd/shaders")] + collect_data_files("ziamath")
          + collect_data_files("ziafont") + collect_data_files("latex2mathml"),
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="ShuoDeDaoLi", console=False,
          icon="assets/icon.ico", upx=False, version=version_file if os.path.exists(version_file) else None)
coll = COLLECT(exe, a.binaries, a.datas, name="ShuoDeDaoLi", upx=False)
