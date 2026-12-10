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
        combo.addItem(tr("session_dialog.all_turns").format(what=tr("canvas.backfill") if existing else tr("session_dialog.import"), n=len(rows)), 0)
    for i, (prompt, answer) in enumerate(rows):
        if i == 0 and not tokens:
            continue
        stamp = datetime.fromtimestamp(times[i]).strftime("%Y-%m-%d %H:%M") if i < len(times) and times[i] else ""
        label = tr("session_dialog.turn").format(n=i + 1)
        if stamp:
            label += f" · {stamp}"
        haystack = f"{label} {prompt} {answer}".casefold()
        if all(token in haystack for token in tokens):
            preview = " ".join(prompt.split())
            combo.addItem(f"{label} · {preview[:42]}{'…' if len(preview) > 42 else ''}", i)
            combo.setItemData(combo.count() - 1, prompt[:700], Qt.ToolTipRole)
    if not tokens:
        combo.addItem(tr("session_dialog.do_not_import") + ("" if existing else tr("session_dialog.start_now_skip_existing_turns").format(n=len(rows))), -1)
    if not combo.count():
        combo.addItem(tr("session_dialog.no_matching_turns"), -1)
    combo.setCurrentIndex(0)


class HistoryStartPicker(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.preview = {}
        self.search = QLineEdit()
        self.search.setAccessibleName(tr("session_dialog.search_session_history"))
        self.search.setPlaceholderText(tr("session_dialog.search_prompts_answers_turns_time"))
        self.search.setClearButtonEnabled(True)
        self.combo = QComboBox()
        self.combo.setAccessibleName(tr("session_dialog.start_importing_from_which_turn"))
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
        self.setWindowTitle(tr("session_dialog.shuodedaoli_agent_session"))
        self.setObjectName("sdd-session-dialog")
        theme.styled(self, "dialog", lambda: f"""
QToolButton[mode="true"], QToolButton[agent="true"] {{ background: transparent; color: {theme.MUTED_HEX};
  border: 1px solid {theme.LINE_RGBA}; border-radius: 10px; padding: 8px 12px; }}
QToolButton[mode="true"]:checked, QToolButton[agent="true"]:checked {{ background: {theme.rgba('accent', 60)};
  color: {theme.INK_HEX}; border: 2px solid {theme.ACCENT_HEX}; }}
QToolButton[mode="true"]:focus, QToolButton[agent="true"]:focus {{ border: 2px solid {theme.FOCUS_HEX}; }}
QToolButton:disabled {{ color: {theme.rgba('muted', 90)}; }}""")
        self.setMinimumWidth(460)
        lay = self.chrome(tr("canvas.agent_session"), spacing=10)

        # ---- 方式：新建 / 接入
        row = QHBoxLayout()
        self.b_new = self._big("sdd-session-mode-new", "terminal", tr("session_dialog.new_session"), tr("session_dialog.start_new_tmux_psmux_session"),
                               "mode")
        self.b_attach = self._big("sdd-session-mode-attach", "sync", tr("session_dialog.attach_existing"), tr("session_dialog.attach_session_already_running_agent"),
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
        self.b_claude = self._big("sdd-session-claude", "spark", "Claude", tr("session_dialog.interactive_claude_code"), "agent")
        self.b_codex = self._big("sdd-session-codex", "spark", "Codex", tr("session_dialog.interactive_codex_cli"), "agent")
        ga = QButtonGroup(self)
        ga.setExclusive(True)
        for b in (self.b_claude, self.b_codex):
            ga.addButton(b)
            agents.addWidget(b, 1)
        f.addRow("Agent", agents)
        wd = QHBoxLayout()
        self.workdir = QLineEdit(getattr(settings, "agent_workdir", "") or os.path.expanduser("~"))
        self.workdir.setObjectName("sdd-session-workdir")
        self.workdir.setAccessibleName(tr("session_dialog.working_folder"))
        b_pick = QPushButton(tr("session_dialog.choose"))
        b_pick.setObjectName("sdd-session-pickdir")
        b_pick.setAccessibleName(tr("session_dialog.choose_working_folder"))
        b_pick.clicked.connect(self._pick_dir)
        wd.addWidget(self.workdir, 1)
        wd.addWidget(b_pick)
        f.addRow(tr("session_dialog.working_folder"), wd)
        self.name = QLineEdit()
        self.name.setObjectName("sdd-session-name")
        self.name.setPlaceholderText(tr("session_dialog.auto"))
        f.addRow(tr("session_dialog.session_name"), self.name)
        lay.addWidget(self.page_new)

        # ---- 接入
        self.page_attach = QWidget()
        f = QFormLayout(self.page_attach)
        f.setContentsMargins(0, 0, 0, 0)
        self.session = QComboBox()
        self.session.setObjectName("sdd-session-target")
        self.session.setEditable(True)
        self.session.setAccessibleName(tr("session_dialog.tmux_psmux_session_name"))
        self.session.lineEdit().setPlaceholderText(tr("session_dialog.session_name_e_g_work"))
        self.session.setEditText(preset_session)
        f.addRow(tr("session_dialog.session"), self.session)
        self.pane = QComboBox()
        self.pane.setObjectName("sdd-session-pane")
        self.pane_label = QLabel(tr("session_dialog.pane_2"))
        f.addRow(self.pane_label, self.pane)
        self.history_picker = HistoryStartPicker()
        self.start = self.history_picker.combo
        self._history_preview = None
        self.start.setObjectName("sdd-session-start")
        self.start.setAccessibleName(tr("session_dialog.start_importing_from_which_turn"))
        self.start.setToolTip(tr("session_dialog.start_which_turn_canvas"))
        self.start_label = QLabel(tr("session_dialog.import_history"))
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
        self.b_cancel = QPushButton(tr("canvas.cancel"))
        self.b_cancel.clicked.connect(self.reject)
        self.b_ok = QPushButton(icon("terminal", theme.ON_ACCENT), tr("session_dialog.put_on_canvas"))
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
            label = info.label() if info is not None else (tr("session_dialog.found") if path else tr("session_dialog.not_found_on_this_machine"))
            b.setToolTip(f"{b.toolTip()}\n{label}" if path else tr("session_dialog.command_was_found_machine"))
        for kind, b in (("claude", self.b_claude), ("codex", self.b_codex)):
            if ok[kind]:
                b.setChecked(True)
                break

    def _mode(self, *_):
        new = self.b_new.isChecked()
        self.page_new.setVisible(new)
        self.page_attach.setVisible(not new)
        self.b_ok.setText(tr("session_dialog.start") if new else tr("session_dialog.attach"))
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
        d = QFileDialog.getExistingDirectory(self, tr("session_dialog.choose_working_folder"), self.workdir.text())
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
                self.say(tr("session_dialog.no_running_tmux_psmux_sessions"))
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
                self.start_label.setText(tr("session_dialog.backfill_earlier_history"))
            else:
                self.start_label.setText(tr("session_dialog.import_history"))
            if not rows:
                if res.get("existing"):
                    self.say(tr("session_dialog.already_canvas_all_history_chain"))
                return
            self.history_picker.load(res)
            self._show_start(True)
            src = tr("session_dialog.agent_saved_transcript") if res["source"] == "transcript" else tr("canvas.terminal_scrollback")
            self.say((tr("session_dialog.already_on_the_canvas") if res.get("existing") else "") + tr("session_dialog.turns").format(n=len(rows), src=src)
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
                self.say(tr("session_dialog.running_claude_codex_found_session").format(name=name)
                         + (f"：{found[0][2]}" if len(found) == 1 else ""), error=True)
            elif len(agents) > 1:
                self.say(tr("session_dialog.panes_are_running_an_agent").format(n=len(agents)))
            else:
                p, k, why = agents[0]
                self.say(tr("session_dialog.pane").format(agent=k, window=p.window, pane=p.pane))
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
            self.say(tr("session_dialog.starting_confirm_folder_trust_prompts").format(agent=kind.capitalize()))
            prepare = (lambda: self.m.prepare_create(kind, wd, name))
        else:
            name = self._session_name()
            pane = self.pane.currentData() if self.pane.isVisible() else ""
            self.say(tr("session_dialog.checking").format(name=name))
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
