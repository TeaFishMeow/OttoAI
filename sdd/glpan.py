"""平移静止画布时复用显存里的画面。原图和边缘都由同一个 Qt 视口绘制。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QOpenGLContext, QPainter
from PySide6.QtWidgets import QGraphicsView

# 一个窗口最多保留一张 RGBA8 贴图。只用它复制像素，无需深度和模板缓冲。
MARGIN = 128
MAX_PIXELS = 16 * 1024 * 1024
GL_FRAMEBUFFER = 0x8D40
GL_READ_FRAMEBUFFER = 0x8CA8
GL_DRAW_FRAMEBUFFER = 0x8CA9
GL_SCISSOR_TEST = 0x0C11
GL_COLOR_BUFFER_BIT = 0x4000
GL_NEAREST = 0x2600


def _aligned(value):
    return abs(value - round(value)) < 1e-6


def _border(width, height):
    # 每块都可以在原视口里单独画下。四个角只在斜着移动时才需要。
    for x, w in ((0, MARGIN), (MARGIN, width), (MARGIN + width, MARGIN)):
        for y, h in ((0, MARGIN), (MARGIN, height), (MARGIN + height, MARGIN)):
            if x != MARGIN or y != MARGIN:
                yield QRect(x, y, w, h)


class PanCache:
    def __init__(self, viewport):
        self.viewport = viewport
        self._buffer = None
        self._context = None
        self._gl = None
        self._checked = False
        self._disabled = False
        self._key = None

    def invalidate(self):
        self._key = None
        self._checked = False          # 下一次全量重捕获后再查一次 GL 错误，不必每帧同步

    def release(self):
        self.invalidate()
        if self._buffer is None:
            return
        try:
            self.viewport.makeCurrent()
            self._buffer = None
            self.viewport.doneCurrent()
        except RuntimeError:  # 窗口已经销毁
            self._buffer = None

    def paint(self, view, event):
        """返回 False 时由调用方正常画整帧。始终在贴输入框、箭头和淡入淡出之前调用。"""
        if self._disabled:
            return False
        vp = self.viewport
        w, h, dpr = vp.width(), vp.height(), vp.devicePixelRatioF()
        if (min(w, h) < MARGIN or not all(_aligned(n * dpr) for n in (w, h, MARGIN))
                or (w + 2 * MARGIN) * (h + 2 * MARGIN) * dpr * dpr > MAX_PIXELS):
            self.invalidate()
            return False

        try:
            # QOpenGLWidget 画的过程中上下文通常已经当前：省掉一次每帧的 makeCurrent
            viewport_context = vp.context()
            if QOpenGLContext.currentContext() != viewport_context:
                vp.makeCurrent()
            context = QOpenGLContext.currentContext()
            if context is None or context != viewport_context or not vp.defaultFramebufferObject():
                self.invalidate()
                return False
            if self._context != context:
                self._context = context
                self._gl = context.extraFunctions()
                self._checked = False
                self._buffer = None
                self.invalidate()
                context.aboutToBeDestroyed.connect(self.release)
            self._render(view, event, w, h, dpr)
            return True
        except Exception as exc:
            # 旧驱动、上下文丢失或显存不足：本视口改走常规 Qt 绘制，当帧就补画。
            self._disabled = True
            self.release()
            from . import diag
            diag.exception("canvas.pan_cache", exc)
            return False

    def _render(self, view, event, w, h, dpr):
        vp = self.viewport
        matrix = view.viewportTransform()
        key = (w, h, dpr, matrix.m11(), vp.defaultFramebufferObject())
        offset = QPoint(MARGIN, MARGIN)
        if key == self._key:
            dx, dy = self._origin[0] - matrix.dx(), self._origin[1] - matrix.dy()
            if (abs(dx) <= MARGIN and abs(dy) <= MARGIN
                    and all(_aligned(v) for v in (dx, dy, dx * dpr, dy * dpr))):
                offset += QPoint(round(dx), round(dy))
                target = QRect(offset, vp.size())
                # 借用视口左上角作临时画板，可复用 Qt 为该窗口缓存的文字、卡片和连线。
                # 每个方向只补一次，最后一遍等尺寸复制把画面完整还原到窗口。
                for band in self._missing[:]:
                    if target.intersects(band):
                        with QPainter(vp) as painter:
                            painter.setRenderHints(view.renderHints())
                            dest = QRectF(0, 0, band.width(), band.height())
                            view.render(painter, dest, band.translated(-offset), Qt.IgnoreAspectRatio)
                        self._copy(band, dpr, save=True)
                        self._missing.remove(band)
                self._copy(target, dpr, save=False)
                return

        from PySide6.QtOpenGL import QOpenGLFramebufferObject
        size = QSize(round((w + 2 * MARGIN) * dpr), round((h + 2 * MARGIN) * dpr))
        if self._buffer is None or self._buffer.size() != size:
            if not QOpenGLFramebufferObject.hasOpenGLFramebufferBlit() or vp.format().samples() > 1:
                raise RuntimeError("framebuffer blit unavailable")
            self._buffer = QOpenGLFramebufferObject(size)
            if not self._buffer.isValid():
                raise RuntimeError("invalid pan framebuffer")
        QGraphicsView.paintEvent(view, event)
        self._checked = False              # 全量重捕获后查一次错误
        self._copy(QRect(offset, vp.size()), dpr, save=True)
        self._origin = (matrix.dx(), matrix.dy())
        self._missing = list(_border(w, h))
        self._key = key

    def _copy(self, area, dpr, *, save):
        vp = self.viewport
        if QOpenGLContext.currentContext() != self._context:
            vp.makeCurrent()           # QPainter(vp) 刚结束，上下文一般仍是当前的
        gl = self._gl
        window, texture = vp.defaultFramebufferObject(), self._buffer.handle()
        # GL 的原点在左下角；Qt 的在左上角。两端像素数完全相同，保留透明度和文字细节。
        x = round(area.x() * dpr)
        y = self._buffer.height() - round(area.y() * dpr)
        w, h = round(area.width() * dpr), round(area.height() * dpr)
        top = round(vp.height() * dpr)
        frame = (0, top - h, w, top)
        region = (x, y - h, x + w, y)
        src, dst = (frame, region) if save else (region, frame)
        scissor = gl.glIsEnabled(GL_SCISSOR_TEST)
        try:
            if scissor:
                gl.glDisable(GL_SCISSOR_TEST)
            gl.glBindFramebuffer(GL_READ_FRAMEBUFFER, window if save else texture)
            gl.glBindFramebuffer(GL_DRAW_FRAMEBUFFER, texture if save else window)
            gl.glBlitFramebuffer(*src, *dst, GL_COLOR_BUFFER_BIT, GL_NEAREST)
            if not self._checked:
                # glGetError 会把 GPU 管线同步到 CPU（每帧一次实测拖慢平移）。只在开始一段平移后的
                # 第一次全量复制检查一次；出错就退回常规绘制。
                error = gl.glGetError()
                if error:
                    raise RuntimeError(f"framebuffer blit failed ({error})")
                self._checked = True
        finally:
            gl.glBindFramebuffer(GL_FRAMEBUFFER, window)
            if scissor:
                gl.glEnable(GL_SCISSOR_TEST)
