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
from .icons import IconButton, icon
from .qtutil import run_task


def fill_start_combo(combo, rows, existing=False, times=(), query=""):
    """从哪一轮开始导入。每项：提示词在前（主角），时间在右端角落（下拉列表里由 ListItemDelegate 画）；
    轮次号和完整日期只用于搜索和提示。筛选后每项仍带原来的轮次序号。"""
    combo.clear()
    tokens = query.casefold().split()
    corner = theme.ListItemDelegate.CORNER

    def add(text, data, tip="", stamp=""):
        combo.addItem(text, data)
        k = combo.count() - 1
        if tip:
            combo.setItemData(k, tip, Qt.ToolTipRole)
        if stamp:
            combo.setItemData(k, stamp, corner)

    if not tokens:
        add("全部补入" if existing else "全部", 0, stamp=f"{len(rows)} 轮")
    for i, (prompt, answer) in enumerate(rows):
        if i == 0 and not tokens:
            continue
        ts = times[i] if i < len(times) and times[i] else 0
        stamp = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M") if ts else ""
        haystack = f"第 {i + 1} 轮 {stamp} {prompt} {answer}".casefold()
        if all(token in haystack for token in tokens):
            preview = " ".join(prompt.split()) or f"第 {i + 1} 轮"
            short = f"{preview[:48]}{'…' if len(preview) > 48 else ''}"
            add(short, i, f"第 {i + 1} 轮" + (f" · {stamp}" if stamp else "") + f"\n{prompt[:700]}",
                theme.corner_time(ts) if ts else "")
    if not tokens:
        add("不导入", -1, "" if existing else f"只从现在开始，跳过已有的 {len(rows)} 轮")
    if not combo.count():
        add("没有匹配的轮次", -1)
    combo.setCurrentIndex(0)


class HistoryStartPicker(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.preview = {}
        self.search = QLineEdit()
        self.search.setAccessibleName("搜索会话历史")
        self.search.setPlaceholderText("搜索")
        self.search.setToolTip("按提问、回答、轮次或日期筛选")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search", theme.MUTED), QLineEdit.LeadingPosition)
        self.combo = QComboBox()
        self.combo.setAccessibleName("从哪一轮开始导入")
        self.combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.combo.setItemDelegate(theme.ListItemDelegate(self.combo))     # 下拉里：提示词在前，时间在右端
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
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
        self.setWindowTitle("说的道理 · Agent 会话")
        self.setObjectName("sdd-session-dialog")
        theme.styled(self, "dialog")
        self.setMinimumWidth(480)
        lay = self.chrome("Agent 会话", spacing=12)

        # ---- 方式：新建 / 接入（分段控件）
        self.b_new = self._seg("sdd-session-mode-new", "terminal", "新建", "在新的 tmux / psmux 会话里启动")
        self.b_attach = self._seg("sdd-session-mode-attach", "sync", "接入", "接入已经在跑 Agent 的会话")
        seg, self._mode_group = theme.segmented((self.b_new, self.b_attach), "sdd-session-mode")
        lay.addWidget(seg)

        # ---- 新建
        self.page_new = QWidget()
        f = theme.form(self.page_new)
        f.setContentsMargins(0, 2, 0, 0)
        self.b_claude = self._seg("sdd-session-claude", "", "Claude", "交互式 Claude Code")
        self.b_codex = self._seg("sdd-session-codex", "", "Codex", "交互式 Codex CLI")
        agents, self._agent_group = theme.segmented((self.b_claude, self.b_codex), "sdd-session-agent")
        self._row(f, "Agent", agents)
        wd = QHBoxLayout()
        wd.setContentsMargins(0, 0, 0, 0)
        wd.setSpacing(6)
        self.workdir = QLineEdit(getattr(settings, "agent_workdir", "") or os.path.expanduser("~"))
        self.workdir.setObjectName("sdd-session-workdir")
        self.workdir.setAccessibleName("工作目录")
        b_pick = IconButton("sdd-session-pickdir", "folder", "选择工作目录", size=theme.FIELD_H, icon_px=17)
        b_pick.clicked.connect(self._pick_dir)
        wd.addWidget(self.workdir, 1)
        wd.addWidget(b_pick)
        self._row(f, "目录", wd)
        self.name = QLineEdit()
        self.name.setObjectName("sdd-session-name")
        self.name.setAccessibleName("会话名")
        self.name.setPlaceholderText("自动")
        self._row(f, "名称", self.name)
        lay.addWidget(self.page_new)

        # ---- 接入
        self.page_attach = QWidget()
        f = theme.form(self.page_attach)
        f.setContentsMargins(0, 2, 0, 0)
        self.session = QComboBox()
        self.session.setObjectName("sdd-session-target")
        self.session.setEditable(True)
        self.session.setAccessibleName("tmux / psmux 会话名")
        self.session.lineEdit().setPlaceholderText("work")
        self.session.setEditText(preset_session)
        self._row(f, "会话", self.session)
        self.pane = QComboBox()
        self.pane.setObjectName("sdd-session-pane")
        self.pane.setAccessibleName("窗格")
        self.pane_label = self._row(f, "窗格", self.pane)
        self.history_picker = HistoryStartPicker()
        self.start = self.history_picker.combo
        self._history_preview = None
        self.start.setObjectName("sdd-session-start")
        self.start.setAccessibleName("从哪一轮开始导入")
        self.start.setToolTip("从哪一轮开始放到画布上")
        self.start_label = self._row(f, "历史", self.history_picker)
        self.start_label.setToolTip("从哪一轮开始放到画布上")
        self._show_start(False)
        self.pane.currentIndexChanged.connect(lambda _i: self._load_history())
        lay.addWidget(self.page_attach)

        # ---- 状态 + 按钮
        self.status = QLabel()
        self.status.setObjectName("sdd-session-status")
        self.status.setWordWrap(True)
        self.status.setProperty("role", "meta")
        self.status.hide()
        lay.addWidget(self.status)
        btns = QHBoxLayout()
        btns.setContentsMargins(0, 4, 0, 0)
        btns.addStretch(1)
        self.b_cancel = QPushButton("取消")
        self.b_cancel.clicked.connect(self.reject)
        self.b_ok = QPushButton(icon("terminal", theme.ON_ACCENT), "放到画布")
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
    LABEL_W = 52

    def _seg(self, name, ic, text, tip) -> QToolButton:
        return theme.segment_button(name, text, tip, ic)

    def _row(self, f, text, field):
        lab = theme.field_label(text)
        lab.setFixedWidth(self.LABEL_W)
        if isinstance(field, QWidget):
            lab.setBuddy(field)
        f.addRow(lab, field)
        return lab

    def showEvent(self, e):
        super().showEvent(e)
        # 打开就能打字：焦点给输入框，而不是分段按钮（否则一打开就顶着一圈焦点环）。
        # 等这一轮事件结束再给：Qt 显示窗口时会以 Tab 的名义把焦点交给链上第一个，并整段选中里面的字
        QTimer.singleShot(0, self._focus_main)

    def _focus_main(self):
        try:
            if not self.isVisible():
                return
        except RuntimeError:                         # 对话框已经销毁
            return
        if self.b_new.isChecked():
            self.workdir.setFocus(Qt.OtherFocusReason)
            self.workdir.deselect()                  # 只放光标，不整段选中（整段高亮像是出了什么事）
            self.workdir.end(False)
        else:
            self.session.setFocus(Qt.OtherFocusReason)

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
            label = info.label() if info is not None else ("已找到" if path else "本机没有找到")
            b.setToolTip(f"{b.toolTip()}\n{label}" if path else "本机没有找到这个命令")
        for kind, b in (("claude", self.b_claude), ("codex", self.b_codex)):
            if ok[kind]:
                b.setChecked(True)
                break

    def _mode(self, *_):
        new = self.b_new.isChecked()
        self.page_new.setVisible(new)
        self.page_attach.setVisible(not new)
        self.b_ok.setText("启动" if new else "接入")
        if new and self._task is None:
            self.say("")                          # 接入页的提示不带到新建页
        elif not new and getattr(self, "_no_sessions", False) and not self.status.text():
            self.say("没有正在运行的 tmux/psmux 会话")
        # 原来有焦点的输入框被藏起来时，Qt 会把焦点交给链上的下一个——「取消」，于是它顶着焦点环。直接给新页的主输入框
        if self.isVisible():
            self._focus_main()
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
        d = QFileDialog.getExistingDirectory(self, "选择工作目录", self.workdir.text())
        if d:
            self.workdir.setText(d)

    def say(self, text, error=False):
        self.status.setProperty("role", "error" if error else "meta")
        self.status.setText(text)
        self.status.setVisible(bool(text))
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
            self._no_sessions = not rows
            if not rows and not self.b_new.isChecked():
                self.say("没有正在运行的 tmux/psmux 会话")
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
            self.start_label.setText("补入" if res.get("existing") else "历史")
            src = "Agent 保存的会话记录" if res.get("source") == "transcript" else "终端回滚"
            self.start_label.setToolTip(("已在画布上：补入更早的历史" if res.get("existing") else
                                         "从哪一轮开始放到画布上") + f"\n{len(rows)} 轮 · 来自{src}")
            if not rows:
                self.say("已在画布上" if res.get("existing") else "")
                return
            self.history_picker.load(res)
            self._show_start(True)
            self.say(res.get("note") or "")          # 只有真正的提醒才占一行；轮数、来源在提示里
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
                                  f"{tag or p.command}  ·  {p.window}.{p.pane}", f"{p.window}.{p.pane}")
                self.pane.setItemData(self.pane.count() - 1, f"{p.window}.{p.pane}  {p.pane_id}  {p.command}",
                                      Qt.ToolTipRole)
            if agents:
                self.pane.setCurrentIndex(next(i for i, t in enumerate(found) if t[1]))
            many = len(found) > 1
            self.pane.setVisible(many)
            self.pane_label.setVisible(many)
            if not agents:
                self.say(f"「{name}」里没有在跑的 Claude / Codex"
                         + (f"：{found[0][2]}" if len(found) == 1 else ""), error=True)
            else:
                self.say("")                      # 找到了：窗格下拉已经说明一切（只有一个时连它也不显示）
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
            self.say(f"正在启动 {kind.capitalize()}…")
            self.status.setToolTip("目录信任等提示请在终端里确认")
            prepare = (lambda: self.m.prepare_create(kind, wd, name))
        else:
            name = self._session_name()
            pane = self.pane.currentData() if self.pane.isVisible() else ""
            self.say(f"正在接入「{name}」…")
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
