"""0.5.3：送达、结束、回答都以 Agent 自己写的会话记录为准；用户在终端里滚动时不往里按键。

Windows 0.5.2 现场：记录 26 轮、屏幕只解析出 1 轮、最终文字 0 字；一个"完成"的节点 300 字，记录里那一轮 5186 字；
输入框里留着一个没发出去的问题。用户会一边用画布一边在终端里滚动。
这里用真实 tmux + 假 Claude（tests/fake_agent.py，会像真的一样写记录和 pid 文件）复现每一种情况。"""
import json
import os
import shutil
import time
import uuid

import pytest
from PySide6.QtTest import QTest

from test_sessions_tmux import SOCK, agent, prompts, screen, tm, type_and_send  # noqa: F401  (agent 是 fixture)
from test_ui import app, wait_until  # noqa: F401  (app 是 fixture)

pytestmark = pytest.mark.skipif(not shutil.which("tmux") or os.name == "nt", reason="需要 tmux（POSIX）")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    d = tmp_path / "claude-cfg"
    d.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(d))      # 假 Agent 和产品都读这里（tmux 服务器在测试里才启动）
    return d


def record_session(app, agent, name="rec"):
    mgr = app.sessions
    mgr.poll = 0.1
    sid = str(uuid.uuid4())
    head = mgr.create("claude", agent["work"], name=name, socket=SOCK, command=[agent["path"], "--session-id", sid])
    app.canvas.show_canvas()
    app.canvas.place_session_head(head)
    ses = app.store.sessions[head.session_id]
    assert ses.transcript_id == sid
    mgr.check(ses.id)
    assert wait_until(lambda: ses.state == "idle", 15), (ses.state, ses.state_detail)
    return mgr, head, ses


def rec_turns(cfg, ses):
    from sdd import transcripts
    path = transcripts.locate("claude", ses.transcript_id)
    return transcripts.parse_claude(path).turns if path else []


def tgt(ses):
    return f"={ses.session}:{ses.window}.{ses.pane}"


# ---------------------------------------------------------------- 回答取自记录：长回答完整，不是屏幕上的一截
def test_long_answer_comes_whole_from_the_record(app, agent, cfg):
    from sdd.store import DONE
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "LONG 讲讲这个")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DONE, 20), (n.status, n.answer, n.meta)
    full = rec_turns(cfg, ses)[0].answer
    assert len(full) > 3000 and n.answer == full                     # 和记录里的最终回答一字不差
    assert "中间解说" not in n.answer and n.meta["source"] == "record" and n.meta["tindex"] == 0
    # 读屏只能读到开头（顶格行处断开）：这正是旧版"节点 300 字、记录 5186 字"的样子
    from sdd import agentscreen as scr
    s = scr.parse(tm("capture-pane", "-p", "-e", "-J", "-S", "-2000", "-t", tgt(ses)), "claude")
    assert len(s.turns[-1].final()) < 100


# ---------------------------------------------------------------- 用户在终端里滚动：等他退出，不往复制模式里按键
def test_waits_while_user_scrolls_the_terminal(app, agent, cfg):
    from sdd.store import DONE
    mgr, head, ses = record_session(app, agent)
    tm("copy-mode", "-t", tgt(ses))                                   # 用户在终端里往上翻
    type_and_send(app.canvas, "滚动时发的问题")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.meta.get("waiting") == "scrolling", 10), n.meta
    QTest.qWait(1500)
    assert prompts(agent["log"]) == [] and "滚动时发的问题" not in screen(ses)   # 什么都没按进去
    tm("send-keys", "-t", tgt(ses), "-X", "cancel")                   # 用户退出滚动
    assert wait_until(lambda: n.status == DONE, 20), (n.status, n.answer)
    assert n.answer == "ECHO 滚动时发的问题 | 附图 0"
    assert [x["prompt"] for x in prompts(agent["log"])] == ["滚动时发的问题"]


# ---------------------------------------------------------------- 回车被吞：再按一次；仍不行就说"还在输入框里"，不假装在等
def test_lost_enter_is_retried_once(app, agent, cfg, monkeypatch):
    from sdd.store import DONE
    monkeypatch.setenv("FAKE_AGENT_DROP_ENTER", "1")
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "第一次回车会丢")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DONE, 25), (n.status, n.answer, n.meta)
    assert n.answer == "ECHO 第一次回车会丢 | 附图 0"
    assert len(prompts(agent["log"])) == 1                            # 只发出去一次


def test_enter_that_never_lands_is_reported_not_sent(app, agent, cfg, monkeypatch):
    from sdd.store import DRAFT
    monkeypatch.setenv("FAKE_AGENT_DROP_ENTER", "9")
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "回车一直不生效")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DRAFT and n.meta.get("error"), 30), (n.status, n.meta)
    assert "还没发出去" in n.meta["error"] and not n.meta.get("delivered")
    assert prompts(agent["log"]) == []


# ---------------------------------------------------------------- 屏幕被整屏重画清空：终端里的轮次仍从记录接上
def test_terminal_turns_sync_from_record_after_redraw(app, agent, cfg):
    from sdd.store import DONE
    mgr, head, ses = record_session(app, agent)
    for q in ("终端里第一问", "LONG 终端里第二问"):
        tm("send-keys", "-t", tgt(ses), "-l", q)
        tm("send-keys", "-t", tgt(ses), "Enter")
        assert wait_until(lambda q=q: any(x.get("prompt") == q for x in prompts(agent["log"])), 10)
    time.sleep(0.4)
    tm("send-keys", "-t", tgt(ses), "C-l")                            # 重画：屏幕上一轮都不剩
    tm("clear-history", "-t", tgt(ses))
    time.sleep(0.4)
    mgr.check(ses.id)
    assert wait_until(lambda: len(app.store.session_chain(ses.id)) == 3
                      and all(n.status == DONE for n in app.store.session_chain(ses.id)), 10), \
        [(n.prompt, n.status) for n in app.store.session_chain(ses.id)]
    a, b = app.store.session_chain(ses.id)[1:]
    assert (a.prompt, a.answer, a.origin) == ("终端里第一问", "ECHO 终端里第一问 | 附图 0", "terminal")
    assert b.answer == rec_turns(cfg, ses)[1].answer and len(b.answer) > 3000 and b.status == DONE
    mgr.check(ses.id)
    QTest.qWait(500)
    assert len(app.store.session_chain(ses.id)) == 3                  # 不重复


# ---------------------------------------------------------------- /clear 换了一段对话：跟着 pid 文件换记录
def test_clear_switches_record_and_keeps_following(app, agent, cfg):
    from sdd.store import DONE
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "清屏之前")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DONE, 20)
    first = ses.transcript_id
    tm("send-keys", "-t", tgt(ses), "-l", "/clear")
    tm("send-keys", "-t", tgt(ses), "Enter")
    time.sleep(0.5)
    tm("send-keys", "-t", tgt(ses), "-l", "清屏之后在终端里问")
    tm("send-keys", "-t", tgt(ses), "Enter")
    assert wait_until(lambda: any(x.get("prompt") == "清屏之后在终端里问" for x in prompts(agent["log"])), 10)
    time.sleep(0.4)
    mgr.check(ses.id)
    assert wait_until(lambda: app.store.session_tail(ses.id).prompt == "清屏之后在终端里问"
                      and app.store.session_tail(ses.id).status == DONE, 10)
    assert ses.transcript_id != first
    t = app.store.session_tail(ses.id)
    assert t.status == DONE and t.answer == "ECHO 清屏之后在终端里问 | 附图 0"
    type_and_send(app.canvas, "画布上接着问")                          # 之后画布发的也按新记录收
    m = app.store.session_tail(ses.id)
    assert wait_until(lambda: m.status == DONE, 20) and m.meta.get("source") == "record"
    assert m.answer == "ECHO 画布上接着问 | 附图 0"


def test_clear_then_send_from_canvas_before_next_poll(app, agent, cfg):
    """同一个 Claude 进程已经换了记录，画布还没有收到这次变化。"""
    from sdd.sessions import claude_pid_session
    from sdd.store import DONE
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "继续")
    first = app.store.session_tail(ses.id)
    assert wait_until(lambda: first.status == DONE, 10)
    original = ses.transcript_id
    mgr.active = False
    tm("send-keys", "-t", tgt(ses), "-l", "/clear")
    tm("send-keys", "-t", tgt(ses), "Enter")
    ident = {"pid": ses.agent_pid, "started": ses.agent_started}
    assert wait_until(lambda: claude_pid_session(ident) not in ("", original), 5)
    assert ses.transcript_id == original
    type_and_send(app.canvas, "继续")
    second = app.store.session_tail(ses.id)
    assert wait_until(lambda: second.status == DONE, 8), (second.status, second.meta)
    assert ses.transcript_id == claude_pid_session(ident)
    assert (first.meta["tid"], second.meta["tid"]) == (original, ses.transcript_id)
    assert first.meta["tindex"] == second.meta["tindex"] == ses.tindex == 0
    assert [n.id for n in app.store.session_chain(ses.id)] == [head.id, first.id, second.id]
    assert [t.prompt for t in rec_turns(cfg, ses)] == ["继续"]


# ---------------------------------------------------------------- 旧版（按屏幕读）的链：第一次绑定记录时补全回答
def test_old_screen_read_chain_is_repaired_from_record(app, agent, cfg):
    from sdd.store import DONE
    mgr, head, ses = record_session(app, agent)
    type_and_send(app.canvas, "LONG 旧版读成一截的问题")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DONE, 20)
    full = n.answer
    # 变回 0.5.2 的样子：没有绑定记录，节点里是屏幕上读到的那一截
    n.answer = "ECHO LONG 旧版读成一截的问题 | 长回答开始"
    for k in ("source", "tindex"):
        n.meta.pop(k, None)
    ses.transcript_id, ses.tindex = "", -1
    mgr.check(ses.id)
    assert wait_until(lambda: n.answer == full, 10), n.answer[:80]
    assert n.meta["screen_answer"].endswith("长回答开始") and n.meta["tindex"] == 0 and ses.tindex == 0
    mgr.check(ses.id)
    QTest.qWait(500)
    assert len(app.store.session_chain(ses.id)) == 2


# ---------------------------------------------------------------- 接入外面开的会话：按 pid 文件绑定记录，已有轮次不倒进来
def test_attach_binds_record_by_pid(app, agent, cfg):
    sid = str(uuid.uuid4())
    tm("new-session", "-d", "-s", "outside", "-x", "160", "-y", "48", "-c", agent["work"],
       agent["path"], "--session-id", sid)
    t = "=outside:0.0"
    for q in ("外面问的一", "外面问的二"):
        assert wait_until(lambda: "for shortcuts" in tm("capture-pane", "-p", "-t", t), 10)
        tm("send-keys", "-t", t, "-l", q)
        tm("send-keys", "-t", t, "Enter")
        assert wait_until(lambda q=q: any(x.get("prompt") == q for x in prompts(agent["log"])), 10)
    time.sleep(0.4)
    mgr = app.sessions
    mgr.poll = 0.1
    head = mgr.attach("outside", socket=SOCK)
    ses = app.store.sessions[head.session_id]
    assert ses.transcript_id == sid and ses.tindex == 1 and ses.attached_turns == 2
    res = mgr.history("outside", "0.0", SOCK)
    assert res["existing"] and [q for q, _a in res["rows"]] == ["外面问的一", "外面问的二"]
