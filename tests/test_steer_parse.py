"""0.6.6：Agent 回答过程中插进来的追问、每一轮的工作过程（steps）。记录格式照本机 Claude Code 2.1.332 / Codex 的结构合成。"""
import json

import pytest

from sdd import i18n, transcripts


@pytest.fixture(autouse=True)
def chinese_ui():
    """Tool titles are localized; these assertions check the Chinese default text."""
    prev = i18n.language()
    i18n.set_language("zh")
    yield
    i18n.set_language(prev)


def _write(tmp_path, name, rows):
    p = tmp_path / name
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return str(p)


def _user(text):
    return {"type": "user", "cwd": "/w", "message": {"role": "user", "content": text}}


def _asst(mid, blocks, stop=None):
    return {"type": "assistant", "message": {"id": mid, "role": "assistant", "stop_reason": stop, "content": blocks}}


def _tool_result(tid):
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tid, "content": "x"}]}}


def test_claude_queued_message_folds_into_running_turn(tmp_path):
    rows = [_user("修一下测试"),
            _asst("m1", [{"type": "text", "text": "先跑一下测试。"}]),
            _asst("m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q"}}], "tool_use"),
            {"type": "queue-operation", "operation": "enqueue", "content": "顺便把 README 也改了"},
            _tool_result("t1"),
            {"type": "queue-operation", "operation": "remove", "content": "顺便把 README 也改了"},
            {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "顺便把 README 也改了",
                                                  "commandMode": "prompt", "origin": {"kind": "human"}}},
            _asst("m2", [{"type": "tool_use", "id": "t2", "name": "Edit", "input": {"file_path": "/w/README.md"}}], "tool_use"),
            _tool_result("t2"),
            _asst("m3", [{"type": "text", "text": "都改好了。"}], "end_turn"),
            {"type": "system", "subtype": "turn_duration"}]
    t = transcripts.parse_claude(_write(tmp_path, "a.jsonl", rows))
    assert len(t.turns) == 1                                   # 追问并进了这一轮，不是新的一轮
    turn = t.turns[0]
    assert turn.complete and turn.answer == "都改好了。"
    assert turn.steers == ["顺便把 README 也改了"]
    assert ("tool", "运行 pytest -q") in turn.steps and ("tool", "改 README.md") in turn.steps
    assert ("steer", "顺便把 README 也改了") in turn.steps
    assert t.queued == []


def test_claude_queued_message_still_waiting_and_dequeued_as_new_turn(tmp_path):
    rows = [_user("第一问"),
            _asst("m1", [{"type": "tool_use", "id": "t1", "name": "Read", "input": {"file_path": "/w/a.py"}}], "tool_use"),
            {"type": "queue-operation", "operation": "enqueue", "content": "第二问"}]
    t = transcripts.parse_claude(_write(tmp_path, "b.jsonl", rows))
    assert t.queued == ["第二问"] and not t.turns[0].complete and t.turns[0].steps == [("tool", "读 a.py")]
    rows += [_tool_result("t1"), _asst("m2", [{"type": "text", "text": "答一"}], "end_turn"),
             {"type": "system", "subtype": "turn_duration"},
             {"type": "queue-operation", "operation": "dequeue", "content": "第二问"}, _user("第二问")]
    t = transcripts.parse_claude(_write(tmp_path, "b.jsonl", rows))
    assert [x.prompt for x in t.turns] == ["第一问", "第二问"] and t.turns[0].complete and t.queued == []


def test_claude_2_1_332_queued_command_with_human_turn_flag(tmp_path):
    """Windows 实测 Claude Code 2.1.332：enqueue → remove → 工具返回 → queued_command（humanTurn=true，没有 origin）→ 同一轮答复。"""
    rows = [_user("给我一个编号"),
            _asst("m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "sleep 20"}}], "tool_use"),
            {"type": "queue-operation", "operation": "enqueue", "content": "改用编号 B-17"},
            {"type": "queue-operation", "operation": "remove"},
            _tool_result("t1"),
            {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "改用编号 B-17", "humanTurn": True}},
            _asst("m2", [{"type": "text", "text": "编号是 B-17。"}], "end_turn"),
            {"type": "system", "subtype": "turn_duration"}]
    t = transcripts.parse_claude(_write(tmp_path, "h.jsonl", rows))
    assert len(t.turns) == 1 and t.turns[0].steers == ["改用编号 B-17"] and t.turns[0].answer == "编号是 B-17。"
    assert t.queued == []


def test_codex_0_172_steer_only_as_response_item(tmp_path):
    """Windows 实测 Codex CLI 0.172.0：原 user → commentary → 工具 → 第二个 response_item.message(role=user)
    → final_answer → task_complete，只有一次 task_started。插话可能只出现在模型消息里。"""
    sid = "019f0000-0000-7000-8000-0000000000ce"
    rows = [{"type": "session_meta", "payload": {"id": sid, "cwd": "/w"}},
            _ev("task_started"), _ev("user_message", message="给我一个编号"),
            _ri(type="message", role="user", content=[{"type": "input_text", "text": "给我一个编号"}]),
            _ri(type="message", role="assistant", phase="commentary", content=[{"type": "output_text", "text": "先查一下"}]),
            _ri(type="function_call", name="shell", arguments=json.dumps({"command": ["bash", "-lc", "sleep 20"]}),
                call_id="c1"),
            _ri(type="message", role="user", content=[{"type": "input_text", "text": "改用编号 C-42"}]),
            _ri(type="message", role="assistant", phase="final_answer", content=[{"type": "output_text", "text": "编号是 C-42。"}]),
            _ev("task_complete", last_agent_message="编号是 C-42。")]
    t = transcripts.parse_codex(_write(tmp_path, f"rollout-2026-11-29T00-00-00-{sid}.jsonl", rows))
    assert len(t.turns) == 1 and t.turns[0].complete
    assert t.turns[0].prompt == "给我一个编号" and t.turns[0].answer == "编号是 C-42。"
    assert t.turns[0].steers == ["改用编号 C-42"] and ("steer", "改用编号 C-42") in t.turns[0].steps


def test_claude_task_notification_is_not_a_user_steer(tmp_path):
    rows = [_user("跑个后台任务"),
            {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "<task-notification>…",
                                                  "commandMode": "task-notification"}}]
    t = transcripts.parse_claude(_write(tmp_path, "c.jsonl", rows))
    assert t.turns[0].steers == []


def _ev(kind, **p):
    return {"timestamp": "2026-11-29T00:00:00Z", "type": "event_msg", "payload": {"type": kind, **p}}


def _ri(**p):
    return {"timestamp": "2026-11-29T00:00:00Z", "type": "response_item", "payload": p}


def test_codex_user_message_inside_running_task_is_a_steer(tmp_path):
    """0.6.6 之前：进行中插进来的提问被当成新的一轮，前一轮被判成"已结束、回答为空"，Codex 其实还在做。"""
    sid = "019f0000-0000-7000-8000-0000000000cd"
    rows = [{"type": "session_meta", "payload": {"id": sid, "cwd": "/w"}},
            _ev("task_started"), _ev("user_message", message="修测试"),
            _ri(type="function_call", name="shell", arguments=json.dumps({"command": ["bash", "-lc", "pytest -q"]}),
                call_id="c1"),
            _ev("agent_message", message="先看看失败的用例", phase="commentary"),
            _ev("user_message", message="别动 store.py"),
            _ri(type="message", role="user", content=[{"type": "input_text", "text": "别动 store.py"}])]
    p = _write(tmp_path, f"rollout-2026-11-29T00-00-00-{sid}.jsonl", rows)
    t = transcripts.parse_codex(p)
    assert len(t.turns) == 1 and not t.turns[0].complete
    assert t.turns[0].steers == ["别动 store.py"]
    kinds = [k for k, _ in t.turns[0].steps]
    assert ("tool", "运行 pytest -q") in t.turns[0].steps and "say" in kinds and "steer" in kinds
    rows += [_ev("agent_message", message="好了", phase="final_answer"), _ev("task_complete", last_agent_message="好了"),
             _ev("task_started"), _ev("user_message", message="下一问")]
    t = transcripts.parse_codex(_write(tmp_path, f"rollout-2026-11-29T00-00-00-{sid}.jsonl", rows))
    assert [x.prompt for x in t.turns] == ["修测试", "下一问"]
    assert t.turns[0].complete and t.turns[0].answer == "好了"


def test_tool_titles():
    assert transcripts.tool_title("Bash", {"command": "npm test"}) == "运行 npm test"
    assert transcripts.tool_title("Grep", {"pattern": "def on_send"}) == "找 def on_send"
    assert transcripts.tool_title("Task", {"description": "查一下用法"}) == "子 Agent：查一下用法"
    assert transcripts.tool_title("apply_patch", {"input": "*** Begin Patch\n*** Update File: sdd/a.py\n"}) == "改 a.py"
    assert transcripts.tool_title("shell", '{"command": ["bash", "-lc", "ls -la"]}') == "运行 ls -la"
    assert len(transcripts.tool_title("Bash", {"command": "x" * 500})) <= 104
