"""v0.8.0 手感：缩放到头的橡皮筋、拖动节点时"拿起来"、工具条按钮按下回弹、帧时钟跟着画面交换走、GPU 视口的开关。"""
import math
import os
import sys

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app, send_mouse, wait_until  # noqa: F401,E402
from test_motion import _canvas, _wheel, motion_on  # noqa: F401,E402


def test_scroll_step_is_frame_rate_independent():
    from sdd.motion import scroll_step

    def sample(hz):
        x = v = 0.0
        for target in (60, 120, 10):
            for _ in range(hz // 10):
                y, v = scroll_step(x, target, v, 1 / hz)
                assert min(x, target) <= y <= max(x, target)
                x = y
            yield x

    assert list(sample(240)) == pytest.approx(list(sample(60)))


def test_raster_edge_damage_covers_old_and_new_paths(app):
    c = _canvas(app, 3)
    nid = next(reversed(c.items))
    old = c.edges[nid].boundingRect()
    c.items[nid].moveBy(0, 120)
    damage = c.sync_edges((nid,))
    new = c.edges[nid].boundingRect()
    assert new != old
    assert len(damage) == 1 and damage[0].contains(old) and damage[0].contains(new)
    assert c.sync_edges((nid,)) == []
    assert c.sync_edges() is None


def test_raster_grid_matches_fully_settled_frame(app):
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QImage, QPainter
    c = _canvas(app, 1)
    v = c.view
    v.scale(0.813, 0.813)

    def background():
        img = QImage(900, 600, QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(1.5)
        img.fill(0)
        with QPainter(img) as p:
            p.setWorldTransform(v.viewportTransform())
            c.scene.drawBackground(p, QRectF(-2000, -2000, 4000, 4000))
        return img

    v._begin_zoom_cache()
    moving = background()
    v._end_zoom_cache()
    assert moving == background()
    assert c.scene._zoom_grid is None


def test_travel_sleeps_in_dead_zone_and_restarts(app):
    from sdd import motion
    v = _canvas(app, 1).view
    vp = v.viewport()
    o = vp.rect().center()
    send_mouse(vp, QEvent.MouseButtonPress, o, Qt.RightButton, Qt.RightButton)
    send_mouse(vp, QEvent.MouseMove, o + QPoint(100, 0), Qt.NoButton, Qt.RightButton)
    send_mouse(vp, QEvent.MouseMove, o, Qt.NoButton, Qt.RightButton)
    assert wait_until(lambda: not motion.ticker().has(v._travel_key), 1)
    assert v.travel['active']
    send_mouse(vp, QEvent.MouseMove, o + QPoint(150, 0), Qt.NoButton, Qt.RightButton)
    assert motion.ticker().has(v._travel_key)
    send_mouse(vp, QEvent.MouseButtonRelease, o, Qt.RightButton, Qt.NoButton)
    assert not motion.ticker().has(v._travel_key)


def test_icon_face_reused_until_state_changes(qapp):
    from sdd.icons import IconButton
    button = IconButton('test-cache', 'fit', checkable=True)
    button.grab()
    first = button._face
    button.grab()
    assert button._face is first and first is not None
    button.setChecked(True)
    button.grab()
    assert button._face is not first


def test_rubber_zoom_formula():
    from sdd.canvas import View
    lo, hi, d = math.log(0.08), math.log(2.5), View.ZOOM_OVER
    assert View.rubber_zoom(0.0, lo, hi, d) == 0.0                        # 范围内原样
    over = [View.rubber_zoom(hi + x, lo, hi, d) - hi for x in (0.05, 0.2, 1.0, 10.0)]
    assert all(0 < a < b < d for a, b in zip(over, over[1:]))            # 越推越难，永远到不了 d
    assert View.rubber_zoom(lo - 0.3, lo, hi, d) < lo


def test_wheel_zoom_preserves_velocity_and_brakes_on_reversal(app, motion_on):
    v = _canvas(app, 1).view
    pos = QPoint(300, 200)
    _wheel(v.viewport(), pos, 120)
    v._zoom_tick(0, 1 / 60)
    speed = v._zoom_velocity
    assert speed > 0
    _wheel(v.viewport(), pos, 120)
    assert v._zoom_velocity == speed
    v._zoom_tick(0, 1 / 60)
    peak = v.transform().m11()
    _wheel(v.viewport(), pos, -360)
    v._zoom_tick(0, 1 / 240)
    assert v._zoom_velocity < 0 and v._zoom_target < v.transform().m11() < peak
    assert wait_until(lambda: v._zoom_target is None, 2)
    assert v._zoom_velocity == 0


def test_zoom_past_max_stretches_then_springs_back(app, motion_on):
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    pos = QPoint(300, 200)
    v.resetTransform()
    v.scale(2.4, 2.4)
    for _ in range(4):
        _wheel(vp, pos, 240)                         # 推过上限
    assert v._zoom_target > v.ZOOM_MAX
    assert v._zoom_target < v.ZOOM_MAX * math.exp(v.ZOOM_OVER)
    peak = []
    assert wait_until(lambda: (peak.append(v.transform().m11()) or False) or
                      (max(peak) > v.ZOOM_MAX * 1.01 and abs(v.transform().m11() - v.ZOOM_MAX) < 1e-3), 3)
    assert wait_until(lambda: v._zoom_target is None, 2)
    assert v.transform().m11() == pytest.approx(v.ZOOM_MAX, rel=1e-3)


def test_dragged_node_lifts_and_settles(app, motion_on):
    c = _canvas(app, 1)
    it = next(iter(c.items.values()))
    vp = c.view.viewport()
    p0 = c.view.mapFromScene(it.mapToScene(QPointF(7, 40)))  # 卡片边缘拖动，正文手势用于选字
    send_mouse(vp, QEvent.MouseButtonPress, p0, Qt.LeftButton, Qt.LeftButton)
    for k in range(1, 6):
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(8 * k, 0), Qt.NoButton, Qt.LeftButton)
    assert it._lifted and it.zValue() > 1
    assert wait_until(lambda: it._lift_t > 0.9, 2) and it.scale() > 1.02
    send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(40, 0), Qt.LeftButton, Qt.NoButton)
    assert wait_until(lambda: it._lift_t == 0.0 and it.scale() == 1.0, 2)
    assert it.zValue() == 1


def test_lift_reuses_text_and_respects_motion_switch(app, motion_on, monkeypatch):
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QGraphicsItem
    from sdd import motion
    c = _canvas(app, 1)
    it = next(iter(c.items.values()))
    it.set_hover_t(True)
    it.set_lifted(True)
    image = QImage(600, 400, QImage.Format_ARGB32_Premultiplied)
    bodies = []
    orig = type(it)._paint_body
    monkeypatch.setattr(type(it), "_paint_body", lambda self, p: bodies.append(1) or orig(self, p))
    with QPainter(image) as painter:
        for amount in (0.25, 0.5, 0.75):
            it._apply_lift(amount)
            painter.setWorldTransform(it.sceneTransform())
            it.paint(painter, None)
            if amount == 0.25:
                snaps = it._morph_snap
            assert it._morph_snap is snaps and snaps is not None
    assert len(bodies) == 1                    # 正文只排一次：底板按浮起程度每帧用九宫格画
    monkeypatch.setenv("SDD_MOTION", "0")
    it.set_hover_t(False)
    assert it.cacheMode() == QGraphicsItem.NoCache
    it.set_lifted(False)
    assert it.cacheMode() == QGraphicsItem.DeviceCoordinateCache
    assert not any(motion.ticker().has((key, id(it))) for key in ("hover", "lift"))
    assert it.scale() == 1 and it.zValue() == 1


def test_icon_button_press_springs(app, motion_on):
    b = app.canvas.b_fit
    app.canvas.show_canvas()
    QApplication.processEvents()
    c = b.rect().center()
    send_mouse(b, QEvent.MouseButtonPress, c, Qt.LeftButton, Qt.LeftButton)
    assert wait_until(lambda: getattr(b, "_press_t", 0) > 0.9, 2)
    b.grab()                                              # 按下态能画
    send_mouse(b, QEvent.MouseButtonRelease, c, Qt.LeftButton, Qt.NoButton)
    assert wait_until(lambda: b._press_t == 0.0, 2)


def test_ticker_advances_on_frame_swap(motion_on, qapp, monkeypatch):
    from types import SimpleNamespace
    motion = motion_on
    t = motion.Ticker()
    seen = []
    t.add("swap-test", lambda now, dt: seen.append(now) or len(seen) < 3)
    # 调度器可以在两次调用之间抢占线程。给这两次交换确定的时间戳，兜底仍跑真实定时器。
    stamps = iter((t._last + 0.010, t._last + 0.011))
    with monkeypatch.context() as clock:
        clock.setattr(motion, "time", SimpleNamespace(perf_counter=lambda: next(stamps)))
        t.on_swap()                                       # 交换一帧 = 前进一步
        assert len(seen) == 1
        t.on_swap()                                       # 1.5ms 内重复的交换不重复推进
        assert len(seen) == 1
    assert wait_until(lambda: "swap-test" not in t._subs, 2)   # 没有交换时定时器兜底


def test_swap_timeout_recovers_without_querying_screens_per_frame(motion_on, qapp, monkeypatch):
    calls = []
    monkeypatch.setattr(motion_on, 'refresh_hz', lambda: calls.append(1) or 100)
    ticker = motion_on.Ticker()
    ticker.add('animation', lambda now, dt: True)
    try:
        for _ in range(4):
            ticker._last -= 0.01
            ticker.on_swap()
        assert len(calls) == 1 and ticker._timer.interval() == 15
        ticker._tick()
        assert ticker._timer.interval() == 10
    finally:
        ticker.remove('animation')
    assert not ticker._timer.isActive()


def test_gpu_switch(monkeypatch, qapp):
    from sdd import canvas
    monkeypatch.setenv("SDD_GPU", "0")
    assert not canvas.gpu_wanted()
    monkeypatch.setenv("SDD_GPU", "1")
    assert canvas.gpu_wanted()
    monkeypatch.delenv("SDD_GPU")
    assert canvas.gpu_wanted() == (sys.platform == "win32" and QApplication.platformName() == "windows")


def test_gpu_only_on_screens_driven_by_the_gl_gpu():
    """笔记本内屏接核显：独显 GL 画的帧要跨显卡拷，比软件视口还慢（Windows 内屏 240Hz：28 vs 65 帧/秒）。"""
    from sdd.canvas import same_gpu
    nv = "NVIDIA GeForce RTX 5070 Ti Laptop GPU/PCIe/SSE2"
    assert same_gpu("NVIDIA GeForce RTX 5070 Ti Laptop GPU", nv)
    assert not same_gpu("Intel(R) Graphics", nv)
    assert not same_gpu("AMD Radeon(TM) 890M Graphics", nv)
    assert same_gpu("AMD Radeon(TM) Graphics", "AMD Radeon(TM) Graphics")
    assert same_gpu("", nv) and same_gpu("Intel(R) Graphics", "")      # 不知道 → 照旧用 GPU


def test_slow_gpu_pan_marks_the_screen(app):
    c = _canvas(app, 3)
    v = c.view
    v.gpu = True
    try:
        v._swaps = [0.006] * 30                           # 每帧 6ms：没事
        v.gpu_gesture_end()
        assert not v.gpu_slow
        v._swaps = [0.050] * 30                           # 每帧 50ms（> 60Hz 下 2.5 帧；240Hz 屏上门槛是 25ms）
        v.gpu_gesture_end()
        assert v.gpu_slow == {c.screen().name()}
        v.gpu_slow.clear()
        v._swaps = [0.031] * 5                            # 样本太少不算
        v.gpu_gesture_end()
        assert not v.gpu_slow
    finally:
        v.gpu = False


def test_raster_draws_edges_in_background_not_as_items(app):
    """软件视口：连线当场景项时 Windows 内屏平移每帧 21ms（隐藏连线 4ms）；改回 0.7.0 的背景里一遍画完。"""
    from PySide6.QtGui import QImage, QPainter
    c = _canvas(app, 3)
    assert not c.view.gpu and c.edges
    assert not any(e.isVisible() for e in c.edges.values())
    r = c.scene.itemsBoundingRect().adjusted(-20, -20, 20, 20)

    def shot():
        img = QImage(int(r.width()), int(r.height()), QImage.Format_ARGB32_Premultiplied)
        img.fill(0)
        p = QPainter(img)
        c.scene.render(p, source=r)
        p.end()
        return img
    with_edges = shot()
    saved = dict(c.edges)
    c.edges.clear()
    try:
        assert shot() != with_edges                       # 背景里确实画了连线
    finally:
        c.edges.update(saved)


def test_zoom_draws_edges_and_invalidates_moved_paths(app):
    from PySide6.QtGui import QImage, QPainter
    from PySide6.QtWidgets import QGraphicsItem
    c = _canvas(app, 3)
    v = c.view
    v.gpu = True
    try:
        for edge in c.edges.values():
            edge.show()
        v._begin_zoom_cache()
        assert all(not e.isVisible() for e in c.edges.values())
        r = c.scene.itemsBoundingRect().adjusted(-80, -80, 80, 80)

        def background():
            img = QImage(r.size().toSize(), QImage.Format_ARGB32_Premultiplied)
            img.fill(0)
            with QPainter(img) as p:
                p.translate(-r.topLeft())
                c.scene.drawBackground(p, r)
            return img

        original = background()
        assert c.scene._zoom_edges is not None
        last = c.items[list(c.items)[-1]]
        last.moveBy(0, 50)
        c.on_item_moved((last.node.id,))
        assert c.scene._zoom_edges is None
        assert background() != original
        v._end_zoom_cache()
        assert c.scene._zoom_edges is None and all(e.isVisible() for e in c.edges.values())
        assert all(it.cacheMode() == QGraphicsItem.DeviceCoordinateCache for it in c.items.values())
    finally:
        v.gpu = False
        for edge in c.edges.values():
            edge.hide()


def test_zoom_matches_scene_and_refreshes_changed_content(app, monkeypatch):
    """强制进 GPU 的贴图分支，拿相同画面和 Qt 原本的绘制结果逐像素比。"""
    c = _canvas(app, 3)
    v = c.view
    back, front, other = c.items.values()
    front.set_mode("card")
    back.setPos(-130, -70)
    front.setPos(-80, -35)
    front.setZValue(3)
    other.setPos(0, -20)
    c.on_item_moved()
    v._begin_zoom_cache()
    v._zoom_idle.stop()
    try:
        standard = v.viewport().grab().toImage()
        v.gpu = True
        paint = v._paint_zoom
        drawn = []

        def track():
            drawn.append(paint())
            return drawn[-1]

        monkeypatch.setattr(v, "_paint_zoom", track)
        assert v.viewport().grab().toImage() == standard
        assert drawn[-1]
        snap = front._zoom_snap
        front.node.prompt = "Edited during zoom"
        front.relayout()
        assert v.viewport().grab().toImage() != standard
        assert drawn[-1] and front._zoom_snap is not snap
        front.set_lifted(True)
        v.viewport().grab()
        assert not drawn[-1]
        front.set_lifted(False)
        c.on_item_moved()
        c.scene.addRect(0, 0, 40, 30)
        v.viewport().grab()
        assert not drawn[-1]
    finally:
        v.gpu = False
        v._end_zoom_cache()
    assert all(it._zoom_snap is None for it in c.items.values())


def test_pan_cache_survives_translation_but_not_content_changes(app):
    from sdd.glpan import PanCache

    c = _canvas(app, 10)
    v = c.view
    it = next(iter(c.items.values()))
    cache = v._pan_cache = PanCache(v.viewport())
    try:
        cache._key = object()
        v.pan_by(30, -16)
        QApplication.processEvents()
        assert cache._key is not None
        for change in (it.update, it._repaint_snapshot, c.view.bg_dirty):
            cache._key = object()
            change()
            assert cache._key is None
    finally:
        v._pan_cache = None


def test_opening_one_card_does_not_relayout_the_composer_every_frame(app, monkeypatch):
    c = _canvas(app, 3)
    first, neighbor, _ = c.items.values()
    c.select(first.node.id, frame=False)
    c.finish_moves()
    calls = []
    with monkeypatch.context() as m:
        m.setenv("SDD_MOTION", "1")
        m.setattr(c, "reposition_overlays", lambda: calls.append(True))
        c._move_to({neighbor.node.id: (neighbor.x() + 150, neighbor.y())})
        for fraction in (0.1, 0.3, 0.6, 0.9):
            c._move_anim.step(fraction)
        assert calls == []
        c.finish_moves()
        assert len(calls) == 1
    assert c._move_anim is None


def test_gpu_keeps_warm_while_cursor_moves(app):
    """闲了之后的第一帧在 Windows 上要等约 50ms：光标移动时、90ms 没出帧就补一帧，最多这么频繁。"""
    import time as _t
    c = _canvas(app, 3)
    v = c.view
    v.gpu = True
    try:
        v._last_swap = 0.0
        v._keep_warm()
        first = v._last_swap
        assert first > 0                                  # 补了一帧
        v._keep_warm()
        assert v._last_swap == first                      # 90ms 内不再补
        v._last_swap = _t.perf_counter() - 0.2
        v._keep_warm()
        assert v._last_swap > first
    finally:
        v.gpu = False


def test_edges_are_cached_items_and_follow_nodes(app):
    """0.7.1 的回归：连线代码被留在 return 后面，一条线都没画。现在每条连线是一个带缓存的场景项。"""
    from sdd import canvas
    c = _canvas(app, 3)
    c.grab()
    assert len(c.edges) == 2 and all(isinstance(e, canvas.EdgeItem) for e in c.edges.values())
    assert all(not e.path.isEmpty() for e in c.edges.values())
    # 点击检测照旧只看到节点
    e = next(iter(c.edges.values()))
    mid = e.path.pointAtPercent(0.5)
    assert c._item_at_scene(mid) is None or isinstance(c._item_at_scene(mid), canvas.NodeItem)
    assert not isinstance(c.view.itemAt(c.view.mapFromScene(mid)), canvas.EdgeItem)
    # 挪一个节点：只有和它相连的连线重算
    ids = list(c.items)
    keys = {k: v.key for k, v in c.edges.items()}
    last = c.items[ids[-1]]
    last.setPos(last.pos() + QPointF(0, 60))
    c.on_item_moved()
    c.grab()
    assert c.edges[ids[-1]].key != keys[ids[-1]]
    assert c.edges[ids[1]].key == keys[ids[1]]
    # 删掉节点，连线跟着删
    app.store.delete_subtree(ids[-1])
    c.sync()
    c.grab()
    assert ids[-1] not in c.edges and len(c.edges) == 1


def test_composer_floats_as_a_picture_while_dragging_on_gpu(app, motion_on):
    """GPU 视口：拖着选中的节点时，输入框换成贴图跟着走（不再每帧挪 CPU 小部件），停下后换回真的、焦点还在。"""
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    it = next(iter(c.items.values()))
    v.gpu = True                                          # 离屏没有 GL：只测逻辑（贴图画在软件视口上一样）
    try:
        p0 = v.mapFromScene(it.mapToScene(QPointF(7, 40)))
        send_mouse(vp, QEvent.MouseButtonPress, p0, Qt.LeftButton, Qt.LeftButton)
        assert c.composer.isVisible()
        for k in range(1, 8):
            send_mouse(vp, QEvent.MouseMove, p0 + QPoint(10 * k, 0), Qt.NoButton, Qt.LeftButton)
        assert c._cfloat is not None and c._composer_parked() and c.composer_shown()
        c.grab()                                          # 贴图能画
        send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(70, 0), Qt.LeftButton, Qt.NoButton)
        assert not v.item_drag
        assert wait_until(lambda: c._cfloat is None and c.composer.isVisible(), 2)
        want = c._composer_pos(it)
        assert (c.composer.x(), c.composer.y()) == want
    finally:
        v.gpu = False


def test_typing_while_zooming_keeps_focus_and_every_key(app, motion_on):
    """Windows 实测回归（0.8.0）：输入框有焦点 → 打 A → 滚轮缩放 → 首帧后对"当前焦点"打 B → 停稳后打 C。
    0.7.0 得 ABC；0.8.0 缩放中把输入框藏起来，焦点跳到 IconButton，B 丢了（得 AC）。"""
    from PySide6.QtTest import QTest
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    nid = next(iter(c.items))
    v.gpu = True
    try:
        c.select(nid, frame=False)
        ed = c.composer.edit
        ed.setFocus()
        ed.clear()
        QApplication.processEvents()
        assert QApplication.focusWidget() is ed
        QTest.keyClicks(QApplication.focusWidget(), "A")
        _wheel(vp, QPoint(vp.width() // 2, vp.height() // 2), 120)
        assert wait_until(lambda: c._cfloat is not None, 2)
        during = QApplication.focusWidget()
        assert during is ed and c.composer.isVisible()
        before = c._cfloat["pm"].cacheKey()
        QTest.keyClicks(during, "B")
        assert c._cfloat["pm"].cacheKey() != before      # 贴图跟着重拍：缩放中也看得到新打的字
        assert wait_until(lambda: c._cfloat is None and not v.navigating(), 3)
        QTest.keyClicks(QApplication.focusWidget(), "C")
        assert ed.toPlainText() == "ABC"
        assert QApplication.focusWidget() is ed
        assert (c.composer.x(), c.composer.y()) == c._composer_pos(c.items[nid])
    finally:
        v.gpu = False


def test_ime_composition_brings_real_composer_back(app, motion_on):
    """缩放中开始用输入法组字：立刻换回真的输入框（候选窗要贴着真的光标），组字期间不再换贴图。"""
    from PySide6.QtGui import QInputMethodEvent
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    v.gpu = True
    try:
        c.select(next(iter(c.items)), frame=False)
        c.composer.edit.setFocus()
        _wheel(vp, QPoint(vp.width() // 2, vp.height() // 2), 120)
        assert wait_until(lambda: c._cfloat is not None, 2)
        assert c._composer_parked()
        QApplication.sendEvent(c.composer.edit, QInputMethodEvent("ni", []))
        assert c._cfloat is None and not c._composer_parked() and c.composer.composing
        c.reposition_overlays()                          # 还在缩放：组字期间直接挪真的
        assert c._cfloat is None
        ev = QInputMethodEvent()
        ev.setCommitString("你")
        QApplication.sendEvent(c.composer.edit, ev)
        assert not c.composer.composing and "你" in c.composer.edit.toPlainText()
    finally:
        v.gpu = False


def test_floating_composer_respects_deselect(app, motion_on):
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    it = next(iter(c.items.values()))
    v.gpu = True
    try:
        p0 = v.mapFromScene(it.mapToScene(QPointF(40, 40)))
        send_mouse(vp, QEvent.MouseButtonPress, p0, Qt.LeftButton, Qt.LeftButton)
        for k in range(1, 5):
            send_mouse(vp, QEvent.MouseMove, p0 + QPoint(10 * k, 0), Qt.NoButton, Qt.LeftButton)
        send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(40, 0), Qt.LeftButton, Qt.NoButton)
        c.select(None)                                    # 停下前取消选择：不能再冒出来
        QApplication.processEvents()
        assert wait_until(lambda: c._cfloat is None, 2)
        assert not c.composer.isVisible()
    finally:
        v.gpu = False


def test_gpu_pan_moves_at_most_once_per_frame(app, motion_on):
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    v.gpu = True
    try:
        p0 = QPoint(200, 600)
        before = v.mapToScene(p0)
        send_mouse(vp, QEvent.MouseButtonPress, p0, Qt.MiddleButton, Qt.MiddleButton)
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(6, 0), Qt.NoButton, Qt.MiddleButton)
        assert abs((before - v.mapToScene(p0)).x() - 6) < 1.01      # 这一帧第一次：立刻挪
        for k in range(2, 6):                                         # 同一帧里又来了几个：攒着
            send_mouse(vp, QEvent.MouseMove, p0 + QPoint(6 * k, 0), Qt.NoButton, Qt.MiddleButton)
        assert abs((before - v.mapToScene(p0)).x() - 6) < 1.01
        v._pan_swapped()                                              # 画面交换：一次挪完
        assert abs((before - v.mapToScene(p0)).x() - 30) < 1.01
        v._pan_swapped()
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(36, 0), Qt.NoButton, Qt.MiddleButton)
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(40, 0), Qt.NoButton, Qt.MiddleButton)
        send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(40, 0), Qt.MiddleButton, Qt.NoButton)
        assert abs((before - v.mapToScene(p0)).x() - 40) < 1.01      # 松手时没挪的部分补上
    finally:
        v.gpu = False


def test_fractional_pan_waits_for_swap_only_if_it_drew(app, motion_on, monkeypatch):
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    monkeypatch.setattr(v, "devicePixelRatioF", lambda: 1.5)
    v.gpu = True
    try:
        p0 = QPoint(210, 620)
        origin = v.mapToScene(p0)
        send_mouse(vp, QEvent.MouseButtonPress, p0, Qt.MiddleButton, Qt.MiddleButton)
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(1, 0), Qt.NoButton, Qt.MiddleButton)
        assert not v._pan_busy and v.mapToScene(p0) == origin
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(2, 0), Qt.NoButton, Qt.MiddleButton)
        assert v._pan_busy and v.mapToScene(p0) != origin
        send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(14, 0), Qt.MiddleButton, Qt.NoButton)
        moved = (origin - v.mapToScene(p0)).x() * v.transform().m11()
        assert abs(moved - 14) < 0.01 and not v._pan_busy
    finally:
        v.gpu = False


def test_session_history_refreshes_once_and_reuses_settled_cards(app, monkeypatch):
    from sdd import canvas
    from sdd.store import AgentSession, DONE

    c = app.canvas
    ses = AgentSession("synthetic", "psmux", "history")
    head = app.store.add_session(ses)
    last = app.store.add_node(head.id, "latest", status=DONE, answer="answer", session_id=ses.id)
    c.sync()
    old_x = c.items[last.id].x()
    refreshes = []
    refresh = c.refresh_modes

    def count_refresh(**kwargs):
        refreshes.append(1)
        refresh(**kwargs)

    monkeypatch.setattr(c, "refresh_modes", count_refresh)
    history = app.store.insert_history(ses.id, [(str(i), "ok") for i in range(50)])
    for n in history:
        app.sessions.node_changed.emit(n.id)
    assert wait_until(lambda: history[-1].id in c.items)
    assert len(refreshes) == 1
    assert c.items[last.id].x() == last.x > old_x
    assert c.items[last.id].node.parent == history[-1].id

    relaid = []
    relayout = canvas.NodeItem.relayout

    def count_layout(item):
        relaid.append(item.node.id)
        relayout(item)

    monkeypatch.setattr(canvas.NodeItem, "relayout", count_layout)
    c.select(history[20].id, frame=False)
    c.select(history[21].id, frame=False)
    assert set(relaid) <= {head.id, history[20].id, history[21].id}
    assert c.on_active_path(history[19].id) and not c.on_active_path(last.id)
    history[21].meta["process"] = {"n": 2, "steps": [["say", "one"]]}
    c.sync()
    assert not c.items[history[21].id]._process_rect.isNull()
    history[21].answer = "new answer"
    c.sync()
    assert c.items[history[21].id]._answer_doc.toPlainText() == "new answer"


def test_moving_a_node_does_not_schedule_a_second_frame(app):
    """连线要在画之前算好：画的过程中改连线，Qt 会为同一次移动再画一帧。"""
    from sdd import canvas
    c = _canvas(app, 3)
    c.grab()
    it = c.items[list(c.items)[-1]]
    it.setPos(it.pos() + QPointF(0, 40))
    c.on_item_moved()
    assert not c._edges_dirty                             # 已经算好
    changed = []
    orig = canvas.EdgeItem.set_edge
    canvas.EdgeItem.set_edge = lambda self, *a, **k: changed.append(1) or orig(self, *a, **k)
    try:
        c.view.viewport().repaint()
    finally:
        canvas.EdgeItem.set_edge = orig
    assert not changed
