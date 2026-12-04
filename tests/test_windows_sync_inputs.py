import json

from sdd import agentscreen, transcripts
from sdd.sessions import _is_ours


def test_unboxed_wrapped_windows_editor():
    raw = '›\n  第一行\n\n  [附图 1] C:\\tmp\\\n  包含空格 的图片.png\n\n  GPT · 工作区 · 状态\n  ⚠ 2 warnings'
    screen = agentscreen.parse(raw, 'codex', (19, 4))
    assert screen.state == 'draft'
    assert _is_ours(screen.draft, '第一行\n\n[附图 1] C:\\tmp\\包含空格 的图片.png')
    assert not _is_ours(screen.draft + '用户的补充', screen.draft)


def test_long_distinct_turns_and_edited_drafts():
    prefix = '长问题' * 120
    assert not transcripts.prompt_matches(prefix + '一', prefix + '二')
    assert not _is_ours(prefix + '一', prefix + '二')
    assert not _is_ours('[Pasted text #1 +2 lines] changed', 'a\nb\nc')


def test_explicit_empty_completion_and_distinct_messages(tmp_path):
    path = tmp_path / 'dialog.jsonl'
    rows = [{'type': 'user', 'message': {'content': 'question'}},
            {'type': 'assistant', 'message': {'id': 'old', 'content': [{'type': 'text', 'text': 'checking'}]}},
            {'type': 'assistant', 'message': {'id': 'new', 'stop_reason': 'end_turn',
                                              'content': [{'type': 'thinking', 'thinking': 'thinking'}]}}]
    def read():
        path.write_text('\n'.join(json.dumps(row) for row in rows), encoding='utf8')
        return transcripts.parse_claude(str(path)).turns[0]
    assert not read().complete
    assert read().answer == ''
    rows.append({'type': 'system', 'subtype': 'turn_duration'})
    assert read().complete and not read().answer


def test_history_search_preserves_original_indices(qapp):
    from sdd.session_dialog import HistoryStartPicker
    picker = HistoryStartPicker()
    picker.load({'rows': [('早', '初次'), ('相同', '重复'), ('相同', '独特回答')], 'times': [0, 0, 1200000000]})
    picker.search.setText('独特回答')
    assert picker.combo.count() == 1 and picker.combo.currentData() == 2
    picker.search.setText('2008')
    assert picker.combo.currentData() == 2
    picker.search.setText('无匹配')
    assert picker.combo.currentData() == -1


def test_codex_context_does_not_finish_the_first_user_turn(tmp_path):
    path = tmp_path / "rollout.jsonl"
    def message(role, *texts):
        return {"type": "response_item", "payload": {"type": "message", "role": role,
                "content": [{"type": "input_text", "text": text} for text in texts]}}
    rows = [message("user", "# AGENTS.md instructions", "<environment_context>cwd</environment_context>"),
            message("user", "long task"), {"type": "event_msg", "payload": {"type": "item_completed", "item": {
                "type": "UserMessage", "content": [{"type": "text", "text": "long task"}]}}}]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf8")
    turns = transcripts.parse_codex(str(path)).turns
    assert len(turns) == 1 and turns[0].prompt == "long task" and not turns[0].complete
