"""v0.7.0 动效：曲线、按刷新率走的帧时钟、画布上的平滑缩放 / 惯性 / 镜头过渡 / 形态过渡 / 悬停 / 淡入淡出。

其他测试在离屏平台上动效是关的（一切立即到位）；这里用 SDD_MOTION=1 强制打开，真的跑帧时钟。"""
import math
import os
import sys

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app, send_mouse, wait_until  # noqa: F401,E402


@pytest.fixture
def motion_on(monkeypatch):
    monkeypatch.setenv("SDD_MOTION", "1")
    from sdd import motion
    yield motion
    for key in list(motion._running):
        motion.stop(key)


# ---------------------------------------------------------------- 曲线与时钟（不需要画布）
def test_curves_hit_endpoints_and_are_monotonic():
    from sdd import motion
    for f in (motion.EASE_IN_OUT, motion.EASE_OUT, motion.SMOOTH):
        assert f(0) == 0 and f(1) == 1
        xs = [f(i / 50) for i in range(51)]
        assert all(b >= a - 1e-9 for a, b in zip(xs, xs[1:]))
    assert motion.SMOOTH(1 / 3) > 0.7                         # 快起慢停：前 1/3 走完大半
    assert max(motion.SNAPPY(i / 100) for i in range(101)) > 1.0   # 带一点回弹
    assert motion.spring(2.0) == pytest.approx(1, abs=1e-3) and motion.spring(0) == 0


def test_approach_is_frame_rate_independent():
    from sdd import motion
    a = b = 0.0
    for _ in range(60):                     # 60Hz 走一秒
        a = motion.approach(a, 100.0, 1 / 60, 0.2)
    for _ in range(240):                    # 240Hz 走一秒
        b = motion.approach(b, 100.0, 1 / 240, 0.2)
    assert a == pytest.approx(b, rel=1e-9)


def test_disabled_motion_finishes_immediately(monkeypatch, qapp):
    monkeypatch.setenv("SDD_MOTION", "0")
    from sdd import motion
    seen, done = [], []
    a = motion.animate("t-off", 1.0, seen.append, done=lambda: done.append(1))
    assert seen == [1.0] and done == [1] and not a.running


def test_ticker_runs_animation_and_key_replaces(motion_on, qapp):
    motion = motion_on
    seen, done = [], []
    motion.animate("t-a", 0.12, seen.append, motion.EASE_OUT, lambda: done.append("a"))
    assert wait_until(lambda: done, 3)
    assert seen[-1] == 1.0 and 0 < len(seen) and all(0 <= x <= 1 for x in seen)
    assert motion.ticker()._timer.interval() <= 17                 # 至少 60Hz；高刷屏上更短
    # 同一个 key：新的顶替旧的，旧的不跳终点、不调用 done
    old_done = []
    motion.animate("t-b", 5.0, lambda e: None, done=lambda: old_done.append(1))
    b2 = motion.animate("t-b", 0.05, lambda e: None, done=lambda: done.append("b"))
    assert wait_until(lambda: "b" in done, 3) and old_done == [] and not b2.running
    # finish：立即到终点
    got = []
    a = motion.animate("t-c", 10.0, got.append)
    a.finish()
    assert got[-1] == 1.0 and not a.running and not motion.ticker().has("t-c")


def test_ticker_survives_a_failing_subscriber(motion_on, qapp):
    motion = motion_on
    ok = []

    def bad(_now, _dt):
        raise ValueError("boom")
    motion.ticker().add("bad", bad)
    motion.animate("good", 0.05, lambda e: None, done=lambda: ok.append(1))
    assert wait_until(lambda: ok, 3) and not motion.ticker().has("bad")


# ---------------------------------------------------------------- 画布
def _canvas(app, n=6):
    c = app.canvas
    c.setGeometry(0, 0, 1400, 900)
    c.show_canvas()
    prev = None
    for i in range(n):
        node = app.store.add_node(prev, f"问题 {i}", status="done", answer="回答 " * 40)
        prev = node.id
    c.sync()
    c.view.resetTransform()
    c.view.centerOn(0, 0)
    QApplication.processEvents()
    return c


def _wheel(vp, pos, dy):
    ev = QWheelEvent(QPointF(pos), QPointF(vp.mapToGlobal(pos)), QPoint(0, 0), QPoint(0, dy),
                     Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False)
    QApplication.sendEvent(vp, ev)


def test_wheel_zoom_is_smooth_and_keeps_point_under_cursor(app, motion_on):
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    pos = QPoint(300, 200)          # 空白处
    anchor = v.mapToScene(pos)
    z0 = v.transform().m11()
    _wheel(vp, pos, 240)
    assert v.transform().m11() == pytest.approx(z0)              # 滚轮只改目标，画面下一帧才开始追
    target = v._zoom_target
    assert target == pytest.approx(z0 * 1.0015 ** 240)
    assert v._zooming_cache and all(it.cacheMode() == it.CacheMode.NoCache for it in c.items.values())
    mids = []
    assert wait_until(lambda: (mids.append(v.transform().m11()) or v._zoom_target is None), 3)
    assert v.transform().m11() == pytest.approx(target, rel=1e-3)
    assert any(z0 < z < target * 0.999 for z in mids)            # 中间经过了过渡值
    c.grab()
    assert any(it._zoom_snap is not None for it in c.items.values()) or not v._zooming_cache   # 缩放中贴快照
    after = v.mapToScene(pos)
    assert abs(after.x() - anchor.x()) < 2 and abs(after.y() - anchor.y()) < 2
    # 停下后换回设备坐标缓存（重新变清晰）
    assert wait_until(lambda: not v._zooming_cache, 2)
    assert all(it.cacheMode() == it.CacheMode.DeviceCoordinateCache for it in c.items.values())


def test_drag_pan_flings_then_decelerates(app, motion_on):
    import time
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    start = QPoint(300, 600)
    send_mouse(vp, QEvent.MouseButtonPress, start)
    for i in range(1, 7):                       # 快速往右拖
        time.sleep(0.008)
        send_mouse(vp, QEvent.MouseMove, start + QPoint(40 * i, 0), Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, start + QPoint(240, 0), Qt.LeftButton, Qt.NoButton)
    assert v._fling.x() > v.FLING_MIN
    x_release = v.mapToScene(QPoint(0, 0)).x()
    assert wait_until(lambda: not motion_on.ticker().has(("fling", id(v))), 4)
    assert v.mapToScene(QPoint(0, 0)).x() < x_release - 20         # 松手后继续往同一方向滑了一段
    # 慢慢拖、停住再松手：不滑
    send_mouse(vp, QEvent.MouseButtonPress, start)
    send_mouse(vp, QEvent.MouseMove, start + QPoint(30, 0), Qt.NoButton, Qt.LeftButton)
    time.sleep(0.12)
    send_mouse(vp, QEvent.MouseButtonRelease, start + QPoint(30, 0), Qt.LeftButton, Qt.NoButton)
    assert not motion_on.ticker().has(("fling", id(v)))


def test_press_stops_fling(app, motion_on):
    c = _canvas(app, 1)
    v, vp = c.view, c.view.viewport()
    v._pan_samples = []
    import time
    t = time.perf_counter()
    v._pan_samples = [(t - 0.03, QPointF(0, 0)), (t, QPointF(90, 0))]
    v._start_fling()
    assert motion_on.ticker().has(("fling", id(v)))
    send_mouse(vp, QEvent.MouseButtonPress, QPoint(300, 600))
    assert not motion_on.ticker().has(("fling", id(v))) and v._fling.isNull()
    send_mouse(vp, QEvent.MouseButtonRelease, QPoint(300, 600), Qt.LeftButton, Qt.NoButton)


def test_fit_all_glides_to_the_same_camera_as_instant(app, motion_on, monkeypatch):
    c = _canvas(app, 6)
    v = c.view
    for i, it in enumerate(c.items.values()):              # 散开一点，全景需要缩小
        it.setPos(i * 700, i * 300)
        it.node.x, it.node.y = i * 700, i * 300
    vc = v.viewport().rect().center()
    # 先算"立即到位"的终点
    monkeypatch.setenv("SDD_MOTION", "0")
    c.fit_all()
    want_c, want_z = v.mapToScene(vc), v.transform().m11()
    v.resetTransform()
    v.centerOn(0, 0)
    monkeypatch.setenv("SDD_MOTION", "1")
    z0 = v.transform().m11()
    c.fit_all()
    assert v.transform().m11() == pytest.approx(z0)               # 从起点开始过渡
    assert wait_until(lambda: not motion_on.ticker().has(("glide", id(v))), 3)
    got = v.mapToScene(vc)
    assert v.transform().m11() == pytest.approx(want_z, rel=1e-6)
    assert abs(got.x() - want_c.x()) * want_z < 1.5 and abs(got.y() - want_c.y()) * want_z < 1.5


def test_mode_change_morphs_the_frame(app, motion_on):
    c = _canvas(app, 2)
    it = list(c.items.values())[-1]
    small = it.body().size()
    c._set_mode(it.node, "open")
    assert it._morph is not None
    r, e = it.morph_rect()
    assert e < 1 and r.width() <= max(small.width(), it.body().width()) + 0.5
    # 过渡中包围盒装得下新旧两个外框
    br = it.boundingRect()
    assert br.width() >= max(small.width(), it.body().width()) and br.height() >= max(small.height(),
                                                                                       it.body().height())
    img = c.grab()                                               # 过渡中能正常画（不抛异常）
    assert not img.isNull()
    assert wait_until(lambda: it._morph is None, 2)
    assert it.morph_rect() is None


def test_growing_card_keeps_its_toolbar_and_hub(app, motion_on):
    from PySide6.QtCore import QSize
    from PySide6.QtGui import QImage, QPainter
    from sdd.canvas import HUB_Y

    c = _canvas(app, 1)
    it = next(iter(c.items.values()))
    c.select(it.node.id, frame=False)
    assert wait_until(lambda: it._morph is None, 2)
    it.start_morph(QSize(it._size.width(), it._size.height() - 20))
    bounds = it.boundingRect().toAlignedRect()
    image = QImage(bounds.size(), QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    with QPainter(image) as painter:
        painter.translate(-bounds.topLeft())
        it.paint(painter, None)
    toolbar = it._actions_group().center().toPoint() - QPoint(0, 8)
    assert image.pixelColor(toolbar - bounds.topLeft()).alpha() > 150
    assert image.pixelColor(QPoint(-2, HUB_Y) - bounds.topLeft()).alpha() > 150


def test_hover_lifts_smoothly(app, motion_on):
    c = _canvas(app, 1)
    it = list(c.items.values())[0]
    it.set_hover_t(True)
    assert it._hover_t == 0.0
    assert wait_until(lambda: it._hover_t == 1.0, 2)
    it.set_hover_t(False)
    assert wait_until(lambda: it._hover_t == 0.0, 2)


def test_canvas_fades_out_then_hides_and_can_come_back(app, motion_on):
    c = _canvas(app, 1)
    c.hide_canvas(animate=True)
    assert c.isVisible() and c._fading_out                       # 先淡出
    c.show_canvas()                                              # 淡出途中又叫出来：直接淡回去
    assert c.isVisible() and not c._fading_out
    assert wait_until(lambda: c.windowOpacity() > 0.99, 2)
    c.hide_canvas(animate=True)
    assert wait_until(lambda: not c.isVisible(), 2)
    assert c.windowOpacity() == pytest.approx(1.0)
    c.show_canvas()
    c.hide_canvas()                                              # 程序隐藏（为了截图）：立即消失
    assert not c.isVisible()


def test_tidy_moves_glide(app, motion_on):
    c = _canvas(app, 4)
    it = list(c.items.values())[-1]
    a = QPointF(it.pos())
    c._move_to({it.node.id: (a.x() + 400, a.y())})
    assert (it.node.x, it.node.y) == (a.x() + 400, a.y())        # 数据立即更新
    assert it.pos().x() < a.x() + 400                            # 画面在路上
    c.finish_moves()
    assert it.pos().x() == a.x() + 400


def test_new_move_continues_from_where_the_last_one_is(app, motion_on):
    """连着点开节点：邻居从画面上的当前位置转向新终点，不先跳到上一段的终点；两段的收尾都会执行。"""
    c = _canvas(app, 4)
    one, two = list(c.items.values())[-2:]
    a1, a2 = QPointF(one.pos()), QPointF(two.pos())
    done = []
    c._move_to({one.node.id: (a1.x() + 400, a1.y()), two.node.id: (a2.x() + 200, a2.y())},
               done=lambda: done.append("first"))
    c._move_anim.step(0.5)
    mid = QPointF(one.pos())
    assert mid.x() == pytest.approx(a1.x() + 200)
    c._move_to({one.node.id: (a1.x() - 100, a1.y())}, done=lambda: done.append("second"))
    c._move_anim.step(0.0)
    assert one.pos().x() == pytest.approx(mid.x())                # 没有跳
    assert done == []
    c.finish_moves()
    assert one.pos().x() == a1.x() - 100
    assert two.pos().x() == a2.x() + 200                          # 上一段里的另一个节点也走到了终点
    assert done == ["first", "second"]


def test_repeated_retarget_finishes_in_order_and_can_start_another_move(app, motion_on):
    c = _canvas(app, 2)
    one, two = list(c.items.values())
    a, b = one.pos(), two.pos()
    completed = []
    c._move_to({two.node.id: (b.x() + 20, b.y())})
    for i in range(1100):
        target = {one.node.id: (a.x() + i + 1, a.y())}
        c._move_to(target, done=lambda i=i: completed.append(i))
        assert two.node.id not in target
    c._move_to({}, done=lambda: c._move_to({one.node.id: (a.x(), a.y())}))
    c.finish_moves()
    assert completed == list(range(1100))
    assert one.pos() == a + QPointF(1100, 0)
    assert two.pos() == b + QPointF(20, 0)
    c.finish_moves()
    assert one.pos() == a


def test_lightbox_transition_runs_on_the_motion_clock(app, motion_on):
    from test_ui import synth_screen
    from test_ui_v05 import click
    c = _canvas(app, 0)
    img, _ = synth_screen()
    from sdd.qtutil import image_png
    cap = app.store.add_capture_png(image_png(img), img.width(), img.height(), [0, 0, img.width(), img.height()])
    n = app.store.add_node(None, "看图", [cap.id], status="done", answer="好")
    n.mode = "open"
    c.sync()
    c.refresh_modes()
    c.view.centerOn(c.items[n.id].sceneBoundingRect().center())
    QApplication.processEvents()
    it = c.items[n.id]
    _i, r = it._thumb_rects[0]
    click(c, it, r.center())
    lb = c.lightbox
    assert lb.isVisible() and lb._anim is not None and lb._anim_rect is not None
    assert wait_until(lambda: lb._anim is None, 2)
    lb.close_box()
    assert wait_until(lambda: not lb.isVisible(), 2)


def test_composer_fades_in_and_drops_the_effect(app, motion_on):
    c = _canvas(app, 1)
    nid = next(iter(c.items))
    c.select(None)
    assert not c.composer.isVisible()
    c.select(nid, frame=False)
    assert c.composer.graphicsEffect() is not None
    assert wait_until(lambda: c.composer.graphicsEffect() is None, 2)     # 淡入结束就拿掉效果（不拖慢之后的重画）


def test_grid_tile_drift_is_subpixel_across_4k():
    from sdd.canvas import Scene
    for z in (0.36, 0.5, 0.69, 0.731, 1.0, 1.37, 2.5):
        for dpr in (1.0, 1.25, 1.5, 2.0):
            s = Scene.GRID_STEP * z * dpr
            n, t = Scene.tile_cells(s)
            assert t <= Scene.TILE_MAX or n == 1
            drift = abs(t / n - s) * (3840 / s)                  # 整屏铺下来，最后一个点偏了多少设备像素
            assert drift < 1.0, (z, dpr, n, t, drift)


def test_pan_grain_is_whole_logical_and_device_pixels():
    from sdd.canvas import View
    for dpr in (1.0, 1.25, 1.5, 1.75, 2.0, 3.0):
        g = View.pan_grain(dpr)
        assert g >= 1 and abs(g * dpr - round(g * dpr)) < 1e-6


def test_pan_by_moves_whole_grains_and_keeps_the_remainder(app, motion_on):
    c = _canvas(app, 1)
    v = c.view
    g = v.pan_grain(v.devicePixelRatioF())
    p0 = v.mapToScene(QPoint(0, 0))
    total = 0.0
    for _ in range(40):                       # 每次 0.3 像素（慢速游览的一帧）
        v.pan_by(0.3, 0)
        total += 0.3
    moved = (p0.x() - v.mapToScene(QPoint(0, 0)).x()) * v.transform().m11()
    assert abs(moved - total) <= g / 2 + 1e-6                     # 不丢步
    assert abs(moved / g - round(moved / g)) < 1e-6               # 每次都是整格


def test_navigation_ignores_hover_and_pan_reuses_item_caches(app, motion_on):
    c = _canvas(app, 3)
    v = c.view
    it = list(c.items.values())[0]
    v._pan = QPointF(0, 0)                    # 正在拖动画布
    assert v.navigating()
    it.hoverEnterEvent(None)
    assert not it.hover and it._hover_t == 0.0 and c._preview_for is None
    v._pan = None
    assert not v.navigating()
    it.set_hovered(True)
    assert it.hover
    it.set_hovered(False)
    # 平移整格：节点缓存不作废（不再调用 _paint_body）
    QApplication.processEvents()
    c.grab()
    n = [0]
    orig = type(it)._paint_body

    def counting(self, p):
        n[0] += 1
        return orig(self, p)
    type(it)._paint_body = counting
    try:
        for _ in range(10):
            v.pan_by(3.0, 1.0)
            c.grab()
    finally:
        type(it)._paint_body = orig
    assert n[0] == 0


def test_reduce_motion_env_wins(monkeypatch, qapp):
    from sdd import motion
    monkeypatch.setenv("SDD_MOTION", "0")
    assert not motion.enabled()
    monkeypatch.setenv("SDD_MOTION", "1")
    assert motion.enabled()
    monkeypatch.delenv("SDD_MOTION")
    assert not motion.enabled()                     # 离屏平台：默认关
    assert 30 <= motion.refresh_hz() <= 500 and not math.isnan(motion.refresh_hz())
