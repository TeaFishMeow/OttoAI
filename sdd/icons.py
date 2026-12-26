"""矢量图标集（0.4.0）：所有图标都画在同一张 24×24 网格上，统一 1.9 单位线宽、圆头圆角，
因此在任何尺寸、任何缩放比（100%/150%/200%）下都是现画的，不会糊。

- `draw_icon(painter, name, rect, color)`：直接画（画布节点卡片上的悬停动作也用它）。
- `icon(name)`：QIcon，按 normal / disabled / checked 自动换色。
- `IconButton`：带稳定 objectName、中文无障碍名、提示（含快捷键）、键盘焦点、可辨认的按下态。

图标优先：工具条和弹窗里的动作默认只画图标（冻结/跟随、上画布、钉住、追问……都一样）。
熟练用户靠位置和形状认按钮；名字、快捷键和补充说明都在提示（tooltip）和无障碍名里，不占界面。
只有对话框底部的确认按钮（保存 / 问 / 启动）和会随状态改变含义的按钮（排队 / 插话）保留文字。
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QStyle, QStyleOptionToolButton, QStylePainter, QToolButton

from . import theme

GRID = 24.0
LINE = 1.9

# 每个图标的中文名（无障碍名/提示的默认值），也是图标集的清单
NAMES = {
    "history": "划线历史", "fit": "全景", "mouse": "中键截图", "settings": "设置", "close": "关闭",
    "branch": "分叉", "read": "划线读图", "pin": "钉到画布", "send": "发送", "toCanvas": "整图上画布",
    "capture": "截图", "record": "录屏", "stop": "完成", "dot": "收成圆点", "card": "卡片", "open": "展开",
    "freeze": "冻结", "follow": "跟随屏幕", "undo": "撤销一笔", "trash": "删除", "copy": "复制",
    "retry": "重新回答", "play": "播放", "ask": "追问", "search": "搜索", "locate": "定位",
    "spark": "预设", "image": "图片", "more": "更多", "pen": "圈画", "check": "完成",
    # 0.5.0
    "tidy": "整理", "terminal": "Agent 会话", "sync": "同步", "zoomin": "放大", "zoomout": "缩小",
    "palette": "主题", "previous": "上一张", "next": "下一张", "queue": "排队",
    "tail": "回到会话末尾", "folder": "选择文件夹", "keyboard": "快捷键",
    "lock": "锁定形态", "unlock": "解除锁定",
}


def _path_for(name: str):
    """返回 [(QPainterPath, kind)]；kind: 'stroke' | 'fill' | 'tone'（第二色描边）。"""
    P = QPainterPath
    out = []

    def line(*pts, kind="stroke"):
        p = P(QPointF(*pts[0]))
        for q in pts[1:]:
            p.lineTo(QPointF(*q))
        out.append((p, kind))
        return p

    def circle(cx, cy, r, kind="stroke"):
        p = P()
        p.addEllipse(QPointF(cx, cy), r, r)
        out.append((p, kind))

    def rrect(x, y, w, h, r, kind="stroke"):
        p = P()
        p.addRoundedRect(QRectF(x, y, w, h), r, r)
        out.append((p, kind))

    if name == "history":
        p = P()
        p.arcMoveTo(QRectF(4, 4, 16, 16), 160)
        p.arcTo(QRectF(4, 4, 16, 16), 160, -320)
        out.append((p, "stroke"))
        line((3.2, 6.8), (4.5, 10.6), (8.2, 9.4))
        line((12, 7.5), (12, 12), (15, 14))
    elif name == "fit":
        line((4, 9), (4, 4), (9, 4)); line((15, 4), (20, 4), (20, 9))
        line((20, 15), (20, 20), (15, 20)); line((9, 20), (4, 20), (4, 15))
        rrect(9, 9, 6, 6, 1.2)
    elif name == "mouse":
        rrect(6.5, 3, 11, 18, 5.5)
        line((12, 6.5), (12, 10.5))
        line((6.5, 12), (17.5, 12), kind="tone")
    elif name == "settings":
        for y, kx in ((6.5, 9), (12, 15.5), (17.5, 7.5)):
            line((4, y), (kx - 2.2, y)); line((kx + 2.2, y), (20, y)); circle(kx, y, 2.2)
    elif name == "close":
        line((6.5, 6.5), (17.5, 17.5)); line((17.5, 6.5), (6.5, 17.5))
    elif name == "branch":
        circle(7, 5, 2.2); circle(7, 19, 2.2); circle(17, 7, 2.2)
        line((7, 7.2), (7, 16.8))
        p = P(QPointF(17, 9.2))
        p.cubicTo(QPointF(17, 14), QPointF(8, 12), QPointF(7.2, 16.4))
        out.append((p, "stroke"))
    elif name == "read":
        line((4, 5.5), (20, 5.5)); line((4, 10.5), (9, 10.5)); line((4, 18.5), (20, 18.5))
        line((11, 10.5), (20, 10.5))
        line((11, 13.6), (20, 13.6), kind="tone")
    elif name == "pin":
        p = P(QPointF(9, 3.5))
        for q in ((15, 3.5), (14, 4.5), (14, 9.5), (17.5, 13.5), (6.5, 13.5), (10, 9.5), (10, 4.5)):
            p.lineTo(QPointF(*q))
        p.closeSubpath()
        out.append((p, "stroke"))
        line((12, 13.5), (12, 20.5))
    elif name in ("lock", "unlock"):
        rrect(5, 11, 14, 10, 2.2)
        p = P(QPointF(8.5, 11))
        p.lineTo(QPointF(8.5, 7.5))
        p.cubicTo(QPointF(8.5, 2.8), QPointF(15.5, 2.8), QPointF(15.5, 7.5))
        if name == "lock":
            p.lineTo(QPointF(15.5, 11))
        out.append((p, "stroke"))
        circle(12, 16, 1.2, "fill")
    elif name == "previous":
        line((15, 5), (8, 12), (15, 19))
    elif name == "next":
        line((9, 5), (16, 12), (9, 19))
    elif name == "tail":
        line((12, 3), (12, 16))
        line((6, 10), (12, 16), (18, 10))
        line((5, 21), (19, 21))
    elif name == "queue":
        line((3, 5), (18, 5))
        line((3, 11), (9, 11))
        line((3, 17), (7, 17))
        circle(16, 15, 5.5)
        line((16, 12), (16, 15), (18, 16))
    elif name == "keyboard":
        rrect(1.5, 5, 21, 14, 2.5)
        for y in (9, 12):
            for x in (6, 10, 14, 18):
                circle(x, y, 0.9, "fill")
        line((8, 15.5), (16, 15.5))
    elif name == "folder":
        line((2, 9), (2, 5), (9, 5), (12, 8), (22, 8), (22, 19), (2, 19), (2, 9))
    elif name == "send":
        p = P(QPointF(3.5, 11))
        for q in ((20.5, 3.5), (13.5, 20.5), (11, 13)):
            p.lineTo(QPointF(*q))
        p.closeSubpath()
        out.append((p, "stroke"))
        line((11, 13), (20.5, 3.5))
    elif name == "toCanvas":
        rrect(3, 8, 13, 12, 2)
        line((5.5, 17.5), (8.5, 13.8), (11, 16), (13.5, 13.5))
        line((12, 12), (20.5, 3.5)); line((14.5, 3.5), (20.5, 3.5), (20.5, 9.5))
    elif name == "capture":
        line((7, 3), (7, 17), (21, 17)); line((3, 7), (17, 7), (17, 21))
    elif name == "record":
        circle(12, 12, 8)
        circle(12, 12, 4.2, kind="fill")
    elif name == "stop":
        rrect(6.5, 6.5, 11, 11, 2.2, kind="fill")
    elif name == "dot":
        circle(12, 12, 3.2, kind="fill")
        line((3, 7.5), (7.5, 12), (3, 16.5)); line((21, 7.5), (16.5, 12), (21, 16.5))
    elif name == "card":
        rrect(3.5, 6, 17, 12, 2.4)
        line((7, 10.2), (17, 10.2)); line((7, 14), (13, 14))
    elif name == "open":
        rrect(4.5, 3, 15, 18, 2.4)
        line((8, 7.5), (16, 7.5)); line((8, 11.5), (16, 11.5)); line((8, 15.5), (13, 15.5))
    elif name == "freeze":
        for a in (90, 30, 150):
            dx, dy = 8.5 * math.cos(math.radians(a)), 8.5 * math.sin(math.radians(a))
            line((12 - dx, 12 - dy), (12 + dx, 12 + dy))
        for a in (90, 270):
            dx, dy = math.cos(math.radians(a)), math.sin(math.radians(a))
            cx, cy = 12 + 6 * dx, 12 + 6 * dy
            line((cx - 2.4, cy + 2.4 * dy), (cx, cy), (cx + 2.4, cy + 2.4 * dy))
    elif name == "follow":
        line((7, 5.5), (12, 10.5), (17, 5.5)); line((7, 12.5), (12, 17.5), (17, 12.5))
        line((6, 21), (18, 21), kind="tone")
    elif name == "undo":
        line((8.5, 5), (4, 9.5), (8.5, 14))
        p = P(QPointF(4, 9.5))
        p.lineTo(QPointF(14, 9.5))
        p.cubicTo(QPointF(18, 9.5), QPointF(20.5, 12), QPointF(20.5, 15))
        p.cubicTo(QPointF(20.5, 18), QPointF(18, 20), QPointF(14.5, 20))
        p.lineTo(QPointF(10, 20))
        out.append((p, "stroke"))
    elif name == "trash":
        line((4, 7), (20, 7)); line((9.5, 7), (9.5, 4), (14.5, 4), (14.5, 7))
        line((6.2, 7), (7.2, 20), (16.8, 20), (17.8, 7)); line((10, 11), (10, 16)); line((14, 11), (14, 16))
    elif name == "copy":
        rrect(8.5, 8.5, 12, 12, 2.2)
        line((15.5, 8.5), (15.5, 5), (13.5, 3.5), (5, 3.5), (3.5, 5), (3.5, 13.5), (5, 15.5), (8.5, 15.5))
    elif name == "retry":
        p = P()
        p.arcMoveTo(QRectF(4, 4, 16, 16), 60)
        p.arcTo(QRectF(4, 4, 16, 16), 60, 300)
        out.append((p, "stroke"))
        line((16.5, 2.5), (16, 5.3), (19.2, 6.4))
    elif name == "play":
        p = P(QPointF(8, 5))
        p.lineTo(QPointF(19, 12)); p.lineTo(QPointF(8, 19)); p.closeSubpath()
        out.append((p, "fill"))
    elif name == "ask":
        p = P()
        p.addRoundedRect(QRectF(3, 4, 18, 12.5), 4, 4)
        out.append((p, "stroke"))
        line((8, 16.5), (6.5, 20.5), (12, 16.5))
        line((12, 7.5), (12, 13)); line((9.2, 10.2), (14.8, 10.2))
    elif name == "search":
        circle(10.5, 10.5, 6); line((15, 15), (20, 20))
    elif name == "locate":
        circle(12, 12, 6.5); circle(12, 12, 1.8, kind="fill")
        line((12, 2.5), (12, 5.5)); line((12, 18.5), (12, 21.5)); line((2.5, 12), (5.5, 12)); line((18.5, 12), (21.5, 12))
    elif name == "spark":
        p = P(QPointF(12, 3))
        p.quadTo(QPointF(13, 11), QPointF(21, 12)); p.quadTo(QPointF(13, 13), QPointF(12, 21))
        p.quadTo(QPointF(11, 13), QPointF(3, 12)); p.quadTo(QPointF(11, 11), QPointF(12, 3))
        out.append((p, "fill"))
    elif name == "image":
        rrect(3, 5, 18, 14, 2.4)
        line((5.5, 16.5), (10, 11.5), (13.5, 15), (15.5, 13), (18.5, 16.5)); circle(16, 9, 1.4, kind="fill")
    elif name == "more":
        for x in (6, 12, 18):
            circle(x, 12, 1.7, kind="fill")
    elif name == "pen":
        line((4, 20), (5, 15.5), (15.5, 5), (19, 8.5), (8.5, 19), (4, 20))
        line((13, 7.5), (16.5, 11))
    elif name == "check":
        line((5, 12.5), (10, 17.5), (19, 7))
    elif name == "tidy":       # 三个对齐的块 + 连线：一键整理
        rrect(3.5, 4, 6, 5, 1.4); rrect(14.5, 4, 6, 5, 1.4); rrect(14.5, 15, 6, 5, 1.4)
        line((9.5, 6.5), (14.5, 6.5)); line((12, 6.5), (12, 17.5), (14.5, 17.5))
    elif name == "terminal":
        rrect(3, 4.5, 18, 15, 2.6)
        line((7, 9.5), (10, 12), (7, 14.5)); line((12, 15), (17, 15), kind="tone")
    elif name == "sync":
        p = P()
        p.arcMoveTo(QRectF(5, 5, 14, 14), 30)
        p.arcTo(QRectF(5, 5, 14, 14), 30, 150)
        out.append((p, "stroke"))
        p2 = P()
        p2.arcMoveTo(QRectF(5, 5, 14, 14), 210)
        p2.arcTo(QRectF(5, 5, 14, 14), 210, 150)
        out.append((p2, "stroke"))
        line((16.5, 3.5), (18.2, 7.6), (14, 8.2)); line((7.5, 20.5), (5.8, 16.4), (10, 15.8))
    elif name in ("zoomin", "zoomout"):
        circle(10.5, 10.5, 6.2); line((15.2, 15.2), (20, 20)); line((7.8, 10.5), (13.2, 10.5))
        if name == "zoomin":
            line((10.5, 7.8), (10.5, 13.2))
    elif name == "palette":
        p = P(QPointF(12, 3.5))
        p.cubicTo(QPointF(4, 3.5), QPointF(2, 12), QPointF(5, 16.5))
        p.cubicTo(QPointF(7.5, 20.5), QPointF(11, 19.5), QPointF(12, 17.5))
        p.cubicTo(QPointF(13, 15.5), QPointF(15, 15), QPointF(17.5, 15))
        p.cubicTo(QPointF(21, 15), QPointF(21.5, 11), QPointF(20, 8.5))
        p.cubicTo(QPointF(18.5, 5.5), QPointF(15.5, 3.5), QPointF(12, 3.5))
        out.append((p, "stroke"))
        circle(8, 9, 1.4, kind="fill"); circle(12.5, 7.5, 1.4, kind="fill"); circle(16.5, 10, 1.4, kind="fill")
    else:
        raise KeyError(name)
    return out


def draw_icon(p: QPainter, name: str, rect, color: QColor = None, tone: QColor = None):
    """在 rect 里画图标（矢量，跟随 painter 的变换与 DPR）。tone=第二色（如划线的琥珀下划线）。"""
    rect = QRectF(rect)
    color = QColor(color or theme.INK)
    tone = QColor(tone) if tone is not None else (theme.GLOSS if name == "read" else color)
    s = min(rect.width(), rect.height()) / GRID
    p.save()
    p.setRenderHint(QPainter.Antialiasing)
    p.translate(rect.center().x() - 12 * s, rect.center().y() - 12 * s)
    p.scale(s, s)
    for path, kind in _path_for(name):
        if kind == "fill":
            p.setPen(Qt.NoPen)
            p.setBrush(color)
        else:
            p.setPen(QPen(tone if kind == "tone" else color, LINE + (0.6 if kind == "tone" else 0),
                          Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
        p.drawPath(path)
    p.restore()


class _Engine(QIconEngine):
    def __init__(self, name, color, on_color, tone):
        super().__init__()
        self.name, self.color, self.on_color, self.tone = name, color, on_color, tone

    def _col(self, mode, state):
        if mode == QIcon.Disabled:
            c = QColor(self.color)
            c.setAlpha(100)
            return c
        return self.on_color if state == QIcon.On else self.color

    def paint(self, p, rect, mode, state):
        if mode == QIcon.Disabled:
            # 先整体画实色，再整体降透明度：重叠的笔画不会叠出更深的颜色
            dpr = p.device().devicePixelRatioF() if p.device() is not None else 1.0
            layer = QPixmap(max(1, int(rect.width() * dpr)), max(1, int(rect.height() * dpr)))
            layer.fill(Qt.transparent)
            lp = QPainter(layer)
            draw_icon(lp, self.name, QRectF(0, 0, layer.width(), layer.height()), self.color, self.tone)
            lp.end()
            layer.setDevicePixelRatio(dpr)
            p.save()
            p.setOpacity(0.4)
            p.drawPixmap(QRectF(rect), layer, QRectF(layer.rect()))
            p.restore()
            return
        tone = self.on_color if state == QIcon.On else self.tone
        draw_icon(p, self.name, QRectF(rect), self._col(mode, state), tone)

    def _render(self, w, h, mode, state, dpr=1.0):
        # 按钮每次重画都会来要图：画布每帧都重画时（平移 / 缩放），工具条十来个图标每帧重新光栅化矢量路径。
        # 画好的图按 尺寸 / 状态 / 当前颜色值 缓存（主题切换是原地改写 QColor，所以键里放的是 rgba 值，不是对象）
        key = (w, h, mode, state, round(dpr, 3), self.name,
               QColor(self.color).rgba() if self.color is not None else 0,
               QColor(self.on_color).rgba() if self.on_color is not None else 0,
               QColor(self.tone).rgba() if self.tone is not None else 0,
               theme.INK.rgba(), theme.GLOSS.rgba())
        pm = _rendered.get(key)
        if pm is None:
            pm = self._render_now(w, h, mode, state, dpr)
            if len(_rendered) > 512:
                _rendered.clear()
            _rendered[key] = pm
        return pm

    def _render_now(self, w, h, mode, state, dpr=1.0):
        pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        self.paint(p, QRect(0, 0, pm.width(), pm.height()), mode, state)
        p.end()
        pm.setDevicePixelRatio(dpr)
        return pm

    def pixmap(self, size, mode, state):
        return self._render(size.width(), size.height(), mode, state)

    def scaledPixmap(self, size, mode, state, scale):
        return self._render(size.width(), size.height(), mode, state, scale)

    def clone(self):
        return _Engine(self.name, self.color, self.on_color, self.tone)

    def key(self):
        return "sdd-vector"


_cache: dict = {}
_rendered: dict = {}         # _Engine._render 的结果（见那里的说明）


def icon(name: str, color: QColor = None, on_color: QColor = None, tone: QColor = None) -> QIcon:
    color = QColor(color or theme.INK)
    on_color = QColor(on_color or QColor("white"))
    tone = QColor(tone) if tone is not None else (theme.GLOSS if name == "read" else color)
    k = (name, color.rgba(), on_color.rgba(), tone.rgba())
    if k not in _cache:
        _path_for(name)                 # 名字不存在时立刻报错
        _cache[k] = QIcon(_Engine(name, color, on_color, tone))
    return _cache[k]


def tooltip(label: str, tip: str = "", shortcut: str = "") -> str:
    head = label + (f"（{shortcut}）" if shortcut else "")
    return head + ("\n" + tip if tip else "")


class IconButton(QToolButton):
    """工具条按钮。obj_name 是给录屏/自动化用的稳定选择器（sdd-<面>-<动作>）。

    text 为空 → 纯图标的正方形按钮；text 非空 → 图标 + 短文字（用于含义需要文字的概念）。"""

    def __init__(self, obj_name: str, icon_name: str, label: str = "", tip: str = "", shortcut: str = "",
                 parent=None, checkable=False, text: str = "", primary=False, size: int = theme.BTN,
                 icon_px: int = theme.ICON, segment=False):
        super().__init__(parent)
        if segment:                       # 分段控件里的一格：按下 = 浅一档的底 + 墨色图标（不是强调色铺底）
            self.setProperty("segment", True)
        label = label or NAMES.get(icon_name, icon_name)
        self.setObjectName(obj_name)
        self.setAccessibleName(label)
        self.setAccessibleDescription(tip or label)
        self.setToolTip(tooltip(label, tip, shortcut))
        self.setCheckable(checkable)
        # 只接受 Tab 焦点：鼠标点过之后不顶着焦点环，也不把焦点从输入框里抢走；键盘用户照样能 Tab 到
        self.setFocusPolicy(Qt.TabFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.icon_name = icon_name
        if primary:
            self.setProperty("primary", True)
        self.refresh_icon()
        self.setIconSize(QSize(icon_px, icon_px))
        theme.register_icon_button(self)
        if text:
            self.setText(text)
            self.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
            self.setMinimumHeight(size)
        else:
            self.setToolButtonStyle(Qt.ToolButtonIconOnly)
            self.setProperty("iconOnly", True)
            self.setFixedSize(size, size)

    def set_icon_name(self, name: str):
        self.icon_name = name
        self.refresh_icon()

    def refresh_icon(self):
        """按当前主题的墨色 / 按下色重建图标（切换主题时由 theme.apply 调用）。"""
        primary = bool(self.property("primary"))
        if self.property("segment"):
            self.setIcon(icon(self.icon_name, theme.MUTED, on_color=theme.INK))
            return
        self.setIcon(icon(self.icon_name, theme.ON_ACCENT if primary else None, on_color=theme.ON_ACCENT))

    # ---- 按下的手感（像 iOS 按钮）：按下时图标轻轻缩小，松开后弹簧弹回。只给纯图标按钮；动效关闭时不做
    PRESS_SCALE = 0.84

    def _press_anim(self, down: bool):
        from . import motion
        if self.toolButtonStyle() != Qt.ToolButtonIconOnly or not motion.enabled():
            return
        import time
        t0, start = time.perf_counter(), getattr(self, "_press_t", 0.0)

        def tick(now, _dt):
            try:
                x = now - t0
                e = motion.spring(x, 0.12, 1.0) if down else motion.spring(x, 0.32, 0.6)
                self._press_t = motion.lerp(start, 1.0 if down else 0.0, e)
                done = x > (0.2 if down else 0.6)
                if done:
                    self._press_t = 1.0 if down else 0.0
                self.update()
                return not done
            except RuntimeError:          # 按钮已经删掉
                return False
        motion.ticker().add(("press", id(self)), tick)

    def mousePressEvent(self, e):
        super().mousePressEvent(e)
        if e.button() == Qt.LeftButton:
            self._press_anim(True)

    def mouseReleaseEvent(self, e):
        super().mouseReleaseEvent(e)
        self._press_anim(False)

    def changeEvent(self, e):
        self._face = None
        super().changeEvent(e)

    def paintEvent(self, e):
        if self.toolButtonStyle() != Qt.ToolButtonIconOnly or self.menu() is not None:
            super().paintEvent(e)
            return
        # 样式类在模块顶部导入：这里每帧要跑十几次，函数内的 import 每次都要过 PySide 的导入钩子
        opt = QStyleOptionToolButton()
        self.initStyleOption(opt)
        t = getattr(self, "_press_t", 0.0)
        if abs(t) < 1e-3:
            # 半透明工具条随画布重绘。只缓存当前状态的按钮，不把背后的画布烤进图里。
            dpr = self.devicePixelRatioF()
            # opt.iconSize 由本帧的 QStyleOption 持有，缓存里只保存数值。
            key = (opt.state, opt.activeSubControls, opt.features, opt.icon.cacheKey(), opt.iconSize.toTuple(),
                   opt.palette.cacheKey(), opt.rect.size().toTuple(), dpr)
            face = getattr(self, "_face", None)
            if face is None or face[0] != key:
                pm = QPixmap(math.ceil(self.width() * dpr), math.ceil(self.height() * dpr))
                pm.setDevicePixelRatio(dpr)
                pm.fill(Qt.transparent)
                with QPainter(pm) as painter:
                    self.style().drawComplexControl(QStyle.CC_ToolButton, opt, painter, self)
                self._face = key, pm
            with QPainter(self) as painter:
                painter.drawPixmap(0, 0, self._face[1])
            return
        ic = opt.icon
        opt.icon = QIcon()                 # 底板照常由样式表画，图标自己按比例画
        p = QStylePainter(self)
        p.drawComplexControl(QStyle.CC_ToolButton, opt)
        s = 1.0 - (1.0 - self.PRESS_SCALE) * t        # 弹回时 t 会略小于 0：图标略大一点再落定
        sz = self.iconSize()
        mode = QIcon.Disabled if not self.isEnabled() else (QIcon.Active if self.underMouse() else QIcon.Normal)
        state = QIcon.On if self.isChecked() else QIcon.Off
        w, h = sz.width() * s, sz.height() * s
        r = QRectF((self.width() - w) / 2, (self.height() - h) / 2, w, h)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        pm = ic.pixmap(sz, self.devicePixelRatioF(), mode, state)
        p.drawPixmap(r, pm, QRectF(pm.rect()))
        p.end()
