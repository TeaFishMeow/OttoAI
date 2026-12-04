"""界面工作流（Qt offscreen）：截图→跟随鼠标→放下→圈画→预设提问→流式回答→分叉→划线→阈值→解释→钉到画布。
全部使用合成图片与合成文本；模型调用走离线 mock 或本地假 API。截图产物写到 tests/artifacts/ 供人工查看。"""
import base64
import io
import os
import time

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QMouseEvent, QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ART = os.path.join(os.path.dirname(__file__), "artifacts")
os.makedirs(ART, exist_ok=True)

TEXT = [
    "Our Kubernetes cluster uses etcd with Raft consensus.",
    "The scheduler applies backpressure via idempotent retries.",
    "梯度下降 在 凸优化 中 收敛 很快",
]


def synth_screen(w=900, h=240):
    """合成一张"屏幕截图"，并返回逐词位置（充当 OCR 结果）。"""
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(QColor("#fafafa"))
    p = QPainter(img)
    f = QFont()
    f.setPixelSize(24)
    p.setFont(f)
    fm = QFontMetrics(f)
    p.setPen(QColor("#202020"))
    lines = []
    y = 30
    for line in TEXT:
        x = 20
        words = []
        for word in line.split(" "):
            ww = fm.horizontalAdvance(word)
            p.drawText(x, y + fm.ascent(), word)
            words.append({"text": word, "rect": [x, y, ww, fm.height()]})
            x += ww + fm.horizontalAdvance(" ")
        lines.append(words)
        y += 60
    p.end()
    return img, lines


def wait_until(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def send_mouse(widget, etype, pos, button=Qt.LeftButton, buttons=Qt.LeftButton):
    gp = widget.mapToGlobal(pos)
    ev = QMouseEvent(etype, QPointF(pos), QPointF(gp), button, buttons, Qt.NoModifier)
    QApplication.sendEvent(widget, ev)


@pytest.fixture
def app(qapp, home, monkeypatch):
    from sdd import ocr
    from sdd.app import App
    img, lines = synth_screen()
    monkeypatch.setattr(ocr, "recognize", lambda png, lang="", scale=1.0: [list(map(dict, ln)) for ln in lines])
    a = App(qapp)
    a.settings.provider = "mock"
    a.canvas.update_provider_label()
    yield a
    a.canvas.hide()
    a.tray.hide()


def capture(a, img):
    frozen = QPixmap.fromImage(img)
    a._on_capture_selected(img, QRect(0, 0, img.width(), img.height()), frozen, a.canvas.screen())


def test_full_canvas_workflow(app):
    from sdd.store import DONE, DRAFT
    c = app.canvas
    img, _ = synth_screen()

    # 1) 截图 -> 图跟随鼠标
    capture(app, img)
    assert c.isVisible() and c.carry is not None
    # 2) 放在空白处 -> 新话题草稿
    c.drop_carry(QPointF(0, 0))
    assert c.carry is None
    root = c.store.nodes[c.selected_id]
    assert root.status == DRAFT and len(root.attachments) == 1 and c.composer.isVisible()

    # 3) 在图上圈画（真实鼠标事件，经由 QGraphicsView）
    it = c.items[root.id]
    c.center_on(root.id)
    QApplication.processEvents()
    _, r, s = it._img_rects[0]
    vp = c.view.viewport()
    p0 = c.view.mapFromScene(it.mapToScene(r.topLeft() + QPointF(50, 40)))
    send_mouse(vp, QEvent.MouseButtonPress, p0)
    for k in range(1, 12):
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(k * 12, k * 3), Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(132, 33), Qt.LeftButton, Qt.NoButton)
    strokes = root.attachments[0].strokes
    assert len(strokes) == 1 and len(strokes[0].points) >= 10

    # 4) 点预设提示词 -> 一次点击完成提问，流式回答
    chip = c.composer.chips.itemAt(0).widget()
    QTest.mouseClick(chip, Qt.LeftButton)
    assert wait_until(lambda: root.status == DONE)
    assert root.prompt == app.settings.presets[0] and "1 张截图" in root.answer

    # 5) 选中状态下直接打字回车 -> 分叉
    c.composer.edit.setPlainText("那它为什么慢？")
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    child = [n for n in c.store.children(root.id)][0]
    assert wait_until(lambda: child.status == DONE)
    assert "第 2 轮" in child.answer

    # 6) 再截一张，丢到根节点上 -> 从根分叉
    capture(app, img.copy(0, 0, 400, 120))
    c.drop_carry(it.sceneBoundingRect().center())
    fork = c.store.nodes[c.selected_id]
    assert fork.parent == root.id and fork.status == DRAFT
    c.composer.edit.setPlainText("这一行说的是什么")
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    assert wait_until(lambda: fork.status == DONE)

    # 7) 结构决定形态：根有 2 个分叉 -> 卡片；当前激活 -> 展开
    from sdd import layout
    assert layout.resolve_mode(c.store, root, c.active_id) == "card"
    assert c.items[fork.id].mode == "open"
    c.setGeometry(0, 0, 1600, 900)
    c.view.resetTransform()
    c.view.centerOn(c.items[root.id].sceneBoundingRect().center() + QPointF(380, 120))
    c.reposition_overlays()
    QApplication.processEvents()
    c.grab().save(os.path.join(ART, "canvas_zoom1.png"))
    # 双击切换
    c.items[child.id].mouseDoubleClickEvent(None)
    assert child.mode in ("open", "card")

    # 8) 再丢一张到草稿上 = 追加图片
    capture(app, img.copy(0, 120, 400, 120))
    c.drop_carry(QPointF(3000, 3000))
    d = c.store.nodes[c.selected_id]
    capture(app, img.copy(400, 0, 300, 100))
    c.drop_carry(c.items[d.id].sceneBoundingRect().center())
    assert len(d.attachments) == 2

    c.fit_all()
    QApplication.processEvents()
    c.grab().save(os.path.join(ART, "canvas.png"))

    # 9) 持久化
    c.store.save()
    from sdd.store import Store
    st2 = Store(c.store.data_dir)
    assert st2.nodes[root.id].answer == root.answer
    assert len(st2.nodes[root.id].attachments[0].strokes) == 1


def test_gloss_workflow(app):
    from sdd.gloss import GlossOverlay
    img, _ = synth_screen()
    scr = app.canvas.screen()
    frozen = QPixmap(scr.geometry().size())
    frozen.fill(QColor("#3b4252"))
    p = QPainter(frozen)
    p.drawImage(60, 80, img)
    p.end()
    app._on_gloss_selected(img, QRect(60, 80, img.width(), img.height()), frozen, scr)
    ov = app.gloss_overlay
    assert ov is not None
    assert wait_until(lambda: ov.gloss.status == "done"), (ov.gloss.status, ov.gloss.error)
    texts = {t.text for t in ov.gloss.terms}
    assert {"Kubernetes", "consensus", "backpressure", "idempotent"} <= texts

    # 阈值：调高划线变少，调低变多
    ov.toolbar.slider.setValue(0)
    n_all = len(ov.visible())
    ov.toolbar.slider.setValue(80)
    n_few = len(ov.visible())
    assert n_all == len(ov.gloss.terms) and 0 < n_few < n_all
    ov.toolbar.slider.setValue(30)

    # 点击一个划线 -> 弹出解释并现场生成
    t = next(t for t in ov.visible() if t.text == "backpressure")
    pos = ov.term_rect(t).center().toPoint()
    send_mouse(ov, QEvent.MouseButtonPress, pos)
    assert ov.popup.isVisible() and ov.popup.term is t
    assert wait_until(lambda: bool(t.detail))
    assert app.store.explain_cache["backpressure"] == t.detail
    ov.grab().save(os.path.join(ART, "gloss_frozen.png"))

    # 跟随模式：蒙版只有划线/工具条可点，其余穿透
    ov.set_live(True)
    m = ov.mask()
    assert not m.isEmpty()
    assert m.contains(ov.term_rect(t).center().toPoint())
    assert not m.contains(QPoint(5, ov.height() - 5))
    ov.grab().save(os.path.join(ART, "gloss_live.png"))
    ov._watch.stop()
    ov.live = False

    # 钉到画布 -> 变成一个可分叉的问答节点；划线历史里依然可查
    n_before = len(app.store.nodes)
    node = ov._pin(t)
    assert len(app.store.nodes) == n_before + 1 and node.origin == "gloss" and node.answer == t.detail
    assert node.id in app.canvas.items
    assert app.store.gloss_history()[0].id == ov.gloss.id

    # 整图上画布 -> 跟随鼠标放下 -> 在画布上对同一张图继续划线（复用会话，不重复分析）
    cid = ov.capture_id
    ov._to_canvas()
    assert app.canvas.carry["capture_id"] == cid
    app.canvas.drop_carry(QPointF(-2000, 0))
    n = app.store.nodes[app.canvas.selected_id]
    assert n.attachments[0].capture_id == cid
    app.open_gloss_view(cid, "")
    ov2 = app.gloss_overlay
    assert ov2.viewer and ov2.gloss.id == ov.gloss.id and ov2.gloss.status == "done"
    ov2.grab().save(os.path.join(ART, "gloss_viewer.png"))
    ov2.close()

    # 历史面板
    app.canvas.show_canvas()
    app.canvas.b_hist.setChecked(True)
    assert app.canvas.history.list.count() >= 1
    app.canvas.grab().save(os.path.join(ART, "canvas_history.png"))


def test_annotation_reaches_model(app, fake_api):
    """真实 Anthropic 协议（本地假服务器）：发给模型的图片里包含圈画笔迹。"""
    from sdd.store import DONE
    app.settings.provider = "anthropic"
    app.settings.anthropic_key = "sk-synthetic"
    app.settings.anthropic_base = fake_api.url
    c = app.canvas
    img = QImage(200, 100, QImage.Format_ARGB32)
    img.fill(QColor("white"))
    capture(app, img)
    c.drop_carry(QPointF(0, 0))
    n = c.store.nodes[c.selected_id]
    from sdd.store import Stroke
    n.attachments[0].strokes.append(Stroke("#ff3b30", 6, [[20, 50], [180, 50]]))
    c.composer.edit.setPlainText("圈的是什么")
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    assert wait_until(lambda: n.status == DONE)
    assert n.answer == "假回答：你好，**世界**。"
    body = fake_api.requests[-1]["body"]
    data = base64.b64decode(body["messages"][0]["content"][0]["source"]["data"])
    sent = QImage.fromData(data)
    px = sent.pixelColor(100, 50)
    assert px.red() > 200 and px.green() < 120  # 红色笔迹
    assert sent.pixelColor(100, 10).green() > 240  # 其他地方保持原样


def test_middle_drag_selector(app):
    """中键模式由钩子驱动：start/end 事件 -> 框选 -> 进入跟随鼠标状态。"""
    from PySide6.QtGui import QCursor
    QCursor.setPos(QPoint(300, 300))
    app.on_mid("start", 100, 100)
    sel = app.selector
    assert sel is not None and sel.external
    sel.origin = QPoint(100, 100)
    QCursor.setPos(QPoint(300, 300))
    app.on_mid("end", 300, 300)
    QApplication.processEvents()
    assert app.canvas.carry is not None
