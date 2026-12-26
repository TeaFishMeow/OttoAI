"""画布内搜索。只检索本机的问答，确认后才移动画布。"""
from __future__ import annotations

import re
import time

from PySide6.QtCore import QAbstractListModel, QEvent, QModelIndex, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QTextLayout
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QListView, QVBoxLayout, QWidget
from shiboken6 import isValid

from . import theme
from .icons import IconButton, icon
from .mathtex import extract, preview_text


def _excerpt(text, terms):
    """截取命中处附近的一小段。长回答的开头常常与所找的词无关。"""
    folded = text.casefold()
    start = min((pos for term in terms if (pos := folded.find(term)) >= 0), default=0)
    start = max(0, start - 14)
    end = start + 220
    # Never feed a partial TeX expression to the preview formatter.
    if start or end < len(text):
        for a, b, _, _ in extract(text):
            if a < start < b:
                start = a
            if a < end < b:
                end = b
    return ("…" if start else "") + preview_text(text[start:end])[:220]


class Results(QAbstractListModel):
    def __init__(self, parent):
        super().__init__(parent)
        self.rows = []
        self.terms = []
        self.pattern = None
        self._summaries = {}

    def search(self, nodes, query):
        terms = list(dict.fromkeys(query.casefold().split()))
        rows = []
        for n in nodes:
            if not n.prompt and not n.answer:
                continue
            if terms:
                prompt, answer = n.prompt.casefold(), n.answer.casefold()
                if not all(t in prompt or t in answer for t in terms):
                    continue
            rows.append(n)
        self.beginResetModel()
        self.terms = terms
        self.pattern = re.compile("|".join(map(re.escape, terms)), re.I) if terms else None
        self._summaries.clear()
        self.rows = sorted(rows, key=lambda n: n.created, reverse=True)
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        n = self.rows[index.row()]
        if role == Qt.UserRole:
            return n.id
        D = theme.ListItemDelegate
        if role not in (Qt.DisplayRole, D.PRIMARY, D.META, D.CORNER):
            return None
        if n.id not in self._summaries:
            title = _excerpt(n.prompt, self.terms) or "（只有图）"
            self._summaries[n.id] = title, _excerpt(n.answer, self.terms), short_when(n.created)
        title, meta, stamp = self._summaries[n.id]
        if role == D.PRIMARY:
            return title
        if role == D.META:
            return meta or "\u00a0"           # 每行都是两行高：列表用的是统一行高
        if role == D.CORNER:
            return stamp
        return f"{title}\n{meta}" if meta else title


short_when = theme.corner_time          # 列表角落里的时间：和画布卡片同一种写法


class FindDelegate(theme.ListItemDelegate):
    def draw_label(self, painter, rect, text, index):
        pattern = index.model().pattern
        if not pattern or not pattern.search(text):
            return super().draw_label(painter, rect, text, index)
        layout = QTextLayout(text, painter.font())
        spans = []
        for match in pattern.finditer(text):
            span = QTextLayout.FormatRange()
            span.start = len(text[:match.start()].encode("utf-16-le")) // 2
            span.length = len(match.group().encode("utf-16-le")) // 2
            span.format.setBackground(theme.color("accent", 62))
            span.format.setForeground(theme.INK)
            spans.append(span)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(rect.width())
        layout.endLayout()
        layout.draw(painter, QPointF(rect.x(), rect.center().y() - line.height() / 2), spans)


class FindPanel(QWidget):
    chosen = Signal(str, str)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.setObjectName("panel")
        self.setAccessibleName("查找画布节点")
        self.setAttribute(Qt.WA_StyledBackground)
        theme.styled(self, "panel", lambda: f"QWidget#panel{{background:{theme.SURFACE_SOLID};}}"
                                          "QListView{background:transparent;border:none;outline:none;}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 8)
        layout.setSpacing(6)
        header = QHBoxLayout()
        self.edit = QLineEdit()
        self.edit.setObjectName("sdd-find-input")
        self.edit.setAccessibleName("搜索提问与回答")
        self.edit.setPlaceholderText("搜索")
        self.edit.setToolTip("搜索提问与回答；空格分隔 = 同时满足")
        self.edit.setClearButtonEnabled(True)
        self.edit.addAction(icon("search", theme.MUTED), QLineEdit.LeadingPosition)
        self.edit.installEventFilter(self)
        header.addWidget(self.edit, 1)
        self.count = QLabel()
        self.count.setProperty("role", "muted")
        header.addWidget(self.count)
        close = IconButton("sdd-find-close", "close", "关闭搜索", "", "Esc", size=28, icon_px=16)
        close.clicked.connect(self.dismiss)
        header.addWidget(close)
        layout.addLayout(header)
        self.list = QListView()
        self.list.setAccessibleName("搜索结果")
        self.list.setUniformItemSizes(True)
        self.list.setMouseTracking(True)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListView.ScrollPerPixel)
        self.list.setItemDelegate(FindDelegate(self.list))
        self.results = Results(self.list)
        self.list.setModel(self.results)
        self.list.clicked.connect(self._choose)
        layout.addWidget(self.list)
        self._refresh = QTimer(self, singleShot=True, interval=75, timeout=self._search)
        self.edit.textChanged.connect(lambda: self._refresh.start())
        self._return_focus = None
        self._composing = False
        self.hide()

    def open(self, selected=""):
        if not self.isVisible():
            self._return_focus = self.parent().focusWidget()
        if selected:
            self.edit.setText(selected)
        self.show()
        self.raise_()
        self._search()
        self.edit.setFocus()
        self.edit.selectAll()

    def reposition(self):
        canvas = self.parent()
        top = canvas.toolbar.geometry().bottom() + 12
        width = max(0, min(520, canvas.width() - 32))
        height = min(canvas.height() - top - 16, 64 + max(0, self.list.sizeHintForRow(0)) * min(len(self.results.rows), 6))
        self.setGeometry((canvas.width() - width) // 2, top, width, max(56, height))

    def dismiss(self):
        self._refresh.stop()
        self.hide()
        if self._return_focus is not None and isValid(self._return_focus) and self._return_focus.isVisible():
            self._return_focus.setFocus()
        else:
            self.parent().view.setFocus()
        self._return_focus = None

    def _search(self):
        self._refresh.stop()
        self.results.search(self.parent().store.nodes.values(), self.edit.text())
        count = len(self.results.rows)
        self.count.setText("" if count else "无匹配")
        self.count.setVisible(not count)
        self.list.setVisible(bool(count))
        self.list.setCurrentIndex(self.results.index(0))
        self.list.scrollToTop()
        self.reposition()

    def _choose(self, index):
        if self._refresh.isActive():
            # 鼠标按下时仍可能是上一次查询的结果，刷新后让用户重新选择。
            self._search()
            return
        if not index.isValid() or self._composing:
            return
        nid = index.data(Qt.UserRole)
        if nid not in self.parent().store.nodes:
            self._search()
            return
        self.dismiss()
        self.chosen.emit(nid, self.edit.text().strip())

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() == QEvent.InputMethod:
            self._composing = bool(event.preeditString())
        elif obj is self.edit and event.type() == QEvent.FocusOut:
            self._composing = False
        elif obj is self.edit and event.type() == QEvent.KeyPress and not self._composing:
            key = event.key()
            if key == Qt.Key_Escape:
                self.dismiss()
                return True
            if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Up, Qt.Key_Down):
                if self._refresh.isActive():
                    self._search()
                index = self.list.currentIndex()
                if key in (Qt.Key_Return, Qt.Key_Enter):
                    self._choose(index)
                elif index.isValid():
                    step = 1 if key == Qt.Key_Down else -1
                    self.list.setCurrentIndex(self.results.index((index.row() + step) % len(self.results.rows)))
                return True
        return super().eventFilter(obj, event)
