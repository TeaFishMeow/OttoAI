"""Agent 会话：进程身份与 psmux 多行输入（真实 tmux + tests/fake_agent.py）。

Windows 回执 1：关掉专用会话、用同名重新启动 Codex 后，窗口 / 窗格号 / pane_id 全部重复，只有进程 PID 变了，
  旧节点保存的身份在发送前 resolve 仍然判为可用。→ 身份里加上进程（窗格进程 PID、Agent 进程 PID + 启动时间）。
Windows 回执 2：多行问题作为单行抵达终端，换行丢了。→ psmux 上逐行输入、行间 Ctrl+J（先在空输入框上确认可用），
  不可用时压成一行并在换行处标 ⏎。psmux 的输入路径在这里用 tmux 跑（Mux("psmux", tmux)）。
"""
import os
import shutil
import subprocess
import time

import pytest
from PySide6.QtWidgets import QMenu

from test_sessions_tmux import SOCK, agent, new_session, prompts, tm, type_and_send  # noqa: F401
from test_ui import app, wait_until  # noqa: F401

pytestmark = pytest.mark.skipif(not shutil.which("tmux") or os.name == "nt", reason="需要 tmux（POSIX）")


def test_recreated_session_with_same_ids_is_not_the_same_agent(app, agent, tmp_path):
    from sdd.store import DONE, DRAFT
    mgr, head, ses = new_session(app, agent)
    c = app.canvas
    type_and_send(c, "原来的进程")
    t1 = app.store.session_tail(ses.id)
    assert wait_until(lambda: t1.status == DONE, 20)
    old_pid, old_ids = ses.agent_pid, (ses.window, ses.pane, ses.pane_id)
    assert old_pid and ses.agent_started and ses.pane_pid

    # 关掉整个服务器，用同名、同目录重新启动（新的 Agent 写另一个日志，便于确认它什么都没收到）
    tm("kill-server", check=False)
    log2 = tmp_path / "agent2.log"
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    env["FAKE_AGENT_LOG"] = str(log2)
    subprocess.run(["tmux", "-L", SOCK, "new-session", "-d", "-s", ses.session, "-c", agent["work"],
                    "-x", "160", "-y", "48", agent["path"]], check=True, env=env)
    time.sleep(0.8)
    out = tm("list-panes", "-s", "-t", "=" + ses.session, "-F", "#{window_index} #{pane_index} #{pane_id}").split()
    assert tuple(out) == old_ids                       # 和回执一样：标识全部重复

    mgr.check(ses.id)
    assert wait_until(lambda: ses.state == "replaced", 10), (ses.state, ses.state_detail)
    assert "进程换了" in ses.state_detail
    # 发送被拒绝：节点回到草稿，新的 Agent 什么都没收到
    type_and_send(c, "不该送到新进程")
    d = app.store.session_tail(ses.id)
    assert wait_until(lambda: d.status == DRAFT and d.meta.get("error"), 10), (d.status, d.meta)
    assert "进程换了" in d.meta["error"]
    assert prompts(log2) == []

    # 右键菜单给出两个选择
    m = QMenu()
    c._session_menu_items(m, {}, head)
    names = [a.objectName() for a in m.actions()]
    assert "sdd-session-attach-new" in names and "sdd-session-rebind" in names

    # 选"接成新的一条链"：新链头放在旧链头下方；旧链保留且仍然不能发送
    c.attach_replacement(ses.id)
    assert wait_until(lambda: len(app.store.sessions) == 2, 10)
    new = next(s for s in app.store.sessions.values() if s.id != ses.id)
    assert new.agent_pid != old_pid and (new.window, new.pane, new.pane_id) == old_ids
    assert app.store.nodes[new.root].y > app.store.nodes[head.id].y
    mgr.check(new.id)
    assert wait_until(lambda: new.state == "idle", 10)
    c.select(new.root, frame=False)
    type_and_send(c, "新链的第一轮")
    n2 = app.store.session_tail(new.id)
    assert wait_until(lambda: n2.status == DONE, 20), (n2.status, n2.answer)
    assert prompts(log2) == [{"prompt": "新链的第一轮"}]
    # 同一个新进程不能再"确认"接回旧链（那样两条链会往同一个 Agent 里输入）
    errs = []
    mgr.rebind(ses.id, fail=errs.append)
    assert wait_until(lambda: errs, 10) and "另一条链" in errs[0]
    assert ses.state == "replaced"


def test_rebind_after_user_confirms_same_conversation(app, agent):
    from sdd.store import DONE
    mgr, head, ses = new_session(app, agent)
    c = app.canvas
    old = ses.agent_pid
    # 例如用户在终端里重启了 Agent 并 resume 了原来的对话
    tm("respawn-pane", "-k", "-t", f"={ses.session}:{ses.window}.{ses.pane}", agent["path"])
    time.sleep(0.8)
    mgr.check(ses.id)
    assert wait_until(lambda: ses.state == "replaced", 10), (ses.state, ses.state_detail)
    done = []
    mgr.rebind(ses.id, done=done.append)
    assert wait_until(lambda: done, 10) and ses.state == "idle" and ses.agent_pid != old
    c.select(head.id, frame=False)
    type_and_send(c, "继续这条链")
    t = app.store.session_tail(ses.id)
    assert wait_until(lambda: t.status == DONE, 20), (t.status, t.answer, t.meta)
    assert t.parent == head.id and prompts(agent["log"])[-1] == {"prompt": "继续这条链"}


@pytest.mark.parametrize("no_cj", [False, True])
def test_psmux_multiline_keeps_line_breaks(agent, monkeypatch, no_cj):
    from sdd.mux import Mux, agent_identity
    from sdd.sessions import send_and_wait
    if no_cj:
        monkeypatch.setenv("FAKE_AGENT_NO_CJ", "1")
    mux = Mux("psmux", shutil.which("tmux"), SOCK)
    p = mux.new_session("ml", agent["work"], [agent["path"]], 160, 48)
    time.sleep(0.8)
    ident = agent_identity(p)
    vals = {"session": p.session, "window": p.window, "pane": p.pane, "pane_id": p.pane_id, "provider": "claude",
            "pane_pid": p.pid, "agent_pid": ident["pid"], "agent_started": ident["started"], "newline": ""}
    events = []
    text = "第一行：请看下面两点\n\n- 第二行以减号开头\n第三行"
    res = send_and_wait(mux, vals, text, events.append, lambda: False, 0.1, 30)
    got = prompts(agent["log"])[-1]["prompt"]
    if no_cj:
        assert vals["newline"] == "flat" and "flattened" in events
        assert "\n" not in got and got.startswith("第一行：请看下面两点 ⏎ ⏎") and got.endswith("⏎ 第三行")
    else:
        assert vals["newline"] == "ctrlj" and "flattened" not in events
        assert got.split("\n") == ["第一行：请看下面两点", "", " - 第二行以减号开头", "第三行"]
    assert res["answer"] == f"ECHO {got.split(chr(10))[0]} | 附图 0"           # 认出了这一轮并收回回答
    # 探测只做一次；探测后输入框回到原样（Agent 只收到这一轮）
    assert [e for e in events if e.startswith("newline:")] == ["newline:" + vals["newline"]]
    assert len(prompts(agent["log"])) == 1
    send_and_wait(mux, vals, "再来\n一行", events.append, lambda: False, 0.1, 30)
    assert [e for e in events if e.startswith("newline:")] == ["newline:" + vals["newline"]]
    assert len(prompts(agent["log"])) == 2
