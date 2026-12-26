"""终端会话的几处边界：命令行参数边界、工具参数不是对象、以 Caveat: 开头的真实提问。合成数据。"""
import json
import subprocess
import sys

import pytest

from sdd import sessions, transcripts


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="读 /proc/<pid>/cmdline")
def test_linux_cmdline_keeps_argument_boundaries():
    args = ["--settings", '{"model":"opus"}', "--add-dir", "/tmp/My Docs", "--model", "it's"]
    child = "import time\nprint('ready', flush=True)\ntime.sleep(30)"
    proc = subprocess.Popen([sys.executable, "-c", child, *args], stdout=subprocess.PIPE)
    try:
        assert proc.stdout.readline().strip() == b"ready"
        cmd = sessions._read_cmdline(proc.pid)
        got = sessions.resume_argv("claude", "claude", "11111111-2222-3333-4444-555555555555", cmd)
        assert got[3:] == args
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()


def test_session_hint_still_found_in_quoted_cmdline():
    import shlex
    sid = "11111111-2222-3333-4444-555555555555"
    assert transcripts.session_hint(shlex.join(["claude", "--resume", sid, "--add-dir", "/a b"])) == sid


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_bound_check_uses_one_process_snapshot_and_follows_clear(monkeypatch, kind):
    from types import SimpleNamespace
    pane = SimpleNamespace(path="work", dead=False, pid=7, pane_id="%1")
    mux = SimpleNamespace(available=True, verify_target=lambda *_: pane)
    vals = dict(session="qa", window="0", pane="0", pane_id="%1", pane_pid=7,
                agent_pid=8, agent_started="now", transcript_id="original")
    probes = []

    def identity(p):
        probes.append(p)
        return {"kind": kind, "pid": 8, "started": "now"}

    def current(ident, cwd):
        assert ident["pid"] == 8 and ident["started"] == "now" and cwd == "work"
        return "after-clear"

    monkeypatch.setattr(sessions, "agent_identity", identity)
    monkeypatch.setattr(sessions, "screen_of", lambda *_: sessions.scr.Screen(kind, "idle", "", []))
    monkeypatch.setattr(sessions, "agent_cmdline", lambda *_: pytest.fail("不应重复读取进程启动参数"))
    monkeypatch.setattr(sessions, "claude_pid_session", current)
    sessions.check_session(mux, vals)
    assert probes == [pane]
    assert vals["transcript_id"] == ("after-clear" if kind == "claude" else "original")


def test_psmux_drive_root_is_not_the_claude_workdir(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from sdd import transcripts
    current = "11111111-2222-3333-4444-555555555555"
    workdir = r"D:\Projects\Studio"
    monkeypatch.setattr(transcripts, "claude_home", lambda: str(tmp_path))
    (tmp_path / "sessions").mkdir()
    (tmp_path / "sessions" / "41.json").write_text(json.dumps({
        "pid": 41, "procStart": 37513, "cwd": workdir, "sessionId": current,
    }), encoding="utf-8")
    pane = SimpleNamespace(path="C:\\")
    vals = dict(agent_pid=41, agent_started="win:37513", transcript_id="old")
    assert sessions._current_record(pane, vals, "claude") == current
    vals["workdir"] = workdir
    assert sessions._current_record(pane, vals, "claude") == current
    assert sessions.bind_record(None, pane, "claude", None, vals)["bind"] == current
    vals["workdir"] = r"D:\Other"
    assert not sessions._current_record(pane, vals, "claude")
    vals.update(workdir=workdir, agent_started="win:39595")
    assert not sessions._current_record(pane, vals, "claude")


@pytest.mark.parametrize(("echo", "sent"), [
    ("[Pasted Content 1500 chars]", "x" * 1500),
    ("[Pasted text #1 +3 lines]", "a\nb\nc\nd"),
    ("[Pasted text #2]", "文" * 1400),
    ("Abc", "abc"),
    ("x[Image #1]", "x"),
])
def test_input_needs_verifiable_text(echo, sent):
    assert not sessions._is_ours(echo, sent)


def test_short_chunks_preserve_the_entire_prompt():
    text = "开始" + ("你好abc😸🖼️ 0123456789;" * 70) + "\n\n  说明\n\n结束"
    for provider in ("codex", "claude"):
        parts = list(sessions._paste_chunks(text, provider))
        assert len(parts) >= 3 and "".join(parts) == text
        assert all(0 < len(s) <= 640 for s in parts)
        if provider == "claude":
            assert all(s.count("\n") <= 2 for s in parts)


def test_waits_for_a_slow_echo_with_a_stable_prefix(monkeypatch):
    prompts = iter(["第一", "第一", "第一", "第一行\n  第二行"])
    monkeypatch.setattr(sessions, "screen_of", lambda *_: sessions.scr.Screen("codex", "draft", next(prompts), []))
    monkeypatch.setattr(sessions.time, "sleep", lambda _: None)
    sessions._await_echo(None, None, "codex", "第一行\n第二行", lambda: False)
    assert not list(prompts)


def test_scrolling_during_echo_waits_then_checks_same_text(monkeypatch):
    from unittest.mock import Mock
    mux = Mock()
    mux.in_mode.side_effect = [True, False]
    prompts = iter(["历史上的另一句", "继续"])
    events = []
    monkeypatch.setattr(sessions, "screen_of", lambda *_: sessions.scr.Screen("codex", "draft", next(prompts), []))
    monkeypatch.setattr(sessions.time, "sleep", lambda _: None)
    sessions._await_echo(mux, object(), "codex", "继续", lambda: False, progress=events.append)
    assert events == ["scrolling", "scrolled"]
    assert not list(prompts)
    mux.submit.assert_not_called()


def test_pane_mode_is_sampled_after_input_and_old_mux_falls_back(monkeypatch):
    from unittest.mock import Mock
    from sdd.mux import Mux
    mux = Mux("psmux", exe="test")
    row = "s\t0\t1\t%3\t42\tcodex\t0\t1\tterm\t120\t40\t/tmp"
    mux.run = Mock(side_effect=[row + "\t0", row + "\t1", "0", row + "\t0", row, "0"])
    first = mux.list_panes("s")[0]
    steps, reads = [], []

    def snapshot(*_):
        reads.append(1)
        return sessions.scr.Screen("codex", "draft", str(len(reads)), [])

    def resolve(*_):
        pane = mux.verify_target("s", "0", "1", "%3")
        return pane, "codex"

    monkeypatch.setattr(sessions, "screen_of", snapshot)
    monkeypatch.setattr(sessions, "resolve", resolve)
    monkeypatch.setattr(sessions.time, "sleep", lambda _: None)
    # 第一次回显后开始滚动，退出滚动后只能采用第二次的输入。
    args = (mux, {}, first, "codex", steps.append, lambda: False, 0)
    assert sessions._checked_input(*args, verify=True).draft == "2"
    assert steps == ["scrolling", "scrolled"]
    assert sessions._checked_input(*args, verify=True).draft == "3"
    assert [c.args[0] for c in mux.run.call_args_list] == [
        "list-panes", "list-panes", "display-message", "list-panes", "list-panes", "display-message"]


def test_repeated_steer_must_add_an_occurrence():
    turn = transcripts.HTurn("继续", steers=["继续"])
    record = transcripts.Transcript("claude", "", "sid", turns=[turn], queued=["继续"])
    count = sessions._steer_count(record, "继续", 1)
    assert count == 2
    turn.steers.append(record.queued.pop())
    assert sessions._steer_count(record, "继续", 1) == count
    record.queued.append("继续")
    assert sessions._steer_count(record, "继续", 1) == count + 1


@pytest.mark.parametrize("steering", [True, False])
@pytest.mark.parametrize("action", ["cancel", "edit", "approval", "scroll", "changed"])
def test_recheck_between_paste_and_enter(monkeypatch, action, steering):
    from unittest.mock import Mock
    mux = Mock(backend="psmux")
    sent = "一定要核对" * 200 if not steering else "插话"
    mux.paste_whole.return_value = sent
    pasted = mux.paste_whole if steering else mux.paste_chunk
    mux.in_mode.side_effect = lambda *_: action == "scroll" and pasted.called
    progress = []
    checks = []

    def resolve(*_):
        if action == "changed" and pasted.called:
            raise sessions.SessionError("窗格已变化", "changed")
        return object(), "claude"

    def read(*_):
        draft = pasted.call_args.args[1] if pasted.called else ""
        state = "busy" if steering else ("draft" if draft else "idle")
        if pasted.called and checks:
            if action == "edit":
                draft += "用户补充"
            if action == "approval":
                state = "approval"
        if pasted.called:
            checks.append(state)
        return sessions.scr.Screen("claude", state, draft, [], has_input=True)

    monkeypatch.setattr(sessions, "resolve", resolve)
    monkeypatch.setattr(sessions, "screen_of", read)
    monkeypatch.setattr(sessions.time, "sleep", lambda _: None)
    send = sessions.steer_send if steering else sessions.send_and_wait
    cancel = lambda: (action == "cancel" and pasted.called) or "scrolling" in progress
    with pytest.raises(sessions.Cancelled if action in ("cancel", "scroll") else sessions.SessionError):
        send(mux, {}, sent, progress.append, cancel)
    assert pasted.call_count == 1
    mux.submit.assert_not_called()


def test_echo_never_falls_back_to_another_turn():
    screen = sessions.scr.Screen("claude", "idle", "", [sessions.scr.Turn(q, []) for q in
                                 ("继续", "终端里的另一问", "继续写", "[Pasted text #3 +2 lines]")])
    assert screen.turn_for("继续", 1) == (-1, None)
    screen.turns.extend([sessions.scr.Turn("继续", []), sessions.scr.Turn("继续", [])])
    assert screen.turn_for("继续", 1)[0] == 4


def test_delayed_first_record_binding_ignores_older_identical_turn(monkeypatch):
    from sdd.transcripts import HTurn, Transcript
    rec = Transcript("claude", "", "t", turns=[HTurn("继续", "老回答", complete=True, ts=110.2),
                                               HTurn("来自终端", "另一轮", complete=True, ts=115.1),
                                               HTurn("继续", "新回答", complete=True, ts=116.5)])
    vals = {"submitted_at": 116.25}
    screen = sessions.scr.Screen("claude", "idle", "", [sessions.scr.Turn("继续", [])])
    monkeypatch.setattr(sessions, "resolve", lambda *_: (object(), "claude"))
    monkeypatch.setattr(sessions, "screen_of", lambda *_: screen)
    monkeypatch.setattr(sessions, "bind_record", lambda *_: vals.update(transcript_id="t"))
    monkeypatch.setattr(sessions, "record_of", lambda *_: rec)
    result = sessions.wait_turn(None, vals, "claude", "继续", 0, lambda _: None, lambda: False,
                                poll=0, max_wait=1, r0=0, sent="继续")
    assert result["answer"] == "新回答" and result["tindex"] == 2


@pytest.mark.parametrize("finishes_during_check", [False, True])
def test_closed_agent_returns_its_bound_final_answer(monkeypatch, finishes_during_check):
    from sdd.transcripts import HTurn, Transcript
    turns = [HTurn("继续", "之前的回答", complete=True, ts=3),
             HTurn("继续", "最终回答", complete=not finishes_during_check, ts=7)]
    rec = Transcript("claude", "record", "tid", turns=turns)
    queries = []

    def closed(*_):
        queries.append(1)
        turns[-1].complete = True
        raise sessions.SessionError("会话不存在", "missing")

    monkeypatch.setattr(sessions, "resolve", closed)
    monkeypatch.setattr(sessions, "record_of", lambda *_: rec)
    result = sessions.wait_turn(None, {"transcript_id": "tid", "submitted_at": 6}, "claude",
                                "继续", 0, lambda _: None, lambda: False, poll=0, max_wait=2,
                                r0=1, sent="继续", resumed=True)
    assert result["answer"] == "最终回答" and result["tindex"] == 1
    assert len(queries) == int(finishes_during_check)


def test_first_send_identifies_record_with_same_first_line_and_old_file_times(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import os
    import uuid
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    folder = tmp_path / "sessions" / "2026" / "12" / "20"
    folder.mkdir(parents=True)
    cwd = str(tmp_path / "workspace")
    sent = "继续\n完整的第二行"

    def save(prompt, second):
        tid = str(uuid.uuid4())
        path = folder / f"rollout-{tid}.jsonl"
        rows = [{"type": "session_meta", "payload": {"id": tid, "cwd": cwd}},
                {"type": "event_msg", "timestamp": f"2026-12-20T12:34:{second}.500Z",
                 "payload": {"type": "user_message", "message": prompt}},
                {"type": "event_msg", "payload": {"type": "task_complete", "last_agent_message": "对"}}]
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")
        os.utime(path, (1000, 1000))
        return tid, str(path)

    save(sent, 51)
    save("继续\n同一时刻另一个窗口", 53)
    tid, path = save(sent, 54)
    assert transcripts.find("codex", cwd, ["继续"]) is None
    monkeypatch.setattr(sessions, "agent_identity", lambda _: {"pid": 1, "started": "now"})
    monkeypatch.setattr(sessions, "bound_transcript_id", lambda *_: "")
    at = transcripts._ts({"timestamp": "2026-12-20T12:34:52.200Z"})
    vals = {"submitted_at": at}
    screen = sessions.scr.Screen("codex", "busy", "", [])    # 用户在滚动，当前看不到回显
    res = sessions.bind_record(None, SimpleNamespace(path=cwd), "codex", screen, vals, sent)
    assert res["bind"] == tid and vals["transcript_path"] == path
    save(sent, 55)
    assert transcripts.find("codex", cwd, [], sent=sent, submitted_at=at) is None


def test_tool_title_non_object_json_args():
    assert transcripts.tool_title("apply_patch", "42")          # 以前在这里 AttributeError，整份记录读不出来
    assert transcripts.tool_title("custom", "[1, 2]")


def test_record_binding_checks_file_identity_on_replace(tmp_path, monkeypatch):
    target = tmp_path / "new.jsonl"
    old = tmp_path / "old.jsonl"
    for file, tid in [(target, "expected"), (old, "other")]:
        file.write_text(json.dumps({"type": "session_meta", "payload": {"id": tid}}), encoding="utf8")
    vals = {"transcript_id": "expected", "transcript_path": str(old)}
    monkeypatch.setattr(transcripts, "locate", lambda *_: str(target))
    assert sessions.record_of(vals, "codex").session_id == "expected"
    assert vals["transcript_path"] == str(target)
    target.write_text(old.read_text(encoding="utf8"), encoding="utf8")
    assert sessions.record_of(vals, "codex") is None
    assert "transcript_path" not in vals


def test_index_is_optional_and_files_still_verify_their_cwd(tmp_path, monkeypatch):
    sqlite3 = pytest.importorskip("sqlite3")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    folder = tmp_path / "sessions" / "2026" / "12" / "20"
    folder.mkdir(parents=True)
    ids = [f"11111111-2222-3333-4444-55555555555{i}" for i in range(3)]
    files = []
    for i, tid in enumerate(ids):
        path = folder / f"rollout-2026-12-20-{tid}.jsonl"
        payload = {"id": tid, "cwd": "/other" if i == 2 else "/project"}
        path.write_text(json.dumps({"type": "session_meta", "payload": payload}), encoding="utf8")
        files.append(str(path))
    db = sqlite3.connect(tmp_path / "state_5.sqlite")
    try:
        db.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, cwd TEXT)")
        db.executemany("INSERT INTO threads VALUES (?,?,?)", [
            (ids[0], files[0], "/project"),
            (ids[1], "moved.jsonl", "/other"),
            (ids[2], files[2], "/project")])
        db.commit()
        assert set(transcripts.codex_files("/project")) == set(files[:2])
        db.execute("BEGIN EXCLUSIVE")
        assert set(transcripts.codex_files("/project")) == set(files[:2])
    finally:
        db.close()
    monkeypatch.setitem(sys.modules, "sqlite3", None)
    assert set(transcripts.codex_files("/project")) == set(files[:2])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 路径")
def test_codex_extended_unc_paths_match_regular_paths():
    assert transcripts._same_dir(r"\\?\UNC\server\share\work", r"\\SERVER\share\Work")
    assert transcripts._same_dir(r"\\?\C:\Users\Case", r"C:/users/case/")


def test_user_prompt_starting_with_caveat_is_a_turn(tmp_path):
    p = tmp_path / "s.jsonl"
    rows = [
        {"type": "user", "isMeta": True, "message": {"role": "user", "content":
            "Caveat: The messages below were generated by the user while running local commands."}},
        {"type": "user", "message": {"role": "user", "content": "第一问"}},
        {"type": "assistant", "message": {"id": "m1", "role": "assistant", "stop_reason": "end_turn",
                                          "content": [{"type": "text", "text": "答一"}]}},
        {"type": "user", "message": {"role": "user", "content": "Caveat: tests are flaky, check them"}},
        {"type": "assistant", "message": {"id": "m2", "role": "assistant", "stop_reason": "end_turn",
                                          "content": [{"type": "text", "text": "答二"}]}},
    ]
    p.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    tr = transcripts.load("claude", str(p))
    assert [t.prompt for t in tr.turns] == ["第一问", "Caveat: tests are flaky, check them"]
    assert [t.answer for t in tr.turns] == ["答一", "答二"]
