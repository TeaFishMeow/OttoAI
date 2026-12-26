"""划线蒙版：找出"可能看不懂"的地方并划线，点一下看解释。

一个入口，两种状态，可随时切换（工具条上的 冻结/跟随）：
- 冻结：屏幕定格在框选那一刻，适合长时间研读。
- 跟随：蒙版变成透明的，只有划线可点，其余点击穿透到下面的程序；你滚动/翻页后，画面稳定下来就自动重新划线。
另有"查看"状态：从历史或画布节点打开一张旧图，居中显示并可继续划线操作。

困惑阈值滑块只做本地过滤（模型一次给出带困惑度的候选），所以拖动是即时的。
每一次分析都会写入划线历史；只有点"钉到画布"/"上画布"的才进入画布。
"""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap, QRegion, QTextCursor
from PySide6.QtWidgets import QButtonGroup, QHBoxLayout, QLabel, QSlider, QTextBrowser, QVBoxLayout, QWidget

from . import layout, ocr, theme
from .icons import IconButton, draw_icon
from .qtutil import Task, crop_logical, grab_screen, image_png, run_task, screen_at_cursor
from .store import DONE, Term, new_id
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
        gloss.terms = []
        for it in items:
            brief = it.get("brief", "")
            key = store.explanation_key(capture_id, it["text"], brief)
            gloss.terms.append(Term(new_id("t"), it["text"], [round(v, 1) for v in it["rect"]],
                                    it["confusion"], brief, store.explain_cache.get(key, "")))
        gloss.status = "done"
        gloss.error = ""
        gloss._ocr_text = ocr.lines_text(lines)
        store.changed("gloss", gloss)
        on_done(gloss)

    def fail(msg):
        gloss.status = "error"
        gloss.error = msg
        store.changed("gloss", gloss)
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


@dataclass
class _Explanation:
    task: Task
    parts: list[str]
    capture_id: str
    term: Term


class Explanations(QObject):
    """钉到画布的词可以在关闭读屏后继续生成。重新打开历史时接着显示同一个任务。"""
    progress = Signal(str)
    finished = Signal(str, str)

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.store = app.store
        self.pending: dict[str, _Explanation] = {}

    def cancel(self, *, keep_pinned=False):
        for key, job in list(self.pending.items()):
            if keep_pinned and self.store.pinned_node(job.capture_id, job.term.text, job.term.brief):
                continue
            job.task.cancel()
            del self.pending[key]

    def request(self, gloss, term) -> str:
        cid = gloss.capture_id
        key = self.store.explanation_key(cid, term.text, term.brief)
        cached = self.store.explain_cache.get(key)
        if cached:
            term.detail = cached
            return cached
        if key in self.pending:
            return "".join(self.pending[key].parts)
        ctx = getattr(gloss, "_ocr_text", "") or "、".join(x.text for x in gloss.terms)
        if term.brief:
            ctx = f"所选词的简释：{term.brief}\n{ctx}"
        client = self.app.client()
        profile = self.app.settings.profile
        parts = []

        def work(progress, cancel):
            return client.explain(term.text, self.store.capture_png(cid), ctx, profile, progress, cancel=cancel)

        def delta(s):
            parts.append(s)
            self.progress.emit(key)

        def done(text):
            del self.pending[key]
            self.store.explain_cache[key] = text
            for g in self.store.glosses.values():
                if g.capture_id == cid:
                    for t in g.terms:
                        if self.store.explanation_key(cid, t.text, t.brief) == key:
                            t.detail = text
            self.store.changed("gloss", gloss)
            node = self.store.pinned_node(cid, term.text, term.brief)
            # 点「钉」或「追问」时可能只有简释。用户后来改过的回答不能被覆盖。
            if node and node.status == DONE and node.answer == term.brief:
                node.answer = text
                self.store.changed("node", node)
                self.app.canvas._mark_dirty(node.id)
            self.app.canvas.request_save()
            self.finished.emit(key, text)

        def fail(msg):
            del self.pending[key]
            self.finished.emit(key, "**生成失败**：" + msg)

        task = run_task(work, done, fail, delta, with_cancel=True)
        self.pending[key] = _Explanation(task, parts, cid, term)
        return ""


class _TermBrowser(QTextBrowser):
    def createMimeDataFromSelection(self):
        # Ctrl+C、右键菜单和拖放共用这个入口。公式复制为原始 LaTeX。
        from .mathtex import selection_text
        # 保留 Qt 创建和管理的对象。先读取文本，触发 QTextEdit 的延迟序列化。
        data = super().createMimeDataFromSelection()
        text = selection_text(self.textCursor())
        if data.text() != text:
            data.clear()
            data.setText(text)
        return data


class TermPopup(QWidget):
    pin = Signal(object)
    follow_up = Signal(object)
    closed = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setAccessibleName("词语解释")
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
        self.title.setTextFormat(Qt.PlainText)
        self.title.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.title.setObjectName("sdd-term-title")
        self.title.setStyleSheet(f"font-size:16px; font-weight:bold; color:{theme.INK_HEX};"
                                 f" border-bottom: 2px solid {theme.GLOSS_HEX}; padding-bottom: 1px;")
        self.title.setWordWrap(True)
        head.addWidget(self.title, 0, Qt.AlignVCenter)
        head.addStretch(1)
        self.b_x = IconButton("sdd-term-close", "close", "关闭解释", "", "Esc", size=26, icon_px=14)
        self.b_x.clicked.connect(self.closed.emit)
        head.addWidget(self.b_x, 0, Qt.AlignTop)
        lay.addLayout(head)
        self.brief = QLabel()
        self.brief.setTextFormat(Qt.PlainText)
        self.brief.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.brief.setObjectName("sdd-term-brief")
        self.brief.setWordWrap(True)
        lay.addWidget(self.brief)
        from PySide6.QtWidgets import QFrame
        rule = QFrame()
        rule.setObjectName("sdd-term-rule")
        rule.setFixedHeight(1)
        lay.addWidget(rule)
        self.detail = _TermBrowser()
        self.detail.setObjectName("sdd-term-detail")
        self.detail.setMinimumHeight(60)
        self.detail.setMaximumHeight(260)
        self.detail.setOpenExternalLinks(True)
        self.detail.document().setDocumentMargin(2)
        lay.addWidget(self.detail)
        row = QHBoxLayout()
        row.setContentsMargins(0, 2, 4, 0)
        row.setSpacing(6)
        self.b_pin = IconButton("sdd-term-pin", "pin", "钉到画布", "", "P", size=30, icon_px=16, checkable=True)
        self.b_pin.clicked.connect(lambda: self.pin.emit(self.term))
        self.b_ask = IconButton("sdd-term-ask", "ask", "追问", "", "Enter", primary=True, size=30, icon_px=16)
        self.b_ask.clicked.connect(lambda: self.follow_up.emit(self.term))
        row.addStretch(1)
        row.addWidget(self.b_pin)
        row.addWidget(self.b_ask)
        lay.addLayout(row)
        self.term = None

    def set_pinned(self, pinned: bool):
        """已钉：图钉保持按下态（强调色），再点就跳到那个节点，不会重复钉。"""
        from .icons import tooltip
        self.b_pin.setChecked(pinned)
        name = "已钉 · 去画布" if pinned else "钉到画布"
        self.b_pin.setAccessibleName(name)
        self.b_pin.setToolTip(tooltip(name, "", "P"))

    def show_term(self, term, pos: QPoint, pinned=False, anchor: QRect = None, avoid=()):
        """pos：词的左下角（弹窗默认放在它下面）；anchor：词的矩形（下面放不下时翻到词上方）；
        avoid：不能盖住的矩形（工具条、状态条）。"""
        self.term = term
        self.title.setText(term.text)
        self.brief.setText(term.brief or "")
        self.brief.setVisible(bool(term.brief))
        self.set_pinned(pinned)
        self.set_detail(term.detail or "生成解释中…", reset=True)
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

    def set_detail(self, md, *, reset=False):
        from PySide6.QtGui import QFontInfo
        from .mathtex import apply_markdown
        # 弹窗第一次显示前视口还没有宽度：按固定宽度算排版，否则高度会被算成一行（解释被挤成一条缝）
        lm = self.layout().contentsMargins()
        vw = self.width() - lm.left() - lm.right() - 2 * self.detail.frameWidth() - 14
        doc = self.detail.document()
        cursor = self.detail.textCursor()
        anchor, pos = (0, 0) if reset else (cursor.anchor(), cursor.position())
        bar = self.detail.verticalScrollBar()
        scroll = 0 if reset else bar.value()
        at_end = not reset and bar.maximum() > 0 and scroll == bar.maximum() and anchor == pos
        doc.setDefaultFont(self.detail.font())
        apply_markdown(doc, md, QFontInfo(self.detail.font()).pixelSize(), theme.INK,
                       max(2.0, self.devicePixelRatioF()), max_w=max(120, vw) - 8)
        # 最后一段的段后距是给"下一段"留的；它后面已经没有正文了，留着就是按钮上方空出的一截
        from PySide6.QtGui import QTextCursor as _TC
        tail = _TC(doc.lastBlock())
        fmt = tail.blockFormat()
        if fmt.bottomMargin() > 0:
            fmt.setBottomMargin(0)
            tail.setBlockFormat(fmt)
        self.detail.document().setTextWidth(max(120, vw))
        doc_h = self.detail.document().size().height() + 6     # 文档高度已含边距：只留一点余量，正文下面不空一截
        # 放得下就不要滚动条（否则视口窄 8px，正文多折一行，滚动条就真的"需要"了——短解释也顶着一根滚动条）
        self.detail.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff if doc_h <= 260 else Qt.ScrollBarAsNeeded)
        self.detail.setFixedHeight(int(max(60, min(260, doc_h))))
        self.adjustSize()
        last = doc.characterCount() - 1
        cursor.setPosition(min(anchor, last))
        cursor.setPosition(min(pos, last), QTextCursor.KeepAnchor)
        self.detail.setTextCursor(cursor)
        bar.setValue(bar.maximum() if at_end else scroll)
        p = self.parent()
        if self.isVisible() and p is not None and self.geometry().bottom() > p.height() - 8:
            self.move(self.x(), max(8, p.height() - self.height() - 8))   # 流式变高时不掉出屏幕


class Toolbar(QWidget):
    """划线工具条：[冻结|跟随] · 阈值滑块 · 历史 · 上画布 · 关闭。全部是图标，名字和快捷键在提示里。
    滑块两端不写字：划线本身就是读数，拖一下就知道方向；"划出几个 / 共几个"放在滑块的提示里。"""
    THRESHOLD_TIP = "困惑阈值（[ ]）\n← 划更多　→ 划更少"

    def __init__(self, parent, threshold):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setAccessibleName("划线工具条")
        self.setAttribute(Qt.WA_StyledBackground)
        theme.styled(self, "panel", lambda: "QSlider#sdd-gloss-threshold { min-height: 22px; }")
        h = QHBoxLayout(self)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(4)
        # 互斥的一对放进同一条底槽（分段控件）：选中 = 浅一档的底，不用强调色铺满——强调色留给"动作"
        from PySide6.QtWidgets import QFrame
        self.mode_box = QFrame()
        self.mode_box.setProperty("role", "segment")
        self.b_freeze = IconButton("sdd-gloss-freeze", "freeze", "冻结画面", "屏幕定格在框选那一刻",
                                   checkable=True, size=26, icon_px=15, segment=True)
        self.b_live = IconButton("sdd-gloss-follow", "follow", "跟随屏幕",
                                 "只有划线能点，其余点击穿透；滚动后自动重新划线", checkable=True,
                                 size=26, icon_px=15, segment=True)
        self.mode_group = QButtonGroup(self)
        self.mode_group.setExclusive(True)
        self.mode_group.addButton(self.b_freeze)
        self.mode_group.addButton(self.b_live)
        self.b_freeze.setChecked(True)
        pair = QHBoxLayout(self.mode_box)
        pair.setContentsMargins(2, 2, 2, 2)
        pair.setSpacing(2)
        pair.addWidget(self.b_freeze)
        pair.addWidget(self.b_live)
        h.addWidget(self.mode_box)
        self.sep_mode = _vsep()
        h.addWidget(self.sep_mode)
        h.addSpacing(6)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setObjectName("sdd-gloss-threshold")
        self.slider.setAccessibleName("困惑阈值")
        self.slider.setAccessibleDescription("往左划更多，往右划更少")
        self.slider.setRange(0, 100)
        self.slider.setValue(int(threshold * 100))
        self.slider.setFixedWidth(112)
        self.slider.setFocusPolicy(Qt.StrongFocus)
        self.slider.setToolTip(self.THRESHOLD_TIP)
        h.addWidget(self.slider)
        h.addSpacing(6)
        h.addWidget(_vsep())
        self.b_history = IconButton("sdd-gloss-history", "history", "划线历史", "", "H", size=30)
        h.addWidget(self.b_history)
        self.b_canvas = IconButton("sdd-gloss-tocanvas", "toCanvas", "整图上画布",
                                   "整张图跟着鼠标放到画布上提问", "C", size=30)
        h.addWidget(self.b_canvas)
        self.b_close = IconButton("sdd-gloss-close", "close", "关闭划线", "", "Esc", size=30)
        h.addWidget(self.b_close)

    def set_count(self, n=None, total=None):
        """划出几个 / 共几个：不占工具条的位置，悬停滑块时看。n=None：还没有结果。"""
        extra = f"\n划出 {n} / {total}" if n is not None else ""
        self.slider.setToolTip(self.THRESHOLD_TIP + extra)

    def set_viewer(self, on: bool):
        """回看旧图：冻结/跟随没有意义——整段藏起来，而不是留两个灰掉的按钮。"""
        for w in (self.mode_box, self.b_freeze, self.b_live, self.sep_mode):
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
        if capture_id not in self.store.captures:
            raise FileNotFoundError("找不到这张截图的记录")
        self.img = QPixmap(self.store.capture_path(capture_id))
        if self.img.isNull():
            raise FileNotFoundError("原截图已移走或无法读取")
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
        app.explanations.progress.connect(self._on_progress)
        app.explanations.finished.connect(self._on_explained)
        self._detail_timer = QTimer(self, interval=65, singleShot=True, timeout=self._flush_detail)
        self._last_sig = None
        self._stable = 0

        self.setObjectName("sdd-gloss-overlay")
        self.setAccessibleName("划线蒙版")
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
        self.status.setTextFormat(Qt.PlainText)
        self.status.setStyleSheet(f"background: {theme.SURFACE_RGBA}; color:{theme.INK_HEX}; border-radius: 11px;"
                                  f" padding: 3px 12px; border: 1px solid {theme.LINE_RGBA}; font-size: 12px;")
        self.status.hide()
        self._status_timer = QTimer(self, singleShot=True, timeout=self._hide_status)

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
        self._status_timer.stop()
        self.status.setText(text)
        self._place_status()
        self.status.show()
        self.status.raise_()
        if ms:
            self._status_timer.start(ms)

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
        cancel_analysis(self.store, self._task, self.gloss, "被新的分析取代")
        self._seq += 1
        seq = self._seq
        self.gloss = self.store.add_gloss(self.capture_id)
        self.toolbar.set_count()
        self._set_status("分析中…")
        self.update()
        self._update_mask()

        def done(g):
            self.app.canvas.request_save()
            if seq != self._seq or self.stale:  # 过期结果（已有更新的分析或画面又变了）：只进历史，不显示
                return
            self.stale = False
            self.status.hide()
            self._update_count()
            self._update_mask()
            self.update()

        def fail(msg):
            self.app.canvas.request_save()
            if seq != self._seq:
                return
            self.toolbar.set_count()
            self._set_status("划线失败：" + msg[:80])
            self._update_mask()

        self._task = analyze(self.store, self.app.client(), self.settings, self.capture_id, self.gloss, done, fail)

    def _update_count(self):
        if not self.gloss:
            return
        n = len(self.visible())
        total = len(self.gloss.terms)
        self.toolbar.set_count(n, total)

    def _on_threshold(self, v):
        self.settings.threshold = v / 100
        self._update_count()
        self._update_mask()
        self.update()

    # ------------------------------------------------------------ 冻结 / 跟随
    def set_live(self, on):
        if self.viewer or (on == self.live and self.toolbar.b_live.isChecked() == on):
            return
        if not on:
            # 从同一次整屏截图取出冻结区域，不能把前一轮的图贴到新桌面上。
            frozen = grab_screen(self.screen_)
            img = crop_logical(frozen, self.region)
            if img.isNull():
                on = True
                self._set_status("暂时无法冻结屏幕，请重试", 2400)
        self.live = on
        for b, v in ((self.toolbar.b_live, on), (self.toolbar.b_freeze, not on)):
            b.blockSignals(True)
            b.setChecked(v)
            b.blockSignals(False)
        self.popup.hide()
        if on:
            self._last_sig = self._signature(self.img.toImage())
            self._stable = 0
            self._watch.start()
        else:
            self._watch.stop()
            self.frozen = frozen
            if self.stale or self._changed(self._signature(img), self._signature(self.img.toImage())):
                self._analyze_frame(img)
            else:
                self.img = QPixmap.fromImage(img)
        self._update_mask()
        self.update()

    def _grab_region(self) -> QImage:
        r = self.region
        img = self.screen_.grabWindow(0, r.x(), r.y(), r.width(), r.height()).toImage()
        img.setDevicePixelRatio(1.0)
        return img

    def _analyze_frame(self, img):
        src = self.region.translated(self.screen_.geometry().topLeft())
        cap = self.store.add_capture_png(image_png(img), img.width(), img.height(), src.getRect())
        self.stale = False
        self.run_analysis(cap.id)

    @staticmethod
    def _signature(img: QImage):
        if img is None or img.isNull():
            return None
        # RGB888 和 RGB32 的采样/灰度转换走不同的 Qt 路径，同一帧可能被误判为滚动。
        # 桌面截图本来就是 32 位，只需在 48×48 的小图上统一格式。
        if img.depth() != 32:
            img = img.convertToFormat(QImage.Format_RGB32)
        sample = img.scaled(48, 48, Qt.IgnoreAspectRatio, Qt.FastTransformation)
        sig = sample.convertToFormat(QImage.Format_RGB32).convertToFormat(QImage.Format_Grayscale8)
        return bytes(sig.constBits())[: 48 * 48]

    @staticmethod
    def _changed(current, previous):
        if previous is None:
            return True
        return sum(abs(a - b) for a, b in zip(current[::3], previous[::3])) > 2 * len(current) / 3

    def _poll_live(self):
        if not self.live:
            return
        img = self._grab_region()
        sig_b = self._signature(img)
        if sig_b is None:
            return
        if self._changed(sig_b, self._last_sig):
            self._last_sig = sig_b
            # 画面在变（滚动中）：作废并取消在途分析——它们分析的是旧画面，晚到的结果不能再画上来
            if not self.stale:
                cancel_analysis(self.store, self._task, self.gloss, "画面已变化，已取消")
                self.app.canvas.request_save()
                self._seq += 1
                self.stale = True
                self.popup.hide()
                self.status.hide()
                self.hover = None
                self.toolbar.set_count()
                self._update_mask()
                self.update()
            self._stable = 0
            return
        if self.stale:
            self._stable += 1
            if self._stable >= 2:
                self._stable = 0
                self._last_sig = sig_b
                self._analyze_frame(img)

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
        pinned = self.store.pinned_terms(self.capture_id)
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
            if (t.text.strip(), t.brief.strip()) in pinned:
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
        self._detail_timer.stop()
        r = self.term_rect(t)
        avoid = [self.toolbar.geometry().adjusted(-4, -4, 4, 4)]
        if self.status.isVisible():
            avoid.append(self.status.geometry())
        self.popup.show_term(t, QPoint(int(r.left()), int(r.bottom() + 8)),
                             pinned=self.store.pinned_node(self.capture_id, t.text, t.brief) is not None,
                             anchor=r.toAlignedRect(), avoid=avoid)
        self._update_mask()
        self.update()
        if not t.detail:
            self._explain(t)

    def _explain(self, t):
        text = self.app.explanations.request(self.gloss, t)
        if text and self.popup.isVisible() and self.popup.term is t:
            self._set_detail(text)

    def _showing_key(self):
        t = self.popup.term
        if t and self.popup.isVisible():
            return self.store.explanation_key(self.capture_id, t.text, t.brief)
        return None

    def _set_detail(self, text):
        self.popup.set_detail(text)
        self._update_mask()

    def _on_progress(self, key):
        if not self._detail_timer.isActive() and self._showing_key() == key:
            self._detail_timer.start()

    def _flush_detail(self):
        job = self.app.explanations.pending.get(self._showing_key())
        if job:
            self._set_detail("".join(job.parts))

    def _on_explained(self, key, text):
        if self._showing_key() == key:
            self._detail_timer.stop()
            self._set_detail(text)
        self.update()

    def _hide_popup(self):
        self.popup.hide()
        self._update_mask()
        self.update()

    def keyPressEvent(self, e):
        if e.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            super().keyPressEvent(e)
            return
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
        self._status_timer.stop()
        self._detail_timer.stop()
        cancel_analysis(self.store, self._task, self.gloss, "蒙版已关闭，已取消")
        self.app.explanations.cancel(keep_pinned=True)
        self._seq += 1
        self.app.canvas.request_save()
        self.closed.emit()
        super().closeEvent(e)

    # ------------------------------------------------------------ 与画布交互
    def _pin(self, term):
        """钉到画布。弹窗保持打开并切到"已钉"状态，词旁边出现小图钉——后果就地可见。重复钉不会产生重复节点。"""
        n = self.store.pin_term(self.gloss, term)
        self.app.canvas.request_save()
        self.app.canvas.sync()
        if self.popup.isVisible() and self.popup.term is term:
            self.popup.set_pinned(True)
        self._update_mask()
        self.update()
        return n

    def _pin_clicked(self, term):
        if term is None:
            return
        node = self.store.pinned_node(self.capture_id, term.text, term.brief)
        if node is not None:
            self._go_to_node(node)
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
