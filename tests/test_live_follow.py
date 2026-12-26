"""划线"跟随屏幕"：滚动中作废旧划线 -> 画面停稳后自动重划；在途请求乱序返回时，只显示最新画面的结果。
用合成画面序列驱动 _poll_live（不依赖真实屏幕），模型用可控的假客户端（每次调用阻塞到测试放行）。"""
import threading
import time

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPixmap
from PySide6.QtWidgets import QApplication


def wait_until(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def page(offset: int, w=600, h=240) -> QImage:
    """合成的"网页"：滚动 offset 像素后的样子。"""
    img = QImage(w, h, QImage.Format_RGB888)
    img.fill(QColor("white"))
    p = QPainter(img)
    f = QFont()
    f.setPixelSize(20)
    p.setFont(f)
    for i in range(40):
        y = 30 + i * 36 - offset
        if -30 < y < h + 30:
            p.fillRect(0, y - 18, w, 30, QColor(240 - (i * 37) % 120, 240, 255 - (i * 53) % 140))
            p.setPen(QColor("black"))
            p.drawText(12, y, f"line {i}: synthetic paragraph about topic-{i}")
    p.end()
    return img


class GatedClient:
    """gloss() 第 k 次调用会阻塞，直到测试调用 release(k)。返回的术语标明来自第几次调用。"""

    def __init__(self):
        self.calls = []
        self.gates = {}
        self.lock = threading.Lock()

    def gloss(self, png, lines, profile, w, h, cancel=None):
        with self.lock:
            k = len(self.calls)
            self.calls.append(png)
            gate = self.gates.setdefault(k, threading.Event())
        gate.wait(10)
        return [{"text": f"call{k}", "rect": [10, 10, 60, 16], "confusion": 0.9, "brief": f"b{k}"}]

    def release(self, k):
        with self.lock:
            self.gates.setdefault(k, threading.Event()).set()


@pytest.fixture
def setup(qapp, home, monkeypatch):
    from sdd import ocr
    from sdd.app import App
    monkeypatch.setattr(ocr, "recognize", lambda png, lang="", scale=1.0: [])
    app = App(qapp)
    client = GatedClient()
    app.client = lambda: client
    yield app, client
    if app.gloss_overlay:
        app.gloss_overlay.close()
    app.tray.hide()


def test_scroll_follow_refresh_and_stale_ordering(setup):
    app, client = setup
    screen_now = {"img": page(0)}
    img0 = page(0)
    scr = QApplication.primaryScreen()
    app._on_gloss_selected(img0, QRect(50, 50, img0.width(), img0.height()), QPixmap.fromImage(img0), scr)
    ov = app.gloss_overlay
    ov._grab_region = lambda: screen_now["img"]
    texts = lambda: [t.text for t in ov.visible()]

    # 初次分析（call0）
    client.release(0)
    assert wait_until(lambda: texts() == ["call0"])

    # 进入跟随：以当前画面为基线，划线不应消失
    ov.set_live(True)
    ov._watch.stop()  # 测试里手动驱动轮询
    ov._poll_live()
    assert texts() == ["call0"] and not ov.stale

    # 开始滚动：旧划线立刻隐藏，且蒙版不再拦截那些位置的点击
    screen_now["img"] = page(40)
    ov._poll_live()
    assert ov.stale and texts() == []
    assert ov.mask().contains(ov.toolbar.geometry().center())
    n_calls = len(client.calls)
    # 继续滚动（每次都在变）：不会发起分析
    for off in (80, 120, 160):
        screen_now["img"] = page(off)
        ov._poll_live()
    assert len(client.calls) == n_calls

    # 停下：连续 2 次轮询画面不变 -> 自动重新划线（call1 = 滚到 160 的画面）
    ov._poll_live()
    assert len(client.calls) == n_calls
    ov._poll_live()
    assert wait_until(lambda: len(client.calls) == 2)
    cap_a = ov.capture_id

    # call1 还没返回，用户又滚动了 -> call1 被取消（真实 CLI 子进程会被杀掉），历史里如实记为"已取消"
    screen_now["img"] = page(300)
    ov._poll_live()
    assert ov.stale
    g1 = [g for g in app.store.glosses.values() if g.capture_id == cap_a][0]
    assert g1.status == "cancelled" and "画面已变化" in g1.error
    client.release(1)                               # 假客户端不理会取消，结果晚到
    QApplication.processEvents(); time.sleep(0.2); QApplication.processEvents()
    assert g1.status == "cancelled" and g1.terms == []   # 晚到的结果不会冒充完成
    assert texts() == []                            # 也不会画在已经变化的画面上

    # 停在 300 -> call2；随后又滚到 500 并停下 -> call3
    ov._poll_live(); ov._poll_live()
    assert wait_until(lambda: len(client.calls) == 3)
    screen_now["img"] = page(500)
    ov._poll_live(); ov._poll_live(); ov._poll_live()
    assert wait_until(lambda: len(client.calls) == 4)
    cap_latest = ov.capture_id

    # 乱序返回：新的(call3)先到，旧的(call2)后到 -> 始终显示 call3
    client.release(3)
    assert wait_until(lambda: texts() == ["call3"])
    client.release(2)
    QApplication.processEvents(); time.sleep(0.2); QApplication.processEvents()
    statuses = sorted(g.status for g in app.store.glosses.values())
    assert statuses == ["cancelled", "cancelled", "done", "done"]   # call1、call2 被取消；call0、call3 完成
    assert texts() == ["call3"] and ov.capture_id == cap_latest and not ov.stale
    # 跟随模式下新划线可点击（在蒙版内）
    t = ov.visible()[0]
    assert ov.mask().contains(ov.term_rect(t).center().toPoint())
    # 历史完整保留了每一次分析
    assert len(app.store.gloss_history()) == 4


def test_freeze_uses_the_same_frame_even_before_the_next_poll(setup, monkeypatch):
    app, client = setup
    img = page(0)
    region = QRect(40, 70, img.width(), img.height())
    screen = QApplication.primaryScreen()
    client.release(0)
    app._on_gloss_selected(img, region, QPixmap.fromImage(img), screen)
    ov = app.gloss_overlay
    assert wait_until(lambda: ov.visible())
    ov.set_live(True)
    ov._watch.stop()
    latest = page(300)
    frozen = QPixmap(800, 600)
    frozen.fill(QColor("white"))
    p = QPainter(frozen)
    p.drawImage(region.topLeft(), latest)
    p.end()
    monkeypatch.setattr("sdd.gloss.grab_screen", lambda _: frozen)
    old = ov.capture_id
    client.release(1)
    ov.set_live(False)
    assert wait_until(lambda: [t.text for t in ov.visible()] == ["call1"])
    assert ov.capture_id != old and not ov.live
    assert app.store.captures[ov.capture_id].src == list(region.getRect())
    assert ov._signature(ov.img.toImage()) == ov._signature(latest)


def test_live_grab_only_reads_the_selected_region(setup):
    app, client = setup
    img = page(0)
    client.release(0)
    app._on_gloss_selected(img, QRect(0, 0, 600, 240), None, QApplication.primaryScreen())
    ov = app.gloss_overlay
    assert wait_until(lambda: ov.visible())

    class Screen:
        def grabWindow(self, wid, x, y, width, height):
            assert (wid, x, y, width, height) == (0, 35, 80, 300, 120)
            pm = QPixmap.fromImage(img)
            pm.setDevicePixelRatio(2)
            return pm

    ov.region = QRect(35, 80, 300, 120)
    ov.screen_ = Screen()
    region = ov._grab_region()
    assert region.devicePixelRatio() == 1 and region.size() == img.size()
