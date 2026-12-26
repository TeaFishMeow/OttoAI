"""终端慢查询、交错输入与增量记录回放。不连接用户的真实终端。"""
from unittest.mock import Mock

import pytest

from sdd import sessions, transcripts
from sdd.mux import Mux, MuxError, MuxTimeout
from sdd.store import AgentSession, DONE, DRAFT, ERROR
from test_ui import app  # noqa: F401


def test_claude_end_marker_and_body_in_separate_writes():
    state = transcripts._ClaudeState()
    def read(*events):
        return transcripts.parse_claude('tid.jsonl', events, state=state).turns[-1]
    def block(mid, kind, **extra):
        return {'type': 'assistant', 'message': {'id': mid, 'content': [{'type': kind, 'text': '正文'}], **extra}}
    first = read({'type': 'user', 'message': {'content': '问题'}}, block('a', 'thinking', stop_reason='end_turn'))
    assert not first.complete and not first.answer
    assert read(block('a', 'text')).complete
    assert not read(block('b', 'text')).complete
    assert not read(block('b', 'tool_use')).complete


def attach(app):
    ses = AgentSession('id', 'psmux', 'w', 'codex', '0', '0', '%1')
    ses.transcript_id = 'tid'
    ses.aligned = 'tid'
    head = app.store.add_session(ses)
    return ses, head


def rows(*turns):
    return sessions.record_rows(transcripts.Transcript('codex', '', 'tid', turns=list(turns)))


def test_late_binding_and_late_final_preserve_identity(app):
    ses, head = attach(app)
    ses.aligned = ''
    old = transcripts.HTurn('继续', '接入以前', complete=True, ts=ses.created - 10)
    new = transcripts.HTurn('继续', '第一段', complete=True, ts=ses.created + 1)
    ses.last_key = old.key
    mgr = app.sessions
    mgr._reconcile(ses, [], 'idle', rows(old, new))
    first = app.store.session_tail(ses.id)
    assert first.parent == head.id and first.answer == '第一段'
    new.answer = '第一段\n\n完整结果'
    nxt = transcripts.HTurn('新问题', '新回答', complete=True)
    mgr._reconcile(ses, [], 'idle', rows(old, new, nxt))
    assert first.answer == new.answer and first.meta['tindex'] == 1
    assert [n.answer for n in app.store.session_chain(ses.id)[1:]] == [new.answer, nxt.answer]
    assert not mgr._reconcile(ses, [], 'idle', rows(old, new, nxt))


@pytest.mark.parametrize('live', [True, False])
def test_terminal_interrupt_blocks_queue(app, monkeypatch, live):
    ses, head = attach(app)
    mgr = app.sessions
    q = app.store.add_node(head.id, '排队', (), DRAFT, session_id=ses.id)
    q.meta['queue'] = {'at': 1}
    t = transcripts.HTurn('终端里输入')
    if live:
        mgr._reconcile(ses, [], 'busy', rows(t))
    t.complete = t.interrupted = True
    mgr._reconcile(ses, [], 'idle', rows(t))
    n = app.store.settled_tail(ses.id)
    assert n.status == DONE and n.meta['interrupted'] and q.parent == n.id
    monkeypatch.setattr(mgr, 'submit', Mock())
    mgr._dispatch(ses, 'idle')
    assert ses.queue_paused
    mgr.submit.assert_not_called()


@pytest.mark.parametrize("stopped", [False, True])
@pytest.mark.parametrize("new_prompt", ["其他提问", "继续"])
def test_replaced_record_cannot_answer_a_different_turn(app, stopped, new_prompt):
    ses, head = attach(app)
    mgr = app.sessions
    original = transcripts.HTurn("继续", ts=100.25, steps=[("say", "进展")])
    mgr._reconcile(ses, [], "busy", rows(original))
    previous = app.store.session_tail(ses.id)
    if stopped:
        mgr.stop_waiting(previous.id)
    replacement = transcripts.HTurn(new_prompt, "新回答", complete=True, ts=130.2)
    mgr._reconcile(ses, [], "idle", rows(replacement))
    mgr._reconcile(ses, [], "idle", rows(replacement))
    first, second = app.store.session_chain(ses.id)[1:]
    assert first is previous and first.status == ERROR and first.answer != "新回答"
    assert not first.meta.get("live") and first.id not in mgr.live
    assert second.parent == first.id and second.prompt == new_prompt and second.answer == "新回答"


def test_change_of_transcript_retires_live_progress_and_pauses_queue(app):
    ses, head = attach(app)
    mgr = app.sessions
    queued = app.store.add_node(head.id, "稍后", (), DRAFT, session_id=ses.id)
    queued.meta["queue"] = {"at": 1}
    mgr._reconcile(ses, [], "busy", rows(transcripts.HTurn("继续", steps=[("say", "进展")])))
    running = app.store.settled_tail(ses.id)
    assert running.id in mgr.live
    mgr._apply_bind(ses, {"bind": "new"})
    assert running.id not in mgr.live and running.status == ERROR
    assert ses.queue_paused and app.store.queue_of(ses.id) == [queued]
    assert not queued.meta.get("submitted_at")


@pytest.mark.parametrize("keep_prefix", [False, True])
def test_replaced_record_retains_old_answers_and_follows_the_new_tail(app, keep_prefix):
    ses, head = attach(app)
    mgr = app.sessions
    prefix = transcripts.HTurn("原问题", "原答案", complete=True, ts=10.5)
    first = transcripts.HTurn("继续", "第一次", complete=True, ts=20.1)
    mgr._reconcile(ses, [], "idle", rows(prefix, first))
    previous = app.store.session_tail(ses.id)
    # 重写期间先看到残缺的记录，之后同一序号可能再次出现同一句话。
    mgr._reconcile(ses, [], "idle", rows(prefix))
    second = transcripts.HTurn("继续", ts=30.1)
    replacement = [prefix, second] if keep_prefix else [second]
    mgr._reconcile(ses, [], "busy", rows(*replacement))
    current = app.store.session_tail(ses.id)
    assert current.parent == previous.id and previous.answer == "第一次"
    assert current.meta["live"] and current.meta["started"] == 30.1
    second.answer, second.complete = "第二次", True
    third = transcripts.HTurn("继续", "第三次", complete=True, ts=40.1)
    mgr._reconcile(ses, [], "idle", rows(*replacement, third))
    assert not mgr._reconcile(ses, [], "idle", rows(*replacement, third))
    assert [n.answer for n in app.store.session_chain(ses.id)[1:]] == ["原答案", "第一次", "第二次", "第三次"]


def test_stopped_turn_can_finish_without_remaining_live(app):
    ses, head = attach(app)
    mgr = app.sessions
    step = transcripts.HTurn("继续", ts=15.4)
    mgr._reconcile(ses, [], "busy", rows(step))
    n = app.store.session_tail(ses.id)
    mgr.stop_waiting(n.id)
    step.answer, step.complete = "同一轮的最终回答", True
    mgr._reconcile(ses, [], "idle", rows(step))
    assert n.status == DONE and n.answer == step.answer
    assert not any(n.meta.get(k) for k in ("live", "waiting", "stopped"))


def test_resumed_wait_cannot_attach_to_a_reused_index(monkeypatch):
    turn = transcripts.HTurn("继续", "另一个回答", complete=True, ts=30.2)
    rec = transcripts.Transcript("codex", "", "tid", turns=[turn])
    monkeypatch.setattr(sessions, "record_of", lambda *_: rec)
    vals = dict(transcript_id="tid", submitted_at=10.1, turn_started=10.3)
    with pytest.raises(sessions.SessionError, match="记录已变更"):
        sessions.wait_turn(Mock(), vals, "codex", turn.key, 0, lambda _: None, lambda: False,
                           poll=0.01, max_wait=1, resumed=True, r0=0, tindex=0, sent="继续")


def test_record_changes_between_paste_and_submit(monkeypatch):
    mux = Mock(backend="psmux")
    mux.in_mode.return_value = False
    pane = Mock(path="work", in_mode=False)
    vals = dict(agent_pid=41, agent_started="start", transcript_id="before")
    monkeypatch.setattr(sessions, "resolve", lambda *_: (pane, "claude"))
    monkeypatch.setattr(sessions, "record_of", lambda *_: None)
    monkeypatch.setattr(sessions, "claude_pid_session",
                        lambda *_: "after" if mux.paste_chunk.called else "before")
    def screen(*_):
        pasted = mux.paste_chunk.called
        return sessions.scr.Screen("claude", "draft" if pasted else "idle", "问题" if pasted else "", [])
    monkeypatch.setattr(sessions, "screen_of", screen)
    monkeypatch.setattr(sessions, "DELIVER_TIMEOUT", -1)
    with pytest.raises(sessions.SessionError):
        sessions.send_and_wait(mux, vals, "问题", lambda _: None, lambda: False)
    mux.paste_chunk.assert_called_once()
    mux.submit.assert_not_called()


def test_codex_dual_events_and_real_repeated_steer():
    def event(kind, **kwargs):
        return {'type': 'event_msg', 'payload': {'type': kind, **kwargs}}
    state = transcripts._CodexState()
    user = event('user_message', message='继续')
    item = event('item_completed', item={'type': 'UserMessage', 'content': [{'text': '继续'}]})
    transcripts.parse_codex('', [event('task_started'), user], state=state)
    rec = transcripts.parse_codex('', [item, item, user, event('agent_message', phase='commentary', message='正在看'),
                                       event('agent_message', phase='final_answer', message='结论'),
                                       event('task_complete', last_agent_message='结论')], state=state)
    t, = rec.turns
    assert t.steers == ['继续'] and t.answer == '结论'
    assert sessions.process_summary(t)['steps'] == [['steer', '继续'], ['say', '正在看']]


def test_explicit_final_wins_when_next_question_closed_old_event_stream():
    rec = transcripts.parse_codex('', [
        {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '第一问'}},
        {'type': 'event_msg', 'payload': {'type': 'agent_message', 'message': '中间说明'}},
        {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': '第一问'}},
        {'type': 'response_item', 'payload': {'type': 'message', 'role': 'assistant',
                                             'phase': 'final_answer', 'content': '最终正文'}},
        {'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '第二问'}},
    ])
    assert rec.turns[0].complete and rec.turns[0].answer == '最终正文'
    assert rec.turns[1].prompt == '第二问'


def test_slow_query_resamples_before_enter(monkeypatch):
    mux = Mock()
    mux.in_mode.return_value = False
    screens = [sessions.scr.Screen('codex', 'draft', text, []) for text in ('画布', '画布手输')]
    monkeypatch.setattr(sessions, 'screen_of', Mock(side_effect=screens))
    monkeypatch.setattr(sessions, 'resolve', lambda *_: (object(), 'codex'))
    monkeypatch.setattr(sessions, 'time', Mock(monotonic=Mock(side_effect=[0, 2])))
    with pytest.raises(sessions.SessionError, match='发生变化'):
        sessions._checked_input(mux, {}, object(), 'codex', lambda _: None, lambda: False, 0, verify=True)
    mux.submit.assert_not_called()


def test_unknown_mode_and_slow_list_panes():
    mux = Mux('psmux', exe='test')
    mux.run = Mock(return_value='')
    with pytest.raises(MuxError, match='滚动'):
        mux.in_mode(Mock(session='s', window='0', pane='0'))
    backend = Mock(available=True)
    backend.verify_target.side_effect = MuxTimeout('list-panes')
    with pytest.raises(sessions.SessionError) as exc:
        sessions.resolve(backend, dict(session='s', window='0', pane='0', pane_id='%1'))
    assert exc.value.state == 'unknown' and backend.verify_target.call_count == 2


def test_other_terminal_turn_does_not_confirm_canvas_send(monkeypatch):
    other = transcripts.Transcript('codex', '', 'tid', turns=[transcripts.HTurn('手输')])
    monkeypatch.setattr(sessions, 'record_of', lambda *_: other)
    monkeypatch.setattr(sessions, 'screen_of', lambda *_: sessions.scr.Screen('codex', 'busy', '', []))
    monkeypatch.setattr(sessions, 'DELIVER_TIMEOUT', -1)
    mux = Mock()
    with pytest.raises(sessions.SessionError, match='回执'):
        sessions.confirm_delivery(mux, {}, object(), 'codex', '画布', 0, lambda _: None, lambda: False)
    mux.submit.assert_not_called()
