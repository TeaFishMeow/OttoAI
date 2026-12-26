"""v0.9 手感与开销：动画中的卡片底板用九宫格贴，正文只拍一次。"""
import os
import sys

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app  # noqa: F401,E402
from test_motion import _canvas, motion_on  # noqa: F401,E402


def _render(fn, dpr, scale, size=(420, 300)):
    img = QImage(int(size[0] * dpr), int(size[1] * dpr), QImage.Format_ARGB32_Premultiplied)
    img.setDevicePixelRatio(dpr)
    img.fill(Qt.transparent)
    with QPainter(img) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.scale(scale, scale)
        fn(p)
    return img


def _max_diff(a, b):
    worst = 0
    for y in range(0, a.height()):
        for x in range(0, a.width(), 1):
            ca, cb = a.pixelColor(x, y), b.pixelColor(x, y)
            worst = max(worst, abs(ca.red() - cb.red()), abs(ca.green() - cb.green()), abs(ca.blue() - cb.blue()),
                        abs(ca.alpha() - cb.alpha()))
    return worst


@pytest.mark.parametrize("dpr,scale", [(1.0, 1.0), (1.5, 1.0), (2.0, 1.0), (1.5, 0.75)])
@pytest.mark.parametrize("kind", ["card", "selected", "lifted", "fractional"])
def test_nine_patch_surface_matches_direct_drawing(qapp, dpr, scale, kind):
    """九宫格贴出来的底板和直接画的一样（卡片边的小数相位也画进样张，只允许抗锯齿边上一点差异）。"""
    from sdd import canvas, theme
    edge = QColor(theme.CARD_EDGE) if kind != "selected" else QColor(canvas.ACCENT)
    args = dict(radius=12.0, edge=edge, edge_w=1.5 if kind == "selected" else 1.0, halo=kind == "selected",
                lift=2.3 if kind == "lifted" else 1.0)
    # 卡片放在整数设备像素上：两种画法应当逐像素几乎一致
    r = QRectF(40, 32, 296, 200)              # ×1、×1.125、×1.5、×2 都落在整数设备像素上
    if kind == "fractional":
        r = QRectF(40.25, 31.5, 296.5, 200.75)
    direct = _render(lambda p: canvas._surface(p, r, **args), dpr, scale)
    tiled = _render(lambda p: canvas._draw_surface(p, r, **args), dpr, scale)
    # 相位取到 1/16 像素：不在整像素上的边最多差 1/32 像素，几层投影叠起来也就十几级灰度
    assert _max_diff(direct, tiled) <= (6 if kind != "fractional" else 20)


@pytest.mark.parametrize("mode", ["card", "open"])
@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
def test_layered_card_matches_direct_paint(app, mode, dpr):
    """正文快照 + 九宫格底板合成出来的卡片，和直接整张画的一样（1:1 贴，不糊）。"""
    c = _canvas(app, 2)
    it = list(c.items.values())[-1]
    it.node.mode = mode
    c.refresh_modes()
    c.finish_moves()
    br = it.boundingRect()

    def shot(fn):
        img = QImage(int((br.width() + 40) * dpr), int((br.height() + 40) * dpr), QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.transparent)
        with QPainter(img) as p:
            p.translate(20 - br.left(), 20 - br.top())
            fn(p)
        return img
    direct = shot(it._paint_body)
    it._morph_snap = None
    layered = shot(lambda p: it._paint_layered(p, live=True))
    assert it._morph_snap is not None and it._morph_snap[4]          # 记下了底板
    bad = []
    for y in range(direct.height()):
        for x in range(direct.width()):
            a, b = direct.pixelColor(x, y), layered.pixelColor(x, y)
            if max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue()),
                   abs(a.alpha() - b.alpha())) > 8:
                bad.append((x, y))
    if len(bad) > direct.width() * direct.height() * 0.002:
        ys = sorted({y for _, y in bad})
        xs = sorted({x for x, _ in bad})
        print("size", it._size, "br", br, "rows", ys[:10], ys[-10:], "cols", xs[:10], xs[-10:], len(bad))
        direct.save(f"/tmp/direct-{mode}-{dpr}.png")
        layered.save(f"/tmp/layered-{mode}-{dpr}.png")
    assert len(bad) <= direct.width() * direct.height() * 0.002


def test_large_card_snapshot_keeps_content_past_4096(app):
    """4 倍设备比例下超过 4096 设备像素的卡片：分层快照不能像以前那样把右边裁掉。"""
    from PySide6.QtWidgets import QApplication
    from sdd.store import DONE
    c = _canvas(app, 0)
    text = "这是一段很长的回答，用来检查卡片右侧的正文在超过 4096 设备像素时是否仍然完整。" * 30
    n = app.store.add_node(None, "解释一下这是什么情况" * 8, (), DONE, 0, 0, answer=text)
    n.mode, n.w, n.h = "open", 1120, 330
    c.sync()
    c.refresh_modes()
    c.finish_moves()
    QApplication.processEvents()
    it = c.items[n.id]
    assert it._size.width() == 1120 and it._size.height() >= 250
    W, H = 1120 * 4, it._size.height() * 4

    def shot(fn):
        img = QImage(W, H, QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(2.0)
        img.fill(Qt.transparent)
        with QPainter(img) as p:
            p.scale(2.0, 2.0)
            fn(p)
        return img

    direct = shot(it._paint_body)
    it._morph_snap = None
    layered = shot(lambda p: it._paint_layered(p, live=True))
    tiles = it._morph_snap[3]
    assert len(tiles.tiles) > 1 and tiles.width == W + 80    # 4 倍下 1140 逻辑宽 = 4560 设备像素，分块不再截断

    def bright(img):
        bits = img.constBits().tobytes()
        stride = img.bytesPerLine()
        count = 0
        for y in range(min(900, H)):
            row = bits[y * stride:(y + 1) * stride]
            for x in range(W - 260, W):
                b, g, r, a = row[x * 4:x * 4 + 4]
                if a > 128 and r > 120:
                    count += 1
        return count

    assert bright(direct) > 500
    assert bright(layered) >= bright(direct) * 0.9             # 右侧 260×900 区域和直接画一样有字


def test_look_change_reuses_text_snapshot(app, monkeypatch):
    """连续选中不同节点只变高亮 / 当前路径：正文快照复用，不再重排文字；底板、挂点和动作条仍按新状态画。"""
    from PySide6.QtWidgets import QApplication, QStyleOptionGraphicsItem
    c = _canvas(app, 2)
    it = list(c.items.values())[-1]
    it.node.mode = "open"
    c.refresh_modes()
    c.finish_moves()
    it._morph = None
    it._sync_cache()
    br = it.boundingRect()
    QApplication.processEvents()
    assert not c.view._zooming_cache

    def shot(fn):
        img = QImage(int(br.width() + 40), int(br.height() + 40), QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(1.0)
        img.fill(Qt.transparent)
        with QPainter(img) as p:
            p.translate(20 - br.left(), 20 - br.top())
            fn(p)
        return img

    bodies = []
    orig = type(it)._paint_body

    def counted(self, p):
        bodies.append(1)
        return orig(self, p)

    monkeypatch.setattr(type(it), "_paint_body", counted)
    opt = QStyleOptionGraphicsItem()
    it.update()                                     # 内容变了：整张画，不留快照
    shot(lambda p: it.paint(p, opt))
    assert len(bodies) == 1 and it._morph_snap is None and not it._snap_look
    bodies.clear()

    c.selected_id = it.node.id                    # 选中：拍一次正文快照
    it._look_update()
    shot(lambda p: it.paint(p, opt))
    assert len(bodies) == 1 and it._morph_snap is not None and it._snap_look
    bodies.clear()

    c.selected_id = None                          # 取消选中：复用同一张正文快照，只重画底板和动态部件
    it._look_update()
    layered = shot(lambda p: it.paint(p, opt))
    assert len(bodies) == 0
    direct = shot(it._paint_body)                 # 直接整张画作对照
    bad = 0
    for y in range(direct.height()):
        for x in range(direct.width()):
            a, b = direct.pixelColor(x, y), layered.pixelColor(x, y)
            if max(abs(a.red() - b.red()), abs(a.green() - b.green()), abs(a.blue() - b.blue()),
                   abs(a.alpha() - b.alpha())) > 8:
                bad += 1
    assert bad <= direct.width() * direct.height() * 0.002

    bodies.clear()
    it.update()                                   # 正文变了：快照作废，下次整张画
    shot(lambda p: it.paint(p, opt))
    assert len(bodies) == 1 and it._morph_snap is None and not it._snap_look


def test_hover_settles_without_relaying_out(app, motion_on, monkeypatch):
    """悬停：正文排一次；动画结束后设备缓存用同一张快照重建，不再排版。"""
    from sdd import motion
    c = _canvas(app, 2)
    it = list(c.items.values())[-1]
    it.node.mode = "open"
    c.refresh_modes()
    c.finish_moves()
    c.view.centerOn(it)
    vp = c.view.viewport()
    import time
    t0 = time.perf_counter()
    while it._morph is not None and time.perf_counter() - t0 < 2:     # 先等展开的过渡走完
        motion.ticker()._advance(time.perf_counter())
    vp.repaint()
    bodies = []
    orig = type(it)._paint_body
    monkeypatch.setattr(type(it), "_paint_body", lambda self, p: bodies.append(1) or orig(self, p))
    it.set_hovered(True)
    t0 = time.perf_counter()
    while it._hover_anim and time.perf_counter() - t0 < 2:
        motion.ticker()._advance(time.perf_counter())
        vp.repaint()
    assert not it._hover_anim
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()          # 场景的重画请求是排队处理的
    vp.repaint()
    assert len(bodies) == 1
    assert it._morph_snap is None                                   # 用完就放掉


def test_gpu_hot_edges_draw_in_background_then_cool_back(app):
    """GPU 视口：刚动过的连线不逐个走场景项 paint()，隐藏后在背景里合并画；静下来换回设备缓存项。"""
    import time
    from PySide6.QtWidgets import QGraphicsItem, QApplication
    c = _canvas(app, 3)
    v = c.view
    v.gpu = True
    try:
        it = list(c.items.values())[-1]
        nid = it.node.id
        c._hot_edges.clear()
        it.moveBy(0, 30)
        c.on_item_moved((nid,))
        e = c.edges[nid]
        assert nid in c._hot_edges and not e.isVisible() and e.hot_until
        r = c.scene.itemsBoundingRect().adjusted(-40, -40, 40, 40)

        def shot():
            img = QImage(r.size().toSize(), QImage.Format_ARGB32_Premultiplied)
            img.fill(0)
            with QPainter(img) as p:
                p.translate(-r.topLeft())
                c.scene.drawBackground(p, r)
            return img

        drawn = shot()
        saved = set(c._hot_edges)
        c._hot_edges.clear()
        c.scene._zoom_hot = None
        assert shot() != drawn                           # 热连线确实在背景里画了
        c._hot_edges.update(saved)
        c.scene._zoom_hot = None
        e.hot_until = time.perf_counter() - 1
        c._cool_edges()
        assert nid not in c._hot_edges and e.isVisible()
        assert e.cacheMode() == QGraphicsItem.DeviceCoordinateCache
    finally:
        v.gpu = False
        for e in c.edges.values():
            e.hide()


def test_toolbar_is_a_picture_while_the_raster_view_moves(app):
    """软件视口平移时工具条换成贴图（画面上一样），真的工具条停在外面；停稳后放回原处。"""
    from PySide6.QtCore import QRect
    c = _canvas(app, 3)
    assert not c.view.gpu
    home = c.toolbar.pos()
    c.view._pan = QPointF(0, 0)
    try:
        assert c.view.pan_by(-10, 0)
        c.reposition_overlays()
        assert c._tfloat is not None and c.toolbar.pos() == c.PARK
        during = c.grab(QRect(home, c.toolbar.size())).toImage()
        c._settle_toolbar()
        assert c._tfloat is not None                            # 还在拖：继续用贴图
    finally:
        c.view._pan = None
    c._settle_toolbar()
    assert c._tfloat is None and c.toolbar.pos() == home
    real = c.grab(QRect(home, c.toolbar.size())).toImage()
    # 贴图和真的工具条叠在同一幅画面上看起来一样（预乘 alpha 多合成一次，只有取整误差）
    assert _max_diff(real, during) <= 4


def test_composer_is_a_picture_while_the_raster_view_moves(app):
    """软件视口也把输入框换成贴图；贴图和真的输入框叠在同一幅画面上一样，焦点不动，停稳后放回。"""
    from PySide6.QtCore import QRect
    c = _canvas(app, 3)
    nid = list(c.items)[-1]
    c.select(nid, frame=False)
    c.finish_moves()
    c.composer.edit.setPlainText("缩放时接着打字")
    c.composer.edit.setFocus()
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    c.reposition_overlays()                       # 先按新内容排好
    QApplication.processEvents()
    home = c.composer.pos()
    c.view._pan = QPointF(0, 0)
    try:
        c.reposition_overlays()
        assert c._cfloat is not None and c.composer.pos() == c.PARK
        assert c.composer.edit.hasFocus()
        during = c.grab(QRect(home, c.composer.size())).toImage()
    finally:
        c.view._pan = None
    c._settle_composer()
    c._settle_toolbar()
    assert c._cfloat is None and c.composer.pos() == home and c.composer.edit.hasFocus()
    real = c.grab(QRect(home, c.composer.size())).toImage()
    assert _max_diff(real, during) <= 4


def test_composer_is_a_picture_while_selected_node_slides(app, motion_on):
    """整理 / 撤销时选中的节点也会滑走：输入框同样换成贴图跟手，不每帧挪真的小部件、重排内容。"""
    c = _canvas(app, 3)
    nid = list(c.items)[-1]
    c.select(nid, frame=False)
    c.finish_moves()
    c._settle_composer()
    c._settle_toolbar()
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    node = c.store.nodes[nid]
    c._move_to({nid: (node.x + 120, node.y + 40)})
    assert c._move_anim is not None
    layouts = []
    orig = c.composer.set_context
    c.composer.set_context = lambda *a, **k: layouts.append(1) or orig(*a, **k)
    try:
        for fraction in (0.1, 0.35, 0.7):
            c._move_anim.step(fraction)
            assert c._cfloat is not None and c._composer_parked()
        assert layouts == []                       # 滑动中不重排输入框
        c.finish_moves()
        c._settle_composer()
    finally:
        c.composer.set_context = orig
    assert c._cfloat is None and not c._composer_parked()
    assert (c.composer.x(), c.composer.y()) == c._composer_pos(c.items[nid])


def test_toolbar_stays_real_on_resize_and_hide(app):
    c = _canvas(app, 1)
    home = c.toolbar.pos()
    c.view._pan = QPointF(0, 0)
    c.reposition_overlays()
    assert c._tfloat is not None
    c.view._pan = None
    c.update_provider_label()                                   # 工具条内容变了：先放回真的再排
    assert c._tfloat is None and c.toolbar.pos() == home
    c.view._pan = QPointF(0, 0)
    c.reposition_overlays()
    c.view._pan = None
    c.hide_canvas()
    assert c._tfloat is None and c.toolbar.pos() == home


@pytest.mark.parametrize("dpr,scale", [(1.0, 1.0), (1.5, 1.0), (2.0, 1.0), (1.5, 0.75)])
@pytest.mark.parametrize("size,radius", [((240, 24), 12.0), ((60, 20), 10.0)])
def test_short_pill_surface_matches_direct_drawing(qapp, dpr, scale, size, radius):
    """太矮的提示词条 / 药丸：横向三段的样张和直接画的一样（圆角原样贴，中间直边横向拉）。"""
    from sdd import canvas, theme
    args = dict(radius=radius, edge=QColor(theme.CARD_EDGE), edge_w=1.0, halo=False, lift=1.0)
    r = QRectF(40, 32, size[0], size[1])
    direct = _render(lambda p: canvas._surface(p, r, **args), dpr, scale)
    tiled = _render(lambda p: canvas._draw_surface(p, r, **args), dpr, scale)
    assert _max_diff(direct, tiled) <= 8


def test_nine_patch_falls_back_for_small_or_rotated(qapp):
    from sdd import canvas, theme
    calls = []
    orig = canvas._surface
    canvas._surface = lambda *a, **k: calls.append(1) or orig(*a, **k)
    try:
        _render(lambda p: canvas._draw_surface(p, QRectF(10, 10, 60, 20), 10, QColor(theme.CARD_EDGE)), 1.0, 1.0)
        assert len(calls) == 0                         # 药丸：横向三段贴，不再每帧重画投影
        _render(lambda p: canvas._draw_surface(p, QRectF(10, 10, 20, 20), 10, QColor(theme.CARD_EDGE)), 1.0, 1.0)
        assert len(calls) == 1                         # 太窄、没有直的中间段：直接画
        _render(lambda p: (p.rotate(5), canvas._draw_surface(p, QRectF(10, 10, 200, 120), 12,
                                                             QColor(theme.CARD_EDGE))), 1.0, 1.0)
        assert len(calls) == 2
    finally:
        canvas._surface = orig
