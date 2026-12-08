"""划线蒙版：找出"可能看不懂"的地方并划线，点一下看解释。

一个入口，两种状态，可随时切换（工具条上的 冻结/跟随）：
- 冻结：屏幕定格在框选那一刻，适合长时间研读。
- 跟随：蒙版变成透明的，只有划线可点，其余点击穿透到下面的程序；你滚动/翻页后，画面稳定下来就自动重新划线。
另有"查看"状态：从历史或画布节点打开一张旧图，居中显示并可继续划线操作。

困惑阈值滑块只做本地过滤（模型一次给出带困惑度的候选），所以拖动是即时的。
每一次分析都会写入划线历史；只有点"钉到画布"/"上画布"的才进入画布。
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPen, QPixmap, QRegion
from PySide6.QtWidgets import (QButtonGroup, QHBoxLayout, QLabel, QPushButton, QSlider, QTextBrowser, QVBoxLayout,
                               QWidget)

from . import layout, ocr, theme
from .i18n import tr
from .icons import IconButton, draw_icon
from .qtutil import ACCENT, PANEL_CSS, UNDERLINE, image_png, Task, run_task, screen_at_cursor
from .store import Term, new_id
from .winhooks import exclude_from_capture, force_foreground


def analyze(store, client, settings, capture_id, gloss, on_done, on_fail):
    """OCR + 快速模型 -> 写入 gloss.terms。"""
    path = store.capture_path(capture_id)
    cap = store.captures[capture_id]

    def work(_progress, cancel):
        img = QImage(path)
        scale = 1.0
        if img.width() < 1400:  # 小字放大后 OCR 更准
            scale = 2.0
            img = img.scaled(img.width() * 2, img.height() * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        lines = ocr.recognize(image_png(img), settings.ocr_lang, scale)
        png = store.capture_png(capture_id)
        items = client.gloss(png, lines, settings.profile, cap.w, cap.h, cancel=cancel)
        return lines, items

    def done(res):
        lines, items = res
        gloss.terms = [Term(new_id("t"), it["text"], [round(v, 1) for v in it["rect"]], it["confusion"],
                            it.get("brief", ""), store.explain_cache.get(it["text"].lower(), ""))
                       for it in items]
        gloss.status = "done"
        gloss.error = ""
        gloss._ocr_text = ocr.lines_text(lines)
        store.changed("gloss", gloss)
        store.save()
        on_done(gloss)

    def fail(msg):
        gloss.status = "error"
        gloss.error = msg
        store.save()
        on_fail(msg)

    return run_task(work, done, fail, with_cancel=True)


def cancel_analysis(store, task, gloss, reason: str):
    """取消在途分析（CLI 子进程会被杀掉）。历史里如实记为"已取消"，而不是悄悄消失或冒充完成。"""
    if task is not None:
        task.cancel()
    if gloss is not None and gloss.status == "pending":
        gloss.status = "cancelled"
        gloss.error = reason
        store.changed("gloss", gloss)


class TermPopup(QWidget):
    pin = Signal(object)
    follow_up = Signal(object)
    closed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setAccessibleName(tr("gloss.term_explanation"))
        self.setAttribute(Qt.WA_StyledBackground)
        # 解释正文不再套一层输入框样式的"框中框"：正文直接铺在卡片上，只在标题下用一道细线分隔
        theme.styled(self, "panel", lambda: (
            "QTextBrowser#sdd-term-detail { background: transparent; border: none; padding: 0px; }"
            f"QLabel#sdd-term-brief {{ color: {theme.MUTED_HEX}; }}"
            f"QFrame#sdd-term-rule {{ background: {theme.LINE_RGBA}; border: none; }}"))
        self.setFixedWidth(360)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 8, 10)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.title = QLabel()
        self.title.setObjectName("sdd-term-title")
        self.title.setStyleSheet(f"font-size:16px; font-weight:bold; color:{theme.INK_HEX};"
                                 f" border-bottom: 2px solid {theme.GLOSS_HEX}; padding-bottom: 1px;")
        self.title.setWordWrap(True)
        head.addWidget(self.title, 0, Qt.AlignVCenter)
        head.addStretch(1)
        self.b_x = IconButton("sdd-term-close", "close", tr("gloss.close_explanation"), "", "Esc", size=26, icon_px=14)
        self.b_x.clicked.connect(self.closed.emit)
        head.addWidget(self.b_x, 0, Qt.AlignTop)
        lay.addLayout(head)
        self.brief = QLabel()
        self.brief.setObjectName("sdd-term-brief")
        self.brief.setWordWrap(True)
        lay.addWidget(self.brief)
        from PySide6.QtWidgets import QFrame
        rule = QFrame()
        rule.setObjectName("sdd-term-rule")
        rule.setFixedHeight(1)
        lay.addWidget(rule)
        self.detail = QTextBrowser()
        self.detail.setObjectName("sdd-term-detail")
        self.detail.setMinimumHeight(60)
        self.detail.setMaximumHeight(260)
        self.detail.setOpenExternalLinks(True)
        self.detail.document().setDocumentMargin(2)
        lay.addWidget(self.detail)
        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 4, 0)
        self.b_pin = IconButton("sdd-term-pin", "pin", tr("gloss.pin_to_canvas"), tr("gloss.put_canvas_q_node_unpinned"),
                                "P", text=tr("gloss.pin_to_canvas"), size=30, icon_px=16, checkable=True)
        self.b_pin.clicked.connect(lambda: self.pin.emit(self.term))
        self.b_ask = IconButton("sdd-term-ask", "ask", tr("gloss.follow_up"), tr("gloss.pin_canvas_keep_asking_under"), "Enter",
                                text=tr("gloss.follow_up"), primary=True, size=30, icon_px=16)
        self.b_ask.clicked.connect(lambda: self.follow_up.emit(self.term))
        row.addWidget(self.b_pin)
        row.addStretch(1)
        row.addWidget(self.b_ask)
        lay.addLayout(row)
        self.term = None

    def set_pinned(self, pinned: bool):
        """已钉：按钮保持按下态并改成"已钉 · 去画布"，再点就跳到那个节点，不会重复钉。"""
        self.b_pin.setChecked(pinned)
        self.b_pin.setText(tr("gloss.pinned_go_to_canvas") if pinned else tr("gloss.pin_to_canvas"))
        self.b_pin.setAccessibleName(tr("gloss.pinned_canvas_click_go_there") if pinned else tr("gloss.pin_to_canvas"))
        self.b_pin.setFixedWidth(self.b_pin.sizeHint().width() + 8)   # 文字变长时按钮跟着变宽，不被截成"已…布"
        self.layout().activate()

    def show_term(self, term, pos: QPoint, pinned=False, anchor: QRect = None, avoid=()):
        """pos：词的左下角（弹窗默认放在它下面）；anchor：词的矩形（下面放不下时翻到词上方）；
        avoid：不能盖住的矩形（工具条、状态条）。"""
        self.term = term
        self.title.setText(term.text)
        self.brief.setText(term.brief or "")
        self.brief.setVisible(bool(term.brief))
        self.set_pinned(pinned)
        self.set_detail(term.detail or tr("gloss.generating_explanation"))
        self.adjustSize()
        self._place(pos, anchor, avoid)
        self.show()
        self.raise_()

    def _place(self, pos: QPoint, anchor: QRect = None, avoid=()):
        p = self.parent()
        w, h = self.width(), self.height()
        x = min(max(8, pos.x()), p.width() - w - 8)
        top = anchor.top() if anchor is not None else pos.y() - 32
        below, above = pos.y(), top - h - 8
        bounds = QRect(8, 8, p.width() - 16, p.height() - 16)

        def ok(y, need_fit=True):
            r = QRect(x, y, w, h)
            return (not need_fit or bounds.contains(r)) and not any(r.intersects(a) for a in avoid)

        for y in (below, above, p.height() - h - 8):     # 词下方 → 词上方 → 贴底（盖住正文也不盖工具条）
            if ok(y):
                break
        else:
            y = below if below + h <= p.height() - 8 else max(8, above)
        self.move(x, max(8, min(y, p.height() - h - 8)))

    def set_detail(self, md):
        from PySide6.QtGui import QFontInfo
        from .mathtex import apply_markdown
        # 弹窗第一次显示前视口还没有宽度：按固定宽度算排版，否则高度会被算成一行（解释被挤成一条缝）
        lm = self.layout().contentsMargins()
        vw = self.width() - lm.left() - lm.right() - 2 * self.detail.frameWidth() - 14
        doc = self.detail.document()
        doc.setDefaultFont(self.detail.font())
        apply_markdown(doc, md, QFontInfo(self.detail.font()).pixelSize(), theme.INK,
                       max(2.0, self.devicePixelRatioF()), max_w=max(120, vw) - 8)
        self.detail.document().setTextWidth(max(120, vw))
        doc_h = self.detail.document().size().height() + 16
        self.detail.setFixedHeight(int(max(60, min(260, doc_h))))
        self.adjustSize()
        p = self.parent()
        if self.isVisible() and p is not None and self.geometry().bottom() > p.height() - 8:
            self.move(self.x(), max(8, p.height() - self.height() - 8))   # 流式变高时不掉出屏幕


class Toolbar(QWidget):
    """划线工具条：[冻结|跟随] 分段开关 · 划多 ━●━ 划少 · 计数 · 历史 · 上画布 · 关闭。
    冻结/跟随、阈值方向、上画布是容易误解的概念，保留文字；其余用图标。
    "困惑阈值"这个名字只在提示和无障碍名里出现——滑块两端的"划多/划少"已经说清了它做什么。"""

    def __init__(self, parent, threshold):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setAccessibleName(tr("gloss.underline_toolbar"))
        self.setAttribute(Qt.WA_StyledBackground)
        theme.styled(self, "panel", lambda: (
            f"QLabel#sdd-gloss-count {{ color: {theme.INK_HEX}; font-size: 12px; }}"
            "QSlider#sdd-gloss-threshold { min-height: 22px; }"))
        h = QHBoxLayout(self)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(4)
        self.b_freeze = IconButton("sdd-gloss-freeze", "freeze", tr("gloss.freeze_screen"), tr("gloss.freeze_screen_was_selection"),
                                   text=tr("gloss.freeze"), checkable=True, size=30, icon_px=16)
        self.b_live = IconButton("sdd-gloss-follow", "follow", tr("gloss.follow_screen"),
                                 tr("gloss.only_underlines_clickable_other_clicks"), text=tr("gloss.follow"), checkable=True,
                                 size=30, icon_px=16)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.b_freeze)
        self.mode_group.addButton(self.b_live)
        self.b_freeze.setChecked(True)
        h.addWidget(self.b_freeze)
        h.addWidget(self.b_live)
        self.sep_mode = _vsep()
        h.addWidget(self.sep_mode)
        h.addSpacing(4)
        tip = tr("gloss.confusion_threshold_left_underline_more")
        more = QLabel(tr("gloss.more"))
        more.setProperty("role", "muted")
        more.setToolTip(tip)
        h.addWidget(more)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setObjectName("sdd-gloss-threshold")
        self.slider.setAccessibleName(tr("gloss.confusion_threshold"))
        self.slider.setAccessibleDescription(tr("gloss.left_underlines_more_right_underlines"))
        self.slider.setRange(0, 100)
        self.slider.setValue(int(threshold * 100))
        self.slider.setFixedWidth(112)
        self.slider.setFocusPolicy(Qt.StrongFocus)
        self.slider.setToolTip(tip)
        h.addWidget(self.slider)
        less = QLabel(tr("gloss.less"))
        less.setProperty("role", "muted")
        less.setToolTip(tip)
        h.addWidget(less)
        self.count = QLabel()
        self.count.setObjectName("sdd-gloss-count")
        self.count.setMinimumWidth(48)
        self.count.setAlignment(Qt.AlignCenter)
        h.addWidget(self.count)
        h.addWidget(_vsep())
        self.b_history = IconButton("sdd-gloss-history", "history", tr("app.underline_history"), "", "H", size=30)
        h.addWidget(self.b_history)
        self.b_canvas = IconButton("sdd-gloss-tocanvas", "toCanvas", tr("canvas.whole_image_to_canvas"),
                                   tr("gloss.put_whole_image_canvas_mouse"), "C", text=tr("gloss.to_canvas"), size=30, icon_px=16)
        h.addWidget(self.b_canvas)
        self.b_close = IconButton("sdd-gloss-close", "close", tr("gloss.close_underlines"), "", "Esc", size=30)
        h.addWidget(self.b_close)

    def set_viewer(self, on: bool):
        """回看旧图：冻结/跟随没有意义——整段藏起来，而不是留两个灰掉的按钮。"""
        for w in (self.b_freeze, self.b_live, self.sep_mode):
            w.setVisible(not on)
        for b in (self.b_freeze, self.b_live):
            b.setEnabled(not on)
        self.adjustSize()


def _vsep():
    from PySide6.QtWidgets import QFrame
    f = QFrame()
    f.setProperty("role", "sep")
    f.setFixedWidth(1)
    return f


class GlossOverlay(QWidget):
    closed = Signal()

    def __init__(self, app, capture_id, region: QRect, frozen: QPixmap = None, screen=None, gloss=None,
                 viewer=False):
        """region: 全局逻辑坐标；viewer=True 表示查看一张旧图（居中显示，不能切跟随）。"""
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setMouseTracking(True)
        self.app = app
        self.store = app.store
        self.settings = app.settings
        self.screen_ = screen or screen_at_cursor()
        self.setGeometry(self.screen_.geometry())
        self.frozen = frozen
        self.viewer = viewer
        self.live = False
        self.capture_id = capture_id
        self.img = QPixmap(self.store.capture_path(capture_id))
        if viewer:
            g = self.rect()
            s = min(1.0, g.width() * 0.86 / self.img.width(), g.height() * 0.8 / self.img.height())
            w, h = int(self.img.width() * s), int(self.img.height() * s)
            self.region = QRect((g.width() - w) // 2, (g.height() - h) // 2 + 20, w, h)
        else:
            self.region = QRect(region.topLeft() - self.screen_.geometry().topLeft(), region.size())
        self.gloss = gloss
        self.hover = None
        self.stale = False
        self._seq = 0
        self._task = None
        self._explains = []             # 进行中的解释（关闭蒙版时一并取消，杀掉 CLI 子进程）
        self._last_sig = None
        self._stable = 0

        self.setObjectName("sdd-gloss-overlay")
        self.setAccessibleName(tr("gloss.underline_overlay"))
        self.toolbar = Toolbar(self, self.settings.threshold)
        self.toolbar.slider.valueChanged.connect(self._on_threshold)
        self.toolbar.b_live.toggled.connect(self.set_live)
        if viewer:  # 回看旧图：只能冻结
            self.toolbar.set_viewer(True)
        self.toolbar.b_canvas.clicked.connect(self._to_canvas)
        self.toolbar.b_history.clicked.connect(self.app.show_history)
        self.toolbar.b_close.clicked.connect(self.close)
        self.popup = TermPopup(self)
        self.popup.hide()
        self.popup.pin.connect(self._pin_clicked)
        self.popup.follow_up.connect(self._follow_up)
        self.popup.closed.connect(self._hide_popup)
        self.status = QLabel(self)
        self.status.setObjectName("sdd-gloss-status")
        self.status.setStyleSheet(f"background: {theme.SURFACE_RGBA}; color:{theme.INK_HEX}; border-radius: 11px;"
                                  f" padding: 3px 12px; border: 1px solid {theme.LINE_RGBA}; font-size: 12px;")
        self.status.hide()

        self._watch = QTimer(self, interval=450, timeout=self._poll_live)
        self._place_toolbar()
        if self.gloss is None or self.gloss.status != "done":
            self.run_analysis()
        else:
            self._update_count()

    # ------------------------------------------------------------ 几何
    @property
    def scale(self) -> float:
        return self.region.width() / max(1, self.img.width())

    def term_rect(self, t) -> QRectF:
        s = self.scale
        x, y, w, h = t.rect
        return QRectF(self.region.x() + x * s, self.region.y() + y * s, w * s, h * s)

    def visible(self):
        if self.gloss is None or self.stale:
            return []
        return layout.visible_terms(self.gloss.terms, self.settings.threshold)

    def _place_toolbar(self):
        self.toolbar.adjustSize()
        x = min(max(8, self.region.x()), self.width() - self.toolbar.width() - 8)
        y = self.region.y() - self.toolbar.height() - 8
        if y < 8:
            y = min(self.region.bottom() + 8, self.height() - self.toolbar.height() - 8)
        self.toolbar.move(x, y)
        self._place_status()

    def _place_status(self):
        """状态胶囊贴在工具条右侧（同一行，不压住划线区域）；右边放不下就放到工具条外侧的上/下方。"""
        self.status.adjustSize()
        tb, s = self.toolbar.geometry(), self.status
        x = tb.right() + 8
        y = tb.center().y() - s.height() // 2 + 1
        if x + s.width() > self.width() - 8:
            x = tb.x()
            below = tb.y() > self.region.y()          # 工具条在区域下方 → 状态再往下；否则往上
            y = tb.bottom() + 6 if below or tb.y() - s.height() - 6 < 4 else tb.y() - s.height() - 6
        s.move(x, y)

    def _set_status(self, text: str, ms: int = 0):
        self.status.setText(text)
        self._place_status()
        self.status.show()
        self.status.raise_()
        if ms:
            QTimer.singleShot(ms, self._hide_status)

    def _hide_status(self):
        self.status.hide()
        self._update_mask()

    def _update_mask(self):
        if not self.live:
            self.clearMask()
            return
        reg = QRegion(self.toolbar.geometry().adjusted(-2, -2, 2, 2))
        if self.popup.isVisible():
            reg = reg.united(QRegion(self.popup.geometry()))
        if self.status.isVisible():
            reg = reg.united(QRegion(self.status.geometry()))
        for t in self.visible():
            reg = reg.united(QRegion(self.term_rect(t).toAlignedRect().adjusted(-1, -1, 1, 4)))
        self.setMask(reg)

    # ------------------------------------------------------------ 分析
    def run_analysis(self, capture_id=None):
        if capture_id:
            self.capture_id = capture_id
            self.img = QPixmap(self.store.capture_path(capture_id))
        cancel_analysis(self.store, self._task, self.gloss, tr("gloss.replaced_by_a_new_analysis"))
        self._seq += 1
        seq = self._seq
        self.gloss = self.store.add_gloss(self.capture_id)
        self.toolbar.count.setText("…")
        self._set_status(tr("canvas.analyzing"))
        self.update()
        self._update_mask()

        def done(g):
            if seq != self._seq or self.stale:  # 过期结果（已有更新的分析或画面又变了）：只进历史，不显示
                return
            self.stale = False
            self.status.hide()
            self._update_count()
            self._update_mask()
            self.update()

        def fail(msg):
            if seq != self._seq:
                return
            self.toolbar.count.setText("")
            self._set_status(tr("gloss.underlining_failed") + msg[:80])
            self._update_mask()

        self._task = analyze(self.store, self.app.client(), self.settings, self.capture_id, self.gloss, done, fail)

    def _update_count(self):
        if not self.gloss:
            return
        n = len(self.visible())
        total = len(self.gloss.terms)
        self.toolbar.count.setText(f"{n} / {total}")
        self.toolbar.count.setToolTip(tr("gloss.shown_of_found").format(n=n, total=total))

    def _on_threshold(self, v):
        self.settings.threshold = v / 100
        self._update_count()
        self._update_mask()
        self.update()

    # ------------------------------------------------------------ 冻结 / 跟随
    def set_live(self, on):
        if on == self.live and self.toolbar.b_live.isChecked() == on:
            return
        self.live = on
        for b, v in ((self.toolbar.b_live, on), (self.toolbar.b_freeze, not on)):
            b.blockSignals(True)
            b.setChecked(v)
            b.blockSignals(False)
        self.popup.hide()
        if on:
            self._last_sig = self._signature(self._grab_region())  # 以当前画面为基线，进入跟随不应立即作废划线
            self._stable = 0
            self._watch.start()
        else:
            self._watch.stop()
            # 重新冻结：以当前屏幕为准
            from .qtutil import grab_screen
            self.frozen = grab_screen(self.screen_)
            if self.stale:
                img = self._grab_region()
                cap = self.store.add_capture_png(image_png(img), img.width(), img.height())
                self.stale = False
                self.run_analysis(cap.id)
            else:
                self.img = QPixmap(self.store.capture_path(self.capture_id))
        self._update_mask()
        self.update()

    def _grab_region(self) -> QImage:
        from .qtutil import crop_logical
        g = self.screen_.geometry()
        pm = self.screen_.grabWindow(0, 0, 0, g.width(), g.height())
        return crop_logical(pm, self.region)

    @staticmethod
    def _signature(img: QImage):
        if img is None or img.isNull():
            return None
        sig = img.scaled(48, 48, Qt.IgnoreAspectRatio, Qt.FastTransformation).convertToFormat(
            QImage.Format_Grayscale8)
        return bytes(sig.constBits())[: 48 * 48]

    def _poll_live(self):
        img = self._grab_region()
        sig_b = self._signature(img)
        if sig_b is None:
            return
        if self._last_sig is not None:
            diff = sum(abs(a - b) for a, b in zip(sig_b[::3], self._last_sig[::3])) / (len(sig_b) / 3)
        else:
            diff = 999
        self._last_sig = sig_b
        if diff > 2.0:
            # 画面在变（滚动中）：作废并取消在途分析——它们分析的是旧画面，晚到的结果不能再画上来
            cancel_analysis(self.store, self._task, self.gloss, tr("gloss.the_screen_changed_cancelled"))
            self._seq += 1
            if not self.stale:
                self.stale = True
                self.popup.hide()
                self.status.hide()
                self._update_mask()
                self.update()
            self._stable = 0
            return
        if self.stale:
            self._stable += 1
            if self._stable >= 2:
                self._stable = 0
                cap = self.store.add_capture_png(image_png(img), img.width(), img.height(),
                                                 [self.region.x(), self.region.y(), self.region.width(),
                                                  self.region.height()])
                self.run_analysis(cap.id)
                self.stale = False

    # ------------------------------------------------------------ 绘制
    def paintEvent(self, e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        def gloss(alpha):
            c = QColor(theme.GLOSS)
            c.setAlpha(alpha)
            return c

        if not self.live:
            if self.frozen is not None and not self.viewer:
                p.drawPixmap(self.rect(), self.frozen)
            scrim = QColor(theme.SCRIM)
            scrim.setAlpha(170 if self.viewer else 120)
            p.fillRect(self.rect(), scrim)
            p.drawPixmap(self.region, self.img)
            p.setPen(QPen(gloss(170), 1.5))
            p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(self.region).adjusted(-0.75, -0.75, 0.75, 0.75))
        else:
            p.setPen(QPen(gloss(110), 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(self.region.adjusted(-1, -1, 0, 0))
        pinned = self.store.pinned_texts(self.capture_id)
        for t in self.visible():
            r = self.term_rect(t)
            hot = self.hover is t or (self.popup.isVisible() and self.popup.term is t)
            if hot:
                p.setPen(Qt.NoPen)
                p.setBrush(gloss(56))
                p.drawRoundedRect(r.adjusted(-3, -1, 3, 2), 3, 3)
            elif self.live:
                # 跟随模式下窗口是分层透明窗口：alpha=0 的像素点击会穿透，所以给词本身铺一层极淡的底色
                p.fillRect(r.adjusted(-1, -1, 1, 4), gloss(14))
            # 困惑度越高越显眼：同一个"读"色，越不懂越浓、越粗（不再另造一个红橙色阶）
            c = max(0.0, min(1.0, t.confusion))
            col = gloss(int(120 + 135 * c))
            p.setPen(QPen(col, (2.6 if hot else 1.4 + 1.2 * c), Qt.SolidLine, Qt.RoundCap))
            y = r.bottom() + 1.5
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            if t.text in pinned:  # 已钉到画布：主色底的图钉徽标（比"已解释"的小点更强一级）
                cc = QPointF(r.right() + 4, r.top() - 2)
                ring = QColor(theme.CARD)
                ring.setAlpha(255)
                p.setPen(QPen(ring, 1.5))
                p.setBrush(theme.ACCENT)
                p.drawEllipse(cc, 8, 8)
                draw_icon(p, "pin", QRectF(cc.x() - 6, cc.y() - 6, 12, 12), theme.ON_ACCENT)
            elif t.detail:  # 已生成过解释：一个小点
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                p.drawEllipse(QPointF(r.right() + 3, r.top() + 2), 2.0, 2.0)

    def _term_at(self, pos):
        for t in sorted(self.visible(), key=lambda t: t.rect[2] * t.rect[3]):
            if self.term_rect(t).adjusted(-2, -2, 2, 5).contains(QPointF(pos)):
                return t
        return None

    def mouseMoveEvent(self, e):
        t = self._term_at(e.position().toPoint())
        if t is not self.hover:
            self.hover = t
            self.setCursor(Qt.PointingHandCursor if t else Qt.ArrowCursor)
            self.update()

    def mousePressEvent(self, e):
        t = self._term_at(e.position().toPoint())
        if t is None:
            if e.button() == Qt.RightButton:
                self.close()
            self.popup.hide()
            self._update_mask()
            self.update()
            return
        self.open_term(t)

    def open_term(self, t):
        r = self.term_rect(t)
        avoid = [self.toolbar.geometry().adjusted(-4, -4, 4, 4)]
        if self.status.isVisible():
            avoid.append(self.status.geometry())
        self.popup.show_term(t, QPoint(int(r.left()), int(r.bottom() + 8)),
                             pinned=self.store.pinned_node(self.capture_id, t.text) is not None,
                             anchor=r.toAlignedRect(), avoid=avoid)
        self._update_mask()
        self.update()
        if not t.detail:
            self._explain(t)

    def _explain(self, t):
        cached = self.store.explain_cache.get(t.text.lower())
        if cached:
            t.detail = cached
            self.popup.set_detail(cached)
            return
        png = self.store.capture_png(self.capture_id)
        ctx = getattr(self.gloss, "_ocr_text", "") or "、".join(x.text for x in self.gloss.terms)
        client = self.app.client()
        buf = []

        def work(progress, cancel):
            return client.explain(t.text, png, ctx, self.settings.profile, progress, cancel=cancel)

        def delta(s):
            buf.append(s)
            if self.popup.term is t:
                self.popup.set_detail("".join(buf))

        def done(text):
            t.detail = text
            self.store.explain_cache[t.text.lower()] = text
            self.store.save()
            if self.popup.term is t:
                self.popup.set_detail(text)
                self._update_mask()
            self.update()

        def fail(msg):
            if self.popup.term is t:
                self.popup.set_detail(tr("gloss.generation_failed") + msg)

        self._explains = [x for x in self._explains if x in Task._alive]
        self._explains.append(run_task(work, done, fail, delta, with_cancel=True))

    def _hide_popup(self):
        self.popup.hide()
        self._update_mask()
        self.update()

    def keyPressEvent(self, e):
        k = e.key()
        term = self.popup.term if self.popup.isVisible() else None
        if k == Qt.Key_Escape:
            if self.popup.isVisible():
                self._hide_popup()
            else:
                self.close()
        elif k == Qt.Key_BracketLeft:
            self.toolbar.slider.setValue(self.toolbar.slider.value() - 5)
        elif k == Qt.Key_BracketRight:
            self.toolbar.slider.setValue(self.toolbar.slider.value() + 5)
        elif k == Qt.Key_P and term is not None:
            self._pin_clicked(term)
        elif k in (Qt.Key_Return, Qt.Key_Enter) and term is not None:
            self._follow_up(term)
        elif k == Qt.Key_C:
            self._to_canvas()
        elif k == Qt.Key_H:
            self.app.show_history()
        else:
            super().keyPressEvent(e)

    def showEvent(self, e):
        exclude_from_capture(self.winId())
        self.activateWindow()
        force_foreground(self.winId())
        self.raise_()
        self.setFocus()

    def closeEvent(self, e):
        self._watch.stop()
        cancel_analysis(self.store, self._task, self.gloss, tr("gloss.overlay_closed_cancelled"))
        for x in self._explains:
            x.cancel()
        self._explains = []
        self._seq += 1
        self.store.save()
        self.closed.emit()
        super().closeEvent(e)

    # ------------------------------------------------------------ 与画布交互
    def _pin(self, term):
        """钉到画布。弹窗保持打开并切到"已钉"状态，词旁边出现小图钉——后果就地可见。重复钉不会产生重复节点。"""
        n = self.store.pin_term(self.gloss, term)
        self.store.save()
        self.app.canvas.sync()
        if self.popup.isVisible() and self.popup.term is term:
            self.popup.set_pinned(True)
        self._set_status(tr("gloss.pinned_to_canvas").format(term=term.text), 1800)
        self._update_mask()
        self.update()
        return n

    def _pin_clicked(self, term):
        if term is None:
            return
        if self.store.pinned_node(self.capture_id, term.text) is not None:
            self._go_to_node(self.store.pinned_node(self.capture_id, term.text))   # 已钉：再点 = 去画布看
        else:
            self._pin(term)

    def _go_to_node(self, n):
        self.close()
        self.app.canvas.show_canvas()
        self.app.canvas.select(n.id)
        self.app.canvas.center_on(n.id)

    def _follow_up(self, term):
        self._go_to_node(self._pin(term))

    def _to_canvas(self):
        cid = self.capture_id
        self.close()
        self.app.canvas.start_carry(cid)
