"""发布工具。CI（.github/workflows/release.yml）和本机 build_windows.bat 都用它，保证每一版做的是同一套事。

  python tools/release.py check-tag v0.8.0            标签必须等于 sdd.__version__；输出 version / prerelease
  python tools/release.py version-info build/ver.txt  PyInstaller 的 Windows 版本资源（文件属性里的版本号）
  python tools/release.py licenses dist/ShuoDeDaoLi   把本项目 LICENSE、第三方声明和许可文本放进包里
  python tools/release.py qt-sources out/             下载本次构建所用 Qt / Qt for Python 的对应源码归档
  python tools/release.py notes v0.8.0 out.md         Release 说明（下载、校验、本版变更）
  python tools/release.py sums out/                   生成 SHA256SUMS.txt
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import tarfile
import urllib.request
from importlib import metadata

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from sdd import __version__  # noqa: E402
from sdd.updater import REPO, SUMS_NAME, parse_version  # noqa: E402

# 打进 Windows 包的 Python 发行包（以及它们的许可文件必须能找到）
BUNDLED = ["PySide6_Essentials", "shiboken6", "pyinstaller", "ziamath", "ziafont", "latex2mathml", "winrt-runtime", "winrt-Windows.Foundation",
           "winrt-Windows.Foundation.Collections", "winrt-Windows.Globalization",
           "winrt-Windows.Graphics.Imaging", "winrt-Windows.Media.Ocr", "winrt-Windows.Storage.Streams"]
REQUIRED = {"PySide6_Essentials", "shiboken6", "pyinstaller"}     # 这几个缺许可文件就不能发布
LICENSE_NAME = re.compile(r"(^|/)(licen[cs]e|copying|notice|authors?|third[-_ ]?party)[^/]*$", re.I)
QT_MODULES = ["qtbase", "qtsvg", "qtimageformats", "qttranslations"]


def out(key, value):
    print(f"{key}={value}")
    gh = os.environ.get("GITHUB_OUTPUT")
    if gh:
        with open(gh, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


# ---------------------------------------------------------------- check-tag
def check_tag(tag: str) -> int:
    want = f"v{__version__}"
    if tag != want:
        print(f"标签 {tag} 和 sdd/__init__.py 里的版本 {want} 不一致", file=sys.stderr)
        return 1
    v = parse_version(tag)
    if v is None:
        print(f"认不出的版本号：{tag}", file=sys.stderr)
        return 1
    out("version", __version__)
    out("prerelease", "true" if v[3] != 3 else "false")
    return 0


# ---------------------------------------------------------------- version-info
def version_info(path: str) -> int:
    nums = [int(x) for x in re.findall(r"\d+", __version__)[:3]] + [0]
    t = tuple(nums[:4])
    text = f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={t}, prodvers={t}, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1,
                    subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('080404b0', [
      StringStruct('CompanyName', 'OttoAI contributors'),
      StringStruct('FileDescription', '说的道理 OttoAI'),
      StringStruct('FileVersion', '{__version__}'),
      StringStruct('InternalName', 'ShuoDeDaoLi'),
      StringStruct('LegalCopyright', 'GPL-3.0-only'),
      StringStruct('OriginalFilename', 'ShuoDeDaoLi.exe'),
      StringStruct('ProductName', 'OttoAI'),
      StringStruct('ProductVersion', '{__version__}')])]),
    VarFileInfo([VarStruct('Translation', [0x0804, 1200])])
  ]
)
"""
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    print("wrote", path)
    return 0


# ---------------------------------------------------------------- licenses
def _dist_license_files(dist) -> list:
    found = []
    for f in dist.files or []:
        s = str(f).replace("\\", "/")
        in_info = ".dist-info/" in s
        if in_info and (LICENSE_NAME.search(s) or "/licenses/" in s.lower()):
            found.append(f)
    return found


def licenses(dist_dir: str) -> int:
    """dist_dir = PyInstaller 输出的程序目录（ShuoDeDaoLi.exe 所在处）。"""
    lic = os.path.join(dist_dir, "licenses")
    shutil.rmtree(lic, ignore_errors=True)
    os.makedirs(lic)
    shutil.copy2(os.path.join(ROOT, "LICENSE"), os.path.join(dist_dir, "LICENSE.txt"))
    shutil.copy2(os.path.join(ROOT, "THIRD_PARTY.md"), os.path.join(dist_dir, "THIRD_PARTY.md"))
    manifest = [f"OttoAI {__version__} — GPL-3.0-only — https://github.com/{REPO}", "",
                "Bundled components and their license files:", ""]
    missing = []

    py_lic = os.path.join(sys.base_prefix, "LICENSE.txt")   # python.org 的 Windows 版含 OpenSSL 等第三方声明
    if os.path.exists(py_lic):
        os.makedirs(os.path.join(lic, "Python"), exist_ok=True)
        shutil.copy2(py_lic, os.path.join(lic, "Python", "LICENSE.txt"))
        manifest.append(f"Python {sys.version.split()[0]}: Python/LICENSE.txt")
    elif sys.platform == "win32":
        missing.append("Python")

    for name in BUNDLED:
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            if sys.platform == "win32":
                missing.append(name)
            continue
        files = _dist_license_files(dist)
        folder = os.path.join(lic, f"{dist.metadata['Name']}-{dist.version}")
        os.makedirs(folder, exist_ok=True)
        if not files:
            text = dist.metadata.get("License") or dist.metadata.get("License-Expression") or ""
            if name in REQUIRED or not text:
                missing.append(name)
                continue
            # 有的小包只在元数据里写了许可：原样保存，并附上项目主页
            home = dist.metadata.get("Home-page") or ""
            with open(os.path.join(folder, "LICENSE-from-metadata.txt"), "w", encoding="utf-8") as f:
                f.write(f"{dist.metadata['Name']} {dist.version}\n{home}\n\n{text}\n")
            print(f"警告：{name} 没有附带许可文件，已保存元数据里的许可声明", file=sys.stderr)
        for f in files:
            src = str(f.locate())
            rel = str(f).replace("\\", "/").split(".dist-info/", 1)[1]
            dst = os.path.join(folder, *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        lic_field = dist.metadata.get("License-Expression") or dist.metadata.get("License") or ""
        manifest.append(f"{dist.metadata['Name']} {dist.version} ({lic_field.splitlines()[0] if lic_field else '-'}): "
                        f"{os.path.basename(folder)}/")
    shutil.copytree(os.path.join(ROOT, "installer", "math-licenses"), os.path.join(lic, "math-licenses"))
    manifest.append("STIX Two Math, DejaVu Sans, latex2mathml: math-licenses/")
    # Source notices accompanying the pinned Qt build and its Windows software renderer.
    with tarfile.open(os.path.join(ROOT, "installer", "qt-6.12.0-notices.tar.gz")) as bundle:
        if metadata.version("PySide6_Essentials") != "6.12.0":
            raise ValueError("Update Qt corresponding notices for the new PySide6 version")
        bundle.extractall(lic, filter="data")
    manifest += ["", "Microsoft Windows runtime libraries are provided by Microsoft.",
                 "Qt's software OpenGL renderer is based on Mesa: https://docs.mesa3d.org/license.html",
                 "Corresponding source for Qt / Qt for Python is attached to the GitHub Release of this version."]
    with open(os.path.join(lic, "MANIFEST.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(manifest) + "\n")
    print("\n".join(manifest))
    if missing:
        print("缺少许可文件：" + ", ".join(missing), file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------- qt-sources
def _fetch(urls: list, dest: str):
    last = None
    for u in urls:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": "OttoAI-release"})
            with urllib.request.urlopen(req, timeout=120) as r, open(dest + ".part", "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
            os.replace(dest + ".part", dest)
            print("got", u)
            return
        except OSError as e:
            last = e
            print("miss", u, e)
    raise SystemExit(f"下载失败：{os.path.basename(dest)}（{last}）")


def qt_sources(outdir: str) -> int:
    import PySide6
    from PySide6.QtCore import qVersion
    pv, qv = PySide6.__version__, qVersion()
    mm = ".".join(qv.split(".")[:2])
    os.makedirs(outdir, exist_ok=True)
    name = f"pyside-setup-everywhere-src-{pv}.tar.xz"
    _fetch([f"https://download.qt.io/official_releases/QtForPython/pyside6/PySide6-{pv}-src/{name}",
            f"https://download.qt.io/archive/QtForPython/pyside6/PySide6-{pv}-src/{name}"],
           os.path.join(outdir, name))
    for mod in QT_MODULES:
        name = f"{mod}-everywhere-src-{qv}.tar.xz"
        _fetch([f"https://download.qt.io/official_releases/qt/{mm}/{qv}/submodules/{name}",
                f"https://download.qt.io/archive/qt/{mm}/{qv}/submodules/{name}"],
               os.path.join(outdir, name))
    notices = os.path.join(ROOT, "installer", "qt-6.12.0-notices.tar.gz")
    with tarfile.open(notices) as bundle:
        checks = bundle.extractfile("Qt-source-SHA256SUMS.txt").read().decode("ascii").splitlines()
    for line in checks:
        digest, name = line.split()
        with open(os.path.join(outdir, name), "rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != digest:
                raise ValueError(f"Qt source archive did not match the pinned distribution: {name}")
    return 0


# ---------------------------------------------------------------- notes
def _changelog_section(version: str) -> str:
    p = os.path.join(ROOT, "CHANGELOG.md")
    if not os.path.exists(p):
        return ""
    text = open(p, encoding="utf-8").read()
    m = re.search(rf"^## \[?v?{re.escape(version)}\]?.*?$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def notes(tag: str, path: str) -> int:
    v = tag.lstrip("v")
    changes = _changelog_section(v) or "见提交记录。"
    body = f"""## 下载

| 文件 | 适合 |
| --- | --- |
| `OttoAI-{v}-windows-x64-setup.exe` | 大多数人。按当前用户安装，不需要管理员权限；以后托盘提示新版时点一下即可升级 |
| `OttoAI-{v}-windows-x64.zip` | 便携版。解压到任意目录运行；托盘同样会提示新版，升级时解压到旁边的新目录 |
| `OttoAI-{v}-source.tar.gz` | 本版本的完整源码（GPLv3） |
| `OttoAI-{v}-licenses.zip` | 第三方声明与许可文本 |
| `*-everywhere-src-*.tar.xz` | 包内 Qt 与 Qt for Python 的对应源码 |

两种 Windows 包读取同一份用户数据（`%APPDATA%\\ShuoDeDaoLi`），换用或升级都不会丢画布、截图和会话绑定。

## 本版变更

{changes}

## 校验

`SHA256SUMS.txt` 列出了每个文件的 SHA-256。在 PowerShell 中：

```powershell
Get-FileHash .\\OttoAI-{v}-windows-x64-setup.exe -Algorithm SHA256
Get-AuthenticodeSignature .\\OttoAI-{v}-windows-x64-setup.exe
```

程序内升级会自动做这两项检查：校验值必须一致，签名者必须和当前版本相同。
"""
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    print(body)
    return 0


# ---------------------------------------------------------------- sums
def sums(folder: str) -> int:
    lines = []
    for name in sorted(os.listdir(folder)):
        p = os.path.join(folder, name)
        if name == SUMS_NAME or not os.path.isfile(p):
            continue
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        lines.append(f"{h.hexdigest()}  {name}")
    with open(os.path.join(folder, SUMS_NAME), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")
    print("\n".join(lines))
    return 0


def main(argv) -> int:
    if len(argv) < 2:
        print(__doc__)
        return 2
    cmd, args = argv[1], argv[2:]
    fn = {"check-tag": check_tag, "version-info": version_info, "licenses": licenses, "qt-sources": qt_sources,
          "notes": notes, "sums": sums}.get(cmd)
    if fn is None:
        print(__doc__)
        return 2
    return fn(*args)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
