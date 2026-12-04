"""划线历史超过 300 条：全部可达（分页）、可按术语/日期搜索、搜索与翻页不丢结果、
重新打开时落在正确的那张图上、不会隐式产生画布节点。全部为合成数据。"""
import time

import pytest
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from sdd.qtutil import image_png
from sdd.store import Store, Term

N = 730
DAY = 86400
BASE = time.mktime((2025, 1, 1, 9, 0, 0, 0, 0, -1))   # 730 条 × 12 小时 ≈ 2025 全年，均早于"现在"


def synth_png(i):
    img = QImage(64, 40, QImage.Format_RGB888)
    img.fill(QColor.fromHsv((i * 37) % 360, 160, 220))
    return image_png(img)


def build_history(store):
    """N 个会话，每个有自己的图；时间跨越约一年；每 50 个里有一个含 'needle-<i>'。"""
    ids = []
    for i in range(N):
        cap = store.add_capture_png(synth_png(i), 64, 40)
        g = store.add_gloss(cap.id)
        g.created = BASE + i * 12 * 3600          # 每 12 小时一条
        g.status = "done"
        g.terms = [Term(f"t{i}", f"term{i:04d}", [1, 1, 10, 5], 0.8, f"brief {i}")]
        if i % 50 == 7:
            g.terms.append(Term(f"n{i}", f"needle-{i}", [2, 2, 10, 5], 0.9, "rare"))
        ids.append((g.id, cap.id))
    store.save()
    return ids


@pytest.fixture
def app(qapp, home):
    from sdd.app import App
    a = App(qapp)
    a.settings.provider = "mock"
    yield a
    if a.gloss_overlay:
        a.gloss_overlay.close()
    a.canvas.hide()
    a.tray.hide()


def test_store_search_unbounded(home):
    st = Store(str(home))
    build_history(st)
    st2 = Store(str(home))                       # 从磁盘重载
    allg = st2.search_glosses("")
    assert len(allg) == N and allg[0].created > allg[-1].created
    assert len(st2.search_glosses("needle")) == len([i for i in range(N) if i % 50 == 7])
    assert [g.terms[0].text for g in st2.search_glosses("term0003")] == ["term0003"]
    # 日期搜索：最老那一天（2025-01-01）
    hits = st2.search_glosses("2025-01-01")
    assert {g.terms[0].text for g in hits} == {"term0000", "term0001"}
    # 多词 = 同时满足；大小写不敏感
    assert [g.terms[0].text for g in st2.search_glosses("NEEDLE-7 2025-01-04")] == ["term0007"]
    assert st2.search_glosses("needle-707 2025-01-04") == []
    dec = sum(1 for i in range(N) if time.strftime("%Y-%m", time.localtime(BASE + i * 43200)) == "2025-12")
    assert dec > 50 and len(st2.search_glosses("2025-12")) == dec


def test_panel_reaches_all_sessions_and_reopens_correct_capture(app):
    ids = build_history(app.store)
    c = app.canvas
    c.show_canvas()
    nodes_before = len(app.store.nodes)
    c.b_hist.setChecked(True)
    p = c.history
    assert len(p.matches) == N and p.list.count() == p.PAGE
    assert f"0 / {N}" in p.footer.text() or f"{p.PAGE} / {N}" in p.footer.text()

    # 滚到底会继续加载，直到全部
    sb = p.list.verticalScrollBar()
    for _ in range(50):
        QApplication.processEvents()
        if p.shown >= N:
            break
        sb.setValue(sb.maximum())
    assert p.shown == N and p.list.count() == N
    assert f"{N} / {N}" in p.footer.text()
    listed = [p.list.item(i).data(0x0100) for i in range(N)]
    assert len(set(listed)) == N and set(listed) == {g for g, _ in ids}

    # 最老的一条（远超过 300 的位置），点击后在它自己的图上打开，且不产生画布节点
    oldest_gid, oldest_cid = ids[0]
    item = p.list.item(N - 1)
    assert item.data(0x0100) == oldest_gid
    p._clicked(item)
    ov = app.gloss_overlay
    assert ov is not None and ov.viewer and ov.capture_id == oldest_cid and ov.gloss.id == oldest_gid
    assert [t.text for t in ov.gloss.terms] == ["term0000"]
    assert len(app.store.glosses) == N             # 没有触发重新分析
    assert len(app.store.nodes) == nodes_before
    ov.close()

    # 搜索：防抖后生效；结果完整；清空搜索后恢复全部
    p.search.setText("needle")
    p._debounce.stop(); p._apply_filter()
    want = {ids[i][0] for i in range(N) if i % 50 == 7}
    got = {p.list.item(i).data(0x0100) for i in range(p.list.count())}
    assert got == want and len(p.matches) == len(want)
    # 搜索结果里点一条 -> 仍然是正确的图
    it = p.list.item(p.list.count() - 1)        # 最老的 needle-7
    p._clicked(it)
    assert app.gloss_overlay.capture_id == ids[7][1]
    app.gloss_overlay.close()

    # 在搜索状态下关掉再打开面板：搜索词与位置保留
    p.search.setText("term0")
    p._debounce.stop(); p._apply_filter()
    n_term0 = len(p.matches)
    assert n_term0 == 730 - 0 and p.list.count() == p.PAGE  # term0000..term0729 都以 term0 开头
    sb.setValue(sb.maximum()); QApplication.processEvents()
    shown_before = p.shown
    assert shown_before > p.PAGE
    c.b_hist.setChecked(False)
    # 关着的时候又产生了一条新会话（例如继续跟随阅读）
    cap = app.store.add_capture_png(synth_png(999), 64, 40)
    g_new = app.store.add_gloss(cap.id)
    g_new.status = "done"
    g_new.terms = [Term("x", "term0new", [1, 1, 5, 5], 0.9)]
    c.b_hist.setChecked(True)
    assert p.search.text() == "term0" and p.shown >= shown_before
    assert p.list.item(0).data(0x0100) == g_new.id    # 新的在最前，旧的一个不少
    assert len(p.matches) == n_term0 + 1

    p.search.clear()
    p._debounce.stop(); p._apply_filter()
    assert len(p.matches) == N + 1
    assert len(app.store.nodes) == nodes_before    # 全程未隐式创建节点
