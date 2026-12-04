import json
import os
import subprocess
import uuid

from sdd import mux, transcripts


def test_codex_completed_items_and_response_items_are_one_turn(tmp_path):
    path = tmp_path / "rollout.jsonl"
    user = {"role": "user", "type": "message", "content": [{"type": "input_text", "text": "好"}]}
    answer = {"role": "assistant", "type": "message", "phase": "final_answer",
              "content": [{"type": "output_text", "text": "完成"}]}
    events = [
        ("event_msg", {"type": "task_started"}),
        ("response_item", user),
        ("event_msg", {"type": "item_completed", "item": {"type": "UserMessage", "content": user["content"]}}),
        ("event_msg", {"type": "item_completed", "item": {"type": "AgentMessage", "phase": "commentary",
                                                            "content": [{"text": "正在处理"}]}}),
        ("response_item", answer),
        ("event_msg", {"type": "task_complete", "last_agent_message": "完成"}),
    ]
    path.write_text("\n".join(json.dumps({"type": kind, "payload": record}) for kind, record in events))
    turns = transcripts.parse_codex(str(path)).turns
    assert [(turn.prompt, turn.answer) for turn in turns] == [("好", "完成")]
    assert transcripts.position_key([turn.key for turn in turns], "好") == 0


def test_codex_0172_four_turns_without_task_events(tmp_path):
    """Windows 回执：真实 Codex 0.172.0 每轮依次是 user message、item_completed(UserMessage)、
    item_completed(AgentMessage)、assistant message(phase=final_answer)，没有 task_started / task_complete。"""
    rows = [{"type": "session_meta", "payload": {"id": "019f0000-0000-7000-8000-000000000001", "cwd": "/w"}},
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "<environment_context>\n<cwd>/w</cwd>\n</environment_context>"}]}}]
    for i in range(1, 5):
        q = [{"type": "input_text", "text": f"测试编号 T{i}：只回复编号"}]
        rows += [
            {"type": "response_item", "payload": {"type": "message", "role": "user", "content": q}},
            {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "UserMessage", "content": q}}},
            {"type": "event_msg", "payload": {"type": "item_completed", "item": {"type": "AgentMessage",
                                                                                 "id": f"a{i}"}}},   # 不带正文
            {"type": "response_item", "payload": {"type": "message", "role": "assistant", "phase": "final_answer",
                                                  "content": [{"type": "output_text", "text": f"T{i}"}]}},
        ]
    path = tmp_path / "rollout-2026-11-26T00-00-00-019f0000-0000-7000-8000-000000000001.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    t = transcripts.parse_codex(str(path))
    assert [(x.prompt, x.answer) for x in t.turns] == [(f"测试编号 T{i}：只回复编号", f"T{i}") for i in range(1, 5)]
    assert t.cwd == "/w"


def test_same_prompt_in_two_sessions_needs_identity(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    cwd = r"C:\test\shared" if os.name == "nt" else "/test/shared"
    folder = tmp_path / "projects" / transcripts.claude_slug(cwd)
    folder.mkdir(parents=True)
    ids = [str(uuid.uuid4()) for _ in range(2)]
    for sid in ids:
        (folder / (sid + ".jsonl")).write_text(json.dumps(
            {"type": "user", "cwd": cwd, "message": {"content": "继续"}}))
    assert transcripts.find("claude", cwd, ["继续"]) is None
    assert transcripts.find("claude", cwd, ["继续"], ids[0]).session_id == ids[0]


def test_psmux_respawn_passes_one_command_and_local_color_options(tmp_path, monkeypatch):
    m = mux.Mux("psmux", "psmux.exe")
    calls = []
    monkeypatch.setattr(m, "run", lambda *args: calls.append(args))
    monkeypatch.setattr(mux, "user_wants_no_color", lambda: False)
    pane = mux.PaneInfo("demo", "0", "0", "%1", 1234, "claude", False, True)
    argv = [os.path.join(str(tmp_path), "a b", "claude.exe"), "--resume", str(uuid.uuid4())]
    m.respawn(pane, str(tmp_path), argv)
    assert len(calls) == 1
    assert calls[0][0] == "respawn-pane" and "NO_COLOR=" in calls[0]
    assert calls[0][-1] == subprocess.list2cmdline(argv)


def test_psmux_counts_multiple_clients_of_same_session(monkeypatch):
    m = mux.Mux("psmux", "psmux.exe")
    monkeypatch.setattr(m, "run", lambda *args: "demo\t16\ndemo\t18\nother\t19\n")
    assert m.attached_count("demo") == 2
