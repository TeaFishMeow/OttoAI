"""0.4.0 界面改版的回归测试：只测新出现的可交互元素和它们的后果（全部合成数据，Qt offscreen）。

覆盖路径：截图 → 放下（放下前写出后果）→ 圈画 → 一键预设（Alt+数字）→ 分叉 / 划线读图（节点悬停动作）
→ 选择性钉住（已钉状态）→ 历史（从划线工具条直达、右键整图上画布）→ 再次划线（复用会话）。
另测：图标集可缩放、无障碍名/提示/焦点、紧凑窗口、高 DPI（子进程 QT_SCALE_FACTOR）、主题一致。
截图写到 tests/artifacts/v04_*.png。"""
import json
import os
import re
import subprocess
import sys

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QInputMethodEvent, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolButton

from test_ui import app, capture, send_mouse, synth_screen, wait_until  # noqa: F401  (app 是 fixture)

ART = os.path.join(os.path.dirname(__file__), "artifacts")
CJK = re.compile(r"[一-鿿]")


def _buttons(w):
    return [b for b in w.findChildren(QToolButton) if b.objectName().startswith("sdd-")]


def _assert_accessible(btn):
    assert btn.objectName().startswith("sdd-"), btn
    assert CJK.search(btn.accessibleName()), (btn.objectName(), btn.accessibleName())
    assert btn.toolTip(), btn.objectName()
    assert btn.focusPolicy() & Qt.TabFocus, btn.objectName()


def _draft_with_image(app, at=QPointF(0, 0)):
    img, _ = synth_screen()
    capture(app, img)
    app.canvas.drop_carry(at)
    return app.store.nodes[app.canvas.selected_id]


def _done_node(app, prompt="解释一下这是什么"):
    from sdd.store import DONE
    img, _ = synth_screen()
    from sdd.qtutil import image_png
    cap = app.store.add_capture_png(image_png(img), img.width(), img.height())
    n = app.store.add_node(None, prompt, [cap.id], DONE, 0, 0, answer="合成回答：" + "这是一段说明。" * 12)
    app.canvas.sync()
    app.canvas.show_canvas()
    return n


# ---------------------------------------------------------------- 图标集
def test_icon_set_scales_and_has_states(qapp):
    from sdd import icons
    for name in icons.NAMES:
        ic = icons.icon(name)
        for logical, dpr in ((16, 1.0), (18, 1.5), (24, 2.0)):
            pm = ic.pixmap(QSize(logical, logical), dpr)
            assert pm.width() == round(logical * dpr), (name, pm.width(), dpr)
            img = pm.toImage()
            opaque = sum(1 for x in range(img.width()) for y in range(img.height()) if img.pixelColor(x, y).alpha() > 80)
            assert opaque > logical * dpr / 2, (name, logical, dpr)        # 真的画出了东西，没有糊成一片或空白
            assert opaque < img.width() * img.height() * 0.7, name
        on = ic.pixmap(QSize(24, 24), QIcon.Normal, QIcon.On).toImage()
        dis = ic.pixmap(QSize(24, 24), QIcon.Disabled, QIcon.Off).toImage()
        def strongest(im):
            return max((im.pixelColor(x, y) for x in range(24) for y in range(24)), key=lambda c: c.alpha())
        norm = ic.pixmap(QSize(24, 24), QIcon.Normal, QIcon.Off).toImage()
        assert strongest(norm).alpha() > 240, name
        assert strongest(dis).alpha() < 180, name                # 禁用态明显变淡（重叠笔画处也不超过 ~0.7）
        assert strongest(on).lightness() > 240, name             # 按下态（橙底）上是白色
    # 联系图
    from PySide6.QtGui import QPainter
    pm = QPixmap(len(icons.NAMES) * 40, 88)
    pm.fill(QColor(26, 29, 38))
    p = QPainter(pm)
    for i, name in enumerate(icons.NAMES):
        icons.draw_icon(p, name, QRectF(i * 40 + 12, 8, 16, 16))
        icons.draw_icon(p, name, QRectF(i * 40 + 4, 36, 32, 32))
    p.end()
    pm.save(os.path.join(ART, "v04_icons.png"))


# ---------------------------------------------------------------- 画布工具条
def test_canvas_toolbar_is_compact_named_and_keyboard_reachable(app):
    c = app.canvas
    c.show_canvas()
    c.setGeometry(0, 0, 1600, 900)
    c.update_provider_label()
    names = {b.objectName() for b in _buttons(c.toolbar)}
    assert {"sdd-canvas-capture", "sdd-canvas-record", "sdd-canvas-readscreen", "sdd-canvas-history",
            "sdd-canvas-fit", "sdd-canvas-middle", "sdd-canvas-provider", "sdd-canvas-settings",
            "sdd-canvas-close"} <= names
    for b in _buttons(c.toolbar):
        if b.objectName() != "sdd-canvas-provider":
            _assert_accessible(b)
    # 模型状态只占一个短词，完整句子在提示 / 无障碍描述里
    chip = c.provider_label
    assert chip.text() == "演示" and "离线演示模式" in chip.toolTip() and "离线演示模式" in chip.accessibleDescription()
    assert c.toolbar.width() < 460, c.toolbar.width()          # 旧版带整句说明时约 590
    # 按下态可辨认：历史按钮 checked，H 键切换
    assert not c.b_hist.isChecked()
    c.view.setFocus()
    QTest.keyClick(c, Qt.Key_H)
    assert c.b_hist.isChecked() and c.history.isVisible()
    QTest.keyClick(c, Qt.Key_H)
    assert not c.b_hist.isChecked()
    # 焦点环与按下态使用不同颜色
    from sdd import theme
    assert theme.FOCUS_HEX in c.toolbar.styleSheet() and ":checked" in c.toolbar.styleSheet()
    assert theme.FOCUS_HEX != theme.ACCENT_HEX


def test_canvas_start_buttons_open_the_right_selector(app, monkeypatch):
    c = app.canvas
    c.show_canvas()
    called = []
    monkeypatch.setattr(app, "start_capture", lambda: called.append("capture"))
    monkeypatch.setattr(app, "start_gloss", lambda: called.append("gloss"))
    QTest.mouseClick(c.b_capture, Qt.LeftButton)
    assert not c.isVisible()                                   # 先隐藏画布，不会截到自己
    assert wait_until(lambda: called == ["capture"], 2)
    c.show_canvas()
    QTest.mouseClick(c.b_read, Qt.LeftButton)
    assert wait_until(lambda: called == ["capture", "gloss"], 2)


# ---------------------------------------------------------------- 输入框：预设、读图、撤销、位置
def test_composer_action_tracks_enter_and_retains_accessible_labels(app):
    c = app.canvas
    comp = c.composer
    for button in (comp.b_read, comp.b_stop, c.lightbox.b_fit, c.lightbox.b_prev, c.lightbox.b_next):
        _assert_accessible(button)
        assert button.toolButtonStyle() == Qt.ToolButtonIconOnly
    assert (c.lightbox.b_prev.icon_name, c.lightbox.b_next.icon_name) == ("previous", "next")
    send = comp.b_send
    for state, label, glyph in (({}, "发送", "send"), ({"on": True}, "排队", "queue"),
                                ({"waiting": True}, "排队", "queue"), ({"queued": True}, "保存", "check"),
                                ({}, "发送", "send")):
        comp.set_running(**{"on": False, **state})
        assert send.accessibleName() == send.text() == label
        assert send.icon_name == glyph and label in send.toolTip()
        if glyph == "send":
            assert send.toolButtonStyle() == Qt.ToolButtonIconOnly and send.width() == send.height()
        else:
            assert send.toolButtonStyle() == Qt.ToolButtonTextBesideIcon and send.width() > send.height()


def test_canvas_hint_fits_content_and_disappears(app):
    _done_node(app)
    c = app.canvas
    c.setGeometry(0, 0, 640, 480)
    c.flash("已整理")
    short = c.hint.size()
    assert c.hint.isVisible() and short.width() < c.width() // 2
    c.flash("请检查终端里的确认提示。" * 8)
    assert c.hint.height() > short.height()
    assert c.rect().contains(c.hint.geometry())
    c._clear_flash()
    assert c.hint.isHidden()


def test_paste_from_canvas_grows_composer_and_keeps_short_prompts_compact(app):
    n = _done_node(app)
    c = app.canvas
    c.setGeometry(0, 0, 1100, 750)
    c.select(n.id)
    edit = c.composer.edit
    initial = edit.height()
    c.view.setFocus()
    assert wait_until(c.view.hasFocus)
    source = "\\[\nn = 12\\log_2\\left(\\frac{880}{440}\\right)\n\\]"
    QApplication.clipboard().setText(source)
    QTest.keyClick(QApplication.focusWidget(), Qt.Key_V, Qt.ControlModifier)
    assert edit.hasFocus() and edit.toPlainText() == source
    assert wait_until(lambda: edit.height() > initial and edit.verticalScrollBar().maximum() == 0)
    assert c.rect().contains(c.composer.geometry()) and n.meta["compose"] == source
    edit.setPlainText("long prompt " * 300)
    assert wait_until(lambda: edit.verticalScrollBar().maximum() > 0)
    assert edit.height() <= c.height() // 4
    edit.clear()
    assert wait_until(lambda: edit.height() == initial)
    c.view.setFocus()
    QTest.keyClick(c.view.viewport(), Qt.Key_V, Qt.AltModifier)
    assert edit.toPlainText() == ""


def test_draft_state_and_image_action_do_not_overlap(app):
    app.canvas.show_canvas()
    n = _draft_with_image(app)
    it = app.canvas.items[n.id]
    app.canvas.grab()
    assert it.show_actions() and "read" in it.actions()
    assert not it._corner_rect.isEmpty()
    assert not it._corner_rect.intersects(it._actions_group())


def test_presets_full_text_wrap_and_alt_number_sends(app):
    from sdd.store import DONE
    c = app.canvas
    c.show_canvas()
    c.setGeometry(0, 0, 1600, 900)
    d = _draft_with_image(app)
    comp = c.composer
    chips = comp.preset_buttons()
    assert [b.text() for b in chips] == app.settings.presets       # 默认预设完整显示，不再截成"解释一下这是…"
    for i, b in enumerate(chips):
        _assert_accessible(b)
        assert f"Alt+{i + 1}" in b.toolTip()
    for b in [comp.b_send, comp.b_read]:
        _assert_accessible(b)
    # 键盘可达：输入框里 Tab 走到第一个预设，焦点链里依次是全部预设与发送键
    assert comp.edit.tabChangesFocus()
    chain, w = [], comp.edit
    for _ in range(len(chips) + 1):
        w = w.nextInFocusChain()
        while not (w.focusPolicy() & Qt.TabFocus):
            w = w.nextInFocusChain()
        chain.append(w)
    assert chain == chips + [comp.b_send]
    assert comp.b_read.isVisibleTo(comp)                       # 有图 → 就地可见"读图"
    assert not comp.b_undo.isVisibleTo(comp)                   # 还没圈画 → 不显示撤销
    # Alt+2 = 第二个预设，一次按键发出
    QTest.keyClick(comp.edit, Qt.Key_2, Qt.AltModifier)
    assert wait_until(lambda: d.status == DONE)
    assert d.prompt == app.settings.presets[1]


def test_composer_compact_wraps_and_never_covers_selected_node(app):
    c = app.canvas
    c.show_canvas()
    c.setGeometry(0, 0, 800, 600)
    QApplication.processEvents()
    d = _draft_with_image(app)
    comp = c.composer
    assert comp.width() <= 800 - 32
    chips = comp.preset_buttons()
    # 0.6.3：输入区更宽、胶囊更紧凑，800 宽时五个预设排成一行；真正窄的时候折行，而不是截断
    c.setGeometry(0, 0, 460, 600)
    QApplication.processEvents()
    c.reposition_overlays()
    QApplication.processEvents()
    ys = {b.geometry().y() for b in chips}
    assert len(ys) >= 2, ys
    for b in chips + [comp.b_send]:
        tl = b.mapTo(comp, QPoint(0, 0))
        assert comp.rect().contains(QRect(tl, b.size())), b.objectName()   # 没有被裁掉
    c.setGeometry(0, 0, 800, 600)
    QApplication.processEvents()
    c.reposition_overlays()
    QApplication.processEvents()
    for b in chips + [comp.b_send]:
        tl = b.mapTo(comp, QPoint(0, 0))
        assert comp.rect().contains(QRect(tl, b.size())), b.objectName()   # 没有被裁掉
    assert QRect(QPoint(0, 0), c.size()).contains(comp.geometry())
    assert QRect(QPoint(0, 0), c.size()).contains(c.toolbar.geometry())
    c.grab().save(os.path.join(ART, "v04_canvas_compact.png"))
    # 节点贴近屏幕底部：输入框换到别处，不盖住节点
    for target in (QPointF(0, 0), QPointF(0, 220), QPointF(-300, 120)):
        it = c.items[d.id]
        c.view.centerOn(it.sceneBoundingRect().center() - (target - QPointF(0, 0)))
        c.reposition_overlays()
        r = it.sceneBoundingRect()
        node = QRectF(c.view.mapFromScene(r.topLeft()), c.view.mapFromScene(r.bottomRight()))
        if node.bottom() < c.height() - comp.height() - 40 or node.top() > comp.height() + 40:
            assert not QRectF(comp.geometry()).intersects(node), (target, comp.geometry(), node)
    # 历史面板打开时，不和工具条重叠
    c.b_hist.setChecked(True)
    assert not c.history.geometry().intersects(c.toolbar.geometry())
    c.b_hist.setChecked(False)


# ---------------------------------------------------------------- 紧凑窗口：截图卡片 + 输入框一次摆好（640×420）
def _view_rect(c, it, r):
    return QRectF(QPointF(c.view.mapFromScene(it.mapToScene(r.topLeft()))),
                  QPointF(c.view.mapFromScene(it.mapToScene(r.bottomRight()))))


def _assert_framed(c, nid, tag):
    """节点（含截图）和输入框都完整在视图里、互不遮挡、都不在工具条下面。"""
    QApplication.processEvents()
    it = c.items[nid]
    canvas = QRectF(0, 0, c.width(), c.height())
    tb = QRectF(c.toolbar.geometry())
    comp = QRectF(c.composer.geometry())
    node = c._node_view_rect(it)
    img = _view_rect(c, it, it._img_rects[0][1])
    assert c.composer.isVisible(), tag
    for name, r in (("node", node), ("img", img), ("composer", comp)):
        assert canvas.contains(r), (tag, name, r, canvas)
        assert not r.intersects(tb), (tag, name, r, tb)
    assert not comp.intersects(node), (tag, comp, node)
    assert c.composer.height() == c.composer.heightForWidth(c.composer.width())   # 按实际排版高度预留


def _compact_draft(app, w, h, img_w=460, img_h=150):
    c = app.canvas
    c.show_canvas()
    img = QImage(img_w, img_h, QImage.Format_ARGB32)
    img.fill(QColor("#d8e8e0"))
    capture(app, img)                       # start_carry 会把画布铺满屏幕，之后再缩成紧凑尺寸
    c.setGeometry(0, 0, w, h)
    c.view.resetTransform()
    QApplication.processEvents()
    c.drop_carry(QPointF(0, 0))
    return app.store.nodes[c.selected_id]


def test_compact_640x420_image_and_composer_fit_in_one_view(app):
    c = app.canvas
    d = _compact_draft(app, 640, 420)
    nid = d.id
    pos, size = (d.x, d.y), (d.w, d.h)
    _assert_framed(c, nid, "drop")
    assert c.view.transform().m11() >= c.FRAME_MIN_ZOOM
    c.grab().save(os.path.join(ART, "v04_canvas_compact_640.png"))
    # QA 的两种顺序：center_on → select，select → center_on
    c.center_on(nid)
    _assert_framed(c, nid, "center_on (selected)")
    c.select(nid)
    _assert_framed(c, nid, "center_on→select")
    c.select(None)
    c.view.resetTransform()
    c.center_on(nid)                        # 未选中：普通居中
    c.select(nid)
    _assert_framed(c, nid, "unselected center_on→select")
    # 从"节点一半钻在工具条下"的视图开始
    c.view.resetTransform()
    c.view.centerOn(c.items[nid].sceneBoundingRect().center() + QPointF(0, 150))
    c.select(nid)
    _assert_framed(c, nid, "select from cropped view")
    c.center_on(nid)
    _assert_framed(c, nid, "select→center_on")
    # 只移动视图：保存的位置 / 大小不变
    assert (d.x, d.y, d.w, d.h) == (*pos, *size)
    # 打字不移动视图，输入框不跳
    tr, geo = c.view.transform(), c.composer.geometry()
    # QTest.keyClicks 只能合成 ASCII；中文用提交式输入法事件
    QTest.keyClicks(c.composer.edit, "this image")
    ime = QInputMethodEvent()
    ime.setCommitString("这张图")
    QApplication.sendEvent(c.composer.edit, ime)
    QApplication.processEvents()
    assert c.composer.edit.toPlainText().endswith("这张图")
    assert c.view.transform() == tr and c.composer.geometry() == geo
    # 点着节点圈画：视图不动（指针下的内容不跑）
    it = c.items[nid]
    p0 = c.view.mapFromScene(it.mapToScene(it._img_rects[0][1].center()))
    vp = c.view.viewport()
    send_mouse(vp, QEvent.MouseButtonPress, p0)
    send_mouse(vp, QEvent.MouseMove, p0 + QPoint(30, 10), Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(30, 10), Qt.LeftButton, Qt.NoButton)
    assert len(d.attachments[0].strokes) == 1 and c.view.transform() == tr
    # 发送后流式回答：视图不跟着跳
    from sdd.store import DONE
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    assert wait_until(lambda: d.status == DONE)
    assert c.view.transform() == tr


def test_compact_oversized_card_keeps_natural_navigation(app):
    from sdd.store import DONE
    c = app.canvas
    d = _compact_draft(app, 640, 420, 460, 900)
    nid = d.id
    QApplication.processEvents()
    it = c.items[nid]
    tb = QRectF(c.toolbar.geometry())
    node = c._node_view_rect(it)
    comp = QRectF(c.composer.geometry())
    canvas = QRectF(0, 0, c.width(), c.height())
    assert c.view.transform().m11() == 1.0                       # 真放不下：不擅自缩小
    assert 0 <= node.top() < 120 and not node.intersects(tb)     # 标题和截图顶部在工具条下方可见
    assert canvas.contains(comp) and not comp.intersects(tb)
    assert (d.x, d.y) == (0 - 460 * min(1.0, 420 / 460) / 2, -40)   # 保存的位置就是放下的位置
    # 平移 = 只有视图在动；打字不触发重新摆放
    tr = c.view.transform()
    vp = c.view.viewport()
    send_mouse(vp, QEvent.MouseButtonPress, QPoint(620, 400))
    send_mouse(vp, QEvent.MouseMove, QPoint(620, 300), Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, QPoint(620, 300), Qt.LeftButton, Qt.NoButton)
    moved = c.view.transform()
    assert moved != tr
    c.select(nid, frame=False)
    QTest.keyClicks(c.composer.edit, "look below")
    QApplication.processEvents()
    assert c.view.transform() == moved
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    assert wait_until(lambda: d.status == DONE)
    assert c.view.transform() == moved


def test_normal_screen_drop_keeps_zoom_and_frames(app):
    c = app.canvas
    d = _compact_draft(app, 1600, 900)
    _assert_framed(c, d.id, "1600x900 drop")
    assert c.view.transform().m11() == 1.0
    c.center_on(d.id)
    _assert_framed(c, d.id, "1600x900 center_on")
    assert c.view.transform().m11() == 1.0


def test_sending_a_followup_reveals_the_new_branch_once(app):
    c = app.canvas
    root = _done_node(app)
    c.setGeometry(0, 0, 900, 620)
    c.select(root.id)
    c.center_on(root.id)
    QApplication.processEvents()
    original = c.view.viewportTransform()
    c.composer.edit.setPlainText("第二问")
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    child = app.store.nodes[c.selected_id]
    assert child.parent == root.id
    assert QRectF(c.view.viewport().rect()).contains(c._node_view_rect(c.items[child.id]))
    assert c.view.viewportTransform() != original
    camera = c.view.viewportTransform()
    assert wait_until(lambda: child.status == "done")
    assert c.view.viewportTransform() == camera
    assert c.composer.edit.hasFocus()


def test_reposition_keeps_composer_icon_and_context_selection(app):
    c = app.canvas
    root = _done_node(app)
    c.select(root.id)
    label = c.composer.label
    label.setSelection(0, 2)
    before = c.composer.ctx_icon.pixmap().cacheKey()
    c.reposition_overlays()
    assert c.composer.ctx_icon.pixmap().cacheKey() == before
    assert len(label.text()) >= 2 and label.selectedText() == label.text()[:2]      # 可见文字只有提问本身


def test_question_entry_tab_navigation_and_shift_enter(app):
    c = app.canvas
    d = _compact_draft(app, 640, 420)
    comp = c.composer
    c.activateWindow()
    comp.edit.setFocus()
    assert wait_until(lambda: QApplication.focusWidget() is comp.edit, 2)

    def press(key, mod=Qt.NoModifier):
        QTest.keyClick(QApplication.focusWidget(), key, mod)
        QApplication.processEvents()
        return QApplication.focusWidget()

    # 输入框 → Tab → 第一个预设 → … → 发送 → Tab 离开输入区
    assert press(Qt.Key_Tab) is comp.preset_buttons()[0]
    for _ in comp.preset_buttons()[1:]:
        press(Qt.Key_Tab)
    assert press(Qt.Key_Tab) is comp.b_send
    out = press(Qt.Key_Tab)
    assert out is not None and not comp.isAncestorOf(out)
    # 继续 Tab 能绕回到输入框（Qt 标准焦点链，不陷在任何一处）
    for _ in range(40):
        if QApplication.focusWidget() is comp.edit:
            break
        press(Qt.Key_Tab)
    assert QApplication.focusWidget() is comp.edit
    # Shift+Tab 离开输入框，不插入制表符
    back = press(Qt.Key_Backtab, Qt.ShiftModifier)
    assert back is not comp.edit and comp.edit.toPlainText() == ""
    comp.edit.setFocus()
    # Shift+Enter 换行、不发送；Enter 发送
    QTest.keyClicks(comp.edit, "line one")
    QTest.keyClick(comp.edit, Qt.Key_Return, Qt.ShiftModifier)
    QTest.keyClicks(comp.edit, "line two")
    assert comp.edit.toPlainText() == "line one\nline two" and d.status == "draft"
    QTest.keyClick(comp.edit, Qt.Key_Return)
    assert wait_until(lambda: d.prompt == "line one\nline two")


def test_undo_appears_after_marking(app):
    c = app.canvas
    c.show_canvas()
    c.setGeometry(0, 0, 1600, 900)
    d = _draft_with_image(app)
    it = c.items[d.id]
    c.center_on(d.id)
    QApplication.processEvents()
    _, r, s = it._img_rects[0]
    vp = c.view.viewport()
    p0 = c.view.mapFromScene(it.mapToScene(r.topLeft() + QPointF(50, 40)))
    send_mouse(vp, QEvent.MouseButtonPress, p0)
    for k in range(1, 6):
        send_mouse(vp, QEvent.MouseMove, p0 + QPoint(k * 10, k * 4), Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, p0 + QPoint(50, 20), Qt.LeftButton, Qt.NoButton)
    assert len(d.attachments[0].strokes) == 1
    assert c.composer.b_undo.isVisibleTo(c.composer)
    QTest.mouseClick(c.composer.b_undo, Qt.LeftButton)
    assert d.attachments[0].strokes == [] and not c.composer.b_undo.isVisibleTo(c.composer)


# ---------------------------------------------------------------- 节点悬停动作：分叉 / 划线读图
def _click_action(c, nid, key):
    it = c.items[nid]
    it.hover = True
    r = it.action_rects()[key]
    vp = c.view.viewport()
    p = c.view.mapFromScene(it.mapToScene(r.center()))
    send_mouse(vp, QEvent.MouseMove, p, Qt.NoButton, Qt.NoButton)
    send_mouse(vp, QEvent.MouseButtonPress, p)
    send_mouse(vp, QEvent.MouseButtonRelease, p, Qt.LeftButton, Qt.NoButton)


def test_node_actions_branch_and_read_are_one_click(app):
    c = app.canvas
    c.setGeometry(0, 0, 1600, 900)
    root = _done_node(app)
    kid = app.store.add_node(root.id, "第二个问题", status="done", answer="b")
    kid2 = app.store.add_node(root.id, "第三个问题", status="done", answer="c")
    c.sync()
    c.select(kid.id)
    c.view.resetTransform()
    c.center_on(root.id)
    QApplication.processEvents()
    it = c.items[root.id]
    assert it.mode == "card"
    assert it.actions() == ["branch", "read", "open", "dot"]
    it.hover = True
    it.update()
    QApplication.processEvents()
    c.grab().save(os.path.join(ART, "v04_canvas_actions.png"))
    # 分叉：一次点击 → 选中这个节点，输入框写明"分叉自…"并获得焦点
    _click_action(c, root.id, "branch")
    assert c.selected_id == root.id and "分叉自" in c.composer.label.toolTip()
    # 划线读图：一次点击 → 在这张图上打开划线（查看模式），不新增节点
    n_nodes = len(app.store.nodes)
    c.show_canvas()
    _click_action(c, root.id, "read")
    ov = app.gloss_overlay
    assert ov is not None and ov.viewer and ov.capture_id == root.attachments[0].capture_id
    assert len(app.store.nodes) == n_nodes
    assert wait_until(lambda: ov.gloss.status == "done")
    gid = ov.gloss.id
    ov.close()
    # 再读一次（键盘 G）：复用同一次划线会话，不重复分析
    c.show_canvas()
    c.select(root.id)
    c.view.setFocus()
    QTest.keyClick(c, Qt.Key_G)
    assert app.gloss_overlay.gloss.id == gid
    app.gloss_overlay.close()
    # 形态动作：收成圆点
    c.show_canvas()
    c.select(None)
    _click_action(c, kid2.id, "dot")
    assert app.store.nodes[kid2.id].mode == "dot" and c.items[kid2.id].mode == "dot"


def test_drop_hint_names_the_consequence(app):
    c = app.canvas
    c.setGeometry(0, 0, 1600, 900)
    root = _done_node(app)
    img, _ = synth_screen()
    capture(app, img.copy(0, 0, 300, 100))
    c.move_carry(c.items[root.id].sceneBoundingRect().center())
    assert c.items[root.id].drop_hint and c.items[root.id].drop_label() == "从这里分叉"
    assert "放下 = 从这里分叉" in c.hint.text()
    QApplication.processEvents()
    c.grab().save(os.path.join(ART, "v04_canvas_drop.png"))
    c.move_carry(QPointF(5000, 5000))
    assert not c.items[root.id].drop_hint and "放下 = 新话题" in c.hint.text()
    c._set_mode(root, "dot")
    dot = c.items[root.id]
    c.move_carry(dot.hub())
    assert dot.drop_hint and dot.boundingRect().contains(dot._drop_box())
    assert dot.shape().contains(dot._drop_box().center())
    assert not dot.shape().contains(dot._drop_box().topRight() + QPointF(10, 12))
    c.drop_carry(QPointF(5000, 5000))
    d = app.store.nodes[c.selected_id]
    capture(app, img.copy(0, 0, 200, 80))
    c.move_carry(c.items[d.id].sceneBoundingRect().center())
    assert c.items[d.id].drop_label() == "追加到这个草稿"
    c.cancel_carry()


# ---------------------------------------------------------------- 划线：分段开关、选择性钉住、历史直达
def _gloss(app):
    img, _ = synth_screen()
    scr = app.canvas.screen()
    frozen = QPixmap(scr.geometry().size())
    frozen.fill(QColor("#3b4252"))
    from PySide6.QtGui import QPainter
    p = QPainter(frozen)
    p.drawImage(60, 120, img)
    p.end()
    app._on_gloss_selected(img, QRect(60, 120, img.width(), img.height()), frozen, scr)
    ov = app.gloss_overlay
    assert wait_until(lambda: ov.gloss.status == "done")
    return ov


def test_gloss_toolbar_freeze_follow_segmented(app):
    ov = _gloss(app)
    tb = ov.toolbar
    for b in _buttons(tb):
        _assert_accessible(b)
    assert tb.b_freeze.isChecked() and not tb.b_live.isChecked() and not ov.live
    QTest.mouseClick(tb.b_live, Qt.LeftButton)
    assert ov.live and tb.b_live.isChecked() and not tb.b_freeze.isChecked()
    QTest.mouseClick(tb.b_freeze, Qt.LeftButton)
    assert not ov.live and tb.b_freeze.isChecked()
    # 全部是图标：工具条上没有说明文字；阈值方向和划出的个数在滑块提示里
    from PySide6.QtWidgets import QLabel
    assert not [l.text() for l in tb.findChildren(QLabel) if l.text()]
    assert all(not b.text() or b.toolButtonStyle() == Qt.ToolButtonIconOnly for b in _buttons(tb))
    assert "困惑阈值" in tb.slider.toolTip() and "划更多" in tb.slider.toolTip()
    assert tb.slider.accessibleName() == "困惑阈值"
    ov.close()


def test_selective_pin_state_history_and_read_again(app):
    ov = _gloss(app)
    t = next(t for t in ov.visible() if t.text == "backpressure")
    send_mouse(ov, QEvent.MouseButtonPress, ov.term_rect(t).center().toPoint())
    assert ov.popup.isVisible() and not ov.popup.b_pin.isChecked()
    assert wait_until(lambda: bool(t.detail))
    n0 = len(app.store.nodes)
    QTest.mouseClick(ov.popup.b_pin, Qt.LeftButton)
    # 后果就地可见：弹窗不关，图钉变成按下态（提示 / 无障碍名是"已钉 · 去画布"），词旁出现图钉
    assert ov.popup.isVisible() and ov.popup.b_pin.isChecked() and "已钉" in ov.popup.b_pin.accessibleName()
    assert "已钉" in ov.popup.b_pin.toolTip()
    assert len(app.store.nodes) == n0 + 1
    assert app.store.pinned_texts(ov.capture_id) == {"backpressure"}
    ov.grab().save(os.path.join(ART, "v04_gloss_pinned.png"))
    # 另一个词不钉：只留在历史里
    t2 = next(t for t in ov.visible() if t.text == "Kubernetes")
    send_mouse(ov, QEvent.MouseButtonPress, ov.term_rect(t2).center().toPoint())
    assert not ov.popup.b_pin.isChecked()
    # 回到已钉的词：按钮仍是已钉；再钉不会重复
    ov.open_term(t)
    assert ov.popup.b_pin.isChecked()
    ov._pin(t)
    assert len(app.store.nodes) == n0 + 1
    cid, gid = ov.capture_id, ov.gloss.id
    # 划线工具条直达历史
    QTest.mouseClick(ov.toolbar.b_history, Qt.LeftButton)
    c = app.canvas
    assert app.gloss_overlay is None and c.isVisible() and c.b_hist.isChecked()
    item = c.history.list.item(0)
    assert item.data(Qt.UserRole) == gid and "已钉到画布 1 个" in item.text()
    c.setGeometry(0, 0, 1280, 800)
    QApplication.processEvents()
    c.grab().save(os.path.join(ART, "v04_history.png"))
    # 历史 → 整图上画布（右键菜单的同一个入口）
    c.history.carry_capture.emit(cid)
    assert c.carry is not None and c.carry["capture_id"] == cid and not c.b_hist.isChecked()
    c.drop_carry(QPointF(-3000, 0))
    whole = app.store.nodes[c.selected_id]
    assert whole.attachments[0].capture_id == cid
    # 整图节点上直接"读图"：复用同一个划线会话，钉过的词仍显示已钉
    c.composer.read.emit()
    ov2 = app.gloss_overlay
    assert ov2.viewer and ov2.gloss.id == gid
    assert not ov2.toolbar.b_live.isEnabled()
    t_again = next(x for x in ov2.gloss.terms if x.text == "backpressure")
    ov2.open_term(t_again)
    assert ov2.popup.b_pin.isChecked()
    assert ov2.popup.detail.height() > 120          # 第一次打开就按真实宽度排版，解释不被挤成一条缝
    assert ov2.popup.b_pin.width() == ov2.popup.b_pin.height()              # 纯图标：已钉也不会撑宽
    ov2.grab().save(os.path.join(ART, "v04_gloss_viewer.png"))
    # 已钉 → 再点按钮 = 去画布上的那个节点
    QTest.mouseClick(ov2.popup.b_pin, Qt.LeftButton)
    pinned = app.store.pinned_node(cid, "backpressure")
    assert app.gloss_overlay is None and c.selected_id == pinned.id


# ---------------------------------------------------------------- 其余表面：框选、录屏条、设置
def test_selector_modes_share_theme(app):
    from sdd import theme
    from sdd.capture import MODES, RegionSelector
    assert MODES["record"][1] == theme.RECORD and MODES["gloss"][1] == theme.GLOSS
    sel = RegionSelector("划线读屏：框选要读的区域 · 单击=整屏 · Esc 取消", mode="gloss")
    assert sel.objectName() == "sdd-selector-gloss" and sel.accessibleName() == "划线框选"
    sel.origin, sel.cur = QPoint(120, 140), QPoint(520, 320)
    sel.grab().save(os.path.join(ART, "v04_selector_gloss.png"))
    sel.close()


def test_record_bar_icons(app):
    from sdd.recorder import ControlBar
    bar = ControlBar(QRect(40, 40, 320, 200), QRect(0, 0, 1280, 800), "Ctrl+Alt+R", 120)
    _assert_accessible(bar.b_done)
    _assert_accessible(bar.b_cancel)
    assert bar.b_done.toolButtonStyle() == Qt.ToolButtonIconOnly and "Ctrl+Alt+R" in bar.b_done.toolTip()
    w0 = bar.width()
    bar.set_elapsed(0.6)                    # 闪烁不改变控件可见性，控制条不抖
    bar.set_elapsed(1.1)
    assert bar.width() == w0 and bar.dot.isVisibleTo(bar)


def test_settings_dialog_dark_tabs_fit_and_roundtrip(app):
    from sdd import theme
    from sdd.settings_dialog import SettingsDialog
    s = app.settings
    before = dict(vars(s))
    d = SettingsDialog(s)
    assert d.styleSheet() == theme.DIALOG_CSS
    assert d.tabs.count() >= 5 and all(not d.tabs.tabIcon(i).isNull() for i in range(d.tabs.count()))
    assert d.sizeHint().height() <= 640                         # 1366×768 屏幕也放得下
    d.resize(560, 520)
    d.grab().save(os.path.join(ART, "v04_settings.png"))
    d.apply()
    assert dict(vars(s)) == before                              # 不改任何东西 → 设置原样保留
    d.close()


# ---------------------------------------------------------------- 高 DPI（真实缩放比，子进程）
@pytest.mark.parametrize("scale,w,h", [("2", 900, 560), ("1.5", 1280, 720)])
def test_high_dpi_render(tmp_path, scale, w, h):
    out = os.path.join(ART, f"v04_canvas_hidpi_{scale.replace('.', '_')}x.png")
    # 子进程与父进程显式约定 UTF-8（中文 Windows 上 text=True 默认按 GBK 解码会失败）
    env = dict(os.environ, QT_SCALE_FACTOR=scale, QT_QPA_PLATFORM="offscreen", SDD_HOME=str(tmp_path),
               PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    probe = os.path.join(os.path.dirname(__file__), "hidpi_probe.py")
    r = subprocess.run([sys.executable, probe, out, str(w), str(h)], env=env, capture_output=True,
                       encoding="utf-8", errors="replace", timeout=60)
    assert r.returncode == 0, (r.stderr or "")[-2000:]
    lines = [ln for ln in (r.stdout or "").splitlines() if ln.startswith("SDD_HIDPI_JSON ")]
    assert lines, ((r.stdout or "")[-1000:], (r.stderr or "")[-1000:])
    m = json.loads(lines[-1][len("SDD_HIDPI_JSON "):])
    assert abs(m["dpr"] - float(scale)) < 0.01
    assert m["grab_w"] == round(w * float(scale))               # 截图是设备像素，没有被缩小再放大
    assert m["icon_px"][0] == round(18 * float(scale))          # 图标按设备像素现画
    W, H = m["win"]
    x, y, tw, th = m["toolbar"]
    assert x >= 0 and y >= 0 and x + tw <= W and y + th <= H
    cx, cy, cw, ch = m["composer"]
    assert cx >= 0 and cy >= 0 and cx + cw <= W and cy + ch <= H
    assert not QRect(*m["composer"]).intersects(QRect(*m["node"]))
    assert not QRect(*m["toolbar"]).intersects(QRect(*m["node"]))     # 节点（和它的悬停动作）不钻到工具条下
    assert m["chips_visible"]
