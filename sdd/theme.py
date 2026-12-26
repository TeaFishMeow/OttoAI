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

# ---- 主题定义 ----------------------------------------------------------------------------
# 每个值都是 CSS 能直接用的颜色串；rgba 用 (r, g, b, a) 元组。
THEMES = {
    "ink": {
        "label": "夜墨（深色）", "dark": True,
        "accent": "#ff5a36", "accent_hover": "#ff7556", "gloss": "#ffb020", "focus": "#8ab4ff",
        "ink": "#e9ecf2", "muted": "#9aa3b2", "danger": "#ff4d4d", "ok": "#3ecf8e", "on_accent": "#21130f",
        "surface": (26, 29, 38, 242), "surface_solid": "#1a1d26", "menu_edge": "#3a3f4c",
        "card": (30, 33, 43, 242), "card_edge": (255, 255, 255, 24), "hover_edge": (255, 255, 255, 64),
        "scrim": (10, 12, 18), "grid": (255, 255, 255, 18), "link": (255, 255, 255, 50),
        "line": (255, 255, 255, 28), "field": (0, 0, 0, 70), "btn": (255, 255, 255, 16),
        "code": "#2b2f3a", "err_text": "#ffb4a8",
    },
    "paper": {
        "label": "纸白（浅色）", "dark": False,
        "accent": "#c63e23", "accent_hover": "#af321a", "gloss": "#965900", "focus": "#2563eb",
        "ink": "#1d2230", "muted": "#5b6474", "danger": "#d42b2b", "ok": "#178a57", "on_accent": "#ffffff",
        "surface": (250, 249, 246, 246), "surface_solid": "#faf9f6", "menu_edge": "#d3d6dd",
        "card": (255, 255, 255, 248), "card_edge": (20, 24, 36, 30), "hover_edge": (20, 24, 36, 90),
        "scrim": (232, 234, 239), "grid": (20, 24, 36, 30), "link": (20, 24, 36, 70),
        # 浅色主题的输入框是白色的"井"（暖白底上压一道细边），不是灰色填充——灰底在浅色界面里读起来像"禁用"
        "line": (20, 24, 36, 36), "field": (255, 255, 255, 255), "btn": (20, 24, 36, 14),
        "code": "#eef0f4", "err_text": "#b3261e",
    },
    "deep": {
        "label": "深海（蓝绿）", "dark": True,
        "accent": "#22c3a6", "accent_hover": "#3fd8bc", "gloss": "#ffc145", "focus": "#c9a7ff",
        "ink": "#e3eef2", "muted": "#8ea6b0", "danger": "#ff5d6c", "ok": "#5fe39b", "on_accent": "#06231e",
        "surface": (14, 30, 40, 244), "surface_solid": "#0e1e28", "menu_edge": "#264150",
        "card": (17, 38, 50, 242), "card_edge": (180, 230, 240, 28), "hover_edge": (180, 230, 240, 80),
        "scrim": (4, 16, 24), "grid": (180, 230, 240, 20), "link": (180, 230, 240, 56),
        "line": (180, 230, 240, 30), "field": (0, 0, 0, 80), "btn": (180, 230, 240, 18),
        "code": "#183746", "err_text": "#ffb3bb",
    },
    "contrast": {
        "label": "高对比", "dark": True,
        "accent": "#ffd400", "accent_hover": "#ffe24d", "gloss": "#00e5ff", "focus": "#ff5cf0",
        "ink": "#ffffff", "muted": "#d0d0d0", "danger": "#ff5050", "ok": "#4dff88", "on_accent": "#000000",
        "surface": (0, 0, 0, 250), "surface_solid": "#000000", "menu_edge": "#ffffff",
        "card": (0, 0, 0, 248), "card_edge": (255, 255, 255, 150), "hover_edge": (255, 255, 255, 230),
        "scrim": (0, 0, 0), "grid": (255, 255, 255, 40), "link": (255, 255, 255, 170),
        "line": (255, 255, 255, 120), "field": (20, 20, 20, 255), "btn": (255, 255, 255, 26),
        "code": "#202020", "err_text": "#ff9a9a", "shadow": 0.0,
    },
}
DEFAULT = "ink"
NAME = DEFAULT


def names() -> list:
    return list(THEMES)


def label(name: str) -> str:
    return THEMES.get(name, THEMES[DEFAULT])["label"]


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


def _chevron_file(color_hex: str) -> str:
    """下拉框的小箭头：按主题的次要色画一张 3 倍大的 PNG（样式表只能用图片文件），缩小显示，高 DPI 也清楚。
    画不出来（比如还没有 QGuiApplication 且平台不允许）时返回空串：样式表里的 url("") 只是不画箭头。"""
    import os
    import tempfile
    try:
        from PySide6.QtCore import QPointF as _P, Qt
        from PySide6.QtGui import QImage, QPainter as _QP, QPen as _Pen
        d = os.path.join(tempfile.gettempdir(), "sdd-ui")
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, f"chevron-{color_hex.lstrip('#')}.png")
        if not os.path.exists(path):
            img = QImage(30, 30, QImage.Format_ARGB32_Premultiplied)
            img.fill(0)
            p = _QP(img)
            p.setRenderHint(_QP.Antialiasing)
            pen = _Pen(QColor(color_hex), 3.6)
            pen.setCapStyle(Qt.RoundCap)
            pen.setJoinStyle(Qt.RoundJoin)
            p.setPen(pen)
            p.drawPolyline([_P(6, 11), _P(15, 20), _P(24, 11)])
            p.end()
            img.save(path, "PNG")
        return path.replace("\\", "/")
    except Exception:       # noqa
        return ""


def _build_css(t: dict):
    global PANEL_CSS, MENU_CSS, DIALOG_CSS, APP_CSS
    a, a2, f, ink, mu, oa = t["accent"], t["accent_hover"], t["focus"], t["ink"], t["muted"], t["on_accent"]
    surf, solid, line, field, btn = _rgba(t["surface"]), t["surface_solid"], _rgba(t["line"]), _rgba(t["field"]), \
        _rgba(t["btn"])
    ac = QColor(a)
    hov = _rgba(t["line"])
    press = _rgba(t["hover_edge"])
    sel = f"rgba({ac.red()},{ac.green()},{ac.blue()},28)"          # 列表 / 标签的选中：极淡底色 + 左侧细线
    # 输入框的焦点边：柔和主题用半透明强调色；高对比主题不要"柔和"——半透明的黄压在黑底上是一道发灰的橄榄色
    afocus = f"rgba({ac.red()},{ac.green()},{ac.blue()},{255 if t.get('shadow') == 0.0 else 150})"
    dis = QColor(ink)
    dis_c = f"rgba({dis.red()},{dis.green()},{dis.blue()},90)"
    edge = t["menu_edge"]
    g = t["gloss"]
    # 分段控件 / 列表的"选中"：浅一档的中性底（深色主题提亮，浅色主题是白卡片），不用强调色铺底
    seg_on = (f"rgba({dis.red()},{dis.green()},{dis.blue()},{44 if t.get('shadow') == 0.0 else 22})"
              if t["dark"] else "#ffffff")
    chevron = _chevron_file(mu)
    # 分段控件的底槽：深色主题用输入框的暗井；浅色主题输入框是白的，底槽要压暗一档，白色的选中格才浮得出来
    trough = field if t["dark"] else btn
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
QPushButton:hover, QToolButton:hover {{ background: {hov}; border-color: {line}; }}
QPushButton:pressed, QToolButton:pressed {{ background: {press}; }}
QPushButton:checked, QToolButton:checked {{ background: {a}; border-color: {a}; color: {oa}; }}
QPushButton:focus, QToolButton:focus {{ border: 2px solid {f}; }}
QPushButton:disabled, QToolButton:disabled {{ color: {dis_c}; background: transparent;
  border-color: {line}; }}
QPushButton#primary, QToolButton#primary, QToolButton[primary="true"] {{ background: {a};
  border-color: {a}; color: {oa}; font-weight: bold; }}
QPushButton#primary:hover, QToolButton[primary="true"]:hover {{ background: {a2}; }}
QToolButton[primary="true"]:pressed {{ background: {a}; border-color: {oa}; }}
QToolButton[chip="true"] {{ border-radius: 8px; padding: 3px 8px; background: {btn};
  border-color: transparent; color: {ink}; font-size: 12px; }}
QToolButton[chip="true"]:hover {{ background: {sel}; border-color: {afocus}; }}
QToolButton[chip="true"]:focus {{ border: 1px solid {f}; color: {ink}; }}
QToolButton[status="true"] {{ background: transparent; border-color: transparent; color: {mu};
  padding: 2px 4px; font-size: 12px; }}
QToolButton[status="true"]:hover {{ color: {ink}; background: {btn}; }}
QToolButton[primary="true"]:focus, QToolButton[status="true"]:focus, QPushButton#primary:focus {{
  border: 2px solid {f}; }}
QFrame[role="segment"] {{ background: {trough}; border: 1px solid {line}; border-radius: 10px; }}
QToolButton[segment="true"], QPushButton[segment="true"] {{ background: transparent; color: {mu};
  border: 1px solid transparent; border-radius: 7px; padding: 4px 10px; }}
QToolButton[segment="true"]:hover, QPushButton[segment="true"]:hover {{ color: {ink}; background: transparent; }}
QToolButton[segment="true"]:checked, QPushButton[segment="true"]:checked {{ background: {seg_on}; color: {ink};
  border-color: {line}; }}
QToolButton[segment="true"]:focus, QPushButton[segment="true"]:focus {{ border: 1px solid {f}; }}
QToolButton[iconOnly="true"][segment="true"] {{ padding: 0px; }}
QFrame[role="segment"] QToolButton[iconOnly="true"] {{ border-radius: 7px; }}
QToolButton[primary="true"]:disabled {{ background: {btn}; border-color: transparent; color: {dis_c}; }}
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
QLabel[role="field"] {{ color: {mu}; }}
QLabel[role="meta"] {{ color: {mu}; font-size: 12px; }}
QLabel[role="section"] {{ color: {mu}; font-size: 12px; font-weight: bold; padding-top: 10px; }}
QLabel[role="error"] {{ color: {t["danger"]}; }}
QFrame[role="segment"] {{ background: {trough}; border: 1px solid {line}; border-radius: 10px; }}
QFrame[role="hsep"] {{ background: {line}; max-height: 1px; min-height: 1px; border: none; }}
QToolButton[iconOnly="true"] {{ padding: 0px; background: transparent; border: 1px solid transparent;
  border-radius: 8px; }}
QToolButton[iconOnly="true"]:hover {{ background: {btn}; border-color: {line}; }}
QToolButton[iconOnly="true"]:focus {{ border: 2px solid {f}; }}
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox {{ background: {field}; color: {ink};
  border: 1px solid {line}; border-radius: 8px; padding: 5px 10px; min-height: 22px;
  selection-background-color: {a}; selection-color: {oa}; }}
QSpinBox, QDoubleSpinBox {{ padding: 0px; }}
QAbstractSpinBox QLineEdit, QComboBox QLineEdit {{ background: transparent; border: none; padding: 0px;
  min-height: 0px; }}
QLineEdit:hover, QPlainTextEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover {{
  border-color: {press}; }}
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus {{
  border: 1px solid {afocus}; }}
QComboBox {{ padding-right: 28px; }}
QComboBox::drop-down {{ subcontrol-origin: padding; subcontrol-position: center right; width: 28px;
  border: none; background: transparent; }}
QComboBox::down-arrow {{ image: url("{chevron}"); width: 10px; height: 10px; }}
QComboBox::down-arrow:on {{ top: 1px; }}
QComboBox QAbstractItemView {{ background: {solid}; color: {ink};
  selection-background-color: {seg_on}; selection-color: {ink}; }}
QComboBox QAbstractItemView {{ border: 1px solid {edge}; border-radius: 8px; padding: 4px; outline: none; }}
QCheckBox, QRadioButton {{ color: {ink}; spacing: 8px; }}
QCheckBox::indicator {{ width: 14px; height: 14px; border: 1px solid {mu}; border-radius: 4px;
  background: {field}; }}
QCheckBox::indicator:hover {{ border-color: {a}; }}
QCheckBox::indicator:checked {{ background: {a}; border-color: {a}; }}
QCheckBox::indicator:focus {{ border: 1px solid {f}; }}
QListWidget {{ background: {field}; color: {ink}; border: 1px solid {line}; border-radius: 8px; padding: 4px;
  outline: none; }}
QListWidget::item {{ border-left: 2px solid transparent; }}
QListWidget::item:selected {{ background: {sel}; color: {ink}; border-left: 2px solid {a}; }}
QPushButton {{ background: {btn}; color: {ink}; border: 1px solid {line};
  border-radius: 8px; padding: 5px 14px; min-width: 52px; }}
QPushButton:hover {{ background: {hov}; border-color: {edge}; }}
QPushButton:pressed {{ background: {press}; }}
QPushButton:focus {{ border: 2px solid {f}; }}
QPushButton:disabled {{ color: {dis_c}; }}
QPushButton#primary, QPushButton[primary="true"] {{ background: {a}; border-color: {a}; color: {oa};
  font-weight: bold; }}
QPushButton#primary:hover, QPushButton[primary="true"]:hover {{ background: {a2}; border-color: {a2}; }}
QPushButton#primary:focus, QPushButton[primary="true"]:focus {{ border: 2px solid {f}; }}
QPushButton#primary:disabled, QPushButton[primary="true"]:disabled {{ background: {btn}; border-color: transparent;
  color: {dis_c}; }}
QPushButton[segment="true"] {{ background: transparent; color: {mu}; border: 1px solid transparent;
  border-radius: 7px; padding: 5px 12px; min-width: 0px; }}
QPushButton[segment="true"]:hover {{ color: {ink}; background: transparent; }}
QPushButton[segment="true"]:checked {{ background: {seg_on}; color: {ink}; border-color: {line}; }}
QPushButton[segment="true"]:focus {{ border: 1px solid {f}; }}
QPushButton[segment="true"]:disabled {{ color: {dis_c}; }}
QTabWidget::pane {{ border: none; border-top: 1px solid {line}; top: -1px; }}
QTabWidget::tab-bar {{ left: 0px; }}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{ background: transparent; color: {mu}; padding: 7px 12px 9px 10px; margin: 0px 2px 0px 0px;
  border: none; border-bottom: 2px solid transparent; }}
QTabBar::tab:hover {{ color: {ink}; }}
QTabBar::tab:selected {{ color: {ink}; border-bottom: 2px solid {a}; }}
QSlider {{ min-height: 22px; }}
QSlider::groove:horizontal {{ height: 4px; background: {line}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: {a}; border-radius: 2px; }}
QSlider::handle:horizontal {{ background: {ink}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QSlider::handle:horizontal:focus {{ border: 2px solid {f}; }}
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
    # 设置对话框已经实时预览过，确认时无需让所有窗口再排版一次。
    if name == NAME and qapp is not None and APP_CSS and qapp.styleSheet() == APP_CSS:
        return name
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
    return (f"color: {INK_HEX}; background: {SURFACE_RGBA}; font-size: 13px; "
            f"border: 1px solid {LINE_RGBA}; border-radius: 12px;")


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
from PySide6.QtCore import QEvent, QPoint, QRectF, QSize, Qt, QTimer  # noqa: E402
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
        b = IconButton(f"{self.objectName() or 'sdd-dialog'}-close", "close", "关闭", shortcut="Esc",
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

    def polish_controls(self):
        """所有对话框共用的收尾（第一次显示前做一次）：
        - 主按钮：QDialogButtonBox 的确认键（或 setDefault 过的键）标成 primary——样式不跟着 Qt 的 :default 走，
          否则焦点落在「取消」上时「取消」也会变成强调色；
        - 按钮只接受 Tab 焦点：鼠标点过不留焦点环，回车仍然触发主按钮；
        - 数字框：系统给内嵌输入框的位置不认样式表的内边距——文字贴边、比别的输入框高。这里直接给边距、定高。"""
        from PySide6.QtWidgets import QAbstractSpinBox, QDialogButtonBox, QLineEdit, QPushButton
        for bb in self.findChildren(QDialogButtonBox):
            for b in bb.buttons():
                if bb.buttonRole(b) == QDialogButtonBox.AcceptRole:
                    b.setProperty("primary", True)
                    b.setDefault(True)
        for b in self.findChildren(QPushButton):
            if b.isDefault() or b.objectName() == "primary":
                b.setProperty("primary", True)
            elif not b.property("segment"):
                b.setAutoDefault(False)
            b.setFocusPolicy(Qt.TabFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.style().unpolish(b)
            b.style().polish(b)
        for sp in self.findChildren(QAbstractSpinBox):
            le = sp.findChild(QLineEdit)
            if le is not None:
                le.setTextMargins(10, 0, 10, 0)
            sp.setFixedHeight(FIELD_H)

    def showEvent(self, e):
        if not getattr(self, "_polished", False):
            self._polished = True
            self.polish_controls()
        super().showEvent(e)
        self.raise_()
        self.activateWindow()                   # 无边框窗口在 Windows 上不一定自动拿到焦点：打字要能直接进输入框
        QTimer.singleShot(0, self._settle_focus)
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

    def _settle_focus(self):
        """打开时 Qt 把焦点按 Tab 顺序给第一个可聚焦控件；没有输入框的对话框（确认框）会落在按钮上，
        刚弹出就带一圈焦点环，像被按住了。按钮上的初始焦点收回到对话框本身：回车仍触发主按钮，Esc 仍取消，
        按 Tab 才出现焦点环。"""
        from PySide6.QtWidgets import QAbstractButton
        try:
            if self.isVisible() and isinstance(self.focusWidget(), QAbstractButton):
                self.setFocus(Qt.OtherFocusReason)
        except RuntimeError:
            pass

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


def selection_fill() -> QColor:
    """列表里选中行的底色：中性的浅一档（深色提亮、浅色压暗），选中的标记交给左侧那条强调色细条。"""
    c = QColor(INK)
    c.setAlpha(24 if DARK else 16)
    return c


def confirm(parent, title: str, text: str, ok: str = "确定", cancel: str = "取消", detail: str = "") -> bool:
    """和其它对话框同一套外观的确认框（代替系统 QMessageBox）。detail 只放在提示里。"""
    from PySide6.QtWidgets import QDialogButtonBox
    d = Dialog(parent)
    d.setObjectName("sdd-confirm")
    d.setWindowTitle(title)
    styled(d, "dialog")
    lay = d.chrome(title)
    body = QLabel(text)
    body.setWordWrap(True)
    body.setProperty("role", "muted")
    body.setMinimumWidth(360)
    if detail:
        body.setToolTip(detail)
    lay.addWidget(body)
    bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    bb.button(QDialogButtonBox.Ok).setText(ok)
    bb.button(QDialogButtonBox.Cancel).setText(cancel)
    bb.accepted.connect(d.accept)
    bb.rejected.connect(d.reject)
    lay.addSpacing(4)
    lay.addWidget(bb)
    return bool(d.exec())


def corner_time(ts: float) -> str:
    """角落里的时间（卡片、列表、下拉项都用这一种写法）：今天只写时刻；今年写月-日 时刻；更早写年月日。"""
    import time
    t, now = time.localtime(ts), time.localtime()
    if t[:3] == now[:3]:
        return time.strftime("%H:%M", t)
    if t.tm_year == now.tm_year:
        return time.strftime("%m-%d %H:%M", t)
    return time.strftime("%Y-%m-%d", t)


FIELD_H = 34           # 单行输入框 / 下拉框的外高（5+5 内边距 + 22 + 2 边框）：表单标签按它垂直居中


def field_label(text: str) -> QLabel:
    """表单左列的标签：次要色、左对齐、和单行输入框同高并垂直居中（多行输入框旁边则贴着第一行）。"""
    lab = QLabel(text)
    lab.setProperty("role", "field")
    # 定高而不是最小高：否则表单把标签拉到整行那么高再垂直居中，旁边是两层控件（搜索 + 下拉）时标签会落在两层中间
    lab.setFixedHeight(FIELD_H)
    lab.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    return lab


def form(parent=None):
    """统一的表单：标签左对齐、同一列宽、行距一致；多出来的高度不分给各行（由外层的 stretch 吃掉）。"""
    from PySide6.QtWidgets import QFormLayout
    f = QFormLayout(parent) if parent is not None else QFormLayout()
    f.setLabelAlignment(Qt.AlignLeft | Qt.AlignTop)
    f.setFormAlignment(Qt.AlignLeft | Qt.AlignTop)
    f.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    f.setRowWrapPolicy(QFormLayout.DontWrapRows)
    f.setHorizontalSpacing(16)
    f.setVerticalSpacing(10)
    return f


def section(text: str) -> QLabel:
    lab = QLabel(text)
    lab.setProperty("role", "section")
    lab.setIndent(0)                  # 带内边距的 QLabel 会自动缩进半个字宽，和下面的标签列对不齐
    return lab


def segment_button(name: str, text: str, tip: str = "", icon_name: str = "", icon_px: int = 16):
    """分段控件里的一格：未选中 = 次要色文字；选中 = 浅一档的底 + 墨色文字。没有彩色描边，也没有点一下就冒出来的焦点环
    （只接受 Tab 焦点；鼠标点不会让它拿焦点）。用 QPushButton：图标 + 文字整体居中（QToolButton 套样式表后会靠左）。"""
    from PySide6.QtWidgets import QPushButton, QSizePolicy
    b = QPushButton()
    b.setObjectName(name)
    b.setProperty("segment", True)
    b.setCheckable(True)
    b.setAutoDefault(False)
    b.setText(text)
    b.setToolTip(tip)
    b.setAccessibleName(text or tip)
    b.setFocusPolicy(Qt.TabFocus)
    b.setCursor(Qt.PointingHandCursor)
    if icon_name:
        from .icons import icon
        b.setIcon(icon(icon_name, MUTED, on_color=INK))
        b.setIconSize(QSize(icon_px, icon_px))
    b.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
    b.setMinimumHeight(30)
    return b


def segmented(buttons, name: str = ""):
    """把几个 segment_button 放进一条圆角底槽里，互斥。返回 (框, QButtonGroup)。"""
    from PySide6.QtWidgets import QButtonGroup, QFrame
    box = QFrame()
    box.setProperty("role", "segment")
    if name:
        box.setObjectName(name)
    row = QHBoxLayout(box)
    row.setContentsMargins(3, 3, 3, 3)
    row.setSpacing(2)
    g = QButtonGroup(box)
    g.setExclusive(True)
    for b in buttons:
        g.addButton(b)
        row.addWidget(b, 1)
    return box, g


class ListItemDelegate(QStyledItemDelegate):
    """两行的列表项：主行（墨色，提示词 / 标题放在最上面）+ 说明行（次要色、小一号），都按宽度省略。
    主行取 PRIMARY 角色（没有就取显示文字），说明行取 META，时间之类取 CORNER——画在主行右端的角落里（次要色、小一号），
    主行文字给它让位。显示文字仍可放完整的一行（读屏 / 自动化用）。
    选中 = 极淡的强调色底 + 左侧强调色细条，和 DIALOG_CSS / PANEL_CSS 的列表选中一致。"""
    PRIMARY = int(Qt.UserRole) + 101
    META = int(Qt.UserRole) + 102
    CORNER = int(Qt.UserRole) + 103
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

    def draw_label(self, painter, rect, text, index):
        painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, text)

    def paint(self, p, opt, idx):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(opt.rect).adjusted(1, 1, -1, -1)
        sel = bool(opt.state & QStyle.State_Selected)
        hov = bool(opt.state & QStyle.State_MouseOver)
        if sel or hov:
            bg = QPainterPath()
            bg.addRoundedRect(r, 6, 6)
            p.fillPath(bg, QBrush(selection_fill() if sel else color("btn")))
        if sel:
            bar = QPainterPath()
            bar.addRoundedRect(QRectF(r.left() + 1, r.top() + 6, 3, max(2.0, r.height() - 12)), 1.5, 1.5)
            p.fillPath(bar, QBrush(QColor(ACCENT)))
        x, w = r.left() + self.PAD_X, max(10.0, r.width() - 2 * self.PAD_X)
        fm = QFontMetrics(opt.font)
        y = r.top() + self.PAD_Y - 1
        primary = str(idx.data(self.PRIMARY) or idx.data(Qt.DisplayRole) or "")
        sf = self.small_font(opt.font)
        sm = QFontMetrics(sf)
        corner = str(idx.data(self.CORNER) or "")
        pw = w
        if corner:
            cw = sm.horizontalAdvance(corner)
            pw = max(10.0, w - cw - 12)
            p.setFont(sf)
            p.setPen(MUTED)
            p.drawText(QRectF(x + w - cw, y, cw, fm.height()), Qt.AlignRight | Qt.AlignVCenter, corner)
        p.setFont(opt.font)
        p.setPen(INK)
        self.draw_label(p, QRectF(x, y, pw, fm.height()), fm.elidedText(primary, Qt.ElideRight, int(pw)), idx)
        meta = idx.data(self.META)
        if meta:
            y += fm.height() + self.GAP
            p.setFont(sf)
            p.setPen(MUTED)
            self.draw_label(p, QRectF(x, y, w, sm.height()), sm.elidedText(str(meta), Qt.ElideRight, int(w)), idx)
        p.restore()
