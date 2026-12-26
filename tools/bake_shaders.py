"""把 sdd/shaders 下的 GLSL 烤成 .qsb（SPIR-V + HLSL 5.0 + GLSL ES 3 / 150 / 330 + MSL）。

改了着色器之后运行：python tools/bake_shaders.py。结果提交进仓库，打包和运行时都不需要 qsb。
`#include "x.glsl"` 在这里按文本展开（qsb 本身不处理 include）。
tests/test_compositor.py 会检查 .qsb 和源文件一致。"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHADERS = os.path.join(ROOT, "sdd", "shaders")
STAGES = (".vert", ".frag")
TARGETS = ["--glsl", "300 es,150,330", "--hlsl", "50", "--msl", "12"]
INCLUDE = re.compile(r'^\s*#include\s+"([^"]+)"\s*$', re.M)


def sources():
    return sorted(f for f in os.listdir(SHADERS) if f.endswith(STAGES))


def expand(name: str) -> str:
    with open(os.path.join(SHADERS, name), encoding="utf-8") as f:
        text = f.read()

    def inline(m):
        with open(os.path.join(SHADERS, m.group(1)), encoding="utf-8") as f:
            return f.read()
    return INCLUDE.sub(inline, text)


def digest(name: str) -> str:
    """展开 include 之后的源码摘要：写进 .qsb 旁边的 .sha256，测试据此发现忘了重烤。"""
    return hashlib.sha256(expand(name).encode("utf-8")).hexdigest()


def qsb_tool():
    # 优先用 PySide6 包里的 qsb 本体：pyside6-qsb 只是个包装脚本，换过虚拟环境后它的解释器路径可能已经不在了
    try:
        import PySide6
        cand = os.path.join(os.path.dirname(PySide6.__file__), "qsb" + (".exe" if os.name == "nt" else ""))
        if os.path.exists(cand):
            return [cand]
    except ImportError:
        pass
    exe = shutil.which("qsb") or shutil.which("pyside6-qsb")
    return [exe] if exe else None


def bake(names=None) -> list[str]:
    tool = qsb_tool()
    if tool is None:
        raise SystemExit("找不到 qsb（pip install PySide6 会带上 pyside6-qsb）")
    done = []
    with tempfile.TemporaryDirectory() as tmp:
        for name in names or sources():
            src = os.path.join(tmp, name)
            with open(src, "w", encoding="utf-8") as f:
                f.write(expand(name))
            out = os.path.join(SHADERS, name + ".qsb")
            subprocess.run(tool + TARGETS + ["-o", out, src], check=True)
            with open(out + ".sha256", "w", encoding="ascii") as f:
                f.write(digest(name) + "\n")
            done.append(out)
    return done


if __name__ == "__main__":
    for path in bake(sys.argv[1:] or None):
        print(os.path.relpath(path, ROOT))
