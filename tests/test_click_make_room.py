"""Windows 0.6.4 回执：28 个合成节点（长链 + 分叉），先用画布自己的整理，没有重叠；点击链中间一个自动缩成圆点的节点，
它 dot → open、另一个节点 dot → card，之后出现 13 对重叠（9 对涉及被点的节点）。
点开一个节点时周围应该让出位置；点到别处、它缩回去以后，被挤开的节点回到原处。"""
import os
import sys

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app, wait_until  # noqa: F401,E402
from test_ui_v06 import show  # noqa: E402


def build(app):
    """一条 20 轮的长链，链上第 5、11 轮各分出一条 3 轮的旁支；另一棵 2 个节点的小树。共 28 个。"""
    from sdd.store import DONE
    st = app.store
    chain, prev = [], None
    for i in range(20):
        n = st.add_node(prev, f"第 {i} 问：" + "一些问题文字" * 3, (), DONE, 0, 0, answer="回答" * 40)
        chain.append(n)
        prev = n.id
    branches = []
    for at in (5, 11):
        p = chain[at].id
        for j in range(3):
            n = st.add_node(p, f"旁支 {at}-{j}", (), DONE, 0, 0, answer="旁支回答" * 20)
            branches.append(n)
            p = n.id
    r = st.add_node(None, "另一棵树", (), DONE, 0, 0, answer="答")
    st.add_node(r.id, "另一棵树的第二问", (), DONE, 0, 0, answer="答")
    assert len(st.nodes) == 28
    return chain, branches


def overlaps(c):
    from sdd import layout
    c.finish_moves()
    return layout.overlaps(c.store, c._size_of)


def click(c, nid):
    it = c.items[nid]
    v = c.view
    p = v.mapFromScene(it.mapToScene(it.boundingRect().center()))
    QTest.mouseClick(v.viewport(), Qt.LeftButton, Qt.NoModifier, p)
    c.finish_moves()


@pytest.fixture
def canvas(app):
    c = show(app)
    chain, branches = build(app)
    c.sync()
    c.select(None)
    c.tidy("all")
    c.finish_moves()
    c.view.resetTransform()
    return c, chain, branches


def test_click_dot_in_chain_makes_room(app, canvas):
    c, chain, _ = canvas
    assert overlaps(c) == []
    mid = chain[8]
    assert c.items[mid.id].mode == "dot"
    c._frame_selected(mid.id, center=True)
    QTest.qWait(30)
    home = {k: (n.x, n.y) for k, n in c.store.nodes.items()}
    p0 = c.items[mid.id].pos()
    click(c, mid.id)
    assert c.selected_id == mid.id and c.items[mid.id].mode == "open"
    assert c.items[chain[7].id].mode == "dot"                 # 父节点不跟着变大
    assert overlaps(c) == [], overlaps(c)
    assert c.items[mid.id].pos() == p0                        # 被点的节点不动：双击的第二下还落在它身上
    # 点另一个节点：上一个缩回去，被挤开的节点回到原处，只给新展开的让位置
    other = chain[15]
    c._frame_selected(other.id, center=True)
    QTest.qWait(30)
    click(c, other.id)
    assert c.items[other.id].mode == "open" and overlaps(c) == []
    # 没有激活的节点（全部回到静止形态）：全部回到整理后的位置
    c.select(None)
    c.active_id = None
    c.refresh_modes()
    c.finish_moves()
    assert not any("home" in n.meta for n in c.store.nodes.values())
    assert {k: (n.x, n.y) for k, n in c.store.nodes.items()} == home
    assert overlaps(c) == []


def test_click_grows_only_the_clicked_node(app, canvas):
    """回执：8 次连续点击里 6 次有一个没点的相邻节点同时变大；50 个节点的画布点三处，两处同样。
    用户原话：「点一个缩略的东西，它展开就把周围的东西也展开了，变成一坨」。"""
    c, chain, branches = canvas
    rest = {k: (c.items[k].mode, c._size_of(k)) for k in c.store.nodes}
    for n in chain[1:-1] + branches:
        c._frame_selected(n.id, center=True)
        QTest.qWait(10)
        click(c, n.id)
        assert c.selected_id == n.id
        grown = [k for k in c.store.nodes
                 if k != n.id and (c.items[k].mode, c._size_of(k)) != rest[k]]
        assert grown == [], (n.prompt, [(c.store.nodes[k].prompt, rest[k], c.items[k].mode) for k in grown])
        assert overlaps(c) == []


def test_every_click_in_tidy_canvas_leaves_no_overlap(app, canvas):
    c, chain, branches = canvas
    for n in chain[1:-1:3] + branches:
        c.select(n.id, frame=False)
        bad = overlaps(c)
        info = [(k, c.items[k].mode, c.store.nodes[k].x, c.store.nodes[k].y, c._size_of(k), c.store.nodes[k].meta.get("home"))
                for p in bad for k in p]
        assert bad == [], (n.prompt, info)
