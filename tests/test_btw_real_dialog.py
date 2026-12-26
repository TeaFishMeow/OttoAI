"""0.6.4 回执："btw 无法正常使用"。走**真实的** ForkDialog（不替换 ask_fork_text / ask_fork_record），场景照 Windows 观测：
画布上有一条绑定 Claude 的会话、链尾一轮正在等待；本机有几十段对话记录。合成数据，不碰真实记录。"""
import json
import os
import shutil
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, QPointF

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app, wait_until  # noqa: F401,E402
from test_ui_v05 import menus  # noqa: F401,E402
from test_ui_v06 import _fake_claude, _write_claude, show  # noqa: E402


def _drive_dialog(question, pick_tid=None, seen=None):
    from sdd.btwcheck import drive_dialog
    return drive_dialog(question, pick_tid or "", seen)


@pytest.fixture
def scene(app, tmp_path, monkeypatch, request):
    from sdd import transcripts
    from sdd.store import AgentSession, DONE, PENDING
    cfg = tmp_path / "c"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    work = Path(tempfile.mkdtemp(prefix="sdd"))
    request.addfinalizer(lambda: shutil.rmtree(work, ignore_errors=True))
    d = cfg / "projects" / transcripts.claude_slug(str(work))
    d.mkdir(parents=True)
    tid = str(uuid.uuid4())
    rows = [{"type": "user", "cwd": str(work), "message": {"role": "user", "content": "记住编号 7f3a"}},
            {"type": "assistant", "message": {"id": "m1", "role": "assistant", "stop_reason": "end_turn",
                                              "content": [{"type": "text", "text": "记住了"}]}},
            {"type": "system", "subtype": "turn_duration"},
            {"type": "user", "cwd": str(work), "message": {"role": "user", "content": "正在跑的一轮"}}]
    (d / f"{tid}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    other = cfg / "projects" / "other"
    other.mkdir()
    for k in range(34):
        _write_claude(other, f"{k:08d}-1111-2222-3333-444444444444", f"/w/p{k}", 2)
    os.utime(d / f"{tid}.jsonl")                                       # 绑定的那段最近修改
    _, log = _fake_claude(tmp_path, monkeypatch)
    c = show(app)
    ses = AgentSession(id="s_" + uuid.uuid4().hex[:8], backend="psmux", session="work", provider="claude",
                       window="0", pane="0", pane_id="%1", workdir=str(work), transcript_id=tid, state="busy")
    head = app.store.add_session(ses, 100, 100)
    t1 = app.store.add_node(head.id, "记住编号 7f3a", (), DONE, 120, 260, answer="记住了", session_id=ses.id)
    t2 = app.store.add_node(t1.id, "正在跑的一轮", (), PENDING, 140, 420, session_id=ses.id)
    t2.meta["delivered"] = True
    c.sync()
    return {"c": c, "ses": ses, "t1": t1, "t2": t2, "tid": tid, "log": log}


def test_btw_from_session_menu_with_real_dialog(app, scene, menus):
    from sdd.store import DONE
    c = scene["c"]
    seen = _drive_dialog("编号是多少？")
    menus["pick"] = "顺便问一句"
    c.node_menu(c.items[scene["t2"].id], QPoint(5, 5))
    assert seen.get("state", {}).get("visible") and not seen.get("no_dialog"), seen
    assert seen.get("ok_enabled") and seen.get("closed_by_ok"), seen
    forks = [n for n in app.store.nodes.values() if n.origin == "fork"]
    assert len(forks) == 1, "没有建出分叉节点"
    f = forks[0]
    assert f.parent == scene["t1"].id and f.meta["transcript_id"] == scene["tid"]
    assert wait_until(lambda: f.status == DONE, 15), (f.status, f.answer)
    assert f.answer.startswith("BTW 编号是多少？")


def test_btw_from_local_record_with_real_dialog(app, scene, menus):
    from sdd.store import DONE
    c = scene["c"]
    seen = _drive_dialog("编号是多少？", pick_tid=scene["tid"])
    menus["pick"] = "顺便问一句"
    c.canvas_menu(QPoint(5, 5), QPointF(600, 600))
    assert seen.get("state", {}).get("visible") and seen.get("found"), seen
    assert seen.get("ok_enabled") and seen.get("closed_by_ok"), seen
    forks = [n for n in app.store.nodes.values() if n.origin == "fork"]
    assert len(forks) == 1, "没有建出分叉节点"
    f = forks[0]
    assert f.parent is None and f.meta["transcript_id"] == scene["tid"]
    assert wait_until(lambda: f.status == DONE, 15), (f.status, f.answer)
    assert f.answer.startswith("BTW 编号是多少？")


def test_btw_error_is_logged_and_shown(app, scene, monkeypatch):
    """入口里出错不再静默：写进诊断日志，画布上说出来。"""
    from sdd import diag
    c = scene["c"]

    def boom(self):
        raise RuntimeError("合成的错误")
    monkeypatch.setattr(type(c), "ask_fork_record", boom)
    assert c.fork_record(QPointF(10, 10)) is None
    assert "顺便问没能开始" in c.hint.text() and "合成的错误" in c.hint.text()
    with open(diag.path(), encoding="utf-8") as f:
        log = f.read()
    assert "btw.error" in log and "RuntimeError: 合成的错误" in log and "Traceback" in log


def test_btw_steps_are_logged_without_text(app, scene, menus):
    from sdd import diag
    from sdd.store import DONE
    c = scene["c"]
    _drive_dialog("一个不该出现在日志里的问题", pick_tid=scene["tid"])
    n = c.fork_record(QPointF(600, 600))
    assert wait_until(lambda: n.status == DONE, 15)
    with open(diag.path(), encoding="utf-8") as f:
        log = f.read()
    for ev in ("btw.dialog.open", "btw.dialog.shown", "btw.dialog.closed", "btw.node", "btw.start", "btw.run",
               "btw.done"):
        assert ev in log, ev
    assert "accepted=True" in log and "visible=True" in log
    assert "不该出现在日志里" not in log                                   # 只记长度，不记原文


def test_btw_does_not_use_tmux_or_psmux(app, scene, monkeypatch):
    """顺便问的整条路径（会话入口和本机记录入口）只用 Agent 自己的会话记录，不碰 tmux/psmux。"""
    from sdd import sessions, transcripts
    from sdd.store import DONE

    def boom(*a, **k):
        raise AssertionError("顺便问不应调用 tmux/psmux")
    monkeypatch.setattr(sessions, "find_exe", boom)
    monkeypatch.setattr(sessions, "Mux", boom)
    app.sessions.active = False                  # 后台定时轮询是终端同步功能，和顺便问无关
    c = scene["c"]
    n = c.fork_session(scene["ses"].id, "编号是多少？", "btw")
    assert n is not None and wait_until(lambda: n.status == DONE, 15), (n.status if n else None, n.answer if n else "")
    assert n.answer.startswith("BTW 编号是多少？")
    rec = next(r for r in transcripts.recent_records() if r.session_id == scene["tid"])
    leaf = c.fork_record(QPointF(600, 600), (rec, "再问一次", "btw"))
    assert leaf is not None and wait_until(lambda: leaf.status == DONE, 15), leaf
    assert leaf.answer.startswith("BTW 再问一次")


def _type_enter(c, text):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    c.composer.edit.setPlainText(text)
    QTest.keyClick(c.composer.edit, Qt.Key_Return)


@pytest.mark.parametrize("busy", [True, False])
def test_btw_typed_in_composer_makes_leaf(app, scene, monkeypatch, busy):
    """0.6.4 Windows 回执：会话节点的输入框里键入 `/btw …` 按 Enter——忙时被拒、空闲时整条进了主线。
    现在：不论主线忙不忙，都建一个一次性叶子，终端和主线什么都收不到。"""
    from sdd.store import DONE, PENDING
    c, ses = scene["c"], scene["ses"]
    sent = []
    monkeypatch.setattr(c.sessions, "submit", lambda n: sent.append(n.prompt))
    if not busy:
        scene["t2"].status, scene["t2"].answer = DONE, "答完了"
        ses.state = "idle"
        monkeypatch.setattr(c.sessions, "busy", lambda sid: False)
    else:
        assert scene["t2"].status == PENDING
    c.select(scene["t2"].id)
    before = {n.id for n in app.store.session_chain(ses.id)}
    _type_enter(c, "/btw 编号是多少？")
    forks = [n for n in app.store.nodes.values() if n.origin == "fork"]
    assert len(forks) == 1, c.hint.text()
    f = forks[0]
    assert f.prompt == "编号是多少？" and f.meta["mode"] == "btw" and f.meta["fork_of"] == ses.id
    assert sent == [] and {n.id for n in app.store.session_chain(ses.id)} == before
    assert not any("/btw" in (n.prompt or "") for n in app.store.nodes.values())
    assert c.composer.edit.toPlainText() == ""
    assert "答完再发" not in c.hint.text()
    assert wait_until(lambda: f.status == DONE, 15), (f.status, f.answer)
    assert f.answer.startswith("BTW 编号是多少？")


def test_btw_alone_opens_dialog_and_plain_node_refuses(app, scene, monkeypatch):
    from sdd.store import DONE
    c = scene["c"]
    monkeypatch.setattr(c.sessions, "submit", lambda n: pytest.fail("不该进主线"))
    seen = _drive_dialog("编号是多少？")
    c.select(scene["t1"].id)
    _type_enter(c, "/btw")
    assert seen.get("closed_by_ok"), seen
    forks = [n for n in app.store.nodes.values() if n.origin == "fork"]
    assert len(forks) == 1 and forks[0].prompt == "编号是多少？"
    assert wait_until(lambda: forks[0].status == DONE, 15)
    plain = app.store.add_node(None, "普通问题", (), DONE, 900, 900, answer="答")
    c.sync()
    c.select(plain.id)
    _type_enter(c, "/btw 你好")
    assert "只能用在 Agent 会话上" in c.hint.text()
    assert len([n for n in app.store.nodes.values() if n.origin == "fork"]) == 1
    assert not app.store.children(plain.id)
    assert c.composer.edit.toPlainText() == "/btw 你好"                # 没发出去，原文留着


def test_btw_check_rejects_if_selected_record_disappeared(app, scene, monkeypatch):
    sent = []
    monkeypatch.setattr(app.sessions, "fork_once", lambda sid, nid: sent.append(nid))
    seen = _drive_dialog("确认目标", pick_tid="missing-after-scan")
    assert app.canvas.fork_record() is None
    assert seen["rows"] and not seen["found"] and not sent


def test_btw_check_unknown_id_fails_without_fallback(app, scene, tmp_path, monkeypatch):
    """指定的记录 id 找不到：FAIL 并停下，不改问另一段对话。"""
    from sdd import btwcheck
    monkeypatch.setenv("SDD_HOME", str(tmp_path / "realhome"))
    called = []
    monkeypatch.setattr(btwcheck, "drive_dialog", lambda *a, **k: called.append(1) or {})
    out = tmp_path / "btwcheck.txt"
    code = btwcheck.run("ffffffff-not-there", ask=True, out_path=str(out))
    rep = out.read_text(encoding="utf-8")
    assert code == 1 and "[FAIL] 目标" in rep and "找不到" in rep, rep
    assert "目标：claude" not in rep and not called
    assert not [n for n in app.store.nodes.values() if n.origin == "fork"]


def _big_running_record(d, tid, cwd, case):
    """一问一答已完成、第二轮还在跑。case=answer：第一轮回答 300 KB；case=tool：第二轮里一个 3 MiB 的工具结果。"""
    ans = "答" + ("长" * (300 * 1024 // 3) if case == "answer" else "")
    rows = [{"type": "user", "cwd": cwd, "message": {"role": "user", "content": "第一问"}},
            {"type": "assistant", "message": {"id": "m1", "role": "assistant", "stop_reason": "end_turn",
                                              "content": [{"type": "text", "text": ans}]}},
            {"type": "system", "subtype": "turn_duration"},
            {"type": "user", "cwd": cwd, "message": {"role": "user", "content": "第二问"}},
            {"type": "assistant", "message": {"id": "m2", "role": "assistant", "stop_reason": "tool_use",
                                              "content": [{"type": "tool_use", "id": "u1", "name": "Read", "input": {}}]}}]
    if case == "tool":
        rows.append({"type": "user", "cwd": cwd, "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "u1", "content": "x" * (3 * 1024 * 1024)}]}})
    p = d / f"{tid}.jsonl"
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return p


@pytest.mark.parametrize("case", ["answer", "tool"])
def test_record_list_shows_running_session_with_big_lines(app, tmp_path, monkeypatch, case):
    """Windows 回执：前一轮回答 300 KB、或第二轮里 3 MiB 的工具结果时，空白画布「顺便问」的列表里没有这段会话。"""
    from sdd import transcripts
    from sdd.store import DONE
    cfg = tmp_path / "c"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    d = cfg / "projects" / "big"
    d.mkdir(parents=True)
    work = tempfile.mkdtemp(prefix="sdd")
    try:
        tid = str(uuid.uuid4())
        p = _big_running_record(d, tid, work, case)
        full = transcripts.load("claude", str(p))
        assert full.turns[0].complete and not full.turns[1].complete          # 完整解析：一轮已完成
        transcripts._summary.clear()
        recs = transcripts.recent_records()
        assert [r.session_id for r in recs] == [tid]
        assert recs[0].last == "第二问" and recs[0].cwd == work
        # 真实对话框：空白画布右键「顺便问」，列表里有、能选、能问出来
        _fake_claude(tmp_path, monkeypatch)
        c = show(app)
        seen = _drive_dialog("编号是多少？", pick_tid=tid)
        n = c.fork_record(QPointF(600, 600))
        assert seen.get("found") and seen.get("closed_by_ok"), seen
        assert n is not None and n.meta["transcript_id"] == tid
        assert wait_until(lambda: n.status == DONE, 15), (n.status, n.answer)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def test_record_list_shows_codex_whose_turns_are_all_far_from_the_end(app, tmp_path, monkeypatch):
    """Windows 回执：67 MB 的 Codex 对话，4 问都在开头，末尾 64 MiB 全是工具输出——只读末尾是 0 轮，列表里没有。
    合成同样的形状（缩小：末尾 ~7 MB 工具输出，大于末尾最多读的 4 MB）。"""
    from sdd import transcripts
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    d = tmp_path / "nx" / "sessions" / "2026" / "11" / "29"
    d.mkdir(parents=True)
    sid = "019f0000-0000-7000-8000-0000000000ab"
    ev = lambda kind, **p: {"timestamp": "2026-11-29T00:00:00Z", "type": "event_msg", "payload": {"type": kind, **p}}
    ri = lambda **p: {"timestamp": "2026-11-29T00:00:00Z", "type": "response_item", "payload": p}
    rows = [{"timestamp": "2026-11-29T00:00:00Z", "type": "session_meta", "payload": {"id": sid, "cwd": "/w/codex"}}]
    for i in range(1, 5):
        rows += [ev("task_started"), ev("user_message", message=f"第 {i} 问")]
        if i == 4:                                    # 最后一问之后：大量工具调用和输出（大行 + 很多小行）
            for k in range(4):
                rows += [ri(type="function_call", name="shell", arguments="{}", call_id=f"c{k}"),
                         ri(type="function_call_output", call_id=f"c{k}", output="x" * int(1.58 * 1024 * 1024))]
            for k in range(1500):
                rows += [ri(type="function_call", name="shell", arguments="{}", call_id=f"s{k}"),
                         ri(type="function_call_output", call_id=f"s{k}", output="y" * 300)]
        rows += [ev("agent_message", message=f"答 {i}"), ev("task_complete", last_agent_message=f"答 {i}")]
    p = d / f"rollout-2026-11-29T00-00-00-{sid}.jsonl"
    p.write_text("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows),
                 encoding="utf-8")
    assert p.stat().st_size > transcripts.TAIL_STEPS[-1] + 2 * 1024 * 1024
    tail, _ = transcripts._tail_lines(str(p), p.stat().st_size, transcripts.TAIL_STEPS[-1])
    assert transcripts.parse_codex(str(p), tail).turns == []                   # 只读末尾：0 轮（回执里的现象）
    full = transcripts.load("codex", str(p))
    assert len(full.turns) == 4 and all(t.complete for t in full.turns)
    parsed = []
    real_loads = transcripts.json.loads
    monkeypatch.setattr(transcripts.json, "loads", lambda s, *a, **k: parsed.append(len(s)) or real_loads(s, *a, **k))
    transcripts._summary.clear()
    recs = transcripts.recent_records()
    monkeypatch.undo()
    assert [r.session_id for r in recs] == [sid], recs
    assert recs[0].turns == 4 and recs[0].last == "第 4 问" and recs[0].cwd == "/w/codex"
    assert not [n for n in parsed if n > 1024 * 1024 and n < 3 * 1024 * 1024]  # 1.58 MB 的工具输出行没解析


def test_record_picker_reaches_old_records_and_filters(app, tmp_path, monkeypatch):
    """Windows 回执：漏列的那段按时间在本机排第 59，原来的选择器只列最近 30 段——认得出也选不到。
    现在最多列 300 段（边读边显示），顶上有筛选框：输入目录名或 id 开头就能找到。"""
    import time
    from sdd.store import DONE
    cfg = tmp_path / "c"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    d = cfg / "projects" / "many"
    d.mkdir(parents=True)
    now = time.time()
    ids = []
    for k in range(70):
        sid = f"{k:08d}-aaaa-bbbb-cccc-dddddddddddd"
        _write_claude(d, sid, f"/w/proj{k}", 2)
        os.utime(d / f"{sid}.jsonl", (now - k * 60, now - k * 60))           # k 越大越旧
        ids.append(sid)
    target = ids[58]                                                       # 第 59 段
    _fake_claude(tmp_path, monkeypatch)
    c = show(app)
    seen = _drive_dialog("编号是多少？", pick_tid=target)
    n = c.fork_record(QPointF(600, 600))
    assert seen.get("rows") == 70 and seen.get("found"), seen
    assert n is not None and n.meta["transcript_id"] == target
    assert wait_until(lambda: n.status == DONE, 15)
    # 筛选框
    dlg, task = c.open_record_dialog()
    try:
        assert wait_until(lambda: dlg.done_loading, 15), dlg.status.text()
        dlg.filter.setText("proj58")
        shown = [i for i in range(dlg.list.count()) if not dlg.list.isRowHidden(i)]
        assert [dlg.records[i].session_id for i in shown] == [target]
        assert dlg.record().session_id == target and dlg.status.text() == ""     # 读完不再写数量
        dlg.filter.setText("00000012")                                     # id 开头
        assert dlg.record().session_id == ids[12]
        dlg.filter.setText("没有这样的目录")
        dlg.edit.setPlainText("问题")
        assert dlg.record() is None and not dlg.ok_btn.isEnabled()        # 筛空了：不能问看不见的对话
        dlg.filter.clear()
        assert dlg.record() is not None and dlg.ok_btn.isEnabled()
    finally:
        dlg.reject()
        task.cancel()


def test_record_list_still_reads_small_tail_for_finished_long_record(tmp_path, monkeypatch):
    """放宽之后，最后一轮已结束的长记录仍然只读末尾 256 KB。"""
    from sdd import transcripts
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    d = tmp_path / "c" / "projects" / "p"
    d.mkdir(parents=True)
    _write_claude(d, "big00000-0000-0000-0000-000000000000", "/w/big", 120, pad=300)
    reads = []
    real = transcripts._tail_lines
    monkeypatch.setattr(transcripts, "_tail_lines", lambda p, size, n: reads.append(n) or real(p, size, n))
    transcripts._summary.clear()
    assert len(transcripts.recent_records()) == 1 and reads == [transcripts.TAIL_STEPS[0]]


def test_btw_check_reports_records_missing_from_list(app, scene, tmp_path, monkeypatch):
    """列表漏掉了有已结束一轮的记录：--btw-check 报 FAIL，写出 id 前缀和大小（不写内容）。"""
    from sdd import btwcheck, transcripts
    monkeypatch.setenv("SDD_HOME", str(tmp_path / "realhome"))
    real = transcripts.summarize
    monkeypatch.setattr(transcripts, "summarize",
                        lambda kind, p: None if scene["tid"] in p else real(kind, p))
    out = tmp_path / "btwcheck.txt"
    btwcheck.run("", ask=False, out_path=str(out))
    rep = out.read_text(encoding="utf-8")
    assert "[FAIL] 列表完整" in rep and f"列表漏掉：claude:{scene['tid'][:8]}" in rep, rep
    assert "记住编号" not in rep


def test_btw_check_end_to_end(app, scene, tmp_path, monkeypatch):
    """--btw-check：真实对话框 + 建叶子 + 回答，记录入口和会话入口都 PASS；报告里没有提问原文和目录名。"""
    from sdd import btwcheck
    from sdd.store import Store
    real = tmp_path / "realhome"
    real.mkdir()
    st = Store(str(real))                                            # "真实"画布存档：有一条绑定 Claude 的会话
    from dataclasses import asdict
    from sdd.store import AgentSession
    st.add_session(AgentSession(**asdict(scene["ses"])), 0, 0)
    st.save()
    monkeypatch.setenv("SDD_HOME", str(real))
    out = tmp_path / "btwcheck.txt"
    monkeypatch.setattr(btwcheck, "QUESTION", "OK 检查")              # 假 Agent 原样回显问题：回答里有 OK
    code = btwcheck.run("", ask=True, out_path=str(out))
    rep = out.read_text(encoding="utf-8")
    assert code == 0, rep
    for name in ("列表完整", "对话框", "选中记录", "确认", "建出叶子", "回答", "会话入口", "会话入口回答"):
        assert f"[PASS] {name}" in rep, (name, rep)
    assert "RESULT: ALL OK" in rep
    assert os.environ.get("SDD_HOME") == str(real)
    assert "记住编号" not in rep and str(scene["ses"].workdir) not in rep
    assert os.path.expanduser("~") not in rep                         # 用户名目录换成了 ~
