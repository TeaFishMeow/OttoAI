"""画布蒙版：半透明、无限平移缩放、节点树。

交互约定（尽量少的按键与按钮）：
- 选中一个节点，下面就贴着一个输入框——直接打字回车 = 从这里分叉提问。
- 截图后图片跟着鼠标走：点在某个节点上 = 从该节点分叉（点在草稿上 = 追加图片）；点在空白处 = 新话题。
- 草稿节点的图上直接拖动 = 圈画；右键图片 = 撤销一笔。
- 节点形态默认由结构自动决定（见 layout.py），双击切换 卡片/展开，右上角"–"收成圆点；拖右下角调大小。
- 空白处拖动 = 平移，滚轮 = 缩放（展开节点内容超长时滚轮滚动内容），Esc = 隐藏蒙版。

0.5.0：
- 展开的节点把"问题 / 图 / 回答"分开：问题固定在上面（最多三行，点一下看全文），图是一排缩略图（点一下 =
  灯箱，同一张图从缩略图的位置放大过去；灯箱里可以缩放到原始分辨率、拖动平移），只有回答在下面自己滚动。
  草稿仍然显示大图，用来圈画；录屏缩略图上横向移动 = 预览。
- 右键拖动 = 游览：从按下处到指针画一个箭头，箭头就是速度向量（拖得越远走得越快），松开立即停下；
  右键不拖 = 菜单。
- 一键整理（工具条 / L / Shift+L / Ctrl+Shift+L）：整理当前连通块、整理全部、整理全部并调整显示尺度；Ctrl+Z 撤销。
- 主题：所有颜色来自 theme.py，热切换。
- Agent 会话：会话头 + 一条链；所有入口都只往链尾接。
"""
from __future__ import annotations

from bisect import bisect_right
from functools import lru_cache
import math
import os
import re
import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import (QAbstractTextDocumentLayout, QAction, QColor, QCursor, QFont, QFontMetricsF, QKeySequence,
                           QPainter, QPainterPath, QPalette, QPen, QPixmap, QPixmapCache, QPolygonF, QTextDocument,
                           QShortcut, QTextCursor, QTextLayout, QTextOption, QTransform)
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFrame, QGraphicsItem, QGraphicsObject, QGraphicsPixmapItem,
                               QGraphicsScene, QGraphicsView, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMenu, QPlainTextEdit, QPushButton, QSizePolicy, QSlider,
                               QToolButton, QVBoxLayout, QWidget)

from . import compositor, dxgi, layout, motion, theme
from .ai import SYSTEM_CHAT, ChatImage
from .find import FindPanel
from .icons import IconButton, draw_icon, icon
from .mathtex import extract, preview_text, selection_text, streaming_text
from .qtutil import (ACCENT, CARD, CARD_EDGE, INK, MUTED, UNDERLINE, attachment_images, draw_strokes,
                     run_task, screen_at_cursor)
from .store import DONE, DRAFT, ERROR, PENDING, STREAMING, ChainError, Stroke
from .widgets import FlowLayout
from .winhooks import exclude_from_capture, force_foreground, gpu_alpha_window

CARD_W = 280
HEADER = 30        # 没有提示词的草稿：顶上一条状态
PAD = 12
TOP = 14           # 卡片 / 展开：提示词第一行的上边（悬停动作条骑在上边缘，往下让出 2px）
CORNER_GAP = 10    # 提示词第一行和右上角时间之间的空隙
THUMB_MAX = 120    # 卡片里那张图最高多少
GRIP = 16
SCRUB_STRIP = 16   # 草稿录屏底部的时间条热区高度
ACT = 24           # 节点悬停动作的格子宽度（图标 16px + 留白）
THUMB_H = 64       # 展开节点里缩略图的高度
PROMPT_LINES = 3   # 展开节点里问题区最多显示几行（点一下看全文）
PROMPT_CARD_LINES = 2
SESSION_H = 96     # 会话头卡片高度：标题栏 + 状态 + 目录
CLICK_SLOP = 4     # 按下到松开移动不超过这么多像素 = 单击（缩略图 → 灯箱）
PILL_H = 24        # 0.6.0 "提示词条"形态：一行，只有用户的提示词
PILL_MAX_W = 300
HUB_Y = 12         # 连线挂点：节点左边缘、距顶 12px（圆点形态就是圆心）。所有形态的挂点在同一高度
PREVIEW_DELAY = 220
FLUSH_MS = 60          # 流式回答的刷新间隔（最短）
FLUSH_MAX_MS = 250
BTW_RE = re.compile(r"^/btw(?:\s+(.*))?$", re.S | re.I)   # 输入框里的 /btw 问题：一次性旁问，不进主线

# 节点上的悬停动作：key -> (图标, 中文名, 说明)
NODE_ACTIONS = {
    "branch": ("branch", "分叉", "B"),
    "continue": ("ask", "在会话末尾接着问", "B"),
    "read": ("read", "划线读图", "G"),
    "open": ("open", "展开", "双击 / 3"),
    "card": ("card", "收成卡片", "双击 / 2"),
    "dot": ("dot", "收成圆点", "1"),
    "prompt": ("card", "提示词条", "4"),
    "terminal": ("terminal", "打开终端", "T"),
    "sync": ("sync", "同步终端里的轮次", "S"),
}

# 显示形态：(形态, 名字, 图标, 快捷键)。从小到大：圆点 < 提示词条 < 卡片 < 展开
MODE_CHOICES = (("auto", "自动", "fit", "0"), ("dot", "圆点", "dot", "1"),
                ("prompt", "提示词条", "card", "4"), ("card", "卡片", "card", "2"),
                ("open", "展开", "open", "3"))

# 会话状态 → 颜色键（theme.color）
SESSION_STATE_COLOR = {"idle": "ok", "busy": "gloss", "approval": "accent", "draft": "gloss", "checking": "muted",
                       "unknown": "muted", "replaced": "danger"}


def status_dot(color: QColor, d: int = 10) -> "QIcon":
    from PySide6.QtGui import QIcon
    pm = QPixmap(d * 2, d * 2)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setPen(Qt.NoPen)
    p.setBrush(color)
    p.drawEllipse(QRectF(2, 2, d * 2 - 4, d * 2 - 4))
    p.end()
    pm.setDevicePixelRatio(2)
    return QIcon(pm)


def _sep():
    f = QFrame()
    f.setProperty("role", "sep")
    f.setFixedWidth(1)
    return f


def _font(px=13, bold=False, weight=None):
    f = QFont()
    f.setPixelSize(px)
    if weight is not None:
        f.setWeight(weight)
    else:
        f.setBold(bold)
    return f


def _shadow(p: QPainter, r: QRectF, radius: float, lift: float = 1.0):
    """柔和投影：几层逐渐变大、变淡的圆角矩形（比模糊效果便宜，缩放时也稳定）。lift 越大越"浮"。"""
    k = theme.SHADOW * lift
    if k <= 0:
        return
    p.save()
    p.setPen(Qt.NoPen)
    for grow, dy, a in ((1.0, 1.0, 34), (3.0, 3.0, 20), (6.0, 6.0, 11), (10.0, 10.0, 5)):
        p.setBrush(QColor(0, 0, 0, int(a * k)))
        p.drawRoundedRect(r.adjusted(-grow * 0.6, -grow * 0.2 + dy * 0.5, grow * 0.6, grow * 0.6 + dy * 0.5),
                          radius + grow * 0.6, radius + grow * 0.6)
    p.restore()


def _surface(p: QPainter, r: QRectF, radius: float, edge: QColor, edge_w: float = 1.0, halo: bool = False,
             lift: float = 1.0, highlight: bool = None):
    """卡片的底：投影 → 底色 → 顶部一条极淡的高光（深色主题，像玻璃的上沿）→ 描边 → 选中时外圈的光晕。
    highlight 为 None 时按卡片高度决定要不要那条高光（九宫格的小样张要按目标卡片的高度来）。"""
    if highlight is None:
        highlight = r.height() > 30
    _shadow(p, r, radius, lift)
    if halo:
        p.setPen(QPen(theme.color("accent", 46), 5))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r.adjusted(-1.5, -1.5, 1.5, 1.5), radius + 1.5, radius + 1.5)
    p.setPen(Qt.NoPen)
    p.setBrush(CARD)
    p.drawRoundedRect(r, radius, radius)
    if theme.DARK and theme.SHADOW > 0 and highlight:
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(r, radius, radius)
        p.setClipPath(clip)
        p.setPen(QPen(QColor(255, 255, 255, 14), 1))
        p.drawLine(QPointF(r.left() + radius, r.top() + 0.5), QPointF(r.right() - radius, r.top() + 0.5))
        p.restore()
    p.setPen(QPen(edge, edge_w))
    p.setBrush(Qt.NoBrush)
    p.drawRoundedRect(r.adjusted(edge_w / 2, edge_w / 2, -edge_w / 2, -edge_w / 2), radius, radius)


# ---- 九宫格底板：动画中的卡片每帧都要画底板（投影 4 层 + 底色 + 描边，GPU 视口上每个圆角都要 CPU 三角化）。
#      按设备像素画一张小样张，四个角原样贴、四条边和中间拉伸——拉伸的部分在每一层里都是直的，结果和直接画一样。
_SURF_MARGIN = 13          # 卡片外沿到样张边的距离：最大一层投影向下伸出 11、光晕 4，再留 1 给抗锯齿
_SURF_TILES: dict = {}


def _surface_tile(radius, edge: QColor, edge_w, halo, lift, scale, highlight, phase, height=None):
    """返回 (样张, 外沿, 左, 上, 右, 下)，都是设备像素。卡片四条边在目标上的小数部分 phase = (左, 上, 右, 下)
    原样画进样张（卡片边落在 外沿 + 左相位 …），所以贴出来和直接画在同一处，悬停开始 / 结束时边框不会跳半个像素。
    后四个是四角的宽 / 高（含外沿），中间留 2 像素给拉伸。
    投影每层的弯曲部分：横向在卡片外沿往里 radius 以内，纵向上边 radius + 9、下边 radius 以内（见 _shadow 的偏移）。
    height 不为 None：卡片太矮（提示词条、刚从小圆点长出来）放不下上下两块角，只做横向三段——整张高度不拉伸，
    左右圆角原样贴，中间直边横向拉。这时返回的上 / 下为 0 作标记。"""
    # 浮起 / 拿起进度是连续的：量化到 1/32 级（投影透明度每级差不到 1/255）就够顺滑，
    # 否则悬停、拖动时每帧都是新样张，缓存永远不命中。
    lift = round(lift * 32) / 32
    if height is not None:
        height = round(height * 16) / 16
    key = (round(radius, 2), edge.rgba(), edge_w, halo, lift, round(scale, 3), highlight, phase,
           theme.CARD.rgba(), theme.SHADOW, theme.DARK, height)
    tile = _SURF_TILES.pop(key, None)
    if tile is not None:
        _SURF_TILES[key] = tile                 # 最近用过的排到最后
        return tile
    margin = math.ceil(_SURF_MARGIN * scale)
    left = right = margin + math.ceil((radius + 1) * scale) + 1
    fl, ft, fr, fb = phase
    x0 = margin + fl
    if height is not None:
        w = left + 2 + right
        y0 = margin + ft
        h = int(math.ceil(y0 + height + margin + 1))
        pm = QPixmap(w, h)
        pm.fill(Qt.transparent)
        with QPainter(pm) as q:
            q.setRenderHint(QPainter.Antialiasing)
            q.scale(scale, scale)
            card = QRectF(x0 / scale, y0 / scale, (w - margin - 1 + fr - x0) / scale, height / scale)
            _surface(q, card, radius, edge, edge_w, halo, lift, highlight)
        if len(_SURF_TILES) >= 96:              # 浮起 / 悬停 / 形态过渡中每帧的样张都不同：只留最近的
            _SURF_TILES.pop(next(iter(_SURF_TILES)))
        tile = _SURF_TILES[key] = (pm, margin, left, 0, right, 0)
        return tile
    top = margin + math.ceil((radius + 10) * scale) + 1
    bottom = margin + math.ceil((radius + 1) * scale) + 1
    w, h = left + 2 + right, top + 2 + bottom
    pm = QPixmap(w, h)
    pm.fill(Qt.transparent)
    y0 = margin + ft
    with QPainter(pm) as q:
        q.setRenderHint(QPainter.Antialiasing)
        q.scale(scale, scale)
        card = QRectF(x0 / scale, y0 / scale, (w - margin - 1 + fr - x0) / scale, (h - margin - 1 + fb - y0) / scale)
        _surface(q, card, radius, edge, edge_w, halo, lift, highlight)
    if len(_SURF_TILES) >= 96:              # 浮起 / 悬停 / 形态过渡中每帧的样张都不同：只留最近的
        _SURF_TILES.pop(next(iter(_SURF_TILES)))
    tile = _SURF_TILES[key] = (pm, margin, left, top, right, bottom)
    return tile


def _split_px(v: float):
    """设备坐标 → (整数部分, 小数部分)，小数取到 1/16 像素（样张按相位缓存，太细会每帧都是新的）。"""
    i = math.floor(v)
    f = round((v - i) * 16) / 16
    if f >= 1:
        i, f = i + 1, 0.0
    return i, f


def _device_xform(dpr: float) -> QTransform:
    """乘上 painter 自带的 DPR 缩放后恰好是单位矩阵（1/dpr·dpr 在浮点下不一定精确等于 1，差一点就会走慢路径）。"""
    k = 1.0 / dpr
    for _ in range(4):
        if k * dpr == 1.0:
            break
        k = math.nextafter(k, 2.0 if k * dpr < 1.0 else 0.0)
    return QTransform.fromScale(k, k)


def _device_frame(p: QPainter):
    """(场景 → 设备像素的变换, dpr)。只允许平移 + 等比缩放（节点不会旋转）；否则返回 None。"""
    t = p.worldTransform()
    if t.type() not in (QTransform.TxNone, QTransform.TxTranslate, QTransform.TxScale) or abs(t.m11() - t.m22()) > 1e-9 or t.m11() <= 0:
        return None
    dev = p.device()
    dpr = dev.devicePixelRatioF() if dev is not None else 1.0
    return t * QTransform.fromScale(dpr, dpr), dpr


def _draw_surface(p: QPainter, r: QRectF, radius: float, edge: QColor, edge_w: float = 1.0, halo: bool = False,
                  lift: float = 1.0):
    """和 _surface 画出来一样，但用缓存的九宫格样张贴：每帧只是 9 次贴图。卡片太小或有旋转时退回直接画。"""
    frame = _device_frame(p)
    if frame is None or r.width() < 2 * radius + 4:
        _surface(p, r, radius, edge, edge_w, halo, lift)
        return
    to_dev, dpr = frame
    scale = to_dev.m11()
    card = to_dev.mapRect(r)
    (il, fl), (it, ft) = _split_px(card.left()), _split_px(card.top())
    (ir, fr), (ib, fb) = _split_px(card.right()), _split_px(card.bottom())
    short = r.height() < 2 * radius + 13
    # 太矮的卡片（提示词条等）：上下角放不下，改成不纵向拉伸的横向三段
    height = (ib + fb) - (it + ft) if short else None
    pm, margin, left, top, right, bottom = _surface_tile(radius, edge, edge_w, halo, lift, scale, r.height() > 30,
                                                         (fl, ft, fr, fb), height)
    # 目标格线在整数设备像素上：四角 1:1 贴（不重采样，和直接画一样锐利），相邻格之间没有缝
    x0, y0 = il - margin, it - margin
    if short:
        y3 = y0 + pm.height()
        ys, sy = (y0, y3), (0, pm.height())
    else:
        x3, y3 = ir + 1 + margin, ib + 1 + margin
        if x3 - x0 < left + right or y3 - y0 < top + bottom:
            _surface(p, r, radius, edge, edge_w, halo, lift)
            return
        ys, sy = (y0, y0 + top, y3 - bottom, y3), (0, top, pm.height() - bottom, pm.height())
    x3 = ir + 1 + margin
    if x3 - x0 < left + right:
        _surface(p, r, radius, edge, edge_w, halo, lift)
        return
    xs = (x0, x0 + left, x3 - right, x3)
    sw, sh = pm.width(), pm.height()
    sx = (0, left, sw - right, sw)
    p.save()
    p.setWorldTransform(_device_xform(dpr))
    p.setRenderHint(QPainter.SmoothPixmapTransform, False)     # 拉伸的只是纯色 / 直线段，最近邻就够，也最快
    for i in range(3):
        for j in range(len(ys) - 1):
            if xs[i + 1] > xs[i] and ys[j + 1] > ys[j]:
                p.drawPixmap(QRect(xs[i], ys[j], xs[i + 1] - xs[i], ys[j + 1] - ys[j]), pm,
                             QRect(sx[i], sy[j], sx[i + 1] - sx[i], sy[j + 1] - sy[j]))
    p.restore()


# ---- 分块快照：以前节点正文快照是一张 QPixmap，宽高被硬截到 4096 设备像素。4 倍设备比例下 1120×330 的卡片
#      是 4480×1320：右边 384 列直接没有画（正文缺块）。现在按不超过 _SNAP_TILE 的块拼出来，不再裁切；
#      总像素超过预算时等比降低清晰度（保留完整内容），而不是截断。
_SNAP_TILE = 2048
_SNAP_MAX_PIXELS = 12_000_000       # 约 48 MB / 张：极限放大时宁可稍糊一点，也不吃掉几百 MB 显存


class _Tiles:
    """按设备像素渲染的节点快照，分成若干块。每块额外带 1px 邻居边（贴图做平滑缩放时跨块不出现接缝），
    实际绘制只取核心区域。tiles: [(核心 x, y, 块原点 x, y, 宽, 高, QPixmap)]，单位都是整张快照的设备像素。"""
    __slots__ = ("width", "height", "tiles", "scale")

    def __init__(self, width, height, tiles, scale=1.0):
        self.width, self.height, self.tiles, self.scale = width, height, tiles, scale

    def isNull(self):
        return not self.tiles or self.width <= 0 or self.height <= 0

    def __bool__(self):
        return not self.isNull()


def _fit_snapshot_scale(s: float, w: float, h: float) -> float:
    """请求的清晰度 s 让快照超过像素预算时等比降低；内容一个像素都不裁。"""
    if w <= 0 or h <= 0 or s <= 0:
        return max(s, 1e-3)
    if w * s * h * s <= _SNAP_MAX_PIXELS:
        return s
    return math.sqrt(_SNAP_MAX_PIXELS / (w * h))


def _tiled_pixmap(w: int, h: int, scale: float, draw) -> _Tiles:
    """把 w×h 设备像素的快照分块画出来。draw(q) 在整张快照的设备像素坐标系里作画。"""
    tiles = []
    for ty in range(0, h, _SNAP_TILE):
        th = min(_SNAP_TILE, h - ty)
        for tx in range(0, w, _SNAP_TILE):
            tw = min(_SNAP_TILE, w - tx)
            x0, y0 = max(0, tx - 1), max(0, ty - 1)
            x1, y1 = min(w, tx + tw + 1), min(h, ty + th + 1)
            pm = QPixmap(x1 - x0, y1 - y0)
            if pm.isNull():
                continue
            pm.fill(Qt.transparent)
            with QPainter(pm) as q:
                q.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
                q.translate(-x0, -y0)
                draw(q)
            tiles.append((tx, ty, x0, y0, tw, th, pm))
    return _Tiles(w, h, tiles, scale)


def _draw_tiles_device(p: QPainter, tiles: _Tiles, x: int, y: int):
    """1:1 设备像素贴图（不重采样）：快照左上角落在设备坐标 (x, y)，调用方已把世界变换设成设备像素。"""
    for tx, ty, x0, y0, tw, th, pm in tiles.tiles:
        p.drawPixmap(QRect(x + tx, y + ty, tw, th), pm, QRect(tx - x0, ty - y0, tw, th))


def _draw_tiles_rect(p: QPainter, tiles: _Tiles, target: QRectF):
    """把整张分块快照平滑贴进 target（快照整幅对应 target）。跨块取样用每块的 1px 邻居边，核心区域用裁剪分开。"""
    if tiles.isNull():
        return
    sx = target.width() / tiles.width
    sy = target.height() / tiles.height
    for tx, ty, x0, y0, tw, th, pm in tiles.tiles:
        core = QRectF(target.left() + tx * sx, target.top() + ty * sy, tw * sx, th * sy)
        if x0 == tx and y0 == ty and pm.width() == tw and pm.height() == th:
            p.drawPixmap(core, pm, QRectF(pm.rect()))
            continue
        full = QRectF(target.left() + x0 * sx, target.top() + y0 * sy, pm.width() * sx, pm.height() * sy)
        p.save()
        p.setClipRect(core, Qt.IntersectClip)
        p.drawPixmap(full, pm, QRectF(pm.rect()))
        p.restore()


def _grab_clear(w: QWidget) -> QPixmap:
    """小部件拍成透明底的图（只有它自己画的东西）。QWidget.grab() 会先铺一层窗口底色：
    半透明的工具条拍出来再叠回画布上，底下的蒙版就成了两层。"""
    from PySide6.QtGui import QRegion
    dpr = w.devicePixelRatioF()
    pm = QPixmap(math.ceil(w.width() * dpr), math.ceil(w.height() * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.transparent)
    w.render(pm, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    return pm


def _when(ts: float) -> str:
    """角落里的时间（完整时间在工具提示里）。和列表、下拉项同一种写法。"""
    return theme.corner_time(ts)


CORNER_FONT_PX = 11
CORNER_ICON = 13


def _corner_width(meta) -> float:
    ic, txt, _col = meta
    w = QFontMetricsF(_font(CORNER_FONT_PX)).horizontalAdvance(txt)
    return w + (CORNER_ICON + 4 if ic else 0)


def _paint_corner(p: QPainter, meta, right: float, top: float, h: float):
    """右上角：小图标（会话 / 划线 / 一次性分叉）+ 时间或一两个字的状态，右对齐到 right，在 [top, top+h] 里竖直居中。"""
    ic, txt, col = meta
    w = _corner_width(meta)
    x = right - w
    if ic:
        tone = ACCENT if ic == "terminal" else (UNDERLINE if ic == "pin" else MUTED)
        draw_icon(p, ic, QRectF(x, top + (h - CORNER_ICON) / 2, CORNER_ICON, CORNER_ICON), tone)
        x += CORNER_ICON + 4
    p.setPen(col)
    p.setFont(_font(CORNER_FONT_PX))
    p.drawText(QRectF(x, top, right - x + 1, h), Qt.AlignVCenter | Qt.AlignLeft, txt)
    return QRectF(right - w, top, w, h)


LIVE_LINES = 5       # 进行中：展开的节点里显示最近几步（进展区高度固定，更新时不重新排版）
STEP_H = 18.0


def _fmt_secs(s) -> str:
    s = max(0, int(s or 0))
    h, rest = divmod(s, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _step_parts(kind: str, title: str):
    """一步的（前缀, 文字, 颜色）：工具调用 ›，中途说明淡色，追问用强调色。"""
    if kind == "steer":
        return "↳ ", "追问：" + title, ACCENT
    if kind == "say":
        return "  ", title, MUTED
    return "› ", title, INK


def _paint_steps(p: QPainter, steps, x: float, y: float, w: float, h: float = STEP_H):
    """画几行步骤（每行一步，放不下省略）。返回画到的 y。"""
    p.setFont(_font(12))
    fm = p.fontMetrics()
    pw = fm.horizontalAdvance("› ")
    for kind, title in steps:
        pre, text, col = _step_parts(kind, title)
        p.setPen(MUTED if kind != "steer" else col)
        p.drawText(QRectF(x, y, pw, h), Qt.AlignVCenter | Qt.AlignLeft, pre)
        p.setPen(col)
        p.drawText(QRectF(x + pw, y, w - pw, h), Qt.AlignVCenter | Qt.AlignLeft,
                   fm.elidedText(text, Qt.ElideRight, int(w - pw)))
        y += h
    return y


def _markdown_builder(text, font, color, width, dpr, spans, previous=None):
    from .mathtex import apply_markdown
    # Capture theme and font on the GUI thread. Preview and final layout must
    # have identical cursor positions, including embedded math objects.
    style = f"code{{background:{theme.CODE_HEX};}} a{{color:{theme.GLOSS_HEX};}}"

    def create(preview=False, cancel=None):
        doc = QTextDocument()
        doc.setUndoRedoEnabled(False)
        doc.setDefaultFont(font)
        doc.setDefaultStyleSheet(style)
        doc.setIndentWidth(18)
        doc.setLayoutEnabled(False)
        apply_markdown(doc, text, font.pixelSize(), color, dpr, max_w=width, spans=spans,
                       preview=preview, cancel=cancel, previous_images=previous)
        doc.setTextWidth(width + 2 * doc.documentMargin())
        if not (cancel and cancel()):
            doc.setLayoutEnabled(True)
        return doc
    return create


_MARKUP = re.compile(r'`|\*\*|__|~~|\]\(|(?m:^[ ]{0,3}(?:#{1,6}|>|[-*+])\s)|(?<!\w)[*_]\S.+?[*_](?!\w)')
_TABLE = re.compile(r'(?m)^ {0,3}\|.*\|[ \t]*$')
SNIP_MAX_H = 96.0      # 卡片里回答开头最多这么高（一个行间公式算一行，但再高也只露出这么多）


@lru_cache(maxsize=128)
def _card_preview(prefix):
    return preview_text(prefix)[:240]


@lru_cache(maxsize=128)
def _snippet_markdown(md: str, soft: int = 360, window: int = 240, hard: int = 1600) -> str:
    """卡片只显示回答的开头。优先在段落、换行、句末处截断，不切开公式和代码块，排版结果和展开后的开头一致。"""
    if len(md) <= soft:
        return md
    # 只扫描有机会显示的前缀。超长代码围栏在摘要内闭合，展开仍用原文。
    truncated = len(md) > hard
    md = md[:hard]
    limit = min(hard, soft + window)
    cut = -1
    for stop in ("\n\n", "\n"):
        cut = md.find(stop, soft, limit)
        if cut >= 0:
            break
    if cut < 0:
        m = re.compile(r"[。！？；.!?;](?=\s|$)|[。！？；]").search(md, soft, limit)
        cut = m.end() if m else min(len(md), limit)
    for a, b, _tex, _disp in extract(md[:min(len(md), cut + hard)]):
        if a < cut < b:
            cut = b
    from .mathtex import _CODE
    for code in _CODE.finditer(md):
        if code.start() >= cut:
            break
        if code.end() > cut:
            fence = code.group('fence')
            if truncated and fence and code.end() == hard:
                return md[:min(cut, hard - len(fence) - 1)].rstrip() + '\n' + fence
            cut = code.end()
    return md[:cut].rstrip()


def _doc_lines_height(doc, lines: int, cap: float = math.inf) -> float:
    """前 lines 行的高度（一个行间公式算一行），总在行的边界上截断：不超过 cap 的最后一行为止；
    第一行本身就比 cap 高（大公式）时完整显示第一行，不把字切成半截。"""
    margin = doc.documentMargin()
    full = doc.size().height() - 2 * margin
    layout = doc.documentLayout()
    bottoms = []
    block = doc.begin()
    while block.isValid() and len(bottoms) < lines:
        lay = block.layout()
        if lay is not None and lay.lineCount():
            top = layout.blockBoundingRect(block).top() - margin
            for i in range(min(lay.lineCount(), lines - len(bottoms))):
                line = lay.lineAt(i)
                bottoms.append(top + line.y() + line.height())
        block = block.next()
    if not bottoms:
        return min(cap, full)
    fit = [b for b in bottoms if b <= cap + 0.5]
    # 只露出一行标题、下面就是一个较高的行间公式时，把公式也露出来（最多 1.7 倍），否则卡片看不出回答的主体。
    if len(fit) < len(bottoms) and len(fit) < 2 and bottoms[len(fit)] <= cap * 1.7:
        fit.append(bottoms[len(fit)])
    return min(full, fit[-1] if fit else bottoms[0])


def _typeset(owner, create, ready):
    gui_thread = owner.thread()

    def refine(_progress, cancel):
        if cancel():
            return
        doc = create(cancel=cancel)
        if cancel():
            return
        doc.size()
        doc.moveToThread(gui_thread)
        return doc

    return run_task(refine, ready, lambda _: ready(None), with_cancel=True, pool=owner.c.math_pool)


def _document_selection(ctx, cursor):
    if cursor.hasSelection():
        sel = QAbstractTextDocumentLayout.Selection()
        sel.cursor = cursor
        sel.format.setBackground(theme.color('accent', 90))
        ctx.selections = [sel]


class _Para:
    """一段纯文本的手动排版（QTextLayout）。第一行可以比后面的行窄：给右上角的时间 / 状态让位，
    这样提示词能占住最上面一行，时间缩在角落里，不另起一行。"""
    SPACING = 2.0

    def __init__(self):
        self._text = ""
        self._shown = ""
        self.font = QFont()
        self.width = self.first_width = 1.0
        self._lay = None
        self._lines = []            # [(y, height, ascent, textStart, textLength)]

    def toPlainText(self) -> str:
        return self._text

    def set(self, text: str, font: QFont, width: float, first_width: float = None):
        width = max(1.0, float(width))
        first_width = max(1.0, float(width if first_width is None else first_width))
        if (self._lay is not None and self._text == text and self.font == font
                and self.width == width and self.first_width == first_width):
            return
        self._text = text or ""
        self._shown = self._text.replace("\r\n", "\n").replace("\n", " ")
        self.font = QFont(font)
        self.width, self.first_width = width, first_width
        self._elision = None
        lay = QTextLayout(self._shown, self.font)
        opt = QTextOption()
        opt.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
        lay.setTextOption(opt)
        lay.setCacheEnabled(True)
        lines, y = [], 0.0
        lay.beginLayout()
        while True:
            line = lay.createLine()
            if not line.isValid():
                break
            line.setLineWidth(self.first_width if not lines else self.width)
            line.setPosition(QPointF(0, y))
            lines.append((y, line.height(), line.ascent(), line.textStart(), line.textLength()))
            y += line.height() + self.SPACING
        lay.endLayout()
        self._lay, self._lines = lay, lines

    def line_count(self) -> int:
        return len(self._lines)

    def line_top(self, i: int) -> float:
        return self._lines[i][0] if 0 <= i < len(self._lines) else 0.0

    def line_at(self, y: float) -> int:
        return max(0, bisect_right(self._lines, (y, math.inf)) - 1)

    def display_line(self, index, max_lines=None, last_w=None):
        """实际画出的行、行内光标到原文的偏移和可选终点，三者都按 Qt 的 UTF-16 坐标。"""
        if max_lines is None or index != max_lines - 1 or max_lines >= len(self._lines):
            line = self._lay.lineAt(index)
            return line, 0, line.textStart() + line.textLength()
        width = last_w if last_w is not None else (self.width if index else self.first_width)
        y, _, _, start, _ = self._lines[index]
        if self._elision is None or self._elision[:2] != (index, width):
            # 换行仍占一个位置，不能折叠连续空白，否则鼠标选到的文字会偏移。
            rest = self._shown.encode("utf-16-le")[start * 2:].decode("utf-16-le")
            rest = rest.replace("\u2028", " ").replace("\t", " ")
            shown = QFontMetricsF(self.font).elidedText(rest, Qt.ElideRight, max(1.0, width))
            prefix = shown if shown == rest else shown.removesuffix("…")
            length = len(prefix.encode("utf-16-le")) // 2
            lay = QTextLayout(shown, self.font)
            lay.setCacheEnabled(True)
            lay.beginLayout()
            line = lay.createLine()
            line.setLineWidth(width)
            line.setPosition(QPointF(0, y))
            lay.endLayout()
            self._elision = index, width, lay, start + length
        return self._elision[2].lineAt(0), start, self._elision[3]

    def position_at(self, point, max_lines=None, last_w=None):
        if not self._lines:
            return 0
        index = self.line_at(point.y())
        if max_lines is not None:
            index = min(index, max_lines - 1)
        line, offset, end = self.display_line(index, max_lines, last_w)
        return min(end, offset + line.xToCursor(point.x()))

    def first_line_h(self) -> float:
        return self._lines[0][1] if self._lines else QFontMetricsF(self.font).height()

    def height(self, max_lines: int = None) -> float:
        ls = self._lines if max_lines is None else self._lines[:max(1, max_lines)]
        if not ls:
            return QFontMetricsF(self.font).height()
        return ls[-1][0] + ls[-1][1]

    def draw(self, p: QPainter, pos: QPointF, color: QColor, max_lines: int = None, last_w: float = None,
             visible=None, selection=None):
        """画前 max_lines 行；放不下的时候最后一行用省略号收尾（宽度 last_w，默认整行宽）。"""
        if self._lay is None or not self._lines:
            return
        n = len(self._lines) if max_lines is None else max(1, min(max_lines, len(self._lines)))
        p.save()
        p.setPen(color)
        p.setFont(self.font)
        # Qt 的行起点按 UTF-16 计数。直接绘制排过的行，emoji 后面的换行与鼠标命中保持一致。
        first, end = visible or (0, n)
        for i in range(first, min(end, n)):
            line, offset, limit = self.display_line(i, n, last_w)
            if selection:
                lo, hi = sorted(selection)
                a = max(line.textStart(), lo - offset)
                b = min(limit, hi) - offset
                if a < b:
                    x1, x2 = line.cursorToX(a)[0], line.cursorToX(b)[0]
                    p.fillRect(QRectF(pos.x() + min(x1, x2), pos.y() + line.y(), abs(x2 - x1), line.height()),
                               theme.color("accent", 90))
            line.draw(p, pos)
        p.restore()


# =====================================================================================
class NodeItem(QGraphicsObject):
    def __init__(self, canvas: "CanvasOverlay", node):
        super().__init__()
        self.c = canvas
        self.node = node
        self.mode = "card"
        self.scroll = 0.0
        self.content_h = 0.0
        self._size = QSize(CARD_W, 120)
        self._img_rects = []         # 草稿（大图圈画）：[(att_index, QRectF(item coords, 未滚动), scale)]
        self._thumb_rects = []       # 卡片/展开：[(att_index, QRectF(item coords))]，不随回答滚动
        self._prompt_rect = QRectF()
        self._answer_top = 0.0
        self._answer_h = 0.0
        self.split = False           # 展开且非草稿：问题 / 缩略图 / 回答 分区显示
        self.show_process = False    # 结束后收起的"过程 N 步"是否展开
        self._process_rect = QRectF()
        self._live_y = 0.0           # 卡片：进行中最新一步那一行的位置
        self.prompt_full = False
        self.prompt_elided = False
        self._prompt_scroll = 0.0
        self._prompt_limit = 0.0
        self._prompt_p = _Para()
        self._prompt_doc = self._prompt_key = self._prompt_task = None
        self._snip_p = _Para()           # 卡片里回答的开头（最多三行）
        self._snip_doc = self._snip_key = self._snip_task = None   # 有公式 / Markdown 时排好的开头
        self._snip_col = MUTED
        self._body_top = HEADER          # 草稿：大图区（会滚动）从这里开始
        self._corner_rect = QRectF()     # 右上角时间 / 状态（悬停看完整时间）
        self._answer_doc = QTextDocument()
        self._answer_selection = QTextCursor(self._answer_doc)
        self._prompt_selection = None
        self._selecting_snip = False
        self._doc_key = None
        self._math_task = None
        self._drag = None
        self._stroke = None
        self._vframe = {}            # 录屏附件 index -> 当前显示的帧
        self.hover = False
        self.drop_hint = False
        self.hot_action = None       # 悬停中的动作 key
        self.hot_thumb = None
        self._hover_t = 0.0          # 悬停浮起的进度 0..1（motion 驱动）
        self._lift_t = 0.0           # 拖动时"拿起来"的进度 0..1：略放大、投影更深（像 iOS 拖动图标）
        self._lifted = False
        self._morph = None           # 形态切换时的外框过渡：(起始尺寸 QSize, 开始时刻, 内容是否淡入)
        self._laid_out = False
        self._br = None
        self._zoom_snap = None       # 缩放过程中的整张快照（View._begin_zoom_cache）
        self._morph_snap = None      # 不含底板的正文快照：(键, 原点像素 x, y, 图, 底板参数)，见 _content_snapshot
        self._record_surface = None  # 拍正文快照时收集 _surf 的参数（底板改由九宫格按当前浮起程度画）
        self._record_gpu = None      # 0.9 合成器：_paint_layer 收集底板参数，交给着色器画
        self._rev = 0                # 内容版本：每次 update() 加一，合成器据此重画内容图
        self._record_live = None     # 拍正文快照时收集随画布状态变的小部件（挂点圆点、悬停动作条）
        self._snap_look = False      # 正文没变、只有选中 / 当前路径变了：重画时复用正文快照，只换底板和动态部件
        self._hover_anim = False     # 悬停浮起的过渡中（交叉淡入两张快照）
        self._lifting = False
        self._hover_snaps = None     # (键, 包围盒, 浮起前, 浮起后)
        self._last_layout = None     # 上次 relayout 时的 _layout_key / _look_key（set_mode 据此跳过没变的节点）
        self._last_look = None
        self.setAcceptHoverEvents(True)
        self.setPos(node.x, node.y)
        self.setZValue(1)
        # 画好的卡片按设备像素缓存：平移时直接贴图，不再每帧重排文字、重画公式和投影。
        # 外观取决于画布状态（选中、多选、拿着图……）的地方都会 update()，见 CanvasOverlay.repaint_items
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)

    # ------------------------------------------------------------ 会话
    def is_head(self) -> bool:
        return self.node.origin == "session"

    def session(self):
        return self.c.store.session_of(self.node.id)

    def is_tail(self) -> bool:
        ses = self.session()
        return ses is not None and self.c.store.session_tail(ses.id) is self.node

    # ------------------------------------------------------------ 布局
    def set_mode(self, m: str):
        if self.is_head():
            m = "card"
        if m != self.mode:
            self._cancel_math()
            self._reset_prompt_doc()
            self.clear_text_selection()
            self.mode = m
            self.scroll = 0
        # 选中一个节点时 refresh_modes 会对所有节点调这里。以前每个都 relayout + update：51 张卡片的缓存图全部作废重画，
        # GPU 上还要全部重新上传——Windows 实测点开圆点到画面变化 78 → 109ms。排版的输入和外观都没变的就不动；
        # 只有高亮变了的（选中 / 当前路径）重画，不重排
        lk = self._layout_key()
        if lk is not None and lk == self._last_layout and self._laid_out:
            look = self._look_key()
            if look != self._last_look:
                self._last_look = look
                self._look_update()
            return
        self.relayout()

    def _layout_key(self):
        """会话头、排队和运行中的轮次依赖终端的实时状态。已完成的历史可以复用排版。"""
        n = self.node
        if self.is_head() or (n.session_id and n.status not in (DONE, ERROR)):
            return None
        steps = None
        if self.mode == "open" and self.process():
            steps = (self.process_label(), self._process_steps() if self.show_process else None)
        return (self.mode, n.w, n.h, n.prompt, n.answer, n.status, n.origin, n.session_id, n.created, steps,
                tuple(a.capture_id for a in n.attachments),
                theme.NAME, self.prompt_full, round(self.c.devicePixelRatioF(), 3))

    def _look_key(self):
        """画的时候用到的画布状态（排版之外）。"""
        n = self.node
        c = self.c
        return (c.selected_id == n.id, n.id in c.picked, c.on_active_path(n.id), c.carry is None,
                c._children.get(n.id))

    def _reset_prompt_doc(self):
        if self._prompt_task is not None:
            self._prompt_task.cancel()
        self._prompt_doc = self._prompt_key = self._prompt_task = None

    def _cancel_math(self):
        if self._snip_task is not None:
            self._snip_task.cancel()
            self._snip_task = None
            self._snip_key = None
        if self._math_task is not None:
            self._math_task.cancel()
            self._math_task = None
            self._doc_key = None

    def _update_docs(self, inner):
        answer = self.node.answer or ""
        spans = None
        if self.node.status == STREAMING:
            spans = extract(answer)
            answer = streaming_text(answer, spans)
        dpr = max(3.0, self.c.devicePixelRatioF())
        key = (answer, inner, theme.NAME, self.node.status == ERROR, dpr)
        old = self._doc_key
        if key == old:
            return
        # 仅宽度变化且公式无需缩放时，交给 Qt 换行，保留原文档和选区。
        if (old and old[0] == answer and old[2:] == key[2:]
                and self._answer_doc._sdd_formula_width <= min(old[1], inner)):
            self._doc_key = key
            self._answer_doc.setTextWidth(inner + 2 * self._answer_doc.documentMargin())
            return

        self._cancel_math()
        self._doc_key = key
        appending = old is not None and answer.startswith(old[0].removesuffix("…"))
        previous = self._answer_doc._sdd_formula_images if appending and key[1:] == old[1:] else None
        if spans is None:
            spans = extract(answer)
        font = _font(13)
        color = QColor(theme.ERR_TEXT if self.node.status == ERROR else INK)
        create = _markdown_builder(answer, font, color, inner, dpr, spans, previous)

        # 首次加载数学字体和长回答里几百个公式都可能阻塞界面。先显示正文，在后台独立精排。
        self._install_doc(create(preview=bool(spans)), keep=appending)
        if not self._answer_doc._sdd_pending_math:
            return

        def ready(doc):
            if self._doc_key is not key:
                return
            self._math_task = None
            if doc is None or not self.split:
                return
            # 文字和公式占位符的顺序一致。稳定当前阅读处，而非保留旧的像素偏移。
            pos = self._reading_position()
            old_y = self._line_y(pos) if pos >= 0 else 0
            self._install_doc(doc, keep=True)
            if pos >= 0:
                delta = self._line_y(pos) - old_y
                self.scroll += delta
                if motion.ticker().has(("scroll", id(self))) and not self._scroll_prompt:
                    self._scroll_target += delta
            self.relayout()
            self.c.reposition_overlays()

        self._math_task = _typeset(self, create, ready)

    def _reading_position(self):
        cur = self._answer_selection
        if cur.hasSelection():
            for pos in (cur.position(), cur.anchor()):
                y = self._line_y(pos) - self._answer_margin() - self.scroll
                if 0 <= y < self.answer_view_h():
                    return pos
        return self._answer_position(self.answer_rect().center()) if self.scroll > 0 else -1

    def _line_y(self, pos, doc=None):
        if doc is None:
            doc = self._answer_doc
        block = doc.findBlock(pos)
        rect = doc.documentLayout().blockBoundingRect(block)
        line = block.layout().lineForTextPosition(pos - block.position())
        return rect.top() + line.y() + line.height() / 2 if line.isValid() else rect.center().y()

    def _install_doc(self, doc, keep):
        cur = self._answer_selection
        dragging = self._drag and self._drag[0] == "select_answer"
        restore = keep and (cur.hasSelection() or dragging) and cur.selectionEnd() < doc.characterCount()
        if restore:
            anchor, position, selected = cur.anchor(), cur.position(), cur.selectedText()
        self._answer_doc = doc
        self._answer_selection = QTextCursor(doc)
        # 追加的 Markdown 可能闭合前面的公式或代码块。只在原有选区仍然对应同一段时恢复。
        if restore:
            self._answer_selection.setPosition(anchor)
            self._answer_selection.setPosition(position, QTextCursor.KeepAnchor)
            if self._answer_selection.selectedText() == selected:
                return
            self._answer_selection.clearSelection()
        if dragging:
            self._end_text_drag()

    def _answer_margin(self) -> float:
        return self._answer_doc.documentMargin()

    def _answer_position(self, pos, accuracy=Qt.FuzzyHit):
        ar = self.answer_rect()
        m = self._answer_margin()
        point = QPointF(pos.x() - ar.left() + m, pos.y() - ar.top() + self.scroll + m)
        return self._answer_doc.documentLayout().hitTest(point, accuracy)

    def _end_text_drag(self):
        if self._drag and self._drag[0] in ("select_answer", "select_prompt"):
            self._drag = None
            motion.ticker().remove(("select", id(self)))

    def _prompt_view(self):
        if self.prompt_full and self.prompt_elided:
            return self._prompt_rect.adjusted(0, 0, 0, -20)
        return self._prompt_rect

    def _selection_doc(self):
        """拖选所在的排版文档：卡片里排好的回答开头，或展开时的富文本提示词；纯文字时为 None。"""
        if self._selecting_snip:
            return self._snip_doc
        return self._prompt_doc

    def _prompt_end(self):
        doc = self._selection_doc()
        if doc is not None:
            if doc is self._snip_doc:
                # 只到卡片里露出来的最后一个字，Ctrl+A 不会选中看不见的部分。
                m = doc.documentMargin()
                hit = doc.documentLayout().hitTest(QPointF(doc.textWidth(), self._snip_height() + m - 1),
                                                   Qt.FuzzyHit)
                return max(0, hit if hit >= 0 else doc.characterCount() - 1)
            return doc.characterCount() - 1
        return len(self._selection_para()[0]._shown.encode('utf-16-le')) // 2

    def _prompt_cursor(self):
        cur = QTextCursor(self._selection_doc())
        a, b = self._prompt_selection
        cur.setPosition(a)
        cur.setPosition(b, QTextCursor.KeepAnchor)
        return cur

    def _prompt_position(self, pos, accuracy=Qt.FuzzyHit):
        if not self.split:
            para, area, limit = self._selection_para()
            if self._selecting_snip and self._snip_doc is not None:
                doc = self._snip_doc
                m = doc.documentMargin()
                if pos.y() < area.top():
                    return 0
                if pos.y() > area.bottom():
                    return self._prompt_end()
                hit = doc.documentLayout().hitTest(pos - area.topLeft() + QPointF(m, m), accuracy)
                return max(0, hit) if accuracy == Qt.FuzzyHit else hit
            return para.position_at(pos - area.topLeft(), limit)
        area = self._prompt_view()
        if pos.y() < area.top() and self._prompt_scroll <= 0:
            return 0
        if pos.y() > area.bottom() and self.prompt_full and self._prompt_scroll >= self._prompt_limit:
            return self._prompt_end()
        y = max(area.top(), min(area.bottom() - 1, pos.y()))
        point = QPointF(pos.x() - area.left(), y - area.top() + self._prompt_scroll)
        if self._prompt_doc is not None:
            m = self._prompt_doc.documentMargin()
            hit = self._prompt_doc.documentLayout().hitTest(point + QPointF(m, m), accuracy)
            return max(0, hit) if accuracy == Qt.FuzzyHit else hit
        return self._prompt_p.position_at(point, None if self.prompt_full else PROMPT_LINES,
                                          area.width() - self._more_width)

    def clear_text_selection(self):
        self._end_text_drag()
        if self._prompt_selection is not None or self._answer_selection.hasSelection():
            self._prompt_selection = None
            self._selecting_snip = False
            self._answer_selection.clearSelection()
            self.update()

    def _extend_selection(self, pos):
        if self._prompt_selection is not None:
            hit = self._prompt_position(pos)
            if self._prompt_selection[1] != hit:
                self._prompt_selection = self._prompt_selection[0], hit
                self.update(self._selection_para()[1])
            return
        ar = self.answer_rect()
        top = pos.y() < ar.top()
        bottom = pos.y() > ar.bottom()
        if top and self.scroll <= 0:
            hit = 0
        elif bottom and self.scroll >= self._answer_h - ar.height():
            hit = self._answer_doc.characterCount() - 1
        else:
            y = max(ar.top() + 1, min(ar.bottom() - 1, pos.y()))
            hit = self._answer_position(QPointF(pos.x(), y))
        if hit >= 0 and hit != self._answer_selection.position():
            self._answer_selection.setPosition(hit, QTextCursor.KeepAnchor)
            self.update(ar)

    def _scroll_selection(self, _now, dt):
        if not self._drag or not self.isVisible() or not self.c.isVisible():
            return False
        pos = self._drag[1]
        prompt = self._drag[0] == "select_prompt"
        ar = self._prompt_view() if prompt else self.answer_rect()
        distance = pos.y() - max(ar.top(), min(ar.bottom(), pos.y()))
        if not distance:
            return False
        speed = math.copysign(min(1400, 80 + abs(distance) * 12), distance)
        limit = self._prompt_limit if prompt else max(0.0, self._answer_h - ar.height())
        offset = self._prompt_scroll if prompt else self.scroll
        offset = max(0.0, min(limit, offset + dt * speed))
        if prompt:
            self._prompt_scroll = offset
        else:
            self.scroll = offset
        self._extend_selection(pos)
        self.update(ar.adjusted(0, 0, 10, 0))
        return 0 < offset < limit

    def sceneEvent(self, event):
        if event.type() == QEvent.UngrabMouse:
            self._end_text_drag()
        return super().sceneEvent(event)

    def _snippet_rect(self):
        if self.mode == 'card' and not self.is_head() and self.node.answer and self.node.status != PENDING:
            return QRectF(PAD, self._snip_y, self._snip_p.width, self._snip_height())
        return QRectF()

    def _card_text_at(self, pos, para, area, limit):
        if not area.contains(pos):
            return False
        local = pos - area.topLeft()
        index = min(limit - 1, para.line_at(local.y()))
        line, _, _ = para.display_line(index, limit)
        return line.naturalTextRect().adjusted(-3, -1, 3, 1).contains(local)

    def _prompt_at(self, pos):
        if not self.node.prompt or self.is_head():
            return False
        if self.mode == 'card':
            return self._card_text_at(pos, self._prompt_p, self._prompt_rect, PROMPT_CARD_LINES)
        return self._prompt_rect.contains(pos)

    def _snippet_at(self, pos):
        if self._snip_doc is not None and self.mode == 'card':
            area = self._snippet_rect()
            if not area.contains(pos):
                return False
            m = self._snip_doc.documentMargin()
            return self._snip_doc.documentLayout().hitTest(pos - area.topLeft() + QPointF(m, m), Qt.ExactHit) >= 0
        return self._card_text_at(pos, self._snip_p, self._snippet_rect(), 3)

    def _selection_para(self):
        if self._selecting_snip:
            return self._snip_p, self._snippet_rect(), 3
        limit = PROMPT_CARD_LINES if self.mode == 'card' else (None if self.prompt_full else PROMPT_LINES)
        return self._prompt_p, self._prompt_rect, limit

    def selected_text(self):
        if self._prompt_selection is not None:
            if self._selection_doc() is not None:
                return selection_text(self._prompt_cursor())
            a, b = sorted(self._prompt_selection)
            raw = self._selection_para()[0].toPlainText().replace("\r\n", "\n").encode("utf-16-le")
            return raw[2 * a:2 * b].decode("utf-16-le")
        if self._answer_selection.hasSelection():
            return selection_text(self._answer_selection)
        return ""

    def highlight_match(self, query):
        """定位已经选定的搜索结果。只为这一张卡片查排版后的文档和公式。"""
        from .mathtex import find_formula
        self.clear_text_selection()
        prompt = self._prompt_doc
        if prompt is None:
            prompt = QTextDocument()
            prompt.setPlainText(self._prompt_p.toPlainText())
        for term in dict.fromkeys([query, *query.split()]):
            cursor = prompt.find(term)
            if cursor.isNull():
                cursor = find_formula(prompt, term)
            if not cursor.isNull():
                self._prompt_selection = (cursor.anchor(), cursor.position())
                if self.prompt_elided and not self.prompt_full:
                    self.prompt_full = True
                    self.c.refresh_modes()
                motion.ticker().remove(("scroll", id(self)))
                if self._prompt_limit:
                    if self._prompt_doc is not None:
                        center = self._line_y(cursor.selectionStart(), prompt) - prompt.documentMargin()
                    else:
                        line = self._prompt_p._lay.lineForTextPosition(cursor.selectionStart())
                        center = line.y() + line.height() / 2
                    self._prompt_scroll = max(0.0, min(self._prompt_limit, center - self._prompt_view().height() / 2))
                break
            doc = self._answer_doc
            cursor = doc.find(term)
            if cursor.isNull():
                cursor = find_formula(doc, term)
            if not cursor.isNull():
                motion.ticker().remove(("scroll", id(self)))
                self._answer_selection = cursor
                y = self._line_y(cursor.selectionStart())
                limit = self._answer_h - self.answer_view_h()
                self.scroll = max(0.0, min(limit, y - self._answer_margin() - self.answer_view_h() / 2))
                break
        else:
            return
        self.setFlag(QGraphicsItem.ItemIsFocusable, True)
        self.c.view.setFocus()
        self.setFocus()
        self.update()

    # ------------------------------------------------------------ 工作过程（0.6.6）
    def running(self) -> bool:
        """Agent 会话里正在进行的一轮（有"最新进展"可看）。"""
        return bool(self.node.session_id) and self.node.status == PENDING and self.node.origin != "session"

    def live(self) -> dict:
        mgr = self.c.sessions
        return (mgr.live.get(self.node.id) or {}) if mgr is not None and self.running() else {}

    def process(self) -> dict:
        """结束后收起的过程摘要（存档里）。"""
        pr = self.node.meta.get("process") if self.node.status in (DONE, ERROR) else None
        return pr if isinstance(pr, dict) and (pr.get("n") or pr.get("steers")) else {}

    def toggle_process(self):
        """展开 / 收起"过程 N 步"。节点变高：周围按点开节点的规则让位置。"""
        self.show_process = not self.show_process
        self.relayout()
        self.c.refresh_modes()

    def live_header(self) -> str:
        label, _ = self._status()
        lv = self.live()
        since = lv.get("since") or self.node.meta.get("sent_at") or self.node.meta.get("started")
        parts = []
        if since and self.node.meta.get("delivered"):
            parts.append(_fmt_secs(time.time() - since))
        if lv.get("n"):
            parts.append(f"{lv['n']} 步")
        # "运行中"已在右上角标里；只有在等确认、滚动这类需要你注意的状态时才写出来
        if label.rstrip("…") != "运行中" or not parts:
            parts.insert(0, label.rstrip("…"))
        return " · ".join(parts)

    def process_label(self) -> str:
        pr = self.process()
        parts = [f"过程 · {pr.get('n', 0)} 步"]
        if pr.get("steers"):
            parts.append(f"{len(pr['steers'])} 次追问")
        if pr.get("secs"):
            parts.append(_fmt_secs(pr["secs"]))
        return ("▾ " if self.show_process else "▸ ") + " · ".join(parts)

    def _process_steps(self) -> list:
        pr = self.process()
        steps = [tuple(s) for s in pr.get("steps") or ()]
        hidden = pr.get("n", 0) - len(steps)
        return ([("say", f"（更早的 {hidden} 步没有保留）")] if hidden > 0 else []) + steps

    def _prompt_text(self) -> str:
        return self.node.prompt or "（只有图）"

    def _prompt_color(self) -> QColor:
        return INK if self.node.prompt else MUTED

    def relayout(self):
        if self.c._preview_for is self and self.c._formula_pos is not None:
            self.c.drop_preview(self)
        self.prepareGeometryChange()
        before = (QSize(self._size), self.mode)
        n = self.node
        self.setToolTip("")                  # 圆点 / 提示词条：悬停预览代替工具提示
        self._thumb_rects = []
        self._corner_rect = QRectF()
        self.split = False
        self._prompt_rect = QRectF()
        if self._selecting_snip and self.mode != 'card':
            self.clear_text_selection()
        if self.is_head():
            self._size = QSize(CARD_W + 40, SESSION_H)
        elif self.mode == "dot":
            self._size = QSize(24, 24)
        elif self.mode == "prompt":
            tw = QFontMetricsF(_font(12)).horizontalAdvance(self.pill_text())
            self._size = QSize(int(max(72, min(PILL_MAX_W, tw + 34))), PILL_H)
        elif self.mode == "card":
            self._relayout_card()
        else:
            w = max(260, n.w)
            inner = w - 2 * PAD
            self._update_docs(inner)
            if n.status == DRAFT:
                self._relayout_draft(w, inner)
            else:
                self._relayout_split(w, inner)
        self._br = None
        self.update()
        self._last_layout = self._layout_key()
        self._last_look = self._look_key()
        if (self._size, self.mode) != before:
            self.c.view.bg_dirty((n.id,))       # 连线跟着挂点和外框走；流式回答只改文字时不用重画背景
            if self._laid_out:                  # 第一次排版（刚建出来）不做过渡
                self.c.motion_resized(self, before[0])
        self._laid_out = True

    def pill_text(self) -> str:
        n = self.node
        t = preview_text(n.prompt)
        if not t:
            t = "（只有图）" if n.attachments else "（空）"
        return ("⑂ " if n.origin == "fork" else "") + t

    def is_picked(self) -> bool:
        return self.node.id in self.c.picked

    def hub(self) -> QPointF:
        """连线挂点（场景坐标）。圆点 = 圆心；其他形态 = 左边缘距顶 HUB_Y 处（就是"缩成圆点时圆点所在的地方"）。
        连线一律从挂点到挂点，画在节点下面：被卡片挡住的部分看不见，不存在"左进右出"。"""
        if self.mode == "dot" and not self.is_head():
            return self.mapToScene(QPointF(12, 12))
        return self.mapToScene(QPointF(0, HUB_Y))

    # ---- 右上角：时间（完成）或一两个字的状态；提示词第一行给它让位
    def _corner(self):
        """(图标或 None, 文字, 颜色)。完成 = 时间（次要信息，缩在角落）；其他状态 = 短词，长说明在回答区 / 工具提示里。"""
        n = self.node
        ic = "terminal" if n.session_id else ("pin" if n.origin == "gloss" else ("branch" if n.origin == "fork"
                                                                                  else None))
        if n.session_id and n.status == PENDING:
            w = n.meta.get("waiting")
            if w == "approval":
                return ic, "待确认", theme.ACCENT
            if w == "scrolling":
                return ic, "待发送", theme.ACCENT
            return ic, ("运行中" if n.meta.get("live") or n.meta.get("delivered") else "发送中"), UNDERLINE
        if self.c.store.is_queued(n):
            if "compose" in n.meta:
                return ic, "待保存", ACCENT
            ses = self.session()
            return ic, ("已暂停" if ses is not None and ses.queue_paused else "排队"), \
                (theme.DANGER if ses is not None and ses.queue_paused else ACCENT)
        if n.session_id and n.status == DRAFT and n.meta.get("error"):
            return ic, "未发送", theme.DANGER
        if n.status == DRAFT:
            return ic, "草稿", ACCENT
        if n.status == PENDING:
            return ic, "连接中", UNDERLINE
        if n.status == STREAMING:
            return ic, "回答中", UNDERLINE
        if n.status == ERROR:
            return ic, "出错", theme.DANGER
        return ic, _when(n.created), MUTED

    def _corner_tip(self) -> str:
        n = self.node
        full = time.strftime("%Y-%m-%d %H:%M", time.localtime(n.created))
        label, _ = self._status()
        extra = {"terminal": "在终端里问的" if n.origin == "terminal" else "Agent 会话",
                 "pin": "来自划线", "branch": "一次性分叉：只有这一个回答"}.get(self._corner()[0], "")
        parts = [x for x in (extra, label if n.status != DONE else "", full) if x]
        return "\n".join(parts)

    def _set_prompt(self, inner, font, corner=True):
        text = self._prompt_text()
        cw = _corner_width(self._corner()) + CORNER_GAP if corner else 0
        width = max(60, inner - cw)
        dpr = max(3.0, self.c.devicePixelRatioF())
        key = (text, width, theme.NAME, dpr, self.split, font.toString())
        if key == self._prompt_key:
            return
        if not self._prompt_key or text != self._prompt_key[0] or self.split != self._prompt_key[4]:
            if self._prompt_selection is not None and not self._selecting_snip:
                self.clear_text_selection()
            self._prompt_scroll = 0.0
        self._reset_prompt_doc()
        self._prompt_key = key
        spans = extract(text)
        markup = spans or _MARKUP.search(text)
        if not self.split or not markup:
            self._prompt_p.set(preview_text(text) if markup else text, font, inner, width)
            return
        create = _markdown_builder(text, _font(14, weight=QFont.DemiBold), QColor(INK), width, dpr, spans)
        self._prompt_doc = create(preview=bool(spans))
        if self._prompt_doc._sdd_pending_math:
            def ready(doc):
                if self._prompt_key is not key:
                    return
                self._prompt_task = None
                if doc is not None and self.node.prompt == text:
                    self._prompt_doc = doc
                    self.relayout()
                    self.c.reposition_overlays()

            self._prompt_task = _typeset(self, create, ready)

    def _prompt_heights(self):
        doc = self._prompt_doc
        if doc is None:
            return self._prompt_p.height(), self._prompt_p.height(PROMPT_LINES)
        margin = doc.documentMargin()
        full = doc.size().height() - 2 * margin
        # Stop at a line boundary. Count a display equation as one line.
        block = doc.begin()
        remaining = PROMPT_LINES
        while block.isValid():
            rect = doc.documentLayout().blockBoundingRect(block)
            lay = block.layout()
            if lay.lineCount() >= remaining:
                line = lay.lineAt(remaining - 1)
                bottom = rect.top() + line.y() + line.height() - margin
                return full, min(full, bottom) if block.next().isValid() or lay.lineCount() > remaining else full
            remaining -= lay.lineCount()
            block = block.next()
        return full, full

    def _relayout_card(self):
        """卡片：提示词（最多两行，第一行右边是时间）/ 一张图 / 回答开头（最多三行）。高度按内容。"""
        n = self.node
        inner = CARD_W - 2 * PAD
        self._img_rects = []
        self._set_prompt(inner, _font(13, weight=QFont.DemiBold))
        y = TOP
        ph = self._prompt_p.height(PROMPT_CARD_LINES)
        self._prompt_rect = QRectF(PAD, y, inner, ph)
        y += ph
        th = self._thumb_h()
        if th:
            y += 8
            self._thumb_rects = [(0, QRectF(PAD, y, inner, th))]
            y += th
        label, col = self._status()
        if n.answer and n.status != PENDING:
            snip, self._snip_col = _card_preview(n.answer[:1600]), (theme.ERR_TEXT if n.status == ERROR else MUTED)
        elif n.status == DONE:
            snip, self._snip_col = "", MUTED
        else:
            snip, self._snip_col = label, col
        if self._selecting_snip and self._snip_p.toPlainText() != snip:
            self.clear_text_selection()
        self._snip_p.set(snip, _font(12), inner)
        self._update_snip_doc(n.answer if n.answer and n.status != PENDING else "", inner)
        self._snip_y = y + 6
        if snip:
            y = self._snip_y + self._snip_height()
        if self.running():
            self._live_y = y + 2            # 进行中：再留一行给最新一步（固定一行，更新时不重新排版）
            y += STEP_H + 2
        self._size = QSize(CARD_W, int(math.ceil(y + PAD)))

    def _update_snip_doc(self, answer, inner):
        """卡片里回答的开头：有公式或 Markdown 时和展开时一样排版（公式是排好的图，不是 T_k 这样的近似），
        可以拖选、复制出原文。纯文字仍用轻量的 _Para。"""
        md = _snippet_markdown(answer[:1601])
        spans = extract(md) if md else []
        if not spans and not _MARKUP.search(md) and not _TABLE.search(md):
            md = ''
        if md and self.node.status == STREAMING:
            md = streaming_text(md, spans)
            spans = extract(md)
        dpr = max(3.0, self.c.devicePixelRatioF())
        key = (md, inner, theme.NAME, self.node.status == ERROR, dpr)
        old = self._snip_key
        if key == old:
            return
        if self._snip_task is not None:
            self._snip_task.cancel()
            self._snip_task = None
        if self._selecting_snip:
            self.clear_text_selection()
        self._snip_key = key
        if not md:
            self._snip_doc = None
            return
        # 流式输出时已经排好的公式直接复用，不必每来一段字就重排一遍。
        previous = (self._snip_doc._sdd_formula_images
                    if self._snip_doc is not None and old is not None and old[1:] == key[1:] else None)
        create = _markdown_builder(md, _font(12), QColor(self._snip_col), inner, dpr, spans, previous)
        self._snip_doc = create(preview=bool(spans))
        if not self._snip_doc._sdd_pending_math:
            return

        def ready(doc):
            if self._snip_key is not key:
                return
            self._snip_task = None
            if doc is not None:
                # 同一 Markdown 的预排与精排共用 UTF-16 位置，只替换公式图像。
                if self._selecting_snip and self._snip_doc.toRawText() != doc.toRawText():
                    self.clear_text_selection()
                self._snip_doc = doc
                if self.mode == "card":
                    self.relayout()
                    self.c.reposition_overlays()

        self._snip_task = _typeset(self, create, ready)

    def _snip_height(self) -> float:
        doc = self._snip_doc
        if doc is None:
            return self._snip_p.height(3)
        return _doc_lines_height(doc, 3, SNIP_MAX_H)

    def _relayout_draft(self, w, inner):
        """草稿：提示词（如果有）在最上面，下面是大图（用来圈画，可以滚动）。"""
        n = self.node
        if n.prompt:
            self._set_prompt(inner, _font(14, True))
            self._prompt_rect = QRectF(PAD, TOP, inner, self._prompt_p.height(PROMPT_LINES))
            top = self._prompt_rect.bottom() + 10
        else:
            top = HEADER                     # 没有提示词：顶上一条状态（"草稿"）
        self._body_top = top
        y = top
        self._img_rects = []
        for i, a in enumerate(n.attachments):
            pm = self.c.pixmap(a.capture_id)
            if pm is None or pm.isNull():
                continue
            s = min(1.0, inner / pm.width())
            r = QRectF(PAD, y, pm.width() * s, pm.height() * s)
            self._img_rects.append((i, r, s))
            y += r.height() + 8
        self.content_h = (y - 8 if self._img_rects else y) + PAD
        h = max(90, min(n.h, self.content_h))
        self.scroll = max(0, min(self.scroll, self.content_h - h))
        self._size = QSize(int(w), int(h))

    def _relayout_split(self, w, inner):
        """提示词（最上面，固定，最多三行；第一行右边是时间）/ 缩略图一排 / 回答（自己滚动）。"""
        n = self.node
        self.split = True
        self._img_rects = []
        self._set_prompt(inner, _font(14, True))
        y = TOP
        full, short = self._prompt_heights()
        if self._prompt_doc is not None:
            short = min(short, max(100.0, min(240.0, n.h * 0.4)))
        self.prompt_elided = full > short
        self._more_width = QFontMetricsF(_font(11, True)).horizontalAdvance("全文") + 10 if self.prompt_elided else 0
        self._prompt_limit = 0.0
        if not self.prompt_elided:
            ph = full
        elif self.prompt_full:
            # 几百行的终端指令也只占一块阅读区，回答和收起按钮始终在卡片内。
            visible = min(full, max(120.0, min(360.0, n.h * 0.45)))
            self._prompt_limit = full - visible
            ph = visible + 20
        else:
            ph = short
        self._prompt_scroll = min(self._prompt_scroll, self._prompt_limit)
        self._prompt_rect = QRectF(PAD, y, inner, ph)
        y += ph + 10
        x = PAD
        for i, a in enumerate(n.attachments):
            pm = self.c.pixmap(a.capture_id)
            if pm is None or pm.isNull():
                continue
            tw = max(40.0, min(180.0, pm.width() * THUMB_H / max(1, pm.height())))
            if x + tw > PAD + inner and x > PAD:
                x = PAD
                y += THUMB_H + 6
            self._thumb_rects.append((i, QRectF(x, y, tw, THUMB_H)))
            x += tw + 6
        if self._thumb_rects:
            y += THUMB_H + 10
        self._process_rect = QRectF()
        if self.process():                     # 结束了：过程收起成一行，点开看每一步
            self._process_rect = QRectF(PAD, y - 4, inner, 20)
            y += 18
            if self.show_process:
                y += len(self._process_steps()) * STEP_H + 4
        self._answer_top = y + 9               # 分隔线在 _answer_top - 8
        m = self._answer_margin()
        self._answer_h = max(22.0, self._answer_doc.size().height() - 2 * m) if n.answer else 22.0
        if self.running():
            self._answer_h = 22.0 + LIVE_LINES * STEP_H     # 进展区：固定高度，更新时不重新排版
        natural = self._answer_top + self._answer_h + PAD
        h = min(n.h, natural)                  # 内容短就矮，不留一大块空白
        h = max(h, min(natural, self._answer_top + 66))       # 回答区至少露出几行
        self.content_h = natural
        self.scroll = max(0.0, min(self.scroll, self._answer_h - self.answer_view_h(h)))
        self._size = QSize(int(w), int(h))

    def answer_view_h(self, h=None) -> float:
        return (h if h is not None else self._size.height()) - PAD - self._answer_top

    def answer_rect(self) -> QRectF:
        return QRectF(PAD, self._answer_top, self._size.width() - 2 * PAD, self.answer_view_h())

    def _thumb_h(self):
        if not self.node.attachments:
            return 0
        pm = self.c.pixmap(self.node.attachments[0].capture_id)
        if pm is None or pm.isNull():
            return 0
        return int(min(THUMB_MAX, pm.height() * (CARD_W - 2 * PAD) / max(1, pm.width())))

    def prepareGeometryChange(self):
        # Qt 在这里还会查询旧的包围盒，等它用完了再作废。
        super().prepareGeometryChange()
        self._br = None

    def boundingRect(self):
        # Qt 每帧会问很多次（51 个节点时每帧 200 多次）：算好的缓存起来，prepareGeometryChange 时作废
        if self._br is not None:
            return self._br
        # 放下提示（"从这里分叉"）画在卡片上方；悬停动作条骑在上边缘（-12）；下面和两边留给投影
        top = -34 if self.drop_hint else -14
        w, h = self._size.width(), self._size.height()
        if self.drop_hint:
            w = max(w, self._drop_box().right())
        if self._morph is not None:              # 过渡中：新旧外框都要装得下
            w, h = max(w, self._morph[0].width()), max(h, self._morph[0].height())
        self._br = QRectF(0, 0, w, h).adjusted(-10, top, 10, 16)
        return self._br

    # ------------------------------------------------------------ 动效（v0.7.0）
    MORPH_S = 0.34

    def _sync_cache(self):
        # 多段动画可能重叠，等最后一段也结束才重新生成设备像素缓存。
        if self.c.view._zooming_cache:
            self._zoom_snap = None
            self.c.scene._zoom_nodes = None
        changing = self.c.view._zooming_cache or self._hover_anim or self._lifting or self._morph is not None
        self.setCacheMode(QGraphicsItem.NoCache if changing else QGraphicsItem.DeviceCoordinateCache)

    def morph_rect(self):
        """形态 / 尺寸过渡中当前的外框 (QRectF, 进度 0..1)；不在过渡中 → None。
        外框对齐到整设备像素：九宫格底板样张按小数相位缓存，不然过渡中每帧都是新相位、新样张。"""
        m = self._morph
        if m is None:
            return None
        x = min(1.0, (time.perf_counter() - m[1]) / self.MORPH_S)
        e = motion.SMOOTH(x)
        a, b = m[0], self._size
        w, h = motion.lerp(a.width(), b.width(), e), motion.lerp(a.height(), b.height(), e)
        k = self.c.view.transform().m11() * self.c.devicePixelRatioF()
        if k > 0:
            w, h = round(w * k) / k, round(h * k) / k
        return QRectF(0, 0, w, h), e

    def start_morph(self, old: QSize):
        """外框从 old 平滑变到现在的尺寸：底板跟着长大 / 缩小，内容裁在底板里并淡入。"""
        cur = self.morph_rect()
        frm = QSize(int(round(cur[0].width())), int(round(cur[0].height()))) if cur else QSize(old)
        if frm == self._size:
            return
        self.prepareGeometryChange()
        # 同一张卡片因流式输出、公式精排长高时，已经读到的文字保持原亮度。
        fade = cur is None and old.width() != self._size.width()
        self._morph = (frm, time.perf_counter(), fade)
        self._morph_snap = None
        # 过渡期间外框每帧都在变：设备缓存每帧整张重做（排版 + 投影 + 公式），GPU 上还要每帧重新上传。
        # 改成不缓存，内容只拍一次（_content_snapshot），每帧画底板 + 贴这张图
        self._sync_cache()

        def tick(now, _dt):
            if self._morph is None or now - self._morph[1] >= self.MORPH_S:
                self.prepareGeometryChange()
                self._morph = None
                self._sync_cache()
                # 内容没变：不作废正文快照，重建设备缓存时直接用它（不再整张重新排版一遍）
                self._repaint_snapshot()
                if self.scene() is not None:
                    self.c.view.bg_dirty((self.node.id,))
                return False
            self._repaint_snapshot()
            return True
        motion.ticker().add(("morph", id(self)), tick)

    def set_hover_t(self, on: bool):
        """悬停浮起（投影加深、边框变亮）。过渡期间不再每帧重画整张卡片（展开的大卡片每帧十几毫秒、GPU 上还要重新上传）：
        浮起前 / 浮起后各拍一张，按进度交叉淡入（_paint_hover_fade），结束后换回设备缓存。"""
        target = 1.0 if on else 0.0
        if not motion.enabled():
            if self._hover_anim:
                motion.ticker().remove(("hover", id(self)))
                self._hover_anim = False
                self._sync_cache()
            self._hover_t = target
            self.update()
            return
        if not self._hover_anim:
            self._hover_anim = True
            self._hover_snaps = None
            self._sync_cache()

        def tick(_now, dt):
            self._hover_t = motion.approach(self._hover_t, target, dt, 0.055)
            done = abs(self._hover_t - target) < 0.01
            if done:
                self._hover_t = target
                self._hover_anim = False
                if not self._lifting:
                    self._hover_snaps = None
                self._sync_cache()
            self._repaint_snapshot()
            return not done
        motion.ticker().add(("hover", id(self)), tick)

    def _paint_hover_fade(self, p: QPainter):
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        # 拿起卡片时只有外层变换在动；不要按每帧略微不同的放大倍数反复重画两份正文。
        s = abs(p.worldTransform().m11()) * dpr / self.scale()
        key = (QSize(self._size), round(s, 3), self._lifting)
        snaps = self._hover_snaps
        if snaps is None or snaps[0] != key:
            hover, lift = self._hover_t, self._lift_t
            try:
                self._hover_t = 0.0
                if self._lifting:
                    self._lift_t = 0.0
                a = self._snapshot(s)
                self._hover_t = 1.0
                if self._lifting:
                    self._lift_t = 1.0
                b = self._snapshot(s)
            finally:
                self._hover_t, self._lift_t = hover, lift
            snaps = self._hover_snaps = (key, self.boundingRect(), a, b)
        _, br, a, b = snaps
        t = min(1.0, (self._lift_factor() - 1.0) / 1.7) if self._lifting else self._hover_t
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        _draw_tiles_rect(p, a, br)
        if t > 0.0:
            p.setOpacity(p.opacity() * t)
            _draw_tiles_rect(p, b, br)

    LIFT_SCALE = 0.03

    def _lift_factor(self) -> float:
        return 1.0 + 0.5 * self._hover_t + 1.2 * self._lift_t

    def set_lifted(self, on: bool):
        """拿起 / 放下：拿起时快、带一点点回弹地放大浮起；放下时按弹簧落回（不回弹）。动效关闭时不做。"""
        if on == self._lifted:
            return
        self._lifted = on
        self.c.scene._zoom_nodes = None
        if on:
            self.setZValue(3)                    # 拿着的在最上面（放下后回到原来的层）
        if not motion.enabled():
            if self._lifting:
                motion.ticker().remove(("lift", id(self)))
                self._lifting = False
                self._hover_snaps = None
                self._sync_cache()
            self._apply_lift(0.0)
            if not on:
                self.setZValue(1)
            return
        b = self.body()
        self.setTransformOriginPoint(b.center())
        t0, start = time.perf_counter(), self._lift_t
        self._lifting = True
        self._sync_cache()

        def tick(now, _dt):
            if self.scene() is None:
                return False
            x = now - t0
            if on:
                e = motion.spring(x, 0.22, 0.72)
                v = motion.lerp(start, 1.0, e)
                done = x > 0.45
            else:
                e = motion.spring(x, 0.3, 1.0)
                v = motion.lerp(start, 0.0, e)
                done = x > 0.5
            self._apply_lift(1.0 if (done and on) else (0.0 if done else v))
            self.c.view.bg_dirty((self.node.id,))
            if done:
                self._lifting = False
                self._hover_snaps = None
                self._sync_cache()
                if not on:
                    self.setZValue(1)
            return not done
        motion.ticker().add(("lift", id(self)), tick)

    def _apply_lift(self, v: float):
        self._lift_t = v
        self.setScale(1.0 + self.LIFT_SCALE * v)
        self._repaint_snapshot()

    def _surf(self, p, b, radius, edge, edge_w=1.0, halo=False, lift=1.0):
        """节点自己的底板：悬停时投影平滑加深（浮起来）。拍正文快照时只记下参数，由 _paint_layered 按当前状态画。"""
        if self._record_gpu is not None:
            self._record_gpu.append({"rect": QRectF(b), "radius": float(radius), "edge": QColor(edge),
                                     "edge_w": float(edge_w), "halo": bool(halo), "lift": float(lift),
                                     "shadow": True, "fill": None, "fixed_edge": False})
            return
        if self._record_surface is not None:
            self._record_surface.append((QRectF(b), radius, edge_w, halo, lift))
            return
        _draw_surface(p, b, radius, edge, edge_w, halo, lift * self._lift_factor())

    def _edge_color(self, sel: bool) -> QColor:
        if sel or self.drop_hint:
            return ACCENT
        t = self._hover_t
        if t <= 0:
            return CARD_EDGE
        if t >= 1:
            return theme.HOVER_EDGE
        a, b = QColor(CARD_EDGE), QColor(theme.HOVER_EDGE)
        return QColor.fromRgbF(motion.lerp(a.redF(), b.redF(), t), motion.lerp(a.greenF(), b.greenF(), t),
                               motion.lerp(a.blueF(), b.blueF(), t), motion.lerp(a.alphaF(), b.alphaF(), t))

    def shape(self):
        """可点 / 可悬停的范围：卡片本身（含挂点）+ 显示中的动作条 + 放下提示。投影那一圈不算。"""
        path = QPainterPath()
        path.setFillRule(Qt.WindingFill)           # 几块矩形会重叠：重叠处不能变成"洞"
        b = self.body().adjusted(-4, -4, 4, 4)
        path.addRect(b)
        if self.show_actions():
            g = self._actions_group()
            if not g.isNull():
                path.addRect(g)
        if self.drop_hint:
            path.addRect(self._drop_box().adjusted(0, -2, 0, 6))
        return path

    def edge_rect(self) -> QRectF:
        """连线绕行用的矩形（场景坐标）：卡片外扩一圈，和动作条 / 放下提示无关，悬停时连线不跳。"""
        return self.mapRectToScene(self.body().adjusted(-10, -8, 10, 16))

    def set_drop_hint(self, on: bool):
        if on != self.drop_hint:
            self.prepareGeometryChange()
            self.drop_hint = on
            self.update()
            self.c.view.bg_dirty()

    def drop_label(self) -> str:
        if self.node.session_id:
            tail = self.c.store.session_tail(self.node.session_id)
            if tail is not None and tail.status == DRAFT:
                return "追加到会话末尾的草稿"
            return "接到会话末尾"
        if self.node.origin == "fork":
            return "新话题（这个叶子不能追问）"
        return "追加到这个草稿" if self.node.status == DRAFT else "从这里分叉"

    def _drop_box(self):
        width = math.ceil(QFontMetricsF(_font(12, True)).horizontalAdvance(self.drop_label())) + 36
        return QRectF(0, -30, width, 24)

    # ------------------------------------------------------------ 悬停动作
    def actions(self) -> list:
        if self.mode in ("dot", "prompt"):
            return []
        if self.is_head():
            return ["sync", "terminal"]
        out = []
        n = self.node
        if n.session_id:
            if self.is_tail() and n.status in (DONE, ERROR):
                out.append("continue")
        elif n.status != DRAFT and n.origin != "fork":      # 一次性分叉的叶子不能追问
            out.append("branch")
        if n.attachments:
            out.append("read")
        if n.status != DRAFT:
            out.append("card" if self.mode == "open" else "open")
            out.append("dot")
        return out

    def action_rects(self) -> dict:
        acts = self.actions()
        w = self.body().width()
        y = 6 if self.is_head() else -11       # 卡片 / 展开：骑在上边缘，不压住提示词和角落的时间
        x0 = w - 10 - len(acts) * ACT
        return {k: QRectF(x0 + i * ACT, y, ACT - 2, 22) for i, k in enumerate(acts)}

    def _actions_group(self) -> QRectF:
        g = QRectF()
        for r in self.action_rects().values():
            g = g.united(r)
        return g.adjusted(-3, -2, 3, 2) if not g.isNull() else g

    def show_actions(self) -> bool:
        return self.mode not in ("dot", "prompt") and (self.hover or self.c.selected_id == self.node.id) \
            and self.c.carry is None

    def action_at(self, pos):
        if not self.show_actions():
            return None
        for k, r in self.action_rects().items():
            if r.adjusted(-1, -2, 1, 2).contains(pos):
                return k
        return None

    def thumb_at(self, pos):
        if self.mode not in ("card", "open") or (self.mode == "open" and not self.split):
            return None
        for i, r in self._thumb_rects:
            if r.contains(pos):
                return i, r
        return None

    def _paint_actions(self, p):
        if self._record_surface is not None and not self.is_head():
            self._record_live.append("actions")     # 随选中 / 悬停变：拍正文快照时不画，合成时再画
            return
        if not self.show_actions():
            return
        rects = self.action_rects()
        if not rects:
            return
        group = self._actions_group()
        if self.is_head():
            p.setPen(Qt.NoPen)
            p.setBrush(theme.color("scrim", 200))
        else:                                   # 骑在边缘的小工具条：卡片色 + 细边，和卡片是一体的
            p.setPen(QPen(theme.HOVER_EDGE, 1))
            p.setBrush(CARD)
        p.drawRoundedRect(group, 8, 8)
        p.setPen(Qt.NoPen)
        for k, r in rects.items():
            col = INK
            if k == self.hot_action:
                p.setBrush(theme.color("accent", 170))
                p.drawRoundedRect(r, 6, 6)
                col = theme.ON_ACCENT
            draw_icon(p, NODE_ACTIONS[k][0], QRectF(r.center().x() - 8, r.center().y() - 8, 16, 16),
                      col if theme.DARK or k == self.hot_action else QColor(theme.INK_HEX))

    def body(self) -> QRectF:
        return QRectF(0, 0, self._size.width(), self._size.height())

    def anchor_in(self) -> QPointF:
        b = self.sceneBoundingRect().adjusted(4, 4, -4, -4)
        if self.drop_hint:
            b.setTop(b.top() + 30)
        return QPointF(b.left(), b.top() + min(b.height() / 2, 40)) if self.mode != "dot" else b.center()

    def anchor_out(self) -> QPointF:
        b = self.sceneBoundingRect().adjusted(4, 4, -4, -4)
        if self.drop_hint:
            b.setTop(b.top() + 30)
        return QPointF(b.right(), b.top() + min(b.height() / 2, 40)) if self.mode != "dot" else b.center()

    def can_scroll(self):
        if self.mode != "open":
            return False
        if self.split:
            return self._answer_h > self.answer_view_h() + 1
        return self.content_h > self._size.height() + 1

    def _scroll_limit(self, prompt):
        if prompt:
            return self._prompt_limit if self.split else 0.0
        return self._answer_h - self.answer_view_h() if self.split else self.content_h - self._size.height()

    def scroll_by(self, dy, prompt=False, *, direct=False):
        if not dy:
            return
        self.c.drop_preview(self)
        offset = self._prompt_scroll if prompt else self.scroll
        key = ("scroll", id(self))
        following = motion.ticker().has(key) and self._scroll_prompt == prompt
        # 触控板已提供逐像素惯性。滚轮反向时丢弃尚未走完的距离，立即响应反向输入。
        base = self._scroll_target if following and not direct and (self._scroll_target - offset) * dy < 0 else offset
        target = max(0, min(self._scroll_limit(prompt), base - dy))
        self._scroll_prompt = prompt
        self._scroll_target = target

        def move(value):
            if prompt:
                self._prompt_scroll = value
            else:
                self.scroll = value
            if self.split:
                area = self._prompt_view() if prompt else self.answer_rect()
                if not prompt and self.node.answer:
                    view = self.c.view
                    if view._scroll_node not in (None, self.node.id):
                        view._finish_scroll()
                    view._scroll_node = self.node.id
                    view._scroll_idle.start()
                self.update(area.adjusted(-2, 0, PAD, 0))
            else:
                self.update()

        if direct or target == offset or not motion.enabled():
            motion.ticker().remove(key)
            if target != offset:
                move(target)
            return

        if not following or base == offset:
            self._scroll_velocity = 0.0

        def tick(_now, dt):
            self._scroll_target = max(0.0, min(self._scroll_limit(prompt), self._scroll_target))
            current = self._prompt_scroll if prompt else self.scroll
            value, self._scroll_velocity = motion.scroll_step(current, self._scroll_target, self._scroll_velocity, dt)
            done = abs(value - self._scroll_target) < 0.25
            move(self._scroll_target if done else value)
            return not done
        motion.ticker().add(key, tick)

    # ------------------------------------------------------------ 绘制
    def _status(self):
        n = self.node
        if self.c.store.is_queued(n):
            ses = self.session()
            q = self.c.store.queue_of(ses.id) if ses is not None else []
            k = next((i + 1 for i, x in enumerate(q) if x is n), 0)
            if "compose" in n.meta:
                return f"排队 #{k} · 编辑中", ACCENT
            why = getattr(ses, "queue_paused", "") if ses is not None else ""
            if why:
                return f"排队 #{k} · 已暂停：{why[:30]}", theme.DANGER
            return f"排队 #{k}", ACCENT
        if n.session_id and n.status == PENDING:
            w = n.meta.get("waiting")
            if w == "approval":
                return "等你在终端里确认", theme.ACCENT
            if w == "scrolling":
                return "你在终端里滚动查看 · 退出滚动后自动发送", theme.ACCENT
            if not n.meta.get("live") and not n.meta.get("delivered"):
                return "发送中…", UNDERLINE
            return "运行中…", UNDERLINE
        if n.session_id and n.status == DRAFT and n.meta.get("error"):
            return "未发送 · " + n.meta["error"][:40], theme.DANGER
        base = {DRAFT: ("草稿 · 回车发送", ACCENT), PENDING: ("连接中…", UNDERLINE),
                STREAMING: ("回答中…", UNDERLINE), ERROR: ("出错", theme.DANGER),
                DONE: (time.strftime("%m-%d %H:%M", time.localtime(n.created)), MUTED)}[n.status]
        if n.origin == "terminal" and n.status == DONE:
            return "在终端里进行 · " + base[0], MUTED
        return base

    def _repaint_snapshot(self, *a):
        """浮起、悬停和形态过渡能重用节点快照，整幅画面已经变了。"""
        self.c.view.invalidate_pan()
        comp = getattr(self.c.view, "comp", None)
        if comp is not None:
            comp.look_changed(self)
            self.c.view.viewport().update()          # 合成器自己出帧：每帧主动要下一帧
        super().update(*a)

    def update(self, *a):
        """内容（文字 / 排版 / 主题 / 滚动……）变了：所有快照作废，重画时整张画。"""
        self._zoom_snap = None                   # 内容变了：缩放中 / 悬停过渡中的快照作废
        self._hover_snaps = None
        self._morph_snap = None
        self._rev += 1
        comp = getattr(self.c.view, "comp", None)
        if comp is not None:
            comp.content_changed(self)
        self._snap_look = False
        self._repaint_snapshot(*a)

    def _look_update(self, *a):
        """只有画布状态（选中、当前路径、多选、拿着图）变了：正文快照留着，重画时只换底板和动态部件。"""
        self._zoom_snap = None
        self._hover_snaps = None
        self._snap_look = True
        comp = getattr(self.c.view, "comp", None)
        if comp is not None:
            comp.look_changed(self)
            self.c.view.viewport().update()
        self._repaint_snapshot(*a)

    def _snapshot(self, s: float) -> _Tiles:
        """按 s（设备像素 / 场景单位）把节点整张画成图：缩放过程中每帧只贴这张图，不再重排文字、重画投影。"""
        br = self.boundingRect()
        s = _fit_snapshot_scale(s, br.width(), br.height())
        w, h = max(1, math.ceil(br.width() * s)), max(1, math.ceil(br.height() * s))

        def draw(q):
            q.scale(s, s)
            q.translate(-br.left(), -br.top())
            self._paint_body(q)
        return _tiled_pixmap(w, h, s, draw)

    def _zoom_image(self, scale):
        if self._zoom_snap is None:
            tiles = self._snapshot(scale)
            self._zoom_snap = tiles, QRectF(0, 0, tiles.width, tiles.height)
        return self._zoom_snap

    def paint(self, p: QPainter, opt, widget=None):
        m = self.morph_rect()
        v = self.c.view
        if m is None and v._zooming_cache:
            p.setRenderHint(QPainter.SmoothPixmapTransform)   # 试过最近邻：4K 下并不更快，保留平滑
            _draw_tiles_rect(p, self._zoom_image(v._zoom_snap_scale)[0], self.boundingRect())
            return
        # 滚动和拖选会持续使两份悬停快照失效，此时直接画当前帧。
        selecting = self._drag and self._drag[0] in ('select_answer', 'select_prompt')
        if (m is None and (self._hover_anim or self._lifting) and not selecting
                and v._scroll_node != self.node.id):
            # 悬停 / 拿起只改变底板（投影深浅、描边颜色）：正文拍一次，底板每帧按当前进度用九宫格画。
            # 以前浮起前、浮起后各整张拍一次再交叉淡入，结束后设备缓存再整张画一次——一次悬停三遍排版。
            if not self._paint_layered(p, live=True):
                self._paint_hover_fade(p)
            return
        if m is None:
            # 只是选中 / 当前路径变了：正文快照还在，贴正文 + 按新状态画底板和动态部件，不再重排整张卡片
            if self._snap_look:
                if self._paint_layered(p, live=True):
                    self.c._keep_snapshot(self, self._morph_snap[3])
                    return
            # 动画刚结束、Qt 重建设备缓存：内容和动画里那张正文快照一样，直接合成，不再整张排版一遍。用完就放掉省内存。
            elif self._morph_snap is not None:
                done = self._paint_layered(p, live=False)
                self._morph_snap = None
                if done:
                    return
            self._paint_body(p)
            return
        # 形态过渡：先画一块当前大小的底板，再把最终内容裁进去、淡入（像 iOS 卡片展开）
        r, e = m
        p.setRenderHint(QPainter.Antialiasing)
        sel = self.c.selected_id == self.node.id or self.is_picked()
        small = self.mode in ("dot", "prompt") and not self.is_head()
        radius = min(r.width(), r.height()) / 2 if small else min(12.0, min(r.width(), r.height()) / 2)
        _draw_surface(p, r, radius, self._edge_color(sel), 1.5 if sel else 1.0, halo=sel, lift=self._lift_factor())
        p.save()
        clip = QPainterPath()
        clip.setFillRule(Qt.WindingFill)
        clip.addRoundedRect(r, radius, radius)
        # 工具条骑在上边缘，连线挂点跨过左边缘。流式回答长高时两者都要保持完整。
        if not small:
            clip.addRect(QRectF(-6, -14, r.width() + 6, 14 + HUB_Y + 5))
        if self.drop_hint:
            clip.addRect(self._drop_box().adjusted(-1, -1, 1, 1))
        p.setClipPath(clip, Qt.IntersectClip)
        if self._morph[2]:
            p.setOpacity(min(1.0, 0.25 + e * 1.1))
        try:
            snap = self._content_snapshot(p)
            self._draw_content(p, snap)
            for what in snap[5]:
                if what == "hub":
                    self._paint_hub(p)
                elif what == "actions":
                    self._paint_actions(p)
        finally:
            p.restore()

    def _snap_scale(self, p: QPainter) -> float:
        """快照的清晰度（设备像素 / 场景单位）。不含拿起时的放大：那是外层变换，每帧都略有不同。"""
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        return abs(p.worldTransform().m11()) * dpr / self.scale()

    @staticmethod
    def _snap_geometry(br: QRectF, scale: float):
        """正文快照的清晰度和图幅。超过 4096 像素（超大卡片高倍放大）时等比降低清晰度让整张图都装得下，
        不再把图截到 4096 —— 以前超出上限的正文会缺块。返回 (清晰度, ox, oy, w, h)。"""
        def ext(sc):
            ox, oy = math.ceil(-br.left() * sc), math.ceil(-br.top() * sc)
            return ox, oy, max(1, ox + math.ceil(br.right() * sc)), max(1, oy + math.ceil(br.bottom() * sc))

        s = max(1e-3, scale)
        ox, oy, w, h = ext(s)
        if w > 4096 or h > 4096 or w * h > 16 * 1024 * 1024:
            k = min(4096.0 / w, 4096.0 / h, math.sqrt(16 * 1024 * 1024 / max(1, w * h)))
            s = max(1e-3, s * k * 0.999)
            ox, oy, w, h = ext(s)
            w, h = min(w, 4096), min(h, 4096)
        return s, ox, oy, w, h

    def _content_snapshot(self, p: QPainter, create=True):
        """不含底板的正文按当前清晰度拍一次：(键, 原点 x, 原点 y, 图, 底板参数)。尺寸 / 清晰度 / 滚动变了才重拍；
        内容变了由 update() 作废。图按清晰度 s 整数倍对齐：节点原点落在图上的整像素 (原点 x, 原点 y) 处，
        这样不缩放时可以 1:1 贴到设备像素上（不重采样，文字和直接画一样清楚）。"""
        s = self._snap_scale(p)
        key = (QSize(self._size), round(s, 3), self.scroll)
        snap = self._morph_snap
        if snap is not None and snap[0] == key:
            return snap
        if not create:
            return None
        br = self.boundingRect()
        s = _fit_snapshot_scale(s, br.width(), br.height())
        ox, oy = math.ceil(-br.left() * s), math.ceil(-br.top() * s)
        w = max(1, ox + math.ceil(br.right() * s))
        h = max(1, oy + math.ceil(br.bottom() * s))
        surfs, lives = [], []
        self._record_surface = surfs
        self._record_live = lives
        try:
            def draw(q):
                q.translate(ox, oy)
                q.scale(s, s)
                self._paint_body(q)
            tiles = _tiled_pixmap(w, h, s, draw)
        finally:
            self._record_surface = None
            self._record_live = None
        snap = self._morph_snap = (key, ox, oy, tiles, surfs, lives)
        return snap

    def _draw_content(self, p: QPainter, snap):
        _, ox, oy, tiles, *_ = snap
        s = tiles.scale
        frame = _device_frame(p)
        if frame is not None and abs(frame[0].m11() - s) < 1e-3:
            # 不缩放：节点原点取整到设备像素后 1:1 贴（底板九宫格用同样的取整，两者不会错开）
            to_dev, dpr = frame
            o = to_dev.map(QPointF(0, 0))
            p.save()
            p.setWorldTransform(_device_xform(dpr))
            _draw_tiles_device(p, tiles, round(o.x()) - ox, round(o.y()) - oy)
            p.restore()
            return
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        _draw_tiles_rect(p, tiles, QRectF(-ox / s, -oy / s, tiles.width / s, tiles.height / s))

    def _paint_layered(self, p: QPainter, live: bool) -> bool:
        """底板（九宫格，按当前悬停 / 拿起进度）+ 正文快照 + 动态部件。只用于有标准底板的形态；圆点（描边颜色在正文里）、
        会话头（标题宽度看动作条）和多选（外圈画在底板下面）返回 False，由调用方照旧画。live=False：只用已有的快照，没有就返回 False。"""
        if self.is_head() or (self.mode == "dot" and not self.is_head()) or self.is_picked():
            return False
        snap = self._content_snapshot(p, create=live)
        if snap is None or not snap[4]:
            return False
        sel = self.c.selected_id == self.node.id
        edge = self._edge_color(sel)
        # 底板颜色 / 粗细 / 外圈 / 浮起都按当前状态重算（拍照时记下的只是位置和圆角）
        if self.mode == "prompt":
            edge_w, halo, lift = (1.5 if sel else 1.0), sel, 0.6
        else:
            edge_w = 1.5 if (sel or self.drop_hint) else 1.0
            halo = sel or self.drop_hint
            lift = 1.4 if sel else 1.0
        p.setRenderHint(QPainter.Antialiasing)
        for b, radius, *_ in snap[4]:
            _draw_surface(p, b, radius, edge, edge_w, halo, lift * self._lift_factor())
        self._draw_content(p, snap)
        for what in snap[5]:
            if what == "hub":
                self._paint_hub(p)
            elif what == "actions":
                self._paint_actions(p)
        return True

    def _paint_body(self, p: QPainter):
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        n = self.node
        picked = self.is_picked()
        sel = self.c.selected_id == n.id or picked
        edge = self._edge_color(sel)
        b = self.body()
        if picked:                       # 多选：外面一圈半透明强调色
            rr = b.adjusted(-6, -6, 6, 6)
            rad = rr.height() / 2 if self.mode in ("dot", "prompt") else 17
            if self._record_gpu is not None:
                # 合成器：画在底板下面（先记一块只有颜色、没有投影和描边的底板），不压到卡片内容上
                self._record_gpu.append({"rect": QRectF(rr), "radius": float(rad), "edge": QColor(0, 0, 0, 0),
                                         "edge_w": 0.0, "halo": False, "lift": 1.0, "shadow": False,
                                         "fill": QColor(theme.color("accent", 40)), "fixed_edge": True})
            else:
                p.setPen(Qt.NoPen)
                p.setBrush(theme.color("accent", 40))
                p.drawRoundedRect(rr, rad, rad)
        if self.is_head():
            self._paint_head(p, b, edge, sel)
            self._paint_hub(p)
            return
        if self.mode == "prompt":
            self._surf(p, b, PILL_H / 2, edge, 1.5 if sel else 1, halo=sel and not picked, lift=0.6)
            label, col = self._status()
            p.setPen(Qt.NoPen)
            p.setBrush(theme.color("accent", 210) if n.attachments else
                       (col if n.status in (PENDING, STREAMING, ERROR) else theme.color("muted", 170)))
            p.drawEllipse(QPointF(12, PILL_H / 2), 3.5, 3.5)
            p.setPen(INK)
            p.setFont(_font(12))
            r = QRectF(22, 0, b.width() - 30, PILL_H)
            p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft,
                       p.fontMetrics().elidedText(self.pill_text(), Qt.ElideRight, int(r.width())))
            self._paint_drop_hint(p)
            return
        if self.mode == "dot":
            # 压在线上的一颗"珠子"：卡片色的外环把线断开，里面一颗实心的核；有分叉时核变大、写数字
            kids = len(self.c._children.get(n.id, ()))
            c = QPointF(12, 12)
            hot = sel or self.drop_hint or self.hover
            if sel and not picked:
                p.setPen(Qt.NoPen)
                p.setBrush(theme.color("accent", 46))
                p.drawEllipse(c, 12, 12)
            p.setPen(QPen(edge if hot else CARD_EDGE, 1.5 if sel else 1))
            p.setBrush(CARD)
            p.drawEllipse(c, 9, 9)
            core = theme.color("accent", 230) if (n.attachments or sel) else theme.color("muted", 200)
            p.setPen(Qt.NoPen)
            p.setBrush(core)
            if kids > 1:
                p.drawEllipse(c, 7, 7)
                p.setPen(theme.ON_ACCENT if (n.attachments or sel) else CARD)
                p.setFont(_font(9, True))
                p.drawText(QRectF(c.x() - 7, c.y() - 7, 14, 14), Qt.AlignCenter, str(kids))
            else:
                p.drawEllipse(c, 4, 4)
            self._paint_drop_hint(p)
            return

        self._surf(p, b, 12, edge, 1.5 if (sel or self.drop_hint) else 1, halo=(sel and not picked) or self.drop_hint,
                   lift=1.4 if sel else 1.0)
        if n.session_id:          # 会话里的一轮：左边一条强调色细条，和普通节点一眼分开
            p.setPen(Qt.NoPen)
            p.setBrush(theme.color("accent", 120))
            p.drawRoundedRect(QRectF(0, 24, 2.5, max(8.0, b.height() - 40)), 1.25, 1.25)
        self._paint_hub(p)

        if self.mode == "card":
            self._paint_prompt(p, PROMPT_CARD_LINES)
            th = self._thumb_h()
            if th:
                r = self._thumb_rects[0][1]
                pm = self.c.pixmap(n.attachments[0].capture_id)
                cap0 = self.c.store.captures.get(n.attachments[0].capture_id)
                fpm = pm
                if cap0 is not None and cap0.kind == "video" and 0 in self._vframe:
                    fpm = self.c.video_frame(cap0.id, self._vframe[0]) or pm
                src = QRectF(0, 0, fpm.width(), min(fpm.height(), fpm.width() * th / r.width()))
                path = QPainterPath()
                path.addRoundedRect(r, 6, 6)
                p.save()
                p.setClipPath(path, Qt.IntersectClip)
                p.drawPixmap(r, fpm, src)
                p.restore()
                p.setPen(QPen(ACCENT, 2) if self.hot_thumb == 0 else QPen(theme.CARD_EDGE, 1))
                p.setBrush(Qt.NoBrush)
                p.drawRoundedRect(r, 6, 6)
                if cap0 is not None and cap0.kind == "video":
                    self._video_badge(p, r, cap0, self._vframe.get(0))
                if len(n.attachments) > 1:
                    p.setPen(Qt.NoPen)
                    p.setBrush(QColor(0, 0, 0, 160))
                    box = QRectF(r.right() - 34, r.bottom() - 24, 28, 18)
                    p.drawRoundedRect(box, 9, 9)
                    p.setPen(QColor("white"))
                    p.setFont(_font(11))
                    p.drawText(box, Qt.AlignCenter, f"×{len(n.attachments)}")
            if self._snip_doc is not None and self._snip_p.toPlainText():
                doc = self._snip_doc
                area = self._snippet_rect()
                m = doc.documentMargin()
                p.save()
                p.setClipRect(area.adjusted(-2, 0, 2, 0), Qt.IntersectClip)
                p.translate(area.topLeft() - QPointF(m, m))
                ctx = self._ctx(self._snip_col)
                ctx.clip = QRectF(0, m, doc.textWidth(), area.height())
                if self._selecting_snip and self._prompt_selection is not None:
                    _document_selection(ctx, self._prompt_cursor())
                doc.documentLayout().draw(p, ctx)
                p.restore()
            elif self._snip_p.toPlainText():
                self._snip_p.draw(p, QPointF(PAD, self._snip_y), self._snip_col, 3,
                                  selection=self._prompt_selection if self._selecting_snip else None)
            if self.running():
                steps = [tuple(s) for s in self.live().get("steps") or ()]
                if steps:
                    _paint_steps(p, steps[-1:], PAD, self._live_y, CARD_W - 2 * PAD)
                else:
                    p.setFont(_font(12))
                    p.setPen(MUTED)
                    p.drawText(QRectF(PAD, self._live_y, CARD_W - 2 * PAD, STEP_H), Qt.AlignVCenter,
                               self.live_header())
            self._paint_actions(p)
            self._paint_drop_hint(p)
            return

        # ---- open：提示词在最上面，时间 / 状态缩在右上角
        if self.split:
            self._paint_split(p, b)
        else:
            self._paint_draft(p, b)
        self._paint_actions(p)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.HOVER_EDGE)
        for dx, dy in ((6, 6), (11, 6), (6, 11)):
            p.drawEllipse(QPointF(b.width() - dx, b.height() - dy), 1.2, 1.2)
        self._paint_drop_hint(p)

    def _paint_prompt(self, p, max_lines=None, last_w=None):
        """提示词（最上面）+ 右上角的时间 / 状态，和提示词第一行竖直居中对齐。"""
        area = self._prompt_view() if self.split else self._prompt_rect
        scroll = self._prompt_scroll if self.split else 0.0
        pos = area.topLeft() - QPointF(0, scroll)
        p.save()
        selection = None if self._selecting_snip else self._prompt_selection
        doc = self._prompt_doc
        if doc is not None:
            m = doc.documentMargin()
            p.save()
            p.setClipRect(area, Qt.IntersectClip)
            p.translate(pos - QPointF(m, m))
            ctx = self._ctx(self._prompt_color())
            ctx.clip = QRectF(0, scroll + m, doc.textWidth(), area.height())
            if selection:
                _document_selection(ctx, self._prompt_cursor())
            doc.documentLayout().draw(p, ctx)
            p.restore()
            first_h = QFontMetricsF(doc.defaultFont()).height()
        else:
            visible = None
            if self.split and self._prompt_limit:
                p.setClipRect(area, Qt.IntersectClip)
                visible = self._prompt_p.line_at(scroll), self._prompt_p.line_at(scroll + area.height()) + 1
            self._prompt_p.draw(p, pos, self._prompt_color(), max_lines, last_w, visible, selection)
            first_h = self._prompt_p.first_line_h()
        corner = _paint_corner(p, self._corner(), self.body().width() - PAD, pos.y(), first_h)
        self._corner_rect = corner.intersected(area)
        p.restore()
        if self.split and self._prompt_limit:
            self._scrollbar(p, area.adjusted(0, 0, 10, 0), scroll, self._prompt_limit)

    def _paint_hub(self, p):
        """卡片 / 展开 / 会话头左上的小圆点：就是它缩成圆点时的那个点，连线都连在这里。"""
        if self._record_surface is not None:
            self._record_live.append("hub")         # 亮不亮看当前路径：拍正文快照时不画，合成时再画
            return
        n = self.node
        lit = self.c.selected_id == n.id or self.c.on_active_path(n.id) or n.origin == "session"
        p.setPen(QPen(theme.SCRIM, 1.5))
        p.setBrush(theme.color("accent", 230) if lit else theme.color("muted", 190))
        p.drawEllipse(QPointF(0, HUB_Y), 3.5, 3.5)

    def _ctx(self, color):
        ctx = QAbstractTextDocumentLayout.PaintContext()
        ctx.palette.setColor(QPalette.Text, color)
        return ctx

    def _paint_draft(self, p, b):
        n = self.node
        top = self._body_top
        if n.prompt:
            self._paint_prompt(p, PROMPT_LINES)
        else:  # 状态与图片左对齐，右上角留给读图按钮。
            meta = self._corner()
            self._corner_rect = _paint_corner(p, meta, PAD + _corner_width(meta), 5, HEADER - 10)
        p.save()
        p.setClipRect(QRectF(1, top, b.width() - 2, b.height() - top - 1), Qt.IntersectClip)
        p.translate(0, -self.scroll)
        for i, r, s in self._img_rects:
            a = n.attachments[i]
            cap = self.c.store.captures.get(a.capture_id)
            if cap is not None and cap.kind == "video":
                fi = self.frame_of(i)
                pm = self.c.video_frame(a.capture_id, fi) or self.c.pixmap(a.capture_id)
                p.drawPixmap(r, pm, QRectF(pm.rect()))
                p.save()
                p.translate(r.topLeft())
                draw_strokes(p, a.strokes, s, frame=fi)
                p.restore()
                self._video_badge(p, r, cap, fi)
                self._timeline(p, r, cap, a, fi)
            else:
                pm = self.c.pixmap(a.capture_id)
                p.drawPixmap(r, pm, QRectF(pm.rect()))
                p.save()
                p.translate(r.topLeft())
                draw_strokes(p, a.strokes, s)
                p.restore()
            p.setPen(QPen(theme.HOVER_EDGE, 1, Qt.DashLine))
            p.setBrush(Qt.NoBrush)
            p.drawRect(r)
        p.restore()
        if self.can_scroll():
            self._scrollbar(p, QRectF(0, top, b.width(), b.height() - top), self.scroll,
                            self.content_h - b.height())

    def _paint_split(self, p, b):
        n = self.node
        # 提示词：最上面，固定，不随回答滚动；超过三行时末行省略，后面一个"全文"
        pr = self._prompt_rect
        if self.prompt_elided and not self.prompt_full:
            tw = self._more_width
            self._paint_prompt(p, PROMPT_LINES, last_w=pr.width() - tw)
            lh = 18 if self._prompt_doc is not None else self._prompt_p.first_line_h()
            ly = pr.bottom() - lh if self._prompt_doc is not None else pr.top() + self._prompt_p.line_top(PROMPT_LINES - 1)
            p.setFont(_font(11, True))
            p.setPen(ACCENT)
            p.drawText(QRectF(pr.right() - tw, ly, tw, lh),
                       Qt.AlignVCenter | Qt.AlignRight, "全文")
        else:
            self._paint_prompt(p)
            if self.prompt_elided:
                p.setFont(_font(11, True))
                p.setPen(ACCENT)
                p.drawText(QRectF(pr.left(), pr.bottom() - 18, pr.width(), 18),
                           Qt.AlignVCenter | Qt.AlignRight, "收起")
        # 缩略图
        for i, r in self._thumb_rects:
            self._paint_thumb(p, i, r)
        # 结束后收起的过程
        if not self._process_rect.isNull():
            r = self._process_rect
            p.setFont(_font(11, True))
            p.setPen(MUTED)
            p.drawText(r, Qt.AlignVCenter | Qt.AlignLeft, self.process_label())
            if self.show_process:
                _paint_steps(p, self._process_steps(), PAD, r.bottom() - 2, r.width())
        # 分隔线
        p.setPen(QPen(theme.CARD_EDGE, 1))
        p.drawLine(QPointF(PAD, self._answer_top - 8.5), QPointF(b.width() - PAD, self._answer_top - 8.5))
        # 回答：只有这一块滚动
        ar = self.answer_rect()
        p.save()
        p.setClipRect(ar.adjusted(-2, 0, 2, 0), Qt.IntersectClip)
        if self.running():
            # 进行中：状态 · 用时 · 步数，下面最近几步（追问用强调色）。结束时这一块换成回答，过程收起
            lv = self.live()
            p.setPen(theme.ACCENT if n.meta.get("waiting") == "approval" else UNDERLINE)
            p.setFont(_font(13))
            dots = "·" * (1 + int(time.time() * 3) % 3)
            p.drawText(QRectF(ar.left(), ar.top(), ar.width(), 22), Qt.AlignVCenter, self.live_header() + " " + dots)
            steps = [tuple(s) for s in lv.get("steps") or ()][-LIVE_LINES:]
            if steps:
                _paint_steps(p, steps, ar.left(), ar.top() + 22, ar.width())
        elif n.status == PENDING or (n.status == STREAMING and not n.answer) or not n.answer:
            label, col = self._status()
            p.setPen(UNDERLINE if n.status in (PENDING, STREAMING) else MUTED)
            p.setFont(_font(13))
            dots = "·" * (1 + int(time.time() * 3) % 3)
            txt = ("思考中 " + dots) if not n.session_id else (label.rstrip("…") + " " + dots)
            if n.status not in (PENDING, STREAMING):
                txt = "（没有回答）"
            p.drawText(QRectF(ar.left(), ar.top(), ar.width(), 22), Qt.AlignVCenter, txt)
        else:
            m = self._answer_margin()
            p.translate(ar.left() - m, ar.top() - self.scroll - m)
            ctx = self._ctx(theme.ERR_TEXT if n.status == ERROR else INK)
            ctx.clip = QRectF(0, self.scroll + m, ar.width() + 2 * m, ar.height())
            _document_selection(ctx, self._answer_selection)
            if (self.c.view._scroll_node != n.id or self._answer_selection.hasSelection()
                    or not self._draw_scroll_strip(p, ctx)):
                self._answer_doc.documentLayout().draw(p, ctx)
        p.restore()
        if self.can_scroll():
            self._scrollbar(p, ar.adjusted(0, 0, PAD - 2, 0), self.scroll, self._answer_h - self.answer_view_h())

    def _draw_scroll_strip(self, p, ctx):
        # 整个视口只保留一块，左右各留 2px 给斜体字形，纵向预绘半屏。
        view = self.c.view
        doc = self._answer_doc
        scale = abs(p.deviceTransform().m11())
        visible = ctx.clip.adjusted(-2, 0, 2, 0)
        extra = min(180.0, visible.height() / 2)
        key = (doc, doc.revision(), doc.textWidth(), scale, theme.NAME)
        cached = view._scroll_strip
        if cached is None or cached[0] != key or not cached[1].contains(visible):
            rect = visible.adjusted(0, -extra, 0, extra)
            w, h = math.ceil(rect.width() * scale), math.ceil(rect.height() * scale)
            if min(w, h) <= 0 or max(w, h) > 4096 or w * h > 4_194_304:
                return False
            pm = QPixmap(w, h)
            if pm.isNull():
                return False
            pm.fill(Qt.transparent)
            with QPainter(pm) as q:
                q.setRenderHints(p.renderHints())
                q.scale(scale, scale)
                q.translate(-rect.left(), -rect.top())
                ctx.clip = rect
                doc.documentLayout().draw(q, ctx)
            view._scroll_strip = key, rect, pm
        else:
            _, rect, pm = cached
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        p.drawPixmap(visible, pm, QRectF(0, (visible.top() - rect.top()) * scale,
                                         visible.width() * scale, visible.height() * scale))
        return True

    def _paint_thumb(self, p, i, r):
        a = self.node.attachments[i]
        cap = self.c.store.captures.get(a.capture_id)
        pm = self.c.pixmap(a.capture_id)
        fi = None
        if cap is not None and cap.kind == "video":
            fi = self.frame_of(i)
            pm = self.c.video_frame(a.capture_id, fi) or pm
        if pm is None or pm.isNull():
            return
        s = min(r.width() / pm.width(), r.height() / pm.height())
        img = QRectF(0, 0, pm.width() * s, pm.height() * s)
        img.moveCenter(r.center())
        path = QPainterPath()
        path.addRoundedRect(r, 6, 6)
        p.save()
        p.setClipPath(path, Qt.IntersectClip)
        p.fillRect(r, theme.SCRIM)
        p.drawPixmap(img, pm, QRectF(pm.rect()))
        p.translate(img.topLeft())
        draw_strokes(p, a.strokes, s, frame=fi)
        p.restore()
        p.setPen(QPen(ACCENT if self.hot_thumb == i else theme.CARD_EDGE, 2 if self.hot_thumb == i else 1))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(r, 6, 6)
        if cap is not None and cap.kind == "video":
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(0, 0, 0, 150))
            bar = QRectF(r.left() + 4, r.bottom() - 7, r.width() - 8, 3)
            p.drawRoundedRect(bar, 1.5, 1.5)
            p.setBrush(ACCENT)
            n = self.frame_count(cap)
            p.drawRoundedRect(QRectF(bar.left(), bar.top(), bar.width() * (fi or 0) / max(1, n - 1), 3), 1.5, 1.5)
            draw_icon(p, "play", QRectF(r.left() + 4, r.top() + 4, 14, 14), QColor("white"))

    def _scrollbar(self, p, area: QRectF, pos, rng):
        if rng <= 0:
            return
        frac = pos / rng
        track = area.height() - 12
        hh = max(24.0, track * area.height() / (area.height() + rng))
        hy = area.top() + 6 + frac * (track - hh)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.HOVER_EDGE)
        p.drawRoundedRect(QRectF(area.right() - 6, hy, 3, hh), 1.5, 1.5)

    def _paint_head(self, p, b, edge, sel):
        """会话头：Claude/Codex · 会话名、状态、目标窗格、工作目录。"""
        ses = self.session()
        self._surf(p, b, 12, edge, 1.5 if (sel or self.drop_hint) else 1, halo=sel or self.drop_hint,
                   lift=1.4 if sel else 1.0)
        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(b.adjusted(1, 1, -1, -1), 11, 11)
        p.setClipPath(clip, Qt.IntersectClip)     # 求交：形态过渡时外面还有一层外框裁剪
        p.fillRect(QRectF(0, 0, b.width(), 36), theme.color("accent", 16))
        p.restore()
        p.setPen(QPen(theme.CARD_EDGE, 1))
        p.drawLine(QPointF(1, 36.5), QPointF(b.width() - 1, 36.5))
        draw_icon(p, "terminal", QRectF(PAD, 9, 18, 18), ACCENT)
        p.setPen(INK)
        p.setFont(_font(14, weight=QFont.DemiBold))
        title = f"{ses.provider_label} · {ses.session}" if ses else self.node.prompt
        w_act = ACT * len(self.actions()) + 12 if self.show_actions() else 0
        p.drawText(QRectF(PAD + 24, 0, b.width() - PAD - 28 - w_act, 36), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(title, Qt.ElideRight, int(b.width() - PAD - 28 - w_act)))
        if ses is None:
            return
        from .sessions import state_message
        y = 44
        col = theme.color(SESSION_STATE_COLOR.get(ses.state, "danger"))
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        p.drawEllipse(QRectF(PAD + 2, y + 5, 9, 9))
        p.setPen(col if ses.state not in ("idle",) else INK)
        p.setFont(_font(12, True))
        busy = self.c.sessions is not None and self.c.sessions.busy(ses.id)
        st = state_message(ses.state, ses.state_detail if ses.state not in ("idle", "busy") else "")
        if busy and ses.state not in ("approval",):
            st = "等待这一轮的回答…"
        p.drawText(QRectF(PAD + 18, y, b.width() - 2 * PAD - 18, 20), Qt.AlignVCenter,
                   p.fontMetrics().elidedText(st, Qt.ElideRight, int(b.width() - 2 * PAD - 18)))
        # 卡片上只留"它在哪"：目录（中间省略）。窗格地址、键位说明放进悬停提示
        if ses.workdir:
            p.setPen(MUTED)
            p.setFont(_font(11))
            draw_icon(p, "folder", QRectF(PAD + 1, y + 27, 12, 12), MUTED)
            p.drawText(QRectF(PAD + 18, y + 24, b.width() - 2 * PAD - 18, 18), Qt.AlignVCenter,
                       p.fontMetrics().elidedText(ses.workdir, Qt.ElideMiddle, int(b.width() - 2 * PAD - 18)))
        tgt = f"{ses.backend} · {ses.target} · {ses.pane_id}" + (f" · -L {ses.socket}" if ses.socket else "")
        tip = f"{tgt}\n{ses.workdir}\nT 打开终端  ·  S 同步" if ses.workdir else f"{tgt}\nT 打开终端  ·  S 同步"
        if self.toolTip() != tip:
            self.setToolTip(tip)
        self._paint_actions(p)
        self._paint_drop_hint(p)

    def _gloss_badge(self, p, at: QPointF):
        """来自划线的节点：琥珀色图钉徽标（"读"的语义色），悬停提示见 tooltip。"""
        r = QRectF(at.x(), at.y(), 22, 22)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.color("scrim", 190))
        p.drawRoundedRect(r, 6, 6)
        draw_icon(p, "pin", r.adjusted(3, 3, -3, -3), UNDERLINE)

    def _paint_lock(self, p):
        """锁定了形态的节点：左下角一把小锁。"""
        if not layout.is_locked(self.node):
            return
        b = self.body()
        if self.mode == "dot":
            x, y, s = b.width() - 8, b.height() - 8, 7.0
        else:
            x, y, s = 7.0, b.height() - 13, 8.0
        p.save()
        p.setPen(QPen(theme.color("muted", 230), 1.2))
        p.setBrush(Qt.NoBrush)
        p.drawArc(QRectF(x + s * 0.18, y - s * 0.45, s * 0.64, s * 0.9), 0, 180 * 16)
        p.setPen(Qt.NoPen)
        p.setBrush(theme.color("muted", 230))
        p.drawRoundedRect(QRectF(x, y, s, s * 0.7), 1.5, 1.5)
        p.restore()

    def _paint_drop_hint(self, p):
        """跟随鼠标的图悬停在节点上时：卡片上方直接写出放下的后果。（各种形态最后都会调到这里：顺便画形态锁。）"""
        self._paint_lock(p)
        if not self.drop_hint:
            return
        txt = self.drop_label()
        p.setFont(_font(12, True))
        box = self._drop_box()
        p.setPen(Qt.NoPen)
        p.setBrush(ACCENT)
        p.drawRoundedRect(box, 12, 12)
        ic = "image" if self.node.status == DRAFT or "草稿" in txt else ("terminal" if self.node.session_id
                                                                         else "branch")
        draw_icon(p, ic, QRectF(8, -26, 16, 16), theme.ON_ACCENT)
        p.setPen(theme.ON_ACCENT)
        p.drawText(box.adjusted(26, 0, 0, 0), Qt.AlignVCenter | Qt.AlignLeft, txt)

    # ------------------------------------------------------------ 录屏
    def frame_count(self, cap) -> int:
        return len(cap.frame_times) or 1

    def frame_of(self, att_index: int) -> int:
        a = self.node.attachments[att_index]
        cap = self.c.store.captures[a.capture_id]
        return self._vframe.get(att_index, cap.poster_index)

    def _video_badge(self, p, r: QRectF, cap, fi=None):
        from .video import frame_time
        txt = f"▶ {cap.duration:.1f}s"
        if fi is not None:
            txt = f"▶ {frame_time(cap.frame_times, fi, cap.fps):.1f}/{cap.duration:.1f}s"
        p.setFont(_font(11, True))
        w = p.fontMetrics().horizontalAdvance(txt) + 14
        box = QRectF(r.left() + 6, r.top() + 6, w, 20)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 170))
        p.drawRoundedRect(box, 10, 10)
        p.setPen(QColor("white"))
        p.drawText(box, Qt.AlignCenter, txt)

    def _timeline(self, p, r: QRectF, cap, att, fi):
        n = self.frame_count(cap)
        if self.node.status == DRAFT:  # 提示：底部这条可以拖动预览
            p.fillRect(QRectF(r.left(), r.bottom() - SCRUB_STRIP, r.width(), SCRUB_STRIP), QColor(0, 0, 0, 70))
        bar = QRectF(r.left(), r.bottom() - 5, r.width(), 5)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 150))
        p.drawRect(bar)
        frac = fi / max(1, n - 1)
        p.setBrush(ACCENT)
        p.drawRect(QRectF(bar.left(), bar.top(), bar.width() * frac, bar.height()))
        p.setBrush(UNDERLINE)
        for t in sorted({s.t for s in att.strokes if s.t is not None}):
            x = bar.left() + bar.width() * t / max(1, n - 1)
            p.drawRect(QRectF(x - 1.5, bar.top() - 3, 3, bar.height() + 3))

    def _scrub(self, pos: QPointF):
        """录屏上横向移动鼠标 = 预览（不需要任何按钮）。
        草稿：画面上用来圈画（帧保持不动），只有底部时间条用来拖动预览；卡片/展开：缩略图上移动即预览。"""
        hit = self.thumb_at(pos)
        if hit is not None:
            i, r = hit
            cap = self.c.store.captures.get(self.node.attachments[i].capture_id)
            if cap is not None and cap.kind == "video":
                self._set_frame(i, cap, (pos.x() - r.left()) / max(1.0, r.width()))
            return
        if self.mode != "open" or self.split:
            return
        q = QPointF(pos.x(), pos.y() + self.scroll)
        for i, r, s in self._img_rects:
            cap = self.c.store.captures.get(self.node.attachments[i].capture_id)
            if cap is not None and cap.kind == "video" and r.contains(q):
                if self.node.status == DRAFT and q.y() < r.bottom() - SCRUB_STRIP:
                    return
                self._set_frame(i, cap, (q.x() - r.left()) / max(1.0, r.width()))
                return

    def _set_frame(self, i, cap, frac):
        n = self.frame_count(cap)
        fi = max(0, min(n - 1, int(round(frac * (n - 1)))))
        if self._vframe.get(i) != fi:
            self._vframe[i] = fi
            self.update()

    # ------------------------------------------------------------ 交互
    def _img_at(self, pos: QPointF):
        if self.mode != "open" or self.split:
            return None
        q = QPointF(pos.x(), pos.y() + self.scroll)
        if pos.y() < self._body_top:
            return None
        for i, r, s in self._img_rects:
            if r.contains(q):
                return i, r, s, q
        return None

    def hoverEnterEvent(self, e):
        if self.c.view.navigating():
            # 视图在动（平移 / 游览 / 惯性 / 缩放 / 镜头过渡）：卡片从静止的指针底下滑过，不算悬停（像 Safari 滚动时一样）。
            # 否则每帧都有卡片浮起 / 落下、预览弹出，缓存图不停作废重画。停下后 View._resume_hover 补上
            return
        self.set_hovered(True)

    def hoverLeaveEvent(self, e):
        self.set_hovered(False)

    def set_hovered(self, on: bool):
        if on == self.hover:
            return
        self.hover = on
        self.set_hover_t(on)
        if on:
            if self.mode in ("dot", "prompt") and not self.is_head():
                self.c.want_preview(self)
        else:
            self.c.drop_preview(self)
            self.hot_action = None
            self.hot_thumb = None
        self.update()

    def hoverMoveEvent(self, e):
        if not self.hover:                 # 导航途中进来、被跳过的悬停：指针真的在它上面动了，补上
            if self.c.view.navigating():
                return
            self.set_hovered(True)
        # 只在可点击的节点上预热，经过空白画布时不要求 GPU 重绘整屏。
        if self.c.view.gpu:
            self.c.view._keep_warm()
        pos = e.pos()
        if self.split and self._answer_doc._sdd_wide_formulas:
            hit = self._answer_position(pos, Qt.ExactHit) if self.answer_rect().contains(pos) else -1
            if hit in self._answer_doc._sdd_wide_formulas:
                self.c.want_preview(self, hit)
            elif self.c._preview_for is self:
                self.c.drop_preview(self)
        hot = self.action_at(pos)
        if hot != self.hot_action:
            self.hot_action = hot
            _, name, key = NODE_ACTIONS[hot] if hot else ("", "", "")
            self.setToolTip(f"{name}  {key}" if hot else "")
            self.update()
        if hot:
            self.setCursor(Qt.PointingHandCursor)
            return
        th = self.thumb_at(pos)
        ti = th[0] if th else None
        if ti != self.hot_thumb:
            self.hot_thumb = ti
            self.update()
        tip = "点击放大" if th else (self._corner_tip() if self._corner_rect.contains(pos) else "")
        if tip != self.toolTip():
            self.setToolTip(tip)
        self._scrub(pos)
        b = self.body()
        if th:
            self.setCursor(Qt.PointingHandCursor)
        elif (self._prompt_at(pos) or self._snippet_at(pos) or
              (self.split and self.node.answer and not self.running() and self.answer_rect().contains(pos))):
            self.setCursor(Qt.IBeamCursor)
        elif self.mode == "open" and pos.x() > b.width() - GRIP and pos.y() > b.height() - GRIP:
            self.setCursor(Qt.SizeFDiagCursor)
        elif self.node.status == DRAFT and self._img_at(pos):
            self.setCursor(Qt.CrossCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def mousePressEvent(self, e):
        pos = e.pos()
        b = self.body()
        if e.button() != Qt.LeftButton:
            e.ignore()
            return
        self.c.drop_preview(None)
        if e.modifiers() & Qt.ControlModifier:
            # Ctrl+单击：加入 / 移出多选，不选中、不弹输入框
            self.c.toggle_pick(self.node.id)
            self._drag = None
            e.accept()
            return
        if self.is_picked() and len(self.c.picked) > 1:
            # 按在多选里的某一个上：拖动 = 一起移动（单击不改变多选）
            self._drag = ("group", e.scenePos(), {nid: QPointF(self.c.items[nid].pos())
                                                  for nid in self.c.picked if nid in self.c.items})
            e.accept()
            return
        if self.c.picked:
            self.c.clear_picks()
        act = self.action_at(pos)
        if act:  # 动作先于选中判定：选中会改变形态，从而移动动作的位置
            e.accept()
            self.c.node_action(self.node.id, act)
            return
        # 选中时可能立刻从圆点展开。命中区域必须取自按下时的形态。
        resize = self.mode == 'open' and pos.x() > b.width() - GRIP and pos.y() > b.height() - GRIP
        th = self.thumb_at(pos)
        on_prompt = self.split and self.prompt_elided and self._prompt_rect.contains(pos)
        snippet = self._snippet_at(pos)
        prompt_text = self._prompt_at(pos) or snippet
        answer_text = self.split and self.node.answer and self.answer_rect().contains(pos)
        on_process = self.split and not self._process_rect.isNull() and self._process_rect.contains(pos)
        # 自动卡片按下就展开会改变鼠标下的文字。等松手区分单击和拖选。
        defer_click = self.mode == 'card' and prompt_text and self.c.selected_id != self.node.id
        if not defer_click and (self.c.selected_id != self.node.id or not (prompt_text or answer_text)):
            self.c.select(self.node.id, frame=False)   # 指针正按在节点上：不移动视图，否则圈画/拖动会错位
        extend = bool(e.modifiers() & Qt.ShiftModifier) and self.hasFocus() and (
            (prompt_text and self._prompt_selection is not None and self._selecting_snip == snippet)
            or (answer_text and not self.running() and self._prompt_selection is None))
        if not extend:
            self.clear_text_selection()
        if prompt_text or (answer_text and not self.running()):
            if self.c._cfloat is not None:
                self.c._cfloat['focus'] = False
            self.setFlag(QGraphicsItem.ItemIsFocusable, True)
            self.c.view.setFocus(Qt.MouseFocusReason)
            self.setFocus(Qt.MouseFocusReason)
        if prompt_text:
            motion.ticker().remove(("scroll", id(self)))
            self._selecting_snip = snippet
            hit = self._prompt_position(pos)
            self._prompt_selection = (self._prompt_selection[0] if extend else hit, hit)
            self._drag = ("select_prompt", pos, on_prompt and not extend, e.scenePos(), defer_click and not extend)
            self.update()
            e.accept()
            return
        if answer_text and not self.running():
            motion.ticker().remove(("scroll", id(self)))
            self._answer_selection.setPosition(max(0, self._answer_position(pos)),
                                               QTextCursor.KeepAnchor if extend else QTextCursor.MoveAnchor)
            self._drag = ("select_answer", pos, extend, e.scenePos())
            self.update()
            e.accept()
            return
        if th is not None:
            # 缩略图：单击 = 灯箱；按住拖动 = 移动节点（拖出 CLICK_SLOP 后变成移动）
            self._drag = ("click", e.scenePos(), self.pos(), ("thumb", th[0]))
        elif on_process:
            self._drag = ("click", e.scenePos(), self.pos(), ("process",))
        elif resize:
            self._drag = ("resize", e.scenePos(), QSize(self._size))
        elif self.node.status == DRAFT and (hit := self._img_at(pos)):
            i, r, s, q = hit
            cap = self.c.store.captures.get(self.node.attachments[i].capture_id)
            t = self.frame_of(i) if cap is not None and cap.kind == "video" else None  # 录屏：画在当前帧上
            self._stroke = (i, Stroke("#ff3b30", 4, [[(q.x() - r.x()) / s, (q.y() - r.y()) / s]], t), r, s)
            self.node.attachments[i].strokes.append(self._stroke[1])
            self._drag = ("draw",)
        else:
            self._drag = ("move", e.scenePos(), self.pos())
        e.accept()

    def undo_last_stroke(self, att_index=None):
        for a in reversed(self.node.attachments if att_index is None else [self.node.attachments[att_index]]):
            if a.strokes:
                a.strokes.pop()
                self.update()
                return True
        return False

    def mouseMoveEvent(self, e):
        if not self._drag:
            return
        if self._drag[0] in ("select_prompt", "select_answer"):
            pos = e.pos()
            prompt = self._drag[0] == "select_prompt"
            self._drag = (self._drag[0], pos, *self._drag[2:])
            self._extend_selection(pos)
            ar = self._prompt_view() if prompt else self.answer_rect()
            if self._scroll_limit(prompt) > 0 and not ar.top() <= pos.y() <= ar.bottom():
                motion.ticker().add(("select", id(self)), self._scroll_selection)
            else:
                motion.ticker().remove(("select", id(self)))
            e.accept()
            return
        if self._drag[0] == "click":
            d = e.scenePos() - self._drag[1]
            if abs(d.x()) + abs(d.y()) * 1.0 > CLICK_SLOP / max(0.1, self.c.view.transform().m11()):
                self._drag = ("move", self._drag[1], self._drag[2])
            else:
                return
        if self._drag[0] in ("group", "move", "resize"):
            self.c.view.item_drag = True
        if self._drag[0] == "group":
            d = e.scenePos() - self._drag[1]
            for nid, start in self._drag[2].items():
                it = self.c.items.get(nid)
                if it is not None:
                    it.setPos(start + d)
                    it.node.x, it.node.y = it.pos().x(), it.pos().y()
                    it.node.meta.pop("home", None)       # 用户亲手放的位置就是新的原位
            self.c.on_item_moved(self._drag[2].keys())
            return
        if self._drag[0] == "move":
            self.set_lifted(True)
            self.setPos(self._drag[2] + (e.scenePos() - self._drag[1]))
            self.node.x, self.node.y = self.pos().x(), self.pos().y()
            self.node.meta.pop("home", None)
            self.c.on_item_moved((self.node.id,))
        elif self._drag[0] == "resize":
            d = e.scenePos() - self._drag[1]
            self.node.w = max(260, self._drag[2].width() + d.x())
            self.node.h = max(120, self._drag[2].height() + d.y())
            if self.node.mode == "auto":
                self.node.mode = "open"
            self.relayout()  # 尺寸变化已经在 relayout 中局部更新了连线
            self.c.reposition_overlays()
        elif self._drag[0] == "draw":
            i, st, r, s = self._stroke
            q = QPointF(e.pos().x(), e.pos().y() + self.scroll)
            st.points.append([round((q.x() - r.x()) / s, 1), round((q.y() - r.y()) / s, 1)])
            self.update()

    def mouseReleaseEvent(self, e):
        self.set_lifted(False)
        self.c.view.item_drag = False
        if self._drag:
            kind = self._drag[0]
            if kind in ("select_prompt", "select_answer"):
                # 高频指针事件可能被合并，最后一个移动事件不一定落在松手的位置。
                if e.pos() != self._drag[1]:
                    self._extend_selection(e.pos())
                clicked = (e.scenePos() - self._drag[3]).manhattanLength() < CLICK_SLOP
                if clicked and not (e.modifiers() & Qt.ShiftModifier):
                    if kind == 'select_answer' and not self._answer_selection.hasSelection():
                        hit = self._answer_position(e.pos(), Qt.ExactHit)
                        if hit >= 0 and self._answer_doc.characterAt(hit) == '\ufffc':
                            self._answer_selection.setPosition(hit)
                            self._answer_selection.setPosition(hit + 1, QTextCursor.KeepAnchor)
                            self.update(self.answer_rect())
                    elif kind == 'select_prompt' and self._prompt_doc is not None:
                        hit = self._prompt_position(e.pos(), Qt.ExactHit)
                        if hit >= 0 and self._prompt_doc.characterAt(hit) == '\ufffc':
                            self._prompt_selection = (hit, hit + 1)
                            self.update(self._prompt_rect)
                click = (clicked and kind == "select_prompt" and self._prompt_selection is not None
                         and self._prompt_selection[0] == self._prompt_selection[1])
                if click and self._drag[4]:
                    self._end_text_drag()
                    self.c.select(self.node.id, frame=False)
                    if self.mode == "card":
                        self.c.view.setFocus(Qt.MouseFocusReason)
                        self.setFocus(Qt.MouseFocusReason)
                elif click and self._drag[2]:
                    self.prompt_full = not self.prompt_full
                    self.relayout()
                    self.c.reposition_overlays()
                self._end_text_drag()
                e.accept()
                return
            if kind == "group":
                self._drag = None
                self.c.request_save()
                return
            what = self._drag[3] if kind == "click" else None
            self._drag = None
            self._stroke = None
            if kind == "click" and what[0] == "thumb":
                self.c.open_lightbox(self.node.id, what[1])
                return
            if kind == "click" and what[0] == "process":
                self.toggle_process()
                return
            self.c.request_save()
            if kind == "draw":
                self.c.reposition_overlays()     # 出现"撤销一笔"

    def focusOutEvent(self, e):
        # 拖选摘要不改变当前节点，切换焦点时也要清理这张卡片的高亮。
        if self.mode == 'card' and self.c.selected_id != self.node.id:
            self.clear_text_selection()
        super().focusOutEvent(e)

    def keyPressEvent(self, e):
        if e.matches(QKeySequence.Copy) and (text := self.selected_text()):
            QApplication.clipboard().setText(text)
            e.accept()
            return
        if e.matches(QKeySequence.SelectAll) and self._prompt_selection is not None:
            self._prompt_selection = (0, self._prompt_end())
            self.update()
            e.accept()
            return
        if e.matches(QKeySequence.SelectAll) and self.split and self.node.answer:
            self._answer_selection.select(QTextCursor.Document)
            self.update()
            e.accept()
            return
        super().keyPressEvent(e)

    def thumb_scene_rect(self, att_index) -> QRectF:
        """缩略图（或草稿大图）在场景里的矩形：灯箱的同图过渡从这里出发、回到这里。"""
        for i, r in self._thumb_rects:
            if i == att_index:
                return self.mapRectToScene(r)
        for i, r, s in self._img_rects:
            if i == att_index:
                return self.mapRectToScene(r.translated(0, -self.scroll))
        return self.sceneBoundingRect()

    def mouseDoubleClickEvent(self, e):
        if self.node.status == DRAFT or self.is_head():
            return
        if e is not None and e.modifiers() & Qt.ControlModifier:
            return                       # Ctrl+双击 = 两次 Ctrl+单击（多选），不切换形态
        if e is not None and self.thumb_at(e.pos()) is not None:
            return                       # 缩略图上的双击 = 两次单击打开灯箱，不切换形态
        if e is not None and self.split and not self.is_picked():
            pos = e.pos()
            if self.node.answer and not self.running() and self.answer_rect().contains(pos):
                self._prompt_selection = None
                hit = self._answer_position(pos, Qt.ExactHit)
                if hit >= 0:
                    cur = self._answer_selection
                    cur.setPosition(hit)
                    if self._answer_doc.characterAt(hit) == "\ufffc":
                        cur.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor)
                    else:
                        cur.select(QTextCursor.WordUnderCursor)
                    self.update()
                e.accept()
                return
            if self.node.prompt and self._prompt_rect.contains(pos):
                self._answer_selection.clearSelection()
                doc = self._prompt_doc
                if doc is None:
                    doc = QTextDocument()
                    doc.setPlainText(self._prompt_p.toPlainText())
                hit = self._prompt_position(pos, Qt.ExactHit)
                if hit < 0:
                    e.accept()
                    return
                cur = QTextCursor(doc)
                cur.setPosition(hit)
                if doc.characterAt(hit) == '\ufffc':
                    cur.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor)
                else:
                    cur.select(QTextCursor.WordUnderCursor)
                self._prompt_selection = (cur.anchor(), cur.position())
                self.update()
                e.accept()
                return
        self.c._set_mode(self.node, layout.next_manual_mode(self.mode))


# =====================================================================================
class ModeSwitch(QFrame):
    """两格的分段控件（顺便问 / 分叉）。接口和 QComboBox 的那一小部分一样：setCurrentIndex / currentIndex / currentData。"""

    def __init__(self, modes, parent=None):
        super().__init__(parent)
        self.setObjectName("sdd-fork-mode")
        self.setAccessibleName("方式")
        self.keys = [k for k, *_ in modes]
        self.buttons = [theme.segment_button(f"sdd-fork-mode-{k}", text, tip, ic)
                        for k, text, tip, ic in modes]
        box, self.group = theme.segmented(self.buttons)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(box)
        self.buttons[0].setChecked(True)

    def setCurrentIndex(self, i: int):
        if 0 <= i < len(self.buttons):
            self.buttons[i].setChecked(True)

    def currentIndex(self) -> int:
        return next((i for i, b in enumerate(self.buttons) if b.isChecked()), 0)

    def currentData(self):
        return self.keys[self.currentIndex()]


class ForkDialog(theme.Dialog):
    """顺便问 / 分叉一问。records 不为空时先选一段本机对话（不需要终端）。
    版式：标题行（右侧只在读取中 / 出错时有字）→ 搜索 → 对话列表（最后一问在上、时间在右上角；下一行 目录 · Agent · 轮数）
    → 问题 → 底行：方式（分段控件，只对 Claude）+「问」「取消」。Ctrl+Enter = 问。"""
    MODES = (("btw", "顺便问", "快，不用工具：Claude 原生 /btw，只凭这段对话的上下文回答，不读文件；"
                                "不会写进那段对话", "ask"),
             ("fork", "分叉", "能读文件，慢一些：带着这段对话的全部上下文另起一个一次性会话，"
                              "可以读文件、跑只读命令；原对话不受影响", "branch"))

    def __init__(self, parent, provider: str, title: str, records=()):
        """records=None：从本机记录选，列表由 add_record 逐条填（边读边显示），读完调 loaded。"""
        super().__init__(parent)
        self.setObjectName("sdd-fork-dialog")
        self.setWindowTitle("顺便问一句")
        theme.styled(self, "dialog")
        pick = records is None or bool(records)
        self.records = []
        self.done_loading = records is not None
        lay = self.chrome("顺便问一句")
        self.list = None
        self.status = None
        self.filter = None
        if pick:
            self.status = QLabel("正在读取…" if records is None else "")
            self.status.setObjectName("sdd-fork-status")
            self.status.setProperty("role", "meta")
            self.head_row.insertWidget(1, self.status)
            self.filter = QLineEdit()
            self.filter.setObjectName("sdd-fork-filter")
            self.filter.setPlaceholderText("搜索")
            self.filter.setToolTip("目录、最后一问、Claude / Codex 或会话 id 开头；空格分隔 = 同时满足")
            self.filter.setAccessibleName("筛选对话")
            self.filter.setClearButtonEnabled(True)
            self.filter.addAction(icon("search", theme.MUTED), QLineEdit.LeadingPosition)
            self.filter.textChanged.connect(lambda _t: self._apply_filter())
            lay.addWidget(self.filter)
            self.list = QListWidget()
            self.list.setObjectName("sdd-fork-records")
            self.list.setAccessibleName("本机的 Agent 对话")
            self.list.setItemDelegate(theme.ListItemDelegate(self.list))
            self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.list.setMouseTracking(True)
            self.list.setMinimumSize(600, 176)
            self.list.currentRowChanged.connect(lambda _i: self._sync_ok())
            lay.addWidget(self.list, 1)
        else:
            ctx = QLabel(title)
            ctx.setObjectName("sdd-fork-session")
            ctx.setProperty("role", "meta")
            ctx.setToolTip("带着这段对话到现在为止的全部上下文，在后台单独回答这一问。\n"
                           "终端里的对话不受影响；只有一个回答，不能接着问。")
            self.head_row.insertWidget(1, ctx)
            self.setMinimumWidth(520)
        self.provider = provider
        self.edit = QPlainTextEdit()
        self.edit.setObjectName("sdd-fork-question")
        self.edit.setPlaceholderText("问题")
        self.edit.setMinimumHeight(96)
        lay.addWidget(self.edit, 1 if not pick else 0)
        self.mode_box = ModeSwitch(self.MODES)
        self.mode_box.setFixedWidth(200)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.mode_box)
        row.addStretch(1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("问")
        bb.button(QDialogButtonBox.Ok).setDefault(True)          # 主按钮：强调色
        bb.button(QDialogButtonBox.Ok).setToolTip("Ctrl+Enter")
        bb.button(QDialogButtonBox.Cancel).setText("取消")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        row.addWidget(bb)
        lay.addLayout(row)
        self.ok_btn = bb.button(QDialogButtonBox.Ok)
        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            QShortcut(QKeySequence(seq), self, activated=self._submit)
        for r in records or ():
            self.add_record(r)
        if records:
            self.loaded(len(self.records))
        self._sync_ok()
        self.edit.setFocus()
        self.edit.textChanged.connect(self._sync_ok)

    def _submit(self):
        if self.ok_btn.isEnabled():
            self.accept()

    def add_record(self, r):
        from .find import short_when
        self.records.append(r)
        where = os.path.basename((r.cwd or "").rstrip("\\/")) or r.cwd or "?"
        label = "Claude" if r.provider == "claude" else "Codex"
        meta = f"{where} · {label}" + (f" · {r.turns} 轮" if r.turns >= 0 else "")
        when = short_when(r.mtime) if r.mtime else ""
        last = " ".join((r.last or "").split()) or "（没有提问）"
        it = QListWidgetItem(f"{last} · {meta} · {when}", self.list)
        it.setData(theme.ListItemDelegate.PRIMARY, last)
        it.setData(theme.ListItemDelegate.META, meta)
        it.setData(theme.ListItemDelegate.CORNER, when)
        it.setToolTip(f"{last}\n{meta} · {when}\n{r.cwd}")
        hide = not self._matches(r, f"{meta} {when}", last)
        self.list.setRowHidden(self.list.count() - 1, hide)
        if self.list.currentRow() < 0 and not hide:
            self.list.setCurrentRow(self.list.count() - 1)
        self._sync_ok()

    def _matches(self, r, meta, last) -> bool:
        """筛选框里的每个词都要出现在 目录 / Agent / 时间 / 最后一问 / 完整路径 里，或者是会话 id 的开头。不分大小写。"""
        words = self.filter.text().lower().split() if self.filter is not None else []
        hay = f"{meta} {last} {r.cwd}".lower()
        sid = r.session_id.lower()
        return all(w in hay or sid.startswith(w) for w in words)

    def _apply_filter(self):
        D = theme.ListItemDelegate
        for i, r in enumerate(self.records):
            it = self.list.item(i)
            ok = self._matches(r, f"{it.data(D.META) or ''} {it.data(D.CORNER) or ''}", it.data(D.PRIMARY) or "")
            self.list.setRowHidden(i, not ok)
        cur = self.list.currentRow()
        if cur < 0 or self.list.isRowHidden(cur):
            first = next((i for i in range(self.list.count()) if not self.list.isRowHidden(i)), -1)
            self.list.setCurrentRow(first)
        self._sync_ok()

    def loaded(self, n: int, error: str = ""):
        self.done_loading = True
        if self.status is None:
            return
        self.status.setProperty("role", "error" if error else "meta")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        if error:
            self.status.setText(f"读取失败：{error}")
            self.status.setToolTip(error)
        elif not self.records:
            self.status.setText("没有找到 Claude Code / Codex 对话")
        else:
            self.status.setText("")             # 读完了：数量一眼就能从列表看出来，不再写字
            self._apply_filter()

    def _sync_ok(self):
        self._sync_modes()
        need = self.list is not None
        self.ok_btn.setEnabled(bool(self.edit.toPlainText().strip()) and (not need or self.record() is not None))

    def record(self):
        if not self.records or self.list is None:
            return None
        i = self.list.currentRow()
        if i < 0 or i >= len(self.records) or self.list.isRowHidden(i):
            return None                                   # 筛掉了：不能问一段看不见的对话
        return self.records[i]

    def _sync_modes(self):
        """Codex 只有一种（原生分叉 exec fork --ephemeral），选项只对 Claude 显示。"""
        r = self.record()
        kind = r.provider if r is not None else self.provider
        self.mode_box.setVisible(kind == "claude")

    def result_value(self):
        return self.edit.toPlainText().strip(), (self.mode_box.currentData() or "btw")


class Preview(QGraphicsObject):
    """悬停预览：圆点和提示词条显示节点内容，过宽的公式显示原图。
    不随缩放变大变小（ItemIgnoresTransformations）：缩到很小看全局时也读得清；不接鼠标，不挡操作。"""
    W = 360

    def __init__(self, canvas):
        super().__init__()
        self.c = canvas
        self.node = None
        self._formula = None
        self._w = self.W
        self._h = 80.0
        self._qp = _Para()                  # 提示词：最上面，第一行给右上角的时间 / 状态让位
        self._meta = (None, "", MUTED)
        self._a = QTextDocument()
        self._img = None
        self._rev = 0
        self.setFlag(QGraphicsItem.ItemIgnoresTransformations, True)
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setAcceptHoverEvents(False)
        self.setZValue(1000)
        self.hide()

    def show_for(self, it: "NodeItem"):
        n = it.node
        self.prepareGeometryChange()
        self.node = n
        self._formula = None
        self._w = self.W
        inner = self.W - 2 * PAD
        self._meta = it._corner()
        self._qp = _Para()
        self._qp.set((preview_text(n.prompt) or "（只有图）")[:600], _font(13, True), inner,
                     inner - _corner_width(self._meta) - CORNER_GAP)
        self._a.setDefaultFont(_font(12))
        ans = preview_text(n.answer)[:700] if n.answer else ""
        if it.running():                     # 进行中：最新进展
            steps = [tuple(s) for s in it.live().get("steps") or ()][-6:]
            ans = "\n".join([it.live_header()] + ["".join(_step_parts(k, t)[:2]) for k, t in steps])
        self._a.setPlainText(ans)
        self._a.setTextWidth(inner)
        self._img = None
        if n.attachments:
            pm = self.c.pixmap(n.attachments[0].capture_id)
            if pm is not None and not pm.isNull():
                self._img = pm
        qh = self._qp.height(4)
        ih = min(130.0, self._img.height() * inner / max(1, self._img.width())) if self._img else 0.0
        ah = min(self._a.size().height(), 9 * 17 + 4) if ans else 0.0
        self._qh, self._ih, self._ah = qh, ih, ah
        self._h = PAD + qh + (8 + ih if ih else 0) + (8 + ah if ah else 0) + PAD
        # 放在节点右下（视口坐标里摆，放不下就翻到左边 / 上边）
        v = self.c.view
        r = it.sceneBoundingRect()
        tl = v.mapFromScene(r.topRight())
        br = v.mapFromScene(r.bottomLeft())
        vw, vh = v.viewport().width(), v.viewport().height()
        x = tl.x() + 10 if tl.x() + 10 + self.W < vw - 8 else br.x() - 10 - self.W
        y = max(8, min(tl.y(), vh - 8 - self._h))
        self._show_at(x, y, QPointF(0 if x >= tl.x() else self.W, 0))

    def show_formula(self, it, pos):
        image, w, h = it._answer_doc._sdd_wide_formulas[pos]
        v = self.c.view
        vw, vh = v.viewport().width(), v.viewport().height()
        scale = min(1.35, (vw - 2 * PAD - 24) / w, (vh * 0.45 - 2 * PAD) / h)
        ar = it.answer_rect()
        shown = ar.width() * v.transform().m11()
        if scale * w <= shown * 1.08:
            return
        self.prepareGeometryChange()
        self.node = it.node
        self._formula = image
        self._w, self._h = w * scale + 2 * PAD, h * scale + 2 * PAD
        center = QPointF(ar.center().x(), ar.top() + it._line_y(pos) - it._answer_margin() - it.scroll)
        anchor = v.mapFromScene(it.mapToScene(center))
        gap = max(20, h * shown / w / 2 + 10)
        below = anchor.y() + gap + self._h < vh - 8
        y = anchor.y() + gap if below else anchor.y() - gap - self._h
        self._show_at(anchor.x() - self._w / 2, y, QPointF(self._w / 2, 0 if below else self._h))

    def _show_at(self, x, y, origin):
        v = self.c.view
        x = max(8, min(x, v.viewport().width() - self._w - 8))
        y = max(8, min(y, v.viewport().height() - self._h - 8))
        self.setPos(v.mapToScene(round(x), round(y)))
        self._rev += 1
        was = self.isVisible()
        self.show()
        self.update()
        comp = getattr(v, "comp", None)
        if comp is not None:
            v.viewport().update()
        if not was and motion.enabled():
            # 像 macOS 的弹出框：从靠节点的那个角轻轻放大、淡入
            self.setTransformOriginPoint(origin)
            self.setOpacity(0.0)
            self.setScale(0.94)

            def step(e):
                self.setOpacity(min(1.0, e * 1.3))
                self.setScale(0.94 + 0.06 * e)
                if getattr(v, "comp", None) is not None:
                    v.viewport().update()
            motion.animate(("preview", id(self)), 0.22, step, motion.SMOOTH)

    def hide(self):
        motion.stop(("preview", id(self)))
        self._formula = None
        self.setOpacity(1.0)
        self.setScale(1.0)
        super().hide()
        if getattr(self.c.view, "comp", None) is not None:
            self.c.view.viewport().update()

    def boundingRect(self):
        return QRectF(-10, -6, self._w + 20, self._h + 24)

    def paint(self, p: QPainter, opt, widget=None):
        n = self.node
        if n is None:
            return
        p.setRenderHint(QPainter.Antialiasing)
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        b = QRectF(0, 0, self._w, self._h)
        _surface(p, b, 12, theme.HOVER_EDGE, 1, lift=1.8)
        if self._formula is not None:
            p.drawImage(b.adjusted(PAD, PAD, -PAD, -PAD), self._formula)
            return
        inner = self.W - 2 * PAD
        it = self.c.items.get(n.id)
        self._qp.draw(p, QPointF(PAD, PAD), INK if n.prompt else MUTED, 4)
        _paint_corner(p, self._meta, self.W - PAD, PAD, self._qp.first_line_h())
        y = PAD + self._qh
        if self._ih:
            y += 8
            r = QRectF(PAD, y, inner, self._ih)
            path = QPainterPath()
            path.addRoundedRect(r, 6, 6)
            p.save()
            p.setClipPath(path)
            src = QRectF(0, 0, self._img.width(), min(self._img.height(), self._img.width() * self._ih / inner))
            p.drawPixmap(r, self._img, src)
            p.restore()
            y += self._ih
        if self._ah:
            y += 8
            p.save()
            p.translate(PAD, y)
            p.setClipRect(QRectF(0, 0, inner, self._ah))
            self._a.documentLayout().draw(p, it._ctx(MUTED) if it is not None else
                                          QAbstractTextDocumentLayout.PaintContext())
            p.restore()


class Scene(QGraphicsScene):
    GRID_STEP = 40

    def __init__(self, canvas):
        super().__init__()
        self.c = canvas
        self.setSceneRect(-1e6, -1e6, 2e6, 2e6)
        self._tile_key = None
        self._tile = None
        self._zoom_grid = None
        self._zoom_edges = None
        self._zoom_nodes = None
        self._zoom_hot = None      # GPU 视口：热连线（刚动过的）在背景里合并画，静止的才用缓存项

    TILE_MAX = 1024         # 贴图边长上限（设备像素）；512 时有的格距找不到够准的格数（整屏误差 1.3px）

    @staticmethod
    @lru_cache(maxsize=64)
    def tile_cells(s: float, limit: int = TILE_MAX):
        """一块贴图放几格：格距 s（设备像素，通常不是整数）。选 N 让 N·s 最接近整数 T，贴图边长 T、格距 T/N。
        这样贴图可以按整数像素平铺（不做缩放取样），铺满 4K 屏累积的误差也不到一个像素。返回 (N, T)。"""
        best = None
        for n in range(1, 33):
            if n > 1 and n * s > limit:
                break
            t = max(1, int(round(n * s)))
            err = abs(t - n * s) / n * (3840 / max(s, 1e-6))     # 整屏（约 3840 像素）铺下来的累积误差
            if best is None or err < best[0] - 1e-9:
                best = (err, n, t)
            if err < 0.25:
                break
        return best[1], best[2]

    def _grid_tile(self, s: float, dpr: float, bg: QColor):
        """底色 + 网格点烤进一块设备像素贴图。返回 (贴图, 格距 T/N)。"""
        n, t = self.tile_cells(s)
        key = (n, t, bg.rgba(), theme.GRID.rgba(), round(dpr, 3))
        if key != self._tile_key:
            pm = QPixmap(t, t)
            pm.fill(bg)
            q = QPainter(pm)
            q.setRenderHint(QPainter.Antialiasing)
            q.setPen(Qt.NoPen)
            q.setBrush(theme.GRID)
            c = t / n
            for i in range(n):
                for j in range(n):
                    q.drawEllipse(QPointF((i + 0.5) * c, (j + 0.5) * c), dpr, dpr)   # 直径 2 个逻辑像素
            q.end()
            self._tile_key, self._tile = key, pm
        return self._tile, t / n

    def drawBackground(self, p: QPainter, rect: QRectF):
        bg = QColor(theme.SCRIM)
        bg.setAlpha(int(255 * self.c.settings.canvas_opacity))
        z = self.c.view.transform().m11()
        p.save()
        # Source：直接写入、不做混合（底下本来就是清空的透明像素，结果一样，4K 下省一遍混合）
        p.setCompositionMode(QPainter.CompositionMode_Source)
        if z > 0.35:
            self._fill_grid(p, rect, z, bg)
        else:
            p.fillRect(rect, bg)
        p.restore()
        # 连线：GPU 视口上每条一个 EdgeItem（自己的缓存图，见 CanvasOverlay.sync_edges）；
        # 软件视口上那些项隐藏，在这里一遍画完（0.7.0 的做法）——Windows 内屏 DPR 1.5 实测：连线当场景项时平移每帧绘制 21ms，
        # 隐藏连线 4ms，0.7.0 在背景里画连线 4.3ms。路径和笔还是 sync_edges 算好存在项上的，这里只是画。
        if (self.c.view._zooming_cache or not self.c.view.gpu) and self.c.edges:
            # 同色同笔形合并成几条路径再画：软件视口每帧不用逐条换画笔、逐条算相交
            self._draw_zoom_edges(p, rect)
        elif self.c._hot_edges:
            # 动过 / 刚换色的连线仍很热：不逐个走场景项的 paint()，在背景里按笔形合并一次画完
            self._draw_hot_edges(p, rect)

    def _draw_hot_edges(self, painter, rect):
        if self._zoom_hot is None:
            groups = {}
            for nid in self.c._hot_edges:
                edge = self.c.edges.get(nid)
                if edge is None:
                    continue
                style = edge.key[-4:]
                if style not in groups:
                    groups[style] = edge.pen, QPainterPath()
                groups[style][1].addPath(edge.path)
            self._zoom_hot = list(groups.values())
        painter.save()
        painter.setBrush(Qt.NoBrush)
        painter.setRenderHint(QPainter.Antialiasing)
        for pen, path in self._zoom_hot:
            painter.setPen(pen)
            painter.drawPath(path)
        painter.restore()

    def _draw_zoom_edges(self, painter, rect):
        """同色、同笔形的连线合并绘制。只有缩放超出已覆盖区域或连线变化时才重新收集。"""
        if self._zoom_edges is None or not self._zoom_edges[0].contains(rect):
            dx, dy = rect.width() / 2, rect.height() / 2
            coverage = rect.adjusted(-dx, -dy, dx, dy)
            groups = {}
            for edge in self.c.edges.values():
                if not coverage.intersects(edge._br):
                    continue
                style = edge.key[-4:]       # 活动路径、会话、分叉、颜色
                if style not in groups:
                    groups[style] = edge.pen, QPainterPath()
                groups[style][1].addPath(edge.path)
            self._zoom_edges = coverage, list(groups.values())
        painter.save()
        painter.setBrush(Qt.NoBrush)
        painter.setRenderHint(QPainter.Antialiasing)
        for pen, path in self._zoom_edges[1]:
            painter.setPen(pen)
            painter.drawPath(path)
        painter.restore()

    def _fill_grid(self, p: QPainter, rect: QRectF, z: float, bg: QColor):
        """在设备像素坐标里铺贴图：画笔只有整数平移、没有缩放，Qt 走直接拷贝的快路径。
        （以前贴图按场景坐标铺：DPR 2 下带缩放变换，逐像素变换取样，Windows 4K 每帧 5～8ms。）"""
        from PySide6.QtGui import QBrush, QPaintEngine
        dev = p.device()
        dpr = dev.devicePixelRatioF() if dev is not None else 1.0
        world = p.worldTransform()
        # 软件引擎缩放纹理会对整屏做双线性采样。重建小块网格再整数平铺更省，
        # 也让最后一帧与静止后的网格完全一致。按实际画笔区分，兼顾截图。
        if self.c.view._zooming_cache and p.paintEngine().type() != QPaintEngine.Type.Raster:
            # A continuously changing zoom would rebuild and upload a different grid texture each frame.
            # Repeat one cell at the current scene scale; return to pixel-aligned dots when zoom settles.
            key = (bg.rgba(), theme.GRID.rgba(), round(dpr * z, 1))
            if self._zoom_grid is None or self._zoom_grid[0] != key:
                side = 128
                pm = QPixmap(side, side)
                pm.fill(bg)
                with QPainter(pm) as painter:
                    painter.setRenderHint(QPainter.Antialiasing)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(theme.GRID)
                    r = side / (self.GRID_STEP * max(0.1, key[2]) / dpr)
                    painter.drawEllipse(QPointF(side/2, side/2), r, r)
                self._zoom_grid = (key, pm)
            pm = self._zoom_grid[1]
            brush = QBrush(pm)
            transform = QTransform.fromTranslate(-self.GRID_STEP/2, -self.GRID_STEP/2)
            transform.scale(self.GRID_STEP / pm.width(), self.GRID_STEP / pm.height())
            brush.setTransform(transform)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.fillRect(rect, brush)
            return
        tile, c = self._grid_tile(self.GRID_STEP * z * dpr, dpr, bg)
        t = tile.width()
        o = world.map(QPointF(0, 0)) * dpr                 # 场景原点在设备上的位置；网格点在 GRID_STEP 的整数倍上
        ox = int(round((o.x() - 0.5 * c) % t))
        oy = int(round((o.y() - 0.5 * c) % t))
        dr = world.mapRect(rect)
        dr = QRectF(math.floor(dr.left() * dpr), math.floor(dr.top() * dpr),
                    math.ceil(dr.width() * dpr) + 2, math.ceil(dr.height() * dpr) + 2)
        br = QBrush(tile)
        br.setTransform(QTransform.fromTranslate(ox, oy))
        p.setWorldTransform(self._device_xform(dpr))
        p.setRenderHint(QPainter.SmoothPixmapTransform, False)
        p.fillRect(dr, br)

    _device_xform = staticmethod(_device_xform)


class EdgeItem(QGraphicsItem):
    """父 → 子的一条连线（v0.8.0）。以前所有连线每帧在背景里重算重画（51 个节点约 2ms，GPU 上每条曲线还要 CPU 三角化）；
    现在每条一个场景项、按设备像素缓存：平移时只是贴图，拖一个节点只重画和它相连的几条。
    不参与点击 / 悬停（shape 为空）：itemAt 照旧只看到节点。
    0.9 起同一份几何（start + segs）也交给 GPU 合成器在着色器里细分。"""

    def __init__(self):
        super().__init__()
        self.key = None
        self.hot_until = 0.0
        self.path = QPainterPath()
        self.pen = QPen()
        self.start = None
        self.segs = None
        self._br = QRectF()
        self.setZValue(0)
        self.setAcceptedMouseButtons(Qt.NoButton)
        self.setAcceptHoverEvents(False)
        self.setCacheMode(QGraphicsItem.DeviceCoordinateCache)

    HOT_S = 0.25              # 刚变过的连线先直接画（拖节点时每帧都在变，每帧重做缓存图反而更贵），静止这么久后再缓存

    def set_edge(self, key, path: QPainterPath, pen: QPen, zooming: bool = False, start=None, segs=None):
        if key == self.key:
            return
        if self.key is not None:
            self.hot_until = time.perf_counter() + self.HOT_S
            if self.cacheMode() != QGraphicsItem.NoCache:
                self.setCacheMode(QGraphicsItem.NoCache)
        self.prepareGeometryChange()
        self.key, self.path, self.pen = key, path, pen
        self.start, self.segs = start, segs
        w = pen.widthF() / 2 + 2
        self._br = path.boundingRect().adjusted(-w, -w, w, w)
        self.update()

    def boundingRect(self):
        return self._br

    def shape(self):
        return QPainterPath()

    def paint(self, p: QPainter, opt, widget=None):
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(self.pen)
        p.setBrush(Qt.NoBrush)
        p.drawPath(self.path)


def edge_segments(a: QPointF, ar: QRectF, b: QPointF, br: QRectF):
    """edge_path 的几何版本：(起点 (x, y), [("L", p) / ("Q", c, p) / ("C", c1, c2, p), ...])。
    GPU 合成器按同样的控制点在着色器里细分（compositor.cubic_segments）。"""
    x0, y0 = a.x(), a.y()
    segs = []
    R = 9.0
    dx, dy = b.x() - x0, b.y() - y0
    if abs(dy) < 6 and dx > 0:
        return (x0, y0), [("L", (b.x(), b.y()))]
    if dy > 20 and b.y() > ar.top() + 20:
        if -2 <= dx <= 180:
            segs.append(("L", (x0, b.y() - R)))
            segs.append(("Q", (x0, b.y()), (x0 + min(R, max(dx, 0.1)), b.y())))
            segs.append(("L", (b.x(), b.y())))
            return (x0, y0), segs
        if dx < -2:
            gy = br.top() - 18
            lx = min(b.x() - 16, br.left() - 10)
            if gy > y0 + R:
                segs.append(("L", (x0, gy - R)))
                segs.append(("Q", (x0, gy), (x0 - R, gy)))
                segs.append(("L", (lx + R, gy)))
                segs.append(("Q", (lx, gy), (lx, gy + R)))
                segs.append(("L", (lx, b.y() - R)))
                segs.append(("Q", (lx, b.y()), (lx + R, b.y())))
                segs.append(("L", (b.x(), b.y())))
                return (x0, y0), segs
    if abs(dx) >= abs(dy):
        c1, c2 = a + QPointF(dx / 2, 0), b - QPointF(dx / 2, 0)
    else:
        c1, c2 = a + QPointF(0, dy / 2), b - QPointF(0, dy / 2)
    return (x0, y0), [("C", (c1.x(), c1.y()), (c2.x(), c2.y()), (b.x(), b.y()))]


def edge_path_from(start, segs) -> QPainterPath:
    path = QPainterPath(QPointF(start[0], start[1]))
    for seg in segs:
        kind = seg[0]
        if kind == "L":
            path.lineTo(QPointF(*seg[1]))
        elif kind == "Q":
            path.quadTo(QPointF(*seg[1]), QPointF(*seg[2]))
        else:
            path.cubicTo(QPointF(*seg[1]), QPointF(*seg[2]), QPointF(*seg[3]))
    return path


def edge_path(a: QPointF, ar: QRectF, b: QPointF, br: QRectF) -> QPainterPath:
    """父挂点 a（父节点矩形 ar）→ 子挂点 b（子节点矩形 br）的连线。按两者的相对位置自适应：
    - 同一行（b 在右边、几乎同高）：水平直线；
    - 挂件（b 在下方、往右缩进不远）：从 a 竖直往下、圆角拐向右到 b —— 大纲式；
    - 换行（b 在下方、但在左边）：从 a 往下到 b 那一行上方的空白，沿空白往左，再从 b 的左外侧下到 b；
    - 其他（用户自己拖到别处）：三次曲线，切线沿位移较大的方向。"""
    start, segs = edge_segments(a, ar, b, br)
    return edge_path_from(start, segs)


def travel_speed(d: float) -> float:
    """游览速度（视口像素/秒）：箭头越长越快。死区 10px 内不动；之后先线性、再加一点二次项，最快 6000。"""
    d = max(0.0, d - View.TRAVEL_DEAD)
    return min(View.TRAVEL_MAX, 4.0 * d + 0.012 * d * d)


def gpu_wanted() -> bool:
    """画布视口用 GPU（OpenGL）画。默认只在 Windows 上开：
    逐像素半透明的软件窗口每帧要把整张 4K 位图交给 UpdateLayeredWindow 由 CPU 合成，同一台机器上空窗口也只有 91 次/秒；
    GPU 窗口由 DWM 直接合成，卡片缓存图变成显存里的纹理，平移 / 缩放每帧只是贴纹理。
    SDD_GPU=0 强制关（退回 0.7.1 的软件路线），SDD_GPU=1 在其他平台上也打开（Linux 上用来测正确性）。"""
    env = os.environ.get("SDD_GPU")
    if env == "0":
        return False
    if env == "1":
        return True
    import sys
    return sys.platform == "win32" and QApplication.platformName() == "windows"


_GL_RENDERER = None


def gl_renderer() -> str:
    """本进程的 OpenGL 用哪块显卡（GL_RENDERER）。用一个离屏上下文问一次，不碰画布窗口。拿不到返回空串。"""
    global _GL_RENDERER
    if _GL_RENDERER is None:
        _GL_RENDERER = ""
        try:
            from PySide6.QtGui import QOffscreenSurface, QOpenGLContext
            ctx = QOpenGLContext()
            if ctx.create():
                surf = QOffscreenSurface()
                surf.setFormat(ctx.format())
                surf.create()
                if ctx.makeCurrent(surf):
                    _GL_RENDERER = str(ctx.functions().glGetString(0x1F01) or "")
                    ctx.doneCurrent()
                surf.destroy()
        except Exception:
            _GL_RENDERER = ""
    return _GL_RENDERER


def same_gpu(adapter: str, renderer: str) -> bool:
    """显示器所在显卡（EnumDisplayDevices 的 DeviceString）和 GL 渲染器是不是同一块。任一不知道时当作是。
    "NVIDIA GeForce RTX 5070 Ti Laptop GPU" ⊂ "NVIDIA GeForce RTX 5070 Ti Laptop GPU/PCIe/SSE2"。"""
    a, r = adapter.strip().lower(), renderer.strip().lower()
    if not a or not r:
        return True
    return a in r or r.split("/")[0].strip() in a


def screen_gpu_ok(scr) -> bool:
    """这块屏用 GPU 视口划不划算。笔记本（混合显卡）上内屏常接在核显上，独显画的每一帧都要跨显卡拷过去：
    Windows 实测内屏 2560×1600 240Hz 上 GPU 视口平移只有 28 帧/秒，同一块屏软件视口 65。
    所以只有屏幕由 GL 所在那块显卡输出时才用 GPU；SDD_GPU=1 强制所有屏都用。"""
    if os.environ.get("SDD_GPU") == "1":
        return True
    if scr is None:
        return True
    from .winhooks import screen_adapter
    g = scr.geometry()
    dpr = scr.devicePixelRatio()
    # Windows 上 Qt 的屏幕原点不缩放、尺寸按 DPR 缩放（见 winhooks.physical_to_logical）
    adapter = screen_adapter(int(g.x() + g.width() * dpr / 2), int(g.y() + g.height() * dpr / 2))
    return same_gpu(adapter, gl_renderer() if adapter else "")


def _make_gpu_viewport():
    """返回 QOpenGLWidget 视口；拿不到（缺模块）时返回 None。上下文建不起来的情况在 View._check_gpu 里退回。"""
    try:
        from PySide6.QtGui import QSurfaceFormat
        from PySide6.QtOpenGLWidgets import QOpenGLWidget
    except Exception:
        return None
    # Qt 按贴图的 cacheKey 把卡片缓存图留在显存里；默认上限不够 4K 下几十张卡片时会每帧重新上传
    os.environ.setdefault("QT_OPENGL_TEXTURE_CACHE_SIZE", str(1024 * 1024))     # KB
    w = QOpenGLWidget()
    fmt = QSurfaceFormat.defaultFormat()
    fmt.setAlphaBufferSize(8)
    fmt.setSamples(4)           # 连线、游览箭头直接画在 GPU 上：多重采样抗锯齿（卡片是 CPU 画好的缓存图，不受影响）
    w.setFormat(fmt)
    w.setUpdateBehavior(QOpenGLWidget.NoPartialUpdate)
    return w


class View(QGraphicsView):
    TRAVEL_DEAD = 10.0        # 死区：手抖不动
    TRAVEL_START = 6.0        # 右键按下后移动超过这么多才算"游览"（否则松开 = 菜单）
    TRAVEL_MAX = 6000.0

    def __init__(self, scene, canvas):
        super().__init__(scene)
        self.c = canvas
        self.gpu = False
        self.item_drag = False         # 正在拖节点（移动 / 一起移动 / 改大小）
        self.fade = 1.0                # GPU 视口：整帧的不透明度（画布淡入淡出，见 CanvasOverlay._set_opacity）
        self.gpu_slow = set()          # 实测 GPU 视口跑不动的屏（见 _gpu_gesture_end）
        self._swaps = []               # GPU 平移：每次"挪一下 → 交换完"花的秒数
        self._last_swap = 0.0          # GPU：上一次交换的时刻（见 _keep_warm）
        self._pan_cache = None
        self._panned = False
        self.comp = None               # 0.9 GPU 合成器（QRhiWidget 视口），非合成器视口为 None
        self.comp_widget = None
        self.comp_adapter = None
        self.comp_adapter_desc = ""
        if gpu_wanted():
            self._use_gpu()            # 最好在窗口第一次显示前：之后再换，Qt 会重建整个原生窗口
        self.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform | QPainter.TextAntialiasing)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 性能（v0.7.0）：只重画变了的那块（悬停、转圈不再重画整个 4K 视口）。
        # 背景不缓存：试过 CacheBackground，4K 下平移时 QPixmap::scroll 每个方向要搬 33 MB，比直接重画（一次贴图填充）还慢。
        # GPU 视口不支持局部重画（每帧整个帧缓冲重来），按 Qt 文档用整视口更新；整屏贴纹理在 GPU 上很便宜
        self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate if self.gpu
                                   else QGraphicsView.SmartViewportUpdate)
        self.setOptimizationFlag(QGraphicsView.DontAdjustForAntialiasing, True)   # 包围盒已经留了投影的余量
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self._pan_rem = QPointF()      # pan_by 攒下的不足一个设备像素的位移
        self._zoom_target = None       # 平滑缩放：目标缩放（对数空间里追）
        self._zoom_anchor = QPointF()
        self._zoom_velocity = 0.0      # 对数倍率 / 秒，滚轮追加目标时保留速度
        self._fling = QPointF()        # 松手后的惯性速度（视口像素 / 秒）
        self._pan_samples = []         # 拖动时最近的 (时刻, 位置)，松手时估算速度
        self._zooming_cache = False
        self._zoom_snap_scale = 1.0
        self._scroll_node = None
        self._scroll_strip = None
        self._scroll_idle = QTimer(self, singleShot=True, interval=100, timeout=self._finish_scroll)
        self._zoom_idle = QTimer(self, singleShot=True, interval=140, timeout=self._end_zoom_cache)
        self._zoom_raw = 0.0           # 橡皮筋：滚轮"推到"的位置（对数，可以越过极限）；显示的是压缩后的
        self._zoom_release = QTimer(self, singleShot=True, interval=self.RUBBER_WAIT, timeout=self._rubber_back)
        self.setStyleSheet("background: transparent; border: none;")
        self.viewport().setAutoFillBackground(False)
        self.setMouseTracking(True)
        self.setContextMenuPolicy(Qt.DefaultContextMenu)
        self._pan = None
        self._pan_acc = QPointF()      # GPU：攒着、下一帧再挪的拖动位移
        self._pan_busy = 0.0           # 这一帧已经挪过的时刻（交换后清零）
        self.band = None               # Ctrl+拖选：(起点, 当前点)，视口坐标
        self.travel = None             # {"origin": QPointF, "cur": QPointF, "active": bool, "item": NodeItem|None}
        self._travel_key = ("travel", id(self))     # 游览按屏幕刷新率走（以前固定 16ms ≈ 60Hz）

    def check_gpu(self):
        """第一次显示之后：GPU 上下文没建起来（驱动太旧、远程桌面……）就退回软件视口，画布照常可用。"""
        if not self.gpu or self.comp is not None:
            return
        vp = self.viewport()
        if not vp.isVisible() or vp.isValid():
            return
        try:
            from . import diag
            diag.log("canvas.gpu_fallback")
        except Exception:
            pass
        self._use_raster()

    def _use_gpu(self) -> bool:
        if self.comp is not None:
            self.comp.detach()
        self.comp = self.comp_widget = None
        if compositor.wanted():
            vp = None
            try:
                vp = compositor.make_widget(self)
            except Exception as exc:
                try:
                    from . import diag
                    diag.exception("canvas.compositor_create", exc)
                except Exception:
                    pass
            if vp is not None:
                self.setViewport(vp)
                self._pan_cache = None
                self.comp = vp.comp
                self.comp_widget = vp
                self.gpu = True
                self.fade = 1.0
                vp.frameSubmitted.connect(motion.ticker().on_swap)    # 动画跟着显示器的节拍走
                vp.frameSubmitted.connect(self._pan_swapped)
                try:
                    vp.renderFailed.connect(lambda vp=vp: vp._fail(RuntimeError("QRhi render failed")))
                except Exception:
                    pass
                vp.setAutoFillBackground(False)
                vp.setMouseTracking(True)
                self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate)
                return True
        vp = _make_gpu_viewport()
        if vp is None:
            return False
        from .glpan import PanCache
        self.setViewport(vp)
        self._pan_cache = PanCache(vp)
        self.gpu = True
        self.fade = 1.0
        vp.frameSwapped.connect(motion.ticker().on_swap)    # 动画跟着显示器的节拍走
        vp.frameSwapped.connect(self._pan_swapped)
        vp.setAutoFillBackground(False)
        vp.setMouseTracking(True)
        self.setViewportUpdateMode(QGraphicsView.FullViewportUpdate)
        return True

    def _use_raster(self):
        if self._pan_cache is not None:
            self._pan_cache.release()
            self._pan_cache = None
        if self.comp is not None:
            self.comp.detach()
        self.comp = self.comp_widget = None
        self.comp_adapter = None
        self.comp_adapter_desc = ""
        self.gpu = False
        self.fade = 1.0
        sw = QWidget()
        self.setViewport(sw)
        self.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        sw.setAutoFillBackground(False)
        sw.setMouseTracking(True)
        sw.update()

    def rebuild_gpu(self) -> bool:
        """重建 GPU 视口（换屏 → 换输出显卡）。旧视口由 setViewport 销毁，QRhi 一并释放。"""
        if self._pan_cache is not None:
            self._pan_cache.release()
            self._pan_cache = None
        if not self._use_gpu():
            return False
        for e in getattr(self.c, "edges", {}).values():
            e.setVisible(self.gpu and not self._zooming_cache)
        return True

    def compositor_failed(self):
        """合成器建不起来 / 渲染抛异常：记下这块屏，这次改用软件视口（0.7 路线），画布照常可用。"""
        if self.comp is None:
            return
        scr = self.window().screen() if self.window() is not None else None
        key = scr.name() if scr is not None else ""
        self.gpu_slow.add(key)
        try:
            from . import diag
            diag.log("canvas.compositor_failed", screen=key, reason=getattr(self.comp, "fail_reason", ""))
        except Exception:
            pass
        QTimer.singleShot(0, self.c._screen_moved)

    def set_gpu(self, on: bool) -> bool:
        """换视口（GPU ↔ 软件）。返回换了没有。顶层窗口要另外重建原生窗口才会真正回到软件合成，见 CanvasOverlay._pick_renderer。"""
        if on == self.gpu:
            return False
        if on:
            if not self._use_gpu():
                return False
        else:
            self._use_raster()
        for e in getattr(self.c, "edges", {}).values():
            e.setVisible(self.gpu and not self._zooming_cache)
        return True

    def gpu_gesture_end(self):
        """平移结束：这块屏上 GPU 视口"挪一下 → 交换完"的中位时间超过 max(25ms, 2.5 个刷新周期)，就记下，
        下次打开画布在这块屏上改用软件视口（量的是每帧花的时间，不是帧间隔：慢慢拖时输入本来就稀）。"""
        s, self._swaps = self._swaps, []
        if not self.gpu or len(s) < 20:
            return
        s.sort()
        med = s[len(s) // 2]
        scr = self.window().screen()
        hz = scr.refreshRate() if scr is not None else 0.0
        if med > max(0.025, 2.5 / (hz if hz >= 24 else 60.0)):
            key = scr.name() if scr is not None else ""
            if key not in self.gpu_slow:
                self.gpu_slow.add(key)
                try:
                    from . import diag
                    diag.log("canvas.gpu_slow", screen=key, median_ms=round(med * 1000, 1), frames=len(s))
                except Exception:
                    pass
                QTimer.singleShot(0, self.c._screen_moved)     # 马上换成软件视口（重建一次窗口），不用等下次打开

    def gpu_info(self) -> str:
        """诊断用：GPU 视口的渲染器名字（软件视口返回空）。"""
        if self.comp is not None:
            if self.comp.rhi is None:
                return "compositor (initializing)"
            return f"compositor / {self.comp_adapter_desc or self.comp_adapter or 'default adapter'}"
        vp = self.viewport()
        if not self.gpu or not vp.isValid():
            return ""
        try:
            vp.makeCurrent()
            from PySide6.QtGui import QOpenGLContext
            f = QOpenGLContext.currentContext().functions()
            GL_RENDERER, GL_VERSION = 0x1F01, 0x1F02
            out = f"{f.glGetString(GL_RENDERER)} / {f.glGetString(GL_VERSION)} / samples {vp.format().samples()}"
            vp.doneCurrent()
            return out
        except Exception as exc:
            return f"? ({exc})"

    ZOOM_MIN, ZOOM_MAX = 0.08, 2.5

    @staticmethod
    def pan_grain(dpr: float) -> int:
        """平移的最小单位（逻辑像素）：既是整数逻辑像素、又是整数设备像素。DPR 1 / 2 → 1，1.5 → 2，1.25 → 4。"""
        for k in range(1, 9):
            if abs(k * dpr - round(k * dpr)) < 1e-6:
                return k
        return 1

    def pan_by(self, dx: float, dy: float) -> bool:
        """内容跟着移动 (dx, dy) 视口像素（拖动、游览、惯性滑行、镜头过渡共用）。
        每次只挪整数个 pan_grain，零头攒到下一次（慢速时不丢步）。原因：视图内部按整数逻辑像素滚动，
        节点的设备坐标缓存遇到不足一个设备像素的位移会整张重画——实测 DPR 2 下游览每秒十几次重画所有展开卡片和圆点；
        整格位移时直接贴图。0.9 合成器自己按小数相机参数画，不需要整格对齐，按原样的亚像素位移更顺滑。"""
        if self.comp is not None:
            if not dx and not dy:
                return False
            z = self.transform().m11()
            self.translate(dx / z, dy / z)
            self._panned = True
            self.viewport().update()
            return True
        g = self.pan_grain(self.devicePixelRatioF() or 1.0)
        r = self._pan_rem + QPointF(dx, dy)
        ix, iy = round(r.x() / g) * g, round(r.y() / g) * g
        self._pan_rem = QPointF(r.x() - ix, r.y() - iy)
        if not (ix or iy):
            return False
        z = self.transform().m11()
        self.translate(ix / z, iy / z)
        self._panned = True
        return True

    def zoom_at(self, factor, view_pos):
        self.c.drop_preview(None)            # 预览按视口摆的：缩放 / 平移时先收起
        z = self.transform().m11()
        k = math.exp(self.ZOOM_OVER * 1.01)          # 橡皮筋：允许暂时越过上下限一点（停手后弹回）
        factor = max(self.ZOOM_MIN / k / z, min(self.ZOOM_MAX * k / z, factor))
        if abs(factor - 1.0) < 1e-9:
            return
        before = self.mapToScene(view_pos)
        self.scale(factor, factor)
        after = self.mapToScene(view_pos)
        d = after - before
        self.translate(d.x(), d.y())
        self.c.reposition_overlays()
        if self.comp is not None:
            self.viewport().update()

    def navigating(self) -> bool:
        """视图正在动：拖动平移、游览、惯性滑行、平滑缩放、镜头过渡。这期间不响应悬停。"""
        t = motion.ticker()
        return (self._pan is not None or bool(self.travel and self.travel["active"])
                or self._zoom_target is not None or t.has(("fling", id(self))) or t.has(("glide", id(self))))

    def bg_dirty(self, moved=None):
        """局部移动由场景更新节点，软件视口另外擦除旧连线、画上新连线。"""
        if self.c._layout_moves is not None:
            if moved is None:
                self.c._edges_dirty = True
            else:
                self.c._layout_moves.update(moved)
            return
        # 立刻重算（约 0.5ms），不要等到 paintEvent 里：画的过程中改连线会让 Qt 再排一帧——
        # 实测 Windows 拖节点时每次移动画两帧，帧率 164 看着很高，内容其实只有 90 次/秒
        if hasattr(self.c, "edges"):
            if self.c._edges_dirty:
                moved = None
            damage = self.c.sync_edges(moved)
            if damage is not None:
                transform = self.viewportTransform()
                vp = self.viewport()
                for rect in damage:
                    # 连线的包围盒已含笔宽。再留设备抗锯齿余量，尤其是缩远时。
                    area = transform.mapRect(rect).toAlignedRect().adjusted(-2, -2, 2, 2)
                    if vp.rect().intersects(area):
                        vp.update(area)
                return
        self.viewport().update()

    def _finish_scroll(self):
        self._scroll_strip = None
        item = self.c.items.get(self._scroll_node)
        self._scroll_node = None
        if item and item.split:
            item.update(item.answer_rect().adjusted(-2, 0, 2, 0))

    def wheelEvent(self, e):
        it = None if e.modifiers() & Qt.ControlModifier else self.itemAt(e.position().toPoint())
        if isinstance(it, NodeItem):
            pos = it.mapFromScene(self.mapToScene(e.position().toPoint()))
            prompt = bool(it.split and it._prompt_limit and it._prompt_rect.contains(pos))
            if prompt or it.can_scroll():
                pixels = e.pixelDelta().y()
                it.scroll_by(pixels / self.transform().m11() if pixels else e.angleDelta().y() / 2,
                             prompt, direct=bool(pixels))
                return
        self.stop_fling()
        self.stop_glide()
        f = 1.0015 ** e.angleDelta().y()
        if not motion.enabled():
            self.zoom_at(f, e.position().toPoint())
            return
        # 平滑缩放：滚轮只改目标，画面按刷新率追上去（像 macOS 地图）；连着滚几格，目标累积。
        # 到了上下限不硬停：越往外越难推（橡皮筋），停手 RUBBER_WAIT 后弹回极限——和 iOS / 地图缩放到头一样
        z = self.transform().m11()
        if self._zoom_target is None:
            self._zoom_raw = math.log(z)
        lo, hi = math.log(self.ZOOM_MIN), math.log(self.ZOOM_MAX)
        self._zoom_raw = max(lo - 4 * self.ZOOM_OVER, min(hi + 4 * self.ZOOM_OVER, self._zoom_raw + math.log(f)))
        self._zoom_target = math.exp(self.rubber_zoom(self._zoom_raw, lo, hi, self.ZOOM_OVER))
        if self._zoom_raw < lo or self._zoom_raw > hi:
            self._zoom_release.start()
        self._zoom_anchor = QPointF(e.position())
        self.c.drop_preview(None)
        self._begin_zoom_cache()
        motion.ticker().add(("zoom", id(self)), self._zoom_tick)

    ZOOM_OVER = 0.2            # 橡皮筋最多越过多少（对数空间，≈ ×1.22）
    RUBBER_WAIT = 110          # 滚轮停下多久后弹回（毫秒）

    @staticmethod
    def rubber_zoom(raw: float, lo: float, hi: float, d: float) -> float:
        """UIScrollView 的橡皮筋公式 d·(1 − 1/(x·c/d + 1))：越过极限的部分 x 被压缩，永远到不了 d。"""
        def band(x):
            return d * (1 - 1 / (x * 0.55 / d + 1))
        if raw > hi:
            return hi + band(raw - hi)
        if raw < lo:
            return lo - band(lo - raw)
        return raw

    def _rubber_back(self):
        """停手了：越界的部分弹回极限（仍由 _zoom_tick 追过去，手感和平常缩放一样）。"""
        lo, hi = math.log(self.ZOOM_MIN), math.log(self.ZOOM_MAX)
        lz = math.log(self.transform().m11())
        t = self._zoom_target
        if lo - 1e-6 <= lz <= hi + 1e-6 and (t is None or self.ZOOM_MIN <= t <= self.ZOOM_MAX):
            return
        self._zoom_raw = max(lo, min(hi, lz))
        self._zoom_target = math.exp(self._zoom_raw)
        self._begin_zoom_cache()
        motion.ticker().add(("zoom", id(self)), self._zoom_tick)

    def _zoom_tick(self, _now, dt):
        if self._zoom_target is None:
            return False
        z = self.transform().m11()
        lz, lt = math.log(z), math.log(self._zoom_target)
        # 与正文滚动共用临界阻尼。反向时立即制动，靠近目标时平滑停稳。
        nl, self._zoom_velocity = motion.scroll_step(lz, lt, self._zoom_velocity, dt)
        done = abs(nl - lt) < 0.00025
        if done:
            nl = lt
            self._zoom_velocity = 0.0
        self.zoom_at(math.exp(nl - lz), self._zoom_anchor.toPoint())
        if done:
            self._zoom_target = None
            self._zoom_idle.start()
        return not done

    # ---- 缩放期间：每个节点按"缩放开始时的清晰度"拍一张快照，跟着缩放直接拉伸（每帧不再重排文字）；
    #      停下 140ms 后换回按设备像素缓存，重画一次变清晰。
    #      自己拍快照而不用 Qt 的 ItemCoordinateCache：DPR 2 / 4K 复刻场景每帧 8.6 → 5.5ms。
    def _begin_zoom_cache(self):
        if self._zooming_cache:
            return
        self._zoom_idle.start()
        self._zooming_cache = True
        self._zoom_snap_scale = self.transform().m11() * self.devicePixelRatioF()
        for it in self.c.items.values():
            it._zoom_snap = None                 # 第一次在缩放中画到它时再拍（看不见的不拍）
            it.setCacheMode(QGraphicsItem.NoCache)
        if self.gpu:
            for e in self.c.edges.values():
                e.hide()                          # 缩放期间由背景分组画

    def _end_zoom_cache(self):
        if self._zoom_target is not None or motion.ticker().has(("glide", id(self))):
            self._zoom_idle.start()
            return
        if not self._zooming_cache:
            return
        self._zooming_cache = False
        self.c.scene._zoom_edges = None
        self.c.scene._zoom_nodes = None
        for it in self.c.items.values():
            it._zoom_snap = None
            it._sync_cache()
        for nid, e in self.c.edges.items():
            e.setVisible(self.gpu and nid not in self.c._hot_edges)
            if not e.hot_until:
                e.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
        self.viewport().update()

    # ---- 惯性：拖动画布松手后继续滑一段，按 iOS 的减速（指数衰减）停下
    FLING_TAU = 0.33
    FLING_MIN = 140.0          # 松手时慢于这个速度（像素 / 秒）就不滑

    def _note_pan(self, pos: QPointF):
        now = time.perf_counter()
        self._pan_samples.append((now, QPointF(pos)))
        while self._pan_samples and now - self._pan_samples[0][0] > 0.08:
            self._pan_samples.pop(0)

    def _start_fling(self):
        s, self._pan_samples = self._pan_samples, []
        if not motion.enabled() or len(s) < 2:
            return
        now = time.perf_counter()
        if now - s[-1][0] > 0.05:              # 松手前停住了：不滑
            return
        dt = s[-1][0] - s[0][0]
        if dt <= 0.005:
            return
        v = (s[-1][1] - s[0][1]) / dt
        sp = math.hypot(v.x(), v.y())
        if sp < self.FLING_MIN:
            return
        if sp > 9000:
            v = v * (9000 / sp)
        self._fling = v

        def tick(_now, dt):
            v = self._fling
            if self.pan_by(v.x() * dt, v.y() * dt):
                self.c.reposition_overlays()
            self._fling = v * math.exp(-dt / self.FLING_TAU)
            return math.hypot(self._fling.x(), self._fling.y()) > 14
        motion.ticker().add(("fling", id(self)), tick)

    def stop_fling(self):
        self._fling = QPointF()
        motion.ticker().remove(("fling", id(self)))

    # ---- 镜头过渡：全景、居中、把选中节点摆进视图时，镜头滑过去（缩放在对数空间里插值）而不是瞬移
    GLIDE_S = 0.42

    def glide(self, change):
        """change() 照常把镜头直接摆到终点；这里记下起点和终点，退回起点，再按 SMOOTH 曲线过渡过去。
        动效关闭（测试、减弱动态效果）时等于直接调用 change()。嵌套调用（center_on 里的 _frame_selected）只算一次。"""
        if not motion.enabled() or getattr(self, "_in_glide", False) or not self.isVisible():
            change()
            return
        vc = QPointF(self.viewport().rect().center())
        c0, z0 = self.mapToScene(vc.toPoint()), self.transform().m11()
        self.stop_glide()
        self._in_glide = True
        try:
            change()
        finally:
            self._in_glide = False
        c1, z1 = self.mapToScene(vc.toPoint()), self.transform().m11()
        if (c1 - c0).manhattanLength() * z1 < 1.5 and abs(z1 / z0 - 1) < 1e-3:
            return
        self._set_camera(z0, c0)
        if abs(z1 / z0 - 1) > 1e-3:
            self._begin_zoom_cache()
        lz0, lz1 = math.log(z0), math.log(z1)

        def step(e):
            z = math.exp(motion.lerp(lz0, lz1, e))
            # 中心点按"屏幕上的距离"插值：缩放和平移同时进行时，节点不会先甩出去再回来
            self._set_camera(z, c0 + (c1 - c0) * e)
            self.c.reposition_overlays()
            if e >= 1:
                self._zoom_idle.start()
        motion.animate(("glide", id(self)), self.GLIDE_S, step, motion.SMOOTH)

    def stop_glide(self):
        motion.stop(("glide", id(self)))

    def _set_camera(self, z: float, center: QPointF):
        """缩放 z、视口中心对准场景点 center（小数精度，过渡时不会一像素一像素地抖）。"""
        cur = self.transform().m11()
        if abs(z / cur - 1) > 1e-9:
            self.scale(z / cur, z / cur)
        vc = QPointF(self.viewport().rect().center())
        now = self.mapToScene(vc.toPoint())
        d = (center - now) * z
        self.pan_by(-d.x(), -d.y())

    # ------------------------------------------------------------ 游览（右键拖动）
    def travel_vector(self) -> QPointF:
        t = self.travel
        if not t:
            return QPointF()
        return t["cur"] - t["origin"]

    def travel_velocity(self) -> QPointF:
        """当前速度向量（视口像素/秒），方向 = 箭头方向。"""
        v = self.travel_vector()
        d = math.hypot(v.x(), v.y())
        if not self.travel or not self.travel["active"] or d <= 0:
            return QPointF()
        s = travel_speed(d)
        return QPointF(v.x() / d * s, v.y() / d * s)

    def _travel_tick(self, _now, dt):
        if not self.travel or not self.travel["active"]:
            return False
        # 鼠标只更新目标。箭头和镜头同一拍提交，低速时即使位移还不够一格也要刷新箭头。
        changed = self.travel.pop("changed", False)
        v = self.travel_velocity()
        if not v.isNull():
            self.travel_step(dt, v)
        if changed:
            self.viewport().update()
        return not v.isNull()

    def travel_step(self, dt: float, velocity=None):
        """按当前速度向量移动视图 dt 秒（视图朝箭头方向走 = 场景反向移动）。"""
        v = self.travel_velocity() if velocity is None else velocity
        if not v.isNull() and self.pan_by(-v.x() * dt, -v.y() * dt):
            self.c.reposition_overlays()

    def stop_travel(self):
        was = self.travel is not None and self.travel["active"]
        self.travel = None
        motion.ticker().remove(self._travel_key)
        self.viewport().unsetCursor()
        self.viewport().update()
        self.c._update_hint()
        return was

    def _paint_zoom(self):
        """缩放时快照都在同一平面，按 Qt 的可见顺序一次贴完，省下逐项变换和进出 Python 的开销。"""
        if self.item_drag or self.c.carry is not None or self.c.preview.isVisible():
            return False
        transform = self.viewportTransform()
        visible = transform.inverted()[0].mapRect(QRectF(self.viewport().rect()))
        scene = self.c.scene
        # 只缓存层次和包围盒。节点变动和换层时清除，正文快照由节点自己的 update 作废。
        if scene._zoom_nodes is None or not scene._zoom_nodes[0].contains(visible):
            dx, dy = visible.width() / 4, visible.height() / 4
            area = visible.adjusted(-dx, -dy, dx, dy)
            nodes = []
            for it in scene.items(area, Qt.IntersectsItemBoundingRect, Qt.AscendingOrder):
                if (not isinstance(it, NodeItem) or it._morph or it._lifting or it._lifted or it._hover_anim
                        or it.opacity() != 1 or it.sceneTransform().type() not in (QTransform.TxNone, QTransform.TxTranslate)):
                    return False
                nodes.append((it.sceneBoundingRect(), it))
            scene._zoom_nodes = area, nodes
        # 缩远时后来才进入视口的节点按当前分辨率拍，避免以最初特写的倍率拍整棵树。
        scale = min(self._zoom_snap_scale, transform.m11() * self.devicePixelRatioF() * 1.5)
        with QPainter(self.viewport()) as painter:
            painter.setRenderHints(self.renderHints())
            painter.setWorldTransform(transform)
            scene.drawBackground(painter, visible)
            for box, it in scene._zoom_nodes[1]:
                if visible.intersects(box):
                    _draw_tiles_rect(painter, it._zoom_image(scale)[0], box)
        return True

    def invalidate_pan(self):
        # scene.changed 在平移本身也会触发。只在卡片、连线等实际内容变化时作废。
        if self._pan_cache is not None:
            self._pan_cache.invalidate()

    def _paint_navigation(self, e):
        if (self._pan_cache is not None and self._panned and not self._zooming_cache and self.fade >= 1.0
                and not self.item_drag and self.c.carry is None and not self.c.preview.isVisible()
                and self.c._move_anim is None and not self.c._anim.isActive()
                and len(self.c.items) >= 8 and self.navigating()):
            return self._pan_cache.paint(self, e)
        self.invalidate_pan()
        return self._zooming_cache and self._paint_zoom()

    def hideEvent(self, e):
        if self._pan_cache is not None:
            self._pan_cache.release()
        super().hideEvent(e)

    def paintEvent(self, e):
        if self.c._edges_dirty:
            self.c.sync_edges()
        if self.c._waiting and not self.c._anim.isActive():
            self.c._resume_animation()
        if self.comp is not None:
            # 合成器由 QRhiWidget 自己渲染，仍由 QGraphicsView 负责输入和浮层。
            self.viewport().paintEvent(e)
            self._panned = False
            return
        if self.gpu:
            painted = self._paint_navigation(e)
        else:
            painted = self._zooming_cache and self._paint_zoom()
        if not painted:
            super().paintEvent(e)
        self._panned = False
        if self.c._cfloat is not None or self.c._tfloat is not None:
            p = QPainter(self.viewport())
            self.c.paint_floating(p)
            p.end()
        self._paint_overlays()
        if self.gpu and self.fade < 1.0:
            p = QPainter(self.viewport())
            p.setCompositionMode(QPainter.CompositionMode_DestinationIn)    # 预乘 alpha：整帧乘以 fade
            p.fillRect(self.viewport().rect(), QColor(0, 0, 0, int(round(255 * self.fade))))
            p.end()

    def overlay_rect(self):
        """合成器要烤成贴图的视口浮层（框选、游览箭头）的范围（视口逻辑坐标），没有返回 None。"""
        t = self.travel
        if t and t.get("active"):
            return QRectF(t["origin"], t["cur"]).normalized().adjusted(-24, -24, 340, 65)
        if self.band is not None:
            return QRectF(self.band[0], self.band[1]).normalized().adjusted(-4, -4, 4, 4)
        return None

    def overlay_key(self):
        """浮层贴图的内容版本：范围或文字（速度）变了就重画。"""
        t = self.travel
        if t and t.get("active"):
            v = self.travel_velocity()
            return ("travel", round(t["origin"].x(), 2), round(t["origin"].y(), 2),
                    round(t["cur"].x(), 2), round(t["cur"].y(), 2), round(v.x()), round(v.y()))
        if self.band is not None:
            return ("band", round(self.band[0].x(), 2), round(self.band[0].y(), 2),
                    round(self.band[1].x(), 2), round(self.band[1].y(), 2))
        return None

    def _paint_overlays(self, p=None):
        """画框选和游览箭头。p 为空时自己开 QPainter 画到视口（0.8 路线）；合成器传进来一张离屏贴图的 painter。"""
        own = p is None
        if own:
            p = QPainter(self.viewport())
        try:
            if self.band is not None:
                p.save()
                p.setRenderHint(QPainter.Antialiasing)
                r = QRectF(self.band[0], self.band[1]).normalized()
                p.setPen(QPen(theme.color("accent", 200), 1))
                p.setBrush(theme.color("accent", 20))
                p.drawRoundedRect(r, 6, 6)
                p.restore()
            t = self.travel
            if not t or not t["active"]:
                return
            p.save()
            p.setRenderHint(QPainter.Antialiasing)
            o, c = t["origin"], t["cur"]
            v = c - o
            d = math.hypot(v.x(), v.y())
            # 原点：一个空心圈；箭头：从原点到指针，越长越快
            p.setPen(QPen(theme.color("scrim", 200), 7, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(o, c)
            p.setPen(QPen(ACCENT, 3.2, Qt.SolidLine, Qt.RoundCap))
            p.drawLine(o, c)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(o, 7, 7)
            if d > 1:
                ux, uy = v.x() / d, v.y() / d
                head = min(18.0, 8 + d * 0.08)
                pts = [c, QPointF(c.x() - ux * head - uy * head * 0.55, c.y() - uy * head + ux * head * 0.55),
                       QPointF(c.x() - ux * head + uy * head * 0.55, c.y() - uy * head - ux * head * 0.55)]
                p.setPen(Qt.NoPen)
                p.setBrush(ACCENT)
                p.drawPolygon(QPolygonF(pts))
            sp = math.hypot(self.travel_velocity().x(), self.travel_velocity().y())
            txt = f"游览 · {int(sp)} px/s · 松开停止"
            p.setFont(_font(12, True))
            tw = p.fontMetrics().horizontalAdvance(txt) + 16
            box = QRectF(c.x() + 14, c.y() + 10, tw, 22)
            p.setPen(Qt.NoPen)
            p.setBrush(theme.color("scrim", 220))
            p.drawRoundedRect(box, 11, 11)
            p.setPen(INK)
            p.drawText(box, Qt.AlignCenter, txt)
            p.restore()
        finally:
            if own:
                p.end()

    # ------------------------------------------------------------ 鼠标
    def mousePressEvent(self, e):
        if self.c.finder.isVisible():
            self.c.finder.dismiss()
        self.stop_fling()                 # 按下 = 抓住：滑行和镜头过渡都停在当前位置
        self.stop_glide()
        if self.c.carry is not None:
            if e.button() == Qt.LeftButton:
                self.c.drop_carry(self.mapToScene(e.position().toPoint()))
            else:
                self.c.cancel_carry()
            return
        if e.button() == Qt.RightButton:
            it = self.itemAt(e.position().toPoint())
            self.travel = {"origin": QPointF(e.position()), "cur": QPointF(e.position()), "active": False,
                           "item": it if isinstance(it, NodeItem) else None}
            return
        if self.travel is not None:          # 游览中按了别的键：停下
            self.stop_travel()
        it = self.itemAt(e.position().toPoint())
        if isinstance(it, Preview):
            it = None
        if it is None and e.button() == Qt.LeftButton and e.modifiers() & Qt.ControlModifier:
            self.band = (QPointF(e.position()), QPointF(e.position()))     # Ctrl+在空白处拖 = 框选
            return
        if it is None or e.button() == Qt.MiddleButton:
            if e.button() == Qt.LeftButton:
                self.c.clear_picks()
                self.c.select(None)
            self._pan = e.position()
            self._pan_samples = []
            self._note_pan(e.position())
            self.viewport().setCursor(Qt.ClosedHandCursor)
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if self.c.carry is not None:
            self.c.move_carry(self.mapToScene(e.position().toPoint()))
            return
        if self.travel is not None:
            if not (e.buttons() & Qt.RightButton):
                self.stop_travel()           # 松开的事件丢了（比如在别的窗口上松开）：同样停下
                return
            self.travel["cur"] = QPointF(e.position())
            v = self.travel_vector()
            if not self.travel["active"] and math.hypot(v.x(), v.y()) > self.TRAVEL_START:
                self.travel["active"] = True
                self.stop_fling()
                self.viewport().setCursor(Qt.SizeAllCursor)
                self.c._update_hint()
            if self.travel["active"]:
                self.travel["changed"] = True
                ticker = motion.ticker()
                if not ticker.has(self._travel_key):
                    ticker.add(self._travel_key, self._travel_tick)
            return
        if self.band is not None:
            self.band = (self.band[0], QPointF(e.position()))
            self.viewport().update()
            return
        if self._pan is not None:
            d = e.position() - self._pan
            self._pan = e.position()
            self.c.drop_preview(None)
            self._note_pan(e.position())
            if self.gpu:
                # GPU：一帧只挪一次（像 iOS 跟着 CADisplayLink 滚动）。这一帧还没挪过 → 立刻挪；
                # 已经挪过、画面还没交换 → 攒着，交换时（_pan_swapped）一次挪完。
                # 不能只在交换时挪：没有待画的帧就不会有交换，鼠标事件会一直等到兜底定时器（实测 114 次/秒）
                self._pan_acc += d
                if not self._pan_busy or time.perf_counter() - self._pan_busy > 0.05:
                    self._apply_pan()
                return
            if self.pan_by(d.x(), d.y()):
                self.c.reposition_overlays()
            return
        super().mouseMoveEvent(e)

    def _apply_pan(self):
        d, self._pan_acc = self._pan_acc, QPointF()
        # 缩放比例为 125% / 150% 时，小位移可能只记进余数。没有画面提交就等不到帧交换。
        if not d.isNull() and self.pan_by(d.x(), d.y()):
            self.c.reposition_overlays()
            self._pan_busy = time.perf_counter()

    WARM_S = 0.09

    def _keep_warm(self):
        """GPU 视口：光标在节点上移动、而且已经 90ms 没出过帧时补画一帧（最多约 11 帧/秒，只在动鼠标时）。
        Windows 实测：闲了一会儿之后的第一帧，交换要等约 50ms（显卡 / 合成器从空闲里醒来），连续出帧时只要 6ms；
        点开圆点时这 50ms 全算在"点了没反应"上。人点之前总会先把光标移过去，移动的这一路就把管线保持在醒着的状态。"""
        if time.perf_counter() - self._last_swap > self.WARM_S:
            self._last_swap = time.perf_counter()        # 一次移动最多补一帧，交换回来再更新
            self.viewport().update()

    def _pan_swapped(self):
        self._last_swap = time.perf_counter()
        if self._pan is not None and self._pan_busy:
            self._swaps.append(time.perf_counter() - self._pan_busy)    # 挪了一下 → 这一帧交换完，花了多久
        self._pan_busy = 0.0
        if self._pan is not None and (self._pan_acc.x() or self._pan_acc.y()):
            self._apply_pan()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.RightButton and self.travel is not None:
            t = self.travel
            if self.stop_travel():
                return                        # 松开 = 停止游览，不弹菜单
            self.c.right_click(t["item"], e.position().toPoint(), self.viewport().mapToGlobal(e.position().toPoint()))
            return
        if self.band is not None:
            a, b = self.band[0], e.position()
            self.band = None
            r = QRectF(self.mapToScene(a.toPoint()), self.mapToScene(b.toPoint())).normalized()
            if r.width() > 2 or r.height() > 2:
                self.c.pick_many([nid for nid, it in self.c.items.items() if it.sceneBoundingRect().intersects(r)])
            self.viewport().update()
            return
        if self._pan is not None:
            self._pan_acc += e.position() - self._pan
            self._pan = None
            self._apply_pan()                 # 还没挪的那点位移先挪掉，再开始惯性
            self._pan_busy = 0.0
            self.viewport().unsetCursor()
            self.gpu_gesture_end()
            self._start_fling()
            return
        super().mouseReleaseEvent(e)
        self.item_drag = False           # 松开的事件没落到节点上（比如节点被删了）也要清掉

    def contextMenuEvent(self, e):
        # 鼠标右键由 按下/松开 自己处理（拖动 = 游览，不拖 = 菜单）；这里只处理键盘的菜单键 / Shift+F10
        if e.reason() == e.Reason.Keyboard:
            self.c.keyboard_menu()
        e.accept()

    def focusOutEvent(self, e):
        if self.travel is not None:
            self.stop_travel()
        super().focusOutEvent(e)


# =====================================================================================
class Composer(QWidget):
    """贴在选中节点旁边的输入框。目标是草稿 -> 发送草稿；目标是已完成节点 -> 从它分叉。

    一行上下文（分叉自哪里 / 草稿几张图）+ 就地动作（划线读图、撤销一笔），
    输入框，然后是完整显示、放不下就折行的预设提示词（Alt+1…9 一键发送）和发送键。
    一次性叶子：只有一行——上下文 + 「到会话末尾接着问 / 停止 / 再问一次」。"""
    send = Signal(str)
    steer = Signal(str)
    read = Signal()
    reask = Signal()
    to_tail = Signal()
    revert_queue = Signal()
    stop_leaf = Signal()
    ime = Signal(bool)        # 输入法开始 / 结束组字
    MAX_W = 600
    LEAF_W = 460
    INPUT_MIN_H = 50
    INPUT_MAX_LINES = 6
    PRESET_MAX = 9
    CHIP_CHARS = 20      # 最窄（300px）时一个胶囊也能完整放进一行；更长的自定义预设才截断，全文在提示里

    def __init__(self, parent, presets):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setAccessibleName("提问输入区")
        self.setAttribute(Qt.WA_StyledBackground)
        theme.styled(self)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(6)
        self.ctx_icon = QLabel()
        self._ctx_icon_key = None
        self.ctx_icon.setFixedSize(16, 16)
        top.addWidget(self.ctx_icon)
        self.label = QLabel()
        self.label.setObjectName("sdd-composer-context")
        self.label.setTextFormat(Qt.PlainText)
        self.label.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.label.setProperty("role", "muted")
        self.label.setMinimumWidth(40)
        top.addWidget(self.label, 1)
        self.b_undo = IconButton("sdd-composer-undo", "undo", "撤销一笔", "也可以右键图片", "Ctrl+Z",
                                 size=28, icon_px=16)
        self.b_undo.clicked.connect(lambda: self.parent().undo_stroke())
        top.addWidget(self.b_undo)
        self.b_read = IconButton("sdd-composer-read", "read", "划线读图", "标出图里可能看不懂的词，不新增节点", "Alt+R",
                                 size=28, icon_px=16)
        self.b_read.clicked.connect(self.read.emit)
        top.addWidget(self.b_read)
        lay.addLayout(top)
        self.edit = QPlainTextEdit()
        self.edit.setObjectName("sdd-composer-input")
        self.edit.setAccessibleName("问题输入框")
        self.edit.setPlaceholderText("输入问题")
        self.edit.setFixedHeight(self.INPUT_MIN_H)
        self.edit.setTabChangesFocus(True)       # Tab 走到预设和发送键，而不是插入制表符
        self.edit.installEventFilter(self)
        # 输入框和发送键在同一行：发送键贴着输入框的右下角，预设独占下面一整行（五个一行放得下，不再孤零零折一个）
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(self.edit, 1)
        self.b_send = IconButton("sdd-composer-send", "send", "发送", "Shift+回车换行", "Enter",
                                 primary=True, size=34, icon_px=18)
        self.b_send.setText("发送")  # 保留动作名，默认只画图标
        self.b_send.clicked.connect(lambda: self._send(self.edit.toPlainText()))
        # 0.6.6：Agent 正在答的时候——回车 = 排队（答完自动发），插话 = 现在就送进去（只在 tmux 上可用）
        self.b_steer = IconButton("sdd-composer-steer", "ask", "插话", "Agent 答完之前把这句送进去", "Ctrl+Enter",
                                  text="插话", size=30, icon_px=16)
        self.b_steer.clicked.connect(lambda: self._steer(self.edit.toPlainText()))
        self.b_steer.hide()
        self.b_revert = IconButton("sdd-composer-revert", "undo", "撤销修改", "保留原消息，继续排队",
                                   size=30, icon_px=16)
        self.b_revert.clicked.connect(self.revert_queue.emit)
        self.b_revert.hide()
        self.steering = False            # 现在是不是"Agent 在答"的状态（Ctrl+回车才有意义）
        row.addWidget(self.b_steer, 0, Qt.AlignBottom)
        row.addWidget(self.b_revert, 0, Qt.AlignBottom)
        row.addWidget(self.b_send, 0, Qt.AlignBottom)
        lay.addLayout(row)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.chips_box = QWidget()
        self.chips = FlowLayout(self.chips_box, spacing=5)
        bottom.addWidget(self.chips_box, 1)
        self.bottom_box = QWidget()
        self.bottom_box.setLayout(bottom)
        bottom.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.bottom_box)
        # 0.6.1：一次性叶子（顺便问 / 分叉）不能接着问——不显示输入框、预设和发送键，只给能做的事。
        # 这些动作和上下文放在同一行：叶子的输入区是一条紧凑的横条，而不是一块空着的面板
        self.leaf_box = QWidget()
        self.leaf_box.setObjectName("sdd-composer-leaf")
        leaf = QHBoxLayout(self.leaf_box)
        leaf.setContentsMargins(0, 0, 0, 0)
        leaf.setSpacing(6)
        self.b_tail = IconButton("sdd-composer-to-tail", "tail", "到会话末尾接着问", "回到原来那段会话的末尾提问", "",
                                 size=28, icon_px=16)
        self.b_tail.clicked.connect(self.to_tail.emit)
        leaf.addWidget(self.b_tail)
        self.b_stop = IconButton("sdd-composer-stop-leaf", "stop", "停止", size=28, icon_px=16)
        self.b_stop.clicked.connect(self.stop_leaf.emit)
        leaf.addWidget(self.b_stop)
        self.b_reask = IconButton("sdd-composer-reask", "retry", "再问一次", "同样的问题，新的一片叶子", "",
                                  primary=True, size=28, icon_px=16)
        self.b_reask.clicked.connect(self.reask.emit)
        leaf.addWidget(self.b_reask)
        top.addWidget(self.leaf_box)
        self.leaf_box.hide()
        self.leaf = False
        self.composing = False
        self.presets = []
        self.set_presets(presets)
        # QPlainTextEdit 的文档高度以实际显示行数计（包括自动换行）。
        # 等当前输入法事件结束后再调高度，别在文字排版信号里递归地改宽度。
        self._input_fit = QTimer(self, singleShot=True, timeout=self._fit_input)
        self.edit.document().documentLayout().documentSizeChanged.connect(self._queue_input_fit)

    def _input_height(self):
        doc = self.edit.document()
        lines = min(self.INPUT_MAX_LINES, doc.documentLayout().documentSize().height())
        height = 2 * (self.edit.frameWidth() + doc.documentMargin()) + lines * self.edit.fontMetrics().lineSpacing()
        # 行高取整在不同字体下会差一两像素：差一点点 QPlainTextEdit 就认为最后一行看不全、冒出滚动条。留 4px 余量
        return max(self.INPUT_MIN_H, min(math.ceil(height) + 4, self.parent().height() // 4))

    def _queue_input_fit(self):
        if self.edit.isVisible() and self.edit.height() != self._input_height():
            self._input_fit.start()

    def _fit_input(self):
        if not self.edit.isVisible() or self.edit.height() == self._input_height():
            return
        self.fit(self.parent().width() - 32)
        self.parent().reposition_overlays()
        self.parent()._refloat()

    def showEvent(self, e):
        super().showEvent(e)
        motion.fade_in(self, 0.2)            # 出现时淡入（位置由画布摆，不做滑动，免得和"跟着节点走"打架）
        self.setFixedWidth(self.MAX_W)

    def set_presets(self, presets):
        while self.chips.count():
            w = self.chips.takeAt(0).widget()
            if w:
                w.deleteLater()
        self.presets = list(presets[:self.PRESET_MAX])
        for i, t in enumerate(self.presets):
            short = t if len(t) <= self.CHIP_CHARS else t[:self.CHIP_CHARS - 1] + "…"
            b = QToolButton(self.chips_box)
            b.setText(short)
            b.setProperty("chip", True)
            b.setFont(_font(12))             # 样式表里的字号不一定作用到 QToolButton 上：直接设
            b.setObjectName(f"sdd-composer-preset-{i + 1}")
            b.setAccessibleName(f"预设提示词 {i + 1}：{t}")
            b.setToolTip(f"{t}（Alt+{i + 1}）\n输入框里的字会附在后面一起发送")
            b.setFocusPolicy(Qt.StrongFocus)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, t=t: self._preset(t))
            self.chips.addWidget(b)
        self.chips_box.updateGeometry()
        # 键盘顺序：输入框 → 预设 1…n → 发送
        prev = self.edit
        for b in self.preset_buttons() + [self.b_send]:
            QWidget.setTabOrder(prev, b)
            prev = b

    def preset_buttons(self):
        return [self.chips.itemAt(i).widget() for i in range(self.chips.count())]

    def set_context(self, kind: str, text: str, can_read: bool, can_undo: bool, tip: str = ""):
        """kind: draft | branch | session | leaf。上下文图标 + 一行短文字（熟练用户一眼要看的），
        补充说明放在提示里（tip，缺省 = 文字本身）；就地动作按需出现。"""
        name = {"draft": "pen", "session": "terminal"}.get(kind, "branch")
        key = name, ACCENT.rgba()
        if key != self._ctx_icon_key:
            self.ctx_icon.setPixmap(icon(name, ACCENT).pixmap(self.ctx_icon.size(), 2.0))
            self._ctx_icon_key = key
        self.label.setToolTip(tip or text)
        fm = self.label.fontMetrics()
        acts = (self.b_read.sizeHint().width() + 6 if can_read else 0) + (34 if can_undo else 0)
        if self.leaf:
            acts += sum(b.sizeHint().width() + 6 for b in (self.b_tail, self.b_stop, self.b_reask) if not b.isHidden())
        avail = self.width() - 20 - 22 - acts - 8
        self.label.setText(fm.elidedText(text, Qt.ElideRight, max(40, avail)))
        self.b_read.setVisible(can_read)
        self.b_undo.setVisible(can_undo)
        # 把标签宽度的变化和这次移动合到同一帧，避免 Windows 再上传一次整个软件层。
        self.layout().activate()

    def set_leaf(self, on: bool, pending: bool = False, has_session: bool = False):
        """一次性叶子：输入框、预设、发送键都收起来，换成「再问一次 / 停止 / 到会话末尾接着问」。"""
        self.leaf = on
        self.edit.setVisible(not on)
        self.b_send.setVisible(not on)
        self.bottom_box.setVisible(not on)
        self.leaf_box.setVisible(on)
        if on:
            self.b_stop.setVisible(pending)
            self.b_reask.setVisible(not pending)
            self.b_tail.setVisible(has_session)

    def _send(self, text):
        if self.leaf:
            return
        self.send.emit(text)

    def _steer(self, text):
        if self.leaf or not self.steering:
            return
        self.steer.emit(text)

    def set_running(self, on: bool, why_not: str = "", queued: bool = False, waiting: bool = False):
        """Agent 正在答（on）：显示「插话」，回车改成排队。why_not：不能插话的原因（按钮灰掉，悬停看原因）。
        queued：选中的是一条排队的消息（回车 = 改它）。"""
        self.steering = on and not queued
        self.b_steer.setVisible(self.steering)
        self.b_steer.setEnabled(self.steering and not why_not)
        self.b_steer.setToolTip(why_not or "Agent 答完之前把这句送进去（Ctrl+回车）\n"
                                           "终端里只要冒出确认框、输入框里有字，就不按回车")
        self.b_revert.setVisible(queued)
        if queued:
            label, tip = "保存", "更新这条排队的消息"
            self.edit.setPlaceholderText("修改排队内容，回车保存")
        elif on or waiting:
            label, tip = "排队", "前面的消息答完后自动发送"
            self.edit.setPlaceholderText("下一条提问" + (" · Ctrl+回车插话" if on and not why_not else ""))
        else:
            label, tip = "发送", "Shift+回车换行"
            self.edit.setPlaceholderText("输入问题")
        if self.b_send.text() != label:
            self.b_send.setText(label)
            self.b_send.setAccessibleName(label)
            self.b_send.setAccessibleDescription(tip)
            self.b_send.setToolTip(f"{label}（Enter）\n{tip}")
            compact = not (queued or on or waiting)
            self.b_send.set_icon_name("send" if compact else ("check" if queued else "queue"))
            self.b_send.setToolButtonStyle(Qt.ToolButtonIconOnly if compact else Qt.ToolButtonTextBesideIcon)
            self.b_send.setFixedWidth(self.b_send.height() if compact else self.b_send.sizeHint().width() + 12)

    def fit(self, max_w: int):
        """紧凑窗口：宽度随画布收窄；预设完整显示，放不下时折行，高度按折行后计算。
        一次性叶子只有一行（上下文 + 两个按钮），用不着整块输入区那么宽。"""
        w = max(300, min(self.LEAF_W if self.leaf else self.MAX_W, max_w))
        self.setFixedWidth(w)
        self.layout().activate()
        if not self.leaf:
            height = self._input_height()
            if height != self.edit.height():
                self.edit.setFixedHeight(height)
                self.layout().activate()
        h = self.heightForWidth(w)
        self.setFixedHeight(h if h > 0 else self.sizeHint().height())

    def _preset(self, t):
        extra = self.edit.toPlainText().strip()
        self._send(t + ("\n" + extra if extra else ""))

    def eventFilter(self, obj, e):
        if obj is self.edit and e.type() == e.Type.InputMethod:
            on = bool(e.preeditString())
            if on != self.composing:
                self.composing = on
                self.ime.emit(on)
        elif obj is self.edit and e.type() == e.Type.FocusOut and self.composing:
            self.composing = False
            self.ime.emit(False)
        if obj is self.edit and e.type() == e.Type.KeyPress and not self.composing:
            mods = e.modifiers()
            if e.key() in (Qt.Key_Return, Qt.Key_Enter) and not (mods & Qt.ShiftModifier):
                if mods & Qt.ControlModifier and self.steering:
                    if self.b_steer.isEnabled():
                        self._steer(self.edit.toPlainText())
                    else:
                        self.parent().flash(f"不能插话：{self.b_steer.toolTip()}")
                    return True
                self._send(self.edit.toPlainText())
                return True
            if e.key() == Qt.Key_Escape:
                self.parent().hide_canvas()
                return True
            if e.key() == Qt.Key_Z and mods & Qt.ControlModifier and not self.edit.toPlainText():
                self.parent().undo_stroke()
                return True
            if mods & Qt.AltModifier and Qt.Key_1 <= e.key() <= Qt.Key_9:
                i = e.key() - Qt.Key_1
                if i < len(self.presets):
                    self._preset(self.presets[i])
                return True
            if mods & Qt.AltModifier and e.key() == Qt.Key_R and not self.b_read.isHidden():
                self.read.emit()
                return True
        return False


class HistoryPanel(QWidget):
    """划线历史：全部持久化的划线会话都能找到（不截断）。
    - 顶部搜索框：按术语/解释/日期过滤（空格分隔=同时满足），输入停顿后生效；
    - 列表分页加载：滚到底自动再加载一页，底部显示"已显示 X / 共 Y"；
    - 点一条 = 在它自己的那张图上重新打开划线（不会在画布上产生任何节点）。"""
    open_gloss = Signal(str)
    carry_capture = Signal(str)     # 整图上画布
    closed = Signal()
    PAGE = 100
    THUMB_W, THUMB_H = 88, 56
    ROW_H = 68
    INFO_ROLE = Qt.UserRole + 1      # {"terms", "when", "pins", "note", "warn"}：给自绘行用
    THUMB_ROLE = Qt.UserRole + 2

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("panel")
        self.setAttribute(Qt.WA_StyledBackground)
        theme.styled(self, "panel", lambda: f"QWidget#panel{{background: {theme.SURFACE_SOLID};}}"
                                            "QLineEdit#sdd-history-search { padding: 6px 6px; }")
        self.setAccessibleName("划线历史面板")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 8, 10)
        head = QHBoxLayout()
        head.setSpacing(6)
        ic = QLabel()
        ic.setPixmap(icon("history").pixmap(QSize(18, 18)))
        head.addWidget(ic)
        t = QLabel("划线历史")
        t.setProperty("role", "title")
        head.addWidget(t, 1)
        self.b_close = IconButton("sdd-history-close", "close", "关闭划线历史", "", "H", size=28, icon_px=16)
        self.b_close.clicked.connect(self.closed.emit)
        head.addWidget(self.b_close)
        lay.addLayout(head)
        lay.addSpacing(2)
        self.search = QLineEdit()
        self.search.setObjectName("sdd-history-search")
        self.search.setAccessibleName("搜索划线历史")
        self.search.setPlaceholderText("搜索术语、解释、日期")
        self.search.setToolTip("空格分隔 = 同时满足；日期如 11-25、2025-12")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search", theme.MUTED), QLineEdit.LeadingPosition)
        lay.addWidget(self.search)
        lay.addSpacing(2)
        self.list = QListWidget()
        self.list.setObjectName("sdd-history-list")
        self.list.setAccessibleName("划线历史列表")
        self.list.setToolTip("点击：回看划线（不新增节点）\n右键：整图上画布")
        self.list.setIconSize(QSize(self.THUMB_W, self.THUMB_H))
        self.list.setUniformItemSizes(True)
        self.list.setMouseTracking(True)
        self.list.setSpacing(1)
        from PySide6.QtWidgets import QAbstractItemView
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._delegate = self._make_delegate()
        self.list.setItemDelegate(self._delegate)
        self.list.itemClicked.connect(self._clicked)
        self.list.itemActivated.connect(self._clicked)      # 键盘：方向键 + 回车
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.verticalScrollBar().valueChanged.connect(self._maybe_more)
        lay.addWidget(self.list)
        self.footer = QLabel()
        self.footer.setProperty("role", "muted")
        self.footer.setAlignment(Qt.AlignCenter)
        lay.addWidget(self.footer)
        self.setFixedWidth(340)
        self.store = None
        self.matches = []          # 当前过滤条件下的全部结果（完整列表，不截断）
        self.shown = 0
        self._thumbs = {}
        self._debounce = QTimer(self, singleShot=True, interval=200, timeout=self._apply_filter)
        self.search.textChanged.connect(lambda _t: self._debounce.start())

    def refresh(self, store, pixmap_fn=None):
        """重新从存储读取（例如有新的划线会话），保留当前搜索词。"""
        self.store = store
        self._apply_filter(keep=self.shown)

    def _apply_filter(self, keep=0):
        """结果是一次性取出的完整快照，翻页只是在快照上往后展示，期间新增的会话不会让列表错位；
        重新打开面板时保留搜索词与已翻到的位置。"""
        if self.store is None:
            return
        self.matches = self.store.search_glosses(self.search.text())
        self.list.clear()
        self.shown = 0
        self.load_more()
        while self.shown < min(keep, len(self.matches)):
            self.load_more()

    def load_more(self):
        end = min(len(self.matches), self.shown + self.PAGE)
        for g in self.matches[self.shown:end]:
            self.list.addItem(self._item(g))
        self.shown = end
        self._update_footer()

    def _maybe_more(self, v):
        sb = self.list.verticalScrollBar()
        if self.shown < len(self.matches) and v >= sb.maximum() - 2:
            self.load_more()

    def _update_footer(self):
        """只在列表空着时说一句；有结果时不写条数（滚到底自动加载，熟练用户不需要计数）。"""
        n = len(self.matches)
        msg = ("无匹配" if self.search.text().strip() else "还没有划线") if n == 0 else ""
        self.footer.setText(msg)
        self.footer.setVisible(bool(msg))

    def _thumb(self, cid):
        """读取时直接缩放成缩略图（不进画布的大图缓存），几千条历史也不占内存。按屏幕缩放比解码，高 DPI 下不糊。"""
        if cid not in self._thumbs:
            from PySide6.QtGui import QImageReader
            dpr = max(1.0, self.devicePixelRatioF())
            r = QImageReader(self.store.capture_path(cid))
            sz = r.size()
            if sz.isValid() and sz.width() > 0:
                r.setScaledSize(sz.scaled(int(self.THUMB_W * dpr), int(self.THUMB_H * dpr), Qt.KeepAspectRatio))
            img = r.read()
            pm = None if img.isNull() else QPixmap.fromImage(img)
            if pm is not None:
                pm.setDevicePixelRatio(dpr)
            self._thumbs[cid] = pm
        return self._thumbs[cid]

    @staticmethod
    def _when(ts: float) -> str:
        """和画布卡片角落里的时间同一种写法：今天只写时刻；今年写月-日；更早写年月日。"""
        return _when(ts)

    def _item(self, g):
        terms = sorted(g.terms, key=lambda t: -t.confusion)
        uniq = []
        for t in terms:
            if t.text not in uniq:
                uniq.append(t.text)
        missing = g.capture_id not in self.store.captures
        head = time.strftime("%Y-%m-%d %H:%M", time.localtime(g.created))
        pins = 0
        if missing:
            head += "（图片缺失）"
        else:
            pins = self.store.pin_count(g.capture_id)
            if pins:
                head += f" · 已钉到画布 {pins} 个"     # 选择性钉住的结果，在历史里一眼可见
        if uniq:
            body, warn = "、".join(uniq[:4]), False
        elif g.status == "pending":
            body, warn = "分析中…", False
        elif g.status in ("error", "cancelled"):
            body, warn = (g.error or "失败"), g.status == "error"
        else:
            body, warn = "没有划线", False
        txt = head + "\n" + body                        # 纯文本：无障碍名 / 提示 / 测试都用它
        it = QListWidgetItem(txt)
        it.setData(Qt.UserRole, g.id)
        it.setToolTip(txt if len(uniq) <= 4 else head + "\n" + "、".join(uniq[:12]))
        it.setData(self.INFO_ROLE, {"terms": body, "when": self._when(g.created), "pins": pins,
                                    "note": "图片缺失" if missing else "", "warn": warn,
                                    "dim": not uniq})
        if missing:
            it.setFlags(it.flags() & ~Qt.ItemIsEnabled)
        else:
            it.setData(self.THUMB_ROLE, self._thumb(g.capture_id))
        return it

    def _make_delegate(self):
        """自绘一行：左边圆角缩略图；右边第一行是术语（主角，粗体），第二行是时间 · 钉住数（次要，灰）。
        选中 = 极淡主色底 + 左侧主色细线，与其它列表一致。"""
        from PySide6.QtWidgets import QStyle, QStyledItemDelegate
        panel = self

        class _Row(QStyledItemDelegate):
            def sizeHint(self, opt, index):
                return QSize(opt.rect.width() if opt.rect.width() > 0 else 300, panel.ROW_H)

            def paint(self, p, opt, index):
                info = index.data(panel.INFO_ROLE) or {}
                pm = index.data(panel.THUMB_ROLE)
                r = QRectF(opt.rect).adjusted(0, 1, -2, -1)
                enabled = bool(opt.state & QStyle.State_Enabled)
                sel = bool(opt.state & QStyle.State_Selected)
                hov = bool(opt.state & QStyle.State_MouseOver) and enabled
                p.save()
                p.setRenderHint(QPainter.Antialiasing)
                if sel or hov:
                    p.setPen(Qt.NoPen)
                    p.setBrush(theme.selection_fill() if sel else theme.color("btn"))
                    p.drawRoundedRect(r, 8, 8)
                    if sel:
                        p.setBrush(theme.ACCENT)
                        p.drawRoundedRect(QRectF(r.left(), r.top() + 8, 2.5, r.height() - 16), 1.2, 1.2)
                if bool(opt.state & QStyle.State_HasFocus) and panel.list.hasFocus():
                    p.setPen(QPen(theme.FOCUS, 1.5))
                    p.setBrush(Qt.NoBrush)
                    p.drawRoundedRect(r.adjusted(0.75, 0.75, -0.75, -0.75), 8, 8)
                # 缩略图：固定框、按比例放进去、圆角、细边
                tb = QRectF(r.left() + 8, r.center().y() - panel.THUMB_H / 2, panel.THUMB_W, panel.THUMB_H)
                clip = QPainterPath()
                clip.addRoundedRect(tb, 6, 6)
                p.setPen(Qt.NoPen)
                p.setBrush(theme.color("field"))
                p.drawPath(clip)
                if pm is not None and not pm.isNull():
                    d = pm.devicePixelRatio() or 1.0
                    sz = QSize(int(pm.width() / d), int(pm.height() / d)).scaled(tb.size().toSize(),
                                                                                    Qt.KeepAspectRatio)
                    ir = QRectF(0, 0, sz.width(), sz.height())
                    ir.moveCenter(tb.center())
                    p.save()
                    p.setClipPath(clip)
                    p.setRenderHint(QPainter.SmoothPixmapTransform)
                    p.drawPixmap(ir, pm, QRectF(pm.rect()))
                    p.restore()
                else:
                    ic = QRectF(0, 0, 20, 20)
                    ic.moveCenter(tb.center())
                    draw_icon(p, "image", ic, theme.color("muted", 140))
                p.setPen(QPen(theme.color("line"), 1))
                p.setBrush(Qt.NoBrush)
                p.drawPath(clip)
                # 文字：第一行术语（主角），时间缩在右上角；第二行只放钉住数 / 图片缺失
                tx = tb.right() + 10
                tw = r.right() - tx - 10
                f2 = QFont(opt.font)
                f2.setPixelSize(11)
                when = info.get("when", "")
                ww = QFontMetricsF(f2).horizontalAdvance(when)
                extra = bool(info.get("note") or info.get("pins"))
                top = r.center().y() - (19 if extra else 10)
                l1 = QRectF(tx, top, tw, 20)
                p.setFont(f2)
                p.setPen(theme.MUTED)
                p.drawText(l1, Qt.AlignRight | Qt.AlignVCenter, when)
                f1 = QFont(opt.font)
                f1.setPixelSize(13)
                f1.setBold(not info.get("dim"))
                p.setFont(f1)
                fm = p.fontMetrics()
                c1 = QColor(theme.INK) if enabled and not info.get("dim") else QColor(theme.MUTED)
                if info.get("warn"):
                    c1 = QColor(theme.ERR_TEXT)
                p.setPen(c1)
                p.drawText(l1, Qt.AlignLeft | Qt.AlignVCenter,
                           fm.elidedText(info.get("terms", ""), Qt.ElideRight, int(max(10.0, tw - ww - 10))))
                f2.setPixelSize(12)
                p.setFont(f2)
                l2 = QRectF(tx, r.center().y() + 1, tw, 18)
                x = tx
                if info.get("note"):
                    p.setPen(theme.DANGER)
                    p.drawText(QRectF(x, l2.top(), tw, l2.height()), Qt.AlignLeft | Qt.AlignVCenter, info["note"])
                elif info.get("pins"):
                    draw_icon(p, "pin", QRectF(x, l2.center().y() - 6.5, 13, 13), theme.ACCENT)
                    p.setPen(theme.ACCENT)
                    p.drawText(QRectF(x + 15, l2.top(), tw, l2.height()), Qt.AlignLeft | Qt.AlignVCenter,
                               str(info["pins"]))
                p.restore()

        return _Row(self.list)

    def _clicked(self, it):
        if it.flags() & Qt.ItemIsEnabled:
            self.open_gloss.emit(it.data(Qt.UserRole))

    def _menu(self, pos):
        it = self.list.itemAt(pos)
        if it is None or not (it.flags() & Qt.ItemIsEnabled):
            return
        g = self.store.glosses.get(it.data(Qt.UserRole))
        if g is None:
            return
        m = QMenu(self)
        m.setStyleSheet(theme.MENU_CSS)
        a1 = m.addAction(icon("read"), "回看划线")
        a2 = m.addAction(icon("toCanvas"), "整图上画布")
        a = m.exec(self.list.viewport().mapToGlobal(pos))
        if a is a1:
            self.open_gloss.emit(g.id)
        elif a is a2:
            self.carry_capture.emit(g.capture_id)


class Lightbox(QWidget):
    """灯箱：点缩略图打开。

    - 同一张图：用画布缓存里的同一个 QPixmap，从缩略图在屏幕上的位置放大到适应窗口；关闭时缩回去；
    - 滚轮以指针为中心缩放，最大 8×；「1:1」= 一个图像像素对应一个屏幕物理像素（高 DPI 下也是原始分辨率）；
    - 拖动平移；双击在 适应 ↔ 1:1 之间切换（以双击处为中心）；
    - ← → 切换同一个节点里的其他图；录屏有帧滑块；圈画笔迹按当前缩放叠加；
    - Esc、点图外的空白、关闭按钮 = 关闭。
    适应窗口时不会把小图放大到超过 1:1（不糊）。"""
    closed = Signal()
    MAX_ZOOM = 8.0
    ANIM_MS = 340

    def __init__(self, canvas):
        super().__init__(canvas)
        self.c = canvas
        self.setObjectName("sdd-lightbox")
        self.setAccessibleName("图片灯箱")
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.nid = None
        self.items = []              # [(att_index, capture_id)]
        self.index = 0
        self.scale = 1.0
        self.offset = QPointF()
        self.frame = None
        self.fitted = True
        self._anim = None
        self._anim_rect = None
        self._pan = None
        self._press = None
        bar = QWidget(self)
        bar.setObjectName("panel")
        bar.setAttribute(Qt.WA_StyledBackground)
        theme.styled(bar)
        h = QHBoxLayout(bar)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(2)
        self.b_prev = IconButton("sdd-lightbox-prev", "previous", "上一张", "", "←", size=30, icon_px=16)
        self.b_next = IconButton("sdd-lightbox-next", "next", "下一张", "", "→", size=30, icon_px=16)
        self.b_out = IconButton("sdd-lightbox-zoomout", "zoomout", "缩小", "", "-", size=30, icon_px=16)
        self.b_in = IconButton("sdd-lightbox-zoomin", "zoomin", "放大", "", "+", size=30, icon_px=16)
        # 适应 / 1:1 是一对视图状态，放进同一条底槽：选中 = 浅一档的底，强调色只留给动作
        self.b_fit = IconButton("sdd-lightbox-fit", "fit", "适应窗口", "整张放进窗口，不超过原始大小", "0",
                                size=26, icon_px=15, checkable=True, segment=True)
        self.b_actual = IconButton("sdd-lightbox-actual", "image", "原始分辨率", "一个图像像素 = 一个屏幕像素",
                                   "1", size=26, icon_px=15, checkable=True, segment=True)
        view_box = QFrame()
        view_box.setProperty("role", "segment")
        pair = QHBoxLayout(view_box)
        pair.setContentsMargins(2, 2, 2, 2)
        pair.setSpacing(2)
        pair.addWidget(self.b_fit)
        pair.addWidget(self.b_actual)
        self.info = QLabel()
        self.info.setObjectName("sdd-lightbox-info")
        self.info.setProperty("role", "muted")
        self.info.setAlignment(Qt.AlignCenter)
        self.b_close = IconButton("sdd-lightbox-close", "close", "关闭灯箱", "", "Esc", size=30, icon_px=16)
        self.b_prev.clicked.connect(lambda: self.go(-1))
        self.b_next.clicked.connect(lambda: self.go(1))
        self.b_out.clicked.connect(lambda: self.zoom_by(1 / 1.25))
        self.b_in.clicked.connect(lambda: self.zoom_by(1.25))
        self.b_fit.clicked.connect(lambda: self.fit())
        self.b_actual.clicked.connect(lambda: self.actual())
        self.b_close.clicked.connect(self.close_box)
        self.sep_nav = _sep()
        for w in (self.b_prev, self.b_next, self.sep_nav, self.b_out, self.b_in, view_box, _sep(),
                  self.info, self.b_close):
            h.addWidget(w)
        h.insertSpacing(h.indexOf(view_box), 4)
        self.bar = bar
        self.slider = QSlider(Qt.Horizontal, self)
        self.slider.setObjectName("sdd-lightbox-frame")
        self.slider.setAccessibleName("录屏帧")
        self.slider.setToolTip("拖动逐帧查看")
        self.slider.valueChanged.connect(self._set_frame)
        theme.styled(self.slider)
        self.hide()

    # ------------------------------------------------------------ 图
    def cap(self):
        if not self.items:
            return None
        return self.c.store.captures.get(self.items[self.index][1])

    def att(self):
        n = self.c.store.nodes.get(self.nid)
        if n is None or not self.items:
            return None
        i = self.items[self.index][0]
        return n.attachments[i] if i < len(n.attachments) else None

    def pm(self) -> QPixmap:
        cap = self.cap()
        if cap is None:
            return QPixmap()
        if cap.kind == "video" and self.frame is not None:
            return self.c.video_frame(cap.id, self.frame) or self.c.pixmap(cap.id)
        return self.c.pixmap(cap.id)

    def dpr(self) -> float:
        return self.devicePixelRatioF() or 1.0

    def actual_scale(self) -> float:
        return 1.0 / self.dpr()

    def view_rect(self) -> QRectF:
        return QRectF(self.rect()).adjusted(32, 64, -32, -64)

    def fit_scale(self) -> float:
        pm, v = self.pm(), self.view_rect()
        if pm.isNull():
            return 1.0
        return min(v.width() / pm.width(), v.height() / pm.height(), self.actual_scale())

    def image_rect(self) -> QRectF:
        pm = self.pm()
        return QRectF(self.offset, QPointF(self.offset.x() + pm.width() * self.scale,
                                           self.offset.y() + pm.height() * self.scale))

    def _centered(self, s) -> QPointF:
        pm, v = self.pm(), self.view_rect()
        return QPointF(v.center().x() - pm.width() * s / 2, v.center().y() - pm.height() * s / 2)

    def set_scale(self, s, anchor: QPointF = None):
        pm = self.pm()
        if pm.isNull():
            return
        lo = min(self.fit_scale(), self.actual_scale()) * 0.5
        s = max(lo, min(self.MAX_ZOOM, s))
        anchor = anchor or QPointF(self.view_rect().center())
        img_pt = (anchor - self.offset) / self.scale          # 指针下的图像像素保持不动
        self.scale = s
        self.offset = anchor - img_pt * s
        self.fitted = False
        self._clamp()
        self._update_info()
        self.update()

    def _clamp(self):
        """图比窗口小：居中；比窗口大：不让它被拖出窗口（至少有一边贴着）。"""
        r, v = self.image_rect(), QRectF(self.rect())
        x, y = self.offset.x(), self.offset.y()
        if r.width() <= v.width():
            x = v.center().x() - r.width() / 2
        else:
            x = min(0.0, max(v.width() - r.width(), x))
        if r.height() <= v.height():
            y = v.center().y() - r.height() / 2
        else:
            y = min(0.0, max(v.height() - r.height(), y))
        self.offset = QPointF(x, y)

    def zoom_by(self, f, anchor=None):
        self.set_scale(self.scale * f, anchor)

    def fit(self):
        self.scale = self.fit_scale()
        self.offset = self._centered(self.scale)
        self.fitted = True
        self._update_info()
        self.update()

    def actual(self, anchor: QPointF = None):
        self.set_scale(self.actual_scale(), anchor)

    def at_actual(self) -> bool:
        return abs(self.scale - self.actual_scale()) < 1e-6

    def _update_info(self):
        pm = self.pm()
        multi = len(self.items) > 1
        for w in (self.b_prev, self.b_next, self.sep_nav):       # 只有一张图时不摆两个灰按钮
            w.setVisible(multi)
        self.b_prev.setEnabled(self.index > 0)
        self.b_next.setEnabled(self.index < len(self.items) - 1)
        if pm.isNull():
            self.info.setText("图片缺失")
            self._fit_bar()
            return
        pct = round(self.scale * self.dpr() * 100)
        txt = f"{pct}%"          # 像素尺寸挪进提示；1:1 由按钮的按下态表示
        self.info.setToolTip(f"{pm.width()} × {pm.height()}")
        if multi:
            txt = f"{self.index + 1}/{len(self.items)} · " + txt
        cap = self.cap()
        if cap is not None and cap.kind == "video" and self.frame is not None:
            from .video import frame_time
            txt += f" · {frame_time(cap.frame_times, self.frame, cap.fps):.1f}s"
        self.info.setText(txt)
        self.b_fit.setChecked(self.fitted)
        self.b_actual.setChecked(self.at_actual() and not self.fitted)   # 小图适应时恰好 100%：只亮一个
        self._fit_bar()

    def _fit_bar(self):
        """文字变长时工具条跟着变宽并保持居中（以前会把"200%"截成"200"）。
        信息区留出稳定的最小宽度，缩放时工具条不会左右跳。"""
        cap = self.cap()
        sample = ("88/88 · " if len(self.items) > 1 else "") + "800%" + \
            (" · 888.8s" if cap is not None and cap.kind == "video" else "")
        self.info.setMinimumWidth(self.info.fontMetrics().horizontalAdvance(sample) + 8)
        self.bar.adjustSize()
        self.bar.move((self.width() - self.bar.width()) // 2, 14)

    # ------------------------------------------------------------ 打开 / 关闭（同图过渡）
    def source_rect(self) -> QRectF:
        """当前这张图在画布上的缩略图位置（窗口坐标）。"""
        it = self.c.items.get(self.nid)
        if it is None or not self.items:
            return QRectF()
        sr = it.thumb_scene_rect(self.items[self.index][0])
        tl = self.c.view.mapFromScene(sr.topLeft())
        br = self.c.view.mapFromScene(sr.bottomRight())
        return QRectF(QPointF(self.c.view.mapTo(self.c, tl)), QPointF(self.c.view.mapTo(self.c, br)))

    def open(self, nid, att_index):
        n = self.c.store.nodes.get(nid)
        if n is None:
            return
        self.nid = nid
        self.items = [(i, a.capture_id) for i, a in enumerate(n.attachments)
                      if self.c.pixmap(a.capture_id) is not None and not self.c.pixmap(a.capture_id).isNull()]
        if not self.items:
            return
        self.index = next((k for k, (i, _c) in enumerate(self.items) if i == att_index), 0)
        self.setGeometry(self.c.rect())
        self._load_index()
        self.show()
        self.raise_()
        self.setFocus()
        self._transition(self.source_rect(), self.image_rect())

    def _load_index(self):
        cap = self.cap()
        it = self.c.items.get(self.nid)
        self.frame = None
        if cap is not None and cap.kind == "video":
            n = len(cap.frame_times) or 1
            self.frame = it.frame_of(self.items[self.index][0]) if it is not None else cap.poster_index
            self.slider.blockSignals(True)
            self.slider.setRange(0, n - 1)
            self.slider.setValue(self.frame)
            self.slider.blockSignals(False)
        self.slider.setVisible(cap is not None and cap.kind == "video")
        self._place()
        self.fit()

    def go(self, d):
        k = self.index + d
        if 0 <= k < len(self.items):
            self.index = k
            self._load_index()

    def _set_frame(self, v):
        self.frame = v
        self._update_info()
        self.update()

    def close_box(self):
        if not self.isVisible():
            return
        src = self.source_rect()
        if src.isValid() and QRectF(self.rect()).intersects(src):
            self._transition(self.image_rect(), src, self._finish_close)
        else:
            self._finish_close()

    def _finish_close(self):
        self._anim_rect = None
        self.hide()
        self.closed.emit()
        self.c.view.setFocus()

    def _transition(self, a: QRectF, b: QRectF, done=None):
        if self._anim is not None:
            self._anim.cancel()
            self._anim = None
        if not a.isValid() or not b.isValid():
            self._anim_rect = None
            if done:
                done()
            return

        def step(t):
            self._anim_rect = QRectF(a.x() + (b.x() - a.x()) * t, a.y() + (b.y() - a.y()) * t,
                                     a.width() + (b.width() - a.width()) * t, a.height() + (b.height() - a.height()) * t)
            self.update()

        def fin():
            self._anim_rect = None
            self._anim = None
            self.update()
            if done:
                done()

        self._anim_rect = a
        # 打开：快起慢停的放大（像 iOS 照片从缩略图展开）；关闭：稍快一点收回去
        opening = b.width() * b.height() >= a.width() * a.height()
        self._anim = motion.animate(("lightbox", id(self)), (self.ANIM_MS if opening else self.ANIM_MS * 0.8) / 1000,
                                    step, motion.SMOOTH, fin)
        if not self._anim.running:
            self._anim = None

    def finish_animation(self):
        """测试/截图用：立刻跳到过渡终点。"""
        if self._anim is not None:
            self._anim.finish()

    # ------------------------------------------------------------ 绘制与交互
    def _place(self):
        self._fit_bar()
        sw = max(200, min(640, self.width() - 160))
        self.slider.setGeometry((self.width() - sw) // 2, self.height() - 44, sw, 24)

    def resizeEvent(self, e):
        self._place()
        if self.fitted:
            self.fit()
        else:
            self._clamp()

    def paintEvent(self, e):
        p = QPainter(self)
        bg = QColor(theme.SCRIM)
        bg.setAlpha(236 if self._anim_rect is None else int(236 * 0.9))
        p.fillRect(self.rect(), bg)
        pm = self.pm()
        if pm.isNull():
            p.setPen(INK)
            p.drawText(self.rect(), Qt.AlignCenter, "图片缺失")
            return
        r = self._anim_rect if self._anim_rect is not None else self.image_rect()
        exact = self._anim_rect is None and self.at_actual()
        p.setRenderHint(QPainter.SmoothPixmapTransform, not exact)     # 1:1 时逐像素，不插值
        p.drawPixmap(r, pm, QRectF(pm.rect()))
        a = self.att()
        if a is not None and a.strokes:
            p.save()
            p.translate(r.topLeft())
            draw_strokes(p, a.strokes, r.width() / pm.width(), frame=self.frame)
            p.restore()

    def wheelEvent(self, e):
        self.zoom_by(1.0015 ** e.angleDelta().y(), QPointF(e.position()))

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._press = QPointF(e.position())
            if self.image_rect().contains(e.position()):
                self._pan = QPointF(e.position())
                self.setCursor(Qt.ClosedHandCursor)
        elif e.button() == Qt.RightButton:
            self.close_box()

    def mouseMoveEvent(self, e):
        if self._pan is not None:
            d = QPointF(e.position()) - self._pan
            self._pan = QPointF(e.position())
            self.offset += d
            self.fitted = False
            self._clamp()
            self.update()

    def mouseReleaseEvent(self, e):
        if e.button() != Qt.LeftButton:
            return
        moved = self._press is not None and (QPointF(e.position()) - self._press).manhattanLength() > CLICK_SLOP
        on_img = self.image_rect().contains(e.position())
        self._pan = None
        self._press = None
        self.unsetCursor()
        if not moved and not on_img:
            self.close_box()                    # 点图外的空白 = 关闭

    def mouseDoubleClickEvent(self, e):
        if self.at_actual() and not self.fitted:
            self.fit()
        else:
            self.actual(QPointF(e.position()))

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key_Escape:
            self.close_box()
        elif k in (Qt.Key_Plus, Qt.Key_Equal):
            self.zoom_by(1.25)
        elif k == Qt.Key_Minus:
            self.zoom_by(1 / 1.25)
        elif k in (Qt.Key_0, Qt.Key_F):
            self.fit()
        elif k == Qt.Key_1:
            self.actual()
        elif k == Qt.Key_Left:
            self.go(-1)
        elif k == Qt.Key_Right:
            self.go(1)
        else:
            super().keyPressEvent(e)


# =====================================================================================
# =====================================================================================
class CanvasOverlay(QWidget):
    request_gloss_view = Signal(str, str)   # capture_id, gloss_id
    request_settings = Signal()
    request_capture = Signal(str)           # capture | record | gloss：从画布直接开始，不用记快捷键
    toggle_middle = Signal(bool)
    request_session = Signal(str)           # 打开"Agent 会话"对话框（参数：预填的会话名，空 = 新建/选择）
    theme_chosen = Signal(str)              # 从画布菜单切换主题（App 负责应用并保存）

    # 用户可见的文字：工具条提示与"整理全部并重设形态"在两处菜单里共用
    TIP_CAPTURE = "框选屏幕上的一块，图跟着鼠标回到画布"
    TIP_RECORD = "框选后开始录屏，再按一次快捷键结束"
    TIP_GLOSS = "框选一块，标出可能看不懂的词"
    TIDY_SCALE = "整理全部并重设形态"
    TIDY_SCALE_TIP = "手动设的圆点 / 词条 / 卡片 / 展开都回到自动"
    LEAF_NO_FOLLOWUP = "一次性提问不能接着问：到会话末尾问，或者再问一次"

    def __init__(self, store, settings, client_fn, *, autosave=True):
        super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("说的道理")
        self.setObjectName("sdd-canvas")
        self.setAccessibleName("说的道理画布")
        self.store = store
        self.settings = settings
        self.client_fn = client_fn
        self.items: dict[str, NodeItem] = {}
        self._children = {}
        self._active_path = set()
        self._layout_moves = None
        self._pix: dict[str, QPixmap] = {}
        self._vcache: dict = {}
        self._readers: dict = {}
        self.selected_id = None
        self.active_id = None
        self.picked: set = set()   # 0.6.0 多选（Ctrl+单击 / Ctrl+拖选）：一起拖动、整理、改显示
        self._found_id = None       # 搜索结果临时展开，离开后恢复原来形态
        self.carry = None          # {"capture_id", "ghost"}
        self._tasks = {}
        self._dirty = set()
        self.sessions = None       # SessionManager（App 注入；没有时会话功能不可用）
        self._tidy_undo = None     # 上一次整理前的 {nid: (x, y, mode, w, h)}
        self._move_anim = None
        self._move_ids = set()
        self._move_callbacks = []
        self._fading_out = False   # 正在淡出（还没真的隐藏）
        self._flash_text = ""

        # 节点的设备坐标缓存放在 QPixmapCache 里，默认只有 10 MB：4K / 高 DPI 下一张展开的卡片就超了，
        # 超了就每帧重画（等于没缓存）。给 256 MB，按最近使用淘汰
        QPixmapCache.setCacheLimit(max(QPixmapCache.cacheLimit(), 256 * 1024))
        self.scene = Scene(self)
        self.view = View(self.scene, self)
        self.view.setParent(self)
        self.preview = Preview(self)
        self.scene.addItem(self.preview)
        self._preview_for = None
        self._formula_pos = None
        self._preview_timer = QTimer(self, singleShot=True, interval=PREVIEW_DELAY, timeout=self._show_preview)

        self.composer = Composer(self, settings.presets)
        self.composer.send.connect(self.on_send)
        self.composer.steer.connect(self.on_steer)
        self.composer.read.connect(lambda: self.selected_id and self.node_action(self.selected_id, "read"))
        self.composer.reask.connect(lambda: self.selected_id and self.refork(self.selected_id))
        self.composer.stop_leaf.connect(lambda: self.selected_id and self.stop_fork_node(self.selected_id))
        self.composer.to_tail.connect(self._leaf_to_tail)
        self.composer.revert_queue.connect(self._revert_queue_edit)
        self.composer.hide()
        self.edges: dict[str, EdgeItem] = {}      # 子节点 id -> 它和父节点之间的连线
        self._hot_edges: set[str] = set()         # GPU 视口里刚动过的连线：隐藏场景项，改由背景合并画
        self._edges_dirty = True
        self._items_rev = 0            # 节点集合 / 叠放变了的版本（合成器据此重排图层）
        self._edge_rev = 0             # 连线几何 / 颜色变了的版本
        self._edge_cool = QTimer(self, singleShot=True, interval=120, timeout=self._cool_edges)
        self._cfloat = None            # 移动中代替输入框的贴图（见 _float_composer）
        self._composer_side = 0
        self._float_timer = QTimer(self, singleShot=True, interval=self.FLOAT_SETTLE, timeout=self._settle_composer)
        self._tfloat = None            # 移动中代替工具条的贴图（软件视口，见 _float_toolbar）
        self._tfloat_timer = QTimer(self, singleShot=True, interval=self.FLOAT_SETTLE, timeout=self._settle_toolbar)
        self._input_meta = None
        self.composer.edit.textChanged.connect(self._remember_input)
        self.composer.edit.cursorPositionChanged.connect(self._remember_caret)
        self.composer.edit.selectionChanged.connect(self._remember_caret)
        self.composer.edit.textChanged.connect(self._refloat)
        self.composer.edit.cursorPositionChanged.connect(self._refloat)
        self.composer.ime.connect(lambda on: on and self._cfloat is not None and self._unfloat_now())

        self.history = HistoryPanel(self)
        self.history.open_gloss.connect(self._open_gloss_from_history)
        self.history.carry_capture.connect(self._carry_from_history)
        self.history.closed.connect(lambda: self.b_hist.setChecked(False))
        self.history.hide()

        self.toolbar = self._make_toolbar()
        self.finder = FindPanel(self)
        self.finder.chosen.connect(self._visit_result)
        QShortcut(QKeySequence.Find, self, activated=self.open_find)
        self.hint = QLabel(self)
        self.hint.setObjectName("sdd-canvas-hint")
        self.hint.setStyleSheet(theme.hint_css())
        self.hint.setContentsMargins(12, 0, 12, 0)
        self.hint.setTextFormat(Qt.PlainText)
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.hide()
        self.hint.setWordWrap(True)
        self.hint.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.lightbox = Lightbox(self)
        self._flash_timer = QTimer(self, singleShot=True, interval=4000, timeout=self._clear_flash)
        theme.subscribe(self._on_theme)

        self._save_task = None
        self._save_timer = QTimer(self, singleShot=True, interval=700, timeout=self._save_canvas) if autosave else None
        self._session_sync = QTimer(self, singleShot=True, interval=0, timeout=self.sync)
        self._flush = QTimer(self, singleShot=True, interval=FLUSH_MS, timeout=self._flush_dirty)
        self.math_pool = QThreadPool(self)
        self.math_pool.setMaxThreadCount(1)
        self._waiting = []
        self._anim = QTimer(self, interval=400, timeout=self._animate)
        self.sync()
        self._center_initial()

    def shutdown_typesetting(self):
        """在画布和 Qt 字体资源开始销毁前结束两种文档的排版。"""
        for item in self.items.values():
            item._cancel_math()
            item._reset_prompt_doc()
        # 取消的任务仍需走完投递，以便 Task 释放引用。排版线程不等待 UI 事件。
        self.math_pool.waitForDone()

    # ------------------------------------------------------------ 外壳
    def _make_toolbar(self):
        """右上角工具条：左边一组"开始"（截图/录屏/划线读屏），中间一组"看"（历史/全景/中键模式），
        右边是模型状态（短名 + 状态点，完整说明在提示里）、设置、隐藏。"""
        w = QWidget(self)
        w.setObjectName("panel")
        w.setAccessibleName("画布工具条")
        w.setAttribute(Qt.WA_StyledBackground)
        theme.styled(w)
        h = QHBoxLayout(w)
        h.setContentsMargins(4, 4, 4, 4)
        h.setSpacing(0)
        s = self.settings
        self.b_capture = IconButton("sdd-canvas-capture", "capture", "截图提问", self.TIP_CAPTURE, s.hotkey_capture)
        self.b_capture.clicked.connect(lambda: self.request_capture.emit("capture"))
        self.b_record = IconButton("sdd-canvas-record", "record", "录屏提问", self.TIP_RECORD, s.hotkey_record)
        self.b_record.clicked.connect(lambda: self.request_capture.emit("record"))
        self.b_read = IconButton("sdd-canvas-readscreen", "read", "划线读屏", self.TIP_GLOSS, s.hotkey_gloss)
        self.b_read.clicked.connect(lambda: self.request_capture.emit("gloss"))
        b_hist = IconButton("sdd-canvas-history", "history", "划线历史", "", "H", checkable=True)
        b_hist.toggled.connect(self.toggle_history)
        self.b_hist = b_hist
        self.b_find = IconButton("sdd-canvas-find", "search", "查找节点", "搜索提问与回答", "Ctrl+F")
        self.b_find.clicked.connect(self.open_find)
        self.b_fit = IconButton("sdd-canvas-fit", "fit", "全景", "显示全部节点", "F")
        self.b_fit.clicked.connect(self.fit_all)
        self.b_mid = IconButton("sdd-canvas-middle", "mouse", "中键截图模式",
                                "开启后，任何地方按住中键拖动 = 截图；单击中键不受影响", checkable=True)
        self.b_mid.setChecked(s.middle_drag)
        self.b_mid.toggled.connect(self.toggle_middle.emit)
        self.b_tidy = IconButton("sdd-canvas-tidy", "tidy", "一键整理", "Ctrl+Z 撤销")
        self.b_tidy.setPopupMode(QToolButton.InstantPopup)
        self.tidy_menu = QMenu(self.b_tidy)
        self.tidy_menu.setToolTipsVisible(True)
        theme.styled(self.tidy_menu, "menu")
        self.act_tidy = {}
        for key, label, sc in (("component", "整理这一块", "L"),
                               ("all", "整理全部", "Shift+L"),
                               ("scale", self.TIDY_SCALE, "Ctrl+Shift+L")):
            a = self.tidy_menu.addAction(icon("tidy"), f"{label}\t{sc}")
            a.setObjectName(f"sdd-tidy-{key}")
            a.triggered.connect(lambda _=False, k=key: self.tidy(k))
            self.act_tidy[key] = a
        self.act_tidy["component"].setToolTip("选中节点所在的那一块")
        self.act_tidy["scale"].setToolTip(self.TIDY_SCALE_TIP)
        self.tidy_menu.aboutToShow.connect(
            lambda: self.act_tidy["component"].setEnabled(bool(self.selected_id or self.active_id)))
        self.b_tidy.setMenu(self.tidy_menu)
        self.b_tidy.setStyleSheet("QToolButton::menu-indicator { image: none; width: 0; }")
        self.b_session = IconButton("sdd-canvas-session", "terminal", "Agent 会话",
                                    "新建或接入 tmux / psmux 里的 Claude Code、Codex")
        self.b_session.clicked.connect(lambda: self.request_session_at(None))
        self.provider_label = QToolButton()
        self.provider_label.setObjectName("sdd-canvas-provider")
        self.provider_label.setProperty("status", True)
        self.provider_label.setIconSize(QSize(12, 12))
        self.provider_label.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.provider_label.setFocusPolicy(Qt.StrongFocus)
        self.provider_label.setCursor(Qt.PointingHandCursor)
        self.provider_label.clicked.connect(self.request_settings.emit)
        self.b_settings = IconButton("sdd-canvas-settings", "settings", "设置")
        self.b_settings.clicked.connect(self.request_settings.emit)
        self.b_close = IconButton("sdd-canvas-close", "close", "隐藏画布", "", "Esc")
        self.b_close.clicked.connect(lambda: self.hide_canvas(animate=True))
        for group in ((self.b_capture, self.b_record, self.b_read, self.b_session),
                      (self.b_find, b_hist, self.b_fit, self.b_tidy, self.b_mid),
                      (self.provider_label, self.b_settings, self.b_close)):
            if h.count():
                h.addSpacing(2)
                h.addWidget(_sep())
                h.addSpacing(2)
            for button in group:
                h.addWidget(button)
        return w

    def provider_status(self):
        """(短名, 完整说明, 等级 ok|warn|err)。工具条只放短名，完整句子放提示和无障碍描述里。"""
        from .agents import REGISTRY
        p = self.settings.effective_provider
        if p in ("claude-cli", "codex-cli"):
            info = REGISTRY.infos.get(p.split("-")[0])
            short = {"claude-cli": "Claude", "codex-cli": "Codex"}[p]       # CLI / API 的区别写在提示里
            full = info.label() if info else p
            if self.settings.provider != p:
                full += " · 自动选择"
            level = "ok" if info is not None and info.usable else "err"
        elif p == "auto":
            short, full, level = "检测中", "正在检测本机 Claude/Codex CLI…", "warn"
        elif p == "mock":
            short, full, level = "演示", "离线演示模式 · 无 Key、未检测到已登录的 CLI，回答是假的", "warn"
        else:
            name = {"anthropic": "Claude API", "openai": "OpenAI 兼容接口"}.get(p, p)
            short = {"anthropic": "Claude", "openai": "OpenAI"}.get(p, p)
            full = f"{name} · {self.settings.chat_model}"
            level = "ok" if self.settings.key_for(p) or p == "openai" else "err"
        return short, full, level

    def update_provider_label(self):
        short, full, level = self.provider_status()
        col = {"ok": theme.OK, "warn": theme.GLOSS, "err": theme.DANGER}[level]
        b = self.provider_label
        b.setIcon(status_dot(col))
        b.setText(short)
        b.setToolTip(f"{full}\n点击打开设置")
        b.setAccessibleName(f"模型状态：{short}")
        b.setAccessibleDescription(full)
        b.setProperty("level", level)
        self._place_toolbar()

    def refresh_tips(self):
        """设置里改了快捷键后，工具条提示跟着变。"""
        from .icons import tooltip
        s = self.settings
        self.b_capture.setToolTip(tooltip("截图提问", self.TIP_CAPTURE, s.hotkey_capture))
        self.b_record.setToolTip(tooltip("录屏提问", self.TIP_RECORD, s.hotkey_record))
        self.b_read.setToolTip(tooltip("划线读屏", self.TIP_GLOSS, s.hotkey_gloss))
        self._update_hint()

    def _place_toolbar(self):
        # 先按标准尺寸排。空间不足时模型名留在提示里，极窄时才收紧图标间距。
        self._unfloat_toolbar()                   # 移动中正用贴图代替：先放回真的，再按新内容重排
        buttons = self.toolbar.findChildren(IconButton)
        available = self.width() - 32
        for button in buttons:
            button.setFixedSize(theme.BTN, theme.BTN)
        self.provider_label.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.toolbar.adjustSize()
        if self.toolbar.width() > available:
            self.provider_label.setToolButtonStyle(Qt.ToolButtonIconOnly)
            self.toolbar.adjustSize()
            excess = self.toolbar.width() - available
            if excess > 0:
                size = max(24, theme.BTN - math.ceil(excess / len(buttons)))
                for button in buttons:
                    button.setFixedSize(size, size)
                self.toolbar.adjustSize()
        margin = max(0, min(16, (self.width() - self.toolbar.width()) // 2))
        self.toolbar.move(self.width() - self.toolbar.width() - margin, 16)

    def resizeEvent(self, e):
        self.view.setGeometry(self.rect())
        self._place_toolbar()
        # 紧凑窗口：历史面板收窄，并让出工具条的位置（不叠在一起）
        hw = max(240, min(340, self.width() - self.toolbar.width() - 48))
        self.history.setFixedWidth(hw)
        top = 16 if hw + self.toolbar.width() + 48 <= self.width() else self.toolbar.geometry().bottom() + 8
        self.history.setFixedHeight(self.height() - top - 16)
        self.history.move(16, top)
        if self.finder.isVisible():
            self.finder.reposition()
        self._place_hint()
        if self.lightbox.isVisible():
            self.lightbox.setGeometry(self.rect())
        self.reposition_overlays()

    FADE_IN_S, FADE_OUT_S = 0.18, 0.13

    def _fade_window(self, to: float, dur: float, done=None):
        def step(e):
            self._set_opacity(motion.lerp(start, to, e))
            self.update()               # 半透明窗口的整体透明度要等下一次刷到屏幕上才生效
        start = self._opacity()
        motion.animate(("canvas-fade", id(self)), dur, step, motion.EASE_OUT, done)

    def _opacity(self) -> float:
        return self.view.fade if self.view.gpu else self.windowOpacity()

    def _set_opacity(self, o: float):
        """整个画布的不透明度（淡入淡出）。GPU 视口不用窗口不透明度：那会让 Qt 把窗口改回分层窗口（每帧显存读回，见
        winhooks.gpu_alpha_window），改成视口画完后整帧乘一个 alpha（GPU 上一次全屏填充），工具条等小部件用透明度效果。"""
        if not self.view.gpu:
            self.setWindowOpacity(o)
            return
        o = max(0.0, min(1.0, o))
        self.view.fade = o
        self.view.viewport().update()
        for w in (self.toolbar, self.hint, self.composer, self.history):
            eff = w.graphicsEffect()
            mine = getattr(w, "_sdd_fade_eff", None)
            if o >= 1.0:
                if eff is not None and eff is mine:
                    w.setGraphicsEffect(None)
                w._sdd_fade_eff = None
                continue
            if eff is None:
                from PySide6.QtWidgets import QGraphicsOpacityEffect
                eff = mine = QGraphicsOpacityEffect(w)
                w.setGraphicsEffect(eff)
                w._sdd_fade_eff = eff
            if eff is mine:
                eff.setOpacity(o)

    def show_canvas(self):
        fading_out = self._fading_out
        self._fading_out = False
        appear = (not self.isVisible() or fading_out) and motion.enabled()
        scr = screen_at_cursor()
        if not fading_out:
            self._pick_renderer(scr)
            self.setGeometry(self._canvas_rect(scr))
        self.update_provider_label()
        self._update_hint()
        if appear and not self.isVisible():
            self._set_opacity(0.0)
        self.show()
        self._update_animation_timer()
        if appear:
            self._fade_window(1.0, self.FADE_IN_S)
        else:
            motion.stop(("canvas-fade", id(self)))
            self._set_opacity(1.0)
        self._native_setup()
        if self.sessions is not None:
            # 回到画布：核对所有会话，并把在终端里进行的轮次接上
            self.sessions.active = True
            self.sessions.check_all()

    def _native_setup(self):
        """显示（或重建原生窗口）之后：窗口样式、不进截图、拿前台和焦点。"""
        if self.view.gpu:
            gpu_alpha_window(self.winId())
        exclude_from_capture(self.winId())
        motion.prefer_screen(self.screen())      # 帧时钟按画布所在的这块屏的刷新率走
        self.raise_()
        self.activateWindow()
        force_foreground(self.winId())
        self.reposition_overlays()
        if self.composer_shown():
            self.composer.edit.setFocus()
        else:
            self.view.setFocus()
        if self.view.gpu:
            QTimer.singleShot(0, self.view.check_gpu)
        QTimer.singleShot(50, self._log_gpu_route)
        wh = self.windowHandle()
        if wh is not None and getattr(self, "_screen_hooked", None) is not wh:
            self._screen_hooked = wh
            wh.screenChanged.connect(lambda _s: QTimer.singleShot(0, self._screen_moved))

    def _canvas_rect(self, scr):
        """画布窗口的位置。软件视口：整块屏。GPU 视口：底边少 1 个逻辑像素，窗口不正好盖满显示器。
        正好盖满整块屏、又拿着前台的 GL 窗口会被驱动 / DWM 当成全屏应用，改走独立翻转（不经 DWM 合成）：
        逐像素 alpha 被丢掉，用户看到的蒙版是不透明的；截屏 / 取色那一侧看到的又是另一回事（过淡或根本没有）。
        不抢前台、预先建好 HWND 的测试窗不会被这样提升，所以一直是对的。比屏幕大 1px 仍然盖满整块屏，不算数。"""
        g = scr.geometry()
        if self.view.gpu and g.height() > 1:
            g.setHeight(g.height() - 1)
        return g

    def _screen_moved(self):
        """画布被挪到了另一块屏上（拖到别的屏、程序改了位置）：按新屏重新选视口。"""
        if not self.isVisible() or self._fading_out:
            return
        if self._pick_renderer(self.screen()):
            self.setGeometry(self._canvas_rect(self.screen()))
            self.show()
            self._native_setup()

    def _pick_renderer(self, scr) -> bool:
        """按要去的那块屏选视口：0.9 合成器用 D3D11 按屏幕输出显卡选适配器（dxgi.select_for_screen），每块屏都走 GPU；
        SDD_COMPOSITOR=0 时退回 0.8 的 OpenGL 视口（只在 GL 那块显卡输出屏幕、也没实测过跑不动时用），否则软件。
        GPU → 软件时必须重建原生窗口：Qt 不会把已经是 OpenGL 表面的顶层窗口改回来，留着的话软件视口的每一帧
        还要经 GL 合成一遍。返回换了没有。"""
        if not gpu_wanted():
            return False
        key = scr.name() if scr is not None else ""
        view = self.view
        if compositor.wanted():
            idx, desc = dxgi.adapter_for_screen(scr)
            want = key not in view.gpu_slow and (idx is not None or screen_gpu_ok(scr))
            if want:
                if view.gpu and view.comp is not None and view.comp_adapter == idx:
                    return False
                if self.isVisible():
                    self.hide()
                motion.stop(("canvas-fade", id(self)))
                self._set_opacity(1.0)
                idx, desc = dxgi.select_for_screen(scr)       # 必须在创建 RHI 之前（含 SDD_COMPOSITOR_ADAPTER 覆盖）
                # QRhi 由顶层窗口的 backing store 持有，单换视口仍会沿用第一块显卡。
                if self.windowHandle() is not None:
                    if view.gpu:
                        view.set_gpu(False)
                    self.destroy()
                ok = view.rebuild_gpu() if view.gpu else view.set_gpu(True)
                if not ok:
                    if view.gpu:
                        view.set_gpu(False)
                    if self.windowHandle() is not None:
                        self.destroy()
                    try:
                        from . import diag
                        diag.log("canvas.renderer", screen=key, gpu=False, compositor=False)
                    except Exception:
                        pass
                    return True
                view.comp_adapter = idx
                view.comp_adapter_desc = desc
                try:
                    from . import diag
                    diag.log("canvas.renderer", screen=key, gpu=True, compositor=True,
                             adapter=desc, adapter_index=idx)
                except Exception:
                    pass
                return True
            if not view.gpu:
                return False
            if self.isVisible():
                self.hide()
            motion.stop(("canvas-fade", id(self)))
            self._set_opacity(1.0)
            view.set_gpu(False)
            if self.windowHandle() is not None:
                self.destroy()
            try:
                from . import diag
                diag.log("canvas.renderer", screen=key, gpu=False, compositor=False)
            except Exception:
                pass
            return True
        want = key not in view.gpu_slow and screen_gpu_ok(scr)
        if want == view.gpu:
            return False
        if self.isVisible():
            self.hide()
        motion.stop(("canvas-fade", id(self)))
        self._set_opacity(1.0)
        view.set_gpu(want)
        if not want and self.windowHandle() is not None:
            self.destroy()
        try:
            from . import diag
            diag.log("canvas.renderer", screen=key, gpu=view.gpu)
        except Exception:
            pass
        return True

    def _log_gpu_route(self):
        """诊断：画布所在屏幕由哪块显卡输出、GPU 视口用的是哪块显卡（两者不同 = 每帧跨显卡拷贝）。只记一次 / 每块屏一次。"""
        try:
            from . import diag
            from .winhooks import screen_adapter
            scr = self.screen()
            g = self.geometry()
            dpr = scr.devicePixelRatio() if scr is not None else 1.0
            key = scr.name() if scr is not None else ""
            seen = getattr(self, "_gpu_route_seen", set())
            if key in seen:
                return
            seen.add(key)
            self._gpu_route_seen = seen
            info = dict(screen=key, hz=scr.refreshRate() if scr else 0, dpr=dpr,
                        # Windows 上 Qt 的屏幕原点不缩放、尺寸按 DPR 缩放（见 winhooks.physical_to_logical）
                        adapter=screen_adapter(int(g.x() + g.width() * dpr / 2), int(g.y() + g.height() * dpr / 2)))
            # 渲染器名来自启动时的离屏探测（gl_renderer），不碰画布窗口的 GL 上下文
            info.update(gl=_GL_RENDERER or "", gpu=self.view.gpu, compositor=self.view.comp is not None,
                        adapter_index=self.view.comp_adapter, adapter_desc=self.view.comp_adapter_desc,
                        renderer=self.view.gpu_info())
            self.gpu_route = info
            diag.log("canvas.gpu_route", **info)
        except Exception:
            pass

    def hide_canvas(self, animate: bool = False):
        """animate=True：用户自己收起（Esc / 关闭键 / 快捷键）时淡出。程序为了截图而隐藏时必须立即消失（不截到自己）。"""
        if self.finder.isVisible():
            self.finder.dismiss()
        self.drop_preview(None)
        self.cancel_carry()
        self._anim.stop()
        self.view.stop_travel()
        self.view.stop_fling()
        self.view.stop_glide()
        self._unfloat_toolbar()
        if self.lightbox.isVisible():
            self.lightbox._finish_close()
        self._drop_empty_draft()
        if animate and motion.enabled() and self.isVisible() and not self._fading_out:
            self._fading_out = True

            def gone():
                if self._fading_out:
                    self._fading_out = False
                    self.hide()
                    self._set_opacity(1.0)
            self._fade_window(0.0, self.FADE_OUT_S, gone)
        elif not self._fading_out or not animate:
            self._fading_out = False
            motion.stop(("canvas-fade", id(self)))
            self.hide()
            self._set_opacity(1.0)
        if self.sessions is not None:
            self.sessions.active = False
        if self._save_timer is not None:
            self._save_timer.stop()
            self._save_canvas()

    def toggle(self):
        if self.isVisible() and self.isActiveWindow() and not self._fading_out:
            self.hide_canvas(animate=True)
        else:
            self.show_canvas()

    def keyPressEvent(self, e):
        k, mods = e.key(), e.modifiers()
        sel = self.selected_id
        if k == Qt.Key_Escape:
            if self.finder.isVisible():
                self.finder.dismiss()
            elif self.view.travel is not None:
                self.view.stop_travel()
            elif self.carry is not None:
                self.cancel_carry()
            elif self.picked:
                self.clear_picks()
            else:
                self.hide_canvas(animate=True)
        elif e.matches(QKeySequence.SelectAll) and not self.composer.edit.hasFocus():
            self.pick_many(list(self.items))
        elif e.matches(QKeySequence.Undo):
            if not self.undo_stroke():
                self.undo_tidy()
        elif e.matches(QKeySequence.Paste) and sel and self.composer.edit.isVisible():
            self.composer.edit.setFocus()
            self.composer.edit.paste()
        elif e.matches(QKeySequence.Find):
            self.open_find()
        elif k == Qt.Key_L and mods == (Qt.ControlModifier | Qt.ShiftModifier):
            self.tidy("scale")
        elif mods & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            # 编辑器或系统未消费的组合键不能触发画布的同名单键操作。
            super().keyPressEvent(e)
        elif k == Qt.Key_L:
            if mods & Qt.ShiftModifier:
                self.tidy("all")
            elif len(self.picked) > 1:
                self.tidy("selection")
            else:
                self.tidy("component")
        elif k == Qt.Key_Delete and sel and not self.picked:
            self.delete_node(sel)
        elif k in (Qt.Key_1, Qt.Key_2, Qt.Key_3, Qt.Key_4, Qt.Key_0) and (sel or self.picked) \
                and not (mods & Qt.ShiftModifier):
            m = {Qt.Key_1: "dot", Qt.Key_2: "card", Qt.Key_3: "open", Qt.Key_4: "prompt", Qt.Key_0: "auto"}[k]
            self._set_mode_many(self.picked or {sel}, m)
        elif k == Qt.Key_F:
            self.fit_all()
        elif k == Qt.Key_H:
            self.b_hist.toggle()
        elif k == Qt.Key_G and sel:
            self.node_action(sel, "read")
        elif k == Qt.Key_B and sel:
            self.node_action(sel, "branch")
        elif k == Qt.Key_T and sel and self.store.nodes[sel].session_id:
            self.node_action(sel, "terminal")
        elif k == Qt.Key_S and sel and self.store.nodes[sel].session_id:
            self.node_action(sel, "sync")
        elif k in (Qt.Key_Space, Qt.Key_Return) and sel and self.store.nodes[sel].attachments \
                and not self.composer.edit.hasFocus():
            self.open_lightbox(sel, 0)
        elif sel and self.composer.edit.isVisible() and not self.composer.edit.hasFocus() and e.text().strip():
            self.composer.edit.setFocus()
            self.composer.edit.insertPlainText(e.text())
        else:
            super().keyPressEvent(e)

    def _update_hint(self):
        """底部一行：只在有事要说时出现（游览、拿着图、刚做完的操作、多选、空画布），每次一句短话。"""
        if self.view.travel is not None and self.view.travel["active"]:
            self.hint.setText("箭头越长走得越快  ·  松开即停")
        elif self.carry is not None:
            tgt = self.carry.get("target")
            now = f"放下 = {tgt.drop_label()}" if tgt is not None else "放下 = 新话题"
            self.hint.setText(f"{now}  ·  右键 / Esc 取消")
        elif self._flash_text:
            self.hint.setText(self._flash_text)
        elif self.picked:
            # 选中已由描边表示，不再报数；只留键位
            self.hint.setText("L 整理  ·  0–4 形态  ·  Esc 取消")
        elif not self.store.nodes:
            s = self.settings
            keys = ((s.hotkey_capture, "截图提问"), (s.hotkey_record, "录屏提问"), (s.hotkey_gloss, "划线读屏"))
            self.hint.setText("  ·  ".join(f"{k} {name}" for k, name in keys if k))
        else:
            self.hint.setText("")
        self._place_hint()

    def _place_hint(self):
        # 让提示在浅色网页和深色终端上都可读。无文字时连同底板一起收起。
        text = self.hint.text()
        if not text:
            self.hint.hide()
            return
        fm = self.hint.fontMetrics()
        natural = max(fm.horizontalAdvance(line) for line in text.split("\n")) + 32
        w = min(natural, max(1, self.width() - 48))
        h = max(fm.height(), self.hint.heightForWidth(w)) + 16
        self.hint.setGeometry((self.width() - w) // 2, max(0, self.height() - 54 - h), w, h)
        self.hint.show()

    def flash(self, text: str, ms: int = 4500):
        """底部提示里显示一句话（整理结果、会话拒绝发送的原因……），过几秒消失。"""
        self._flash_text = text
        self._flash_timer.start(ms)
        self._update_hint()

    def _clear_flash(self):
        self._flash_text = ""
        self._update_hint()

    def _on_theme(self, name):
        """主题切换：自绘的部分（节点、连线、背景）重新排版和重画；样式表由 theme.apply 统一重设。"""
        self.hint.setStyleSheet(theme.hint_css())
        self._place_hint()
        self.preview._rev += 1               # 合成器里预览是缓存的贴图：换主题要重画
        for it in self.items.values():
            it._doc_key = None
            it.relayout()
        self.update_provider_label()
        self.reposition_overlays()
        self.view.bg_dirty()
        self.view.viewport().update()
        self.lightbox.update()

    # ------------------------------------------------------------ 数据同步
    def pixmap(self, cid):
        if cid not in self._pix:
            if cid not in self.store.captures:
                return None
            self._pix[cid] = QPixmap(self.store.capture_path(cid))
        return self._pix[cid]

    def video_frame(self, cid, idx):
        """录屏第 idx 帧（解码缓存，最多保留 120 帧）。"""
        key = (cid, idx)
        pm = self._vcache.get(key)
        if pm is None:
            try:
                from .video import AviReader
                rd = self._readers.get(cid)
                if rd is None:
                    rd = self._readers[cid] = AviReader(self.store.video_path(cid))
                pm = QPixmap()
                pm.loadFromData(rd.frame(idx), "JPG")
            except Exception:
                return None
            self._vcache[key] = pm
            if len(self._vcache) > 120:
                self._vcache.pop(next(iter(self._vcache)))
        return pm

    def sync(self):
        self._session_sync.stop()
        self._bind_composer()
        self._edges_dirty = True
        # 补历史时 Store 会移动已经在画布上的后续轮次。先结束旧位置的动画，再对齐现有卡片。
        topology_changed = self.items.keys() != self.store.nodes.keys()
        if topology_changed:
            self.finish_moves()
        changed = False
        for nid in list(self.items):
            if nid not in self.store.nodes:
                it = self.items.pop(nid)
                self.drop_preview(it)
                it._cancel_math()
                it._reset_prompt_doc()
                it._end_text_drag()
                self.scene.removeItem(it)
                changed = True
        for nid, n in self.store.nodes.items():
            if nid not in self.items:
                it = NodeItem(self, n)
                self.items[nid] = it
                self.scene.addItem(it)
                changed = True
            elif topology_changed:
                self.items[nid].setPos(n.x, n.y)
        if changed:
            self._items_rev += 1
        self.refresh_modes()
        self._update_animation_timer()
        self._update_hint()          # 空画布的快捷键提示：有了第一个节点（包括终端里来的轮次）就收起

    def refresh_modes(self, *, reposition=True, look_only=False):
        """重新确定每个节点的形态。look_only=True：这次只改了选中 / 当前路径，节点内容没变——
        形态没变的节点只看外观键，不再重算排版键；否则（数据同步后）还要检查内容要不要重排。"""
        children = self.store.child_index()
        if self._children != children:
            self._edges_dirty = True
            look_only = False
        self._children = children
        active = {n.id for n in self.store.path_to(self.active_id) if n.parent is not None}
        # 选中另一轮只会改变两条路径的差集。排版时收集尺寸、位置变化，最后统一刷新连线。
        moved = self._layout_moves = active ^ self._active_path
        self._active_path = active
        try:
            if look_only:
                for nid, it in self.items.items():
                    count = len(self._children.get(nid, ()))
                    if nid == self._found_id and nid == self.selected_id and it.node.status != DRAFT:
                        target = "open"
                    elif it.is_head():
                        target = "card"
                    else:
                        target = layout.resolve_mode(self.store, it.node, self.active_id, child_count=count)
                    if target != it.mode:
                        it.set_mode(target)          # 形态变了：重新排版并起过渡
                        continue
                    look = it._look_key()
                    if look != it._last_look:
                        it._last_look = look
                        it._look_update()            # 只换高亮 / 底板，正文快照留着
            else:
                for nid, it in self.items.items():
                    count = len(self._children.get(nid, ()))
                    if nid == self._found_id and nid == self.selected_id and it.node.status != DRAFT:
                        it.set_mode("open")
                    else:
                        it.set_mode(layout.resolve_mode(self.store, it.node, self.active_id, child_count=count))
            self._make_room()
        finally:
            self._layout_moves = None
        if reposition:
            self.reposition_overlays()
        self.view.bg_dirty(moved)

    def _make_room(self):
        """点开的节点把周围的节点挤开；缩回去以后它们回到原位（layout.make_room）。"""
        store = self.store
        a = self.active_id
        movers = []
        it = self.items.get(a) if a in store.nodes else None
        if it is not None and not it.is_head() and it.mode != layout.rest_mode(store, it.node):
            movers.append(a)
        movers += [nid for nid, it in self.items.items() if it.show_process and nid not in movers]   # 展开了过程
        displaced = any(n.meta.get("home") for n in store.nodes.values())
        if not movers and not displaced:      # 没东西展开、也没人还挤着：位置不会变（以前也会整张算一遍）
            return
        homes = {}
        for nid, n in store.nodes.items():
            h = n.meta.get("home")
            homes[nid] = (float(h[0]), float(h[1])) if h else (n.x, n.y)
        pinned = {}
        if a in store.nodes:
            if a in movers:
                movers.remove(a)
            movers.insert(0, a)
            pinned[a] = (store.nodes[a].x, store.nodes[a].y)     # 被点的节点就在原地展开，别人推不动它
        sizes = {nid: self._size_of(nid) for nid in homes}
        new = layout.make_room(homes, sizes.__getitem__, movers, pinned,
                               attached=layout.hangers(store, homes, self._children))
        changes = {}
        for nid, n in store.nodes.items():
            p = new.get(nid, homes[nid])
            if p != homes[nid]:
                n.meta["home"] = [homes[nid][0], homes[nid][1]]
            else:
                n.meta.pop("home", None)
            if p != (n.x, n.y):
                changes[nid] = p
        if changes:
            self._move_to(changes)
            self.request_save()

    def request_save(self):
        if self._save_timer is not None:
            self._save_timer.start()

    def _save_canvas(self):
        if self._save_task is not None:
            self.request_save()
            return
        snapshot = self.store.prepare_save()

        def done(_):
            self._save_task = None

        def failed(message):
            self._save_task = None
            self.flash(f"画布保存失败：{message}", 8000)

        self._save_task = run_task(lambda _: self.store.write_snapshot(snapshot), done, failed)

    def on_item_moved(self, moved=None):
        self.view.bg_dirty(moved)
        self.reposition_overlays()

    def on_active_path(self, nid):
        return nid in self._active_path

    def _flush_dirty(self):
        if self._dirty:
            t0 = time.perf_counter()
            for nid in list(self._dirty):
                if nid in self.items:
                    self.items[nid].relayout()
            self._dirty.clear()
            self.reposition_overlays()
            # 流式回答越长，每次整篇重排越贵（Markdown 解析 + 版面是 O(长度)）。按上次的耗时放宽刷新间隔，
            # 让流式输出最多占界面线程约 1/6，拖动、滚动、动画始终有余量；短回答仍是 60ms 一刷。
            cost = (time.perf_counter() - t0) * 1000
            self._flush.setInterval(int(max(FLUSH_MS, min(FLUSH_MAX_MS, cost * 6))))
        self._update_animation_timer()

    def _mark_dirty(self, nid):
        self._dirty.add(nid)
        if not self._flush.isActive():
            self._flush.start()

    def _update_animation_timer(self):
        self._waiting = [it for it in self.items.values()
                         if it.node.status in (PENDING, STREAMING) and not it.node.answer]
        if not self._waiting or not self.isVisible():
            self._anim.stop()
        elif not self._anim.isActive():
            self._resume_animation()

    def _visible_waiting(self):
        # 只有展开的回答区有动画。离开视口就停表，再次进入时由 paintEvent 唤醒。
        if not self.isVisible() or self._fading_out:
            return
        scene_rect = self.view.mapToScene(self.view.viewport().rect()).boundingRect()
        for it in self._waiting:
            if (it.split and it.isVisible() and it.node.status in (PENDING, STREAMING)
                    and not it.node.answer and scene_rect.intersects(it.mapRectToScene(it.answer_rect()))):
                yield it

    def _resume_animation(self):
        if any(self._visible_waiting()):
            self._anim.start()

    def _animate(self):
        active = False
        for it in self._visible_waiting():
            active = True
            it.update(it.answer_rect())
        if not active:
            self._anim.stop()

    # ------------------------------------------------------------ 选择与输入框
    def _remember_caret(self):
        if self._input_meta and self._input_meta.get("compose"):
            cursor = self.composer.edit.textCursor()
            caret = [cursor.anchor(), cursor.position()]
            if self._input_meta.get("caret") != caret:
                self._input_meta["caret"] = caret
                self.request_save()

    def _remember_input(self):
        """记住还没发送的文字，和节点的正式内容分开，避免把它带进下一轮上下文。"""
        if self._input_meta is None:
            return
        text = self.composer.edit.toPlainText()
        n = self.store.nodes.get(self.selected_id)
        queued = self.store.is_queued(n) and n.meta is self._input_meta
        was_editing = "compose" in self._input_meta
        original = n.prompt if queued else ""
        if text != original:
            self._input_meta["compose"] = text
        else:
            self._input_meta.pop("compose", None)
        if self._input_meta.get("compose"):
            self._remember_caret()
        else:
            self._input_meta.pop("caret", None)
        if queued and was_editing != ("compose" in n.meta):
            if n.id in self.items:
                self.items[n.id].relayout()
            self.reposition_overlays()
        self.request_save()

    def _bind_composer(self):
        # 普通问答按分支保存。会话里任何位置都接到同一个链尾，只有改排队消息时单独保存。
        n = self.store.nodes.get(self.selected_id)
        if n and n.session_id and not self.store.is_queued(n):
            ses = self.store.sessions.get(n.session_id)
            if ses:
                n = self.store.nodes.get(ses.root)
        meta = n.meta if n else None
        if meta is self._input_meta:
            return
        edit = self.composer.edit
        if self.composer.composing:
            QGuiApplication.inputMethod().commit()
        self._remember_caret()
        self._input_meta = None
        original = n.prompt if self.store.is_queued(n) else ""
        text = meta.get("compose", original) if meta is not None else ""
        if not isinstance(text, str):
            text = original
        if text or not edit.document().isEmpty() or edit.document().isUndoAvailable() or edit.document().isRedoAvailable():
            edit.setPlainText(text)
        if text:
            cursor = edit.textCursor()
            end = edit.document().characterCount() - 1
            caret = meta.get("caret")
            if not (isinstance(caret, (list, tuple)) and len(caret) == 2
                    and all(isinstance(i, int) and 0 <= i <= end for i in caret)):
                caret = (end, end)
            cursor.setPosition(caret[0])
            cursor.setPosition(caret[1], QTextCursor.KeepAnchor)
            edit.setTextCursor(cursor)
        self._input_meta = meta

    def select(self, nid, frame=True):
        """frame=True（程序选中：放下截图、分叉、去画布……）时，把节点和输入框一起摆进视图；
        鼠标点选时 frame=False，视图不动。"""
        prev = self.selected_id
        self.selected_id = nid
        self._bind_composer()
        if self._found_id != nid:
            self._found_id = None
        if prev and prev != nid:
            if prev in self.items:
                self.items[prev].clear_text_selection()
            self._drop_empty_draft(prev)
        if nid and self.store.nodes.get(nid) and self.store.nodes[nid].status != DRAFT:
            self.active_id = nid
        elif nid:
            self.active_id = nid
        self.refresh_modes(reposition=False, look_only=True)
        if nid:
            self._cfloat = None
            self.composer.show()
            self.composer.edit.setFocus()
            if frame:
                self.view.glide(lambda: self._frame_selected(nid, center=False))
        else:
            self._hide_composer()
        self.reposition_overlays()

    def _drop_empty_draft(self, nid=None):
        nid = nid or self.selected_id
        n = self.store.nodes.get(nid) if nid else None
        if n and n.status == DRAFT and not n.attachments and not n.prompt and not n.meta.get("compose"):
            self.store.delete_subtree(nid)
            if self.active_id == nid:
                self.active_id = n.parent
            self.sync()

    def reposition_overlays(self):
        self._float_toolbar()
        if self._layout_moves is not None or not self.composer_shown() or self.selected_id not in self.items:
            return
        it = self.items[self.selected_id]
        if self._cfloat is not None or self._moving():
            # 移动中：输入框是贴图，内容不会变——只算位置，不重排（fit / set_context 每次都要重新排版整个输入框）
            if self._float_composer(QPoint(*self._composer_pos(it, moving=True))):
                return
        n = it.node
        has_vid = any(self.store.captures.get(a.capture_id) is not None
                      and self.store.captures[a.capture_id].kind == "video" for a in n.attachments)
        ses = self.store.session_of(n.id)
        # 上下文一行只放"这次提问落在哪"和需要注意的状态；操作说明（圈画、换帧、回车 = 新分支……）放在提示里
        if ses is not None:
            from .sessions import state_message
            tail = self.store.session_tail(ses.id)
            busy = self.sessions is not None and self.sessions.busy(ses.id)
            after = f"「{preview_text(tail.prompt)[:12] or '会话开头'}」后"
            where = "接在末尾" if tail is n else f"接在末尾{after}"
            st = "上一轮还在等回答" if busy else state_message(ses.state)
            err = n.meta.get("error") if n.status == DRAFT else ""
            tip = f"{ses.provider_label} · {ses.session} · {where} · {st}" + (f" · 上次未发送：{err}" if err else "")
            parts = [ses.provider_label, ses.session]
            if tail is not n:
                parts.append(f"接在{after}")
            if not busy and ses.state not in ("idle", "checking", "busy"):
                # 空闲是常态、核对一闪而过、运行中由节点角标和「插话 / 排队」按钮表达：都不用说
                parts.append(state_message(ses.state))
            if err:
                parts.append(f"未发送：{err}")
            txt = " · ".join(parts)
            kind = "session"
        elif n.status == DRAFT:
            k = len(n.attachments)
            # 笔形图标已经说明"这是草稿"：只写图的张数；没图时不写字
            txt = f"{k} 张图" if k > 1 else ""
            tip = (f"草稿 · {k} 张图" if k else "新问题") + (" · 在图上拖动 = 圈画" if k else "") \
                + (" · 时间条上移动 = 换帧" if has_vid else "")
            kind = "draft"
        elif n.origin == "fork":
            src = n.meta.get("provider", "")
            src = {"claude": "Claude", "codex": "Codex"}.get(src, src or "Agent")
            how = "顺便问" if n.meta.get("mode", "btw") == "btw" and n.meta.get("provider") == "claude" else "分叉"
            txt = f"{src} · {how}"
            tip = f"{src} · {how} · 只有这一个回答，不能接着问"
            kind = "leaf"
        else:
            q = preview_text(n.prompt)[:24] or "这张图"
            txt = q                                    # 分叉图标已经说明"从这里分叉"
            tip = f"分叉自「{q}」 · 回车提问会成为新分支"
            kind = "branch"
        can_undo = n.status == DRAFT and any(a.strokes for a in n.attachments)
        running, waiting, why_not = False, False, ""
        if kind == "session" and self.sessions is not None:
            running = self.sessions.running_node(n.session_id) is not None
            waiting = busy or self.store.is_queued(tail) or bool(ses.queue_paused)
            why_not = self.sessions.steer_block(n.session_id) if running else ""
            if self.store.is_queued(n):
                txt = f"{ses.session} · 编辑排队"
                tip = "回车保存。修改期间，这一条和后面的消息都会等待。"
        self.composer.set_running(running, why_not, queued=self.store.is_queued(n), waiting=waiting)
        sid = n.meta.get("fork_of") if kind == "leaf" else ""
        self.composer.set_leaf(kind == "leaf", n.status == PENDING, bool(sid and sid in self.store.sessions))
        self.composer.fit(self.width() - 32)
        self.composer.set_context(kind, txt, bool(n.attachments) and kind != "leaf", can_undo, tip)
        pos = self._composer_pos(it)
        if self._float_composer(QPoint(*pos)):
            return
        self.composer.move(*pos)
        self.composer.raise_()

    # ---- GPU 视口下，输入框在视图 / 节点移动期间换成一张贴图（v0.8.0）。
    #      输入框是 CPU 画的小部件：它每挪一次，Qt 都要把窗口的软件层重新传给 GPU 再合成——Windows 4K 实测拖节点
    #      （选中节点带着输入框走）只有 32 帧/秒，平移 / 游览时没有输入框是 127～153。移动期间把它拍成一张图、
    #      画在 GPU 视口里跟着走（一张纹理，几乎不花时间），真的小部件先藏起来；停下 FLOAT_SETTLE 毫秒后换回真的，焦点也还回去。
    FLOAT_SETTLE = 90
    # 贴图代替期间，真的输入框**不藏起来**，而是停到视口外面（v0.8.1）：藏起来的小部件会把键盘焦点交给 Tab 链上的
    # 下一个按钮——Windows 实测缩放中打的字落到了 IconButton 上（0.7.0 打 ABC 得 ABC，0.8.0 得 AC）。
    # 停在外面它仍然可见、焦点不动、照常收字；挪一次之后就不再动，不会每帧触发软件层上传
    PARK = QPoint(-20000, -20000)

    def composer_shown(self) -> bool:
        return self.composer.isVisible() or self._cfloat is not None

    def _composer_parked(self) -> bool:
        return self.composer.pos() == self.PARK

    def _hide_composer(self):
        self._cfloat = None
        self.composer.hide()
        self.view.viewport().update()

    def _moving(self) -> bool:
        # 节点滑到新位置（整理 / 撤销）时选中节点也会跟着走：和拖动、平移一样，输入框和工具条用贴图跟手，
        # 不每帧挪真的软件小部件（Windows 上每次都会重新上传整层软件层）。
        return self.view.navigating() or self.view.item_drag or self._move_anim is not None

    def _float_composer(self, pos: QPoint) -> bool:
        if self.composer.composing:              # 输入法正在组字：候选窗要跟着真的光标，不换贴图
            if self._cfloat is not None:
                self._unfloat_now()
            return False
        refreshed = False
        if self._cfloat is None:
            # 软件视口同样受益（v0.9）：叠在视口上的输入框会随视口每帧重画，换成贴图后每帧只是一次贴图
            if not (self.composer.isVisible() and self._moving()):
                return False
            fw = QApplication.focusWidget()
            self._cfloat = {"pm": _grab_clear(self.composer), "focus": fw is not None and self.composer.isAncestorOf(fw)}
            self.composer.move(self.PARK)
        elif self.composer.isVisible() and not self._composer_parked():   # 别处又把它摆回来了：重新拍
            self._cfloat["pm"] = _grab_clear(self.composer)
            self.composer.move(self.PARK)
            refreshed = True
        f = self._cfloat
        old = f.get("pos")
        xf = self.view.viewportTransform()
        old_xf = f.get("xf")
        f["pos"], f["xf"] = pos, xf
        vp = self.view.viewport()
        if old is not None and old != pos and not refreshed and old_xf == xf:
            # 贴图只是挪了位置（视图没缩放/平移）：只重画旧、新两块，不把整屏（4K）标脏
            sz = f["pm"].deviceIndependentSize().toSize()
            vp.update(QRect(self.view.mapFrom(self, old), sz).adjusted(-1, -1, 1, 1))
            vp.update(QRect(self.view.mapFrom(self, pos), sz).adjusted(-1, -1, 1, 1))
        elif old is None or refreshed or old_xf != xf:
            vp.update()
        self._float_timer.start()
        return True

    def _refloat(self):
        """贴图代替期间输入框里的字 / 光标变了（缩放中接着打字）：重拍贴图，屏幕上马上看到新打的字。"""
        if self._cfloat is not None and self.composer.isVisible():
            self._cfloat["pm"] = _grab_clear(self.composer)
            self.view.viewport().update()

    def _unfloat_now(self):
        """立刻换回真的输入框（不等停稳）：输入法开始组字时用。"""
        f, self._cfloat = self._cfloat, None
        self._float_timer.stop()
        if f is not None and "pos" in f and self.composer.isVisible():
            self.composer.move(f["pos"])
            self.composer.raise_()
        QGuiApplication.inputMethod().update(Qt.ImQueryAll)
        self.view.viewport().update()

    def _settle_composer(self):
        f = self._cfloat
        if f is None:
            return
        if self._moving():
            self._float_timer.start()
            return
        self._cfloat = None
        if not self.selected_id or self.selected_id not in self.items or self.picked or self.carry is not None:
            if self._composer_parked():
                self.composer.hide()
            self.view.viewport().update()
            return
        self.composer.move(f["pos"])
        self.composer.show()
        self.composer.raise_()
        self.reposition_overlays()
        fw = QApplication.focusWidget()
        if f["focus"] and not (fw is not None and self.composer.isAncestorOf(fw)):
            self.composer.edit.setFocus()
        self.view.viewport().update()

    # ---- 软件视口下，工具条在视图移动期间也换成贴图（v0.9）。叠在视口上的小部件会随视口每帧重画：
    #      现场内屏平移时工具条十几个按钮每帧约 3ms。贴图画进视口只是一次贴图；真的工具条停在视口外，停稳后挪回来。
    #      GPU 视口不需要：那里的小部件是单独合成的，视口重画不会连带重画它们。
    def _float_toolbar(self):
        if self._tfloat is not None:
            self._tfloat_timer.start()
            return
        if self.view.gpu or not self.toolbar.isVisible() or not self._moving() or self.tidy_menu.isVisible():
            return
        fw = QApplication.focusWidget()
        if fw is not None and self.toolbar.isAncestorOf(fw):      # 正用键盘在工具条上走：保持真的按钮
            return
        if any(b.isDown() for b in self.toolbar.findChildren(QToolButton)):
            return
        self._tfloat = {"pm": _grab_clear(self.toolbar), "pos": self.toolbar.pos()}
        self.toolbar.move(self.PARK)
        self._tfloat_timer.start()

    def _settle_toolbar(self):
        if self._tfloat is None:
            return
        if self._moving():
            self._tfloat_timer.start()
            return
        self._unfloat_toolbar()

    def _unfloat_toolbar(self):
        f, self._tfloat = self._tfloat, None
        self._tfloat_timer.stop()
        if f is None:
            return
        self.toolbar.move(f["pos"])
        self.view.viewport().update(QRect(self.view.mapFrom(self, f["pos"]), f["pm"].deviceIndependentSize().toSize()))

    def paint_floating(self, p: QPainter):
        """View 画完之后调用：把工具条、输入框的贴图画在它们该在的位置（视口坐标）。"""
        t = self._tfloat
        if t is not None:
            p.drawPixmap(self.view.mapFrom(self, t["pos"]), t["pm"])
        f = self._cfloat
        if f is None or "pos" not in f:
            return
        p.drawPixmap(self.view.mapFrom(self, f["pos"]), f["pm"])

    def _composer_pos(self, it, moving=False):
        """输入框放在节点旁边，且**不盖住**节点：下方 → 右侧 → 上方 → 底部停靠。"""
        cw, ch = self.composer.width(), self.composer.height()
        W, H = self.width(), self.height()
        r = it.sceneBoundingRect()
        node = QRectF(self.view.mapFromScene(r.topLeft()), self.view.mapFromScene(r.bottomRight()))
        top_min = 8
        tb = QRectF(self.toolbar.geometry()).adjusted(-6, -6, 6, 6)

        def clamp_x(x):
            return int(min(max(8, x), W - cw - 8))

        cands = [(clamp_x(node.left() + 4), int(node.bottom() + 8)),
                 (int(node.right() + 12), int(max(top_min, node.top()))),
                 (clamp_x(node.left() + 4), int(node.top() - ch - 8))]
        # 手势过程中沿用原来的方位，避免贴图在邻居间来回跳。
        # 停稳后 _settle_composer 再按周围卡片的位置选一次。
        order = [0, 1, 2]
        if moving:
            order.remove(self._composer_side)
            order.insert(0, self._composer_side)
        fallback = None
        for side in order:
            x, y = cands[side]
            box = QRectF(x, y, cw, ch)
            if box.left() < 8 or box.top() < top_min or box.bottom() > H - 8 or box.right() > W - 8:
                continue
            if box.intersects(node) or box.intersects(tb):
                continue
            if moving:
                return x, y
            if fallback is None:
                fallback = (x, y)
                self._composer_side = side
            # 借用场景的空间索引，避免每一帧把所有节点的坐标换算到屏幕。
            nearby = self.view.items(box.toAlignedRect(), Qt.IntersectsItemBoundingRect)
            if not any(isinstance(o, NodeItem) and o is not it for o in nearby):
                self._composer_side = side
                return x, y
        return fallback or ((W - cw) // 2, H - ch - 16)

    # ------------------------------------------------------------ 多选
    def toggle_pick(self, nid):
        if nid in self.picked:
            self.picked.discard(nid)
        else:
            if not self.picked and self.selected_id and self.selected_id != nid and self.selected_id in self.items:
                self.picked.add(self.selected_id)        # 已经选中的那个也算进来（像文件管理器一样）
            self.picked.add(nid)
        self._picks_changed()

    def pick_many(self, ids):
        self.picked |= {i for i in ids if i in self.items}
        self._picks_changed()

    def clear_picks(self):
        if self.picked:
            self.picked.clear()
            self._picks_changed()

    def _picks_changed(self):
        if self.picked:
            self._hide_composer()                        # 多选时不往某一个节点上打字
        self.repaint_items()
        self._update_hint()

    def motion_resized(self, it, old: QSize):
        """节点外框变了（换形态、流式回答长高、整理重设形态）：外框平滑过渡。用户拖右下角调大小时跟手，不过渡。"""
        if not motion.enabled() or not self.isVisible():
            return
        if it._drag and it._drag[0] == "resize":
            return
        it.start_morph(old)

    SNAP_KEEP_PIXELS = 24_000_000      # 复用正文快照的内存上限（设备像素 × 4 字节 ≈ 96 MB）

    def _keep_snapshot(self, it, tiles):
        """记住刚用过的正文快照，下次只换高亮时直接复用；太多时先放掉最久没用的。"""
        keep = getattr(self, "_snap_keep", None)
        if keep is None:
            from collections import OrderedDict
            keep = self._snap_keep = OrderedDict()
            self._snap_px = 0
        px = tiles.width * tiles.height
        if px > self.SNAP_KEEP_PIXELS // 2:          # 单张就占一半预算（4K 下的超长卡片）：用完就放
            return
        nid = it.node.id
        old = keep.pop(nid, None)
        if old is not None:
            self._snap_px -= old[0]
        if len(keep) > 64:
            for k in [k for k, (_, v) in keep.items() if self.items.get(k) is not v]:
                self._snap_px -= keep.pop(k)[0]
        keep[nid] = (px, it)
        self._snap_px += px
        while self._snap_px > self.SNAP_KEEP_PIXELS and len(keep) > 1:
            _, (p, victim) = keep.popitem(last=False)
            self._snap_px -= p
            if self.items.get(victim.node.id) is victim and victim._morph_snap is not None:
                victim._morph_snap = None
                victim._snap_look = False            # 下次重画回到整张画（设备缓存里已有当前帧）

    def repaint_items(self):
        """画布状态变了（选中、多选、拿着图……）：只用重画底板和动态部件，正文快照还能用。"""
        for it in self.items.values():
            it._look_update()
        self.view.bg_dirty()                     # 当前路径的高亮可能变了

    def sync_edges(self, moved=None):
        """按现在的节点位置 / 形态 / 当前路径重算每条连线；没变的不动（缓存图留着），变了的重画，多的删、少的补。"""
        self.view.invalidate_pan()
        self._edges_dirty = False
        self.scene._zoom_edges = None
        self.scene._zoom_nodes = None
        self.scene._zoom_hot = None
        active = self._active_path
        link, acc = QColor(theme.LINK), theme.color("accent", 150)
        seen = set()
        items = self.items
        edges = self.edges
        pens = getattr(self, "_edge_pens", None)
        if pens is None:
            pens = self._edge_pens = {}
        # None 表示整屏更新。软件视口的连线是背景，Qt 不会自动标记它们的旧位置。
        damage = [] if moved is not None and not self.view.gpu else None
        if moved is not None:
            affected = set()
            kids = self._children
            for nid in moved:
                affected.add(nid)
                affected.update(kids.get(nid, ()))
            candidates = ((nid, items[nid]) for nid in affected if nid in items)
        else:
            candidates = items.items()
        cache = {}                  # 一次同步里父子都会用到：范围和挂点各算一次
        for nid, it in candidates:
            par = items.get(it.node.parent) if it.node.parent else None
            if par is None:
                continue
            seen.add(nid)
            pid = par.node.id
            pr = cache.get(pid)
            if pr is None:
                pr = cache[pid] = (par.sceneBoundingRect(), par.hub())
            ar, a = pr
            cr = cache.get(nid)
            if cr is None:
                cr = cache[nid] = (it.sceneBoundingRect(), it.hub())
            br_, b = cr
            on = nid in active
            sess, fork = bool(it.node.session_id), it.node.origin == "fork"
            col = acc if on else link
            key = (a.x(), a.y(), b.x(), b.y(), ar.top(), br_.top(), br_.left(), on, sess, fork, col.rgba())
            e = edges.get(nid)
            if e is None:
                e = edges[nid] = EdgeItem()
                if self.view._zooming_cache:
                    e.setCacheMode(QGraphicsItem.NoCache)
                e.setVisible(self.view.gpu and not self.view._zooming_cache)
                self.scene.addItem(e)
            if e.key == key:
                continue
            pk = (on, sess, fork, col.rgba())
            pen = pens.get(pk)
            if pen is None:
                pen = QPen(col, 1.8 if on else 1.2)
                pen.setCapStyle(Qt.RoundCap)
                pen.setJoinStyle(Qt.RoundJoin)
                if sess:                            # 会话链：略粗，表示"只能一条链"
                    pen.setWidthF(pen.widthF() + 0.5)
                elif fork:                          # 一次性分叉：短虚线，表示"分出去就结束了"
                    pen.setDashPattern([3.0, 3.0])
                pens[pk] = pen
            old = e._br
            start, segs = edge_segments(a, ar, b, br_)
            e.set_edge(key, edge_path_from(start, segs), pen, start=start, segs=segs)
            self._edge_rev += 1
            if damage is not None:
                damage.append(old.united(e._br))
            if e.hot_until:
                if self.view.gpu and not self.view._zooming_cache:
                    e.hide()                    # 热连线在背景里合并画：省掉每帧逐个 Python paint()
                    self._hot_edges.add(nid)
                    self.scene._zoom_hot = None
                if not self._edge_cool.isActive():
                    self._edge_cool.start()
        if moved is None:
            stale = self.edges.keys() - seen
            if stale:
                for nid in stale:
                    self.scene.removeItem(self.edges.pop(nid))
                    self._hot_edges.discard(nid)
                    self.scene._zoom_hot = None
                self._edge_rev += 1
        return damage

    def _cool_edges(self):
        """静止下来的连线换回缓存（缩放过程中不动，缩放结束时统一换回）。"""
        now, hot = time.perf_counter(), False
        zooming = self.view._zooming_cache
        for nid, e in self.edges.items():
            if not e.hot_until:
                continue
            if now < e.hot_until:
                hot = True
                continue
            e.hot_until = 0.0
            if nid in self._hot_edges:
                self._hot_edges.discard(nid)
                self.scene._zoom_hot = None
                if not zooming:
                    e.show()
                    e.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
            elif not zooming:
                e.setCacheMode(QGraphicsItem.DeviceCoordinateCache)
        if hot:
            self._edge_cool.start()

    def _set_mode_many(self, ids, mode):
        if self._found_id in ids:
            self._found_id = None
        for nid in list(ids):
            n = self.store.nodes.get(nid)
            if n is not None and n.origin != "session":
                n.mode = mode
                if mode == "auto":
                    n.meta.pop("form_locked", None)
        self.refresh_modes()
        self.request_save()

    # ------------------------------------------------------------ 悬停预览
    def want_preview(self, it, formula_pos=None):
        if self._preview_for is it and self._formula_pos == formula_pos:
            return
        self.drop_preview(None)
        self._preview_for = it
        self._formula_pos = formula_pos
        self._preview_timer.start()

    def drop_preview(self, it):
        if it is None or self._preview_for is it:
            self._preview_for = None
            self._formula_pos = None
            self._preview_timer.stop()
            self.preview.hide()

    def _show_preview(self):
        it = self._preview_for
        if it is None or it.node.id not in self.items or self.carry is not None:
            return
        if self._formula_pos is not None and it.split and self._formula_pos in it._answer_doc._sdd_wide_formulas:
            self.preview.show_formula(it, self._formula_pos)
        elif it.mode in ("dot", "prompt"):
            self.preview.show_for(it)

    def node_action(self, nid, key):
        """节点上的悬停动作 / 快捷键 / 输入框按钮共用的入口。"""
        n = self.store.nodes.get(nid)
        if n is None:
            return
        if n.session_id and key in ("branch", "continue"):
            # 会话是一条链：在会话里任何地方"接着问"都落到链尾（链尾是草稿就选中它，否则选中最后一轮）
            tail = self.store.session_tail(n.session_id)
            if tail is not None:
                self.select(tail.id)
                self.composer.edit.setFocus()
        elif key == "branch":
            if n.status == DRAFT:
                return
            if n.origin == "fork":
                self.flash(self.LEAF_NO_FOLLOWUP)
                return
            self.select(nid)
            self.composer.edit.setFocus()
        elif key == "terminal":
            self.open_session_terminal(n.session_id)
        elif key == "sync":
            self.sync_session(n.session_id)
        elif key == "read":
            if n.attachments:
                self.request_gloss_view.emit(n.attachments[0].capture_id, "")
        elif key in ("open", "card", "dot", "prompt"):
            self._set_mode(n, key)

    def undo_stroke(self) -> bool:
        n = self.store.nodes.get(self.selected_id or "")
        if n and n.status == DRAFT:
            for a in reversed(n.attachments):
                if a.strokes:
                    a.strokes.pop()
                    self.items[n.id].update()
                    self.request_save()
                    self.reposition_overlays()
                    return True
        return False

    # ------------------------------------------------------------ 提问
    def on_send(self, text):
        text = text.strip()
        nid = self.selected_id
        n = self.store.nodes.get(nid) if nid else None
        if n is None:
            return
        if n.session_id and self.store.is_queued(n):
            # 「保存」只更新这一条，即使新内容以 /btw 开头，也不能在编辑时另发问题。
            self.send_to_session(n, text)
            return
        btw = BTW_RE.match(text)
        if btw is not None:
            self.btw_from_composer(n, (btw.group(1) or "").strip())
            return
        if n.session_id:
            self.send_to_session(n, text)
            return
        if n.origin == "fork":
            self.flash(self.LEAF_NO_FOLLOWUP)
            return
        if n.status == DRAFT:
            if not text and not n.attachments:
                return
            n.prompt = text
            target = n
        else:
            if not text:
                return
            target = self.store.add_node(n.id, text)
        self.composer.edit.clear()
        self.ask(target)
        if target is not n:
            self.view.glide(lambda: self._frame_selected(target.id))

    def ask(self, n):
        old = self._tasks.pop(n.id, None)
        if old is not None:
            old.cancel()
        n.status = PENDING
        n.answer = ""
        self.selected_id = n.id
        self.active_id = n.id
        self.sync()
        self.items[n.id].relayout()
        self.reposition_overlays()
        self.request_save()
        ctx = layout.build_context(self.store, n.id, self.settings.max_context_images)
        client = self.client_fn()
        nid = n.id
        store, max_vf = self.store, int(self.settings.max_video_frames)

        def work(progress, cancel):
            # 在后台线程里抽帧/渲染圈画，长录屏也不卡界面
            turns = []
            for role, text, atts in ctx:
                if cancel():
                    return
                imgs = [im for a in atts for im in attachment_images(store, a, max_vf)]
                turns.append((role, text, imgs))
            if cancel():
                return
            self.last_turns = turns
            return client.stream(SYSTEM_CHAT, turns, progress, cancel=cancel)

        def on_delta(t):
            node = self.store.nodes.get(nid)
            if node:
                node.status = STREAMING
                node.answer += t
                self._mark_dirty(nid)

        def on_done(_):
            self._tasks.pop(nid, None)
            node = self.store.nodes.get(nid)
            if node:
                node.status = DONE
                self._mark_dirty(nid)
                self.refresh_modes()
                self.request_save()

        def on_fail(msg):
            self._tasks.pop(nid, None)
            node = self.store.nodes.get(nid)
            if node:
                node.status = ERROR
                node.answer = (node.answer + "\n\n" if node.answer else "") + f"**出错**：{msg}"
                self._mark_dirty(nid)
                self.request_save()

        self._tasks[nid] = run_task(work, on_done, on_fail, on_delta, with_cancel=True)

    def stop_answer(self, nid):
        """停止生成：取消任务（CLI 子进程随之被杀），已收到的部分保留。
        会话里的一轮：只是停止等待（不会打断终端里的 Agent）。"""
        n0 = self.store.nodes.get(nid)
        if n0 is not None and n0.session_id:
            if n0.status == PENDING and self.sessions is not None:
                self.sessions.stop_waiting(nid)
            return
        t = self._tasks.pop(nid, None)
        if t is not None:
            t.cancel()
        n = self.store.nodes.get(nid)
        if n and n.status in (PENDING, STREAMING):
            n.status = ERROR
            n.answer = (n.answer + "\n\n" if n.answer else "") + "（已停止）"
            self._mark_dirty(nid)
            self.request_save()

    def new_root_draft(self, capture_ids, at: QPointF = None):
        x, y = (at.x(), at.y()) if at is not None else (None, None)
        n = self.store.add_node(None, "", capture_ids, DRAFT, x, y)
        self.sync()
        self.select(n.id)
        return n

    # ------------------------------------------------------------ 跟随鼠标的图
    def start_carry(self, capture_id):
        self.cancel_carry()
        pm = self.pixmap(capture_id)
        ghost = QGraphicsPixmapItem(pm)
        z = self.view.transform().m11()
        s = min(1.0, 320 / max(1, pm.width()), 220 / max(1, pm.height())) / z
        ghost.setScale(s)
        ghost.setOpacity(0.85)
        ghost.setZValue(100)
        ghost.setOffset(-pm.width() / 2, -pm.height() / 2)
        self.scene.addItem(ghost)
        self.carry = {"capture_id": capture_id, "ghost": ghost, "target": None}
        self.repaint_items()                 # 拿着图时不显示悬停动作条（show_actions 看 carry）
        self.show_canvas()
        self._hide_composer()
        self.move_carry(self.view.mapToScene(self.view.mapFromGlobal(QCursor.pos())))
        self._update_hint()

    def _item_at_scene(self, sp):
        for it in self.scene.items(sp):
            if isinstance(it, NodeItem):
                return it
        return None

    def move_carry(self, sp):
        if not self.carry:
            return
        self.carry["ghost"].setPos(sp)
        tgt = self._item_at_scene(sp)
        if tgt is not self.carry["target"]:
            if self.carry["target"]:
                self.carry["target"].set_drop_hint(False)
            if tgt:
                tgt.set_drop_hint(True)
            self.carry["target"] = tgt
            self._update_hint()

    def drop_carry(self, sp):
        c = self.carry
        if not c:
            return
        cid = c["capture_id"]
        tgt = self._item_at_scene(sp)
        self.cancel_carry()
        from .store import Attachment
        if tgt is not None and tgt.node.origin == "fork":
            tgt = None                   # 一次性分叉不能接着问：放在它上面 = 新话题
        if tgt is None:
            pm = self.pixmap(cid)
            s = min(1.0, 420 / max(1, pm.width()))
            self.new_root_draft([cid], QPointF(sp.x() - pm.width() * s / 2, sp.y() - 40))
        elif tgt.node.session_id:
            # 会话：不管放在链上哪一轮，图都接到链尾（链尾是草稿 = 追加；否则新起一轮草稿）
            tail = self.store.session_tail(tgt.node.session_id)
            if tail.status == DRAFT:
                tail.attachments.append(Attachment(cid))
                d = tail
            else:
                d = self.store.add_node(tail.id, "", [cid], DRAFT, session_id=tail.session_id)
            self.sync()
            self.items[d.id].relayout()
            self.select(d.id)
        elif tgt.node.status == DRAFT:
            tgt.node.attachments.append(Attachment(cid))
            self.sync()
            tgt.relayout()
            self.select(tgt.node.id)
        else:
            n = self.store.add_node(tgt.node.id, "", [cid], DRAFT)
            if self.selected_id == tgt.node.id and tgt.node.meta.get("compose"):
                # 已经写了一半追问，又把图放到这个分支上：文字跟着图进入新草稿。
                n.meta["compose"] = tgt.node.meta.pop("compose")
                tgt.node.meta.pop("caret", None)
            self.sync()
            self.select(n.id)
        self.request_save()
        self._update_hint()

    def cancel_carry(self):
        if self.carry:
            if self.carry["target"]:
                self.carry["target"].set_drop_hint(False)
            self.scene.removeItem(self.carry["ghost"])
            self.carry = None
            self.repaint_items()
            self._update_hint()

    # ------------------------------------------------------------ 视图
    def _center_initial(self):
        nodes = sorted(self.store.nodes.values(), key=lambda n: n.created)
        if nodes:
            self.active_id = nodes[-1].id
            self.refresh_modes()
            self.center_on(nodes[-1].id)
        else:
            self.view.centerOn(0, 0)

    def center_on(self, nid):
        """居中显示节点；如果它带着输入框，节点和输入框作为一组摆放：二者都能看见、互不遮挡、不钻到工具条下。"""
        it = self.items.get(nid)
        if it:
            def go():
                if self.composer_shown() and self.selected_id == nid:
                    self._frame_selected(nid, center=True)
                else:
                    self.view.centerOn(it.sceneBoundingRect().center())
            self.view.glide(go)
            self.reposition_overlays()

    FRAME_MARGIN = 8
    FRAME_GAP = 8               # 与 _composer_pos 的"下方"候选一致：node.bottom + 8
    FRAME_MIN_ZOOM = 0.7        # 只差一点放不下时自动缩小，但不小于这个比例（再小就当作超大节点）

    def _node_view_rect(self, it) -> QRectF:
        r = it.sceneBoundingRect()
        return QRectF(QPointF(self.view.mapFromScene(r.topLeft())), QPointF(self.view.mapFromScene(r.bottomRight())))

    def _frame_plan(self, n: QRectF, center: bool):
        """给定节点当前在视口里的矩形，算出节点左上角应该去的位置 (x, y) 以及"节点 + 下方输入框"是否放得下。
        用输入框按当前宽度排版后的**实际高度**，并避开右上角工具条。"""
        W, H, m, gap = self.width(), self.height(), self.FRAME_MARGIN, self.FRAME_GAP
        cw, ch = self.composer.width(), self.composer.height()
        tb = QRectF(self.toolbar.geometry()).adjusted(-6, -6, 6, 6)    # 与 _composer_pos 用同一块禁区
        nw, nh = n.width(), n.height()
        x = (W - nw) / 2 if center else n.left()
        x = min(max(x, m), W - m - nw) if nw <= W - 2 * m else min(max(x, W - m - nw), m)
        cx = min(max(m, x + 4), W - cw - m)                             # 同 _composer_pos.clamp_x

        def top_limit(left, width):     # 与工具条在水平方向有重叠 → 顶边必须在工具条下面
            return tb.bottom() + 1 if left < tb.right() and left + width > tb.left() else m

        need = nh + gap + ch
        y_min = max(top_limit(x, nw), top_limit(cx, cw) - nh - gap) + 1     # 1px 余量：视口坐标取整
        y_max = H - m - need - 1
        if y_max >= y_min:
            y = (H - need) / 2 if center else n.top()
            return x, min(max(y, y_min), y_max), True
        # 真放不下（超大节点）：只保证节点顶部（标题与悬停动作）在工具条下方可见，其余交给平移/滚动/缩放
        top = top_limit(x, nw) + 1
        # 超高截图应尽可能露出正文；输入框的字体高度不应改变标题的落点。
        if center or nh > H - m - top:
            return x, top, False
        return x, min(max(top, n.top()), H - m - nh), False

    def _frame_selected(self, nid, center=False):
        """把选中节点和它的输入框摆进视图（放下截图 / 程序选中 / center_on 时调用；打字、流式回答、平移时不调用）。
        - 放得下：一次摆好，二者都完整可见、互不遮挡、都不在工具条下；不居中时只做最小移动；
        - 当前缩放下只差一点：缩小到刚好放下（不放大、不低于 FRAME_MIN_ZOOM）；
        - 超大节点：节点顶部对齐到工具条下方，输入框按 _composer_pos 的规则找位置。
        只移动视图，不改节点保存的位置和大小。"""
        it = self.items.get(nid)
        if it is None or not self.composer_shown() or self.width() <= 0 or self.height() <= 0:
            return
        self.reposition_overlays()          # composer.fit：按当前画布宽度得到最终宽高
        z = self.view.transform().m11()
        n = self._node_view_rect(it)
        x, y, fits = self._frame_plan(n, center)
        if not fits:
            sr = it.sceneBoundingRect()
            tb_bottom = self.toolbar.geometry().bottom() + 6 + 2
            m, gap, ch = self.FRAME_MARGIN, self.FRAME_GAP, self.composer.height()
            zt = min(z, (self.height() - m - gap - ch - tb_bottom - 2) / max(1.0, sr.height()),
                     (self.width() - 2 * m - 2) / max(1.0, sr.width()))
            if self.FRAME_MIN_ZOOM <= zt < z:
                self.view.scale(zt / z, zt / z)
                z = self.view.transform().m11()
                n = self._node_view_rect(it)
                x, y, fits = self._frame_plan(n, center)
        dx, dy = round(x - n.left()), round(y - n.top())
        if dx or dy:
            self.view.pan_by(dx, dy)
        self.reposition_overlays()

    def fit_all(self):
        if not self.items:
            return
        r = QRectF()
        for it in self.items.values():
            r = r.united(it.sceneBoundingRect())
        r.adjust(-80, -80, 80, 80)

        def go():
            self.view.fitInView(r, Qt.KeepAspectRatio)
            if self.view.transform().m11() > 1:
                self.view.resetTransform()
                self.view.centerOn(r.center())
        self.view.glide(go)
        self.reposition_overlays()

    def open_find(self):
        if self.lightbox.isVisible() or self.carry is not None:
            return
        if self.finder.isVisible() and self.b_find.hasFocus():
            self.finder.dismiss()
            return
        self.drop_preview(None)
        it = self.items.get(self.selected_id)
        text = it.selected_text().strip() if it is not None else ""
        self.finder.open(text if len(text) <= 120 and "\n" not in text else "")

    def _visit_result(self, nid, query):
        if nid not in self.items:
            return
        self.b_hist.setChecked(False)
        self.clear_picks()
        self._found_id = nid
        self.select(nid, frame=False)
        it = self.items[nid]
        if query and it.split:
            it.highlight_match(query)

        def frame():
            if self.view.transform().m11() < 1.0:
                self.view.resetTransform()
            self._frame_selected(nid, center=True)

        self.view.glide(frame)
        self.reposition_overlays()

    def toggle_history(self, on):
        if on:
            if self.finder.isVisible():
                self.finder.dismiss()
            self.history.refresh(self.store, self.pixmap)
            self.history.show()
            self.history.raise_()
            motion.fade_in(self.history, 0.28, dx=-20)    # 从左边滑进来
        else:
            self.history.hide()

    def _open_gloss_from_history(self, gid):
        g = self.store.glosses.get(gid)
        if g:
            self.request_gloss_view.emit(g.capture_id, gid)

    def _carry_from_history(self, cid):
        self.b_hist.setChecked(False)
        self.start_carry(cid)

    # ------------------------------------------------------------ 节点菜单
    def picked_menu(self, screen_pos):
        """多选时在其中一个上右键：对选中的这些一起操作。"""
        m = QMenu(self)
        m.setObjectName("sdd-picked-menu")
        m.setStyleSheet(theme.MENU_CSS)
        acts = {}
        m.setToolTipsVisible(True)
        acts[m.addAction(icon("tidy"), "整理选中\tL")] = lambda: self.tidy("selection")
        sub = m.addMenu(icon("card"), "显示为")
        sub.setStyleSheet(theme.MENU_CSS)
        for mode, label, ic, key in MODE_CHOICES:
            acts[sub.addAction(icon(ic), f"{label}\t{key}")] = (lambda mode=mode: self._set_mode_many(self.picked, mode))
        a = m.addAction(icon("lock"), "锁定形态")
        a.setObjectName("sdd-lock-forms")
        a.setToolTip("整理并重设形态时保持现在的形态和尺寸，位置照样整理")
        acts[a] = lambda: self.lock_forms(self.picked, True)
        if any(layout.is_locked(self.store.nodes[i]) for i in self.picked if i in self.store.nodes):
            a = m.addAction(icon("unlock"), "解除锁定")
            a.setObjectName("sdd-unlock-forms")
            acts[a] = lambda: self.lock_forms(self.picked, False)
        m.addSeparator()
        acts[m.addAction(icon("close"), "取消选择\tEsc")] = self.clear_picks
        a = self.exec_menu(m, screen_pos)
        if a in acts:
            acts[a]()

    def node_menu(self, item: NodeItem, screen_pos):
        n = item.node
        m = QMenu(self)
        m.setStyleSheet(theme.MENU_CSS)
        m.setToolTipsVisible(True)           # 菜单项只写动作，补充说明悬停可见
        acts = {}
        selected = item.selected_text()
        if selected:
            acts[m.addAction(icon("copy"), "复制所选文字\tCtrl+C")] = lambda: QApplication.clipboard().setText(selected)
            m.addSeparator()
        if n.session_id:
            self._session_menu_items(m, acts, n)
            if n.origin == "session":
                a = self.exec_menu(m, screen_pos)
                if a in acts:
                    acts[a]()
                return
        elif n.status != DRAFT and n.origin != "fork":
            acts[m.addAction(icon("branch"), "分叉提问\tB")] = lambda: self.node_action(n.id, "branch")
        if n.attachments:
            acts[m.addAction(icon("read"), "划线读图\tG")] = lambda: self.node_action(n.id, "read")
        sub = m.addMenu(icon("card"), "显示为")
        sub.setStyleSheet(theme.MENU_CSS)
        for k, label, ic, key in MODE_CHOICES:
            a = sub.addAction(icon(ic), f"{label}\t{key}")
            a.setCheckable(True)
            a.setChecked(n.mode == k)
            acts[a] = (lambda k=k: self._set_mode(n, k))
        if self.lockable(n):
            locked = layout.is_locked(n)
            a = m.addAction(icon("unlock" if locked else "lock"), "解除锁定" if locked else "锁定形态")
            a.setObjectName("sdd-lock-form")
            a.setToolTip("整理并重设形态时保持现在的形态和尺寸，位置照样整理")
            acts[a] = (lambda on=not locked: self.lock_forms([n.id], on))
        vids = [a.capture_id for a in n.attachments
                if self.store.captures.get(a.capture_id) and self.store.captures[a.capture_id].kind == "video"]
        if vids:
            from .app import open_path
            acts[m.addAction(icon("play"), "用播放器打开录屏")] = lambda: open_path(self.store.video_path(vids[0]))
        if n.answer:
            acts[m.addAction(icon("copy"), "复制回答")] = lambda: QApplication.clipboard().setText(n.answer)
        if n.origin == "fork":
            if n.status in (DONE, ERROR) and self.sessions is not None:
                acts[m.addAction(icon("retry"), "再问一次")] = lambda: self.refork(n.id)
            if n.status == PENDING and self.sessions is not None:
                acts[m.addAction(icon("stop"), "停止")] = lambda: self.stop_fork_node(n.id)
        elif not n.session_id:
            if n.status in (DONE, ERROR):
                acts[m.addAction(icon("retry"), "重新回答")] = lambda: self.ask(n)
            if n.status in (PENDING, STREAMING):
                acts[m.addAction(icon("stop"), "停止回答")] = lambda: self.stop_answer(n.id)
        m.addSeparator()
        kids = len(self.store.children(n.id))
        if n.session_id:
            label = "从画布移除这一轮" + ("及之后的轮次" if kids else "") + "\tDelete"
        else:
            label = ("删除整支" if kids else "删除") + "\tDelete"     # 连带分叉：一个词说清，不报数
        a = m.addAction(icon("trash", theme.DANGER), label)
        if n.session_id:
            a.setToolTip("终端里的对话记录不变")
        acts[a] = lambda: self.delete_node(n.id)
        a = self.exec_menu(m, screen_pos)
        if a in acts:
            acts[a]()

    @staticmethod
    def exec_menu(m, pos):
        """弹出菜单并返回选中的动作（测试替换这一个函数即可，不会真的弹出阻塞的菜单）。"""
        return m.exec(pos)

    def _set_mode(self, n, k):
        if self._found_id == n.id:
            self._found_id = None
        n.mode = k
        if k == "auto":
            n.meta.pop("form_locked", None)         # 回到自动 = 解除锁定
        self.refresh_modes()
        self.request_save()

    def lockable(self, n) -> bool:
        """会话头（固定卡片）、草稿和排队的消息（还会变）不能锁形态。"""
        return n is not None and n.origin != "session" and n.status != DRAFT

    def lock_forms(self, ids, on: bool):
        """锁定形态：整理并重设形态时保持现在的静止形态（圆点 / 提示词条 / 卡片 / 展开）和尺寸，位置照样整理。
        点它仍会临时展开，点别处回到锁定的形态。"""
        k = 0
        for nid in list(ids):
            n = self.store.nodes.get(nid)
            if not self.lockable(n):
                continue
            if on:
                if n.mode == "auto":
                    n.mode = layout.rest_mode(self.store, n)
                n.meta["form_locked"] = True
            else:
                n.meta.pop("form_locked", None)
            k += 1
            if nid in self.items:
                self.items[nid].update()
        if not k:
            self.flash("草稿、排队的消息和会话头不能锁定形态")
            return
        self.refresh_modes()
        self.flash((f"已锁定 {k} 个节点的形态 · 整理时只改位置" if on else f"已解除 {k} 个节点的形态锁定"))
        self.request_save()

    def delete_node(self, nid):
        n = self.store.nodes.get(nid)
        if not n:
            return
        parent = n.parent
        if n.origin == "session":
            # 会话头：把整条会话从画布移除（终端里的会话照常存在，可以重新接入）
            tn = self.sessions._turn_node.get(n.session_id) if self.sessions is not None else None
            if tn:
                self.sessions.stop_waiting(tn)
            self.store.remove_session(n.session_id)
            self._after_delete(parent)
            return
        if self.store.is_queued(n):
            # 排队的消息：只拿掉这一条，后面排着的接上来（不是"连同之后的轮次一起删"）
            self.store.unlink(nid)
            self._after_delete(parent)
            return
        stack = [nid]
        ses = self.store.sessions.get(n.session_id) if n.session_id else None
        keep = []
        if ses is not None:
            # 删掉的是正在进行 / 已经答完的轮次：后面排着的消息留下，接到删掉那一轮的前面
            if n in self.store.session_chain(ses.id):
                keep = self.store.queue_of(ses.id)
                for q in keep:
                    self.store.nodes.pop(q.id, None)
        kids = self.store.child_index()
        seen = set()
        while stack:  # 删除分支前先停掉其中正在进行的回答
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            self.stop_answer(cur)
            if self.sessions is not None:
                self.sessions.stop_fork(cur)
            cn = self.store.nodes.get(cur)
            if ses is not None and cn is not None and cn.session_id == ses.id:
                tid, ti = cn.meta.get("tid"), cn.meta.get("tindex")
                if tid and isinstance(ti, int) and ti >= 0:
                    ses.skipped_turns.setdefault(tid, []).append(ti)
                elif cn.meta.get("key") and cn.meta["key"] not in ses.skip_keys:
                    ses.skip_keys.append(cn.meta["key"])
            stack.extend(kids.get(cur, ()))
        self.store.delete_subtree(nid)
        prev = parent
        for q in keep:
            if prev is None or prev not in self.store.nodes:
                break
            q.parent = prev
            self.store.nodes[q.id] = q
            prev = q.id
        if keep:
            self.flash(f"排队的 {len(keep)} 条消息留着")
        self._after_delete(parent)

    def move_queued(self, nid, step: int):
        """排队的消息往前 / 往后挪一位：只交换内容，链不动。"""
        n = self.store.nodes.get(nid)
        if not self.store.is_queued(n):
            return
        q = self.store.queue_of(n.session_id)
        i = q.index(n)
        j = i + step
        if not 0 <= j < len(q):
            return
        self.store.swap_content(q[i], q[j])
        for x in (q[i], q[j]):
            if x.id in self.items:
                self.items[x.id].relayout()
                self.items[x.id].update()
        self.selected_id = self.active_id = q[j].id
        self._bind_composer()
        self.refresh_modes()
        self.request_save()

    def _after_delete(self, parent):
        if self.selected_id and self.selected_id not in self.store.nodes:
            self.selected_id = None
            self._hide_composer()
        if self.active_id and self.active_id not in self.store.nodes:
            self.active_id = parent
        self.sync()
        self.request_save()

    # ------------------------------------------------------------ 灯箱 / 右键 / 菜单键
    def open_lightbox(self, nid, att_index=0):
        if nid in self.store.nodes:
            self.lightbox.open(nid, att_index)

    def right_click(self, item, view_pos, global_pos):
        """右键单击（没有拖动）：草稿图上有圈画 = 撤销一笔（0.3 起的习惯）；节点 = 节点菜单；空白 = 画布菜单。"""
        if item is not None:
            if item.node.status == DRAFT:
                hit = item._img_at(item.mapFromScene(self.view.mapToScene(view_pos)))
                if hit and item.node.attachments[hit[0]].strokes:
                    item.undo_last_stroke(hit[0])
                    self.request_save()
                    self.reposition_overlays()
                    return
            if item.node.id in self.picked and len(self.picked) > 1:
                self.picked_menu(global_pos)
            else:
                self.node_menu(item, global_pos)
        else:
            self.canvas_menu(global_pos, self.view.mapToScene(view_pos))

    def keyboard_menu(self):
        it = self.items.get(self.selected_id) if self.selected_id else None
        if it is not None:
            r = it.sceneBoundingRect()
            self.node_menu(it, self.view.viewport().mapToGlobal(self.view.mapFromScene(r.topLeft() + QPointF(24, 24))))
        else:
            c = self.view.viewport().rect().center()
            self.canvas_menu(self.view.viewport().mapToGlobal(c), self.view.mapToScene(c))

    def canvas_menu(self, global_pos, scene_pos):
        """空白处右键：这里接入 Agent 会话、整理、全景、主题。"""
        m = QMenu(self)
        m.setObjectName("sdd-canvas-menu")
        m.setStyleSheet(theme.MENU_CSS)
        m.setToolTipsVisible(True)
        acts = {}
        acts[m.addAction(icon("terminal"), "接入 Agent 会话…")] = lambda: self.request_session_at(scene_pos)
        a = m.addAction(icon("branch"), "顺便问一句…")
        a.setToolTip("从本机的 Claude Code / Codex 对话记录里选一段，问一句；不需要终端")
        a.setObjectName("sdd-canvas-btw-record")
        a.setEnabled(self.sessions is not None)
        acts[a] = lambda: self.fork_record(scene_pos)
        m.addSeparator()
        sel = self.selected_id or self.active_id
        if len(self.picked) > 1:
            acts[m.addAction(icon("tidy"), "整理选中\tL")] = lambda: self.tidy("selection")
            acts[m.addAction(icon("close"), "取消选择\tEsc")] = self.clear_picks
        a = m.addAction(icon("tidy"), "整理这一块\tL")
        a.setEnabled(bool(sel and sel in self.store.nodes))
        acts[a] = lambda: self.tidy("component")
        acts[m.addAction(icon("tidy"), "整理全部\tShift+L")] = lambda: self.tidy("all")
        a = m.addAction(icon("tidy"), f"{self.TIDY_SCALE}\tCtrl+Shift+L")
        a.setToolTip(self.TIDY_SCALE_TIP)
        acts[a] = lambda: self.tidy("scale")
        if self._tidy_undo:
            acts[m.addAction(icon("undo"), "撤销整理\tCtrl+Z")] = self.undo_tidy
        acts[m.addAction(icon("fit"), "全景\tF")] = self.fit_all
        sub = m.addMenu(icon("palette"), "主题")
        sub.setStyleSheet(theme.MENU_CSS)
        for name in theme.names():
            ta = sub.addAction(status_dot(QColor(theme.THEMES[name]["accent"])), theme.label(name))
            ta.setCheckable(True)
            ta.setChecked(name == theme.NAME)
            acts[ta] = (lambda nm=name: self.theme_chosen.emit(nm))
        a = self.exec_menu(m, global_pos)
        if a in acts:
            acts[a]()

    # ------------------------------------------------------------ Agent 会话
    def set_sessions(self, mgr):
        """App 注入会话管理器。会话的状态变化 / 回答写入 / 给用户的话 都回到画布上。"""
        self.sessions = mgr
        mgr.changed.connect(self._on_session_changed)
        mgr.node_changed.connect(self._on_session_node)
        mgr.notice.connect(self.flash)
        mgr.progress.connect(self._on_progress)

    def _on_progress(self, nid):
        """进行中这一轮的最新进展：只重画这个节点（进展区高度固定，不重新排版、不挤动周围）。
        这一轮刚结束（进展清掉、过程收起）时节点大小会变，交给 node_changed 那条路重新排版。"""
        it = self.items.get(nid)
        if it is not None:
            it.update()
            if self.preview.isVisible() and self.preview.node is not None and self.preview.node.id == nid:
                self.preview.show_for(it)

    def _on_session_changed(self, sid):
        # 一次核对中的 node_changed 都已发完。此时一并提交到画布，
        # 让同一事件中紧接着执行的定位和追问能找到刚同步的节点。
        if self._session_sync.isActive():
            self.sync()
            return
        ses = self.store.sessions.get(sid)
        if ses is not None and ses.root in self.items:
            self.items[ses.root].update()
        self.reposition_overlays()
        self.request_save()

    def _on_session_node(self, nid):
        # 导入和追赶历史会在一次事件中逐条通知。等这一批全部到齐再刷新画布。
        if not self._session_sync.isActive():
            self._session_sync.start()
        self.request_save()

    _spawn_at = None

    def request_session_at(self, scene_pos=None):
        """打开"Agent 会话"对话框；scene_pos = 会话头放在哪（空白处右键的位置）。"""
        self._spawn_at = scene_pos
        self.request_session.emit("")

    def place_session_head(self, head):
        """对话框建好 / 接入会话之后：会话头放到右键的位置（或默认位置），选中链尾，输入框就绪。"""
        if self._spawn_at is not None:
            head.x, head.y = self._spawn_at.x() - 40, self._spawn_at.y() - 30
            self._spawn_at = None
        self.sync()
        it = self.items.get(head.id)
        if it is not None:
            it.setPos(head.x, head.y)
        tail = self.store.session_tail(head.session_id) or head
        self.select(tail.id)
        self.request_save()

    def on_steer(self, text):
        """输入框里的「插话」：Agent 答完之前把这句送进正在进行的那一轮。不新建节点，记在那一轮上。
        Agent 刚好答完了（不忙了）：改成普通的发送 / 排队，不丢这句话。"""
        text = text.strip()
        n = self.store.nodes.get(self.selected_id or "")
        if n is None or not n.session_id or self.sessions is None or not text:
            return
        sid = n.session_id
        if BTW_RE.match(text):
            self.btw_from_composer(n, (BTW_RE.match(text).group(1) or "").strip())
            return
        why = self.sessions.steer_block(sid)
        if why:
            self.flash(f"不能插话：{why}")
            return
        source = self._input_meta
        self.composer.edit.clear()
        self.flash("正在插话…")

        def fail(why, state):
            if (state == "idle" and sid in self.store.sessions and source is not None
                    and source is self._input_meta and not source.get("compose")):
                # 还没往终端里打字，Agent 就已经答完了：这句话照常发出 / 排队（不丢）
                self.flash("Agent 刚答完，这句改成正常发送")
                self.send_to_session(self.store.nodes[self.store.sessions[sid].root], text)
                return
            if state != "pasted" and source is not None and not source.get("compose"):
                if source is self._input_meta:
                    self.composer.edit.setPlainText(text)
                else:
                    source["compose"] = text
                    self.request_save()
            self.flash(f"没有插话：{why}", 8000)
        self.sessions.steer(sid, text, done=lambda _r: (self.sync(), self.request_save()), fail=fail)

    def _revert_queue_edit(self):
        n = self.store.nodes.get(self.selected_id)
        if self.store.is_queued(n):
            self._finish_queue_edit(n)

    def _finish_queue_edit(self, n):
        n.meta.pop("compose", None)
        n.meta.pop("caret", None)
        self.store.changed("node", n)
        if n.id in self.items:
            self.items[n.id].relayout()
        if self.selected_id == n.id:
            self.select(self.store.settled_tail(n.session_id).id, frame=False)
        self.request_save()

    def send_to_session(self, n, text: str):
        """会话里的"提问"：永远落到链尾。链尾是草稿 → 用它；否则在链尾新起一轮。然后显式提交给 Agent。"""
        ses = self.store.sessions.get(n.session_id)
        if ses is None or self.sessions is None:
            self.flash("会话功能不可用")
            return
        tail = self.store.session_tail(ses.id)
        if tail is None:
            return
        settled = self.store.settled_tail(ses.id)
        queue = self.store.queue_of(ses.id)
        if self.store.is_queued(n):
            # 选中的是一条排队的消息：回车 = 改它的文字（还没发出去，随时可以改）
            if not text and not n.attachments:
                self.flash("请填写问题，或撤销修改以保留原消息")
                return
            n.prompt = text
            self._finish_queue_edit(n)
            self.flash("已修改这条排队的消息")
            return
        if self.sessions.busy(ses.id) or (settled is not None and settled.status == PENDING) or queue:
            self.enqueue_to_session(ses, text)
            return
        if tail.status == DRAFT:
            if text:
                tail.prompt = text
            if not tail.prompt and not tail.attachments:
                return
            target = tail
        else:
            if not text:
                return
            target = self.store.add_node(tail.id, text, (), DRAFT, session_id=ses.id)
        self.composer.edit.clear()
        reveal = target.id != self.selected_id
        self.selected_id = self.active_id = target.id
        self.sync()
        self.sessions.submit(target)
        self.refresh_modes()
        if reveal:
            self.view.glide(lambda: self._frame_selected(target.id))
        self.request_save()

    def enqueue_to_session(self, ses, text: str):
        """Agent 还在答：这条消息排到队尾，上一轮（以及前面排着的）答完后自动发出，发出的那条就是下一轮。
        链尾已经有一个普通草稿（比如放了图）：把它连同这次的文字一起排进去。"""
        tail = self.store.session_tail(ses.id)
        if tail.status == DRAFT and not self.store.is_queued(tail):
            if text:
                tail.prompt = text
            if not tail.prompt and not tail.attachments:
                return
            target = tail
        else:
            if not text:
                self.flash("Agent 还在答，答完会自动发送排队的消息")
                return
            target = self.store.add_node(tail.id, text, (), DRAFT, session_id=ses.id)
        target.meta["queue"] = {"at": time.time()}
        target.meta.pop("error", None)
        if self.selected_id == target.id:
            # 图片草稿本身变成了队尾。继续输入应该新排一条，不能悄悄改写刚排好的图文。
            self.selected_id = self.active_id = self.store.settled_tail(ses.id).id
        self.composer.edit.clear()
        self.store.changed("node", target)
        k = len(self.store.queue_of(ses.id))
        self.sync()
        # 选中不跟过去：接着打字回车就是再排一条（选中排着的那条再回车才是改它）
        self.refresh_modes()
        self.reposition_overlays()
        why = getattr(ses, "queue_paused", "")
        self.flash(f"已排队 #{k}" + (f" · 队列暂停中：{why}，右键「继续发送」" if why else ""))
        self.request_save()
        if self.sessions is not None and not self.sessions.busy(ses.id):
            self.sessions.check(ses.id)        # 其实已经空闲了：核对一下，空闲就按顺序发出

    def open_session_terminal(self, sid):
        if not sid or self.sessions is None:
            return
        ses = self.store.sessions.get(sid)
        name = ses.session if ses else ""
        self.flash(f"正在打开「{name}」的终端…")

        def done(r):
            if r.get("ok"):
                self.flash(f"已在外部终端接上「{name}」")
                return
            # 没能确认接上：不假装成功。把命令放进剪贴板，用户在任意终端里粘贴即可
            if r.get("command"):
                QApplication.clipboard().setText(r["command"])
            if r.get("ok") is None:
                self.flash(f"没能确认终端接上了「{name}」 · 没看到窗口的话，接入命令已复制：{r['command']}", 12000)
            else:
                why = "；".join(w for _a, w in r.get("tried", [])) or "没有可用的终端程序"
                self.flash(f"没能接上「{name}」（{why}） · 接入命令已复制，粘贴到任意终端运行：{r['command']}", 12000)

        self.sessions.open_terminal_async(sid, done, lambda msg: self.flash(f"打不开终端：{msg}"))

    def attach_replacement(self, sid):
        """窗格里换了一个 Agent 进程：把它接成新的一条链，放在旧链头的下方；旧链留作历史。"""
        ses = self.store.sessions.get(sid)
        if ses is None or self.sessions is None:
            return
        old = self.store.nodes.get(ses.root)

        def done(head):
            if old is not None and head.id != old.id:
                head.x, head.y = old.x, old.y + self._size_of(old.id)[1] + 48
            self.sync()
            self.select(head.id)
            self.flash(f"已把现在的 {ses.provider_label} 接成新链，旧链留作历史")
            self.request_save()
        self.sessions.attach_replacement(sid, done, lambda msg: self.flash(f"接入失败：{msg}"))

    def import_session_history(self, sid):
        """画布上已有的链：从 Agent 保存的会话记录（或终端回滚）里选一个起点，把链上最早一轮之前的轮次补进来。"""
        if not sid or self.sessions is None:
            return
        self.flash("正在读取历史…")

        def done(res):
            rows = res["rows"]
            if not rows:
                self.flash("没有更早的轮次")
                return
            from .session_dialog import HistoryStartPicker
            dialog = theme.Dialog(self)
            dialog.setObjectName("sdd-import-history")
            dialog.setWindowTitle("补入更早的历史")
            theme.styled(dialog, "dialog")
            dialog.setMinimumWidth(480)
            layout = dialog.chrome("补入更早的历史")
            source = "Agent 会话记录" if res["source"] == "transcript" else "终端回滚"
            count = QLabel(f"{len(rows)} 轮")
            count.setProperty("role", "meta")
            count.setToolTip(f"来自{source}")
            dialog.head_row.insertWidget(1, count)
            if res.get("note"):
                note = QLabel(res["note"])
                note.setWordWrap(True)
                note.setProperty("role", "meta")
                layout.addWidget(note)
            picker = HistoryStartPicker()
            picker.load(dict(res, existing=True))
            layout.addWidget(picker)
            buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            accept = buttons.button(QDialogButtonBox.Ok)
            accept.setText("补入")
            buttons.button(QDialogButtonBox.Cancel).setText("取消")
            picker.combo.currentIndexChanged.connect(lambda: accept.setEnabled(
                picker.combo.currentData() is not None and picker.combo.currentData() >= 0))
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if not dialog.exec():
                return
            start = picker.combo.currentData()
            if start is None or start < 0:
                return
            self.sessions.import_history(sid, start, lambda _nodes: (self.sync(), self.request_save()), preview=res)
        self.sessions.history_for(sid, done, lambda msg: self.flash(f"读不到历史：{msg}"))

    def restart_session_colored(self, sid):
        ses = self.store.sessions.get(sid)
        if ses is None or self.sessions is None:
            return
        resume = "claude --resume" if ses.provider == "claude" else "codex resume"
        if not theme.confirm(self, "以彩色重新启动",
                             f"结束窗格「{ses.target}」里的 {ses.provider_label}，用 {resume} 接着同一段对话重启。",
                             ok="重新启动",
                             detail="不再带 NO_COLOR；原命令里的模型等参数会保留，跳过权限的参数不会带上。"):
            return
        self.flash(f"正在重新启动 {ses.provider_label}…")
        self.sessions.restart_colored(sid)

    def sync_session(self, sid):
        if not sid or self.sessions is None:
            return
        from .sessions import state_message

        def then(s):
            self.flash(f"{s.provider_label} · {s.session}：{state_message(s.state, s.state_detail)}")
        ses = self.store.sessions.get(sid)
        if ses is not None and not self.sessions.busy(sid):
            ses.aligned = ""         # 手动同步：链上的节点和记录重新逐轮对齐（补全回答、补上漏掉的轮次）
        self.sessions.check(sid, then=then)

    def _session_menu_items(self, m, acts, n):
        sid = n.session_id
        busy = self.sessions is not None and self.sessions.busy(sid)
        tail = self.store.session_tail(sid)
        ses = self.store.sessions.get(sid)
        if ses is not None and ses.state == "replaced":
            # 窗格里已经不是接入时的那个 Agent 进程：由用户决定，画布不猜
            a = m.addAction(icon("terminal"), "把现在的 Agent 接成新链（推荐）")
            a.setToolTip("旧链保留为历史，不再发送")
            a.setObjectName("sdd-session-attach-new")
            acts[a] = lambda: self.attach_replacement(sid)
            a = m.addAction(icon("sync"), "仍是同一段对话，继续用这条链")
            a.setToolTip("例如在窗格里用 resume 恢复了这段对话")
            a.setObjectName("sdd-session-rebind")
            acts[a] = lambda: self.sessions.rebind(sid)
            m.addSeparator()
        acts[m.addAction(icon("ask"), "在末尾接着问\tB")] = lambda: self.node_action(n.id, "continue")
        acts[m.addAction(icon("terminal"), "在外部终端打开\tT")] = lambda: self.open_session_terminal(sid)
        a = m.addAction(icon("sync"), "同步\tS")
        a.setToolTip("接上在终端里进行的轮次")
        acts[a] = lambda: self.sync_session(sid)
        a = m.addAction(icon("branch"), "顺便问一句…")
        a.setToolTip("一次性提问，只有一个回答，不影响终端里的对话")
        a.setObjectName("sdd-session-fork")
        a.setEnabled(ses is not None and ses.provider in ("claude", "codex"))
        acts[a] = lambda: self.fork_session(sid)
        a = m.addAction(icon("history"), "导入更早的历史…")
        a.setObjectName("sdd-session-import-history")
        a.setEnabled(not busy)
        acts[a] = lambda: self.import_session_history(sid)
        a = m.addAction(icon("palette"), "以彩色重新启动…")
        a.setToolTip("在同一个窗格里接着同一段对话重启 Agent，去掉 NO_COLOR")
        a.setObjectName("sdd-session-restart-color")
        a.setEnabled(not busy)
        acts[a] = lambda: self.restart_session_colored(sid)
        if n.status == PENDING and busy:
            a = m.addAction(icon("stop"), "停止等待")
            a.setToolTip("不会打断终端里的 Agent")
            acts[a] = lambda: self.stop_answer(n.id)
        queue = self.store.queue_of(sid)
        if n is tail and n.status == DRAFT and not self.store.is_queued(n) and (n.prompt or n.attachments):
            acts[m.addAction(icon("send"), "排队发送" if (busy or queue) else "发送这一轮")] = \
                lambda: self.send_to_session(n, "")
        if queue and ses is not None and ses.queue_paused and (n.origin == "session" or self.store.is_queued(n)):
            a = m.addAction(icon("send"), f"继续发送排队的 {len(queue)} 条消息")
            a.setToolTip(f"暂停原因：{ses.queue_paused}")
            a.setObjectName("sdd-queue-resume")
            acts[a] = lambda: self.sessions.resume_queue(sid)
        if self.store.is_queued(n):
            i = queue.index(n)
            if i > 0:
                a = m.addAction("往前排")
                a.setObjectName("sdd-queue-up")
                acts[a] = lambda: self.move_queued(n.id, -1)
            if i < len(queue) - 1:
                a = m.addAction("往后排")
                a.setObjectName("sdd-queue-down")
                acts[a] = lambda: self.move_queued(n.id, 1)
            a = m.addAction(icon("trash", theme.DANGER), "取消排队（删掉这条）")
            a.setObjectName("sdd-queue-cancel")
            acts[a] = lambda: self.delete_node(n.id)
        m.addSeparator()
        if n.origin == "session":
            a = m.addAction(icon("trash", theme.DANGER), "从画布移除会话\tDelete")
            a.setToolTip("终端里的会话照常运行，可以重新接入")
            acts[a] = lambda: self.delete_node(n.id)

    # ------------------------------------------------------------ 顺便问 / 一次性分叉（0.6.1：不需要终端）
    def _exec_fork_dialog(self, dlg, what: str) -> bool:
        """弹出顺便问对话框。弹出后记一次窗口状态（可见 / 在屏幕内 / 已激活），关掉时记结果——
        Windows 上"点了没反应"时，靠这几行就能分清是对话框没出来、没被确认，还是后面出了错。"""
        from . import diag

        def shown(ev):
            if dlg.isVisible():
                diag.log(ev, what=what, **diag.window_state(dlg))
        QTimer.singleShot(0, lambda: shown("btw.dialog.shown"))          # exec 的事件循环一开始：刚显示
        QTimer.singleShot(600, lambda: shown("btw.dialog.later"))        # 过一会儿：有没有被激活、拿到焦点
        diag.log("btw.dialog.open", what=what)
        ok = bool(dlg.exec())
        text, mode = dlg.result_value()
        rec = dlg.record()
        diag.log("btw.dialog.closed", what=what, accepted=ok, chars=len(text), mode=mode,
                 records=len(dlg.records), picked=(f"{rec.provider}:{rec.session_id[:8]}" if rec is not None else "-"),
                 ok_enabled=dlg.ok_btn.isEnabled())
        return ok

    def ask_fork_text(self, ses):
        """问用户要问什么、怎么问。返回 (问题, 方式) 或 ""（取消）。测试替换这一个函数即可（也可以只返回问题文字）。"""
        dlg = ForkDialog(self, ses.provider, f"{ses.provider_label} · {ses.session}")
        return dlg.result_value() if self._exec_fork_dialog(dlg, "session") else ""

    def open_record_dialog(self):
        """对话框马上出现，本机记录在工作线程里读、读到一条显示一条（界面线程不等）。返回 (对话框, 读取任务)。"""
        from . import transcripts
        from .config import data_dir
        from .qtutil import run_task
        dlg = ForkDialog(self, "", "", records=None)
        found = []
        index = os.path.join(data_dir(), "record_index.json")

        def work(progress, cancel):
            import inspect

            def each(info):
                found.append(info)
                progress(str(len(found) - 1))
            fn = transcripts.recent_records
            try:
                accepts_index = "index" in inspect.signature(fn).parameters
            except (TypeError, ValueError):
                accepts_index = False
            if accepts_index:
                return len(fn(transcripts.PICK_LIMIT, each=each, cancel=cancel, index=index))
            return len(fn(transcripts.PICK_LIMIT, each=each, cancel=cancel))

        def fail(msg):
            dlg.loaded(-1, msg)
        task = run_task(work, lambda n: dlg.loaded(n), fail, lambda i: dlg.add_record(found[int(i)]), with_cancel=True)
        dlg.finished.connect(lambda _r: task.cancel())
        return dlg, task

    def ask_fork_record(self):
        """选一段本机的对话并输入问题。返回 (RecordInfo, 问题, 方式) 或 None。测试替换这一个函数即可。"""
        dlg, _task = self.open_record_dialog()
        if not self._exec_fork_dialog(dlg, "record"):
            return None
        text, mode = dlg.result_value()
        rec = dlg.record()
        return (rec, text, mode) if rec is not None and text else None

    @staticmethod
    def _fork_choice(got):
        if isinstance(got, (tuple, list)):
            text, mode = (list(got) + ["btw"])[:2]
        else:
            text, mode = got or "", "btw"
        return (text or "").strip(), (mode if mode in ("btw", "fork") else "btw")

    def _fork_slot(self, parent):
        """新叶子放在哪：父节点下方、已有分叉叶子的下面。"""
        pit = self.items.get(parent.id)
        ph = pit._size.height() if pit is not None else 120
        kids = [c for c in self.store.children(parent.id) if c.origin == "fork"]
        y = max([parent.y + ph] + [c.y + (self.items[c.id]._size.height() if c.id in self.items else 120)
                                   for c in kids]) + layout.HANG_GAP
        return parent.x + layout.INDENT, y

    def _start_fork(self, n, sid=""):
        self.sync()
        self.sessions.fork_once(sid, n.id)
        self.select(n.id, frame=True)
        self.request_save()
        return n

    def fork_session(self, sid, text=None, mode=None):
        return self._fork_guard("session", self._fork_session, sid, text, mode)

    def fork_record(self, scene_pos=None, choice=None):
        """不需要终端：选一段本机的 Claude Code / Codex 对话，顺便问一句。结果是画布上一个独立的叶子。"""
        return self._fork_guard("record", self._fork_record, scene_pos, choice)

    def _fork_guard(self, what, fn, *args):
        """顺便问的入口：任何一步出错都写日志并在画布上说出来，不再"点了没反应"。"""
        from . import diag
        try:
            n = fn(*args)
        except Exception as e:
            diag.exception("btw.error", e, what=what)
            self.flash(f"顺便问没能开始：{e}"[:120])
            return None
        diag.log("btw.node", what=what, node=n.id if n is not None else "-",
                 provider=n.meta.get("provider", "") if n is not None else "",
                 mode=n.meta.get("mode", "") if n is not None else "")
        return n

    def _fork_session(self, sid, text=None, mode=None):
        ses = self.store.sessions.get(sid)
        if ses is None or self.sessions is None:
            return None
        if text is None:
            text, picked = self._fork_choice(self.ask_fork_text(ses))
            mode = mode or picked
        text, mode = (text or "").strip(), (mode if mode in ("btw", "fork") else "btw")
        if not text:
            return None
        chain = self.store.session_chain(sid)
        parent = next((n for n in reversed(chain) if n.status in (DONE, ERROR) or n.origin == "session"), chain[0])
        x, y = self._fork_slot(parent)
        n = self.store.add_node(parent.id, text, (), PENDING, x, y, origin="fork")
        # 记下会话 id 和目录：画布上的会话被移除后，「再问一次」照样能从本机记录问
        n.meta = {"fork_of": sid, "provider": ses.provider, "mode": mode,
                  "transcript_id": ses.transcript_id, "workdir": ses.workdir}
        return self._start_fork(n, sid)

    def _fork_record(self, scene_pos=None, choice=None):
        if self.sessions is None:
            return None
        choice = choice if choice is not None else self.ask_fork_record()
        if not choice:
            return None
        rec, text, mode = choice
        text = (text or "").strip()
        if not text:
            return None
        if scene_pos is None:
            c = self.view.mapToScene(self.view.viewport().rect().center())
            scene_pos = QPointF(c.x() - 150, c.y() - 60)
        n = self.store.add_node(None, text, (), PENDING, scene_pos.x(), scene_pos.y(), origin="fork")
        n.meta = {"provider": rec.provider, "transcript_id": rec.session_id, "workdir": rec.cwd,
                  "mode": mode if mode in ("btw", "fork") else "btw", "record_last": rec.last}
        return self._start_fork(n, "")

    def btw_from_composer(self, n, question):
        """输入框里的 `/btw 问题`：和终端里的 /btw 一样是一次性旁问，不进主线、主线忙时也能问。
        会话节点 → 从这段会话问；旁问叶子 → 从同一段对话再问；空问题 → 弹出顺便问对话框。"""
        from . import diag
        diag.log("btw.composer", node=n.id, session=bool(n.session_id), leaf=n.origin == "fork", chars=len(question))
        source = self._input_meta
        if n.session_id:
            m = self.fork_session(n.session_id, question or None, "btw")
        elif n.origin == "fork":
            if not question:
                self.flash("在 /btw 后面写上要问的话")
                return None
            m = self.refork(n.id, question)
        else:
            self.flash("/btw 只能用在 Agent 会话上：先选中会话里的一个节点")
            return None
        if m is not None and source is not None:
            if source is self._input_meta:
                self.composer.edit.clear()
            else:
                source.pop("compose", None)
                source.pop("caret", None)
                self.request_save()
        return m

    def refork(self, nid, text=None):
        n = self.store.nodes.get(nid)
        if n is None or self.sessions is None:
            return None
        text = text or n.prompt
        sid = n.meta.get("fork_of") or ""
        mode = n.meta.get("mode") or "btw"
        if sid and sid in self.store.sessions:
            return self.fork_session(sid, text, mode)
        if not n.meta.get("transcript_id"):
            self.flash("找不到原来那段对话的记录，没法再问")
            return None
        parent = self.store.nodes.get(n.parent) if n.parent else None
        if parent is not None:
            x, y = self._fork_slot(parent)
        else:
            it = self.items.get(n.id)
            x, y = n.x, n.y + (it._size.height() if it is not None else 120) + layout.HANG_GAP
        m = self.store.add_node(parent.id if parent is not None else None, text, (), PENDING, x, y, origin="fork")
        m.meta = {k: v for k, v in n.meta.items() if k in ("provider", "transcript_id", "workdir", "mode", "record_last")}
        if sid:
            m.meta["fork_of"] = sid
        return self._start_fork(m, "")

    def _leaf_to_tail(self):
        """叶子上「到会话末尾接着问」：选中原来那段会话的链尾，输入框回到可以打字的样子。"""
        n = self.store.nodes.get(self.selected_id) if self.selected_id else None
        sid = n.meta.get("fork_of") if n is not None else ""
        tail = self.store.session_tail(sid) if sid and sid in self.store.sessions else None
        if tail is None:
            self.flash("原来的会话已经不在画布上")
            return
        self.select(tail.id)
        self.composer.edit.setFocus()

    def stop_fork_node(self, nid):
        n = self.store.nodes.get(nid)
        if n is None or self.sessions is None:
            return
        self.sessions.stop_fork(nid)
        n.status, n.answer = ERROR, "（已停止）"
        self._on_session_node(nid)
        self.request_save()

    # ------------------------------------------------------------ 一键整理
    MOVE_MS = 420                # SMOOTH 曲线前 1/3 就走完大半，看起来比旧的 260ms OutCubic 更利落

    def _size_of(self, nid):
        it = self.items.get(nid)
        if it is None:
            return (layout.DEFAULT_W, layout.DEFAULT_H)
        return (float(it._size.width()), float(it._size.height()))

    def tidy(self, kind: str):
        """component：整理选中节点所在的连通块；all：整理全部；scale：整理全部并按结构重设每个节点的显示尺度。
        只动位置（scale 还会清掉手动形态/尺寸），父子关系从不改变。Ctrl+Z 撤销。"""
        if not self.store.nodes:
            self.flash("画布上还没有节点")
            return
        snap = {nid: (*(n.meta.get("home") or (n.x, n.y)), n.mode, n.w, n.h) for nid, n in self.store.nodes.items()}
        W = self.wrap_width()
        if kind == "selection":
            ids = [i for i in self.picked if i in self.store.nodes]
            if not ids:
                self.flash("先 Ctrl+单击 或 Ctrl+拖选 选中几个节点")
                return
            pos = layout.tidy_subset(self.store, ids, self._size_of, W)
            msg = f"已整理选中的 {len(pos)} 个节点"
        elif kind == "component":
            nid = self.selected_id if self.selected_id in self.store.nodes else self.active_id
            if not nid or nid not in self.store.nodes:
                self.flash("先选中一个节点；Shift+L 整理全部")
                return
            pos = layout.tidy_component(self.store, nid, self._size_of, W)
            msg = f"已整理这一块（{len(pos)} 个）"
        elif kind == "all":
            pos = layout.tidy_all(self.store, self._size_of, W)
            msg = "已整理全部"
        else:
            k = layout.reset_forms(self.store)
            self.refresh_modes()                  # 先按结构定形态，尺寸才对
            pos = layout.tidy_all(self.store, self._size_of, W)
            msg = "已整理全部并重设形态" + (f"（{k} 个回到自动）" if k else "")
        self._tidy_undo = snap
        for nid in pos:                                  # 整理出来的位置就是新的原位
            self.store.nodes[nid].meta.pop("home", None)
        self._move_to(pos, done=(self.fit_all if kind in ("all", "scale") else None))
        self.flash(msg + " · Ctrl+Z 撤销")
        self.request_save()

    def wrap_width(self) -> float:
        """整理时一行排多宽：当前视口在场景里的宽度（缩小着看就排得宽些），限制在 1400～4000。"""
        z = max(0.05, self.view.transform().m11())
        return max(1400.0, min(4000.0, self.view.viewport().width() / z))

    def undo_tidy(self) -> bool:
        snap = self._tidy_undo
        if not snap:
            return False
        self._tidy_undo = None
        for nid, (_x, _y, m, w, h) in snap.items():
            n = self.store.nodes.get(nid)
            if n is not None:
                n.mode, n.w, n.h = m, w, h
        self.refresh_modes()
        for nid in snap:                                 # 撤销回去的位置就是原位
            if nid in self.store.nodes:
                self.store.nodes[nid].meta.pop("home", None)
        self._move_to({nid: (v[0], v[1]) for nid, v in snap.items() if nid in self.store.nodes})
        self.flash("已撤销整理")
        self.request_save()
        return True

    def _move_to(self, pos: dict, done=None):
        """节点滑到新位置（数据立即更新，画面按刷新率过渡，快起慢停；连线跟着走）。
        上一段还没走完（连着点开几个节点、整理时又点了一下）：从当前画面位置接着走向新终点，
        不先跳到上一段的终点——像 UIKit 的可打断动画。上一段里这次没提到的节点继续走向它们原来的终点。"""
        prev = self._move_anim
        if prev is not None and prev.running:
            prev.cancel()                       # 停在当前位置，不调 done
            self._move_anim = None
            # 中途只改一个节点时，整条链的旧目标也只需复制一次。
            pos = pos.copy()
            for nid in self._move_ids:
                n = self.store.nodes.get(nid)
                if n is not None and nid not in pos:
                    pos[nid] = (n.x, n.y)
        if done is not None:
            self._move_callbacks.append(done)

        def fin():
            self._move_anim = None
            self._move_ids.clear()
            callbacks, self._move_callbacks = self._move_callbacks, []
            for callback in callbacks:
                callback()

        start = {}
        for nid, (x, y) in pos.items():
            n = self.store.nodes.get(nid)
            it = self.items.get(nid)
            if n is None or it is None:
                continue
            n.x, n.y = x, y
            origin = it.pos()
            target = QPointF(x, y)
            if origin != target:
                start[nid] = origin, target - origin, target

        if not start:
            fin()
            return

        dpr = self.view.devicePixelRatioF() or 1.0

        def snapped(p: QPointF) -> QPointF:
            # 挪动时也对齐到设备像素：设备坐标缓存直接 1:1 贴，不因小数位移每帧重采样。
            return QPointF(round(p.x() * dpr) / dpr, round(p.y() * dpr) / dpr)

        def step(t):
            changed = False
            k = self.view.transform().m11() * self.devicePixelRatioF()
            for nid, (origin, delta, target) in start.items():
                it = self.items.get(nid)
                if it is not None:
                    if t == 1:
                        p = target
                    else:
                        p = origin + delta * t
                        if k > 0:
                            p = QPointF(round(p.x() * k) / k, round(p.y() * k) / k)
                    if it.pos() != p:
                        it.setPos(p)
                        changed = True
            if changed or t == 1:
                self.view.bg_dirty(start)
            # 展开时被点击的节点固定，只有邻居移动。重排静止的输入框会让
            # Windows 每帧重新上传 4K 软件层。等邻居归位再检查遮挡。
            if self.selected_id in start or t == 1:
                self.reposition_overlays()

        self._move_ids = set(start)
        anim = motion.animate(("move", id(self)), self.MOVE_MS / 1000, step, motion.SMOOTH, fin)
        if anim.running:
            self._move_anim = anim

    def finish_moves(self):
        """立刻跳到正在进行的整理动画的终点（新一次整理开始前、测试和截图用）。"""
        if self._move_anim is not None:
            self._move_anim.finish()
