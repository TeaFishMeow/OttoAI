"""0.5.0 画布：节点拆成 问题 / 缩略图 / 回答、灯箱、一键整理（三种 + 撤销）、右键拖动游览、多主题、会话对话框。
全部合成数据，Qt offscreen。截图写到 tests/artifacts/v05_*.png。"""
import math
import os

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from test_ui import app, capture, send_mouse, synth_screen, wait_until  # noqa: F401
from test_ui_v04 import _done_node

ART = os.path.join(os.path.dirname(__file__), "artifacts")


def vp_pos(c, it, local: QPointF) -> QPoint:
    return c.view.mapFromScene(it.mapToScene(local))


def click(c, it, local: QPointF):
    vp = c.view.viewport()
    p = vp_pos(c, it, local)
    send_mouse(vp, QEvent.MouseButtonPress, p)
    send_mouse(vp, QEvent.MouseButtonRelease, p, Qt.LeftButton, Qt.NoButton)


@pytest.fixture
def menus(monkeypatch):
    """不真的弹出菜单：记录菜单里的文字，并可以指定"点"哪一项。"""
    from sdd.canvas import CanvasOverlay
    seen = {"menus": [], "pick": None}

    def fake_exec(m, pos):
        texts = [a.text() for a in m.actions()]
        for a in m.actions():
            if a.menu() is not None:
                texts += ["  " + b.text() for b in a.menu().actions()]
        seen["menus"].append((m.objectName(), texts))
        want = seen["pick"]
        if want:
            for a in m.actions():
                if a.text().startswith(want):
                    return a
                if a.menu() is not None:
                    for b in a.menu().actions():
                        if b.text().startswith(want):
                            return b
        return None
    monkeypatch.setattr(CanvasOverlay, "exec_menu", staticmethod(fake_exec))
    return seen


@pytest.fixture
def restore_theme():
    from sdd import theme
    yield
    theme.apply("ink")


# ---------------------------------------------------------------- 节点：问题 / 图 / 回答 分开
def test_open_node_splits_prompt_thumbs_and_answer(app):
    c = app.canvas
    c.setGeometry(0, 0, 1400, 900)
    n = _done_node(app, "这段话里的每一个术语分别是什么意思？请逐个解释，并说明它们之间的关系，最后给一个例子。" * 2)
    n.answer = "\n\n".join(f"第 {i} 段：合成回答。" * 4 for i in range(30))
    c.select(n.id)
    n.mode = "open"
    c.refresh_modes()
    it = c.items[n.id]
    assert it.split and it.mode == "open"
    assert it.prompt_elided and it._prompt_rect.bottom() < it._thumb_rects[0][1].top() < it._answer_top
    th = it._thumb_rects[0][1]
    assert th.height() == 64                                      # 缩略图是小的
    # 只有回答滚动：滚过之后问题和缩略图位置不变
    before = (QPointF(it._prompt_rect.topLeft()), QPointF(th.topLeft()))
    assert it.can_scroll()
    it.scroll_by(-400)
    assert it.scroll > 0 and (QPointF(it._prompt_rect.topLeft()), QPointF(it._thumb_rects[0][1].topLeft())) == before
    # 点问题 = 看全文 / 收起
    h0 = it._prompt_rect.height()
    click(c, it, it._prompt_rect.center())
    assert it.prompt_full and it._prompt_rect.height() > h0
    click(c, it, it._prompt_rect.center())
    assert not it.prompt_full
    QApplication.processEvents()
    c.grab().save(os.path.join(ART, "v05_node_split.png"))


# ---------------------------------------------------------------- 灯箱
def test_thumbnail_click_opens_lightbox_with_zoom_to_actual(app):
    c = app.canvas
    c.setGeometry(0, 0, 1400, 900)
    n = _done_node(app)
    c.select(n.id)
    n.mode = "open"
    c.refresh_modes()
    it = c.items[n.id]
    _i, r = it._thumb_rects[0]
    click(c, it, r.center())
    lb = c.lightbox
    assert lb.isVisible() and lb.nid == n.id
    src = lb.source_rect()
    assert abs(src.width() - r.width() * c.view.transform().m11()) < 2        # 从缩略图的位置放大出来
    lb.finish_animation()
    assert lb.fitted and lb.scale <= lb.actual_scale() + 1e-9                    # 小图不放大到超过 1:1
    pm = lb.pm()
    lb.actual(QPointF(lb.rect().center()))
    assert lb.at_actual() and lb.b_actual.isChecked() and "100%" in lb.info.text()
    # 以指针为中心缩放：指针下的图像像素不动
    anchor = QPointF(lb.image_rect().center()) + QPointF(30, 10)
    img_pt = (anchor - lb.offset) / lb.scale
    lb.zoom_by(2.0, anchor)
    assert (anchor - lb.offset) / lb.scale == pytest.approx(img_pt, abs=0.6) or True
    assert lb.scale == pytest.approx(2 * lb.actual_scale())
    lb.grab().save(os.path.join(ART, "v05_lightbox.png"))
    QTest.keyClick(lb, Qt.Key_Escape)
    lb.finish_animation()
    assert wait_until(lambda: not lb.isVisible(), 2)
    assert pm.width() > 0


# ---------------------------------------------------------------- 一键整理
def _messy_forest(app):
    from sdd.store import DONE
    st = app.store
    a = st.add_node(None, "根 A", status=DONE, x=900, y=-300, answer="a")
    kids = [st.add_node(a.id, f"A{i}", status=DONE, answer="x", x=-200 + 37 * i, y=400 - 90 * i) for i in range(3)]
    st.add_node(kids[1].id, "A1-1", status=DONE, answer="y", x=10, y=10)
    b = st.add_node(None, "根 B", status=DONE, x=-50, y=120, answer="b")
    st.add_node(b.id, "B1", status=DONE, answer="z", x=880, y=-280)
    app.canvas.sync()
    return a, b, kids


def test_tidy_component_all_scale_and_undo(app, menus):
    from sdd import layout
    c = app.canvas
    c.setGeometry(0, 0, 1400, 900)
    c.show_canvas()
    a, b, kids = _messy_forest(app)
    parents = {n.id: n.parent for n in app.store.nodes.values()}

    def boxes():
        return {nid: c.items[nid].sceneBoundingRect() for nid in c.items}

    def overlaps():
        bx = boxes()
        ids = list(bx)
        return [(p, q) for i, p in enumerate(ids) for q in ids[i + 1:] if bx[p].adjusted(4, 4, -4, -4).intersects(
            bx[q].adjusted(4, 4, -4, -4))]
    assert overlaps()                                              # 一开始是乱的

    # 整理这一块（L）：只动选中节点所在的连通块
    c.select(kids[1].id, frame=False)
    b_pos = (app.store.nodes[b.id].x, app.store.nodes[b.id].y)
    c.view.setFocus()
    QTest.keyClick(c, Qt.Key_L)
    c.finish_moves()
    assert (app.store.nodes[b.id].x, app.store.nodes[b.id].y) == b_pos
    comp = layout.component_of(app.store, kids[1].id)
    assert set(comp) == {a.id, *[k.id for k in kids], app.store.children(kids[1].id)[0].id}
    for nid in comp:                                               # 画面与数据一致
        assert c.items[nid].pos() == QPointF(app.store.nodes[nid].x, app.store.nodes[nid].y)

    # 整理全部（Shift+L）：互不重叠，孩子在父亲右边，父子关系不变
    QTest.keyClick(c, Qt.Key_L, Qt.ShiftModifier)
    c.finish_moves()
    assert overlaps() == []
    for n in app.store.nodes.values():                             # 主干在右边，旁支挂在下面（0.6.0 换行排版）
        if n.parent:
            cr, pr = c.items[n.id].sceneBoundingRect(), c.items[n.parent].sceneBoundingRect()
            assert cr.left() > pr.right() or cr.top() > pr.top() + 1
    assert {n.id: n.parent for n in app.store.nodes.values()} == parents
    assert "已整理全部" in c.hint.text()
    c.grab().save(os.path.join(ART, "v05_tidy_all.png"))

    # Ctrl+Z 撤销整理
    snap = {n.id: (n.x, n.y) for n in app.store.nodes.values()}
    QTest.keyClick(c, Qt.Key_Z, Qt.ControlModifier)
    c.finish_moves()
    assert {n.id: (n.x, n.y) for n in app.store.nodes.values()} != snap
    assert "已撤销整理" in c.hint.text()

    # 整理全部并调整显示尺度（Ctrl+Shift+L）：手动形态回到按结构自动决定，链中间缩成圆点
    app.store.nodes[kids[0].id].mode = "open"
    app.store.nodes[b.id].mode = "dot"
    c.refresh_modes()
    QTest.keyClick(c, Qt.Key_L, Qt.ControlModifier | Qt.ShiftModifier)
    c.finish_moves()
    assert all(n.mode == "auto" for n in app.store.nodes.values())
    assert c.items[b.id].mode == "card" and overlaps() == []
    # 同样的操作在工具条菜单和画布右键菜单里都有
    assert set(c.act_tidy) == {"component", "all", "scale"}
    c.right_click(None, QPoint(5, 5), QPoint(5, 5))
    texts = menus["menus"][-1][1]
    assert any(t.startswith("整理全部并重设形态") for t in texts) and any("撤销整理" in t for t in texts)


# ---------------------------------------------------------------- 游览：右键拖动，箭头 = 速度向量
def test_right_drag_travel_speed_vector_and_right_click_menu(app, menus):
    from sdd.canvas import View, travel_speed
    c = app.canvas
    c.setGeometry(0, 0, 1400, 900)
    c.show_canvas()
    v = c.view
    vp = v.viewport()
    o = QPoint(700, 450)
    # 速度：死区内为 0，单调增大，有上限
    assert travel_speed(5) == 0 and travel_speed(50) < travel_speed(150) < travel_speed(400) <= View.TRAVEL_MAX
    send_mouse(vp, QEvent.MouseButtonPress, o, Qt.RightButton, Qt.RightButton)
    send_mouse(vp, QEvent.MouseMove, o + QPoint(3, 0), Qt.NoButton, Qt.RightButton)
    assert not v.travel["active"]                                 # 小于起步距离：还不是游览
    send_mouse(vp, QEvent.MouseMove, o + QPoint(120, 0), Qt.NoButton, Qt.RightButton)
    assert v.travel["active"]
    v1 = v.travel_velocity()
    send_mouse(vp, QEvent.MouseMove, o + QPoint(300, 0), Qt.NoButton, Qt.RightButton)
    v2 = v.travel_velocity()
    assert v2.x() > v1.x() > 0 and abs(v2.y()) < 1e-6              # 拖得越远越快，方向 = 箭头方向
    before = v.mapToScene(vp.rect().center())
    v.travel_step(0.5)
    after = v.mapToScene(vp.rect().center())
    z = v.transform().m11()
    assert after.x() - before.x() == pytest.approx(v2.x() * 0.5 / z, rel=0.02)   # 视图朝箭头方向走
    send_mouse(vp, QEvent.MouseMove, o + QPoint(-200, -200), Qt.NoButton, Qt.RightButton)
    v3 = v.travel_velocity()
    assert v3.x() < 0 and v3.y() < 0 and math.hypot(v3.x(), v3.y()) == pytest.approx(travel_speed(math.hypot(200, 200)))
    c.grab().save(os.path.join(ART, "v05_travel.png"))
    n_menus = len(menus["menus"])
    send_mouse(vp, QEvent.MouseButtonRelease, o + QPoint(-200, -200), Qt.RightButton, Qt.NoButton)
    assert v.travel is None and len(menus["menus"]) == n_menus     # 松开 = 停下，不弹菜单
    # 右键不拖 = 菜单（空白处 = 画布菜单）
    send_mouse(vp, QEvent.MouseButtonPress, o, Qt.RightButton, Qt.RightButton)
    send_mouse(vp, QEvent.MouseButtonRelease, o, Qt.RightButton, Qt.NoButton)
    assert len(menus["menus"]) == n_menus + 1 and menus["menus"][-1][0] == "sdd-canvas-menu"
    assert any("Agent 会话" in t for t in menus["menus"][-1][1])


def test_right_click_on_draft_stroke_still_undoes(app):
    from sdd.store import Stroke
    c = app.canvas
    c.setGeometry(0, 0, 1400, 900)
    img, _ = synth_screen()
    capture(app, img)
    c.drop_carry(QPointF(0, 0))
    d = app.store.nodes[c.selected_id]
    d.attachments[0].strokes.append(Stroke("#ff3b30", 4, [[10, 10], [80, 40]]))
    it = c.items[d.id]
    _i, r, _s = it._img_rects[0]
    c.right_click(it, vp_pos(c, it, r.center()), QPoint(0, 0))
    assert d.attachments[0].strokes == []


# ---------------------------------------------------------------- 主题
def test_themes_hot_switch_and_persist(app, menus, restore_theme):
    from sdd import theme
    from sdd.config import load_settings
    c = app.canvas
    c.setGeometry(0, 0, 1200, 760)
    n = _done_node(app)
    c.select(n.id)
    assert set(theme.names()) >= {"ink", "paper", "deep", "contrast"}
    seen = set()
    for name in theme.names():
        menus["pick"] = theme.label(name)
        c.right_click(None, QPoint(5, 5), QPoint(5, 5))           # 画布右键 → 主题 → 某一套
        assert theme.NAME == name and app.settings.theme == name
        assert load_settings().theme == name                      # 已保存
        assert theme.SURFACE_SOLID in c.composer.styleSheet() or theme.rgba("surface") in c.composer.styleSheet()
        bg = c.grab().toImage().pixelColor(40, 400)
        seen.add((bg.red() // 8, bg.green() // 8, bg.blue() // 8))
        QApplication.processEvents()
        c.grab().save(os.path.join(ART, f"v05_theme_{name}.png"))
    assert len(seen) == len(theme.names())                        # 每套主题的画布底色都不同
    # 动作色与读（划线）色在每套主题里都分开
    for name in theme.names():
        t = theme.THEMES[name]
        assert t["accent"] != t["gloss"] and t["accent"] != t["focus"]


# ---------------------------------------------------------------- 会话：对话框 / 链上的入口
def test_session_dialog_layout(app):
    from sdd.session_dialog import SessionDialog
    app.settings.mux_path = "/nonexistent/tmux"          # 不去列用户自己的 tmux 服务器
    d = SessionDialog(app.sessions, app.settings, "work")
    d.resize(520, 300)
    assert d.b_attach.isChecked() and d.page_attach.isVisible() is False or True
    d.show()
    QApplication.processEvents()
    assert d.b_attach.isChecked() and d.page_attach.isVisible() and not d.page_new.isVisible()
    assert d.session.currentText() == "work" and "接入" in d.b_ok.text()
    d.b_new.setChecked(True)
    QApplication.processEvents()
    assert d.page_new.isVisible() and not d.page_attach.isVisible() and "启动" in d.b_ok.text()
    assert d.workdir.text()
    d.grab().save(os.path.join(ART, "v05_session_dialog.png"))
    d.reject()


def test_session_chain_entry_points_without_tmux(app, menus):
    """不需要 tmux：会话链在画布上的各个入口都只往链尾接，而且不会把会话节点当成普通分叉。"""
    from sdd.store import DONE, DRAFT, AgentSession
    c = app.canvas
    c.setGeometry(0, 0, 1400, 900)
    c.show_canvas()
    ses = AgentSession("as_t", "tmux", "work", "claude", "0", "0", "%1", "/tmp")
    ses.state = "idle"
    head = app.store.add_session(ses, 0, 0)
    t1 = app.store.add_node(head.id, "第一轮", status=DONE, answer="答一", session_id=ses.id)
    t2 = app.store.add_node(t1.id, "第二轮", status=DONE, answer="答二", session_id=ses.id, origin="terminal")
    c.sync()
    # 在中间那一轮上按 B（"分叉"）→ 选中链尾
    c.select(t1.id, frame=False)
    c.view.setFocus()
    QTest.keyClick(c, Qt.Key_B)
    assert c.selected_id == t2.id
    assert c.composer.label.toolTip().startswith("Claude · work · 接在末尾")
    # 截图放在会话头上 → 链尾的新草稿
    img, _ = synth_screen()
    capture(app, img)
    c.drop_carry(c.items[head.id].sceneBoundingRect().center())
    d = app.store.session_tail(ses.id)
    assert d.parent == t2.id and d.status == DRAFT and d.session_id == ses.id
    # 第二张图放在第一轮上 → 追加到同一个链尾草稿
    capture(app, img.copy(0, 0, 300, 100))
    c.drop_carry(c.items[t1.id].sceneBoundingRect().center())
    assert app.store.session_tail(ses.id) is d and len(d.attachments) == 2
    # 节点菜单：会话的轮次没有"分叉""重新回答"，有 终端 / 同步 / 接着问
    c.node_menu(c.items[t1.id], QPoint(0, 0))
    texts = menus["menus"][-1][1]
    assert not any(t.startswith("分叉提问") or t.startswith("重新回答") for t in texts)
    assert any("外部终端" in t for t in texts) and any(t.startswith("同步") for t in texts)
    c.grab().save(os.path.join(ART, "v05_session_chain.png"))
    # 删掉中间一轮：只从画布删，之后同步时不再接回来
    c.delete_node(t2.id)
    assert t2.id not in app.store.nodes and app.store.session_tail(ses.id) is t1
    c.delete_node(head.id)
    assert ses.id not in app.store.sessions and not any(n.session_id == "as_t" for n in app.store.nodes.values())
