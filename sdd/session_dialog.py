"""Agent 会话对话框（0.5.0）：把 tmux / psmux 里的交互式 Claude / Codex 放到画布上。

两种方式，一个对话框：
- 新建：选 Claude 或 Codex（两个大按钮，本机没装的置灰），选工作目录，会话名可留空；
- 接入已有：输入 / 选择会话名（下拉里列出本机正在运行的会话，并标出哪些里面在跑 Agent）；
  会话里有多个窗格时再选窗格。
阻塞的部分（列会话、启动 Agent、核对进程）都在工作线程里，界面不卡；成功后对话框关闭，
由画布把会话头放到右键的位置并选中链尾，可以直接打字。"""
from __future__ import annotations

import os
from datetime import datetime

from PySide6.QtCore import QSize, Qt, QTimer, Signal
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QSizePolicy, QToolButton, QVBoxLayout,
                               QWidget)

from . import theme
from .i18n import tr
from .icons import icon
from .qtutil import run_task


def fill_start_combo(combo, rows, existing=False, times=(), query=""):
    """Keep each option's original transcript index when the visible list is filtered."""
    combo.clear()
    tokens = query.casefold().split()
    if not tokens:
        combo.addItem(tr("全部{what}（{n} 轮）").format(what=tr("补入") if existing else tr("导入"), n=len(rows)), 0)
    for i, (prompt, answer) in enumerate(rows):
        if i == 0 and not tokens:
            continue
        stamp = datetime.fromtimestamp(times[i]).strftime("%Y-%m-%d %H:%M") if i < len(times) and times[i] else ""
        label = tr("第 {n} 轮").format(n=i + 1)
        if stamp:
            label += f" · {stamp}"
        haystack = f"{label} {prompt} {answer}".casefold()
        if all(token in haystack for token in tokens):
            preview = " ".join(prompt.split())
            combo.addItem(f"{label} · {preview[:42]}{'…' if len(preview) > 42 else ''}", i)
            combo.setItemData(combo.count() - 1, prompt[:700], Qt.ToolTipRole)
    if not tokens:
        combo.addItem(tr("不导入") + ("" if existing else tr("，只从现在开始（跳过已有 {n} 轮）").format(n=len(rows))), -1)
    if not combo.count():
        combo.addItem(tr("没有匹配的轮次"), -1)
    combo.setCurrentIndex(0)


class HistoryStartPicker(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.preview = {}
        self.search = QLineEdit()
        self.search.setAccessibleName(tr("搜索会话历史"))
        self.search.setPlaceholderText(tr("搜索提问、回答、轮次或时间"))
        self.search.setClearButtonEnabled(True)
        self.combo = QComboBox()
        self.combo.setAccessibleName(tr("从哪一轮开始导入"))
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.search)
        layout.addWidget(self.combo)
        self.search.textChanged.connect(self.filter)

    def load(self, preview):
        self.preview = preview
        self.search.clear()
        self.filter("")

    def filter(self, text):
        fill_start_combo(self.combo, self.preview.get("rows", []), self.preview.get("existing", False),
                         self.preview.get("times", ()), text)


class SessionDialog(theme.Dialog):
    placed = Signal(object)          # 会话头节点

    def __init__(self, manager, settings, preset_session: str = "", parent=None):
        super().__init__(parent)
        self.m = manager
        self.s = settings
        self.head = None
        self._task = None
        self.setWindowTitle(tr("说的道理 · Agent 会话"))
        self.setObjectName("sdd-session-dialog")
        theme.styled(self, "dialog", lambda: f"""
QToolButton[mode="true"], QToolButton[agent="true"] {{ background: transparent; color: {theme.MUTED_HEX};
  border: 1px solid {theme.LINE_RGBA}; border-radius: 10px; padding: 8px 12px; }}
QToolButton[mode="true"]:checked, QToolButton[agent="true"]:checked {{ background: {theme.rgba('accent', 60)};
  color: {theme.INK_HEX}; border: 2px solid {theme.ACCENT_HEX}; }}
QToolButton[mode="true"]:focus, QToolButton[agent="true"]:focus {{ border: 2px solid {theme.FOCUS_HEX}; }}
QToolButton:disabled {{ color: {theme.rgba('muted', 90)}; }}""")
        self.setMinimumWidth(460)
        lay = self.chrome(tr("Agent 会话"), spacing=10)

        # ---- 方式：新建 / 接入
        row = QHBoxLayout()
        self.b_new = self._big("sdd-session-mode-new", "terminal", tr("新建会话"), tr("在新的 tmux/psmux 会话里启动"),
                               "mode")
        self.b_attach = self._big("sdd-session-mode-attach", "sync", tr("接入已有"), tr("接入已经在跑 Agent 的会话"),
                                  "mode")
        g = QButtonGroup(self)
        g.setExclusive(True)
        for b in (self.b_new, self.b_attach):
            g.addButton(b)
            row.addWidget(b, 1)
        lay.addLayout(row)

        # ---- 新建
        self.page_new = QWidget()
        f = QFormLayout(self.page_new)
        f.setContentsMargins(0, 0, 0, 0)
        agents = QHBoxLayout()
        self.b_claude = self._big("sdd-session-claude", "spark", "Claude", tr("交互式 Claude Code"), "agent")
        self.b_codex = self._big("sdd-session-codex", "spark", "Codex", tr("交互式 Codex CLI"), "agent")
        ga = QButtonGroup(self)
        ga.setExclusive(True)
        for b in (self.b_claude, self.b_codex):
            ga.addButton(b)
            agents.addWidget(b, 1)
        f.addRow("Agent", agents)
        wd = QHBoxLayout()
        self.workdir = QLineEdit(getattr(settings, "agent_workdir", "") or os.path.expanduser("~"))
        self.workdir.setObjectName("sdd-session-workdir")
        self.workdir.setAccessibleName(tr("工作目录"))
        b_pick = QPushButton(tr("选择…"))
        b_pick.setObjectName("sdd-session-pickdir")
        b_pick.setAccessibleName(tr("选择工作目录"))
        b_pick.clicked.connect(self._pick_dir)
        wd.addWidget(self.workdir, 1)
        wd.addWidget(b_pick)
        f.addRow(tr("工作目录"), wd)
        self.name = QLineEdit()
        self.name.setObjectName("sdd-session-name")
        self.name.setPlaceholderText(tr("自动"))
        f.addRow(tr("会话名"), self.name)
        lay.addWidget(self.page_new)

        # ---- 接入
        self.page_attach = QWidget()
        f = QFormLayout(self.page_attach)
        f.setContentsMargins(0, 0, 0, 0)
        self.session = QComboBox()
        self.session.setObjectName("sdd-session-target")
        self.session.setEditable(True)
        self.session.setAccessibleName(tr("tmux / psmux 会话名"))
        self.session.lineEdit().setPlaceholderText(tr("会话名，例如 work"))
        self.session.setEditText(preset_session)
        f.addRow(tr("会话"), self.session)
        self.pane = QComboBox()
        self.pane.setObjectName("sdd-session-pane")
        self.pane_label = QLabel(tr("窗格"))
        f.addRow(self.pane_label, self.pane)
        self.history_picker = HistoryStartPicker()
        self.start = self.history_picker.combo
        self._history_preview = None
        self.start.setObjectName("sdd-session-start")
        self.start.setAccessibleName(tr("从哪一轮开始导入"))
        self.start.setToolTip(tr("从哪一轮开始放到画布上"))
        self.start_label = QLabel(tr("导入历史"))
        f.addRow(self.start_label, self.history_picker)
        self._show_start(False)
        self.pane.currentIndexChanged.connect(lambda _i: self._load_history())
        lay.addWidget(self.page_attach)

        # ---- 状态 + 按钮
        self.status = QLabel()
        self.status.setObjectName("sdd-session-status")
        self.status.setWordWrap(True)
        self.status.setProperty("role", "muted")
        lay.addWidget(self.status)
        btns = QHBoxLayout()
        btns.addStretch(1)
        self.b_cancel = QPushButton(tr("取消"))
        self.b_cancel.clicked.connect(self.reject)
        self.b_ok = QPushButton(icon("terminal", theme.ON_ACCENT), tr("放到画布"))
        self.b_ok.setObjectName("primary")
        self.b_ok.setDefault(True)
        self.b_ok.clicked.connect(self.go)
        btns.addWidget(self.b_cancel)
        btns.addWidget(self.b_ok)
        lay.addLayout(btns)

        self.b_new.toggled.connect(self._mode)
        self.b_attach.toggled.connect(self._mode)
        self.b_claude.toggled.connect(self._update_ok)
        self.b_codex.toggled.connect(self._update_ok)
        self.session.editTextChanged.connect(lambda _t: self._probe_timer.start())
        self._probe_timer = QTimer(self, singleShot=True, interval=350, timeout=self._probe)

        self._fill_agents()
        (self.b_attach if preset_session else self.b_new).setChecked(True)
        self._mode()
        self._list_sessions()

    # ------------------------------------------------------------ 外观
    def _big(self, name, ic, text, tip, kind) -> QToolButton:
        b = QToolButton()
        b.setObjectName(name)
        b.setProperty(kind, True)
        b.setCheckable(True)
        b.setIcon(icon(ic))
        b.setIconSize(QSize(20, 20))
        b.setText(text)
        b.setToolTip(tip)
        b.setAccessibleName(text)
        b.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        b.setFocusPolicy(Qt.StrongFocus)
        b.setMinimumHeight(42)
        b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)     # 并排的两个一样宽
        return b

    def _fill_agents(self):
        """本机找得到的 Agent 才可选；默认选第一个可用的（已登录优先）。"""
        from .agents import REGISTRY, candidate_paths
        ok = {}
        for kind, b in (("claude", self.b_claude), ("codex", self.b_codex)):
            info = REGISTRY.infos.get(kind)
            path = info.path if info is not None and getattr(info, "path", "") else ""
            if not path:
                path = next((c for c in candidate_paths(kind) if os.path.isfile(c)), "")
            ok[kind] = bool(path)
            b.setEnabled(bool(path))
            label = info.label() if info is not None else (tr("已找到") if path else tr("本机没有找到"))
            b.setToolTip(f"{b.toolTip()}\n{label}" if path else tr("本机没有找到这个命令"))
        for kind, b in (("claude", self.b_claude), ("codex", self.b_codex)):
            if ok[kind]:
                b.setChecked(True)
                break

    def _mode(self, *_):
        new = self.b_new.isChecked()
        self.page_new.setVisible(new)
        self.page_attach.setVisible(not new)
        self.b_ok.setText(tr("启动") if new else tr("接入"))
        self._update_ok()
        self.adjustSize()

    def _update_ok(self, *_):
        if self._task is not None:
            self.b_ok.setEnabled(False)
            return
        if self.b_new.isChecked():
            self.b_ok.setEnabled(self.b_claude.isChecked() or self.b_codex.isChecked())
        else:
            self.b_ok.setEnabled(bool(self.session.currentText().strip()))

    def _pick_dir(self):
        d = QFileDialog.getExistingDirectory(self, tr("选择工作目录"), self.workdir.text())
        if d:
            self.workdir.setText(d)

    def say(self, text, error=False):
        self.status.setProperty("role", "error" if error else "muted")
        self.status.setText(text)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    # ------------------------------------------------------------ 接入：列会话、列窗格
    def _list_sessions(self):
        def done(rows):
            cur = self.session.currentText()
            self.session.blockSignals(True)
            self.session.clear()
            for name, kind in rows:
                tag = {"claude": "Claude", "codex": "Codex"}.get(kind, "")
                self.session.addItem(icon("terminal") if kind else icon("more"),
                                     f"{name}" + (f"   · {tag}" if tag else ""), name)
            self.session.setEditText(cur or (next((n for n, k in rows if k), "") if not self.b_new.isChecked() else ""))
            self.session.blockSignals(False)
            if not rows:
                self.say(tr("没有正在运行的 tmux/psmux 会话"))
            self._probe()

        def fail(msg):
            from .sessions import split_msg
            self.say(split_msg(msg)[1], error=True)
        run_task(lambda *_: self.m.list_sessions(), done, fail)

    def _session_name(self) -> str:
        i = self.session.currentIndex()
        txt = self.session.currentText().strip()
        if i >= 0 and self.session.itemText(i) == txt and self.session.itemData(i):
            return self.session.itemData(i)
        return txt.split("   ·")[0].strip()

    def _show_start(self, on: bool):
        self.history_picker.setVisible(on)
        self.start_label.setVisible(on)

    def _load_history(self):
        """列出所选窗格里已有的轮次，供选择从哪一轮开始导入。"""
        self.start.clear()
        self._history_preview = None
        self._show_start(False)
        name = self._session_name()
        if not name or self.b_new.isChecked() or not self.pane.count():
            return
        pane = self.pane.currentData() or ""
        key = (name, pane)

        def done(res):
            if key != (self._session_name(), self.pane.currentData() or ""):
                return
            self.start.clear()
            self._history_preview = res
            rows = res["rows"]
            if res.get("existing"):
                self.start_label.setText(tr("补入更早的历史"))
            else:
                self.start_label.setText(tr("导入历史"))
            if not rows:
                if res.get("existing"):
                    self.say(tr("已在画布上，历史都在链上"))
                return
            self.history_picker.load(res)
            self._show_start(True)
            src = tr("Agent 保存的会话记录") if res["source"] == "transcript" else tr("终端回滚")
            self.say((tr("已在画布上 · ") if res.get("existing") else "") + tr("{n} 轮（{src}）").format(n=len(rows), src=src)
                     + (f" · {res['note']}" if res.get("note") else ""))
            self.adjustSize()

        from .sessions import tagged
        run_task(tagged(lambda *_: self.m.history(name, pane)), done, lambda _m: None)

    def _probe(self):
        self._update_ok()
        name = self._session_name()
        self.start.clear()
        self._show_start(False)
        self.pane.clear()
        self.pane.setVisible(False)
        self.pane_label.setVisible(False)
        if not name or self.b_new.isChecked():
            return

        def done(found):
            if name != self._session_name():
                return
            agents = [(p, k, why) for p, k, why in found if k]
            for p, k, why in found:
                tag = {"claude": "Claude", "codex": "Codex"}.get(k, "")
                self.pane.addItem(icon("terminal") if k else icon("more"),
                                  f"{p.window}.{p.pane}  {p.pane_id}  {tag or p.command}", f"{p.window}.{p.pane}")
            if agents:
                self.pane.setCurrentIndex(next(i for i, t in enumerate(found) if t[1]))
            many = len(found) > 1
            self.pane.setVisible(many)
            self.pane_label.setVisible(many)
            if not agents:
                self.say(tr("会话「{name}」里没有找到正在运行的 Claude / Codex").format(name=name)
                         + (f"：{found[0][2]}" if len(found) == 1 else ""), error=True)
            elif len(agents) > 1:
                self.say(tr("{n} 个窗格在跑 Agent").format(n=len(agents)))
            else:
                p, k, why = agents[0]
                self.say(tr("{agent} · 窗格 {window}.{pane}").format(agent=k, window=p.window, pane=p.pane))
            self.adjustSize()

        def fail(msg):
            from .sessions import split_msg
            if name == self._session_name():
                self.say(split_msg(msg)[1], error=True)
        from .sessions import tagged
        run_task(tagged(lambda *_: self.m.probe(name)), done, fail)

    # ------------------------------------------------------------ 放到画布
    def go(self):
        if self._task is not None:
            return
        if self.b_new.isChecked():
            kind = "claude" if self.b_claude.isChecked() else "codex"
            wd = os.path.expanduser(self.workdir.text().strip() or "~")
            name = self.name.text().strip()
            self.say(tr("正在启动 {agent}…（目录信任等提示请在终端里确认）").format(agent=kind.capitalize()))
            prepare = (lambda: self.m.prepare_create(kind, wd, name))
        else:
            name = self._session_name()
            pane = self.pane.currentData() if self.pane.isVisible() else ""
            self.say(tr("正在核对「{name}」…").format(name=name))
            prepare = (lambda: self.m.prepare_attach(name, pane or ""))
        start = self.start.currentData() if not self.b_new.isChecked() and self.start.count() else -1
        preview = self._history_preview
        if start is None:
            start = -1
        self._task = True
        self._update_ok()
        self.setCursor(Qt.BusyCursor)

        def done(head):
            self._task = None
            self.unsetCursor()
            self.head = head
            if start >= 0 and head.session_id:
                self.m.import_history(head.session_id, start, preview=preview)
            self.placed.emit(head)
            self.accept()

        def fail(msg):
            self._task = None
            self.unsetCursor()
            self.say(msg, error=True)
            self._update_ok()
        self._task = self.m.run_async(prepare, done, fail)
