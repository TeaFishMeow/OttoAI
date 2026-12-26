"""0.5.4：用户一边用画布、一边直接在终端里提问和滚动。画布要和 Agent 自己的记录一轮不差。

Windows 0.5.2/0.5.3 现场回执里的每一种情况，这里都用真实 tmux + 假 Claude（会写记录、带时间戳）复现：
- 空闲的画布上，终端里主动发的一轮不出现；终端里连续两次发同样的文字，两轮都不出现；
- 输入框里的空格画成灰色，读成「的cycle」，发送前的核对因此拒绝提交；
- 粘贴没认出来、节点回到草稿，之后回车其实生效了：记录里有这一轮，画布上却留着草稿，还多接了一个终端节点；
- 已经绑定记录的旧链（0.5.2）：旧的错答没有补全；
- 记录里画布漏掉的轮次（旧版没接上的）没有补回来；
- 终端里先问的另一个问题被数成了画布的那一问。"""
import json
import os
import shutil
import threading
import time
import uuid

import pytest
from PySide6.QtTest import QTest

from test_record_driven import cfg, rec_turns, record_session, tgt  # noqa: F401  (cfg 是 fixture)
from test_sessions_tmux import SOCK, agent, prompts, tm, type_and_send  # noqa: F401  (agent 是 fixture)
from test_ui import app, wait_until  # noqa: F401  (app 是 fixture)

tmux_only = pytest.mark.skipif(not shutil.which("tmux") or os.name == "nt", reason="需要 tmux（POSIX）")


def ask_in_terminal(ses, agent, q):
    tm("send-keys", "-t", tgt(ses), "-l", q)
    tm("send-keys", "-t", tgt(ses), "Enter")
    n = sum(1 for x in prompts(agent["log"]) if x.get("prompt") == q)
    assert wait_until(lambda: sum(1 for x in prompts(agent["log"]) if x.get("prompt") == q) >= max(1, n), 10)


def chain(app, ses):
    return app.store.session_chain(ses.id)[1:]


def test_visible_canvas_follows_verified_file_without_polling(app, home, monkeypatch):
    from sdd import sessions
    from sdd.store import AgentSession, DONE, DRAFT, PENDING
    mgr = app.sessions
    tid = str(uuid.uuid4())
    path = home / (tid + ".jsonl")
    path.write_text("", encoding="utf-8")
    ses = AgentSession("observed", "psmux", "local", "claude", transcript_id=tid, aligned=tid)
    head = app.store.add_session(ses)
    calls = []

    def check(mux, vals):
        calls.append(vals)
        return {"state": "idle", "detail": "", "turns": [], "rec": [],
                "record_observed": (tid, str(path), sessions._record_stamp(path))}

    def append(row):
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(row) + "\n")

    monkeypatch.setattr(sessions, "check_session", check)
    mgr._timer.setInterval(60000)
    app.canvas.show_canvas()
    assert wait_until(lambda: mgr._record_files.files())
    assert len(calls) == 1
    draft = app.store.add_node(head.id, "稍后发", status=DRAFT, session_id=ses.id)
    draft.meta["queue"] = {"at": time.time()}
    monkeypatch.setattr(mgr, "_dispatch", lambda *_: pytest.fail("文件变化不能触发自动发送"))
    append({"type": "user", "message": {"content": "直接提问"}})
    assert wait_until(lambda: len(chain(app, ses)) == 2, 3)
    n, q = chain(app, ses)
    assert n.prompt == "直接提问" and n.status == PENDING and q is draft and q.parent == n.id
    append({"type": "assistant", "message": {"id": "a", "content": [{"type": "text", "text": "还在处理"}]}})
    append({"type": "assistant", "message": {"id": "b", "stop_reason": "end_turn",
                                              "content": [{"type": "text", "text": "最后的结果"}]}})
    assert wait_until(lambda: n.status == DONE, 3)
    assert n.answer == "最后的结果" and len(calls) == 1 and n.id in app.canvas.items
    mgr.active = False
    assert not mgr._record_files.files() and not mgr._read_timer.isActive()
    mgr.active = True
    assert mgr._record_files.files()
    app.store.remove_session(ses.id)
    assert not mgr._record_files.files() and ses.id not in mgr._observed_records


@pytest.mark.skipif(os.name != "nt", reason="Windows 持续打开的 Codex 写句柄")
def test_codex_append_without_modified_time_or_file_notification(app, home):
    from sdd import sessions
    from sdd.store import AgentSession, PENDING
    mgr = app.sessions
    mgr._timer.setInterval(60000)
    mgr.active = True
    mgr._record_files.blockSignals(True)
    bindings = []
    for i in range(2):
        tid = str(uuid.uuid4())
        path = home / (tid + ".jsonl")
        path.write_text("", encoding="utf-8")
        ses = AgentSession(str(i), "psmux", str(i), "codex", transcript_id=tid, aligned=tid)
        app.store.add_session(ses)
        mgr._observe(ses, (tid, str(path), sessions._record_stamp(path)))
        bindings.append((ses, path))
        if i == 0:
            shared = mgr._size_task
    assert shared is not None and mgr._size_task is shared
    assert wait_until(lambda: not mgr._read_timer.isActive() and not mgr._record_reads)
    ses, path = bindings[0]
    old = path.stat()
    with path.open("a", encoding="utf-8") as stream:
        event = {"type": "user_message", "message": "从终端发送"}
        stream.write(json.dumps({"type": "event_msg", "payload": event}) + "\n")
        stream.flush()
        os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        assert wait_until(lambda: chain(app, ses), 3)
        n, = chain(app, ses)
        assert (n.prompt, n.status) == ("从终端发送", PENDING)
    assert not chain(app, bindings[1][0])
    app.store.remove_session(bindings[0][0].id)
    assert mgr._size_task is shared
    mgr.active = False
    assert shared.cancelled and mgr._size_task is None and not mgr._size_paths


def test_append_while_full_check_returns_old_snapshot(app, home, monkeypatch):
    """核对读到旧版本后，最终回答到达。即使没有下一轮核对也要收回。"""
    from sdd import sessions
    from sdd.store import AgentSession, DONE
    mgr = app.sessions
    tid = str(uuid.uuid4())
    path = home / (tid + ".jsonl")
    path.write_text("", encoding="utf-8")
    ses = AgentSession("check", "psmux", "local", "codex", transcript_id=tid, aligned=tid)
    app.store.add_session(ses)
    mgr.active = True
    mgr._timer.setInterval(60000)
    previous = tid, str(path), sessions._record_stamp(path)
    mgr._observe(ses, previous)
    started, release = threading.Event(), threading.Event()

    def slow_check(*_):
        started.set()
        assert release.wait(5)
        return {"state": "idle", "detail": "", "turns": [], "rec": [], "record_observed": previous}

    monkeypatch.setattr(sessions, "check_session", slow_check)
    mgr.check(ses.id)
    try:
        assert wait_until(started.is_set)
        with path.open("a", encoding="utf-8") as stream:
            for event in ({"type": "user_message", "message": "终端追加"},
                          {"type": "task_complete", "last_agent_message": "已完成"}):
                stream.write(json.dumps({"type": "event_msg", "payload": event}) + "\n")
        mgr._record_written(str(path))
        QTest.qWait(250)
        assert not chain(app, ses)
    finally:
        release.set()
    assert wait_until(lambda: len(chain(app, ses)) == 1, 3)
    n, = chain(app, ses)
    assert (n.prompt, n.status, n.answer) == ("终端追加", DONE, "已完成")
    mgr.active = False
    assert mgr._size_task is None


def test_slow_read_cannot_cross_bindings(app, home, monkeypatch):
    from sdd import sessions, transcripts
    from sdd.store import AgentSession
    mgr = app.sessions
    tid = str(uuid.uuid4())
    path = home / (tid + ".jsonl")
    path.write_text("", encoding="utf-8")
    ses = AgentSession("switch", "psmux", "local", "claude", transcript_id=tid, aligned=tid)
    app.store.add_session(ses)
    mgr.active = True
    mgr._timer.setInterval(60000)
    mgr._observe(ses, (tid, str(path), sessions._record_stamp(path)))
    started, release = threading.Event(), threading.Event()
    load = transcripts.load

    def slow_read(*args):
        rec = load(*args)
        started.set()
        assert release.wait(5)
        return rec

    monkeypatch.setattr(transcripts, "load", slow_read)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "user", "message": {"content": "旧会话"}}) + "\n")
    mgr._record_written(str(path))
    try:
        assert wait_until(started.is_set)
        ses.transcript_id = str(uuid.uuid4())
        mgr._watch_records()
    finally:
        release.set()
    assert wait_until(lambda: not mgr._record_reads)
    QTest.qWait(200)
    assert not chain(app, ses) and not mgr._record_files.files()


def test_bound_history_can_be_loaded_twice_with_closed_terminal(app, monkeypatch):
    from sdd import sessions
    from sdd.store import AgentSession, DONE
    from sdd.transcripts import HTurn, Transcript
    mgr = app.sessions
    ses = AgentSession("old", "psmux", "closed", "codex", transcript_id="tid", aligned="tid", tindex=3)
    head = app.store.add_session(ses)
    n = app.store.add_node(head.id, "继续", session_id=ses.id, status=DONE, answer="第 4 轮")
    n.meta.update(tid="tid", tindex=3)
    rec = Transcript("codex", "record.jsonl", "tid", turns=[
        HTurn("继续", f"第 {i + 1} 轮", ts=100 + i, complete=True) for i in range(4)])
    monkeypatch.setattr(sessions, "record_of", lambda *_: rec)
    monkeypatch.setattr(sessions, "resolve", lambda *_: pytest.fail("不需要读取已关闭的终端"))
    for start, count in ((1, 3), (0, 1)):
        results, errors, added = [], [], []
        mgr.history_for(ses.id, results.append, errors.append)
        assert wait_until(lambda: results or errors) and not errors
        assert len(results[0]["rows"]) == count
        mgr.import_history(ses.id, start, added.extend, errors.append, results[0])
        assert wait_until(lambda: added or errors) and not errors
    history = chain(app, ses)
    assert [node.meta["tindex"] for node in history] == list(range(4))
    assert [node.created for node in history[:-1]] == [100, 101, 102]
    assert [node.answer for node in history] == [t.answer for t in rec.turns]


def test_realign_inflight_terminal_turn_before_an_identical_followup(app):
    from sdd.store import AgentSession, DONE, PENDING
    mgr = app.sessions
    ses = AgentSession("legacy", "psmux", "local", "codex", transcript_id="new")
    head = app.store.add_session(ses)
    live = app.store.add_node(head.id, "继续", status=PENDING, origin="terminal", session_id=ses.id)
    live.meta.update(live=True, started=100.25, waiting="busy", delivered=True)
    mgr.set_live(live.id, {"n": 1, "steps": [("say", "处理中")]})
    rows = [("继续", "继续", "上一轮", True, 100.25, None),
            ("继续", "继续", "下一轮", True, 123.50, None)]
    mgr._reconcile(ses, [], "idle", rows)
    mgr._reconcile(ses, [], "idle", rows)
    first, second = chain(app, ses)
    assert first is live and first.status == DONE and first.answer == "上一轮"
    assert live.id not in mgr.live and not live.meta.get("live") and not live.meta.get("waiting")
    assert second.parent == live.id and second.answer == "下一轮"
    assert (first.meta["tindex"], second.meta["tindex"], ses.tindex) == (0, 1, 1)


def test_catch_up_keeps_queue_and_live_turn_in_order(app, monkeypatch):
    from sdd.store import AgentSession, DONE, DRAFT, PENDING
    store, mgr = app.store, app.sessions
    ses = AgentSession("s", "psmux", "qa", "codex", transcript_id="tid", aligned="tid")
    head = store.add_session(ses)
    fork = store.add_node(head.id, "小问题", status=DONE, origin="fork")
    queued = store.add_node(head.id, "排队", status=DRAFT, session_id=ses.id)
    queued.meta.update(queue={"at": 1}, compose="修改中", home=[queued.x, queued.y])
    uses = []
    original = store.session_chain

    def tracked(sid):
        uses.append(sid)
        return original(sid)

    monkeypatch.setattr(store, "session_chain", tracked)
    rows = [(str(i), "继续", str(i), True, i, None) for i in range(200)]
    rows.append(("k", "正在问", "", False, 205, None))
    assert mgr._reconcile(ses, [], "busy", rows) == 201
    assert len(uses) < 20     # 同一批记录只遍历几次会话链
    nodes = chain(app, ses)
    live = nodes[-2]
    assert [n.meta["tindex"] for n in nodes[:-1]] == list(range(201))
    assert live.status == PENDING and live.meta["live"] and live.prompt == "正在问"
    assert nodes[-1] is queued and queued.parent == live.id and queued.meta["compose"] == "修改中"
    assert queued.x == queued.meta["home"][0] and queued.x > live.x
    assert nodes[0].y > fork.y and fork.parent == head.id
    rows[-1] = ("k", "正在问", "最后的结果", True, 205, None)
    assert mgr._reconcile(ses, [], "idle", rows) == 1
    assert mgr._reconcile(ses, [], "idle", rows) == 0
    assert live.status == DONE and live.answer == "最后的结果" and not live.meta.get("live")
    assert store.queue_of(ses.id) == [queued]


def test_deleted_turn_does_not_hide_a_later_identical_prompt(app, home):
    from sdd.store import AgentSession, Store
    store, mgr = app.store, app.sessions
    ses = AgentSession("s", "psmux", "qa", "claude", transcript_id="tid", aligned="tid")
    store.add_session(ses)
    rows = [("继续", "继续", "第一次", True), ("继续", "继续", "", False)]
    assert mgr._reconcile(ses, [], "busy", rows) == 2
    app.canvas.delete_node(chain(app, ses)[1].id)
    store.save()
    assert Store(str(home)).sessions["s"].skip_record(1, "继续")
    rows[1] = ("继续", "继续", "已删除", True)
    rows.append(("继续", "继续", "第三次", True))
    assert mgr._reconcile(ses, [], "idle", rows) == 1
    assert [n.answer for n in chain(app, ses)] == ["第一次", "第三次"]
    ses.aligned = ""
    assert mgr._reconcile(ses, [], "idle", rows) == 0
    assert [n.answer for n in chain(app, ses)] == ["第一次", "第三次"]


def test_catch_up_adopts_echoed_draft_between_terminal_questions(app):
    from sdd.store import AgentSession, DRAFT
    store, mgr = app.store, app.sessions
    ses = AgentSession("s", "psmux", "qa", "codex", transcript_id="tid", aligned="tid")
    head = store.add_session(ses)
    draft = store.add_node(head.id, "画布", ["img"], DRAFT, session_id=ses.id)
    draft.meta.update(sent_at=11.5, sent_prompt="画布", sent="画布")
    rows = [(q, q, "答" + q, True, 12 + i) for i, q in enumerate(["终端甲", "画布", "终端乙"])]
    assert mgr._reconcile(ses, [], "idle", rows) == 3
    nodes = chain(app, ses)
    assert [n.prompt for n in nodes] == ["终端甲", "画布", "终端乙"]
    assert nodes[1] is draft and draft.answer == "答画布" and draft.attachments[0].capture_id == "img"
    assert [n.meta["tindex"] for n in nodes] == [0, 1, 2]


# ---------------------------------------------------------------- 纯函数
def test_gray_spaces_in_the_composer_are_kept():
    from sdd import agentscreen as scr
    g = "\x1b[0;38;5;246m \x1b[0m"
    line = scr.parse_ansi(f"读取当前目录的{g}cycle-97b94582.txt。验收{g}97b94582")[0]
    assert line.visible() == "读取当前目录的 cycle-97b94582.txt。验收 97b94582"
    ph = scr.parse_ansi('❯ \x1b[2mTry "edit <filepath> to..."\x1b[0m')[0]
    assert ph.visible().strip() == "❯"                                   # 淡色占位提示照样去掉


def test_prompt_matching_is_by_full_text_not_by_position():
    from sdd import transcripts as tr
    assert tr.prompt_matches("第一行\n第二行  末尾", "第一行 ⏎ 第二行 末尾")     # psmux 压成一行
    assert not tr.prompt_matches("继续", "继续完成这个任务")
    assert not tr.prompt_matches("好", "好的")
    assert tr.prompt_matches("好", "好")
    assert tr.prompt_matches("请帮我看看这个报错是怎么来的", "请帮我看看这个报错是怎么来的\n\n[附图 1] /x/n1-1.png",
                             truncated=True)                           # 旧节点只存了用户写的文字
    assert not tr.prompt_matches("请看附图", "请看附图。\n\n[附图 1] /x/n1-1.png", truncated=True)   # 太短：不猜
    from sdd.sessions import record_index
    rec = tr.Transcript("claude", "", "x", turns=[tr.HTurn("终端里先问的完全不同的问题", "a", complete=True)])
    assert record_index(rec, "画布上的问题", 0) == -1                   # 不把别人的一轮数成我们的
    rec.turns.append(tr.HTurn("画布上的问题"))
    assert record_index(rec, "画布上的问题", 0) == 1


def test_claude_record_timestamps_are_parsed(tmp_path):
    from sdd import transcripts as tr
    p = tmp_path / "s.jsonl"
    p.write_text(json.dumps({"type": "user", "timestamp": "2026-11-27T08:00:01.500Z",
                             "message": {"role": "user", "content": "问"}}) + "\n", encoding="utf-8")
    t = tr.parse_claude(str(p)).turns[0]
    assert abs(t.ts - 1795766401.5) < 1e-3


# ---------------------------------------------------------------- 空闲画布：终端里发的轮次自己出现（不用点同步）
@tmux_only
def test_idle_canvas_picks_up_terminal_turns_by_itself(app, agent, cfg):
    mgr, head, ses = record_session(app, agent)
    mgr._timer.setInterval(200)
    ask_in_terminal(ses, agent, "终端里主动问的")
    assert wait_until(lambda: [n.prompt for n in chain(app, ses)] == ["终端里主动问的"], 15), \
        [n.prompt for n in chain(app, ses)]
    n = chain(app, ses)[0]
    assert wait_until(lambda: n.answer == "ECHO 终端里主动问的 | 附图 0", 10), (n.status, n.answer)


@tmux_only
def test_same_text_twice_in_terminal_gives_two_turns(app, agent, cfg):
    mgr, head, ses = record_session(app, agent)
    mgr._timer.setInterval(200)
    ask_in_terminal(ses, agent, "同一句话")
    time.sleep(0.3)
    ask_in_terminal(ses, agent, "同一句话")
    assert wait_until(lambda: len(chain(app, ses)) == 2, 15), [n.prompt for n in chain(app, ses)]
    assert [n.meta["tindex"] for n in chain(app, ses)] == [0, 1]
    mgr.check(ses.id)
    QTest.qWait(600)
    assert len(chain(app, ses)) == 2


# ---------------------------------------------------------------- 输入框的空格是灰色的：照样认得出、照样发
@tmux_only
def test_draft_with_gray_spaces_is_sent(app, agent, cfg, monkeypatch):
    from sdd.store import DONE
    monkeypatch.setenv("FAKE_AGENT_GRAY_SPACES", "1")
    mgr, head, ses = record_session(app, agent)
    q = "先写一句简短进度说明，再读取当前目录的 cycle-97b94582.txt。最后一条消息只回复文件里的编号。验收 97b94582"
    type_and_send(app.canvas, q)
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DONE, 20), (n.status, n.meta)
    assert [x["prompt"] for x in prompts(agent["log"])] == [q]


# ---------------------------------------------------------------- 画布以为没发出去，回车其实生效了：回答收回到草稿上
@tmux_only
def test_draft_that_was_actually_sent_gets_its_answer(app, agent, cfg, monkeypatch):
    from sdd.store import DONE, DRAFT
    monkeypatch.setenv("FAKE_AGENT_HIDE_DRAFT", "1")
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "屏幕上认不出来的问题")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DRAFT and n.meta.get("error"), 20), (n.status, n.meta)
    assert "直接在终端里按回车" in n.meta["error"]
    tm("send-keys", "-t", tgt(ses), "Enter")                               # 用户在终端里按了回车
    assert wait_until(lambda: prompts(agent["log"]), 10)
    time.sleep(0.3)
    ask_in_terminal(ses, agent, "之后在终端里接着问")
    time.sleep(0.3)
    mgr.check(ses.id)
    assert wait_until(lambda: n.status == DONE and len(chain(app, ses)) == 2, 10), \
        [(m.prompt, m.status) for m in chain(app, ses)]
    a, b = chain(app, ses)
    assert a is n and n.answer == "ECHO 屏幕上认不出来的问题 | 附图 0" and n.meta["tindex"] == 0
    assert b.prompt == "之后在终端里接着问" and b.origin == "terminal"


# ---------------------------------------------------------------- 0.5.2 / 0.5.3 留下的链：一次对齐，补全回答、合并草稿、补上漏掉的轮次
@tmux_only
def test_legacy_chain_is_aligned_once(app, agent, cfg):
    from sdd.store import DONE, DRAFT
    mgr, head, ses = record_session(app, agent)
    for q in ("第一问", "LONG 第二问", "漏掉的第三问", "第四问", "第五问带图"):
        ask_in_terminal(ses, agent, q)
        time.sleep(0.2)
    time.sleep(0.3)
    mgr.check(ses.id)
    assert wait_until(lambda: len(chain(app, ses)) == 5, 10)
    full = rec_turns(cfg, ses)
    one, two, three, four, five = chain(app, ses)
    # 变回旧版留下的样子：第二问是屏幕上读到的一截；第三问旧版没接上；第五问是 0.5.3 当成终端轮次接上的，
    # 链尾还留着当初那个"没送达"的草稿（其实送达了）
    two.answer = "ECHO LONG 第二问 | 长回答开始"
    for m in (one, two, four):
        m.origin = ""
        for k in ("tindex", "tid", "source"):
            m.meta.pop(k, None)
    four.parent = two.id
    app.store.nodes.pop(three.id)
    five.meta.pop("tid", None)
    draft = app.store.add_node(five.id, "第五问带图", (), DRAFT, session_id=ses.id)
    draft.meta.update({"sent_at": time.time() - 30, "key": "第五问带图", "delivered": False, "error": "没认出"})
    ses.aligned, ses.tindex = "", 3
    mgr.check(ses.id)
    assert wait_until(lambda: two.answer == full[1].answer, 10), two.answer[:60]
    assert wait_until(lambda: [m.prompt for m in chain(app, ses)] ==
                      ["第一问", "LONG 第二问", "漏掉的第三问", "第四问", "第五问带图"], 10), \
        [(m.prompt, m.status) for m in chain(app, ses)]
    tail = chain(app, ses)[-1]
    assert tail is draft and draft.status == DONE and draft.answer == "ECHO 第五问带图 | 附图 0"
    assert five.id not in app.store.nodes
    assert [m.meta["tindex"] for m in chain(app, ses)] == [0, 1, 2, 3, 4]
    assert ses.aligned == ses.transcript_id and ses.tindex == 4
    mgr.check(ses.id)
    QTest.qWait(600)
    assert len(chain(app, ses)) == 5


# ---------------------------------------------------------------- 等待出错（已送达）后，Agent 在记录里写完：回答收回到原节点
@tmux_only
def test_delivered_turn_that_failed_is_recovered(app, agent, cfg):
    from sdd.store import DONE, ERROR
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "等待中出错的一问")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DONE, 20)
    # 变成"已送达、但等待出错"的样子
    n.status, n.answer = ERROR, "**没有收到回答**：等待超时"
    n.meta["stopped"] = True
    ses.tindex = -1
    mgr.check(ses.id)
    assert wait_until(lambda: n.status == DONE and n.answer == "ECHO 等待中出错的一问 | 附图 0", 10), (n.status, n.answer)
    assert len(chain(app, ses)) == 1


# ---------------------------------------------------------------- 合成测试 B：同一条消息分几行写，thinking 那一行就带着 end_turn
def test_thinking_only_line_with_end_turn_is_not_the_end(tmp_path):
    from sdd import transcripts as tr
    p = tmp_path / "b.jsonl"

    def add(o):
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps(o, ensure_ascii=False) + "\n")
    add({"type": "user", "timestamp": "2026-11-27T08:00:00Z",
         "message": {"role": "user", "content": "虚构的一问：编号是多少？"}})
    add({"type": "assistant", "message": {"id": "M2", "role": "assistant", "stop_reason": "end_turn",
                                          "content": [{"type": "thinking", "thinking": "想一想"}]}})
    t = tr.load("claude", str(p))
    assert not t.turns[0].complete and t.turns[0].answer == ""
    time.sleep(0.02)
    add({"type": "assistant", "message": {"id": "M2", "role": "assistant", "stop_reason": "end_turn",
                                          "content": [{"type": "text", "text": "最终编号。"}]}})
    t = tr.load("claude", str(p))
    assert t.turns[0].complete and t.turns[0].answer == "最终编号。"


@tmux_only
def test_canvas_waits_for_text_after_thinking_line(app, agent, cfg, monkeypatch):
    from sdd.store import DONE
    monkeypatch.setenv("FAKE_AGENT_EARLY_IDLE", "1")
    monkeypatch.setenv("FAKE_AGENT_THINK_GAP", "2.5")
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "思考之后才写正文")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DONE, 25), (n.status, n.answer)
    assert n.answer == "ECHO 思考之后才写正文 | 附图 0"


# ---------------------------------------------------------------- 合成测试 A：终端里开始一轮，提问马上出现在链上
@tmux_only
def test_terminal_turn_shows_up_while_running(app, agent, cfg, monkeypatch):
    from sdd.store import DONE, PENDING
    monkeypatch.setenv("FAKE_AGENT_DELAY", "4")
    mgr, head, ses = record_session(app, agent)
    mgr._timer.setInterval(200)
    tm("send-keys", "-t", tgt(ses), "-l", "跑一会儿的演示任务")
    tm("send-keys", "-t", tgt(ses), "Enter")
    assert wait_until(lambda: len(chain(app, ses)) == 1, 3.5), [n.prompt for n in chain(app, ses)]
    n = chain(app, ses)[0]
    assert n.status == PENDING and n.meta.get("live") and n.prompt == "跑一会儿的演示任务"
    assert not prompts(agent["log"])                                    # 确实还没答完
    assert wait_until(lambda: n.status == DONE, 15), (n.status, n.answer)
    assert n.answer == "ECHO 跑一会儿的演示任务 | 附图 0" and "live" not in n.meta
    mgr.check(ses.id)
    QTest.qWait(600)
    assert len(chain(app, ses)) == 1
