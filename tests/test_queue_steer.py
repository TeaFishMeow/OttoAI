"""0.6.6：回答过程中的最新进展、排队发送、插话、锁定形态。
真实 tmux + 假 Claude（tests/fake_agent.py）；FAKE_AGENT_ASYNC=1 时假 Claude 在忙的时候照样收键盘（和真的一样）。"""
import os
import shutil
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from test_record_driven import cfg, record_session, rec_turns, tgt  # noqa: F401  (cfg 是 fixture)
from test_sessions_tmux import agent, prompts, screen, tm, type_and_send  # noqa: F401  (agent 是 fixture)
from test_ui import app, wait_until  # noqa: F401  (app 是 fixture)

needs_tmux = pytest.mark.skipif(not shutil.which("tmux") or os.name == "nt", reason="需要 tmux（POSIX）")


def asked(log):
    return [x["prompt"] for x in prompts(log) if "prompt" in x]


# ================================================================ 最新进展：答的时候看得到，答完收起来
@needs_tmux
def test_live_progress_then_collapsed_process(app, agent, cfg, monkeypatch):
    from sdd.store import DONE, PENDING
    monkeypatch.setenv("FAKE_AGENT_STEPS", "4")
    mgr, head, ses = record_session(app, agent)
    c = app.canvas
    type_and_send(c, "STEPS 看一下这几个文件")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == PENDING and len((mgr.live.get(n.id) or {}).get("steps") or []) >= 2, 15), \
        (n.status, mgr.live.get(n.id))
    it = c.items[n.id]
    assert it.running() and "步" in it.live_header()
    assert any("读 step" in t for _k, t in mgr.live[n.id]["steps"])
    assert wait_until(lambda: n.status == DONE, 25), (n.status, n.answer)
    assert n.id not in mgr.live                                     # 进行中的进展不留在内存里
    pr = n.meta.get("process") or {}
    assert pr.get("done") and pr.get("n", 0) >= 4 and pr.get("secs", 0) > 0
    assert ("tool", "读 step3.py") in [tuple(s) for s in pr["steps"]]
    assert n.answer == "ECHO STEPS 看一下这几个文件 | 附图 0"        # 结果只是最终回答
    assert it.process() and not it.show_process                    # 过程默认收起
    h0 = it.boundingRect().height()
    if it.mode == "open":
        it.toggle_process()
        assert it.show_process and it.boundingRect().height() > h0
        it.toggle_process()


# ================================================================ 排队：答完一条发一条，发出的那条就是下一轮
@needs_tmux
def test_queued_messages_go_out_in_order_after_the_answer(app, agent, cfg, monkeypatch):
    from sdd.store import DONE
    monkeypatch.setenv("FAKE_AGENT_STEPS", "3")
    mgr, head, ses = record_session(app, agent)
    c = app.canvas
    type_and_send(c, "STEPS 第一问")
    first = app.store.session_tail(ses.id)
    assert wait_until(lambda: first.meta.get("delivered"), 10)
    type_and_send(c, "第二问")
    type_and_send(c, "第三问")
    q = app.store.queue_of(ses.id)
    assert [x.prompt for x in q] == ["第二问", "第三问"]
    assert c.items[q[0].id]._status()[0].startswith("排队 #1") and c.items[q[1].id]._status()[0].startswith("排队 #2")
    from sdd import layout
    assert layout.resolve_mode(app.store, q[1], None) == "card"       # 排着的是小卡片，不占一大块
    assert asked(agent["log"]) == []                               # 第一问还没答完：什么都没往终端里打
    assert "第二问" not in screen(ses)
    assert wait_until(lambda: all(x.status == DONE for x in app.store.session_chain(ses.id)[1:]), 40), \
        [(x.prompt, x.status, x.meta.get("error")) for x in app.store.session_chain(ses.id)]
    chain = app.store.session_chain(ses.id)
    assert [x.prompt for x in chain[1:]] == ["STEPS 第一问", "第二问", "第三问"]
    assert [x.answer for x in chain[2:]] == ["ECHO 第二问 | 附图 0", "ECHO 第三问 | 附图 0"]
    assert asked(agent["log"]) == ["STEPS 第一问", "第二问", "第三问"]   # 每条只发一次，按顺序
    assert not app.store.queue_of(ses.id) and not any(x.meta.get("queue") for x in chain)


@needs_tmux
def test_queue_pauses_after_stop_waiting_and_resumes_on_request(app, agent, cfg, monkeypatch):
    from sdd.store import DONE
    monkeypatch.setenv("FAKE_AGENT_STEPS", "3")
    mgr, head, ses = record_session(app, agent)
    c = app.canvas
    type_and_send(c, "STEPS 会被停止等待")
    first = app.store.session_tail(ses.id)
    assert wait_until(lambda: first.meta.get("delivered"), 10)
    type_and_send(c, "排着的一问")
    queued = app.store.session_tail(ses.id)
    assert app.store.is_queued(queued)
    mgr.stop_waiting(first.id)
    assert ses.queue_paused
    assert "已暂停" in c.items[queued.id]._status()[0]
    assert wait_until(lambda: first.status == DONE, 25), (first.status, first.answer)   # 回答照样收回来
    QTest.qWait(2500)
    assert asked(agent["log"]) == ["STEPS 会被停止等待"] and app.store.is_queued(queued)    # 没有自己发出去
    mgr.resume_queue(ses.id)
    assert wait_until(lambda: queued.status == DONE, 25), (queued.status, queued.meta)
    assert asked(agent["log"]) == ["STEPS 会被停止等待", "排着的一问"]


@needs_tmux
def test_terminal_turn_is_inserted_before_the_queue(app, agent, cfg):
    from sdd.store import DONE, DRAFT
    mgr, head, ses = record_session(app, agent)
    q1 = app.store.add_node(head.id, "排着的 A", (), DRAFT, session_id=ses.id)
    q1.meta["queue"] = {"at": time.time()}
    q2 = app.store.add_node(q1.id, "排着的 B", (), DRAFT, session_id=ses.id)
    q2.meta["queue"] = {"at": time.time()}
    ses.queue_paused = "测试：先别发"
    app.canvas.sync()
    tm("send-keys", "-t", tgt(ses), "-l", "终端里自己问的")
    tm("send-keys", "-t", tgt(ses), "Enter")
    assert wait_until(lambda: any(x.get("prompt") == "终端里自己问的" for x in prompts(agent["log"])), 10)
    assert wait_until(lambda: len(app.store.session_chain(ses.id)) == 4
                      and app.store.session_chain(ses.id)[1].status == DONE, 15), \
        [(x.prompt, x.status) for x in app.store.session_chain(ses.id)]
    chain = app.store.session_chain(ses.id)
    assert [x.prompt for x in chain[1:]] == ["终端里自己问的", "排着的 A", "排着的 B"]
    assert chain[1].origin == "terminal" and app.store.queue_of(ses.id) == [q1, q2]
    QTest.qWait(800)
    assert asked(agent["log"]) == ["终端里自己问的"]                   # 暂停着：排着的没发


def test_queue_store_helpers_and_menu_actions(app):
    from sdd.store import DONE, DRAFT, PENDING, AgentSession
    st = app.store
    ses = AgentSession("s-q", "tmux", "w", "claude", "0", "0", "%1", "")
    head = st.add_session(ses)
    a = st.add_node(head.id, "答完的", (), DONE, answer="x", session_id=ses.id)
    b = st.add_node(a.id, "进行中", (), PENDING, session_id=ses.id)
    q = []
    prev = b
    for t in ("一", "二", "三"):
        prev = st.add_node(prev.id, t, (), DRAFT, session_id=ses.id)
        prev.meta["queue"] = {"at": 0}
        q.append(prev)
    assert st.pending_block(ses.id) == q and st.queue_of(ses.id) == q and st.settled_tail(ses.id) is b
    c = app.canvas
    c.sync()
    c.move_queued(q[0].id, 1)
    assert [x.prompt for x in st.queue_of(ses.id)] == ["二", "一", "三"]        # 只换内容，链不动
    assert [x.id for x in st.session_chain(ses.id)[3:]] == [x.id for x in q]
    c.delete_node(q[1].id)                                                      # 取消排队：只拿掉这一条
    assert [x.prompt for x in st.queue_of(ses.id)] == ["二", "三"] and q[2].parent == q[0].id
    c.delete_node(b.id)                                                         # 删掉进行中的那一轮：排着的留下
    assert [x.prompt for x in st.queue_of(ses.id)] == ["二", "三"] and q[0].parent == a.id
    # 选中排着的那条按回车 = 改它的文字，不新建
    c.select(q[0].id)
    c.send_to_session(q[0], "二（改过）")
    assert [x.prompt for x in st.queue_of(ses.id)] == ["二（改过）", "三"]


def test_terminal_drafts_follow_the_session_and_queue_edits_follow_the_message(app, monkeypatch):
    from sdd.store import DONE, DRAFT, AgentSession
    st, c, mgr = app.store, app.canvas, app.sessions
    c.show_canvas()
    ses = AgentSession("s-a", "tmux", "alpha", "claude", "0", "0", "%1")
    head = st.add_session(ses)
    other = st.add_session(AgentSession("s-b", "tmux", "beta", "claude", "0", "0", "%2"))
    a = st.add_node(head.id, "上次", (), DONE, answer="x", session_id=ses.id)
    q = st.add_node(a.id, "排队", (), DRAFT, session_id=ses.id)
    q.meta["queue"] = {"at": 0}
    c.sync()
    c.select(a.id, frame=False)
    edit = c.composer.edit
    edit.setPlainText("接到 alpha 链尾")
    c.select(other.id, frame=False)
    assert not edit.toPlainText()
    edit.setPlainText("接到 beta 链尾")
    c.select(head.id, frame=False)
    assert edit.toPlainText() == "接到 alpha 链尾"
    c.select(q.id, frame=False)
    assert edit.toPlainText() == q.prompt
    assert c.composer.b_send.text() == "保存" and not c.composer.steering
    edit.setPlainText("/btw 正在修改")
    sent = []
    monkeypatch.setattr(mgr, "submit", sent.append)
    monkeypatch.setattr(mgr, "QUEUE_IDLE_CHECKS", 1)
    mgr._dispatch(ses, "idle")
    assert not sent and q.prompt == "排队"
    c.on_send(edit.toPlainText())
    mgr._dispatch(ses, "idle")
    assert sent == [q] and q.prompt == "/btw 正在修改"
    c.select(a.id, frame=False)
    assert edit.toPlainText() == "接到 alpha 链尾"
    c.select(other.id, frame=False)
    assert edit.toPlainText() == "接到 beta 链尾"


def test_image_queue_next_message_and_empty_edit_do_not_overwrite(app, monkeypatch):
    from sdd.store import DONE, DRAFT, PENDING, AgentSession
    st, c, mgr = app.store, app.canvas, app.sessions
    c.show_canvas()
    ses = AgentSession("images", "psmux", "isolated", "claude", "0", "0", "%1")
    head = st.add_session(ses)
    running = st.add_node(head.id, "进行中", (), PENDING, session_id=ses.id)
    photo = st.add_node(running.id, "", ["test-image"], DRAFT, session_id=ses.id)
    monkeypatch.setattr(mgr, "check", lambda *_: None)
    monkeypatch.setattr(mgr, "steer_block", lambda *_: "")
    c.sync()
    c.select(photo.id, frame=False)
    edit = c.composer.edit
    for text in ("看这张图", "然后呢？"):
        assert c.composer.b_send.text() == "排队"
        edit.setPlainText(text)
        QTest.keyClick(edit, Qt.Key_Return)
        assert c.selected_id == running.id and not edit.toPlainText()
    first, second = st.queue_of(ses.id)
    assert first is photo and photo.prompt == "看这张图" and second.prompt == "然后呢？"
    assert photo.attachments[0].capture_id == "test-image"

    edit.setPlainText("后面的草稿")
    c.select(first.id, frame=False)
    edit.clear()
    running.status = DONE
    sent = []
    monkeypatch.setattr(mgr, "submit", sent.append)
    monkeypatch.setattr(mgr, "QUEUE_IDLE_CHECKS", 1)
    mgr.active = False
    mgr._dispatch(ses, "idle")
    assert not sent and not mgr._timer.isActive()
    c.select(second.id, frame=False)
    c.select(first.id, frame=False)
    assert not edit.toPlainText() and first.prompt == "看这张图"
    c.composer.b_revert.click()
    assert c.selected_id == running.id and edit.toPlainText() == "后面的草稿"
    assert "compose" not in first.meta and first.prompt == "看这张图"
    mgr._dispatch(ses, "idle")
    assert sent == [first]


def test_hidden_session_polling_only_runs_for_an_active_queue(app, monkeypatch):
    from sdd.store import AgentSession, DRAFT
    mgr, st = app.sessions, app.store
    mgr.active = False
    ses = AgentSession("s-q", "tmux", "test", "claude", "0", "0", "%1")
    head = st.add_session(ses)
    assert not mgr._timer.isActive()
    mgr.active = True
    assert mgr._timer.isActive()
    mgr.active = False
    assert not mgr._timer.isActive()
    q = st.add_node(head.id, "队首", (), DRAFT, session_id=ses.id)
    q.meta["queue"] = {"at": 0}
    st.changed("node", q)
    assert mgr._timer.isActive()
    mgr.pause_queue(ses.id, "暂停")
    assert not mgr._timer.isActive()
    monkeypatch.setattr(mgr, "check", lambda _: None)
    mgr.resume_queue(ses.id)
    assert mgr._timer.isActive()
    st.delete_subtree(q.id)
    assert not mgr._timer.isActive()


# ================================================================ 插话：只用 tmux，有任何不对就不按回车
@needs_tmux
def test_steer_goes_into_the_running_turn(app, agent, cfg, monkeypatch):
    from sdd.store import DONE
    monkeypatch.setenv("FAKE_AGENT_ASYNC", "1")
    monkeypatch.setenv("FAKE_AGENT_STEPS", "8")
    mgr, head, ses = record_session(app, agent)
    c = app.canvas
    type_and_send(c, "STEPS 修一下测试")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: (mgr.live.get(n.id) or {}).get("n", 0) >= 1, 15), mgr.live.get(n.id)
    c.select(n.id)
    assert c.composer.steering and c.composer.b_steer.isEnabled(), c.composer.b_steer.toolTip()
    c.composer.edit.setPlainText("顺便把 README 也改了")
    QTest.keyClick(c.composer.edit, Qt.Key_Return, Qt.ControlModifier)
    assert wait_until(lambda: n.meta.get("steers"), 15), n.meta
    assert n.meta["steers"][0]["text"] == "顺便把 README 也改了" and n.meta["steers"][0]["how"] == "record"
    assert wait_until(lambda: n.status == DONE, 30), (n.status, n.answer)
    log = prompts(agent["log"])
    assert {"steer": "顺便把 README 也改了"} in log and asked(agent["log"]) == ["STEPS 修一下测试"]
    assert len(app.store.session_chain(ses.id)) == 2                  # 插话不新建节点
    assert rec_turns(cfg, ses)[0].steers == ["顺便把 README 也改了"]
    assert "顺便把 README 也改了" in (n.meta.get("process") or {}).get("steers", [])


@needs_tmux
def test_steer_never_touches_text_the_user_is_typing_in_the_terminal(app, agent, cfg, monkeypatch):
    from sdd.store import DONE
    monkeypatch.setenv("FAKE_AGENT_ASYNC", "1")
    monkeypatch.setenv("FAKE_AGENT_STEPS", "6")
    mgr, head, ses = record_session(app, agent)
    c = app.canvas
    type_and_send(c, "STEPS 长一点的活")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: (mgr.live.get(n.id) or {}).get("n", 0) >= 1, 15)
    tm("send-keys", "-t", tgt(ses), "-l", "我自己打了一半")
    QTest.qWait(400)
    got = []
    mgr.steer(ses.id, "插一句", fail=lambda why, st: got.append((why, st)))
    assert wait_until(lambda: got, 10)
    assert got[0][1] == "draft" and "已经有字" in got[0][0]
    assert "插一句" not in screen(ses) and "我自己打了一半" in screen(ses)
    assert not any("enqueue" in x for x in prompts(agent["log"]))
    tm("send-keys", "-t", tgt(ses), "C-u")
    assert wait_until(lambda: n.status == DONE, 30)
    assert not n.meta.get("steers")


@needs_tmux
def test_steer_refused_while_waiting_for_approval(app, agent, cfg, monkeypatch):
    from sdd.store import PENDING
    monkeypatch.setenv("FAKE_AGENT_ASYNC", "1")
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "APPROVE 要确认的操作")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: "Do you want to proceed" in screen(ses), 10)
    got = []
    mgr.steer(ses.id, "1", fail=lambda why, st: got.append(st))        # 一个数字：要是打进去就等于"同意"
    assert wait_until(lambda: got, 10) and got[0] == "approval"
    QTest.qWait(500)
    assert not any("approval" in x for x in prompts(agent["log"]))     # 确认框没有被我们回答
    assert n.status == PENDING
    tm("send-keys", "-t", tgt(ses), "2")                               # 用户自己在终端里选
    from sdd.store import DONE
    assert wait_until(lambda: n.status == DONE, 20)                    # 等这一轮收完，不留后台任务
    assert [x for x in prompts(agent["log"]) if "approval" in x] == [{"approval": "2"}]


def test_psmux_steer_uses_send_paste_in_one_call_and_rejects_slash_commands(app):
    """Windows 回测：psmux 3.4.0 接受 `send-paste -t 窗格 <UTF-8 Base64>`，整段一次放进输入框。
    插话在 psmux 上也可用，但只用这一种方式；不支持就报原因，绝不退回逐字输入。"""
    import base64
    from sdd import sessions
    from sdd.mux import Mux, MuxError, PaneInfo
    assert not sessions.steer_unsupported("psmux") and not sessions.steer_unsupported("tmux")
    m = Mux("psmux", exe="psmux.exe")
    calls = []
    m.run = lambda *a, **k: calls.append(a) or ""
    p = PaneInfo("w", "0", "0", "%1", 1, "claude", False, True)
    sent = m.paste_whole(p, "改用编号 B-17\n别动 store.py")
    assert len(calls) == 1 and calls[0][:3] == ("send-paste", "-t", m.qualified("w", "0", "0"))
    assert base64.b64decode(calls[0][3]).decode("utf-8") == sent == "改用编号 B-17 ⏎ 别动 store.py"
    assert not any(c[0] == "send-keys" for c in calls)

    def no_cmd(*a, **k):
        calls.append(a)
        raise MuxError("unknown command: send-paste")
    m.run = no_cmd
    calls.clear()
    with pytest.raises(MuxError):
        m.paste_whole(p, "x")
    assert [c[0] for c in calls] == ["send-paste"]                    # 失败了也没有逐字输入

    from sdd.store import PENDING, AgentSession
    st = app.store
    ses = AgentSession("s-p", "psmux", "w", "claude", "0", "0", "%1", "")
    head = st.add_session(ses)
    st.add_node(head.id, "进行中", (), PENDING, session_id=ses.id)
    mgr = app.sessions
    assert mgr.steer_block(ses.id) == ""                              # psmux 上插话按钮可用
    mgr._no_whole_paste.add(ses.id)
    assert "send-paste" in mgr.steer_block(ses.id)                    # 旧版 psmux 试过不行：灰掉并说明
    mgr._no_whole_paste.discard(ses.id)
    got = []
    assert not mgr.steer(ses.id, "/clear", fail=lambda why, s: got.append(why)) and "斜杠" in got[0]


def test_gray_prompt_while_busy_still_reads_the_pasted_steer():
    """Windows 画布回执：Claude 忙时提示符是灰的，插话的字已经在输入框里，读屏却是 busy、has_input、draft=""，
    5 秒后"没认出内容"不按回车。下面就是回执里那一行（ANSI 原样）。"""
    from sdd import agentscreen as scr
    rule = "─" * 60
    line = "\x1b[0;38;5;246m❯ \x1b[0m把本轮最终编号改为 MID-1afc7b8，仍只回复编号。\x1b[0m"
    raw = "\n".join(["> 给我一个编号", "", "⏺ Bash(sleep 20)", "", "✻ Running… (esc to interrupt)", rule, line, rule,
                     "  ? for shortcuts"])
    s = scr.parse(raw, "claude", cursor=(48, 6))
    assert s.state == "busy" and s.has_input
    assert s.draft == "把本轮最终编号改为 MID-1afc7b8，仍只回复编号。"
    from sdd.sessions import _is_ours
    assert _is_ours(s.draft, "把本轮最终编号改为 MID-1afc7b8，仍只回复编号。")
    # 灰色的占位提示仍然不算草稿
    idle = "\n".join(["✻ Running… (esc to interrupt)", rule, '\x1b[0;38;5;246m❯ \x1b[2mTry "edit <filepath> to..."\x1b[0m', rule])
    s2 = scr.parse(idle, "claude")
    assert s2.state == "busy" and s2.draft == ""


def test_busy_is_still_seen_when_a_long_paste_pushes_the_status_line_up():
    """Windows 回执：Claude 工具还在跑、输入框里已经粘贴了字，旧 screen_of 判成空闲。"""
    from sdd import agentscreen as scr
    rule = "─" * 60
    body = ["> 修一下测试", "", "⏺ Bash(pytest -q)", "  ⎿  Running…", "",
            "✻ Running… (12s · ↓ 300 tokens · esc to interrupt)", rule]
    long_draft = ["❯ " + "改用编号 B-17，" * 6] + ["  " + "并且把结论写进 README，" * 5 for _ in range(14)]
    s = scr.parse("\n".join(body + long_draft + [rule, "  ? for shortcuts"]), "claude")
    assert s.state == "busy" and s.has_input and s.draft.startswith("改用编号 B-17")
    s2 = scr.parse("\n".join(["> 修一下测试", "", "⏺ 好了。", "", "✻ Worked for 12s", rule, "❯ 下一问", rule]), "claude")
    assert s2.state == "draft"                                        # 答完的那一行不算忙


# ================================================================ 锁定形态：整理时只改位置
def test_locked_form_survives_tidy_and_still_opens_on_click(app):
    from sdd import layout
    from sdd.store import DONE, DRAFT
    st, c = app.store, app.canvas
    root = st.add_node(None, "根", (), DONE, answer="a")
    mid = st.add_node(root.id, "中间", (), DONE, answer="b")
    leaf = st.add_node(mid.id, "末尾", (), DONE, answer="c")
    c.show_canvas()
    c.sync()
    assert layout.rest_mode(st, mid) == "dot"
    c.lock_forms([mid.id], True)
    assert mid.mode == "dot" and layout.is_locked(mid)
    root.mode = "open"
    c.tidy("scale")                                                   # 整理并重设形态
    assert mid.mode == "dot" and layout.is_locked(mid) and root.mode == "auto"
    c.active_id = mid.id
    assert layout.resolve_mode(st, mid, mid.id) == "open"             # 点它照样临时展开
    assert layout.resolve_mode(st, mid, leaf.id) == "dot"             # 点别处回到锁定的形态
    c._set_mode(mid, "card")
    assert mid.mode == "card" and layout.is_locked(mid)               # 锁着也能换成别的形态
    c._set_mode(mid, "auto")
    assert not layout.is_locked(mid)                                  # 自动 = 解锁
    d = st.add_node(leaf.id, "", (), DRAFT)
    c.sync()
    c.lock_forms([d.id], True)
    assert not d.meta.get("form_locked")                              # 草稿不能锁
