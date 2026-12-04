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
