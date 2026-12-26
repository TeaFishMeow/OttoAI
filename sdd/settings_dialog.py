"""设置窗口：和蒙版同一套主题；按用途分成带图标的标签页，每页可滚动，矮屏幕也放得下。

版式（0.8.x）：标签页是一行带下划线的文字标签；每页是一张左对齐的表单——标签一列同宽、和输入框垂直居中，
多出来的高度留在页底，不在行与行之间撑出空洞。说明文字只放在提示里，界面上只留熟练用户要看的东西。

所有字段名（self.provider / self.akey / ...）和 apply() 的行为与 0.3.x 一致。"""
from __future__ import annotations

import html

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QComboBox, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QScrollArea, QSlider, QSpinBox, QTabWidget, QVBoxLayout,
                               QWidget)

from . import ocr, theme
from .icons import IconButton, icon

LABEL_W = 96        # 表单标签列的宽度：各页一致，切换标签页时输入框不左右跳


class _Opacity(QWidget):
    """蒙版浓度：滑块 + 百分比。对外和 QDoubleSpinBox 一样用 value() / setValue()（0.2 – 0.95）。"""

    def __init__(self, value: float):
        super().__init__()
        self._orig = float(value)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setObjectName("sdd-settings-opacity")
        self.slider.setAccessibleName("画布蒙版浓度")
        self.slider.setRange(20, 95)
        self.slider.setSingleStep(1)
        self.slider.setPageStep(5)
        self.slider.setFocusPolicy(Qt.TabFocus)       # 拖动不留焦点环；Tab 进来后方向键微调
        self.pct = QLabel()
        self.pct.setProperty("role", "field")
        self.pct.setMinimumWidth(40)
        self.pct.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(12)
        row.addWidget(self.slider, 1)
        row.addWidget(self.pct)
        self.slider.valueChanged.connect(lambda v: self.pct.setText(f"{v}%"))
        self.setValue(value)
        self.setMinimumHeight(theme.FIELD_H)

    def setValue(self, v: float):
        self._orig = float(v)
        self.slider.setValue(int(round(float(v) * 100)))
        self.pct.setText(f"{self.slider.value()}%")

    def value(self) -> float:
        # 没动过滑块：原样返回（不让 0.62 这类值经过整数百分比来回一趟后变样）
        if self.slider.value() == int(round(self._orig * 100)):
            return self._orig
        return self.slider.value() / 100.0


class SettingsDialog(theme.Dialog):
    redetect = Signal()
    theme_preview = Signal(str)      # 选主题时立即预览；取消则由 App 恢复原主题

    def __init__(self, s, parent=None):
        super().__init__(parent)
        self.setWindowTitle("说的道理 · 设置")
        self.setObjectName("sdd-settings")
        theme.styled(self, "dialog")               # 登记：外观页里切换主题时立即跟着变
        self._palette()
        theme.subscribe(self._on_theme)
        self.s = s
        self.setMinimumWidth(520)
        lay = self.chrome("设置", spacing=10)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("sdd-settings-tabs")
        self.tabs.setIconSize(QSize(16, 16))
        self.tabs.tabBar().setFocusPolicy(Qt.NoFocus)     # 点标签不出焦点环；键盘用 Ctrl+Tab 切换
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setCursor(Qt.PointingHandCursor)
        lay.addWidget(self.tabs, 1)

        # ---- 模型
        f = self._page("model", "spark", "模型")
        self.provider = QComboBox()
        for k, label, tip in (("auto", "自动", "有 Key 用 Key；否则用本机已登录的 CLI"),
                              ("anthropic", "Anthropic API", ""), ("openai", "OpenAI 兼容接口", ""),
                              ("claude-cli", "Claude Code CLI", "免 Key"), ("codex-cli", "Codex CLI", "免 Key"),
                              ("mock", "离线演示", "不联网")):
            self.provider.addItem(label, k)
            if tip:
                self.provider.setItemData(self.provider.count() - 1, tip, Qt.ToolTipRole)
        self.provider.setCurrentIndex(max(0, self.provider.findData(s.provider)))
        self.provider.setAccessibleName("模型服务")
        self._row(f, "服务", self.provider)

        f.addRow(theme.section("本机 CLI"))
        self.agents_label = QLabel("…")
        self.agents_label.setObjectName("sdd-settings-agents")
        self.agents_label.setTextFormat(Qt.RichText)
        self.agents_label.setWordWrap(True)
        self.agents_label.setProperty("role", "field")
        self.agents_label.setMinimumHeight(theme.FIELD_H)
        b = IconButton("sdd-settings-redetect", "retry", "重新检测本机 CLI", size=28, icon_px=15)
        b.clicked.connect(self._redetect)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.agents_label, 1)
        row.addWidget(b, 0, Qt.AlignVCenter)
        self._row(f, "状态", row)
        self.cl_model = QLineEdit(s.claude_cli_model)
        self.cl_model.setPlaceholderText("默认")
        self.cl_model.setAccessibleName("Claude CLI 提问模型")
        self._row(f, "Claude 提问", self.cl_model)
        self.cl_fast = QLineEdit(s.claude_cli_fast_model)
        self.cl_fast.setPlaceholderText("默认")
        self.cl_fast.setAccessibleName("Claude CLI 划线模型")
        self._row(f, "Claude 划线", self.cl_fast)
        self.cx_model = QLineEdit(s.codex_cli_model)
        self.cx_model.setPlaceholderText("默认")
        self.cx_model.setAccessibleName("Codex CLI 模型")
        self._row(f, "Codex", self.cx_model)
        self.cli_timeout = QSpinBox()
        self.cli_timeout.setRange(20, 1200)
        self.cli_timeout.setValue(int(s.cli_timeout))
        self.cli_timeout.setSuffix(" 秒")
        self.cli_timeout.setAccessibleName("CLI 单次超时")
        self._row(f, "超时", self.cli_timeout)

        f.addRow(theme.section("API"))
        key_tip = "只保存在本机的 settings.json"
        self.akey = QLineEdit(s.anthropic_key)
        self.akey.setEchoMode(QLineEdit.Password)
        self.akey.setPlaceholderText("ANTHROPIC_API_KEY")
        self.akey.setToolTip(f"留空 = 读环境变量 ANTHROPIC_API_KEY\n{key_tip}")
        self.akey.setAccessibleName("Anthropic Key")
        self._row(f, "Anthropic Key", self.akey)
        self.abase = QLineEdit(s.anthropic_base)
        self.abase.setAccessibleName("Anthropic 地址")
        self._row(f, "Anthropic 地址", self.abase)
        self.okey = QLineEdit(s.openai_key)
        self.okey.setEchoMode(QLineEdit.Password)
        self.okey.setToolTip(key_tip)
        self.okey.setAccessibleName("OpenAI 兼容 Key")
        self._row(f, "OpenAI Key", self.okey, "任何 OpenAI 兼容接口")
        self.obase = QLineEdit(s.openai_base)
        self.obase.setPlaceholderText("http://localhost:11434/v1")
        self.obase.setAccessibleName("OpenAI 兼容地址")
        self._row(f, "OpenAI 地址", self.obase, "任何 OpenAI 兼容接口")
        self.chat = QLineEdit(s.chat_model)
        self.chat.setAccessibleName("提问模型")
        self._row(f, "提问模型", self.chat)
        self.fast = QLineEdit(s.fast_model)
        self.fast.setAccessibleName("划线模型")
        self._row(f, "划线模型", self.fast, "划线用，选快的")

        # ---- 快捷键
        f = self._page("keys", "keyboard", "快捷键")
        self.hk_cap = QLineEdit(s.hotkey_capture)
        self.hk_can = QLineEdit(s.hotkey_canvas)
        self.hk_glo = QLineEdit(s.hotkey_gloss)
        self.hk_rec = QLineEdit(s.hotkey_record)
        for w, label in ((self.hk_cap, "截图提问"), (self.hk_can, "画布"), (self.hk_glo, "划线读屏"),
                         (self.hk_rec, "录屏")):
            w.setPlaceholderText("不用")
            w.setAccessibleName(f"{label}快捷键")
            self._row(f, label, w, "留空 = 不用这个快捷键" if label != "画布" else "显示 / 隐藏画布")
        self.mid = QCheckBox("按住中键拖动截图")
        self.mid.setChecked(s.middle_drag)
        self.mid.setMinimumHeight(theme.FIELD_H)
        self._row(f, "", self.mid)

        # ---- 提问
        f = self._page("ask", "ask", "提问")
        self.presets = QPlainTextEdit("\n".join(s.presets))
        self.presets.setFixedHeight(132)
        self.presets.setAccessibleName("预设提示词，每行一个")
        self.presets.setToolTip("每行一个；前 9 个可 Alt+数字")
        self._row(f, "预设", self.presets)
        f.addRow(theme.section("录屏"))
        self.rec_max = QSpinBox()
        self.rec_max.setRange(5, 1800)
        self.rec_max.setValue(int(s.record_max_seconds))
        self.rec_max.setSuffix(" 秒")
        self.rec_max.setAccessibleName("录屏最长")
        self._row(f, "最长", self.rec_max)
        self.vid_frames = QSpinBox()
        self.vid_frames.setRange(2, 32)
        self.vid_frames.setValue(int(s.max_video_frames))
        self.vid_frames.setSuffix(" 帧")
        self.vid_frames.setAccessibleName("每段录屏最多帧数")
        self._row(f, "最多帧数", self.vid_frames, "每段录屏送给模型的帧数上限")

        # ---- 划线
        f = self._page("read", "read", "划线")
        self.profile = QPlainTextEdit(s.profile)
        self.profile.setFixedHeight(84)
        self.profile.setAccessibleName("读者画像")
        self.profile.setToolTip("模型据此判断哪些词你可能看不懂")
        self._row(f, "读者画像", self.profile)
        self.ocr_lang = QLineEdit(s.ocr_lang)
        self.ocr_lang.setPlaceholderText("跟随系统")
        self.ocr_lang.setAccessibleName("OCR 语言")
        self._row(f, "OCR 语言", self.ocr_lang, f"例如 en-US、zh-Hans-CN · 引擎：{ocr.backend()}")

        # ---- Agent 会话
        f = self._page("session", "terminal", "Agent")
        self.mux_path = QLineEdit(getattr(s, "mux_path", ""))
        self.mux_path.setPlaceholderText("自动查找")
        self.mux_path.setAccessibleName("tmux / psmux 路径")
        self._row(f, "tmux", self.mux_path, "tmux / psmux 可执行文件")
        self.agent_workdir = QLineEdit(getattr(s, "agent_workdir", ""))
        self.agent_workdir.setPlaceholderText("主目录")
        self.agent_workdir.setAccessibleName("新会话默认工作目录")
        self._row(f, "工作目录", self.agent_workdir, "新会话默认的工作目录")
        self.agent_wait = QSpinBox()
        self.agent_wait.setRange(0, 24 * 3600)
        self.agent_wait.setValue(int(getattr(s, "agent_wait_max", 0)))
        self.agent_wait.setSuffix(" 秒")
        self.agent_wait.setSpecialValueText("不限")
        self.agent_wait.setAccessibleName("一轮最多等")
        self._row(f, "单轮等待", self.agent_wait, "等 Agent 一轮回答最多多少秒；0 = 不限（随时可停）")

        # ---- 外观
        f = self._page("look", "palette", "外观")
        self.theme = QComboBox()
        self.theme.setObjectName("sdd-settings-theme")
        for name in theme.names():
            self.theme.addItem(theme.label(name), name)
        self.theme.setCurrentIndex(max(0, self.theme.findData(getattr(s, "theme", theme.DEFAULT))))
        self.theme.setAccessibleName("主题")
        self.theme.currentIndexChanged.connect(lambda _i: self.theme_preview.emit(self.theme.currentData()))
        self._row(f, "主题", self.theme)
        self.opacity = _Opacity(s.canvas_opacity)
        self._row(f, "蒙版", self.opacity, "画布蒙版的浓度")

        self.err = QLabel("")
        self.err.setObjectName("sdd-settings-error")
        self.err.setWordWrap(True)
        self.err.setProperty("role", "error")
        self.err.hide()
        lay.addWidget(self.err)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("保存")
        bb.button(QDialogButtonBox.Ok).setObjectName("sdd-settings-save")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        # 矮屏幕（如 1366×768 @125%）：高度不超过可用高度
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            self.setMaximumHeight(int(scr.availableGeometry().height() * 0.92))
        for w in self.findChildren(QLineEdit):
            w.setMinimumWidth(120)                 # 长 placeholder 不撑宽窗口
        for w in (self.cli_timeout, self.rec_max, self.vid_frames, self.agent_wait):
            # 数字框不需要一整行宽；系统的微调小箭头在深色样式下画不出来：去掉，直接输入或用 ↑↓ / 滚轮
            w.setFixedWidth(132)
            w.setButtonSymbols(QAbstractSpinBox.NoButtons)
            w.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.resize(620, 560)

    # ------------------------------------------------------------ 结构
    def _row(self, f, text, field, tip: str = ""):
        lab = theme.field_label(text)
        lab.setFixedWidth(LABEL_W)
        if tip:
            lab.setToolTip(tip)
            if isinstance(field, QWidget) and not field.toolTip():
                field.setToolTip(tip)
        if isinstance(field, QWidget):
            lab.setBuddy(field)
        f.addRow(lab, field)
        return lab

    def _palette(self):
        """系统画的部件（下拉箭头、微调箭头）跟随当前主题的墨色与底色。"""
        pal = self.palette()
        for role in (QPalette.ButtonText, QPalette.WindowText, QPalette.Text):
            pal.setColor(role, theme.INK)
        for role in (QPalette.Button, QPalette.Window, QPalette.Base):
            pal.setColor(role, QColor(theme.SURFACE_SOLID))
        self.setPalette(pal)

    def _on_theme(self, _name):
        self._palette()
        for i in range(self.tabs.count()):
            self.tabs.setTabIcon(i, self._tab_icon(self._tab_icons[i]))
        if getattr(self, "_infos", None):
            self.show_agents(self._infos)

    @staticmethod
    def _tab_icon(name):
        return icon(name, theme.MUTED, on_color=theme.INK)

    def done(self, r):
        theme.unsubscribe(self._on_theme)
        super().done(r)

    def _page(self, key, icon_name, title):
        body = QWidget()
        body.setObjectName("dialogBody")
        outer = QVBoxLayout(body)
        outer.setContentsMargins(2, 14, 10, 8)
        outer.setSpacing(0)
        f = theme.form()
        outer.addLayout(f)
        outer.addStretch(1)                         # 多出来的高度留在页底，不在行之间撑开
        sc = QScrollArea()
        sc.setObjectName(f"sdd-settings-page-{key}")
        sc.setWidgetResizable(True)
        sc.setFrameShape(QFrame.NoFrame)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # 只纵向滚动
        sc.setWidget(body)
        self.tabs.addTab(sc, self._tab_icon(icon_name), title)
        self._tab_icons = getattr(self, "_tab_icons", []) + [icon_name]
        self._tab_keys = getattr(self, "_tab_keys", []) + [key]
        return f

    @staticmethod
    def _section(text):
        return theme.section(text)

    # ------------------------------------------------------------ 检查 / 保存
    def problems(self) -> list:
        """保存前检查：返回 [(页签序号, 出问题的控件, 说明)]。空列表 = 可以保存。
        快捷键写错或两个功能用了同一组键，以前要等到托盘弹「已被其他程序占用」才知道，而且说法不对。"""
        from .winhooks import parse_hotkey
        out, seen = [], {}
        keys_tab = self._tab_keys.index("keys")
        for label, w in (("截图提问", self.hk_cap), ("显示/隐藏画布", self.hk_can),
                         ("划线读屏", self.hk_glo), ("录屏", self.hk_rec)):
            spec = w.text().strip()
            if not spec:
                continue                      # 留空 = 不用这个快捷键
            hk = parse_hotkey(spec)
            if hk is None:
                out.append((keys_tab, w, f"「{label}」的快捷键 {spec} 无法识别，例如 Ctrl+Alt+Q、Win+Shift+F9"))
            elif hk in seen:
                out.append((keys_tab, w, f"「{label}」和「{seen[hk]}」用了同一组快捷键 {spec}"))
            else:
                seen[hk] = label
        provider = self.provider.currentData()
        uses_api = provider in ("anthropic", "openai") or (
            provider == "auto" and (self.akey.text().strip() or self.okey.text().strip()))
        if uses_api:
            model_tab = self._tab_keys.index("model")
            for label, w in (("提问模型", self.chat), ("划线模型", self.fast)):
                if not w.text().strip():
                    out.append((model_tab, w, f"用 API 时「{label}」不能为空"))
        return out

    def accept(self):
        probs = self.problems()
        if probs:
            tab, w, _msg = probs[0]
            self.tabs.setCurrentIndex(tab)
            w.setFocus()
            w.selectAll()
            self.err.setText("\n".join(m for _t, _w, m in probs))
            self.err.show()
            return
        self.err.hide()
        super().accept()

    def _redetect(self):
        self.agents_label.setText("…")
        self.redetect.emit()

    def show_agents(self, infos):
        """每个 CLI 一行：状态点（绿 = 已登录，琥珀 = 未登录 / 不确定，灰 = 没装）+ 名字和版本；细节在提示里。"""
        self._infos = infos
        if not infos:
            self.agents_label.setText("—")
            self.agents_label.setToolTip("未检测（或检测已关闭）")
            return
        rows, tips = [], []
        for i in infos.values():
            name = {"claude": "Claude", "codex": "Codex"}.get(i.kind, i.kind)
            if not i.path:
                dot, txt = theme.MUTED_HEX, f"{name} —"
            elif i.logged_in is True:
                dot, txt = theme.color("ok").name(), f"{name} {i.version}".strip()
            else:
                dot, txt = theme.GLOSS_HEX, f"{name} {i.version}".strip()
            rows.append(f'<span style="color:{dot}">●</span>&nbsp;'
                        f'<span style="color:{theme.INK_HEX}">{html.escape(txt)}</span>')
            tips.append(i.label())
        self.agents_label.setText("&nbsp;&nbsp;&nbsp;&nbsp;".join(rows))
        self.agents_label.setToolTip("\n".join(tips))

    def apply(self):
        s = self.s
        s.provider = self.provider.currentData()
        s.claude_cli_model = self.cl_model.text().strip()
        s.claude_cli_fast_model = self.cl_fast.text().strip()
        s.codex_cli_model = self.cx_model.text().strip()
        s.cli_timeout = self.cli_timeout.value()
        s.anthropic_key = self.akey.text().strip()
        s.anthropic_base = self.abase.text().strip() or "https://api.anthropic.com"
        s.openai_key = self.okey.text().strip()
        s.openai_base = self.obase.text().strip() or "https://api.openai.com/v1"
        s.chat_model = self.chat.text().strip()
        s.fast_model = self.fast.text().strip()
        s.hotkey_capture = self.hk_cap.text().strip()
        s.hotkey_canvas = self.hk_can.text().strip()
        s.hotkey_gloss = self.hk_glo.text().strip()
        s.hotkey_record = self.hk_rec.text().strip()
        s.record_max_seconds = self.rec_max.value()
        s.max_video_frames = self.vid_frames.value()
        s.middle_drag = self.mid.isChecked()
        s.presets = [l.strip() for l in self.presets.toPlainText().splitlines() if l.strip()]
        s.profile = self.profile.toPlainText().strip()
        s.ocr_lang = self.ocr_lang.text().strip()
        s.canvas_opacity = self.opacity.value()
        s.theme = self.theme.currentData()
        s.mux_path = self.mux_path.text().strip()
        s.agent_workdir = self.agent_workdir.text().strip()
        s.agent_wait_max = self.agent_wait.value()
