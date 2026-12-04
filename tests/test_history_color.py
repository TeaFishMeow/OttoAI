"""0.5.1：外部终端 / 新窗格不再黑白；历史可以从 Agent 保存的会话记录里选起点导入（新接入和已在画布上的链都行）。

Windows 回执：启动器进程带着 NO_COLOR=1、TERM=dumb，经本程序进到 psmux 服务器和外部终端，新窗格里 NO_COLOR=1，
Claude / Codex 只输出 SGR 0。这里在 POSIX 上用独立 socket 的真实 tmux 复现"服务器全局环境里带着 NO_COLOR"。"""
import json
import os
import shutil
import subprocess
import time

import pytest

from sdd import transcripts as tr
from sdd.mux import Mux, clean_env


# ------------------------------------------------------------------ 环境清理
def test_clean_env_drops_color_killers_but_keeps_real_values(monkeypatch):
    monkeypatch.delenv("SDD_KEEP_NO_COLOR", raising=False)
    env = clean_env({"NO_COLOR": "1", "TERM": "dumb", "FORCE_COLOR": "0", "PATH": "/bin", "TMUX": "x",
                     "LANG": "C.UTF-8"}, keep_no_color=False)
    assert env == {"PATH": "/bin", "LANG": "C.UTF-8"}
    env = clean_env({"TERM": "xterm-256color", "FORCE_COLOR": "3", "COLORTERM": "truecolor"}, keep_no_color=False)
    assert env == {"TERM": "xterm-256color", "FORCE_COLOR": "3", "COLORTERM": "truecolor"}


def test_user_can_keep_no_color(monkeypatch):
    monkeypatch.setenv("SDD_KEEP_NO_COLOR", "1")
    assert clean_env({"NO_COLOR": "1", "TMUX": "x"}) == {"NO_COLOR": "1"}


# ------------------------------------------------------------------ 会话记录
def _write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def claude_rows(cwd, turns):
    out = [{"type": "user", "cwd": cwd, "isMeta": True, "message": {"role": "user", "content": "Caveat: ignore"}},
           {"type": "user", "cwd": cwd, "message": {"role": "user", "content": "<command-name>/model</command-name>"}}]
    for q, a in turns:
        out.append({"type": "user", "cwd": cwd, "message": {"role": "user", "content": q}})
        out.append({"type": "assistant", "message": {"content": [{"type": "text", "text": "先看一下"},
                                                                  {"type": "tool_use", "name": "Read"}]}})
        out.append({"type": "user", "message": {"content": [{"type": "tool_result", "content": "..."}]}})
        out.append({"type": "assistant", "message": {"content": [{"type": "text", "text": a}]}})
    return out


def test_parse_claude_keeps_prompts_and_final_answers(tmp_path):
    p = tmp_path / "s.jsonl"
    _write(str(p), claude_rows("/w", [("第一问", "答一"), ("第二问", "答二")]))
    t = tr.parse_claude(str(p))
    assert [(x.prompt, x.answer, x.tools) for x in t.turns] == [("第一问", "答一", 1), ("第二问", "答二", 1)]
    assert t.cwd == "/w" and t.session_id == "s"


def test_parse_codex_new_and_old_formats(tmp_path):
    new = [{"type": "session_meta", "payload": {"id": "abc", "cwd": "/w"}},
           {"type": "event_msg", "payload": {"type": "task_started", "turn_attribution": {"turn_id": "t1"}}},
           {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
               {"type": "input_text", "text": "<environment_context>…</environment_context>"}],
               "internal_chat_message_metadata_passthrough": {"turn_id": "t1"}}},
           {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
               {"type": "input_text", "text": "新版的问题"}], "internal_chat_message_metadata_passthrough": {"turn_id": "t1"}}},
           {"type": "response_item", "payload": {"type": "function_call", "name": "shell"}},
           {"type": "event_msg", "payload": {"type": "task_complete", "turn_id": "t1", "last_agent_message": "新版的回答"}}]
    _write(str(tmp_path / "new.jsonl"), new)
    t = tr.parse_codex(str(tmp_path / "new.jsonl"))
    assert [(x.prompt, x.answer, x.tools) for x in t.turns] == [("新版的问题", "新版的回答", 1)]
    assert t.session_id == "abc" and t.cwd == "/w"
    old = [{"type": "session_meta", "payload": {"id": "def", "cwd": "/w"}},
           {"type": "event_msg", "payload": {"type": "user_message", "message": "旧一"}},
           {"type": "event_msg", "payload": {"type": "agent_message", "message": "中间"}},
           {"type": "event_msg", "payload": {"type": "agent_message", "message": "旧答一"}},
           {"type": "event_msg", "payload": {"type": "user_message", "message": "旧二"}},
           {"type": "event_msg", "payload": {"type": "agent_message", "message": "旧答二"}}]
    _write(str(tmp_path / "old.jsonl"), old)
    t = tr.parse_codex(str(tmp_path / "old.jsonl"))
    assert [(x.prompt, x.answer) for x in t.turns] == [("旧一", "旧答一"), ("旧二", "旧答二")]


def test_find_picks_the_record_that_matches_the_screen(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    cwd = "/home/u/proj"
    d = tmp_path / "projects" / tr.claude_slug(cwd)
    _write(str(d / "aaa.jsonl"), claude_rows(cwd, [("别的对话", "x"), ("另一个问题呀", "y")]))
    _write(str(d / "bbb.jsonl"), claude_rows(cwd, [("很早的问题一", "1"), ("很早的问题二", "2"), ("屏幕上的问题", "3")]))
    os.utime(str(d / "aaa.jsonl"), None)                     # 同目录里更新的那份不是这一段
    t = tr.find("claude", cwd, [tr.echo_key("屏幕上的问题")])
    assert t is not None and t.session_id == "bbb" and len(t.turns) == 3
    assert tr.find("claude", cwd, [tr.echo_key("谁也没问过的问题")]) is None       # 对不上不猜
    assert tr.find("claude", cwd, []) is None                                     # 屏幕上没有轮次、也没有 id：不猜
    assert tr.find("claude", cwd, [], hint="bbb").session_id == "bbb"
    assert tr.session_hint("claude --model x --resume 0123abcd-0000-1111-2222-333344445555 hi") == \
        "0123abcd-0000-1111-2222-333344445555"


def test_resume_argv_keeps_model_never_bypass_or_prompt():
    from sdd.sessions import resume_argv
    cmd = "/bin/claude --model opus --permission-mode bypassPermissions --dangerously-skip-permissions " \
          "--session-id 11111111-2222-3333-4444-555555555555 --add-dir /x 继续本线程"
    assert resume_argv("claude", "/bin/claude", "sid", cmd) == ["/bin/claude", "--resume", "sid", "--model", "opus",
                                                                 "--add-dir", "/x"]
    assert resume_argv("codex", "codex", "cid", "codex -m gpt --yolo") == ["codex", "resume", "cid", "-m", "gpt"]


def test_insert_history_goes_after_head_and_keeps_one_chain(tmp_path):
    from sdd.store import DONE, AgentSession, Store
    st = Store(str(tmp_path))
    ses = AgentSession("as_1", "tmux", "w", "claude")
    head = st.add_session(ses)
    a = st.add_node(head.id, "后来的问题", (), DONE, answer="后来的回答", origin="terminal", session_id="as_1")
    x0 = a.x
    nodes = st.insert_history("as_1", [("早一", "答一"), ("早二", "答二")])
    chain = st.session_chain("as_1")
    assert [n.prompt for n in chain[1:]] == ["早一", "早二", "后来的问题"]
    assert all(n.origin == "terminal" and n.status == DONE and n.meta["history"] for n in nodes)
    assert a.x == x0 + 2 * 520 and len(st.children(head.id)) == 1


# ------------------------------------------------------------------ 真实 tmux：服务器全局环境里带着 NO_COLOR
tmux_only = pytest.mark.skipif(not shutil.which("tmux") or os.name == "nt", reason="需要 tmux（POSIX）")
SOCK = f"sdd-color-{os.getpid()}"


def _tm(*args, env=None):
    e = {k: v for k, v in (env or os.environ).items() if k not in ("TMUX", "TMUX_PANE")}
    return subprocess.run(["tmux", "-L", SOCK, *map(str, args)], capture_output=True, text=True, env=e)


@tmux_only
def test_new_pane_has_no_no_color_even_if_server_was_started_with_it(tmp_path, monkeypatch):
    monkeypatch.delenv("SDD_KEEP_NO_COLOR", raising=False)
    polluted = dict(os.environ, NO_COLOR="1", TERM="dumb")
    try:
        r = _tm("new-session", "-d", "-s", "old", "sleep 60", env=polluted)     # 像启动器那样把服务器拉起来
        assert r.returncode == 0, r.stderr
        assert "NO_COLOR=1" in _tm("show-environment", "-g").stdout
        out = tmp_path / "env.txt"
        mux = Mux("tmux", shutil.which("tmux"), SOCK)
        mux.new_session("fresh", str(tmp_path), ["sh", "-c", f"env > {out}; sleep 60"])
        for _ in range(50):
            if out.exists() and out.stat().st_size:
                break
            time.sleep(0.1)
        env = dict(ln.split("=", 1) for ln in out.read_text().splitlines() if "=" in ln)
        assert env.get("NO_COLOR", "") == "" and env.get("COLORTERM") == "truecolor" and env.get("FORCE_COLOR") == "3"
        assert env.get("TERM") not in (None, "", "dumb")
        assert "NO_COLOR=1" in _tm("show-environment", "-g").stdout     # 只影响这个窗格，服务器全局环境不动
    finally:
        _tm("kill-server")


@tmux_only
def test_external_terminal_gets_clean_env(tmp_path, monkeypatch):
    from sdd import mux as muxmod
    monkeypatch.delenv("SDD_KEEP_NO_COLOR", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "dumb")
    seen = {}
    monkeypatch.setattr(muxmod.subprocess, "Popen", lambda argv, env=None, **k: seen.update(env=env))
    muxmod._launch(Mux("tmux", shutil.which("tmux"), SOCK), ["true"])
    assert "NO_COLOR" not in seen["env"] and seen["env"].get("TERM") != "dumb"


# ------------------------------------------------------------------ 端到端：已在画布上的链补入更早的历史；以彩色重新启动
from test_sessions_tmux import agent  # noqa: E402,F401  (fixture)
from test_ui import app  # noqa: E402,F401  (fixture)


@tmux_only
def test_existing_chain_imports_history_from_transcript_and_restarts_colored(app, agent, monkeypatch, tmp_path):  # noqa: F811
    from PySide6.QtTest import QTest
    from test_sessions_tmux import SOCK as TSOCK, new_session, prompts, tm
    from test_ui import wait_until
    from sdd import sessions as sm
    from sdd.store import DONE
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    mgr, head, ses = new_session(app, agent)
    tgt = f"={ses.session}:{ses.window}.{ses.pane}"
    tm("send-keys", "-t", tgt, "-l", "终端里问的")
    tm("send-keys", "-t", tgt, "Enter")
    assert wait_until(lambda: len(prompts(agent["log"])) == 1, 10)
    time.sleep(0.3)
    mgr.check(ses.id)
    assert wait_until(lambda: len(app.store.session_chain(ses.id)) == 2, 10)

    # Agent 自己保存的记录里，这一轮前面还有两轮（终端回滚里早就没有了）
    cwd = os.path.realpath(agent["work"])
    sid = "5e55e55e-0000-1111-2222-333344445555"
    rec = tmp_path / "cfg" / "projects" / tr.claude_slug(cwd) / f"{sid}.jsonl"
    _write(str(rec), claude_rows(cwd, [("很早的第一问", "早答一"), ("很早的第二问", "早答二"),
                                       ("终端里问的", "ECHO 终端里问的 | 附图 0")]))

    # 对话框路径：这个窗格已经在画布上 → 列出链上最早一轮之前的轮次（不再直接返回原来的根节点了事）
    res = mgr.history(ses.session, f"{ses.window}.{ses.pane}", TSOCK)
    assert res["existing"] and res["source"] == "transcript"
    assert [q for q, _a in res["rows"]] == ["很早的第一问", "很早的第二问"]

    got = {}
    mgr.import_history(ses.id, 1, lambda nodes: got.update(n=len(nodes)))          # 从第 2 轮开始
    assert wait_until(lambda: "n" in got, 10)
    assert [n.prompt for n in app.store.session_chain(ses.id)[1:]] == ["很早的第二问", "终端里问的"]
    got.clear()
    mgr.import_history(ses.id, 0, lambda nodes: got.update(n=len(nodes)))          # 再往前补
    assert wait_until(lambda: "n" in got, 10)
    chain = app.store.session_chain(ses.id)
    assert [(n.prompt, n.answer) for n in chain[1:3]] == [("很早的第一问", "早答一"), ("很早的第二问", "早答二")]
    assert chain[3].prompt == "终端里问的" and all(n.status == DONE for n in chain[1:])
    mgr.check(ses.id)                       # 同步不会把已经在链上的轮次再接一次
    QTest.qWait(600)
    assert len(app.store.session_chain(ses.id)) == 4

    # 以彩色重新启动：服务器全局环境里有 NO_COLOR（像 Windows 回执那样）→ 新进程里没有，链继续可用
    tm("set-environment", "-g", "NO_COLOR", "1")
    monkeypatch.setattr(sm, "agent_exe", lambda kind: agent["path"])
    # 假 Agent 恢复时重画的旧轮次（真的 claude --resume 也会重画；没重画 = 空白欢迎页，不能算恢复成功）
    with open(os.path.join(agent["work"], f".fake_resume_{sid}.json"), "w", encoding="utf-8") as f:
        json.dump([["很早的第一问", "早答一"], ["很早的第二问", "早答二"], ["终端里问的", "ECHO 终端里问的 | 附图 0"]], f,
                  ensure_ascii=False)
    old_pid = ses.agent_pid
    done = {}
    mgr.restart_colored(ses.id, lambda r: done.update(r=r), lambda m: done.update(err=m))
    assert wait_until(lambda: done, 40), done
    assert "r" in done, (done, tm("capture-pane", "-p", "-t", tgt), tm("list-panes", "-a", "-F",
                                                                        "#{pane_id} #{pane_pid} #{pane_current_command}"))
    assert ses.agent_pid and ses.agent_pid != old_pid
    with open(f"/proc/{ses.agent_pid}/environ", "rb") as f:
        env = f.read().split(b"\0")
    assert b"NO_COLOR=1" not in env and b"FORCE_COLOR=3" in env
    with open(f"/proc/{ses.agent_pid}/cmdline", "rb") as f:
        assert f"--resume\0{sid}".encode() in f.read()
    mgr.check(ses.id)
    assert wait_until(lambda: ses.state == "idle", 10), (ses.state, ses.state_detail)
