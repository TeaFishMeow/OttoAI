"""一键整理（0.6.0 换行排版）：主干换行、旁支挂在分叉点下面、连通块按书架排。纯逻辑，不需要 Qt。

检查的是性质而不是逐位结果：不重叠、确定性、全程迭代（深链不 RecursionError）、行不超过换行宽度、
阅读顺序（主干上的下一轮在同一行的右边，或者在下面的行里）、旁支在分叉点下方缩进、父子关系与形态不变。"""
import random
import sys

import pytest

from sdd import layout
from sdd.store import DONE, AgentSession, Node, Store

DEPTH = 1250
W = 2400.0


# ---------------------------------------------------------------- 工具
def sizer(store, active=None):
    """接近画布的尺寸规则：手动形态/手动尺寸优先，否则按结构自动决定（圆点 / 提示词条 / 卡片 / 展开）。"""
    def size(nid):
        n = store.nodes[nid]
        m = layout.resolve_mode(store, n, active)
        if m == "dot":
            return (24.0, 24.0)
        if m == "prompt":
            return (min(300.0, 72.0 + len(n.prompt) * 6), 24.0)
        if m == "card":
            return (min(n.w, 280.0), 96.0 + (len(n.prompt) % 5) * 7.5)
        return (n.w, n.h)
    return size


def add(store, nid, parent, created, **kw):
    n = Node(nid, parent, prompt=kw.pop("prompt", nid), status=kw.pop("status", DONE), created=created, **kw)
    store.nodes[nid] = n
    return n


def chain(store, prefix, length, t0, parent=None, session_id=""):
    ids, p = [], parent
    for i in range(length):
        nid = f"{prefix}{i:05d}"
        add(store, nid, p, t0 + i * 0.001, session_id=session_id, x=13.0 * (i % 7), y=-5.0 * (i % 3))
        ids.append(nid)
        p = nid
    return ids


def random_forest(store, seed, n=60):
    rnd = random.Random(seed)
    ids = []
    for i in range(n):
        parent = None if not ids or rnd.random() < 0.12 else rnd.choice(ids)
        nid = f"r{seed}_{i:03d}"
        node = add(store, nid, parent, 1000.0 + rnd.choice([i, i, i - 1]),   # 偶有相同 created：考验稳定排序
                   x=rnd.uniform(-500, 2000), y=rnd.uniform(-500, 3000), prompt="p" * rnd.randrange(9))
        if rnd.random() < 0.2:
            node.mode = rnd.choice(["dot", "prompt", "card", "open"])       # 手动形态
        if rnd.random() < 0.2:
            node.w, node.h = rnd.uniform(200, 700), rnd.uniform(150, 600)      # 手动尺寸
        ids.append(nid)
    return ids


def rect(pos, size, k):
    return (pos[k][0], pos[k][1], pos[k][0] + size(k)[0], pos[k][1] + size(k)[1])


def assert_invariants(store, pos, size, ids=None):
    ids = set(store.nodes) if ids is None else set(ids)
    assert set(pos) == ids
    assert layout.overlaps(store, size, pos) == []
    for k in ids:
        n = store.nodes[k]
        if n.parent in pos:
            p, c = rect(pos, size, n.parent), rect(pos, size, k)
            right = abs(c[1] - p[1]) < 1e-6 and c[0] >= p[2]           # 同一行、在右边（主干）
            below = c[1] >= p[1] + 1                                   # 在下面（换行或挂件）
            assert right or below, (n.parent, k, p, c)


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path))


@pytest.fixture
def low_recursion():
    """把递归上限压低，确保实现真的是迭代的。"""
    old = sys.getrecursionlimit()
    sys.setrecursionlimit(500)
    yield
    sys.setrecursionlimit(old)


# ---------------------------------------------------------------- 长链换行
def test_long_chain_wraps_into_rows(store, low_recursion):
    ids = chain(store, "c", DEPTH, 1.0)
    size = sizer(store, active=ids[-1])
    pos = layout.tidy_all(store, size, W)
    assert_invariants(store, pos, size)
    x0 = min(p[0] for p in pos.values())
    rows = {}
    for k in ids:
        rows.setdefault(pos[k][1], []).append(k)
    assert len(rows) > 5                                               # 不再是几万像素宽的一行
    for r in rows.values():
        assert rect(pos, size, r[-1])[2] - x0 <= W + 1e-6 or len(r) == 1
    # 阅读顺序：同一行从左到右；换行后从块的左边重新开始，在上一行下面
    for a, b in zip(ids, ids[1:]):
        if pos[b][1] == pos[a][1]:
            assert pos[b][0] > pos[a][0]
        else:
            assert pos[b][1] > pos[a][1] and pos[b][0] == x0
    assert pos == layout.tidy_all(store, size, W)                      # 确定性


def test_narrower_width_gives_more_rows(store):
    ids = chain(store, "c", 300, 1.0)
    size = sizer(store, active=ids[-1])
    rows = [len({p[1] for p in layout.tidy_all(store, size, w).values()}) for w in (1400.0, 2400.0, 4000.0)]
    assert rows[0] > rows[1] > rows[2]


def test_component_from_tail_avoids_other_blocks(store, low_recursion):
    ids = chain(store, "c", DEPTH, 1.0)
    add(store, "other", None, 0.5, x=0.0, y=0.0, w=300.0, h=200.0)      # 挡在锚点上的另一个连通块
    size = sizer(store)
    before = (store.nodes["other"].x, store.nodes["other"].y)
    pos = layout.tidy_component(store, ids[-1], size, W)
    assert set(pos) == set(ids)                                      # 其他块不在结果里 = 不动
    assert (store.nodes["other"].x, store.nodes["other"].y) == before
    assert layout.overlaps(store, size, {**pos, "other": before}) == []
    assert pos[ids[0]][1] > before[1]                                 # 整体让到下方
    assert layout.component_of(store, ids[DEPTH // 2])[0] == ids[0]


# ---------------------------------------------------------------- 旁支挂在分叉点下面
def test_side_branches_hang_below_their_branch_point(store):
    trunk = chain(store, "t", 40, 1.0)
    for k in range(3):
        add(store, f"leaf{k}", trunk[10], 50.0 + k)                     # 一次性分叉那样的叶子
    side = chain(store, "s", 12, 60.0, parent=trunk[20])               # 一条长旁支
    size = sizer(store, active=trunk[-1])
    pos = layout.tidy_all(store, size, W)
    assert_invariants(store, pos, size)
    p = rect(pos, size, trunk[10])
    for k in range(3):
        c = rect(pos, size, f"leaf{k}")
        assert c[1] >= p[3] and abs(c[0] - (p[0] + layout.INDENT)) < 1e-6
    ys = [pos[f"leaf{k}"][1] for k in range(3)]
    assert ys == sorted(ys) and len(set(ys)) == 3                     # 同一个分叉点下的挂件按时间往下排
    assert pos[side[0]][1] > pos[trunk[20]][1]
    assert pos[trunk[11]][1] == pos[trunk[10]][1]                      # 主干不受挂件影响，继续在同一行


def test_main_child_is_the_biggest_subtree(store):
    add(store, "root", None, 0.0)
    add(store, "small", "root", 1.0)                                   # 先问的、只有一轮
    chain(store, "big", 8, 2.0, parent="root")                         # 后问的、很长
    size = sizer(store, active="big00007")
    pos = layout.tidy_all(store, size, W)
    assert pos["big00000"][1] == pos["root"][1]                       # 大的接在同一行
    assert pos["small"][1] > pos["root"][1]                           # 小的挂在下面


def test_real_agent_session_chain(store, low_recursion):
    """真实形状的 Agent 会话链（会话头 + 1249 轮，带两个一次性分叉），外加普通对话树。"""
    ses = AgentSession("ses_1", "tmux", "work", provider="claude", window="0", pane="0")
    head = store.add_session(ses)
    p = head
    turns = []
    for i in range(DEPTH - 1):
        p = store.add_node(p.id, f"turn {i}", status=DONE, answer="ok", session_id=ses.id)
        turns.append(p)
    f1 = store.add_node(turns[100].id, "分叉一问", status=DONE, origin="fork")
    store.add_node(turns[100].id, "再分叉一问", status=DONE, origin="fork")
    assert store.session_tail(ses.id) is turns[-1]                    # 分叉的叶子不算链尾
    a = store.add_node(None, "普通问题", status=DONE)
    b = store.add_node(a.id, "分叉1", status=DONE)
    store.add_node(a.id, "分叉2", status=DONE)
    store.add_node(b.id, "追问", status=DONE)
    size = sizer(store, active=p.id)
    pos = layout.tidy_all(store, size, W)
    assert_invariants(store, pos, size)
    assert pos[head.id][1] <= pos[a.id][1]                            # 先建的块在前（上方或同一层的左边）
    assert pos[f1.id][1] > pos[turns[100].id][1]
    pos2 = layout.tidy_component(store, p.id, size, W)
    assert len(pos2) == DEPTH + 2


def test_deep_session_removal_and_order(store, low_recursion):
    ses = AgentSession("s", "psmux", "history")
    head = store.add_session(ses)
    main = chain(store, "t", DEPTH, 1.0, parent=head.id, session_id=ses.id)
    add(store, "older", head.id, 0.5, origin="fork")
    add(store, "peer", head.id, 1.0, origin="fork")
    add(store, "survivor", None, 1.0)
    assert store.child_index()[head.id] == ["older", main[0], "peer"]
    assert store.session_tail(ses.id).id == main[-1]
    removed = []
    store.subscribe(lambda kind, obj: removed.append(obj) if kind == "delete" else None)
    store.remove_session(ses.id)
    assert removed == ["older", *reversed(main), "peer", head.id]
    assert list(store.nodes) == ["survivor"]


def test_deep_mixed_tree(store, low_recursion):
    """深主干 + 中途分叉出的长子链 + 叶子扇出 + 多个连通块。"""
    trunk = chain(store, "t", 900, 1.0)
    for j, at in enumerate((10, 300, 450, 899)):
        chain(store, f"b{j}_", 300, 2.0 + j, parent=trunk[at])
    for k in range(5):
        add(store, f"fan{k}", trunk[600], 10.0 + k)
    chain(store, "z", 400, 0.1)
    add(store, "orphan", "deleted-parent", 0.2)                       # 父节点已删：自成一块
    store.nodes["t00450"].mode = "open"
    store.nodes["b1_00007"].w, store.nodes["b1_00007"].h = 640.0, 500.0
    size = sizer(store, active="b2_00100")
    pos = layout.tidy_all(store, size, W)
    assert_invariants(store, pos, size)
    assert [r.id for r in layout.roots_of(store)] == ["z00000", "orphan", "t00000"]
    assert pos["z00000"][1] < pos["t00000"][1]
    assert pos == layout.tidy_all(store, size, W)


@pytest.mark.parametrize("seed", range(40))
def test_random_forests(store, seed):
    ids = random_forest(store, seed)
    rnd = random.Random(seed + 1)
    size = sizer(store, active=rnd.choice(ids))
    pos = layout.tidy_all(store, size, W)
    assert_invariants(store, pos, size)
    assert pos == layout.tidy_all(store, size, W)
    for nid in rnd.sample(ids, 5):
        comp = layout.component_of(store, nid)
        pc = layout.tidy_component(store, nid, size, W)
        assert set(pc) == set(comp)
        assert layout.overlaps(store, size, pc) == []


@pytest.mark.parametrize("seed", range(10))
def test_tidy_selection(store, seed):
    ids = random_forest(store, seed)
    rnd = random.Random(seed + 7)
    sel = rnd.sample(ids, 20)
    size = sizer(store)
    pos = layout.tidy_subset(store, sel, size, W)
    assert set(pos) == set(sel)
    assert layout.overlaps(store, size, pos) == []
    rest = {n.id: (n.x, n.y) for n in store.nodes.values() if n.id not in pos}
    merged = {**rest, **pos}
    hits = [(a, b) for a, b in layout.overlaps(store, size, merged) if (a in pos) != (b in pos)]
    assert hits == []                                                  # 不压到没选中的节点


def test_forms_untouched_by_tidy_and_reset_still_works(store):
    ids = random_forest(store, 7)
    store.nodes[ids[3]].mode = "open"
    snap = {n.id: (n.mode, n.w, n.h, n.parent) for n in store.nodes.values()}
    size = sizer(store)
    layout.tidy_all(store, size, W)
    layout.tidy_component(store, ids[3], size, W)
    layout.tidy_subset(store, ids[:10], size, W)
    assert snap == {n.id: (n.mode, n.w, n.h, n.parent) for n in store.nodes.values()}
    assert layout.reset_forms(store) >= 1
    assert all(n.mode == "auto" for n in store.nodes.values())


def test_parent_cycle_does_not_hang(store):
    """损坏数据（父指针成环）不应死循环：环不可从任何根到达，tidy_all 跳过它；从环内整理也能结束。"""
    add(store, "ok", None, 0.0)
    add(store, "c1", "c2", 1.0)
    add(store, "c2", "c1", 2.0)
    size = sizer(store)
    assert set(layout.tidy_all(store, size)) == {"ok"}
    assert set(layout.tidy_component(store, "c1", size)) == {"c1", "c2"}


def test_fork_leaf_rules(store):
    ses = AgentSession("s", "tmux", "w", provider="claude")
    head = store.add_session(ses)
    t1 = store.add_node(head.id, "一", status=DONE, session_id="s")
    f = store.add_node(t1.id, "分叉", status=DONE, origin="fork")
    t2 = store.add_node(t1.id, "二", status=DONE, session_id="s")    # 有分叉叶子也能接下一轮
    assert [n.id for n in store.session_chain("s")] == [head.id, t1.id, t2.id]
    from sdd.store import ChainError
    with pytest.raises(ChainError):
        store.add_node(f.id, "追问分叉", status=DONE)
    plain = store.add_node(None, "普通")
    with pytest.raises(ChainError):
        store.add_node(plain.id, "x", origin="fork")                 # 普通节点下面不能挂分叉
    root = store.add_node(None, "从本机记录顺便问", origin="fork")    # 0.6.1：没有画布会话时可以是根
    with pytest.raises(ChainError):
        store.add_node(root.id, "追问", status=DONE)
    rows = store.insert_after("s", t1.id, [("插入", "答")])
    assert store.nodes[f.id].parent == t1.id                          # 分叉叶子留在原来那一轮下面
    assert [n.prompt for n in store.session_chain("s")] == [head.prompt, "一", "插入", "二"] and rows



# ---------------------------------------------------------------- 点开时让位置（0.6.6）
def _room(store, home, active, pinned_at=None):
    size = sizer(store, active)
    movers = [k for k in store.nodes if layout.resolve_mode(store, store.nodes[k], active) != layout.rest_mode(store, store.nodes[k])]
    pinned = {}
    if active is not None:
        if active in movers:
            movers.remove(active)
        movers.insert(0, active)
        pinned[active] = pinned_at or home[active]
    moved = layout.make_room(home, size, movers, pinned, attached=layout.hangers(store, home))
    return {**home, **moved}, size, moved


@pytest.mark.parametrize("seed", range(150))
def test_make_room_random_clicks(store, seed):
    """整理好（静止形态下没有重叠）→ 随机点开节点：不重叠、被点的节点不动、缩回去后全部回原位。"""
    ids = random_forest(store, seed)
    rest = sizer(store, None)
    home = layout.tidy_all(store, rest, W)
    assert layout.overlaps(store, rest, home) == []
    rnd = random.Random(seed + 3)
    prev = None
    for active in rnd.sample(ids, 8):
        pin = prev.get(active) if prev else None                            # 上一次被挤开的位置上点它
        pos, size, moved = _room(store, home, active, pin)
        assert layout.overlaps(store, size, pos) == [], (seed, active)
        assert pos[active] == (pin or home[active])
        far = max(abs(pos[k][0] - home[k][0]) + abs(pos[k][1] - home[k][1]) for k in pos)
        assert far < 3000, (seed, active, far)                              # 只是让开，不会被推飞
        prev = pos
    pos, size, moved = _room(store, home, None)
    assert moved == {}                                                      # 没有激活的节点：全部在原位
