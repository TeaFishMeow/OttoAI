"""存档损坏时能启动、不丢原文件；长链删除不爆递归。纯逻辑，合成数据。"""
import json
import os

import pytest

from sdd.store import DONE, Store, Stroke


def test_out_of_order_background_save_cannot_overwrite_quit(home):
    s = Store(str(home))
    node = s.add_node(None, "先写的", ["img"])
    node.attachments[0].strokes = [Stroke("blue", 2, [[1, 2]])]
    node.meta["compose"] = "未发送的追问"
    s.explain_cache["context"] = "旧的"
    old = s.prepare_save()
    node.attachments[0].strokes[0].points.append([3, 4])
    node.prompt = "最后写的"
    node.meta.clear()
    s.explain_cache["context"] = "新的"
    _, data = old
    assert data["nodes"][0]["attachments"][0]["strokes"][0]["points"] == [[1, 2]]
    assert data["nodes"][0]["meta"]["compose"] == "未发送的追问"
    assert data["explain_cache"]["context"] == "旧的"
    s.save()
    s.write_snapshot(old)
    loaded = Store(str(home))
    assert loaded.nodes[node.id].prompt == "最后写的"
    assert loaded.explain_cache["context"] == "新的"
    assert loaded.nodes[node.id].attachments[0].strokes[0].points[-1] == [3, 4]


def test_corrupt_store_starts_empty_and_keeps_file(home):
    st = Store(str(home))
    st.add_node(None, "q", status=DONE, answer="a")
    st.save()
    with open(st.path, "w", encoding="utf-8") as f:
        f.write('{"version": 2, "nodes": [')          # 断电/半同步留下的半截文件
    st2 = Store(str(home))
    assert st2.nodes == {} and "损坏" in st2.load_error
    kept = [p for p in os.listdir(home) if p.startswith("store.corrupt-")]
    assert len(kept) == 1
    with open(os.path.join(home, kept[0]), encoding="utf-8") as f:
        assert f.read().startswith('{"version": 2')
    st2.add_node(None, "new", status=DONE, answer="b")
    st2.save()
    assert [n.prompt for n in Store(str(home)).nodes.values()] == ["new"]
    assert Store(str(home)).load_error == ""


def test_corrupt_store_recovers_from_tmp(home):
    st = Store(str(home))
    n = st.add_node(None, "keep me", status=DONE, answer="a")
    st.save()
    with open(st.path, encoding="utf-8") as f:
        good = f.read()
    with open(st.path + ".tmp", "w", encoding="utf-8") as f:
        f.write(good)                                    # 上次保存写完了临时文件、没来得及换名
    with open(st.path, "w", encoding="utf-8") as f:
        f.write("")
    st2 = Store(str(home))
    assert n.id in st2.nodes and "临时文件" in st2.load_error
    assert not os.path.exists(st.path + ".tmp")
    with open(st.path, encoding="utf-8") as f:
        assert json.load(f)["nodes"][0]["prompt"] == "keep me"


def test_wrong_shape_store_is_treated_as_corrupt(home):
    with open(os.path.join(home, "store.json"), "w", encoding="utf-8") as f:
        f.write('[1, 2, 3]')
    st = Store(str(home))
    assert st.nodes == {} and st.load_error


def test_recover_when_only_tmp_survived(home):
    st = Store(str(home))
    n = st.add_node(None, "从临时文件恢复", status=DONE)
    st.save()
    os.replace(st.path, st.path + ".tmp")
    recovered = Store(str(home))
    assert n.id in recovered.nodes and "临时文件" in recovered.load_error
    assert n.id in Store(str(home)).nodes
    assert not list(home.glob("store.corrupt-*"))


def test_preserve_both_invalid_files_and_discard_partial_nodes(home):
    path = home / "store.json"
    broken = '{"nodes":[{"id":"orphan","parent":null,"prompt":"q"},null]}'
    path.write_text(broken, encoding="utf8")
    (home / "store.json.tmp").write_text("truncated", encoding="utf8")
    recovered = Store(str(home))
    assert not recovered.nodes and "损坏" in recovered.load_error
    assert {p.read_text("utf8") for p in home.glob("store.corrupt-*")} == {broken, "truncated"}
    recovered.save()
    assert not Store(str(home)).nodes


@pytest.mark.parametrize("operation", ["read", "quarantine", "restore"])
def test_io_failure_never_starts_a_writable_empty_store(home, monkeypatch, operation):
    path = home / "store.json"
    tmp = home / "store.json.tmp"
    good = '{"version":2,"nodes":[]}'

    def denied(*args):
        raise PermissionError("in use")

    if operation == "read":
        path.write_text(good, encoding="utf8")
        monkeypatch.setattr(Store, "_load_from", denied)
    else:
        if operation == "quarantine":
            path.write_text("broken", encoding="utf8")
        tmp.write_text(good, encoding="utf8")
        monkeypatch.setattr(os, "replace", denied)
    with pytest.raises(PermissionError, match="in use"):
        Store(str(home))
    assert not list(home.glob("store.corrupt-*"))
    if operation != "read":
        assert tmp.read_text("utf8") == good
    if operation != "restore":
        assert path.read_text("utf8") == ("broken" if operation == "quarantine" else good)


def test_delete_deep_chain_no_recursion_limit(home):
    st = Store(str(home))
    root = cur = st.add_node(None, "r", status=DONE, x=0, y=0)
    for i in range(3000):
        cur = st.add_node(cur.id, f"q{i}", status=DONE, x=0, y=0)
    other = st.add_node(None, "other", status=DONE, x=0, y=0)
    events = []
    st.subscribe(lambda kind, obj: events.append(obj) if kind == "delete" else None)
    st.delete_subtree(root.id)
    assert set(st.nodes) == {other.id}
    assert events[0] == cur.id and events[-1] == root.id    # 先删子孙，最后删自己


def test_delete_subtree_order_matches_postorder(home):
    st = Store(str(home))
    a = st.add_node(None, "a", status=DONE, x=0, y=0)
    b = st.add_node(a.id, "b", status=DONE, x=0, y=0)
    b1 = st.add_node(b.id, "b1", status=DONE, x=0, y=0)
    c = st.add_node(a.id, "c", status=DONE, x=0, y=0)
    c1 = st.add_node(c.id, "c1", status=DONE, x=0, y=0)
    c.created, c1.created = b.created + 1, b1.created + 2
    events = []
    st.subscribe(lambda kind, obj: events.append(obj) if kind == "delete" else None)
    st.delete_subtree(a.id)
    assert events == [b1.id, b.id, c1.id, c.id, a.id]
