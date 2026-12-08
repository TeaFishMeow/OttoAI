"""区域录屏。

交互（与截图一致，只多一个"停"）：
  快捷键（默认 Ctrl+Alt+R）→ 框选区域（单击=整屏）→ 立即开始录制：
  区域四周出现红框（点击穿透、不会被录进去），旁边一个小控制条：● 计时  [完成]  [取消]。
  再按一次同一个快捷键 = 完成。完成后录屏像截图一样跟着鼠标，放到画布上提问。
  到达最长时长自动完成。

实现：主线程用 QTimer 按固定帧率抓取区域；后台线程编码 JPEG、计算画面变化量并流式写入 MJPEG AVI。
"""
from __future__ import annotations

import queue
import threading
import time

from PySide6.QtCore import QObject, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QRegion
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from . import theme
from .i18n import tr
from .icons import IconButton
from .qtutil import PANEL_CSS, image_png
from .video import AviWriter, signature_diff
from .winhooks import exclude_from_capture


def _jpeg(img: QImage, quality=82) -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "JPG", quality)
    return bytes(ba.data())


def _sig(img: QImage) -> bytes:
    small = img.scaled(48, 48, Qt.IgnoreAspectRatio, Qt.FastTransformation).convertToFormat(QImage.Format_Grayscale8)
    return bytes(small.constBits())[: 48 * 48]


class RecordFrame(QWidget):
    """区域外围的红框。只有边框那一圈有像素，且对鼠标透明。"""

    B = 3

    def __init__(self, region: QRect):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        b = self.B
        self.setGeometry(region.adjusted(-b, -b, b, b))
        outer = QRegion(self.rect())
        self.setMask(outer.subtracted(QRegion(self.rect().adjusted(b, b, -b, -b))))

    def showEvent(self, e):
        exclude_from_capture(self.winId())

    def paintEvent(self, e):
        p = QPainter(self)
        p.setPen(QPen(theme.RECORD, self.B * 2))
        p.drawRect(self.rect())


class ControlBar(QWidget):
    done = Signal()
    cancel = Signal()

    def __init__(self, region: QRect, screen_geo: QRect, hotkey: str, max_seconds: int):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
                         | Qt.WindowDoesNotAcceptFocus)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.max_seconds = max_seconds
        panel = QWidget(self)
        panel.setObjectName("panel")
        panel.setAttribute(Qt.WA_StyledBackground)
        theme.styled(panel, "panel", lambda: "QWidget#panel { border-radius: 18px; }")
        h = QHBoxLayout(panel)
        h.setContentsMargins(12, 4, 4, 4)
        h.setSpacing(6)
        self.max_seconds = max_seconds
        self.setObjectName("sdd-record-bar")
        self.setAccessibleName(tr("recorder.recording_controls"))
        self.dot = QLabel()
        self.dot.setFixedSize(10, 10)
        self.dot.setAccessibleName(tr("recorder.recording"))
        self.time = QLabel()
        self.time.setObjectName("sdd-record-time")
        self.time.setTextFormat(Qt.RichText)
        self.time.setStyleSheet("font-family: Consolas, 'DejaVu Sans Mono', monospace; font-size: 13px;")
        self.time.setToolTip(tr("recorder.up_to_finishes_automatically").format(m=max_seconds // 60, s=max_seconds % 60))
        self.set_elapsed(0)
        self.time.setMinimumWidth(self.time.sizeHint().width() + 4)
        self.b_done = IconButton("sdd-record-done", "stop", tr("app.finish_recording"), tr("recorder.put_on_canvas"), hotkey,
                                 text=tr("recorder.finish"), primary=True, size=28, icon_px=14)
        self.b_cancel = IconButton("sdd-record-cancel", "trash", tr("recorder.cancel_recording"), tr("recorder.discard_without_saving"), size=28, icon_px=16)
        h.addWidget(self.dot, 0, Qt.AlignVCenter)
        h.addSpacing(2)
        for w in (self.time, self.b_done, self.b_cancel):
            h.addWidget(w)
        self.b_done.clicked.connect(self.done.emit)
        self.b_cancel.clicked.connect(self.cancel.emit)
        panel.adjustSize()
        self.resize(panel.size())
        # 放在区域外：右下角下方 -> 上方 -> 区域内右上角
        x = min(max(screen_geo.left() + 8, region.right() - self.width()), screen_geo.right() - self.width() - 8)
        if region.bottom() + 10 + self.height() < screen_geo.bottom():
            y = region.bottom() + 10
        elif region.top() - 10 - self.height() > screen_geo.top():
            y = region.top() - 10 - self.height()
        else:
            y = region.top() + 10
        self.move(x, y)

    def showEvent(self, e):
        exclude_from_capture(self.winId())

    def set_elapsed(self, t: float):
        # 只显示已录时长；上限写在提示里，最后 10 秒计时变成警示色（快到头会自动完成）
        txt = f"{int(t) // 60:02d}:{int(t) % 60:02d}"
        if self.max_seconds - t <= 10:
            txt = f"<span style='color:{theme.DANGER_HEX}'>{txt}</span>"
        self.time.setText(txt)
        on = int(t * 2) % 2 == 0   # 闪烁只改颜色，不隐藏控件，控制条不会跟着抖
        c = QColor(theme.RECORD)
        c.setAlpha(255 if on else 70)
        self.dot.setStyleSheet(f"background: rgba({c.red()},{c.green()},{c.blue()},{c.alpha()}); border-radius: 5px;")


class Recorder(QObject):
    finished = Signal(str)     # capture_id
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, store, screen, region: QRect, fps: float = 10, max_seconds: int = 120,
                 max_width: int = 1600, hotkey: str = "", grab_fn=None, show_chrome: bool = True):
        """region：全局逻辑坐标。grab_fn() -> QImage 可注入（测试用合成帧）。"""
        super().__init__()
        self.store = store
        self.screen = screen
        self.region = QRect(region)
        self.fps = fps
        self.max_seconds = max_seconds
        self.max_width = max_width
        self.grab_fn = grab_fn or self._grab
        self.cid, self.path = store.new_video_path()
        self.frame_times: list[float] = []
        self.frame_diff: list[float] = []
        self.size = None
        self.writer = None
        self.last_img = None
        self.state = "idle"
        self.error = ""
        self._q: queue.Queue = queue.Queue(maxsize=64)
        self._thread = threading.Thread(target=self._write_loop, daemon=True)
        self._timer = QTimer(self, interval=max(15, int(1000 / fps)), timeout=self._tick)
        self.chrome = []
        if show_chrome:
            self.frame_w = RecordFrame(self.region)
            self.bar = ControlBar(self.region, screen.geometry(), hotkey, max_seconds)
            self.bar.done.connect(self.stop)
            self.bar.cancel.connect(self.cancel)
            self.chrome = [self.frame_w, self.bar]

    # ------------------------------------------------------------ 抓帧
    def _grab(self) -> QImage:
        g = self.screen.geometry()
        r = self.region.translated(-g.topLeft())
        return self.screen.grabWindow(0, r.x(), r.y(), r.width(), r.height()).toImage()

    def elapsed(self) -> float:
        return time.monotonic() - self.t0

    def start(self):
        self.state = "recording"
        self.t0 = time.monotonic()
        self._thread.start()
        for w in self.chrome:
            w.show()
        self._tick()
        self._timer.start()

    def _tick(self):
        if self.state != "recording":
            return
        t = self.elapsed()
        if t >= self.max_seconds:
            self.stop()
            return
        img = self.grab_fn()
        if img is None or img.isNull():
            return
        img = img.convertToFormat(QImage.Format_RGB888)
        if self.size is None:
            w, h = img.width(), img.height()
            if w > self.max_width:
                h = int(h * self.max_width / w)
                w = self.max_width
            self.size = (max(2, w - w % 2), max(2, h - h % 2))
        if (img.width(), img.height()) != self.size:
            img = img.scaled(self.size[0], self.size[1], Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        try:
            self._q.put_nowait((img, t))
        except queue.Full:  # 编码跟不上就丢帧，保证不卡界面
            pass
        if self.chrome:
            self.bar.set_elapsed(t)

    def _write_loop(self):
        prev = None
        while True:
            item = self._q.get()
            if item is None:
                break
            img, t = item
            try:
                if self.writer is None:
                    self.writer = AviWriter(self.path, img.width(), img.height(), self.fps)
                sig = _sig(img)
                self.writer.add_jpeg(_jpeg(img))
                self.frame_diff.append(round(signature_diff(prev, sig), 2) if prev is not None else 0.0)
                self.frame_times.append(t)
                self.last_img = img
                prev = sig
            except Exception as e:  # 磁盘满等
                self.error = str(e)

    def _drain(self):
        self._timer.stop()
        self._q.put(None)
        self._thread.join(10)
        for w in self.chrome:
            w.close()

    # ------------------------------------------------------------ 结束
    def stop(self):
        if self.state != "recording":
            return
        self.state = "stopping"
        self._drain()
        n = len(self.frame_times)
        if self.writer is None or n == 0 or self.error:
            if self.writer is not None:
                self.writer.abort()
            self.state = "failed"
            self.failed.emit(self.error or tr("recorder.nothing_was_recorded"))
            return
        span = self.frame_times[-1] - self.frame_times[0]
        real_fps = (n - 1) / span if n > 1 and span > 0 else self.fps
        self.writer.close(real_fps)
        duration = span + 1 / max(0.01, real_fps)
        poster_idx = n - 1  # 海报 = 最后一帧（通常是"结果"状态）
        times = [t - self.frame_times[0] for t in self.frame_times]
        cap = self.store.add_video_capture(self.cid, image_png(self.last_img), self.size[0], self.size[1],
                                           [self.region.x(), self.region.y(), self.region.width(),
                                            self.region.height()],
                                           duration, real_fps, times, self.frame_diff, poster_idx)
        self.store.save()
        self.state = "done"
        self.finished.emit(cap.id)

    def cancel(self):
        if self.state != "recording":
            return
        self.state = "cancelled"
        self._drain()
        if self.writer is not None:
            self.writer.abort()
        self.cancelled.emit()
