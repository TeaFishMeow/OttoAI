"""原生自检（只用合成数据，不联网）。
源码：  .venv\\Scripts\\python.exe -m sdd --selfcheck
打包版：ShuoDeDaoLi.exe --selfcheck
结果同时打印并写入 %APPDATA%\\ShuoDeDaoLi\\selfcheck.txt（打包版无控制台，请看这个文件）。"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import traceback

from PySide6.QtCore import QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from .i18n import tr


def _pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.01)


class _Animated(QWidget):
    """屏幕上一块不断变化的合成画面（供真实录屏抓取）。"""

    def __init__(self):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.k = 0
        self.resize(320, 200)
        self.t = QTimer(self, interval=40, timeout=self._step)
        self.t.start()

    def _step(self):
        self.k += 1
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor.fromHsv((self.k * 9) % 360, 120, 230))
        p.fillRect(10 + (self.k * 6) % 260, 80, 40, 40, QColor("black"))
        f = QFont()
        f.setPixelSize(22)
        p.setFont(f)
        p.drawText(12, 34, f"selfcheck frame {self.k}")


def check_package() -> int:
    """Exercise the installed Qt plugins, actual canvas and persistence on a headless build worker."""
    from pathlib import Path
    from . import __version__
    from .canvas import CanvasOverlay
    from .config import Settings, data_dir
    from .qtutil import image_png
    from .store import DONE, Store

    report = Path(data_dir()) / "package-check.txt"
    with report.open("w", encoding="utf-8", buffering=1) as log:
        print(f"OttoAI {__version__} package-check", file=log)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                store = Store(tmp)
                img = QImage(180, 90, QImage.Format_RGB32)
                img.fill(QColor("#417771"))
                cap = store.add_capture_png(image_png(img), img.width(), img.height())
                node = store.add_node(None, "Package check", [cap.id], DONE, 0, 0, answer="Verified")
                store.save()
                restored = Store(tmp)
                assert restored.nodes[node.id].attachments[0].capture_id == cap.id
                assert QImage(str(Path(tmp) / cap.file)).size() == img.size()
                print("Persistence and PNG decoding passed", file=log)
                from .mathlayout import typeset
                formula, baseline, w, h = typeset(r"\frac{\sqrt{x}}{2}", 15, QColor("white"), True, 2)
                assert w > 8 and 0 < baseline < h and not formula.isNull()
                print("Offline math font and typesetter passed", file=log)
                canvas = CanvasOverlay(restored, Settings(provider="mock"), lambda: None)
                canvas.resize(960, 600)
                canvas.sync()
                canvas.show()
                canvas.center_on(node.id)
                QApplication.processEvents()
                frame = canvas.grab().toImage()
                assert node.id in canvas.items and frame.width() >= 960 and frame.height() >= 600
                colors = {frame.pixel(x, y) for y in range(0, frame.height(), 8)
                          for x in range(0, frame.width(), 8)}
                assert len(colors) > 12, "Canvas rendered a blank frame"
                canvas.hide()
                print("Canvas rendering passed", file=log)
        except Exception:
            traceback.print_exc(file=log)
            return 1
        print("RESULT: ALL OK", file=log)
    return 0


def run(out_path: str = "") -> int:
    lines = []
    fails = []

    def log(*a):
        s = " ".join(str(x) for x in a)
        print(s, flush=True)
        lines.append(s)

    def check(name, ok, detail=""):
        log(("[OK]   " if ok else "[FAIL] ") + name + (f" — {detail}" if detail else ""))
        if not ok:
            fails.append(name)

    app = QApplication.instance() or QApplication(sys.argv)
    from . import __version__, ocr
    from .qtutil import image_png
    from .winhooks import IS_WIN, HookThread, exclude_from_capture

    log(f"ShuoDeDaoLi {__version__} selfcheck · python {sys.version.split()[0]} · {sys.platform} · "
        f"frozen={getattr(sys, 'frozen', False)} · ptr={8 if sys.maxsize > 2**32 else 4}B")
    for s in QGuiApplication.screens():
        log("screen", s.name(), s.geometry().getRect(), "dpr", s.devicePixelRatio())

    # 1) OCR
    try:
        log("ocr backend:", ocr.backend())
        img = QImage(900, 160, QImage.Format_ARGB32)
        img.fill(QColor("white"))
        p = QPainter(img)
        f = QFont("Segoe UI")
        f.setPixelSize(28)
        p.setFont(f)
        p.setPen(QColor("black"))
        p.drawText(20, 50, "Synthetic idempotent backpressure test")
        p.end()
        res = ocr.recognize(image_png(img), "")
        words = [w["text"] for ln in (res or []) for w in ln]
        log("  ocr words:", words)
        check(tr("selfcheck.ocr_recognizes_synthetic_english"), ocr.backend() == "none" or "idempotent" in words,
              tr("selfcheck.ocr_engine_falls_back_model") if ocr.backend() == "none" else "")
    except Exception:
        check("OCR", False, traceback.format_exc(limit=2))

    # 2) 快捷键 + 中键钩子（只在需要时安装）
    if IS_WIN:
        try:
            got = []
            h = HookThread({"probe": "Ctrl+Shift+Alt+F24"}, got.append, lambda *a: None, middle_drag=False)
            h.start()
            check(tr("selfcheck.register_test_hotkey"), not h.failed, "; ".join(h.failed))
            check(tr("selfcheck.mouse_hook_installed_middle_button"), h.hook_installed is False)
            from .winhooks import win32_libs
            u, _k = win32_libs()
            u.PostThreadMessageW(h._tid, 0x0312, 1, 0)  # 模拟 WM_HOTKEY
            t0 = time.time()
            while not got and time.time() - t0 < 2:
                time.sleep(0.02)
            check(tr("selfcheck.wm_hotkey_callback"), got == ["probe"])
            h.stop()
            h2 = HookThread({}, lambda n: None, lambda *a: None, middle_drag=True)
            h2.start()
            check(tr("selfcheck.install_middle_button_low_level"), h2.hook_installed, "; ".join(h2.failed))
            h2.stop()
        except Exception:
            check(tr("selfcheck.hotkey_hooks"), False, traceback.format_exc(limit=3))

    # 3) 截图排除 + 真实录屏
    anim = _Animated()
    scr = QGuiApplication.primaryScreen()
    g = scr.geometry()
    anim.move(g.x() + 80, g.y() + 120)
    anim.show()
    _pump(0.4)
    try:
        w = QWidget()
        w.resize(50, 50)
        w.show()
        _pump(0.1)
        ex = exclude_from_capture(w.winId())
        check(tr("selfcheck.setwindowdisplayaffinity_exclude_from_capture"), ex or not IS_WIN,
              "" if IS_WIN else tr("selfcheck.skipped_off_windows"))
        w.close()
    except Exception:
        check(tr("selfcheck.exclude_from_capture"), False, traceback.format_exc(limit=2))

    try:
        from .recorder import Recorder
        from .store import Store
        from .video import AviReader
        tmp = tempfile.mkdtemp(prefix="sdd-selfcheck-")
        st = Store(tmp)
        region = QRect(anim.geometry())
        rec = Recorder(st, scr, region, fps=10, max_seconds=30, hotkey="", show_chrome=True)
        done = []
        rec.finished.connect(done.append)
        rec.start()
        _pump(2.0)
        rec.stop()
        check(tr("selfcheck.recording_finished"), bool(done), rec.error or rec.state)
        if done:
            cap = st.captures[done[0]]
            rd = AviReader(st.video_path(cap.id))
            log(f"  avi: {st.video_path(cap.id)}  frames={len(rd)}  fps={rd.fps:.2f}  "
                f"size={rd.w}x{rd.h}  dur={cap.duration:.2f}s  bytes={os.path.getsize(st.video_path(cap.id))}")
            check(tr("selfcheck.multiple_frames_recorded"), len(rd) >= 8, tr("selfcheck.frames").format(n=len(rd)))
            moving = sum(1 for d in cap.frame_diff[1:] if d > 0.5)
            check(tr("selfcheck.visual_changes_recorded"), moving >= len(rd) // 3,
                  tr("selfcheck.frames_changed").format(moving=moving, total=len(rd) - 1))
            first = QImage.fromData(rd.frame(0), "JPG")
            edge_red = sum(1 for x in range(0, first.width(), 4)
                           if (lambda c: c.red() > 220 and c.green() < 80 and c.blue() < 80)(first.pixelColor(x, 0)))
            check(tr("selfcheck.red_border_control_bar_recorded"), edge_red < first.width() // 16,
                  tr("selfcheck.red_pixels_top_edge").format(n=edge_red))
            log(tr("selfcheck.open_avi_above_system_media"))
    except Exception:
        check(tr("app.record_screen"), False, traceback.format_exc(limit=3))
    anim.close()

    log("RESULT:", "ALL OK" if not fails else "FAILED: " + ", ".join(fails))
    if not out_path:
        from .config import data_dir
        out_path = os.path.join(data_dir(), "selfcheck.txt")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("report:", out_path)
    return 0 if not fails else 1
