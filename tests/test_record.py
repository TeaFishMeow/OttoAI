"""录屏：合成变化帧 -> 录制/完成/取消/超时 -> 可播放 AVI -> 跟随鼠标放到画布分叉 -> 圈画某一帧 -> 模型输入。
全部为合成图像；模型走离线 mock 或本地假 API。"""
import base64
import json
import os
import shutil
import subprocess
import threading
import time

import pytest
from PySide6.QtCore import QPoint, QPointF, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from sdd.video import AviReader, AviWriter, select_frames

ART = os.path.join(os.path.dirname(__file__), "artifacts")
os.makedirs(ART, exist_ok=True)


def wait_until(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def synth_frame(k: int, w=320, h=200, cut_at=None) -> QImage:
    """第 k 帧：一个移动的小方块 + 帧号；cut_at 之后整体换场景（大变化）。"""
    img = QImage(w, h, QImage.Format_RGB888)
    scene_b = cut_at is not None and k >= cut_at
    img.fill(QColor("#1d3557") if scene_b else QColor("#f1faee"))
    p = QPainter(img)
    p.fillRect(10 + (k * 7) % (w - 40), 60, 30, 30, QColor("#e63946"))
    f = QFont()
    f.setPixelSize(22)
    p.setFont(f)
    p.setPen(QColor("white") if scene_b else QColor("black"))
    p.drawText(10, 30, f"frame {k}" + (" SCENE B" if scene_b else ""))
    p.end()
    return img


class Grabber:
    def __init__(self, cut_at=None, null=False):
        self.k = 0
        self.cut_at = cut_at
        self.null = null

    def __call__(self):
        if self.null:
            return QImage()
        img = synth_frame(self.k, cut_at=self.cut_at)
        self.k += 1
        return img


def run_for(seconds):
    end = time.time() + seconds
    while time.time() < end:
        QApplication.processEvents()
        time.sleep(0.005)


# ---------------------------------------------------------------- 纯格式
def test_avi_roundtrip_and_external_decoder(qapp, tmp_path):
    from sdd.recorder import _jpeg
    path = str(tmp_path / "t.avi")
    wr = AviWriter(path, 320, 200, 10)
    for k in range(12):
        wr.add_jpeg(_jpeg(synth_frame(k, cut_at=6)))
    wr.close(real_fps=8.0)
    rd = AviReader(path)
    assert len(rd) == 12 and (rd.w, rd.h) == (320, 200) and abs(rd.fps - 8.0) < 0.01
    a = QImage.fromData(rd.frame(0), "JPG")
    b = QImage.fromData(rd.frame(11), "JPG")
    assert a.pixelColor(300, 190).lightness() > 200 and b.pixelColor(300, 190).lightness() < 100
    # 独立校验（仅测试环境；产品本身不依赖 ffmpeg）
    if shutil.which("ffprobe"):
        out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-show_streams", "-show_format",
                              "-of", "json", path], capture_output=True, text=True, check=True).stdout
        info = json.loads(out)
        st = info["streams"][0]
        assert st["codec_name"] == "mjpeg" and int(st["nb_read_frames"]) == 12
        assert abs(float(info["format"]["duration"]) - 1.5) < 0.05
        dec = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-f", "null", "-"], capture_output=True, text=True)
        assert dec.returncode == 0 and dec.stderr.strip() == ""


def test_select_frames_bounds():
    assert select_frames(0, [], 8) == []
    assert select_frames(5, [0] * 5, 8) == [0, 1, 2, 3, 4]
    diffs = [0.0] * 200
    diffs[57] = 90.0
    diffs[140] = 40.0
    sel = select_frames(200, diffs, 8, forced=[99])
    assert len(sel) == 8 and sel == sorted(set(sel))
    assert {0, 199, 57, 140, 99} <= set(sel)
    gaps = [b - a for a, b in zip(sel, sel[1:])]
    assert max(gaps) < 70  # 均匀补齐，没有大空洞
    assert len(select_frames(1000, [1.0] * 1000, 3)) == 3


# ---------------------------------------------------------------- 录制器
def make_rec(app, grabber, fps=25, max_seconds=60, chrome=False):
    scr = QApplication.primaryScreen()
    return app._on_record_selected(QImage(), QRect(40, 40, 320, 200), None, scr, grab_fn=grabber,
                                   show_chrome=chrome) if app else None


@pytest.fixture
def app(qapp, home):
    from sdd.app import App
    a = App(qapp)
    a.settings.provider = "mock"
    a.settings.record_fps = 25
    yield a
    if a.recorder is not None and a.recorder.state == "recording":
        a.recorder.cancel()
    a.canvas.hide()
    a.tray.hide()


def test_record_stop_saves_playable_video(app):
    g = Grabber(cut_at=10)
    rec = make_rec(app, g)
    assert app.recorder is rec and rec.state == "recording"
    assert app.act_rec.text().startswith("完成录屏")
    assert wait_until(lambda: g.k >= 20)
    app.toggle_record()  # 同一个快捷键第二次 = 完成
    assert rec.state == "done" and app.recorder is None
    cap = app.store.captures[rec.cid]
    assert cap.kind == "video" and cap.video.endswith(".avi")
    rd = AviReader(app.store.video_path(cap.id))
    n = len(rd)
    assert n == len(cap.frame_times) == len(cap.frame_diff) >= 15
    assert cap.frame_times[0] == 0 and cap.frame_times == sorted(cap.frame_times)
    assert abs(cap.duration - (cap.frame_times[-1] + 1 / cap.fps)) < 0.05
    # 换场景那一帧的变化量最大，抽帧时必然被选中
    cut = max(range(1, n), key=lambda i: cap.frame_diff[i])
    assert 8 <= cut <= 12
    assert cut in select_frames(n, cap.frame_diff, 4)
    # 海报 = 最后一帧
    assert cap.poster_index == n - 1
    # 完成后像截图一样跟着鼠标
    assert app.canvas.carry is not None and app.canvas.carry["capture_id"] == cap.id
    # 数据持久化
    from sdd.store import Store
    assert Store(app.store.data_dir).captures[cap.id].frame_times == cap.frame_times


def test_record_cancel_discards(app):
    g = Grabber()
    rec = make_rec(app, g)
    assert wait_until(lambda: g.k >= 5)
    n_caps = len(app.store.captures)
    got = []
    rec.cancelled.connect(lambda: got.append(1))
    rec.cancel()
    assert got and rec.state == "cancelled" and app.recorder is None
    assert app.act_rec.text().startswith("录屏")
    assert not os.path.exists(rec.path)
    assert len(app.store.captures) == n_caps and app.canvas.carry is None


def test_record_no_frames_fails_cleanly(app):
    rec = make_rec(app, Grabber(null=True))
    run_for(0.2)
    errs = []
    rec.failed.connect(errs.append)
    rec.stop()
    assert rec.state == "failed" and errs and app.recorder is None
    assert app.act_rec.text().startswith("录屏")
    assert not os.path.exists(rec.path)


def test_record_slow_encoder_services_ui_and_drains_before_close(app, monkeypatch):
    gate = threading.Event()
    events = []
    write = AviWriter.add_jpeg

    def delayed(writer, data):
        assert gate.wait(5)
        assert not writer.f.closed
        write(writer, data)
        events.append("write")

    def release():
        events.append("ui")
        app.toggle_record()  # 此时正在收尾，不能重复开始或关闭
        gate.set()

    monkeypatch.setattr(AviWriter, "add_jpeg", delayed)
    rec = make_rec(app, Grabber())
    for _ in range(15):
        rec._tick()
    QTimer.singleShot(20, release)
    rec.stop()
    assert events[0] == "ui" and 1 <= events.count("write") <= 9
    assert rec.state == "done" and not rec._thread.is_alive()
    assert app.recorder is None and app.selector is None
    assert len(AviReader(rec.path)) == events.count("write")


def test_record_disk_failure_cleans_partial_file_and_allows_retry(app, monkeypatch):
    def disk_full(*_):
        raise OSError("disk full")

    failures = []
    with monkeypatch.context() as m:
        m.setattr(AviWriter, "close", disk_full)
        rec = make_rec(app, Grabber())
        rec.failed.connect(failures.append)
        rec.stop()
    assert failures == ["disk full"] and app.recorder is None
    assert not os.path.exists(rec.path) and rec.cid not in app.store.captures
    assert app.act_rec.text().startswith("录屏")
    retry = make_rec(app, Grabber())
    retry.stop()
    assert retry.state == "done"


def test_record_auto_stops_at_max(app):
    app.settings.record_max_seconds = 1
    rec = make_rec(app, Grabber())
    assert wait_until(lambda: rec.state == "done", 5)
    assert app.store.captures[rec.cid].duration <= 1.2


def test_control_bar_visible_buttons(app):
    """可见的控制条：完成/取消按钮；红框对鼠标透明且中间是空的（不遮挡、不录进去）。"""
    rec = make_rec(app, Grabber(), chrome=True)
    assert rec.bar.isVisible() and rec.frame_w.isVisible()
    m = rec.frame_w.mask()
    assert not m.contains(rec.frame_w.rect().center()) and m.contains(QPoint(1, 1))
    assert not rec.bar.geometry().intersects(QRect(40, 40, 320, 200))  # 控制条在录制区域之外
    run_for(0.3)
    rec.bar.grab().save(os.path.join(ART, "record_bar.png"))
    QTest.mouseClick(rec.bar.b_done, Qt.LeftButton)
    assert rec.state == "done" and not rec.bar.isVisible()

    rec2 = make_rec(app, Grabber(), chrome=True)
    run_for(0.2)
    QTest.mouseClick(rec2.bar.b_cancel, Qt.LeftButton)
    assert rec2.state == "cancelled" and not os.path.exists(rec2.path)


# ---------------------------------------------------------------- 画布：分叉 + 模型输入
def test_video_branch_and_model_input(app, fake_api):
    from sdd.store import DONE, DRAFT
    c = app.canvas
    # 已有一个问答节点
    root = app.store.add_node(None, "之前的问题", status=DONE, answer="之前的回答")
    c.sync()
    c.show_canvas()
    g = Grabber(cut_at=12)
    rec = make_rec(app, g)
    assert wait_until(lambda: g.k >= 30)
    app.toggle_record()
    cid = rec.cid
    # 放到已有节点上 = 从它分叉，录屏作为下一次提问的输入
    c.drop_carry(c.items[root.id].sceneBoundingRect().center())
    d = app.store.nodes[c.selected_id]
    assert d.parent == root.id and d.status == DRAFT and d.attachments[0].capture_id == cid
    it = c.items[d.id]
    assert it.mode == "open"
    # 草稿：在底部时间条上横向移动 = 预览不同帧；画面中部移动不改变帧（留给圈画）
    _, r, s = it._img_rects[0]
    ty = r.bottom() - 4 - it.scroll
    it._scrub(QPointF(r.left() + 2, ty))
    assert it.frame_of(0) == 0
    it._scrub(QPointF(r.right() - 2, r.center().y() - it.scroll))
    assert it.frame_of(0) == 0
    it._scrub(QPointF(r.right() - 2, ty))
    cap = app.store.captures[cid]
    assert it.frame_of(0) == len(cap.frame_times) - 1
    mid = len(cap.frame_times) // 2
    it._scrub(QPointF(r.left() + r.width() * mid / (len(cap.frame_times) - 1), ty))
    fi = it.frame_of(0)
    assert abs(fi - mid) <= 1
    # 在当前帧上圈画（真实鼠标事件经由 view）
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QMouseEvent

    def send_mouse(widget, etype, pos, button=Qt.LeftButton, buttons=Qt.LeftButton):
        ev = QMouseEvent(etype, QPointF(pos), QPointF(widget.mapToGlobal(pos)), button, buttons, Qt.NoModifier)
        QApplication.sendEvent(widget, ev)

    c.setGeometry(0, 0, 1600, 900)
    c.view.resetTransform()
    c.center_on(d.id)
    QApplication.processEvents()
    _, r, s = it._img_rects[0]
    vp = c.view.viewport()
    p0 = c.view.mapFromScene(it.mapToScene(r.topLeft() + QPointF(40, 120 * s) - QPointF(0, it.scroll)))
    send_mouse(vp, QEvent.MouseMove, p0 - QPoint(5, 5), Qt.NoButton, Qt.NoButton)  # 悬停进入画面
    assert it.frame_of(0) == fi
    send_mouse(vp, QEvent.MouseButtonPress, p0)
    for k in range(1, 10):
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(k * 20, 0), Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(180, 0), Qt.LeftButton, Qt.NoButton)
    st = d.attachments[0].strokes
    assert len(st) == 1 and st[0].t == fi
    c.grab().save(os.path.join(ART, "canvas_video.png"))

    # 走真实 Anthropic 协议（本地假服务器）
    app.settings.provider = "anthropic"
    app.settings.anthropic_key = "sk-synthetic"
    app.settings.anthropic_base = fake_api.url
    app.settings.max_video_frames = 6
    c.composer.edit.setPlainText("这段录屏里发生了什么变化？")
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    assert wait_until(lambda: d.status == DONE)
    msgs = fake_api.requests[-1]["body"]["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    last = msgs[-1]["content"]
    images = [b for b in last if b["type"] == "image"]
    labels = [b["text"] for b in last if b["type"] == "text"]
    assert len(images) == 6  # 有界
    assert labels[0].startswith("【录屏】") and "t=0.0s" in labels[0]
    times = [float(l.split("t=")[-1].rstrip("s")) for l in labels if "t=" in l]
    assert times == sorted(times) and len(times) == 6
    assert labels[-1] == "这段录屏里发生了什么变化？"
    # 每个标签紧挨在它的图片前面
    kinds = [b["type"] for b in last]
    assert kinds == ["text", "image"] * 6 + ["text"]
    # 首帧、末帧、换场景处、圈画帧都在
    n = len(cap.frame_times)
    sel = select_frames(n, cap.frame_diff, 6, [fi])
    assert 0 in sel and n - 1 in sel and fi in sel
    cut = max(range(1, n), key=lambda i: cap.frame_diff[i])
    assert cut in sel
    # 圈画只出现在它所在的那一帧上
    decoded = [QImage.fromData(base64.b64decode(b["source"]["data"])) for b in images]
    red = lambda im: sum(1 for x in range(0, im.width(), 4) for y in range(0, im.height(), 4)
                         if (lambda q: q.red() > 200 and q.green() < 90 and q.blue() < 90)(im.pixelColor(x, y)))
    j = sel.index(fi)
    stroke_y = int(st[0].points[0][1])
    row_red = lambda im: sum(1 for x in range(0, im.width(), 2)
                             if (lambda q: q.red() > 200 and q.green() < 90)(im.pixelColor(x, stroke_y)))
    assert row_red(decoded[j]) > 20
    assert all(row_red(im) < 10 for k, im in enumerate(decoded) if k != j)

    # 存盘重载：圈画的帧号保留
    from sdd.store import Store
    app.store.save()  # 画布的保存是防抖的；退出/隐藏时也会保存
    st2 = Store(app.store.data_dir)
    assert st2.nodes[d.id].attachments[0].strokes[0].t == fi
    assert st2.captures[cid].kind == "video"


def test_mock_reply_mentions_video(app):
    from sdd.store import DONE
    c = app.canvas
    g = Grabber()
    rec = make_rec(app, g)
    assert wait_until(lambda: g.k >= 12)
    app.toggle_record()
    c.drop_carry(QPointF(5000, 5000))
    d = app.store.nodes[c.selected_id]
    QTest.mouseClick(c.composer.chips.itemAt(0).widget(), Qt.LeftButton)
    assert wait_until(lambda: d.status == DONE)
    assert "1 段录屏" in d.answer and "录屏帧时间点" in d.answer
