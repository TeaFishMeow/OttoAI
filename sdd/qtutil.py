"""Qt 侧的公共工具：后台任务、截屏、图片渲染、主题。"""
from __future__ import annotations

import struct
import threading
import traceback
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QObject, QPoint, QPointF, QRect, Qt, Signal, Slot
from PySide6.QtGui import (QColor, QCursor, QGuiApplication, QIcon, QImage, QPainter, QPainterPath,
                           QPen, QPixmap)
from shiboken6 import isValid

from . import theme

# 颜色与样式统一来自 theme.py（保留旧名字，供已有代码导入）
ACCENT = theme.ACCENT           # 动作/圈画/选中
INK = theme.INK
MUTED = theme.MUTED
CARD = theme.CARD
CARD_EDGE = theme.CARD_EDGE
UNDERLINE = theme.GLOSS         # 只用于"读"：划线


class Task(QObject):
    """在线程里跑 fn(progress)。信号连接到本对象（属于 UI 线程）的槽，
    所以回调一定在 UI 线程执行；任务对象在 UI 线程收到结束信号后才释放。"""
    _delta = Signal(str)
    _done = Signal(object)
    _failed = Signal(str)

    _alive: set = set()

    def __init__(self, fn, on_done=None, on_fail=None, on_delta=None):
        super().__init__()
        self.fn = fn
        self.cancelled = False
        self.on_done, self.on_fail, self.on_delta = on_done, on_fail, on_delta
        self._delta.connect(self._h_delta, Qt.QueuedConnection)
        self._done.connect(self._h_done, Qt.QueuedConnection)
        self._failed.connect(self._h_failed, Qt.QueuedConnection)

    @Slot(str)
    def _h_delta(self, s):
        if self.on_delta and not self.cancelled:
            self.on_delta(s)

    @Slot(object)
    def _h_done(self, res):
        Task._alive.discard(self)
        if self.on_done and not self.cancelled:
            self.on_done(res)

    @Slot(str)
    def _h_failed(self, msg):
        Task._alive.discard(self)
        if self.on_fail and not self.cancelled:
            self.on_fail(msg)

    def cancel(self):
        """请求取消：回调不再执行；把 cancel_requested 传给 Client 的任务会据此杀掉 CLI 子进程。"""
        self.cancelled = True

    def cancel_requested(self) -> bool:
        return self.cancelled

    def start(self, pool=None, *, with_cancel=False):
        Task._alive.add(self)

        def deliver(signal, value):
            # 退出时 Qt 可能在后台读完之前先销毁了信号源。只处理这个竞态，
            # 正常运行中的信号错误仍应暴露给调用者。
            try:
                signal.emit(value)
            except RuntimeError:
                if isValid(self):
                    raise
                Task._alive.discard(self)

        def progress(text):
            if not self.cancelled:
                deliver(self._delta, text)

        def run():
            try:
                res = self.fn(progress, self.cancel_requested) if with_cancel else self.fn(progress)
            except Exception as e:  # noqa
                if not self.cancelled and isValid(self):
                    traceback.print_exc()
                deliver(self._failed, str(e) or type(e).__name__)
            else:
                deliver(self._done, res)

        if pool is None:
            threading.Thread(target=run, daemon=True).start()
        else:
            pool.start(run)
        return self


def run_task(fn, on_done=None, on_fail=None, on_delta=None, with_cancel=False, pool=None) -> Task:
    """with_cancel=True 时 fn 签名为 fn(progress, cancel)，cancel() 返回是否已请求取消。"""
    return Task(fn, on_done, on_fail, on_delta).start(pool, with_cancel=with_cancel)


def screen_at_cursor():
    return QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()


def grab_screen(screen) -> QPixmap:
    """整屏截图（设备像素，带 devicePixelRatio）。"""
    g = screen.geometry()
    pm = screen.grabWindow(0, 0, 0, g.width(), g.height())
    return pm


def crop_logical(pm: QPixmap, rect: QRect) -> QImage:
    """按逻辑坐标（相对屏幕左上角）裁剪设备像素截图。"""
    dpr = pm.devicePixelRatio()
    r = QRect(int(rect.x() * dpr), int(rect.y() * dpr), int(rect.width() * dpr), int(rect.height() * dpr))
    img = pm.copy(r).toImage()
    img.setDevicePixelRatio(1.0)
    return img


def image_png(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba.data())


def draw_strokes(p: QPainter, strokes, scale: float = 1.0, frame=None):
    """frame=None：画所有笔迹（图片）；frame=i：只画属于第 i 帧（或不限帧）的笔迹（录屏）。
    笔迹只描边、绝不填充：调用方的 painter 可能带着实心 brush（例如画节点卡片），闭合的圈会被填满挡住内容。"""
    p.save()
    try:
        p.setRenderHint(QPainter.Antialiasing)
        p.setBrush(Qt.NoBrush)
        _draw_strokes(p, strokes, scale, frame)
    finally:
        p.restore()


def _draw_strokes(p: QPainter, strokes, scale, frame):
    for s in strokes:
        if not s.points:
            continue
        if frame is not None and getattr(s, "t", None) not in (None, frame):
            continue
        pen = QPen(QColor(s.color), max(1.0, s.width * scale), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        p.setPen(pen)
        path = QPainterPath(QPointF(s.points[0][0] * scale, s.points[0][1] * scale))
        if len(s.points) == 1:
            path.lineTo(s.points[0][0] * scale + 0.1, s.points[0][1] * scale)
        for x, y in s.points[1:]:
            path.lineTo(x * scale, y * scale)
        p.drawPath(path)


def render_attachment(store, att, max_side=1568) -> bytes:
    """把 attachment（原图 + 圈画）合成为发送给模型的 PNG，并限制最长边。"""
    img = QImage(store.capture_path(att.capture_id))
    if img.isNull():
        return b""
    if att.strokes:
        img = img.convertToFormat(QImage.Format_ARGB32)
        cap = store.captures[att.capture_id]
        frame = cap.poster_index if cap.kind == "video" else None
        p = QPainter(img)
        draw_strokes(p, att.strokes, frame=frame)
        p.end()
    return image_png(_fit(img, max_side))


def _fit(img: QImage, max_side: int) -> QImage:
    if max(img.width(), img.height()) > max_side:
        return img.scaled(max_side, max_side, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    return img


def video_frame_image(store, cid: str, idx: int) -> QImage:
    from .video import AviReader
    data = AviReader(store.video_path(cid)).frame(idx)
    return QImage.fromData(data, "JPG")


def attachment_images(store, att, max_video_frames: int = 8, max_side=1568):
    """一个附件 -> 发给模型的图片列表。
    图片：原图 + 圈画；录屏：有界的代表帧序列（带时间戳标签），每帧叠加画在该帧上的笔迹。"""
    from .ai import ChatImage
    from .video import AviReader, frame_time, select_frames
    missing = ChatImage(b"", "【原附件已丢失或损坏】")
    cap = store.captures.get(att.capture_id)
    if cap is None:
        return [missing]
    if cap.kind != "video":
        png = render_attachment(store, att, max_side)
        return [ChatImage(png)] if png else [missing]
    try:
        rd = AviReader(store.video_path(cap.id))
        forced = [s.t for s in att.strokes if s.t is not None]
        idxs = select_frames(len(rd), cap.frame_diff, max_video_frames, forced)
        frames = zip(idxs, rd.frames(idxs))
    except (OSError, ValueError, struct.error, IndexError):
        frames = ()
    out = []
    for i, data in frames:
        img = QImage.fromData(data, "JPG")
        if img.isNull():
            continue
        if any(s.t in (None, i) for s in att.strokes):
            img = img.convertToFormat(QImage.Format_ARGB32)
            p = QPainter(img)
            draw_strokes(p, att.strokes, frame=i)
            p.end()
        t = frame_time(cap.frame_times, i, cap.fps)
        out.append(ChatImage(image_png(_fit(img, max_side)), f"t={t:.1f}s"))
    if not out:
        poster = render_attachment(store, att, max_side)
        if poster:
            return [ChatImage(poster, "【录屏文件读不出来，下面是它的预览帧】")]
        return [missing]
    for j, item in enumerate(out, 1):
        item.label = f"帧 {j}/{len(out)} · {item.label}"
    note = "（部分帧损坏，已跳过）" if len(out) != len(idxs) else "（首末帧、画面变化最大处、用户圈画处）"
    out[0].label = (f"【录屏】时长 {cap.duration:.1f} 秒，共 {len(rd)} 帧；以下按时间顺序给出 {len(out)} 个代表帧"
                    f"{note}。\n" + out[0].label)
    return out


def app_icon() -> QIcon:
    return QIcon(str(Path(__file__).resolve().parent.parent / "assets" / "icon.png"))


STYLE = theme.APP_CSS
PANEL_CSS = theme.PANEL_CSS
