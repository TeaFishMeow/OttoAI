"""Agent 会话端到端：真实 tmux（独立 socket，不碰用户自己的 tmux 服务器）+ 假的交互式 Claude（tests/fake_agent.py）。

走产品自己的路径：画布输入框 / 放下截图 → SessionManager → Mux（tmux 命令）→ 窗格里的 Agent → 读屏 → 节点。
验证：
- 新建会话：进程核对（按进程树认 claude，不看屏幕文字）、会话头放到画布、选中链尾；
- 发送一轮：只收最终回答（工具调用、工具输出、计时行都不进节点），过程中显示"Agent 运行中"；
- 截图放在链中间 → 接到链尾；图以文件路径交给 Agent，文件真实存在；
- 一条链：任何入口都不能分叉；
- 终端里有用户没发出去的字 → 不粘贴、不提交，节点回到草稿并说明原因；
- 审批提示：画布永远不替用户确认；用户在终端里按 1 之后回答照常收回；
- 在终端里进行的轮次：同步后接到链尾（origin=terminal）；
- 外部终端：attach 到同一个会话（-L socket、=精确会话名）；
- 接入已有：不是 Agent 的窗格拒绝；同一窗格不建第二条链；窗格被换掉（pane id 变了）→ 拒绝发送。
"""
import json
import os
import shutil
import subprocess
import time

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from test_ui import app, capture, synth_screen, wait_until  # noqa: F401  (app 是 fixture)

pytestmark = pytest.mark.skipif(not shutil.which("tmux") or os.name == "nt", reason="需要 tmux（POSIX）")

SOCK = f"sdd-test-{os.getpid()}"


def tm(*args, check=True):
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    r = subprocess.run(["tmux", "-L", SOCK, *map(str, args)], capture_output=True, text=True, env=env)
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr)
    return r.stdout


@pytest.fixture
def agent(tmp_path, monkeypatch):
    from fake_agent import install
    path = install(str(tmp_path / "bin"))
    log = tmp_path / "agent.log"
    monkeypatch.setenv("FAKE_AGENT_LOG", str(log))
    monkeypatch.setenv("FAKE_AGENT_DELAY", "0.4")
    monkeypatch.setenv("SDD_TERMINAL", "true")         # "外部终端" = 一个什么都不做的程序：只检查 argv
    work = tmp_path / "work"
    work.mkdir()
    yield {"path": path, "log": log, "work": str(work)}
    tm("kill-server", check=False)


def prompts(log):
    if not log.exists():
        return []
    return [json.loads(ln) for ln in log.read_text(encoding="utf-8").splitlines() if ln.strip()]


def new_session(app, agent, name="work"):
    mgr = app.sessions
    mgr.poll = 0.1
    head = mgr.create("claude", agent["work"], name=name, socket=SOCK, command=[agent["path"]])
    app.canvas.show_canvas()
    app.canvas.place_session_head(head)
    ses = app.store.sessions[head.session_id]
    mgr.check(ses.id)
    assert wait_until(lambda: ses.state == "idle", 15), (ses.state, ses.state_detail)
    return mgr, head, ses


def type_and_send(c, text):
    c.composer.edit.setPlainText(text)
    QTest.keyClick(c.composer.edit, Qt.Key_Return)


def screen(ses):
    return tm("capture-pane", "-p", "-t", f"={ses.session}:{ses.window}.{ses.pane}")


# ---------------------------------------------------------------- 新建 → 发送 → 只收最终回答
def test_create_send_and_receive_final_answer_only(app, agent):
    from sdd.store import DONE, PENDING
    mgr, head, ses = new_session(app, agent)
    c = app.canvas
    assert ses.provider == "claude" and ses.created_by_app and ses.socket == SOCK
    assert c.selected_id == head.id and c.composer.isVisible()
    assert "接在末尾" in c.composer.label.toolTip()

    type_and_send(c, "桔梗倒过来是什么")
    n = app.store.session_tail(ses.id)
    assert n.parent == head.id and n.session_id == ses.id and n.status == PENDING
    assert wait_until(lambda: n.meta.get("delivered"), 10)
    assert wait_until(lambda: n.status == DONE, 20), (n.status, n.answer, ses.state_detail)
    assert n.answer == "ECHO 桔梗倒过来是什么 | 附图 0"                 # 只有最终回答
    assert "tool-output" not in n.answer and "Working" not in n.answer
    assert n.meta["tools"] == 1
    assert prompts(agent["log"]) == [{"prompt": "桔梗倒过来是什么"}]    # Agent 收到的就是这一句，只收到一次
    assert ses.state == "idle"


# ---------------------------------------------------------------- 截图放在链中间 → 链尾；图以文件交给 Agent
def test_image_dropped_mid_chain_goes_to_tail_and_reaches_agent(app, agent):
    from sdd.store import DONE, DRAFT, ChainError
    mgr, head, ses = new_session(app, agent)
    c = app.canvas
    type_and_send(c, "第一轮")
    t1 = app.store.session_tail(ses.id)
    assert wait_until(lambda: t1.status == DONE, 20)

    img, _ = synth_screen()
    capture(app, img)
    c.drop_carry(c.items[head.id].sceneBoundingRect().center())        # 放在会话头上（链的中间）
    d = app.store.session_tail(ses.id)
    assert d.parent == t1.id and d.status == DRAFT and len(d.attachments) == 1
    assert c.selected_id == d.id
    # 链：会话头和第一轮下面都不能再挂别的
    for p in (head.id, t1.id):
        with pytest.raises(ChainError):
            app.store.add_node(p, "分叉", session_id=ses.id)
    with pytest.raises(ChainError):
        app.store.add_node(t1.id, "普通分叉")

    type_and_send(c, "看图")
    assert wait_until(lambda: d.status == DONE, 20), (d.status, d.answer, d.meta)
    assert d.answer == "ECHO 看图 | 附图 1"
    got = prompts(agent["log"])[-1]["prompt"].split("\n")
    assert got[0] == "看图"
    line = next(ln for ln in got if ln.startswith("[附图 1] "))
    path = line[len("[附图 1] "):].split("  ")[0]
    assert os.path.isfile(path) and open(path, "rb").read(8) == b"\x89PNG\r\n\x1a\n"
    assert d.meta["files"] == [path]
    c.setGeometry(0, 0, 1400, 900)
    c.fit_all()
    c.select(d.id, frame=False)
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    c.grab().save(os.path.join(os.path.dirname(__file__), "artifacts", "v05_session_live.png"))


# ---------------------------------------------------------------- 终端里有草稿 → 拒绝；审批 → 不替用户确认
def test_refuses_over_terminal_draft_and_never_approves(app, agent):
    from sdd.store import DONE, DRAFT, PENDING
    mgr, head, ses = new_session(app, agent)
    c = app.canvas
    tgt = f"={ses.session}:{ses.window}.{ses.pane}"
    tm("send-keys", "-t", tgt, "-l", "打了一半")                       # 用户在终端里敲了字，没发
    assert wait_until(lambda: "打了一半" in screen(ses), 5)
    type_and_send(c, "画布上的问题")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DRAFT and n.meta.get("error"), 10), (n.status, n.meta)
    assert "还没发出去" in n.meta["error"] and n.prompt == "画布上的问题"
    assert prompts(agent["log"]) == []                                  # 什么都没提交
    assert "❯ 打了一半" in screen(ses) and "画布上的问题" not in screen(ses)   # 也没有粘进用户的字里

    tm("send-keys", "-t", tgt, "C-u")                                   # 用户自己清掉
    mgr.check(ses.id)
    assert wait_until(lambda: ses.state == "idle", 10)
    c.select(n.id)
    type_and_send(c, "")                                                 # 草稿原样再发
    assert wait_until(lambda: n.status == DONE, 20) and n.answer == "ECHO 画布上的问题 | 附图 0"

    type_and_send(c, "APPROVE 跑个命令")
    m = app.store.session_tail(ses.id)
    assert wait_until(lambda: m.meta.get("waiting") == "approval", 15), m.meta
    assert ses.state == "approval"
    time.sleep(1.2)
    for _ in range(20):
        QTest.qWait(20)
    assert m.status == PENDING and not any("approval" in e for e in prompts(agent["log"]))
    tm("send-keys", "-t", tgt, "1")                                     # 用户在终端里批准
    assert wait_until(lambda: m.status == DONE, 20), (m.status, m.answer)
    assert m.answer == "ECHO APPROVE 跑个命令 | 附图 0"
    assert {"approval": "1"} in prompts(agent["log"])


# ---------------------------------------------------------------- 终端里进行的轮次接到链尾；外部终端
def test_terminal_turns_join_chain_and_external_terminal(app, agent):
    from sdd.store import DONE
    mgr, head, ses = new_session(app, agent)
    c = app.canvas
    tgt = f"={ses.session}:{ses.window}.{ses.pane}"
    tm("send-keys", "-t", tgt, "-l", "终端里问的")
    tm("send-keys", "-t", tgt, "Enter")
    assert wait_until(lambda: len(prompts(agent["log"])) == 1, 10)
    time.sleep(0.3)
    mgr.check(ses.id)
    assert wait_until(lambda: app.store.session_tail(ses.id) is not head, 10)
    t = app.store.session_tail(ses.id)
    assert t.origin == "terminal" and t.status == DONE and t.prompt == "终端里问的"
    assert t.answer == "ECHO 终端里问的 | 附图 0"
    assert t.id in c.items
    # 再同步一次不会重复
    mgr.check(ses.id)
    QTest.qWait(600)
    assert len(app.store.session_chain(ses.id)) == 2

    # 外部终端："启动成功"不算数，必须真的接上会话（Windows 实测：wt 返回 0 但 session_attached 一直是 0）
    r = mgr.open_terminal(ses.id, verify=1.0)          # SDD_TERMINAL=true：启动即退出，什么都没接上
    argv = r["argv"]
    assert r["ok"] is False and argv[0] == "true"
    assert "attach-session" in argv and argv[argv.index("attach-session") + 2] == "=" + ses.session
    assert argv[argv.index("-L") + 1] == SOCK
    assert "attach-session" in r["command"] and "=" + ses.session in r["command"]     # 给用户手动复制的命令
    # 一个真的会运行 attach 的"终端"：另一个 tmux 服务器的窗格（相当于用户开的终端窗口）
    outer = f"sdd-outer-{os.getpid()}"
    # "终端"先记下自己拿到的环境，再在另一个 tmux 服务器的窗格里运行 attach
    base = os.path.dirname(agent["work"])
    envlog = os.path.join(base, "term-env.txt")
    wrap = os.path.join(base, "term.sh")
    with open(wrap, "w") as f:
        f.write(f'#!/bin/sh\nenv > "{envlog}"\nexec "{shutil.which("tmux")}" -L {outer} new-session -d -x 100 -y 30 "$@"\n')
    os.chmod(wrap, 0o755)
    os.environ["SDD_TERMINAL"] = wrap
    # 本程序自己是从某个 tmux/psmux 窗格里启动的（Windows 回执：父环境带这些变量时 psmux 新控制台和 wt 都没接上）。
    # Linux 上的 tmux 不会因此拒绝，所以这里直接检查"终端"拿到的环境里没有它们
    nested ={"TMUX": "/tmp/tmux-0/default,1,0", "TMUX_PANE": "%9", "PSMUX_SESSION": "other",
              "PSMUX_TARGET_SESSION": "other"}
    saved = {k: os.environ.get(k) for k in nested}
    os.environ.update(nested)
    try:
        r = mgr.open_terminal(ses.id, verify=5.0)
        assert r["ok"] is True, r
        got = {ln.split("=", 1)[0] for ln in open(envlog).read().splitlines() if "=" in ln}
        assert not got & set(nested), got & set(nested)
        assert "PATH" in got
        assert tm("list-sessions", "-F", "#{session_name} #{session_attached}").split().count("1") >= 1
        # 界面路径：后台确认，提示"已接上"
        subprocess.run(["tmux", "-L", outer, "kill-server"], capture_output=True)
        assert wait_until(lambda: tm("list-sessions", "-F", "#{session_attached}").split() == ["0"], 5)
        c.open_session_terminal(ses.id)
        assert wait_until(lambda: "已在外部终端接上" in c._flash_text, 8)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        os.environ["SDD_TERMINAL"] = "true"
        subprocess.run(["tmux", "-L", outer, "kill-server"], capture_output=True)


# ---------------------------------------------------------------- 接入已有会话
def test_attach_existing_verifies_process_and_target(app, agent):
    from sdd.sessions import SessionError
    from sdd.store import DRAFT
    mgr = app.sessions
    mgr.poll = 0.1
    tm("new-session", "-d", "-s", "plain", "-x", 120, "-y", 40, "sh")
    with pytest.raises(SessionError) as e:
        mgr.attach("plain", socket=SOCK)
    assert e.value.state == "unverified"                               # 窗格里不是 Claude / Codex
    with pytest.raises(SessionError) as e:
        mgr.attach("nope", socket=SOCK)
    assert e.value.state == "missing"

    tm("new-session", "-d", "-s", "mine", "-c", agent["work"], "-x", 160, "-y", 48, agent["path"])
    assert wait_until(lambda: "Claude Code" in tm("capture-pane", "-p", "-t", "=mine:0.0"), 10)
    rows = mgr.list_sessions(SOCK)
    assert ("mine", "claude") in rows and ("plain", "") in rows
    head = mgr.attach("mine", socket=SOCK)
    ses = app.store.sessions[head.session_id]
    assert ses.provider == "claude" and not ses.created_by_app and ses.state == "idle"
    assert mgr.attach("mine", socket=SOCK) is head                     # 同一个窗格不建第二条链

    # 窗格被换掉（同名会话重建，pane id 变了）：不往新窗格里发
    tm("kill-session", "-t", "=mine")
    tm("new-session", "-d", "-s", "mine", "-x", 160, "-y", 48, agent["path"])
    c = app.canvas
    c.show_canvas()
    c.select(head.id)
    type_and_send(c, "还在吗")
    n = app.store.session_tail(ses.id)
    assert wait_until(lambda: n.status == DRAFT and n.meta.get("error"), 10), (n.status, n.meta)
    assert ses.state in ("changed", "missing") and prompts(agent["log"]) == []
