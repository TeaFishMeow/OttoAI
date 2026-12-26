"""子进程环境清理（与终端后端无关；顺便问和 tmux/psmux 共用，但不依赖后者）。"""
from __future__ import annotations

import os
import re
import sys

IS_WIN = sys.platform == "win32"
_NESTED_RE = re.compile(r"^(TMUX|TMUX_PANE|PSMUX_\w*(SESSION|PANE|TARGET|WINDOW|CLIENT)\w*)$", re.I)


def clean_env(environ, keep_no_color: bool = None) -> dict:
    """去掉 tmux / psmux 的"当前会话"标记（TMUX、TMUX_PANE、PSMUX_SESSION、PSMUX_TARGET_SESSION……），
    以及启动器带进来的"关掉颜色"的变量（NO_COLOR、TERM=dumb、FORCE_COLOR=0）：
    Windows 实测启动器进程带着 NO_COLOR=1、TERM=dumb，它们经由本程序进到 psmux 服务器和外部终端，
    窗格里的 Claude / Codex 和外部终端于是全是黑白。用户自己设了 NO_COLOR 时保留（见 user_wants_no_color）。"""
    if keep_no_color is None:
        keep_no_color = user_wants_no_color()
    out = {}
    for k, v in environ.items():
        if _NESTED_RE.match(k):
            continue
        if not keep_no_color and _color_off(k, v):
            continue
        out[k] = v
    return out


def _color_off(k: str, v: str) -> bool:
    ku = k.upper()
    return ku == "NO_COLOR" or (ku == "TERM" and v.strip().lower() == "dumb") or \
        (ku == "FORCE_COLOR" and v.strip().lower() in ("0", "false"))


def user_wants_no_color() -> bool:
    """用户是否自己要求不要颜色：SDD_KEEP_NO_COLOR=1，或（Windows）用户/系统环境变量里设了 NO_COLOR。
    启动器临时带进来的 NO_COLOR 不算（Windows 回执：用户/系统环境里都没有 NO_COLOR，启动器进程里却有）。"""
    if os.environ.get("SDD_KEEP_NO_COLOR", "").strip() not in ("", "0"):
        return True
    if not IS_WIN:
        return False
    try:
        import winreg
        for root, sub in ((winreg.HKEY_CURRENT_USER, r"Environment"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(root, sub) as h:
                    v, _t = winreg.QueryValueEx(h, "NO_COLOR")
                    if str(v).strip():
                        return True
            except OSError:
                continue
    except ImportError:
        pass
    return False
