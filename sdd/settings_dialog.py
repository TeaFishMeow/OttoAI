"""设置窗口（0.4.0）：和蒙版同一套深色主题；按用途分成带图标的标签页，每页可滚动，矮屏幕也放得下。

所有字段名（self.provider / self.akey / ...）和 apply() 的行为与 0.3.x 完全一致。"""
from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPalette
from PySide6.QtWidgets import (QAbstractSpinBox, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSpinBox,
                               QTabWidget, QVBoxLayout, QWidget)

from . import ocr, theme
from .i18n import tr
from .icons import icon


class SettingsDialog(theme.Dialog):
    redetect = Signal()
    theme_preview = Signal(str)      # 选主题时立即预览；取消则由 App 恢复原主题

    def __init__(self, s, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("说的道理 · 设置"))
        self.setObjectName("sdd-settings")
        theme.styled(self, "dialog")               # 登记：外观页里切换主题时立即跟着变
        self._palette()
        theme.subscribe(self._on_theme)
        self.s = s
        self.setMinimumWidth(480)
        lay = self.chrome(tr("设置"))
        self.tabs = QTabWidget()
        self.tabs.setObjectName("sdd-settings-tabs")
        self.tabs.setIconSize(QSize(16, 16))
        lay.addWidget(self.tabs, 1)

        # ---- 模型
        f = self._page("model", "spark", tr("模型"))
        self.provider = QComboBox()
        for k, label, tip in (("auto", tr("自动"), tr("有 Key 用 Key；否则用本机已登录的 CLI")),
                              ("anthropic", "Anthropic API", ""), ("openai", tr("OpenAI 兼容接口"), ""),
                              ("claude-cli", "Claude Code CLI", tr("免 Key")), ("codex-cli", "Codex CLI", tr("免 Key")),
                              ("mock", tr("离线演示"), tr("不联网"))):
            self.provider.addItem(label, k)
            if tip:
                self.provider.setItemData(self.provider.count() - 1, tip, Qt.ToolTipRole)
        self.provider.setCurrentIndex(max(0, self.provider.findData(s.provider)))
        self.provider.setAccessibleName(tr("模型服务"))
        f.addRow(tr("模型服务"), self.provider)
        self.agents_label = QLabel(tr("正在检测…"))
        self.agents_label.setWordWrap(True)
        self.agents_label.setProperty("role", "muted")
        b = QPushButton(icon("retry"), tr("重新检测"))
        b.setObjectName("sdd-settings-redetect")
        b.clicked.connect(self._redetect)
        row = QHBoxLayout()
        row.addWidget(self.agents_label, 1)
        row.addWidget(b)
        f.addRow(tr("本机 CLI"), row)
        self.cl_model = QLineEdit(s.claude_cli_model)
        self.cl_model.setPlaceholderText(tr("默认"))
        f.addRow(tr("Claude CLI 提问模型"), self.cl_model)
        self.cl_fast = QLineEdit(s.claude_cli_fast_model)
        self.cl_fast.setPlaceholderText(tr("默认"))
        f.addRow(tr("Claude CLI 划线模型"), self.cl_fast)
        self.cx_model = QLineEdit(s.codex_cli_model)
        self.cx_model.setPlaceholderText(tr("默认"))
        f.addRow(tr("Codex CLI 模型"), self.cx_model)
        self.cli_timeout = QSpinBox()
        self.cli_timeout.setRange(20, 1200)
        self.cli_timeout.setValue(int(s.cli_timeout))
        self.cli_timeout.setSuffix(tr(" 秒"))
        f.addRow(tr("CLI 单次超时"), self.cli_timeout)
        f.addRow(self._section(tr("用 API（可选）")))
        self.akey = QLineEdit(s.anthropic_key)
        self.akey.setEchoMode(QLineEdit.Password)
        self.akey.setPlaceholderText(tr("sk-ant-… · 留空读 ANTHROPIC_API_KEY"))
        f.addRow("Anthropic Key", self.akey)
        self.abase = QLineEdit(s.anthropic_base)
        f.addRow(tr("Anthropic 地址"), self.abase)
        self.okey = QLineEdit(s.openai_key)
        self.okey.setEchoMode(QLineEdit.Password)
        f.addRow(tr("OpenAI 兼容 Key"), self.okey)
        self.obase = QLineEdit(s.openai_base)
        self.obase.setPlaceholderText(tr("如 http://localhost:11434/v1"))
        f.addRow(tr("OpenAI 兼容地址"), self.obase)
        self.chat = QLineEdit(s.chat_model)
        f.addRow(tr("提问模型"), self.chat)
        self.fast = QLineEdit(s.fast_model)
        f.addRow(tr("划线模型（快）"), self.fast)
        note = QLabel(tr("Key 只存在本机 %APPDATA%\\ShuoDeDaoLi\\settings.json"))
        note.setProperty("role", "muted")
        note.setWordWrap(True)
        f.addRow(note)

        # ---- 快捷键
        f = self._page("keys", "capture", tr("快捷键"))
        self.hk_cap = QLineEdit(s.hotkey_capture)
        self.hk_can = QLineEdit(s.hotkey_canvas)
        self.hk_glo = QLineEdit(s.hotkey_gloss)
        f.addRow(tr("截图提问"), self.hk_cap)
        f.addRow(tr("显示/隐藏画布"), self.hk_can)
        f.addRow(tr("划线读屏"), self.hk_glo)
        self.hk_rec = QLineEdit(s.hotkey_record)
        f.addRow(tr("录屏"), self.hk_rec)
        self.mid = QCheckBox(tr("按住中键拖动 = 截图提问"))
        self.mid.setChecked(s.middle_drag)
        f.addRow("", self.mid)

        # ---- 提问
        f = self._page("ask", "ask", tr("提问"))
        self.presets = QPlainTextEdit("\n".join(s.presets))
        self.presets.setFixedHeight(130)
        self.presets.setAccessibleName(tr("预设提示词，每行一个"))
        self.presets.setToolTip(tr("每行一个；前 9 个可 Alt+数字"))
        f.addRow(tr("预设提示词"), self.presets)
        f.addRow(self._section(tr("录屏")))
        self.rec_max = QSpinBox()
        self.rec_max.setRange(5, 1800)
        self.rec_max.setValue(int(s.record_max_seconds))
        self.rec_max.setSuffix(tr(" 秒"))
        f.addRow(tr("录屏最长"), self.rec_max)
        self.vid_frames = QSpinBox()
        self.vid_frames.setRange(2, 32)
        self.vid_frames.setValue(int(s.max_video_frames))
        f.addRow(tr("每段录屏最多帧数"), self.vid_frames)

        # ---- 划线
        f = self._page("read", "read", tr("划线"))
        self.profile = QPlainTextEdit(s.profile)
        self.profile.setFixedHeight(70)
        self.profile.setAccessibleName(tr("读者画像"))
        f.addRow(tr("读者画像"), self.profile)
        self.ocr_lang = QLineEdit(s.ocr_lang)
        self.ocr_lang.setPlaceholderText(tr("系统语言"))
        self.ocr_lang.setToolTip(tr("例如 en-US、zh-Hans-CN · 引擎：{engine}").format(engine=ocr.backend()))
        f.addRow(tr("OCR 语言"), self.ocr_lang)

        # ---- Agent 会话（0.5.0）
        f = self._page("session", "terminal", "Agent")
        self.mux_path = QLineEdit(getattr(s, "mux_path", ""))
        self.mux_path.setPlaceholderText(tr("自动查找"))
        f.addRow("tmux / psmux", self.mux_path)
        self.agent_workdir = QLineEdit(getattr(s, "agent_workdir", ""))
        self.agent_workdir.setPlaceholderText(tr("主目录"))
        f.addRow(tr("新会话默认工作目录"), self.agent_workdir)
        self.agent_wait = QSpinBox()
        self.agent_wait.setRange(0, 24 * 3600)
        self.agent_wait.setValue(int(getattr(s, "agent_wait_max", 0)))
        self.agent_wait.setSuffix(tr(" 秒"))
        self.agent_wait.setSpecialValueText(tr("一直等"))
        f.addRow(tr("一轮最多等"), self.agent_wait)

        # ---- 外观
        f = self._page("look", "palette", tr("外观"))
        self.theme = QComboBox()
        self.theme.setObjectName("sdd-settings-theme")
        for name in theme.names():
            self.theme.addItem(theme.label(name), name)
        self.theme.setCurrentIndex(max(0, self.theme.findData(getattr(s, "theme", theme.DEFAULT))))
        self.theme.setAccessibleName(tr("主题"))
        self.theme.currentIndexChanged.connect(lambda _i: self.theme_preview.emit(self.theme.currentData()))
        f.addRow(tr("主题"), self.theme)
        self.opacity = QDoubleSpinBox()
        self.opacity.setRange(0.2, 0.95)
        self.opacity.setSingleStep(0.05)
        self.opacity.setValue(s.canvas_opacity)
        f.addRow(tr("画布蒙版不透明度"), self.opacity)
        self.language = QComboBox()
        self.language.setObjectName("sdd-settings-language")
        for key, label in (("auto", tr("自动")), ("zh", tr("中文")), ("en", "English")):
            self.language.addItem(label, key)
        self.language.setCurrentIndex(max(0, self.language.findData(getattr(s, "language", "auto"))))
        self.language.setAccessibleName(tr("界面语言"))
        f.addRow(tr("界面语言"), self.language)

        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText(tr("保存"))
        bb.button(QDialogButtonBox.Ok).setObjectName("sdd-settings-save")
        bb.button(QDialogButtonBox.Cancel).setText(tr("取消"))
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        # 矮屏幕（如 1366×768 @125%）：高度不超过可用高度
        scr = QGuiApplication.primaryScreen()
        if scr is not None:
            self.setMaximumHeight(int(scr.availableGeometry().height() * 0.92))
        for w in self.findChildren(QLineEdit):
            w.setMinimumWidth(120)                 # 长 placeholder 不撑宽窗口
        for w in (self.cli_timeout, self.rec_max, self.vid_frames, self.opacity, self.agent_wait):
            w.setMinimumWidth(120)
            # 深色样式下系统的微调小箭头画不出来：去掉箭头，直接输入或用 ↑↓ / 滚轮调整
            w.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.resize(600, 540)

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
            self.tabs.setTabIcon(i, icon(self._tab_icons[i]))

    def done(self, r):
        theme.unsubscribe(self._on_theme)
        super().done(r)

    def _page(self, key, icon_name, title) -> QFormLayout:
        body = QWidget()
        body.setObjectName("dialogBody")
        f = QFormLayout(body)
        f.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        f.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
        f.setContentsMargins(12, 12, 12, 12)
        f.setVerticalSpacing(8)
        sc = QScrollArea()
        sc.setObjectName(f"sdd-settings-page-{key}")
        sc.setWidgetResizable(True)
        sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)   # 只纵向滚动
        sc.setWidget(body)
        self.tabs.addTab(sc, icon(icon_name), title)
        self._tab_icons = getattr(self, "_tab_icons", []) + [icon_name]
        return f

    @staticmethod
    def _section(text):
        lab = QLabel(text)
        lab.setProperty("role", "section")
        return lab

    def _redetect(self):
        self.agents_label.setText(tr("正在检测…"))
        self.redetect.emit()

    def show_agents(self, infos):
        if not infos:
            self.agents_label.setText(tr("未检测（或检测已关闭）"))
            return
        self.agents_label.setText("\n".join(i.label() for i in infos.values()))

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
        s.language = self.language.currentData()
