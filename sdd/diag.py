"""本机诊断日志（0.6.5）：数据目录\\logs\\sdd.log。

打包版是窗口程序（没有控制台），以前槽函数里的异常会直接消失，看起来就是"点了没反应"。现在：
- 未捕获的异常（界面线程、工作线程）连同调用栈写进日志；
- 顺便问等容易"静默失败"的路径，每一步记一行关键状态。

只写在本机。不记录提问 / 回答的原文（只记长度），不记录 Key / token。日志超过 512 KB 时轮换一份 sdd.log.1。"""
from __future__ import annotations

import os
import sys
import threading
import time
import traceback

MAX_BYTES = 512 * 1024
_lock = threading.Lock()
_installed = False


def path() -> str:
    from .config import data_dir
    return os.path.join(data_dir(), "logs", "sdd.log")


def log(event: str, **fields):
    """一行：时间 事件 k=v …（值里的换行换成 ⏎，过长截断）。写失败不影响程序。"""
    parts = []
    for k, v in fields.items():
        s = str(v).replace("\r", "").replace("\n", "⏎")
        parts.append(f"{k}={s[:600]}")
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {event} " + " ".join(parts) + "\n"
    try:
        p = path()
        with _lock:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            if os.path.exists(p) and os.path.getsize(p) > MAX_BYTES:
                os.replace(p, p + ".1")
            with open(p, "a", encoding="utf-8") as f:
                f.write(line)
    except OSError:
        pass
    if os.environ.get("SDD_DIAG_ECHO") and sys.stderr is not None:
        sys.stderr.write(line)


def exception(event: str, exc: BaseException = None, **fields):
    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) if exc is not None \
        else traceback.format_exc()
    log(event, error=f"{type(exc).__name__}: {exc}" if exc is not None else "", tb=tb[-3000:], **fields)


def install():
    """把未捕获的异常写进日志（原来的处理照常进行）。重复调用无害。"""
    global _installed
    if _installed:
        return
    _installed = True
    old = sys.excepthook

    def hook(t, e, tb):
        log("uncaught", error=f"{t.__name__}: {e}", tb="".join(traceback.format_exception(t, e, tb))[-3000:])
        if old is not None and sys.stderr is not None:
            old(t, e, tb)
    sys.excepthook = hook
    old_thread = threading.excepthook

    def thook(args):
        log("uncaught-thread", thread=getattr(args.thread, "name", ""),
            error=f"{args.exc_type.__name__}: {args.exc_value}",
            tb="".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))[-3000:])
        if sys.stderr is not None:
            old_thread(args)
    threading.excepthook = thook


def window_state(w) -> dict:
    """窗口在屏幕上的样子：用来判断对话框是否真的显示出来了、在不在屏幕里、有没有被激活。"""
    try:
        from PySide6.QtGui import QGuiApplication
        g = w.frameGeometry()
        scr = w.screen()
        sg = scr.availableGeometry() if scr is not None else None
        on = any(s.availableGeometry().intersects(g) for s in QGuiApplication.screens())
        fl = int(w.windowFlags())
        return {"visible": w.isVisible(), "active": w.isActiveWindow(), "modal": w.isModal(),
                "geom": f"{g.x()},{g.y()},{g.width()}x{g.height()}",
                "screen": f"{scr.name() if scr else '-'} {sg.getRect() if sg else ''}", "on_screen": on,
                "flags": hex(fl), "parent_flags": hex(int(w.parentWidget().window().windowFlags()))
                if w.parentWidget() is not None else "-",
                "focus": type(QGuiApplication.focusObject()).__name__ if QGuiApplication.focusObject() else "-"}
    except Exception as e:  # 诊断本身不能让程序出错
        return {"state_error": str(e)}
