"""框选截图：先冻结整屏，再在冻结画面上框选（所见即所得，不会因为屏幕变化而错位）。"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPen
from PySide6.QtWidgets import QWidget

from . import theme
from .i18n import tr
from .icons import draw_icon
from .qtutil import ACCENT, crop_logical, grab_screen, screen_at_cursor
from .winhooks import exclude_from_capture, force_foreground

# 框选的三种用途：颜色与图标和画布工具条上对应的按钮一致（录屏=红，读=琥珀，提问=珊瑚橙）
MODES = {"capture": ("capture", theme.ACCENT), "record": ("record", theme.RECORD), "gloss": ("read", theme.GLOSS)}


class RegionSelector(QWidget):
    # (裁剪后的图, 全局逻辑坐标矩形, 冻结的整屏 QPixmap, 屏幕)
    selected = Signal(QImage, QRect, object, object)
    cancelled = Signal()

    def __init__(self, hint: str = "", external: bool = False, start=None,
                 mode: str = "capture"):
        hint = hint or tr("capture.drag_select_click_whole_screen")
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setObjectName(f"sdd-selector-{mode}")
        self.setAccessibleName({"capture": tr("capture.screenshot_region_selection"), "record": tr("capture.recording_region_selection"), "gloss": tr("capture.underline_region_selection")}.get(mode, tr("capture.region_selection")))
        self.mode = mode if mode in MODES else "capture"
        self.screen_ = screen_at_cursor()
        self.frozen = grab_screen(self.screen_)
        self.setGeometry(self.screen_.geometry())
        self.setCursor(Qt.CrossCursor)
        self.setMouseTracking(True)
        self.hint = hint
        self.origin = None
        self.cur = None
        self.external = external
        if external:  # 由中键钩子驱动：起点已知，之后跟随光标
            self.origin = self.mapFromGlobal(start if start is not None else QCursor.pos())
            self.cur = self.mapFromGlobal(QCursor.pos())
            self._t = QTimer(self, interval=16, timeout=self._follow)
            self._t.start()

    def showEvent(self, e):
        exclude_from_capture(self.winId())
        self.activateWindow()
        force_foreground(self.winId())
        self.raise_()
        self.setFocus()

    def _follow(self):
        self.cur = self.mapFromGlobal(QCursor.pos())
        self.update()

    def finish_external(self):
        self._follow()
        self._t.stop()
        self._finish()

    def rect_sel(self) -> QRect:
        if self.origin is None or self.cur is None:
            return QRect()
        return QRect(self.origin, self.cur).normalized()

    # ------------------------------------------------------------ 事件
    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Escape:
            self.cancelled.emit()
            self.close()

    def mousePressEvent(self, e):
        if self.external:
            return
        if e.button() == Qt.RightButton:
            self.cancelled.emit()
            self.close()
            return
        self.origin = e.position().toPoint()
        self.cur = self.origin

    def mouseMoveEvent(self, e):
        if not self.external:
            self.cur = e.position().toPoint()
            self.update()

    def mouseReleaseEvent(self, e):
        if self.external or self.origin is None or e.button() != Qt.LeftButton:
            return
        self.cur = e.position().toPoint()
        self._finish()

    def _finish(self):
        r = self.rect_sel()
        if r.width() < 6 or r.height() < 6:
            r = self.rect()  # 单击 = 整屏
        img = crop_logical(self.frozen, r)
        glob = QRect(self.mapToGlobal(r.topLeft()), r.size())
        self.selected.emit(img, glob, self.frozen, self.screen_)
        self.close()

    def paintEvent(self, e):
        p = QPainter(self)
        p.drawPixmap(self.rect(), self.frozen)
        r = self.rect_sel()
        ic, col = MODES[self.mode]
        scrim = QColor(theme.SCRIM)
        scrim.setAlpha(110)
        p.fillRect(self.rect(), scrim)
        p.setRenderHint(QPainter.Antialiasing)
        f = QFont()
        f.setPixelSize(12)
        p.setFont(f)
        surface, edge = theme.color("surface", 240), theme.color("line")
        if not r.isNull():
            dpr = self.frozen.devicePixelRatio()
            src = QRect(int(r.x() * dpr), int(r.y() * dpr), int(r.width() * dpr), int(r.height() * dpr))
            p.drawPixmap(r, self.frozen, src)
            rf = QRectF(r).adjusted(-0.75, -0.75, 0.75, 0.75)
            p.setPen(QPen(col, 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRect(rf)
            # 四角加粗的折角：框的边界在任何底色上都一眼可见
            k = min(14.0, rf.width() / 3, rf.height() / 3)
            p.setPen(QPen(col, 3.5, Qt.SolidLine, Qt.SquareCap))
            for (cx, cy, sx, sy) in ((rf.left(), rf.top(), 1, 1), (rf.right(), rf.top(), -1, 1),
                                     (rf.left(), rf.bottom(), 1, -1), (rf.right(), rf.bottom(), -1, -1)):
                p.drawLine(QPointF(cx, cy), QPointF(cx + sx * k, cy))
                p.drawLine(QPointF(cx, cy), QPointF(cx, cy + sy * k))
            # 尺寸标签：和工具条同款的小胶囊，贴在框的右下角外侧（放不下就放里面）
            txt = f"{r.width()} × {r.height()}"
            tw = p.fontMetrics().horizontalAdvance(txt) + 18
            lx = min(r.right() - tw + 1, self.width() - tw - 4)
            ly = r.bottom() + 8 if r.bottom() + 32 < self.height() else r.bottom() - 28
            lab = QRectF(max(4, lx), ly, tw, 22)
            p.setPen(QPen(edge, 1))
            p.setBrush(surface)
            p.drawRoundedRect(lab, 11, 11)
            p.setPen(theme.INK)
            p.drawText(lab, Qt.AlignCenter, txt)
        f.setPixelSize(13)
        p.setFont(f)
        tw = p.fontMetrics().horizontalAdvance(self.hint) + 52
        box = QRectF((self.width() - tw) / 2, 20, tw, 34)
        if not r.isNull() and box.adjusted(-8, -8, 8, 8).intersects(QRectF(r)):
            box.moveBottom(self.height() - 20)          # 选区碰到提示：提示让到底部，不挡要框的内容
            if box.adjusted(-8, -8, 8, 8).intersects(QRectF(r)):
                box = QRectF()                          # 上下都会挡（接近整屏）：不画提示
        if not box.isNull():
            p.setPen(QPen(edge, 1))
            p.setBrush(surface)
            p.drawRoundedRect(box, 17, 17)
            draw_icon(p, ic, QRectF(box.left() + 13, box.top() + 8, 18, 18), col)
            p.setPen(theme.INK)
            p.drawText(box.adjusted(38, 0, -14, 0), Qt.AlignVCenter | Qt.AlignLeft, self.hint)
