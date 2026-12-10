"""节点重要性 -> 显示形态。纯函数，可单测。

原则：默认不需要用户管理节点大小。结构本身已经说明了重要性：
- 分叉点（>=2 个孩子）：重要，显示卡片
- 叶子：是对话的"当前末端"，显示卡片
- 根：入口，显示卡片
- 一条直链中间的节点：只是路过，缩成小圆点
- 当前激活/正在生成/草稿：完全展开
- 激活节点的父节点：不跟着变（以前会变成卡片，点一个周围也跟着变大）
用户一旦手动改了某个节点的形态，就以用户为准（mode != auto）。
"""
from __future__ import annotations

from typing import Optional

from .store import DONE, DRAFT, ERROR, PENDING, STREAMING, Node, Store
from .i18n import tr


def resolve_mode(store: Store, node: Node, active_id: Optional[str]) -> str:
    if node.mode != "auto":
        if node.id == active_id and is_locked(node) and node.mode != "open":
            return "open"       # 锁定了形态的节点：点它照样临时展开，点别处回到锁定的形态
        return node.mode
    if node.status == DRAFT and node.meta.get("queue"):
        return "card"           # 排队的消息：一张小卡片，不占一大块
    if node.status in (DRAFT, PENDING, STREAMING):
        return "open"
    if node.id == active_id:
        return "open"
    kids = store.children(node.id)
    if node.parent is None or len(kids) != 1:
        return "card"
    # 激活节点的父节点不再跟着变成卡片：用户反馈「点一个，周围的也展开了，变成一坨」——只有被点的那个变大
    return "dot"


def next_manual_mode(current_resolved: str) -> str:
    """双击：在 卡片 <-> 展开 之间切换；圆点、提示词条双击 -> 卡片。"""
    return {"dot": "card", "prompt": "card", "card": "open", "open": "card"}[current_resolved]


def visible_terms(terms, threshold: float):
    """困惑阈值：只显示 confusion >= threshold 的术语。阈值越低，划线越多。"""
    return [t for t in terms if t.confusion >= threshold]


# ===================================================================================== 一键整理（0.6.0：换行排版）
# 只改节点的位置（"尺度"操作另外重设形态/尺寸），**从不改父子关系**。全部是纯函数、确定性、全程迭代（任意深度不递归）。
#
# 旧版把树从左往右一列一列排：一条几百轮的会话链会排成几万像素宽的一行。新版像排版文字一样：
#
# 1. 主干与旁支。每个节点的孩子里挑一个"主干"（子树最大的那个；一样大取最早的），其余是"旁支"。
#    一条会话链的主干就是整条链；一次性分叉的叶子、普通对话里的其他分叉都是旁支。
#    从一个节点沿主干走到底是一段"行文"，这一段排成一个块（block）。
# 2. 行文换行。块里的节点从左到右排，超过块宽（wrap 宽度，默认 2400；画布用当前视口的宽度）就换到下一行，
#    下一行从块的左边重新开始——和读文字一样，时间顺序是"从左到右、从上到下"。圆点、提示词条这种小节点挨得更紧。
# 3. 旁支挂在分叉点下面。每个旁支自己是一个块（递归地按同样规则排好），挂在分叉点正下方、向右缩进一格（大纲式）。
#    同一行里所有挂件按"天际线"往下找第一个放得下的位置：不压到行里的节点，也不压到别的挂件。
#    下一行从这一行的节点和挂件的最低处之下开始。块套块越深，可用的宽度越窄（每层少一个缩进，至少 WMIN）。
# 4. 连通块之间按"书架"排：按根的创建时间，从左往右放，放不下就开新的一层。
#
# 连线（canvas.edge_path）跟着这套结构走：同一行 = 水平线；挂件 = 从分叉点往下再往右的折线；
# 换行 = 从行尾往下、沿行间空白回到下一行的开头。
WRAP_W = 2400.0     # 默认换行宽度（场景坐标）
WMIN = 720.0        # 块的最小宽度（嵌套很深时也至少这么宽）
GAP_X = 72          # 一行里相邻两个节点之间
GAP_SMALL = 28      # 其中有一个是小节点（圆点）时
SMALL_W = 60        # 宽度小于这个算小节点
GAP_Y = 24          # （保留给旧代码引用）兄弟之间的垂直间距
ROW_GAP = 56        # 行与行之间（换行连线从这里走）
HANG_GAP = 26       # 挂件与它上面的东西之间
INDENT = 44         # 挂件相对分叉点的缩进
COMP_GAP = 72       # 连通块之间
DEFAULT_W, DEFAULT_H = 440.0, 420.0


def roots_of(store: Store) -> list:
    """连通块的根：parent 为空或父节点已不存在的节点，按创建时间排序（决定整理后的先后顺序）。"""
    rs = [n for n in store.nodes.values() if not n.parent or n.parent not in store.nodes]
    return sorted(rs, key=lambda n: (n.created, n.id))


def _child_index(store: Store) -> dict:
    """一次扫描建 {parent_id: [child_id, ...]}，顺序与 store.children 完全一致
    （按 created 稳定排序，平局保持 store.nodes 的插入顺序）。避免每条边都扫全部节点。"""
    kids: dict = {}
    for n in store.nodes.values():
        kids.setdefault(n.parent, []).append(n)
    return {p: [c.id for c in sorted(v, key=lambda n: n.created)] for p, v in kids.items()}


def component_of(store: Store, nid: str, kids: dict = None) -> list:
    """nid 所在连通块的全部节点 id（从根开始的先序）。"""
    cur = store.nodes.get(nid)
    seen = set()
    while cur is not None and cur.parent and cur.parent in store.nodes and cur.id not in seen:
        seen.add(cur.id)        # 防御：父指针成环时不死循环
        cur = store.nodes[cur.parent]
    return _preorder(store, cur.id, kids) if cur is not None else []


def _preorder(store: Store, rid: str, kids: dict = None) -> list:
    """迭代先序（孩子按创建时间）。深链不会触发递归上限。"""
    return _walk(rid, kids if kids is not None else _child_index(store))[0]


def _walk(rid: str, kids: dict) -> tuple:
    """迭代先序，同时记下"树上的孩子"（成环的数据里每个节点只访问一次）。返回 (先序, {节点: [树上的孩子]})。"""
    out, tk, stack, seen = [], {}, [(rid, None)], set()
    while stack:
        x, par = stack.pop()
        if x in seen:
            continue
        seen.add(x)
        out.append(x)
        if par is not None:
            tk.setdefault(par, []).append(x)
        stack.extend((c, x) for c in reversed(kids.get(x, ())))
    # 先序里孩子的出现顺序就是 kids 里的顺序（按创建时间）
    return out, tk


def _gap(wa: float, wb: float) -> float:
    return GAP_SMALL if min(wa, wb) < SMALL_W else GAP_X


def _hits_any(r, rects, m) -> list:
    return [o for o in rects if r[0] < o[2] + m and o[0] < r[2] + m and r[1] < o[3] + m and o[1] < r[3] + m]


def layout_tree(rid: str, kids: dict, size, width: float = WRAP_W) -> dict:
    """以 rid 为根的一棵树按"主干换行、旁支挂在下面"排好。返回 {nid: (x, y)}，根在 (0, 0)。"""
    order, tk = _walk(rid, kids)
    count = {}
    for x in reversed(order):                         # 子树大小（后序累加）
        count[x] = 1 + sum(count[c] for c in tk.get(x, ()))
    main = {}
    for x in order:
        ch = tk.get(x, ())
        if ch:
            best = ch[0]
            for c in ch[1:]:
                if count[c] > count[best]:             # 子树最大的做主干；一样大取最早的
                    best = c
            main[x] = best
    head_of, level = {rid: rid}, {rid: 0}
    heads = [rid]
    for x in order:
        for c in tk.get(x, ()):
            if c == main.get(x):
                head_of[c] = head_of[x]
            else:
                head_of[c] = c
                level[c] = level[head_of[x]] + 1
                heads.append(c)
    blocks = {}                                        # 块头 -> (宽, 高, {nid: (x, y)})
    hpos = {h: i for i, h in enumerate(order) if head_of[h] == h}
    for h in sorted(heads, key=lambda h: -hpos[h]):    # 先序倒过来：旁支的块总是先于挂它的块排好
        wb = max(WMIN, width - level[h] * INDENT)
        spine, x = [h], h
        while x in main:
            x = main[x]
            spine.append(x)
        rel, rows, row = {}, [], []
        cx, top = 0.0, 0.0

        def flush(row, top):
            obst = [(rel[n][0], rel[n][1], rel[n][0] + size(n)[0], rel[n][1] + size(n)[1]) for n in row]
            low = max(o[3] for o in obst)
            for n in row:
                for c in tk.get(n, ()):
                    if c == main.get(n):
                        continue
                    bw, bh, brel = blocks.pop(c)
                    bx = rel[n][0] + INDENT
                    by = rel[n][1] + size(n)[1] + HANG_GAP
                    while True:                         # 天际线：往下找第一个不压到别人的位置
                        hit = _hits_any((bx, by, bx + bw, by + bh), obst, HANG_GAP / 2)
                        if not hit:
                            break
                        by = max(o[3] for o in hit) + HANG_GAP
                    for k, (kx, ky) in brel.items():
                        rel[k] = (bx + kx, by + ky)
                    obst.append((bx, by, bx + bw, by + bh))
                    low = max(low, by + bh)
            return low + ROW_GAP

        for n in spine:
            w = size(n)[0]
            if row:
                g = _gap(size(row[-1])[0], w)
                if cx + g + w > wb:
                    top = flush(row, top)
                    row, cx = [], 0.0
                else:
                    cx += g
            rel[n] = (cx, top)
            row.append(n)
            cx += w
        flush(row, top)
        x1 = max(rel[k][0] + size(k)[0] for k in rel)
        y1 = max(rel[k][1] + size(k)[1] for k in rel)
        blocks[h] = (x1, y1, rel)
    return blocks[rid][2]


def _bbox(pos: dict, size) -> tuple:
    xs = [p[0] for p in pos.values()]
    ys = [p[1] for p in pos.values()]
    rs = [pos[k][0] + size(k)[0] for k in pos]
    bs = [pos[k][1] + size(k)[1] for k in pos]
    return min(xs), min(ys), max(rs), max(bs)


def _hit(a, b, m=0.0) -> bool:
    return a[0] < b[2] + m and b[0] < a[2] + m and a[1] < b[3] + m and b[1] < a[3] + m


def _shelves(blocks: list, x0: float, y0: float, width: float) -> dict:
    """[(相对位置, 宽, 高)] 按书架排：从左往右放，放不下开新的一层。"""
    pos, cx, top, shelf_h = {}, 0.0, 0.0, 0.0
    for rel, w, h in blocks:
        if cx > 0 and cx + w > width:
            top += shelf_h + COMP_GAP
            cx, shelf_h = 0.0, 0.0
        for k, (x, y) in rel.items():
            pos[k] = (x0 + cx + x, y0 + top + y)
        cx += w + COMP_GAP
        shelf_h = max(shelf_h, h)
    return pos


def _normalized(rel: dict, size) -> tuple:
    bx0, by0, bx1, by1 = _bbox(rel, size)
    return {k: (x - bx0, y - by0) for k, (x, y) in rel.items()}, bx1 - bx0, by1 - by0


def _push_clear(store: Store, pos: dict, size) -> dict:
    """新位置和没参与整理的节点重叠：整体向下让到重叠物的下方（只往下移，一定会结束）。"""
    others = [(n.x, n.y, n.x + size(n.id)[0], n.y + size(n.id)[1])
              for n in store.nodes.values() if n.id not in pos]
    for _ in range(len(others) + 1):
        box = _bbox(pos, size)
        hits = [o for o in others if _hit(box, o, COMP_GAP / 2)]
        if not hits:
            break
        dy = max(o[3] for o in hits) + COMP_GAP - box[1]
        pos = {k: (x, y + dy) for k, (x, y) in pos.items()}
    return pos


def tidy_component(store: Store, nid: str, size, width: float = WRAP_W) -> dict:
    """整理 nid 所在的连通块（以它的根的当前位置为锚点）。返回该块的新位置；其他节点不动。"""
    kids = _child_index(store)
    ids = component_of(store, nid, kids)
    if not ids:
        return {}
    root = store.nodes[ids[0]]
    rel = layout_tree(root.id, kids, size, width)
    return _push_clear(store, {k: (root.x + x, root.y + y) for k, (x, y) in rel.items()}, size)


def tidy_all(store: Store, size, width: float = WRAP_W) -> dict:
    """整理全部：每个连通块各自排好，再按根的创建时间在书架上从左往右、从上往下摆；锚点是现在所有节点的左上角。"""
    if not store.nodes:
        return {}
    x0 = min(n.x for n in store.nodes.values())
    y0 = min(n.y for n in store.nodes.values())
    kids = _child_index(store)
    blocks = [_normalized(layout_tree(r.id, kids, size, width), size) for r in roots_of(store)]
    return _shelves(blocks, x0, y0, width)


def tidy_subset(store: Store, ids, size, width: float = WRAP_W) -> dict:
    """整理选中的节点：只看它们之间的父子关系（选中的孩子才算孩子），锚点是选中节点的左上角；
    排好后和没选中的节点重叠就整体往下让。"""
    ids = [i for i in ids if i in store.nodes]
    if not ids:
        return {}
    sel = set(ids)
    full = _child_index(store)
    kids = {p: [c for c in cs if c in sel] for p, cs in full.items() if p in sel}
    roots = sorted((store.nodes[i] for i in ids if store.nodes[i].parent not in sel),
                   key=lambda n: (n.created, n.id))
    x0 = min(store.nodes[i].x for i in ids)
    y0 = min(store.nodes[i].y for i in ids)
    blocks = [_normalized(layout_tree(r.id, kids, size, width), size) for r in roots]
    return _push_clear(store, _shelves(blocks, x0, y0, width), size)


# ===================================================================================== 点开时让位置（0.6.6）
# 自动形态下点一个节点：它圆点 → 展开、父节点圆点 → 卡片，尺寸变大但位置不变，就压到周围的节点上（Windows 回执：13 对重叠）。
# 让位置只是"临时的"：每个节点记着自己的原位（home），每次形态变化都从原位重新算一遍——缩回去以后，被挤开的节点回到原处。
#   - 锚点（被点的节点）一动不动：双击的第二下还落在它身上。
#   - 变大的节点（形态不是它的静止形态）去推和它重叠的节点；被推的节点再去推别人（连锁）。
#   - 推的方向按原位定，定了就不变：同一行（顶边对齐）里在右边的往右、在左边的往左；下面的往下，上面的往上。
#     一行里的节点向同一方向一起让，一行还是一行。
ROW_TOL = 8.0       # 顶边相差不到这么多算同一行
ROOM_GAP = GAP_SMALL


def rest_mode(store: Store, node: Node) -> str:
    """没有任何节点被激活时它是什么形态（"静止形态"）。比它大 = 因为点击而临时变大。"""
    return resolve_mode(store, node, None)


def _beyond(p, s, r, d, gap):
    """把尺寸为 s、位置在 p 的节点沿方向 d 挪到矩形 r 外面。"""
    x, y = p
    if d == "right":
        x = r[2] + gap
    elif d == "left":
        x = r[0] - gap - s[0]
    elif d == "down":
        y = r[3] + gap
    else:
        y = r[1] - gap - s[1]
    return x, y


def hangers(store: Store, home: dict) -> dict:
    """{节点: 挂在它下面的旁支里的全部节点}。旁支 = 原位在它正下方、向右缩进的孩子（整理时挂件的样子）及其子树。
    它被挤开时，挂件跟着一起走，不会留在原地、连线拐回去。"""
    kids = _child_index(store)
    out = {}
    for nid, cs in kids.items():
        if nid is None or nid not in home:
            continue
        hx, hy = home[nid]
        hs = [c for c in cs if c in home and home[c][1] > hy + ROW_TOL and hx < home[c][0] <= hx + 2 * INDENT]
        if hs:
            out[nid] = [k for c in hs for k in _walk(c, kids)[0]]
    return out


def make_room(home: dict, size, movers: list, pinned: dict = None, gap: float = ROOM_GAP, attached: dict = None) -> dict:
    """home：{节点: 原位 (x, y)}；size(节点) 是**现在**的尺寸；movers：变大了的节点（先处理的在前）；
    pinned：{节点: 位置} 钉住不动的（被点的那个）；attached：{节点: 跟着它一起挪的节点}（hangers）。
    返回 {节点: 新位置}，只包含位置变了的节点。
    先就近往四个方向让（_push_room，挪动最少、一行还是一行）；它偶尔会留下重叠或把节点推得很远（复杂的手动布局里互相推），
    这时改用只往下让的扫描（_sweep_room：一定没有新的重叠，也一定不会推飞）。"""
    pinned = dict(pinned or {})
    grown = set(movers) | set(pinned)
    reach = 1000.0 + 3 * sum(size(k)[0] + size(k)[1] for k in grown if k in home)
    pos = _push_room(home, size, movers, pinned, gap, attached, reach)
    if pos is not None and not _new_overlaps(home, {**home, **pos}, size, set(pos) | grown, grown, gap):
        return pos
    return _sweep_room(home, size, grown, pinned, gap)


def _pairs(rects: dict, keys, gap) -> set:
    """keys 里每个矩形和 rects 里其他矩形的重叠对（网格加速）。gap = 0：真的压在一起才算。"""
    cell, grid = 512.0, {}
    for k, r in rects.items():
        for gx in range(int(r[0] // cell), int(r[2] // cell) + 1):
            for gy in range(int(r[1] // cell), int(r[3] // cell) + 1):
                grid.setdefault((gx, gy), []).append(k)
    out = set()
    for k in keys:
        r = rects[k]
        for gx in range(int(r[0] // cell), int(r[2] // cell) + 1):
            for gy in range(int(r[1] // cell), int(r[3] // cell) + 1):
                for o in grid.get((gx, gy), ()):
                    if o != k and _hit(r, rects[o], gap):
                        out.add((min(k, o), max(k, o)))
    return out


def _rects(pos, size):
    return {k: (p[0], p[1], p[0] + size(k)[0], p[1] + size(k)[1]) for k, p in pos.items()}


def _old_pairs(home, size, grown, gap) -> set:
    """原位上本来就重叠的节点对（用户自己摆成那样的），不算在内。变大的节点不算：它们的重叠正是要让开的。"""
    keep = {k: p for k, p in home.items() if k not in grown}
    return _pairs(_rects(keep, size), list(keep), 0.0)          # 真的压在一起才算（不含留白）


def _new_overlaps(home, pos, size, touched, grown, gap) -> set:
    """pos 里涉及 touched 的、真的压在一起的节点对，去掉原位上本来就重叠的。"""
    keys = [k for k in touched if k in pos]
    now = _pairs(_rects(pos, size), keys, 0.0)
    return now - _old_pairs(home, size, grown, gap) if now else now


def _sweep_room(home, size, grown, pinned, gap) -> dict:
    """保底：钉住的不动，其余按原位从上到下、从左到右逐个放；压到已经放好的节点就往下挪到它下面。只往下，一定结束。"""
    pos = dict(home)
    pos.update(pinned)
    rects = _rects(pos, size)
    before = _old_pairs(home, size, grown, gap)
    cell, grid = 512.0, {}

    def cells(r):
        for gx in range(int((r[0] - gap) // cell), int((r[2] + gap) // cell) + 1):
            for gy in range(int((r[1] - gap) // cell), int((r[3] + gap) // cell) + 1):
                yield gx, gy

    def put(k):
        for c in cells(rects[k]):
            grid.setdefault(c, []).append(k)

    for k in pinned:
        put(k)
    for k in sorted((k for k in home if k not in pinned), key=lambda k: (home[k][1], home[k][0], k)):
        x, y = home[k]
        w, h = size(k)
        while True:
            r = (x, y, x + w, y + h)
            hits = {o for c in cells(r) for o in grid.get(c, ())
                    if _hit(r, rects[o]) and (min(k, o), max(k, o)) not in before}
            if not hits:
                break
            y = max(rects[o][3] for o in hits) + gap
        pos[k] = (x, y)
        rects[k] = (x, y, x + w, y + h)
        put(k)
    return {k: p for k, p in pos.items() if p != home.get(k)}


def _push_room(home: dict, size, movers: list, pinned: dict, gap: float, attached: dict, reach: float = 1e18):
    """就近让位置。有节点被推出 reach 之外（互相推起来了）或推的次数用完时返回 None，由调用方改用 _sweep_room。"""
    attached = attached or {}
    hang_set = {k: set(v) for k, v in attached.items()}
    pos = dict(home)
    pos.update(pinned or {})
    pinned = set(pinned or ())
    rect = lambda k: (pos[k][0], pos[k][1], pos[k][0] + size(k)[0], pos[k][1] + size(k)[1])
    cell = 512.0
    grid: dict = {}

    def cells(r):
        for gx in range(int(r[0] // cell), int(r[2] // cell) + 1):
            for gy in range(int(r[1] // cell), int(r[3] // cell) + 1):
                yield gx, gy

    def put(k):
        for c in cells(rect(k)):
            grid.setdefault(c, set()).add(k)

    def drop(k):
        for c in cells(rect(k)):
            grid.get(c, set()).discard(k)

    for k in pos:
        put(k)

    def place(k, p, d):
        """挪到 p；正好压在钉住的节点上就沿方向 d 越过它（钉住的节点不会来推它）。然后排进队列去推别人。"""
        drop(k)
        pos[k] = p
        for _ in range(len(pinned) + 1):
            hit = next((q for q in pinned if _hit(rect(q), rect(k))), None)
            if hit is None:
                break
            pos[k] = _beyond(pos[k], size(k), rect(hit), d, gap)
        put(k)
        if k in home and abs(pos[k][0] - home[k][0]) + abs(pos[k][1] - home[k][1]) > reach:
            flung.append(k)
        if k not in queue:
            queue.append(k)

    flung: list = []
    direction: dict = {}
    queue = [k for k in movers if k in pos]
    queue += [k for k in pinned if k not in queue]
    budget = 8 * (len(pos) + 1)
    while queue and budget > 0:
        a = queue.pop(0)
        ra = rect(a)
        near = set()
        for c in cells((ra[0] - gap, ra[1] - gap, ra[2] + gap, ra[3] + gap)):
            near |= grid.get(c, set())
        for b in sorted(near - {a}, key=lambda k: (home[k][1], home[k][0]) if k in home else pos[k]):
            if b in pinned:
                continue
            rb = rect(b)
            if not _hit(ra, rb):                     # 真的压上了才推（整理出来的挂件离父节点只有 26px）
                continue
            budget -= 1
            d = direction.get(b)
            if d is None:
                ha, hb = home.get(a, pos[a]), home.get(b, pos[b])
                if abs(hb[1] - ha[1]) < ROW_TOL:
                    d = "right" if hb[0] >= ha[0] else "left"
                else:
                    d = "down" if hb[1] > ha[1] else "up"
                direction[b] = d
            old = pos[b]
            place(b, _beyond(pos[b], size(b), ra, d, gap), d)
            dx, dy = pos[b][0] - old[0], pos[b][1] - old[1]
            # 一行左右让开时，挂件跟着它横着走（它们再去推别人）。上下让开时不带，推它的正是它自己的挂件时也不带：
            # 否则推开又被带回来，没完没了
            group = attached.get(b, ()) if d in ("left", "right") and a not in hang_set.get(b, ()) else ()
            for k in group:
                if k in pinned or k not in pos:
                    continue
                direction.setdefault(k, d)
                place(k, (pos[k][0] + dx, pos[k][1] + dy), direction[k])
            if flung:
                return None
    if queue:                                            # 推的次数用完还没停下
        return None
    return {k: p for k, p in pos.items() if p != home.get(k)}


def is_locked(node: Node) -> bool:
    """用户锁定了形态（0.6.6）：整理并重设形态时保持不变，位置照样可以整理。"""
    return bool(node.meta.get("form_locked")) and node.mode != "auto"


def reset_forms(store: Store) -> int:
    """清掉手动形态与尺寸（回到按结构自动决定）。锁定了形态的节点不动。返回被重置的节点数。"""
    k = 0
    for n in store.nodes.values():
        if n.origin == "session" or is_locked(n):
            continue        # 会话头是固定的卡片，不参与"尺度"；锁定的节点保持用户定下的形态和尺寸
        if n.mode != "auto" or n.w != DEFAULT_W or n.h != DEFAULT_H:
            k += 1
        n.mode, n.w, n.h = "auto", DEFAULT_W, DEFAULT_H
    return k


def overlaps(store: Store, size, pos: dict = None) -> list:
    """（测试与自检用）返回互相重叠的节点对。"""
    pos = pos or {n.id: (n.x, n.y) for n in store.nodes.values()}
    ids = sorted(pos)
    rect = {k: (pos[k][0], pos[k][1], pos[k][0] + size(k)[0], pos[k][1] + size(k)[1]) for k in ids}
    out = []
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if _hit(rect[a], rect[b]):
                out.append((a, b))
    return out


def build_context(store: Store, node_id: str, max_images: int = 4):
    """把从根到 node 的路径展开成对话轮次: [(role, text, [capture_id + strokes attachment])]。
    只保留最近 max_images 张图，避免老图占满上下文。"""
    path = store.path_to(node_id)
    turns = []
    for n in path:
        turns.append(("user", n.prompt, list(n.attachments)))
        if n.id != node_id and n.status == DONE and n.answer:
            turns.append(("assistant", n.answer, []))
        elif n.id != node_id and n.status == ERROR:
            turns.append(("assistant", n.answer or tr("layout.the_previous_answer_failed"), []))
    # 裁剪图片：从后往前计数
    budget = max_images
    out = []
    for role, text, atts in reversed(turns):
        keep = []
        for a in reversed(atts):
            if budget > 0:
                keep.insert(0, a)
                budget -= 1
        dropped = len(atts) - len(keep)
        if dropped:
            text = tr("layout.screenshots_attached_earlier_omitted").format(n=dropped) + text
        out.insert(0, (role, text, keep))
    return out
