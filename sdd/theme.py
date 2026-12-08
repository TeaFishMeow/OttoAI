"""主题（0.5.0：可选、可热切换、持久化）。

画布、输入框、工具条、历史、划线蒙版、框选、录屏控制条、灯箱、会话对话框、设置、菜单
共用同一套色板与控件样式。每套主题内部的语义一致：
- ACCENT：一切"动作"——提问/发送、选中、圈画、按钮按下（checked）、游览箭头。
- GLOSS：只用于"读"——划线、困惑度、已生成解释的小点。不用在按钮上。
- FOCUS：键盘焦点环，和"已按下"一眼能分开。

热切换的做法（不需要重启、不需要每个模块自己记得重画）：
- 颜色是模块级 QColor 对象，`apply()` **原地**改它们的值，所以 `from .theme import ACCENT` 拿到的引用也会变；
- 样式表通过 `styled(widget, kind)` 设置，并登记在弱引用表里，`apply()` 时统一重设；
- 自绘的表面（画布节点、蒙版）通过 `subscribe(fn)` 收到通知后重画；
- `IconButton` 自己登记，`apply()` 后按新墨色重建图标。
"""
from __future__ import annotations

import weakref

from PySide6.QtGui import QColor

from .i18n import tr

# ---- 主题定义 ----------------------------------------------------------------------------
# 每个值都是 CSS 能直接用的颜色串；rgba 用 (r, g, b, a) 元组。
THEMES = {
    "ink": {
        "label": "theme.ink_dark", "dark": True,
        "accent": "#ff5a36", "accent_hover": "#ff7556", "gloss": "#ffb020", "focus": "#8ab4ff",
        "ink": "#e9ecf2", "muted": "#9aa3b2", "danger": "#ff4d4d", "ok": "#3ecf8e", "on_accent": "#ffffff",
        "surface": (26, 29, 38, 242), "surface_solid": "#1a1d26", "menu_edge": "#3a3f4c",
        "card": (30, 33, 43, 242), "card_edge": (255, 255, 255, 24), "hover_edge": (255, 255, 255, 64),
        "scrim": (10, 12, 18), "grid": (255, 255, 255, 18), "link": (255, 255, 255, 50),
        "line": (255, 255, 255, 28), "field": (0, 0, 0, 70), "btn": (255, 255, 255, 16),
        "code": "#2b2f3a", "err_text": "#ffb4a8", "hint": (233, 236, 242, 170),
    },
    "paper": {
        "label": "theme.paper_light", "dark": False,
        "accent": "#e2462a", "accent_hover": "#f0603f", "gloss": "#b86e00", "focus": "#2563eb",
        "ink": "#1d2230", "muted": "#5b6474", "danger": "#d42b2b", "ok": "#178a57", "on_accent": "#ffffff",
        "surface": (250, 249, 246, 246), "surface_solid": "#faf9f6", "menu_edge": "#d3d6dd",
        "card": (255, 255, 255, 248), "card_edge": (20, 24, 36, 30), "hover_edge": (20, 24, 36, 90),
        "scrim": (232, 234, 239), "grid": (20, 24, 36, 30), "link": (20, 24, 36, 70),
        "line": (20, 24, 36, 36), "field": (20, 24, 36, 12), "btn": (20, 24, 36, 14),
        "code": "#eef0f4", "err_text": "#b3261e", "hint": (29, 34, 48, 190),
    },
    "deep": {
        "label": "theme.deep_sea_teal", "dark": True,
        "accent": "#22c3a6", "accent_hover": "#3fd8bc", "gloss": "#ffc145", "focus": "#c9a7ff",
        "ink": "#e3eef2", "muted": "#8ea6b0", "danger": "#ff5d6c", "ok": "#5fe39b", "on_accent": "#06231e",
        "surface": (14, 30, 40, 244), "surface_solid": "#0e1e28", "menu_edge": "#264150",
        "card": (17, 38, 50, 242), "card_edge": (180, 230, 240, 28), "hover_edge": (180, 230, 240, 80),
        "scrim": (4, 16, 24), "grid": (180, 230, 240, 20), "link": (180, 230, 240, 56),
        "line": (180, 230, 240, 30), "field": (0, 0, 0, 80), "btn": (180, 230, 240, 18),
        "code": "#183746", "err_text": "#ffb3bb", "hint": (227, 238, 242, 170),
    },
    "contrast": {
        "label": "theme.high_contrast", "dark": True,
        "accent": "#ffd400", "accent_hover": "#ffe24d", "gloss": "#00e5ff", "focus": "#ff5cf0",
        "ink": "#ffffff", "muted": "#d0d0d0", "danger": "#ff5050", "ok": "#4dff88", "on_accent": "#000000",
        "surface": (0, 0, 0, 250), "surface_solid": "#000000", "menu_edge": "#ffffff",
        "card": (0, 0, 0, 248), "card_edge": (255, 255, 255, 150), "hover_edge": (255, 255, 255, 230),
        "scrim": (0, 0, 0), "grid": (255, 255, 255, 40), "link": (255, 255, 255, 170),
        "line": (255, 255, 255, 120), "field": (20, 20, 20, 255), "btn": (255, 255, 255, 26),
        "code": "#202020", "err_text": "#ff9a9a", "hint": (255, 255, 255, 230), "shadow": 0.0,
    },
}
DEFAULT = "ink"
NAME = DEFAULT


def names() -> list:
    return list(THEMES)


def label(name: str) -> str:
    return tr(THEMES.get(name, THEMES[DEFAULT])["label"])


def _rgba(t) -> str:
    return f"rgba({t[0]},{t[1]},{t[2]},{t[3]})"


def _qc(v) -> QColor:
    return QColor(*v) if isinstance(v, tuple) else QColor(v)


# ---- 颜色对象（原地更新，导入它们的模块自动跟随） -----------------------------------------
ACCENT, GLOSS, FOCUS, INK, MUTED, DANGER, OK = (QColor() for _ in range(7))
CARD, CARD_EDGE, HOVER_EDGE, SCRIM, GRID, LINK, ON_ACCENT, ERR_TEXT = (QColor() for _ in range(8))
RECORD = QColor("#ff3b30")              # 录制中（各主题一致：红 = 正在录）

# 字符串（每次 apply 重新赋值；用到它们的地方请写 theme.XXX 而不是 from-import）
ACCENT_HEX = GLOSS_HEX = FOCUS_HEX = INK_HEX = MUTED_HEX = DANGER_HEX = ""
SURFACE_RGBA = SURFACE_SOLID = LINE_RGBA = CODE_HEX = ""
DARK = True
SHADOW = 1.0       # 卡片投影强度（高对比主题为 0：不要柔和的东西）

# ---- 尺寸 --------------------------------------------------------------------------------
ICON = 18          # 工具条图标
ICON_SM = 16       # 卡片悬停动作图标
BTN = 32           # 图标按钮边长（≥ 24 的可点区域，便于触控板/高 DPI）
RADIUS = 12

PANEL_CSS = MENU_CSS = DIALOG_CSS = APP_CSS = ""


def _build_css(t: dict):
    global PANEL_CSS, MENU_CSS, DIALOG_CSS, APP_CSS
    a, a2, f, ink, mu, oa = t["accent"], t["accent_hover"], t["focus"], t["ink"], t["muted"], t["on_accent"]
    surf, solid, line, field, btn = _rgba(t["surface"]), t["surface_solid"], _rgba(t["line"]), _rgba(t["field"]), \
        _rgba(t["btn"])
    ac = QColor(a)
    hov = f"rgba({ac.red()},{ac.green()},{ac.blue()},70)"
    press = f"rgba({ac.red()},{ac.green()},{ac.blue()},120)"
    sel = f"rgba({ac.red()},{ac.green()},{ac.blue()},28)"          # 列表 / 标签的选中：极淡底色 + 左侧细线
    afocus = f"rgba({ac.red()},{ac.green()},{ac.blue()},150)"
    dis = QColor(ink)
    dis_c = f"rgba({dis.red()},{dis.green()},{dis.blue()},90)"
    edge = t["menu_edge"]
    g = t["gloss"]
    PANEL_CSS = f"""
QWidget#panel {{ background: {surf}; border: 1px solid {line}; border-radius: 14px; }}
QLabel {{ color: {ink}; }}
QLabel[role="muted"] {{ color: {mu}; font-size: 12px; }}
QLabel[role="title"] {{ font-weight: bold; font-size: 14px; }}
QPlainTextEdit, QLineEdit, QTextBrowser {{ background: {field}; color: {ink};
  border: 1px solid {line}; border-radius: 8px; padding: 6px;
  selection-background-color: {a}; selection-color: {oa}; }}
QPlainTextEdit:focus, QLineEdit:focus {{ border-color: {afocus}; }}
QPushButton, QToolButton {{ background: {btn}; color: {ink};
  border: 1px solid {line}; border-radius: 8px; padding: 4px 10px; }}
QToolButton[iconOnly="true"] {{ padding: 0px; background: transparent; border-color: transparent; }}
QPushButton:hover, QToolButton:hover {{ background: {hov}; border-color: {a}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {press}; }}
QPushButton:checked, QToolButton:checked {{ background: {a}; border-color: {a}; color: {oa}; }}
QPushButton:focus, QToolButton:focus {{ border: 2px solid {f}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {dis_c}; background: transparent;
  border-color: {line}; }}
QPushButton#primary, QToolButton#primary, QToolButton[primary="true"] {{ background: {a};
  border-color: {a}; color: {oa}; font-weight: bold; }}
QPushButton#primary:hover, QToolButton[primary="true"]:hover {{ background: {a2}; }}
QToolButton[chip="true"] {{ border-radius: 12px; padding: 3px 8px; background: transparent;
  color: {mu}; font-size: 12px; }}
QToolButton[chip="true"]:hover {{ color: {ink}; background: {btn}; border-color: {afocus}; }}
QToolButton[chip="true"]:focus {{ border: 1px solid {f}; color: {ink}; }}
QToolButton[status="true"] {{ background: transparent; border-color: transparent; color: {mu};
  padding: 2px 8px; font-size: 12px; }}
QToolButton[status="true"]:hover {{ color: {ink}; background: {btn}; }}
QSlider::groove:horizontal {{ height: 4px; background: {line}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {g}; width: 14px; margin: -6px 0; border-radius: 7px; }}
QSlider::handle:horizontal:focus {{ border: 2px solid {f}; }}
QSlider::sub-page:horizontal {{ background: {g}; border-radius: 2px; }}
QListWidget {{ background: transparent; color: {ink}; border: none; outline: none; }}
QListWidget::item {{ padding: 6px; border-radius: 8px; border-left: 2px solid transparent; }}
QListWidget::item:selected {{ background: {sel}; color: {ink}; border-left: 2px solid {a}; }}
QListWidget::item:hover {{ background: {btn}; }}
QScrollBar:vertical {{ width: 8px; background: transparent; }}
QScrollBar::handle:vertical {{ background: {line}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; }}
QFrame[role="sep"] {{ background: {line}; max-width: 1px; min-width: 1px; margin: 4px 2px; }}
"""
    MENU_CSS = f"""
QMenu {{ background: {solid}; color: {ink}; border: 1px solid {edge}; padding: 5px; }}
QMenu::item {{ padding: 6px 22px 6px 10px; border-radius: 6px; }}
QMenu::item:selected {{ background: {a}; color: {oa}; }}
QMenu::item:disabled {{ color: {mu}; }}
QMenu::separator {{ height: 1px; background: {edge}; margin: 4px 6px; }}
QMenu::icon {{ padding-left: 6px; }}
"""
    DIALOG_CSS = f"""
QDialog, QWidget#dialogBody {{ background: {solid}; color: {ink}; }}
QDialog[frameless="true"] {{ background: transparent; }}
QLabel {{ color: {ink}; }}
QLabel[role="title"] {{ font-size: 15px; font-weight: bold; }}
QLabel[role="muted"] {{ color: {mu}; }}
QLabel[role="meta"] {{ color: {mu}; font-size: 12px; }}
QLabel[role="section"] {{ color: {mu}; font-weight: bold; padding-top: 6px; }}
QLabel[role="error"] {{ color: {t["danger"]}; }}
QFrame[role="segment"] {{ background: {field}; border: 1px solid {line}; border-radius: 10px; }}
QToolButton[iconOnly="true"] {{ padding: 0px; background: transparent; border: 1px solid transparent;
  border-radius: 8px; }}
QToolButton[iconOnly="true"]:hover {{ background: {btn}; border-color: {line}; }}
QToolButton[iconOnly="true"]:focus {{ border: 2px solid {f}; }}
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: {field}; color: {ink};
  border: 1px solid {line}; border-radius: 8px; padding: 5px 8px; min-height: 22px;
  selection-background-color: {a}; selection-color: {oa}; }}
QLineEdit:focus, QPlainTextEdit:focus {{ border: 1px solid {afocus}; }}
QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{ border: 2px solid {f}; }}
QComboBox QAbstractItemView {{ background: {solid}; color: {ink};
  selection-background-color: {a}; selection-color: {oa}; }}
QComboBox QAbstractItemView {{ border: 1px solid {edge}; padding: 4px; outline: none; }}
QCheckBox, QRadioButton {{ color: {ink}; spacing: 8px; }}
QCheckBox:focus, QRadioButton:focus {{ color: {f}; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {mu}; border-radius: 4px;
  background: {field}; }}
QCheckBox::indicator:hover {{ border-color: {a}; }}
QCheckBox::indicator:checked {{ background: {a}; border-color: {a}; }}
QListWidget {{ background: {field}; color: {ink}; border: 1px solid {line}; border-radius: 8px; padding: 4px;
  outline: none; }}
QListWidget::item {{ border-left: 2px solid transparent; }}
QListWidget::item:selected {{ background: {sel}; color: {ink}; border-left: 2px solid {a}; }}
QPushButton {{ background: {btn}; color: {ink}; border: 1px solid {line};
  border-radius: 8px; padding: 5px 14px; min-width: 52px; }}
QPushButton:hover {{ background: {hov}; border-color: {a}; }}
QPushButton:focus {{ border: 2px solid {f}; }}
QPushButton:disabled {{ color: {dis_c}; }}
QPushButton:default, QPushButton#primary {{ background: {a}; border-color: {a}; color: {oa}; font-weight: bold; }}
QPushButton:default:hover, QPushButton#primary:hover {{ background: {a2}; border-color: {a2}; }}
QPushButton:default:focus, QPushButton#primary:focus {{ border: 2px solid {f}; }}
QPushButton:default:disabled, QPushButton#primary:disabled {{ background: {sel}; border-color: {line};
  color: {dis_c}; }}
QTabWidget::pane {{ border: 1px solid {line}; border-radius: 8px; top: -1px; }}
QTabBar::tab {{ background: transparent; color: {mu}; padding: 6px 8px; border-radius: 6px; margin: 2px 1px; }}
QTabBar::tab:hover {{ color: {ink}; }}
QTabBar::tab:selected {{ background: {sel}; color: {ink}; }}
QTabBar::tab:focus {{ border: 2px solid {f}; }}
QScrollArea {{ border: none; background: transparent; }}
QScrollBar:vertical {{ width: 8px; background: transparent; }}
QScrollBar::handle:vertical {{ background: {line}; border-radius: 4px; min-height: 24px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0; width: 0; }}
QToolTip {{ background: {solid}; color: {ink}; border: 1px solid {edge}; padding: 4px; }}
"""
    APP_CSS = f"""
* {{ font-family: "Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", sans-serif; }}
QToolTip {{ background: {solid}; color: {ink}; border: 1px solid {edge}; padding: 4px; }}
"""


def css(kind: str) -> str:
    return {"panel": PANEL_CSS, "menu": MENU_CSS, "dialog": DIALOG_CSS, "app": APP_CSS}[kind]


# ---- 登记与热切换 --------------------------------------------------------------------------
_styled: list = []                  # [(weakref(widget), kind, extra)]
_listeners: list = []               # 自绘表面的重画回调
_icon_buttons = weakref.WeakSet()


def _alive(w) -> bool:
    try:
        import shiboken6
        return shiboken6.isValid(w)
    except Exception:       # noqa
        return True


def _sheet(kind, extra) -> str:
    return css(kind) + ((extra() if callable(extra) else extra) or "")


def styled(widget, kind: str = "panel", extra=""):
    """设置并登记样式表。extra 可以是字符串或返回字符串的函数（随主题变化的附加规则用函数）。"""
    widget.setStyleSheet(_sheet(kind, extra))
    _styled.append((weakref.ref(widget), kind, extra))
    return widget


def subscribe(fn):
    _listeners.append(fn)


def unsubscribe(fn):
    if fn in _listeners:
        _listeners.remove(fn)


def register_icon_button(b):
    _icon_buttons.add(b)


def apply(name: str, qapp=None) -> str:
    """切换主题：原地更新颜色、重建样式表、重设所有已登记的表面。返回实际生效的主题名。"""
    global NAME, ACCENT_HEX, GLOSS_HEX, FOCUS_HEX, INK_HEX, MUTED_HEX, DANGER_HEX
    global SURFACE_RGBA, SURFACE_SOLID, LINE_RGBA, CODE_HEX, DARK
    if name not in THEMES:
        name = DEFAULT
    t = THEMES[name]
    NAME = name
    for obj, key in ((ACCENT, "accent"), (GLOSS, "gloss"), (FOCUS, "focus"), (INK, "ink"), (MUTED, "muted"),
                     (DANGER, "danger"), (OK, "ok"), (CARD, "card"), (CARD_EDGE, "card_edge"),
                     (HOVER_EDGE, "hover_edge"), (SCRIM, "scrim"), (GRID, "grid"), (LINK, "link"),
                     (ON_ACCENT, "on_accent"), (ERR_TEXT, "err_text")):
        obj.setRgba(_qc(t[key]).rgba())
    ACCENT_HEX, GLOSS_HEX, FOCUS_HEX = t["accent"], t["gloss"], t["focus"]
    INK_HEX, MUTED_HEX, DANGER_HEX = t["ink"], t["muted"], t["danger"]
    SURFACE_RGBA, SURFACE_SOLID, LINE_RGBA = _rgba(t["surface"]), t["surface_solid"], _rgba(t["line"])
    CODE_HEX, DARK = t["code"], t["dark"]
    global SHADOW
    SHADOW = t.get("shadow", 0.55 if not t["dark"] else 1.0)
    _build_css(t)
    # 重设登记过的样式表（顺带清掉已销毁的）
    keep = []
    for ref, kind, extra in _styled:
        w = ref()
        if w is None or not _alive(w):
            continue
        try:
            w.setStyleSheet(_sheet(kind, extra))
            keep.append((ref, kind, extra))
        except RuntimeError:
            pass
    _styled[:] = keep
    for b in list(_icon_buttons):
        if _alive(b):
            try:
                b.refresh_icon()
            except RuntimeError:
                pass
    try:
        from PySide6.QtWidgets import QApplication
        qa = qapp or QApplication.instance()
        if qa is not None:
            qa.setStyleSheet(APP_CSS)
    except Exception:       # noqa
        pass
    for fn in list(_listeners):
        try:
            fn(name)
        except RuntimeError:
            unsubscribe(fn)
    return name


def hint_css() -> str:
    return f"color: {_rgba(THEMES[NAME]['hint'])}; font-size: 14px;"


def rgba(key: str, alpha: int = None) -> str:
    """当前主题某个颜色的 CSS 串；alpha 覆盖透明度。"""
    c = _qc(THEMES[NAME][key])
    return f"rgba({c.red()},{c.green()},{c.blue()},{c.alpha() if alpha is None else alpha})"


def color(key: str, alpha: int = None) -> QColor:
    c = _qc(THEMES[NAME][key])
    if alpha is not None:
        c.setAlpha(alpha)
    return c


apply(DEFAULT)


# ---- 对话框外壳与列表项（0.6.4：设计系统的一部分） ------------------------------------------
from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt  # noqa: E402
from PySide6.QtGui import QBrush, QFont, QFontMetrics, QPainter, QPainterPath, QPalette, QPen  # noqa: E402
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QStyle, QStyledItemDelegate, QVBoxLayout  # noqa: E402

DIALOG_SHADOW = 16      # 对话框四周留给自绘投影的透明边（逻辑像素）


class Dialog(QDialog):
    """所有对话框的外壳：不用系统标题栏（画布是无边框置顶的半透明窗口，系统标题栏在它上面既突兀、
    在 Windows 上还会被裁掉），自绘一张圆角卡片 —— 实色底、一圈 menu_edge 细边、柔和的投影（高对比主题没有投影）。

    用法：子类先 setObjectName，再 `lay = self.chrome("标题")` 拿到内容布局（标题行已经放好：标题、可插入的
    右侧信息 self.head_row、关闭按钮）。标题行可以拖动窗口；Esc / 关闭按钮 = reject。
    样式表照常用 theme.styled(self, "dialog")：DIALOG_CSS 里 QDialog[frameless="true"] 是透明的。"""

    def __init__(self, parent=None):
        flags = Qt.Dialog | Qt.FramelessWindowHint
        top = parent.window() if parent is not None else None
        if top is not None and top.windowFlags() & Qt.WindowStaysOnTopHint:
            # 画布是置顶的全屏窗口：对话框也置顶，否则在 Windows 上可能被压在画布下面（看不见，但模态地挡住了画布）
            flags |= Qt.WindowStaysOnTopHint
        super().__init__(parent, flags)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setProperty("frameless", True)
        self.title_label = None
        self.close_btn = None
        self.head_row = None
        self._drag_from = None
        self._syncing = False
        self.sync_palette()

    # ---- 结构
    def chrome(self, title: str = "", margins=(20, 14, 14, 18), spacing: int = 12) -> QVBoxLayout:
        s = DIALOG_SHADOW
        lay = QVBoxLayout(self)
        left, top, right, bottom = margins
        lay.setContentsMargins(s + left, s + top, s + right, s + bottom)
        lay.setSpacing(spacing)
        self.head_row = QHBoxLayout()
        self.head_row.setContentsMargins(0, 0, 0, 0)
        self.head_row.setSpacing(10)
        if title:
            self.title_label = QLabel(title)
            self.title_label.setProperty("role", "title")
            self.head_row.addWidget(self.title_label, 1)
        else:
            self.head_row.addStretch(1)
        self.close_btn = self.make_close_button()
        self.head_row.addWidget(self.close_btn)
        lay.addLayout(self.head_row)
        return lay

    def make_close_button(self):
        from .icons import IconButton
        b = IconButton(f"{self.objectName() or 'sdd-dialog'}-close", "close", tr("theme.close"), shortcut="Esc",
                       size=28, icon_px=14)
        b.setFocusPolicy(Qt.NoFocus)          # Esc 就能关；Tab 从内容开始
        b.clicked.connect(self.reject)
        return b

    def card_rect(self) -> QRectF:
        s = DIALOG_SHADOW
        return QRectF(self.rect()).adjusted(s, s, -s, -s)

    def drag_limit(self) -> float:
        """这条线以上（卡片顶部到标题行）按住可以拖动窗口。"""
        if self.head_row is not None and self.head_row.geometry().isValid():
            return self.head_row.geometry().bottom() + 6
        return DIALOG_SHADOW + 36

    def showEvent(self, e):
        super().showEvent(e)
        self.raise_()
        self.activateWindow()                   # 无边框窗口在 Windows 上不一定自动拿到焦点：打字要能直接进输入框
        from . import motion
        if motion.enabled() and not e.spontaneous():
            # 出现：淡入，同时从下方 10px 升到原位（像 macOS 的表单）
            base = self.pos()
            last = [None]
            self.setWindowOpacity(0.0)

            def step(t):
                try:
                    self.setWindowOpacity(min(1.0, t * 1.2))
                    if last[0] is not None and self.pos() != last[0]:
                        return                  # 用户已经在拖标题栏了：不再挪
                    last[0] = QPoint(base.x(), base.y() + round(10 * (1 - t)))
                    self.move(last[0])
                except RuntimeError:            # 对话框已经销毁
                    motion.stop(("dialog", id(self)))
            step(0.0)
            motion.animate(("dialog", id(self)), 0.24, step, motion.SMOOTH)

    # ---- 主题
    def sync_palette(self):
        """系统画的部分（下拉箭头、占位文字、选中底色）跟随主题。"""
        pal = self.palette()
        for role in (QPalette.ButtonText, QPalette.WindowText, QPalette.Text):
            pal.setColor(role, INK)
        for role in (QPalette.Button, QPalette.Window, QPalette.Base):
            pal.setColor(role, QColor(SURFACE_SOLID))
        pal.setColor(QPalette.Highlight, ACCENT)
        pal.setColor(QPalette.HighlightedText, ON_ACCENT)
        pal.setColor(QPalette.PlaceholderText, MUTED)
        self.setPalette(pal)

    def changeEvent(self, e):
        if e.type() == QEvent.StyleChange and not self._syncing:      # theme.apply 重设了样式表
            self._syncing = True
            try:
                self.sync_palette()
            finally:
                self._syncing = False
            self.update()
        super().changeEvent(e)

    # ---- 绘制
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        card = self.card_rect()
        rad = float(RADIUS)
        if SHADOW > 0:
            p.setPen(Qt.NoPen)
            n = DIALOG_SHADOW - 4
            strength = SHADOW * (0.42 if DARK else 0.34)
            for i in range(n, 0, -1):            # 一层层叠出来的柔和投影，略向下偏
                a = strength * 3.0 / n * (1 - i / (n + 1)) ** 2
                p.setBrush(QColor(0, 0, 0, int(round(255 * min(1.0, a)))))
                p.drawRoundedRect(card.adjusted(-i, -i + 4, i, i + 4), rad + i, rad + i)
        path = QPainterPath()
        path.addRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)
        p.fillPath(path, QBrush(QColor(SURFACE_SOLID)))
        p.setPen(QPen(QColor(THEMES[NAME]["menu_edge"]), 1))
        p.setBrush(Qt.NoBrush)
        p.drawPath(path)
        p.end()

    # ---- 拖动（标题行）
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and e.position().y() <= self.drag_limit():
            wh = self.windowHandle()
            if wh is not None and wh.startSystemMove():
                e.accept()
                return
            self._drag_from = e.globalPosition().toPoint() - self.frameGeometry().topLeft()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self._drag_from is not None and e.buttons() & Qt.LeftButton:
            self.move(e.globalPosition().toPoint() - self._drag_from)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        self._drag_from = None
        super().mouseReleaseEvent(e)


class ListItemDelegate(QStyledItemDelegate):
    """两行的列表项：主行（墨色）+ 说明行（次要色、小一号），都按宽度省略。
    主行取 PRIMARY 角色（没有就取显示文字），说明行取 META；显示文字仍可放完整的一行（读屏 / 自动化用）。
    选中 = 极淡的强调色底 + 左侧强调色细条，和 DIALOG_CSS / PANEL_CSS 的列表选中一致。"""
    PRIMARY = int(Qt.UserRole) + 101
    META = int(Qt.UserRole) + 102
    PAD_X, PAD_Y, GAP = 12, 7, 2

    @staticmethod
    def small_font(font) -> QFont:
        f = QFont(font)
        if f.pointSizeF() > 0:
            f.setPointSizeF(max(7.0, f.pointSizeF() * 0.88))
        elif f.pixelSize() > 0:
            f.setPixelSize(max(9, int(f.pixelSize() * 0.88)))
        return f

    def sizeHint(self, opt, idx):
        h = QFontMetrics(opt.font).height() + 2 * self.PAD_Y
        if idx.data(self.META):
            h += self.GAP + QFontMetrics(self.small_font(opt.font)).height()
        return QSize(100, h)

    def paint(self, p, opt, idx):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(opt.rect).adjusted(1, 1, -1, -1)
        sel = bool(opt.state & QStyle.State_Selected)
        hov = bool(opt.state & QStyle.State_MouseOver)
        if sel or hov:
            bg = QPainterPath()
            bg.addRoundedRect(r, 6, 6)
            p.fillPath(bg, QBrush(color("accent", 34) if sel else color("btn")))
        if sel:
            bar = QPainterPath()
            bar.addRoundedRect(QRectF(r.left() + 1, r.top() + 6, 3, max(2.0, r.height() - 12)), 1.5, 1.5)
            p.fillPath(bar, QBrush(QColor(ACCENT)))
        x, w = r.left() + self.PAD_X, max(10.0, r.width() - 2 * self.PAD_X)
        fm = QFontMetrics(opt.font)
        y = r.top() + self.PAD_Y - 1
        primary = str(idx.data(self.PRIMARY) or idx.data(Qt.DisplayRole) or "")
        p.setFont(opt.font)
        p.setPen(INK)
        p.drawText(QRectF(x, y, w, fm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                   fm.elidedText(primary, Qt.ElideRight, int(w)))
        meta = idx.data(self.META)
        if meta:
            sf = self.small_font(opt.font)
            sm = QFontMetrics(sf)
            y += fm.height() + self.GAP
            p.setFont(sf)
            p.setPen(MUTED)
            p.drawText(QRectF(x, y, w, sm.height()), Qt.AlignLeft | Qt.AlignVCenter,
                       sm.elidedText(str(meta), Qt.ElideRight, int(w)))
        p.restore()
