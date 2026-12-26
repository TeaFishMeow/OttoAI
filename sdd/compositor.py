"""画布的 GPU 合成器（0.9）：像 Core Animation 那样，画面由常驻显存的图层拼出来，CPU 只在内容变了的时候干活。

为什么要换：
- 0.8 的 GPU 视口是 QOpenGLWidget。OpenGL 不能指定显卡，笔记本内屏接在核显上时独显画的每一帧都要跨显卡拷贝，
  只好在内屏上退回软件视口（现场：内屏 240Hz 平移 61 帧、CPU 116%）。这里用 D3D11，按画布所在的屏选输出它的那块显卡
  （见 dxgi.py），每块屏都走 GPU。
- 卡片的底板（圆角、描边、四层投影、选中光晕、顶部高光）在着色器里按参数画（shaders/quad.frag），
  形态过渡、悬停浮起、拿起放下每帧只改几十个浮点数，不再整张重画、重新上传（现场原型展开节点 40 帧）。
- 连线是 GPU 上细分的三次曲线（shaders/edge.vert）：拖节点只改相连那几段的控制点。
- 网格点在着色器里按相机算（shaders/bg.frag）。
- 每帧只更新 80 字节的相机参数。节点的实例数据只在节点变了的时候重打包，平移 / 缩放 / 游览时不动。

卡片内容（文字、公式、缩略图）仍由 QPainter 画成图，按设备像素一比一贴上去；缩放时先拉伸旧图，停稳后
由近到远、每帧限时地按新清晰度重画（不会在缩放结束那一刻卡一下）。

这个模块和窗口无关：Compositor 只要一个 QRhi 和渲染目标，测试里用 Null 后端驱动整条路径。
CompositorWidget 是接进 QGraphicsView 的那层薄壳。"""
from __future__ import annotations

import math
import os
import struct
import sys
import time

from PySide6.QtCore import QPoint, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QTransform

SHADER_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shaders")

QUAD = struct.Struct("<40f")          # 10 个 vec4，见 shaders/quad.vert
QUAD_STRIDE = QUAD.size
EDGE = struct.Struct("<16f")          # 4 个 vec4，见 shaders/edge.vert
EDGE_STRIDE = EDGE.size
EDGE_SEGS = 24                        # 与 edge.vert 的 SEGS 一致
FRAME = struct.Struct("<20f")         # uniform Frame

KIND_TEXTURE, KIND_SHAPE = 0.0, 1.0
SPACE_SCENE, SPACE_DEVICE = 0.0, 1.0
SHAPE_PAD = 12.0                      # 与 quad.vert 的 PAD 一致：投影 / 光晕超出底板的范围

MAX_TEX = 4096                        # 单张内容图的边长上限（设备像素）
MAX_TEX_PIXELS = 16 * 1024 * 1024
TILE_PX = 2048                        # 超过单张上限的大卡片按可见区分块，每块最多这么多设备像素（按需画进视口里的块）
BUDGET_IDLE = 0.008                   # 画布静止时每帧最多花多少秒重画内容
BUDGET_MOVING = 0.0025                # 有东西在动（平移、动画）时：保住帧率，剩下的下一帧接着画
TEXTURE_BUDGET = 192 * 1024 * 1024    # 内容图总量超过这么多时，回收很久没出现在视口里的
EVICT_AFTER_S = 8.0


def premul(c: QColor, alpha: float = 1.0):
    a = c.alphaF() * alpha
    return (c.redF() * a, c.greenF() * a, c.blueF() * a, a)


ZERO4 = (0.0, 0.0, 0.0, 0.0)
NO_CLIP = (0.0, 0.0, -1.0, -1.0)


def same_rect(a, b, eps: float = 1e-4) -> bool:
    if a is None or b is None:
        return False
    return (abs(a.x() - b.x()) <= eps and abs(a.y() - b.y()) <= eps
            and abs(a.width() - b.width()) <= eps and abs(a.height() - b.height()) <= eps)


def shape_record(rect, radius, fill, stroke, stroke_w, shadow, halo, opacity, highlight):
    """底板实例（全部是场景单位）：对应 canvas._surface 的一次调用。"""
    return QUAD.pack(*rect, *ZERO4, *NO_CLIP, *NO_CLIP, *fill, *stroke, *halo,
                     KIND_SHAPE, radius, stroke_w, shadow,
                     opacity, SPACE_SCENE, 0.0, 0.0,
                     0.0, 1.0 if highlight else 0.0, 0.0, 0.0)


def texture_record(rect, opacity, space=SPACE_SCENE, uv=(0.0, 0.0, 1.0, 1.0), clip=NO_CLIP, clip_radius=0.0,
                   clipx=NO_CLIP, snap=None, tex_scale=0.0, item_scale=1.0):
    """贴图实例。snap = (像素宽, 像素高)：贴图清晰度正好等于屏幕上的清晰度时按整数设备像素摆放（着色器里判断）。"""
    sw, sh = snap if snap else (0.0, 0.0)
    return QUAD.pack(*rect, *uv, *clip, *clipx, *ZERO4, *ZERO4, *ZERO4,
                     KIND_TEXTURE, 0.0, 0.0, 0.0,
                     opacity, space, sw, sh,
                     clip_radius, 0.0, tex_scale, item_scale)


# ------------------------------------------------------------------ 连线
def cubic_segments(start, segs):
    """canvas.edge_segments 的结果（直线 / 二次 / 三次）统一换成三次曲线的四个控制点。"""
    out = []
    x0, y0 = start
    for seg in segs:
        kind = seg[0]
        if kind == "L":
            x3, y3 = seg[1]
            out.append((x0, y0, x0 + (x3 - x0) / 3, y0 + (y3 - y0) / 3,
                        x0 + (x3 - x0) * 2 / 3, y0 + (y3 - y0) * 2 / 3, x3, y3))
        elif kind == "Q":
            (cx, cy), (x3, y3) = seg[1], seg[2]
            out.append((x0, y0, x0 + 2 * (cx - x0) / 3, y0 + 2 * (cy - y0) / 3,
                        x3 + 2 * (cx - x3) / 3, y3 + 2 * (cy - y3) / 3, x3, y3))
        else:
            (ax, ay), (bx, by), (x3, y3) = seg[1], seg[2], seg[3]
            out.append((x0, y0, ax, ay, bx, by, x3, y3))
        x0, y0 = x3, y3
    return out


_GL_X = (-0.9061798459, -0.5384693101, 0.0, 0.5384693101, 0.9061798459)
_GL_W = (0.2369268851, 0.4786286705, 0.5688888889, 0.4786286705, 0.2369268851)


def cubic_length(c) -> float:
    """三次曲线的弧长（与 edge.vert 同样的五点高斯积分），用来让虚线跨段连续。"""
    x0, y0, x1, y1, x2, y2, x3, y3 = c
    total = 0.0
    for x, w in zip(_GL_X, _GL_W):
        t = 0.5 * (x + 1.0)
        u = 1.0 - t
        dx = 3 * u * u * (x1 - x0) + 6 * u * t * (x2 - x1) + 3 * t * t * (x3 - x2)
        dy = 3 * u * u * (y1 - y0) + 6 * u * t * (y2 - y1) + 3 * t * t * (y3 - y2)
        total += w * math.hypot(dx, dy)
    return 0.5 * total


def edge_records(cubics, pen_width: float, dashed: bool, color) -> bytes:
    hw = pen_width / 2
    # QPen 的虚线以线宽为单位（[3, 3]），圆头让每段实线两头各长出半个线宽
    on, period, along = (4 * pen_width, 6 * pen_width, 0.5 * pen_width) if dashed else (0.0, 0.0, 0.0)
    out = []
    for c in cubics:
        out.append(EDGE.pack(*c, hw, on, period, along, *color))
        if dashed:
            along += cubic_length(c)
    return b"".join(out)


# ------------------------------------------------------------------ 图层
class Tile:
    """内容图的一块（小卡片就是整张）。srect 是它在节点坐标里覆盖的矩形。"""
    __slots__ = ("key", "tex", "srb", "size", "srect", "rev", "bytes", "seen")

    def __init__(self, key, tex, srb, size, srect, rev, nbytes):
        self.key = key
        self.tex = tex
        self.srb = srb
        self.size = size
        self.srect = srect
        self.rev = rev
        self.bytes = nbytes
        self.seen = time.perf_counter()


class Layer:
    """一个节点在显存里的样子：内容图块 + 画它时记下的底板参数 + 打包好的实例数据。"""
    __slots__ = ("item", "rev", "tiles", "pending", "tiles_scale", "tiles_rect", "surfaces", "surfaces_rev",
                 "data", "count", "spans", "bounds", "seen", "bytes", "connected")

    def __init__(self, item):
        self.item = item
        self.rev = 1                  # 内容版本：节点每次 update() 加一
        self.tiles: dict = {}         # (ix, iy) -> Tile（正在显示的；比屏幕清晰度旧时先拉伸着用）
        self.pending = None           # 正在按新清晰度 / 新内容重建的一整套可见块：{"scale","rev","rect","tiles","surfaces"}
        self.tiles_scale = 0.0        # tiles 的清晰度（设备像素 / 节点本地单位）
        self.tiles_rect = None        # tiles 按哪块内容矩形分块（尺寸变了要重新分块）
        self.surfaces = ()
        self.surfaces_rev = 0
        self.data = b""
        self.count = 0
        self.spans = []               # [(srb, 实例数)]，按 data 里的顺序
        self.bounds = (0.0, 0.0, 0.0, 0.0)   # 场景坐标，含投影
        self.seen = 0.0
        self.bytes = 0
        self.connected = False


class Stats:
    """给现场测量脚本和诊断看的计数（每次 take() 清零）。"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.frames = 0
        self.cpu = 0.0               # render() 里花的 CPU 秒数（含重画内容）
        self.raster = 0              # 重画了几张内容图
        self.raster_s = 0.0
        self.upload_bytes = 0
        self.rebuilds = 0            # 节点实例重新打包的次数
        self.draws = 0
        self.pending = 0             # 帧末还没来得及重画的内容图

    def take(self) -> dict:
        d = dict(vars(self))
        self.reset()
        return d


def load_shader(name: str):
    from PySide6.QtGui import QShader
    with open(os.path.join(SHADER_DIR, name + ".qsb"), "rb") as f:
        shader = QShader.fromSerialized(f.read())
    if not shader.isValid():
        raise RuntimeError(f"invalid shader {name}")
    return shader


class Compositor:
    """把 CanvasOverlay 的场景画到一个 QRhi 渲染目标上。view 是 canvas.View。"""

    def __init__(self, view):
        self.view = view
        self.c = view.c
        self.rhi = None
        self.layers: dict = {}        # NodeItem -> Layer
        self.dirty: set = set()       # 实例数据要重新打包的 Layer
        self.order = []               # 按 Qt 的叠放顺序排好的 Layer
        self.order_key = None
        self.node_data = b""
        self.node_runs = []           # (Layer, 第一个实例, 实例数)
        self.node_dirty = True
        self.edge_rev = None
        self.edge_cache: dict = {}    # 子节点 id -> (key, bytes, 段数)
        self.edge_count = 0
        self.extra = {}               # 浮层贴图：键 -> (QRhiTexture, srb, 内容键)
        self.stats = Stats()
        self.failed = False
        self.started = 0.0
        self._last_scale = None
        self._snap_scale = None

    # ---------------------------------------------------------- 资源
    def create(self, rhi, rp):
        from PySide6.QtGui import (QRhi, QRhiBuffer, QRhiGraphicsPipeline, QRhiSampler, QRhiShaderResourceBinding,
                                   QRhiShaderStage, QRhiTexture, QRhiVertexInputAttribute, QRhiVertexInputBinding,
                                   QRhiVertexInputLayout)
        self.release()
        self.rhi = rhi
        self.rp = rp
        self.base_instance = rhi.isFeatureSupported(QRhi.Feature.BaseInstance)
        if rhi.isTextureFormatSupported(QRhiTexture.Format.BGRA8):
            self.tex_format, self.img_format = QRhiTexture.Format.BGRA8, QImage.Format_ARGB32_Premultiplied
        else:
            self.tex_format, self.img_format = QRhiTexture.Format.RGBA8, QImage.Format_RGBA8888_Premultiplied
        self.ysign = 1.0 if rhi.isYUpInNDC() else -1.0
        self.ubuf = rhi.newBuffer(QRhiBuffer.Type.Dynamic, QRhiBuffer.UsageFlag.UniformBuffer, FRAME.size)
        self._check(self.ubuf.create(), "uniform buffer")
        self.node_buf = self.over_buf = self.edge_buf = None
        self.node_cap = self.over_cap = self.edge_cap = 0
        self.sampler = rhi.newSampler(QRhiSampler.Filter.Linear, QRhiSampler.Filter.Linear, QRhiSampler.Filter.None_,
                                      QRhiSampler.AddressMode.ClampToEdge, QRhiSampler.AddressMode.ClampToEdge)
        self._check(self.sampler.create(), "sampler")
        self.dummy = rhi.newTexture(self.tex_format, QSize(1, 1))
        self._check(self.dummy.create(), "texture")
        self.dummy_srb = self.bindings(self.dummy)
        self._dummy_pending = True

        B = QRhiShaderResourceBinding
        self.ub_srb = rhi.newShaderResourceBindings()
        self.ub_srb.setBindings([B.uniformBuffer(0, B.StageFlag.VertexStage | B.StageFlag.FragmentStage, self.ubuf)])
        self._check(self.ub_srb.create(), "bindings")

        def stages(name):
            return [QRhiShaderStage(QRhiShaderStage.Type.Vertex, load_shader(name + ".vert")),
                    QRhiShaderStage(QRhiShaderStage.Type.Fragment, load_shader(name + ".frag"))]

        def pipeline(name, srb, stride, attrs, topology):
            ps = rhi.newGraphicsPipeline()
            layout = QRhiVertexInputLayout()
            if stride:
                layout.setBindings([QRhiVertexInputBinding(stride, QRhiVertexInputBinding.Classification.PerInstance)])
                A = QRhiVertexInputAttribute
                layout.setAttributes([A(0, i, A.Format.Float4, 16 * i) for i in range(attrs)])
            ps.setVertexInputLayout(layout)
            ps.setTopology(topology)
            blend = QRhiGraphicsPipeline.TargetBlend()
            blend.enable = True            # 默认因子就是预乘 alpha 的 One / OneMinusSrcAlpha
            ps.setTargetBlends([blend])
            ps.setShaderStages(stages(name))
            ps.setShaderResourceBindings(srb)
            ps.setRenderPassDescriptor(rp)
            self._check(ps.create(), f"pipeline {name}")
            return ps

        T = QRhiGraphicsPipeline.Topology
        self.bg_pipe = pipeline("bg", self.ub_srb, 0, 0, T.Triangles)
        self.edge_pipe = pipeline("edge", self.ub_srb, EDGE_STRIDE, 4, T.TriangleStrip)
        self.quad_pipe = pipeline("quad", self.dummy_srb, QUAD_STRIDE, 10, T.TriangleStrip)
        # 换了 QRhi（重建窗口、换显卡）：显存里的东西全没了，内容图都要重画
        for layer in self.layers.values():
            layer.tiles = {}
            layer.pending = None
            layer.tiles_scale = 0.0
            layer.tiles_rect = None
            layer.surfaces = ()
            layer.surfaces_rev = 0
            layer.bytes = 0
        self.extra = {}
        self.dirty.update(self.layers.values())
        self.node_dirty = True
        self.edge_rev = None
        self.started = time.perf_counter()

    def set_render_pass(self, rp):
        """渲染目标换了尺寸：描述符兼容就只换引用，否则重建管线（贴图不动）。"""
        if self.rhi is None:
            return
        if rp is self.rp or (self.rp is not None and rp.isCompatible(self.rp)):
            self.rp = rp
            return
        rhi = self.rhi
        layers = self.layers
        self.layers = {}
        self.create(rhi, rp)
        self.layers = layers
        for layer in layers.values():
            layer.tiles = {}
            layer.pending = None
            layer.tiles_scale = 0.0
            layer.tiles_rect = None
            layer.surfaces_rev = 0
            layer.bytes = 0
        self.dirty.update(layers.values())

    @staticmethod
    def _check(ok, what):
        if not ok:
            raise RuntimeError(f"QRhi: failed to create {what}")

    def bindings(self, tex):
        from PySide6.QtGui import QRhiShaderResourceBinding as B
        srb = self.rhi.newShaderResourceBindings()
        srb.setBindings([B.uniformBuffer(0, B.StageFlag.VertexStage | B.StageFlag.FragmentStage, self.ubuf),
                         B.sampledTexture(1, B.StageFlag.FragmentStage, tex, self.sampler)])
        self._check(srb.create(), "bindings")
        return srb

    def release(self):
        if self.rhi is None:
            return
        for layer in self.layers.values():
            self._free(layer, later=False)
        for tex, srb, _ in self.extra.values():
            srb.destroy()
            tex.destroy()
        self.extra = {}
        for name in ("bg_pipe", "edge_pipe", "quad_pipe", "ub_srb", "dummy_srb", "dummy", "sampler", "ubuf",
                     "node_buf", "over_buf", "edge_buf"):
            res = getattr(self, name, None)
            if res is not None:
                res.destroy()
                setattr(self, name, None)
        self.rhi = None

    @staticmethod
    def _kill_tile(tile, later=True):
        if tile is None:
            return
        for res in (tile.srb, tile.tex):
            if res is None:
                continue
            if later:
                res.deleteLater()
            else:
                res.destroy()
        tile.tex = tile.srb = None

    def _free(self, layer, later=True):
        for tile in layer.tiles.values():
            self._kill_tile(tile, later)
        if layer.pending is not None:
            for tile in layer.pending["tiles"].values():
                self._kill_tile(tile, later)
        layer.tiles = {}
        layer.pending = None
        layer.tiles_scale = 0.0
        layer.tiles_rect = None
        layer.surfaces = ()
        layer.surfaces_rev = 0
        layer.bytes = 0

    def _refresh_bytes(self, layer):
        total = sum(t.bytes for t in layer.tiles.values())
        p = layer.pending
        if p is not None:
            total += sum(t.bytes for t in p["tiles"].values())
        layer.bytes = total

    def mark_failed(self, reason=""):
        self.failed = True
        self.fail_reason = reason

    def _buffer(self, name, need):
        """按需加大的动态顶点缓冲（容量翻倍，避免每次多一个节点就重建）。"""
        from PySide6.QtGui import QRhiBuffer
        cap = getattr(self, name + "_cap")
        buf = getattr(self, name + "_buf")
        if buf is not None and cap >= need:
            return buf
        cap = max(4096, 1 << max(0, need - 1).bit_length())
        if buf is not None:
            buf.destroy()
        buf = self.rhi.newBuffer(QRhiBuffer.Type.Dynamic, QRhiBuffer.UsageFlag.VertexBuffer, cap)
        self._check(buf.create(), "vertex buffer")
        setattr(self, name + "_buf", buf)
        setattr(self, name + "_cap", cap)
        return buf

    # ---------------------------------------------------------- 节点发来的通知
    def layer_of(self, item):
        layer = self.layers.get(item)
        if layer is None:
            layer = self.layers[item] = Layer(item)
            self.node_dirty = True
        return layer

    def content_changed(self, item):
        layer = self.layer_of(item)
        layer.rev += 1
        self.dirty.add(layer)

    def look_changed(self, item):
        """位置、缩放、不透明度、悬停 / 拿起 / 形态过渡的进度变了：只重新打包实例，内容图不动。"""
        layer = self.layers.get(item)
        if layer is not None:
            self.dirty.add(layer)

    def order_changed(self, *_):
        self.order_key = None

    def _connect(self, layer):
        it = layer.item
        cb = lambda *_a, it=it: self.look_changed(it)   # noqa: E731
        layer.connected = []
        for sig in (it.xChanged, it.yChanged, it.scaleChanged, it.opacityChanged, it.visibleChanged):
            sig.connect(cb)
            layer.connected.append((sig, cb))
        it.zChanged.connect(self.order_changed)
        layer.connected.append((it.zChanged, self.order_changed))

    @staticmethod
    def _disconnect(layer):
        for sig, cb in layer.connected or ():
            try:
                sig.disconnect(cb)
            except (RuntimeError, TypeError):
                pass
        layer.connected = False

    def detach(self):
        # 节点的寿命比视口长。只在替换视口时解绑，设备丢失后原视口还要继续用。
        for layer in self.layers.values():
            self._disconnect(layer)
        self.release()
        self.layers.clear()
        self.order.clear()
        self.dirty.clear()
        self.node_runs.clear()

    # ---------------------------------------------------------- 每帧
    def render(self, cb, rt, size: QSize, dpr: float):
        t0 = time.perf_counter()
        view, c = self.view, self.c
        W, H = size.width(), size.height()
        m = view.viewportTransform()
        z = m.m11()
        s = z * dpr
        tx, ty = m.dx() * dpr, m.dy() * dpr
        batch = self.rhi.nextResourceUpdateBatch()
        if self._dummy_pending:
            img = QImage(1, 1, self.img_format)
            img.fill(Qt.transparent)
            batch.uploadTexture(self.dummy, img)
            self._dummy_pending = False

        self._sync_order()
        moving = view.navigating() or view.item_drag or c._move_anim is not None or bool(self.dirty)
        zooming = view._zooming_cache
        if zooming and self._snap_scale is None:
            self._snap_scale = s
        elif not zooming:
            self._snap_scale = None
        vis = (-tx / s, -ty / s, W / s, H / s)
        pending = self._raster_visible(batch, s, vis, BUDGET_MOVING if moving else BUDGET_IDLE, zooming)

        self._cam_scale = s
        for layer in self.dirty:
            self._pack(layer)
            self.stats.rebuilds += 1
        if self.dirty:
            self.dirty.clear()
            self.node_dirty = True
        if self.node_dirty:
            self._assemble(batch)

        bg = QColor(_theme().SCRIM)
        bg.setAlpha(int(255 * c.settings.canvas_opacity))
        grid_on = 1.0 if z > 0.35 else 0.0
        batch.updateDynamicBuffer(self.ubuf, 0, FRAME.pack(
            s, tx, ty, 0.0,
            float(W), float(H), self.ysign, max(0.0, min(1.0, view.fade)),
            *premul(bg), *premul(_theme().GRID),
            float(c.scene.GRID_STEP), dpr, grid_on, 0.0))

        self._sync_edges(batch)
        over_runs = self._overlays(batch, s, tx, ty, dpr, W, H)

        from PySide6.QtGui import QRhiDepthStencilClearValue, QRhiViewport
        cb.beginPass(rt, QColor(0, 0, 0, 0), QRhiDepthStencilClearValue(), batch)
        cb.setViewport(QRhiViewport(0, 0, W, H))
        draws = 0
        cb.setGraphicsPipeline(self.bg_pipe)
        cb.setShaderResources(self.ub_srb)
        cb.draw(3)
        draws += 1
        if self.edge_count:
            cb.setGraphicsPipeline(self.edge_pipe)
            cb.setShaderResources(self.ub_srb)
            cb.setVertexInput(0, [(self.edge_buf, 0)])
            cb.draw(2 * (EDGE_SEGS + 1), self.edge_count)
            draws += 1
        if self.node_runs or over_runs:
            cb.setGraphicsPipeline(self.quad_pipe)
            x0, y0, x1, y1 = vis[0], vis[1], vis[0] + vis[2], vis[1] + vis[3]
            now = t0
            if self.node_runs:
                if self.base_instance:
                    cb.setVertexInput(0, [(self.node_buf, 0)])
                for layer, srb, first, count in self.node_runs:
                    bx0, by0, bx1, by1 = layer.bounds
                    if bx1 < x0 or bx0 > x1 or by1 < y0 or by0 > y1:
                        continue
                    layer.seen = now
                    cb.setShaderResources(srb)
                    if self.base_instance:
                        cb.draw(4, count, 0, first)
                    else:
                        cb.setVertexInput(0, [(self.node_buf, first * QUAD_STRIDE)])
                        cb.draw(4, count)
                    draws += 1
            for srb, first in over_runs:
                cb.setShaderResources(srb)
                cb.setVertexInput(0, [(self.over_buf, first * QUAD_STRIDE)])
                cb.draw(4, 1)
                draws += 1
        cb.endPass()

        st = self.stats
        st.frames += 1
        st.draws += draws
        st.pending = pending
        self._evict(t0)
        st.cpu += time.perf_counter() - t0
        return pending

    # ---------------------------------------------------------- 叠放顺序
    def _sync_order(self):
        c = self.c
        key = (getattr(c, "_items_rev", 0), len(c.items))
        if key == self.order_key:
            return
        self.order_key = key
        live = set(c.items.values())
        for it in [it for it in self.layers if it not in live]:
            layer = self.layers.pop(it)
            self._disconnect(layer)
            self.dirty.discard(layer)
            self._free(layer)
        for it in live:
            layer = self.layer_of(it)
            if not layer.connected:
                self._connect(layer)
                self.dirty.add(layer)
        # Qt 的叠放：z 大的在上；z 相同按加入场景的先后（后加的在上）。这里沿用场景的排序结果
        stack = {it: i for i, it in enumerate(c.scene.items(Qt.AscendingOrder)) if it in live}
        self.order = sorted((self.layers[it] for it in live), key=lambda l: stack.get(l.item, 0))
        self.node_dirty = True

    # ---------------------------------------------------------- 内容图
    def _content_rect(self, it):
        return it._content_rect() if hasattr(it, "_content_rect") else it.boundingRect()

    @staticmethod
    def _pix_extent(rect, scale):
        return (max(1, int(math.ceil(rect.width() * scale))),
                max(1, int(math.ceil(rect.height() * scale))))

    @staticmethod
    def _tile_descs(rect, scale, vis_local):
        """该清晰度下视口里要画的块：[(key, px0, py0, pw, ph, srect)]。
        小卡片是整张一块（和 0.8 一样）；超过单张上限的大卡片按 2048 像素分块，只画视口里的块，
        高倍放大时不会因为 4096 上限丢掉正文，也不会为看不见的部分占显存。"""
        if not vis_local.intersects(rect):
            return []
        W, H = Compositor._pix_extent(rect, scale)
        if W <= MAX_TEX and H <= MAX_TEX and W * H <= MAX_TEX_PIXELS:
            srect = QRectF(rect.left(), rect.top(), W / scale, H / scale)
            return [((0, 0), 0, 0, W, H, srect)]
        nx, ny = (W + TILE_PX - 1) // TILE_PX, (H + TILE_PX - 1) // TILE_PX
        vx0, vy0 = max(rect.left(), vis_local.left()), max(rect.top(), vis_local.top())
        vx1, vy1 = min(rect.right(), vis_local.right()), min(rect.bottom(), vis_local.bottom())
        if vx1 <= vx0 or vy1 <= vy0:
            return []
        ix0 = max(0, min(nx - 1, int(math.floor((vx0 - rect.left()) * scale / TILE_PX))))
        ix1 = max(0, min(nx - 1, int(math.floor(((vx1 - rect.left()) * scale - 1e-6) / TILE_PX))))
        iy0 = max(0, min(ny - 1, int(math.floor((vy0 - rect.top()) * scale / TILE_PX))))
        iy1 = max(0, min(ny - 1, int(math.floor(((vy1 - rect.top()) * scale - 1e-6) / TILE_PX))))
        out = []
        for iy in range(iy0, iy1 + 1):
            py0 = iy * TILE_PX
            ph = min(TILE_PX, H - py0)
            for ix in range(ix0, ix1 + 1):
                px0 = ix * TILE_PX
                pw = min(TILE_PX, W - px0)
                srect = QRectF(rect.left() + px0 / scale, rect.top() + py0 / scale, pw / scale, ph / scale)
                out.append(((ix, iy), px0, py0, pw, ph, srect))
        return out

    def _upload_tile(self, batch, desc, img, rev, reuse=None):
        key, px0, py0, pw, ph, srect = desc
        if reuse is not None and reuse.size == (img.width(), img.height()) and reuse.tex is not None:
            batch.uploadTexture(reuse.tex, img)
            reuse.rev = rev
            reuse.srect = QRectF(srect)
            reuse.bytes = img.sizeInBytes()
            reuse.seen = time.perf_counter()
            self.stats.upload_bytes += reuse.bytes
            return reuse
        tex = self.rhi.newTexture(self.tex_format, QSize(img.width(), img.height()))
        self._check(tex.create(), "texture")
        srb = self.bindings(tex)
        batch.uploadTexture(tex, img)
        tile = Tile(key, tex, srb, (img.width(), img.height()), QRectF(srect), rev, img.sizeInBytes())
        self.stats.upload_bytes += tile.bytes
        return tile

    def _paint_tile(self, batch, layer, desc, scale, rev, reuse=None):
        it = layer.item
        key, px0, py0, pw, ph, srect = desc
        rect = self._content_rect(it)
        t = time.perf_counter()
        img = QImage(pw, ph, self.img_format)
        img.fill(Qt.transparent)
        p = QPainter(img)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
        p.translate(-px0, -py0)
        p.scale(scale, scale)
        p.translate(-rect.left(), -rect.top())
        surfaces = []
        try:
            if hasattr(it, "_paint_layer"):
                surfaces = it._paint_layer(p)
            else:
                from PySide6.QtWidgets import QStyleOptionGraphicsItem
                it.paint(p, QStyleOptionGraphicsItem(), None)
        finally:
            p.end()
        tile = self._upload_tile(batch, desc, img, rev, reuse=reuse)
        st = self.stats
        st.raster += 1
        st.raster_s += time.perf_counter() - t
        return tile, surfaces

    def _set_surfaces(self, layer, surfaces, rev):
        surfaces = tuple(surfaces or ())
        if layer.surfaces_rev != rev or layer.surfaces != surfaces:
            layer.surfaces = surfaces
            layer.surfaces_rev = rev
            self.dirty.add(layer)

    def _record_empty(self, layer, scale):
        """内容矩形是空的（理论上没有，防御一下）：还是要拍一次底板参数。"""
        it = layer.item
        img = QImage(1, 1, self.img_format)
        img.fill(Qt.transparent)
        p = QPainter(img)
        surfaces = []
        try:
            if hasattr(it, "_paint_layer"):
                surfaces = it._paint_layer(p)
        finally:
            p.end()
        self._set_surfaces(layer, surfaces, layer.rev)
        layer.tiles_scale = scale
        layer.tiles_rect = QRectF()

    def _discard_pending(self, layer):
        p = layer.pending
        if p is None:
            return
        for tile in p["tiles"].values():
            self._kill_tile(tile)
        layer.pending = None
        self._refresh_bytes(layer)

    def _commit_pending(self, layer):
        p = layer.pending
        if p is None:
            return
        old = layer.tiles
        layer.tiles = p["tiles"]
        layer.tiles_scale = p["scale"]
        layer.tiles_rect = p["rect"]
        layer.surfaces = tuple(p["surfaces"] or ())      # 空也照样提交（圆点 / 空白层）
        layer.surfaces_rev = p["rev"]
        p["tiles"] = {}
        layer.pending = None
        for tile in old.values():
            self._kill_tile(tile)
        self._refresh_bytes(layer)
        self.dirty.add(layer)

    def _trim_layer(self, layer, rect, vis_local):
        """一块超大卡片高倍放大时平移过很久：只留视口里的块（总显存有上限）。"""
        disp = sum(t.bytes for t in layer.tiles.values())
        if disp <= 160 * 1024 * 1024 or not layer.tiles_scale:
            return
        keep = {d[0] for d in self._tile_descs(rect, layer.tiles_scale, vis_local)}
        changed = False
        for key in sorted(layer.tiles, key=lambda k: layer.tiles[k].seen):
            if disp <= 128 * 1024 * 1024:
                break
            if key not in keep:
                tile = layer.tiles.pop(key)
                disp -= tile.bytes
                self._kill_tile(tile)
                changed = True
        if changed:
            self._refresh_bytes(layer)
            self.dirty.add(layer)

    def _raster_visible(self, batch, s, vis, budget, zooming):
        """视口里的节点：没有图、内容过期的先画；清晰度不对的（缩放刚停）由近到远，每帧限时。返回还要接着画的层数。"""
        x0, y0, x1, y1 = vis[0], vis[1], vis[0] + vis[2], vis[1] + vis[3]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        vis_scene = QRectF(x0, y0, x1 - x0, y1 - y0)
        jobs = []
        for layer in self.order:
            it = layer.item
            if not it.isVisible() or it.scene() is None:
                continue
            tr = it.sceneTransform()
            sx, sy = tr.m11(), tr.m22()
            if abs(sx) < 1e-9 or abs(sy) < 1e-9 or sx * sy <= 0:
                continue
            sb = tr.mapRect(it.boundingRect())
            if sb.right() < x0 or sb.left() > x1 or sb.bottom() < y0 or sb.top() > y1:
                continue
            rect = self._content_rect(it)
            if rect.isEmpty():
                if layer.tiles or layer.pending is not None:
                    self._free(layer)
                if layer.surfaces_rev != layer.rev or not layer.tiles_scale:
                    self._record_empty(layer, s)
                continue
            if zooming:
                scale = layer.tiles_scale or (layer.pending["scale"] if layer.pending else (self._snap_scale or s))
            else:
                scale = s
            if scale <= 1e-6:
                continue
            # 快路径（平移 / 游览时每帧都走这里）：整张内容图就是一块、清晰度和版本都对，不用求逆变换、也不用再
            # 算可见块——视口裁剪上面已经按节点包围盒做过了。几十个节点时每帧省下大量 QRectF / QTransform。
            if (layer.pending is None and len(layer.tiles) == 1 and layer.tiles_rect is not None
                    and layer.surfaces_rev == layer.rev and abs(layer.tiles_scale - scale) <= 1e-3 * max(scale, 1e-6)
                    and same_rect(layer.tiles_rect, rect)):
                tile = next(iter(layer.tiles.values()))
                if (tile.key == (0, 0) and tile.rev == layer.rev
                        and tile.size == self._pix_extent(rect, layer.tiles_scale)):
                    continue
            inv, ok = tr.inverted()
            if not ok:
                continue
            vis_local = inv.mapRect(vis_scene)
            descs = self._tile_descs(rect, scale, vis_local)
            if not descs:
                continue
            dist = ((sb.center().x() - cx) ** 2 + (sb.center().y() - cy) ** 2, id(layer))
            same_scale = (bool(layer.tiles) and layer.tiles_rect is not None
                          and abs(layer.tiles_scale - scale) <= 1e-3 * max(scale, 1e-6)
                          and same_rect(layer.tiles_rect, rect))
            if same_scale:
                missing = [d for d in descs if d[0] not in layer.tiles or layer.tiles[d[0]].rev != layer.rev]
                if missing:
                    # 新露出来的块或刚改过的内容：马上补（优先于清晰度升级）
                    jobs.append((0, dist, "direct", layer, scale, missing, None, rect, vis_local, False))
            else:
                p = layer.pending
                if (p is None or abs(p["scale"] - scale) > 1e-3 * max(scale, 1e-6)
                        or p["rev"] != layer.rev or not same_rect(p["rect"], rect)):
                    if p is not None:
                        self._discard_pending(layer)
                    p = layer.pending = {"scale": scale, "rev": layer.rev, "rect": QRectF(rect),
                                         "tiles": {}, "surfaces": None}
                missing = [d for d in descs if d[0] not in p["tiles"]]
                if missing:
                    need = {d[0] for d in descs}
                    has_disp = bool(layer.tiles)
                    urgent = (not has_disp) or (not zooming and layer.surfaces_rev != layer.rev)
                    # 新出现的层 / 改过的层这一帧就把可见块画完（不能先空一半）；升级清晰度则按预算慢慢来
                    jobs.append((0 if urgent else 1, dist, "pending", layer, scale, missing, need, rect, vis_local,
                                 urgent))
        if not jobs:
            return 0
        jobs.sort(key=lambda j: (j[0], j[1]))
        start = time.perf_counter()
        done = 0
        remaining = 0
        for ji, job in enumerate(jobs):
            prio, dist, kind, layer, scale, missing, need, rect, vis_local, ignore = job
            broke = False
            for di, desc in enumerate(missing):
                if not ignore and done and time.perf_counter() - start > budget:
                    remaining += 1 + (len(jobs) - ji - 1)
                    broke = True
                    break
                if kind == "direct":
                    old = layer.tiles.get(desc[0])
                    tile, surfaces = self._paint_tile(batch, layer, desc, scale, layer.rev, reuse=old)
                    if tile is not old and old is not None:
                        self._kill_tile(old)
                    layer.tiles[desc[0]] = tile
                    self._set_surfaces(layer, surfaces, layer.rev)
                else:
                    p = layer.pending
                    old = p["tiles"].get(desc[0])
                    tile, surfaces = self._paint_tile(batch, layer, desc, scale, layer.rev, reuse=old)
                    if tile is not old and old is not None:
                        self._kill_tile(old)
                    p["tiles"][desc[0]] = tile
                    p["surfaces"] = surfaces
                done += 1
                self.dirty.add(layer)
                self._refresh_bytes(layer)
                if kind == "pending":
                    if need is not None and need.issubset(layer.pending["tiles"].keys()):
                        self._commit_pending(layer)
                elif layer.surfaces_rev != layer.rev:
                    self._set_surfaces(layer, surfaces, layer.rev)
            if broke:
                break
            self._trim_layer(layer, rect, vis_local)
        return remaining

    def _evict(self, now):
        total = sum(layer.bytes for layer in self.layers.values())
        if total <= TEXTURE_BUDGET:
            return
        for layer in sorted(self.layers.values(), key=lambda l: l.seen):
            if total <= TEXTURE_BUDGET or now - layer.seen < EVICT_AFTER_S:
                break
            total -= layer.bytes
            self._free(layer)
            self.dirty.add(layer)

    # ---------------------------------------------------------- 实例数据
    def _pack(self, layer):
        it = layer.item
        if not it.isVisible() or it.scene() is None:
            layer.data, layer.count, layer.spans, layer.bounds = b"", 0, [], (1.0, 1.0, -1.0, -1.0)
            return
        tr = it.sceneTransform()
        sx, sy, ox, oy = tr.m11(), tr.m22(), tr.dx(), tr.dy()

        def scene_rect(r):
            return (ox + r.x() * sx, oy + r.y() * sy, r.width() * sx, r.height() * sy)

        opacity = it.opacity()
        look = it._gpu_look() if hasattr(it, "_gpu_look") else None
        morph = look.get("morph") if look is not None else None
        clip, clipx, clip_r, fade = NO_CLIP, NO_CLIP, 0.0, 1.0
        parts = []
        if morph is not None:
            # 多选的那圈底色（没有投影 / 描边）在形态过渡里也画在底板下面
            for sf in layer.surfaces:
                if sf.get("fill") is not None and not sf.get("shadow", True):
                    b = sf["rect"]
                    parts.append(shape_record(scene_rect(b), sf["radius"] * sx, premul(sf["fill"]), ZERO4, 0.0,
                                              0.0, ZERO4, opacity, False))
            r = morph["rect"]
            parts.append(shape_record(scene_rect(r), morph["radius"] * sx, premul(look["fill"]),
                                      premul(morph["edge"]), morph["edge_w"] * sx, look["shadow"] * morph["lift"],
                                      premul(look["halo"]) if morph["halo"] else ZERO4, opacity,
                                      look["highlight"] and r.height() > 30))
            clip, clip_r = scene_rect(r), morph["radius"] * sx
            if morph["band"] is not None:
                clipx = scene_rect(morph["band"])
            fade = morph["fade"]
        elif look is not None:
            for sf in layer.surfaces:
                b = sf["rect"]
                edge = sf["edge"] if sf.get("fixed_edge") else look["edge"]
                fill = sf["fill"] if sf.get("fill") is not None else look["fill_color"]
                parts.append(shape_record(
                    scene_rect(b), sf["radius"] * sx, premul(fill), premul(edge),
                    sf["edge_w"] * sx, sf["shadow"] * sf["lift"] * look["lift"] if sf.get("shadow", True) else 0.0,
                    premul(look["halo"]) if sf["halo"] else ZERO4, opacity,
                    look["highlight"] and sf.get("shadow", True) and b.height() > 30))
        # 内容块：清晰度正好等于屏幕上的清晰度时按整数设备像素对齐（文字和静止前一样锐利）
        cam = getattr(self, "_cam_scale", 0.0)
        scale_r = layer.tiles_scale
        eff = cam * sx
        snap_ok = (not morph and scale_r > 0 and abs(sy - sx) <= 1e-6 * max(1.0, abs(sx))
                   and abs(scale_r - eff) <= 1e-4 * max(eff, 1e-6))
        tile_recs = []
        for t in sorted(layer.tiles.values(), key=lambda tile: tile.key):
            rec = texture_record(scene_rect(t.srect), opacity * fade, clip=clip, clip_radius=clip_r,
                                 clipx=clipx, snap=t.size if snap_ok else None, tex_scale=scale_r, item_scale=sx)
            tile_recs.append((t, rec))
        data_parts = list(parts)
        spans = []
        if parts:
            srb = tile_recs[0][0].srb if tile_recs else self.dummy_srb
            spans.append([srb, len(parts)])
        for t, rec in tile_recs:
            data_parts.append(rec)
            if spans and spans[-1][0] is t.srb:
                spans[-1][1] += 1
            else:
                spans.append([t.srb, 1])
        layer.data = b"".join(data_parts)
        layer.count = len(data_parts)
        layer.spans = [(srb, n) for srb, n in spans]
        br = self._content_rect(it)
        if morph is not None:
            br = br.united(morph["rect"])
        r = tr.mapRect(br)
        pad = SHAPE_PAD * max(abs(sx), abs(sy))
        layer.bounds = (r.left() - pad, r.top() - pad, r.right() + pad, r.bottom() + pad)

    def _assemble(self, batch):
        runs, chunks, first = [], [], 0
        for layer in self.order:
            if not layer.count:
                continue
            for srb, n in layer.spans:
                if n:
                    runs.append((layer, srb, first, n))
                    first += n
            chunks.append(layer.data)
        data = b"".join(chunks)
        if data:
            buf = self._buffer("node", len(data))
            batch.updateDynamicBuffer(buf, 0, data)
        self.node_runs = runs
        self.node_dirty = False

    # ---------------------------------------------------------- 连线
    def _sync_edges(self, batch):
        c = self.c
        rev = getattr(c, "_edge_rev", None)
        if rev is not None and rev == self.edge_rev:
            return
        self.edge_rev = rev
        cache, chunks, count = self.edge_cache, [], 0
        live = set()
        for nid, e in c.edges.items():
            live.add(nid)
            if e.key is None or getattr(e, "segs", None) is None:
                continue
            hit = cache.get(nid)
            if hit is None or hit[0] != e.key:
                pen = e.pen
                cubics = cubic_segments(e.start, e.segs)
                dashed = pen.style() == Qt.CustomDashLine or pen.style() == Qt.DashLine
                hit = cache[nid] = (e.key, edge_records(cubics, pen.widthF(), dashed, premul(pen.color())),
                                    len(cubics))
            chunks.append(hit[1])
            count += hit[2]
        for nid in list(cache):
            if nid not in live:
                del cache[nid]
        data = b"".join(chunks)
        if data:
            buf = self._buffer("edge", len(data))
            batch.updateDynamicBuffer(buf, 0, data)
        self.edge_count = count

    # ---------------------------------------------------------- 浮层：预览、跟着鼠标的图、输入框贴图、框选、游览箭头
    def _overlays(self, batch, s, tx, ty, dpr, W, H):
        view, c = self.view, self.c
        records, runs = [], []
        vt = view.viewportTransform()

        def add(rec, srb):
            records.append(rec)
            runs.append(srb)

        ghost = c.carry.get("ghost") if c.carry else None
        if ghost is not None and ghost.isVisible():
            dt = ghost.deviceTransform(vt)
            scale = max(0.01, abs(dt.m11()) * dpr)
            br = ghost.boundingRect()
            key = ("ghost", ghost.pixmap().cacheKey(), round(scale, 2), br.width(), br.height())
            entry = self._extra_texture(batch, "ghost", key,
                                        lambda it=ghost, br=br, scale=scale: self._paint_item(it, br, scale))
            if entry is not None:
                r = dt.mapRect(br)
                add(texture_record((r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr),
                                   ghost.opacity(), SPACE_DEVICE), entry[1])
        if c.preview.isVisible():
            it = c.preview
            dt = it.deviceTransform(vt)
            br = it.boundingRect()
            # 预览不随画布缩放（ItemIgnoresTransformations）：固定按 dpr 画一次，入场时的缩放动画只拉伸这张图
            scale = max(0.1, dpr)
            key = ("preview", getattr(it, "_rev", 0), round(scale, 3), br.width(), br.height())
            entry = self._extra_texture(batch, "preview", key,
                                        lambda it=it, br=br, scale=scale: self._paint_item(it, br, scale))
            if entry is not None:
                r = dt.mapRect(br)
                kx, ky = abs(dt.m11()) * dpr / scale, abs(dt.m22()) * dpr / scale
                snap = entry[0].pixelSize().toTuple() if abs(kx - 1.0) <= 0.002 and abs(ky - 1.0) <= 0.002 else None
                add(texture_record((r.x() * dpr, r.y() * dpr, r.width() * dpr, r.height() * dpr),
                                   it.opacity(), SPACE_DEVICE, snap=snap), entry[1])
        f = c._cfloat
        if f is not None and "pos" in f:
            pm = f["pm"]
            at = view.mapFrom(c, f["pos"])
            entry = self._extra_texture(batch, "float", pm.cacheKey(), lambda pm=pm: pm.toImage())
            if entry is not None:
                pd = pm.devicePixelRatio() or 1.0
                add(texture_record((round(at.x() * dpr), round(at.y() * dpr),
                                    pm.width() / pd * dpr, pm.height() / pd * dpr), 1.0, SPACE_DEVICE), entry[1])
        area = view.overlay_rect() if hasattr(view, "overlay_rect") else None
        if area is not None:
            area = area.intersected(QRectF(0, 0, W / dpr, H / dpr))
        if area is not None and not area.isEmpty():
            key = (view.overlay_key(), area.getRect(), round(dpr, 3))
            entry = self._extra_texture(batch, "ui", key, lambda area=area: self._paint_overlay(area, dpr))
            if entry is not None:
                add(texture_record((round(area.x() * dpr), round(area.y() * dpr),
                                    math.ceil(area.width() * dpr), math.ceil(area.height() * dpr)),
                                   1.0, SPACE_DEVICE), entry[1])
        if not records:
            return []
        data = b"".join(records)
        buf = self._buffer("over", len(data))
        batch.updateDynamicBuffer(buf, 0, data)
        return [(srb, i) for i, srb in enumerate(runs)]

    def _extra_texture(self, batch, name, key, make):
        hit = self.extra.get(name)
        if hit is not None and hit[2] == key:
            return hit
        img = make()
        if img is None or img.isNull():
            return None
        if img.format() != self.img_format:
            img = img.convertToFormat(self.img_format)
        size = QSize(img.width(), img.height())
        if hit is not None and hit[0].pixelSize() == size:
            tex, srb = hit[0], hit[1]
        else:
            if hit is not None:
                hit[1].deleteLater()
                hit[0].deleteLater()
            tex = self.rhi.newTexture(self.tex_format, size)
            self._check(tex.create(), "texture")
            srb = self.bindings(tex)
        batch.uploadTexture(tex, img)
        self.stats.upload_bytes += img.sizeInBytes()
        self.extra[name] = hit = (tex, srb, key)
        return hit

    def _paint_item(self, it, br, scale):
        from PySide6.QtWidgets import QStyleOptionGraphicsItem
        w, h = max(1, math.ceil(br.width() * scale)), max(1, math.ceil(br.height() * scale))
        img = QImage(w, h, self.img_format)
        img.fill(Qt.transparent)
        with QPainter(img) as p:
            p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing | QPainter.SmoothPixmapTransform)
            p.scale(w / br.width(), h / br.height())
            p.translate(-br.left(), -br.top())
            it.paint(p, QStyleOptionGraphicsItem(), None)
        return img

    def _paint_overlay(self, area, dpr):
        img = QImage(math.ceil(area.width() * dpr), math.ceil(area.height() * dpr), self.img_format)
        img.fill(Qt.transparent)
        img.setDevicePixelRatio(dpr)
        with QPainter(img) as p:
            p.translate(-area.topLeft())
            self.view._paint_overlays(p)
        return img


def _theme():
    from . import theme
    return theme


# ------------------------------------------------------------------ 接进 QGraphicsView 的视口
def available() -> bool:
    try:
        from PySide6.QtWidgets import QRhiWidget  # noqa: F401
        from PySide6.QtGui import QShader  # noqa: F401
    except ImportError:
        return False
    return all(os.path.exists(os.path.join(SHADER_DIR, f"{n}.qsb"))
               for n in ("quad.vert", "quad.frag", "edge.vert", "edge.frag", "bg.vert", "bg.frag"))


def wanted() -> bool:
    """SDD_COMPOSITOR=0 关（退回 0.8 的 OpenGL / 软件视口），=1 在其他平台上也打开（用 OpenGL 后端）。默认只在 Windows。"""
    env = os.environ.get("SDD_COMPOSITOR")
    if env == "0" or not available():
        return False
    if env == "1":
        return True
    from PySide6.QtWidgets import QApplication
    return sys.platform == "win32" and QApplication.platformName() == "windows"


def make_widget(view):
    from PySide6.QtWidgets import QRhiWidget

    class CompositorWidget(QRhiWidget):
        """QGraphicsView 的视口。事件仍由 QGraphicsView 处理；画面全由 Compositor 出。"""

        def __init__(self, view):
            super().__init__()
            self.comp = Compositor(view)
            api = os.environ.get("SDD_COMPOSITOR_API", "").lower()
            apis = {"d3d11": QRhiWidget.Api.Direct3D11, "d3d12": QRhiWidget.Api.Direct3D12,
                    "opengl": QRhiWidget.Api.OpenGL, "vulkan": QRhiWidget.Api.Vulkan, "null": QRhiWidget.Api.Null}
            if api in apis:
                self.setApi(apis[api])
            elif sys.platform == "win32":
                self.setApi(QRhiWidget.Api.Direct3D11)
            elif sys.platform == "darwin":
                self.setApi(QRhiWidget.Api.Metal)
            else:
                self.setApi(QRhiWidget.Api.OpenGL)
            self.initialized = False
            self._rhi_id = None

        def initialize(self, cb):
            try:
                rhi = self.rhi()
                rp = self.renderTarget().renderPassDescriptor()
                if self.comp.rhi is None or id(rhi) != self._rhi_id:
                    self.comp.create(rhi, rp)
                    self._rhi_id = id(rhi)
                else:
                    self.comp.set_render_pass(rp)
                self.initialized = True
            except Exception as exc:
                self._fail(exc)

        def render(self, cb):
            if self.comp.failed or self.comp.rhi is None:
                return
            try:
                if self.comp.render(cb, self.renderTarget(), self.colorTexture().pixelSize(),
                                    self.devicePixelRatioF()):
                    self.update()             # 还有内容图没画完：下一帧接着画
            except Exception as exc:
                self._fail(exc)

        def releaseResources(self):
            self.comp.release()
            self._rhi_id = None

        def _fail(self, exc):
            if self.comp.failed:
                return
            self.comp.mark_failed(repr(exc))
            try:
                from . import diag
                diag.exception("canvas.compositor", exc)
            except Exception:
                pass
            from PySide6.QtCore import QTimer
            QTimer.singleShot(0, self.comp.view.compositor_failed)

    return CompositorWidget(view)
