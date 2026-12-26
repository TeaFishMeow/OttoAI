"""HTTP 后端的出错与边界：流内报错、参数名回退、长度截断、HTTP 错误提示、划线结果容错。只用本地假服务与合成数据。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sdd.ai import TRUNCATED_NOTE, AIError, ChatImage, Client

PNG_1PX = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


class Scripted:
    """按顺序回放预设响应：每项 (status, content_type, body_bytes)。记录收到的请求体。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.bodies = []
        srv = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                srv.bodies.append(json.loads(self.rfile.read(int(self.headers["content-length"]))))
                status, ctype, body = srv.replies.pop(0)
                self.send_response(status)
                self.send_header("content-type", ctype)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def sse(*events):
    return "".join(f"data: {e if isinstance(e, str) else json.dumps(e)}\n\n" for e in events).encode()


@pytest.fixture
def scripted():
    made = []

    def make(replies):
        s = Scripted(replies)
        made.append(s)
        return s
    yield make
    for s in made:
        s.close()


def test_openai_error_inside_stream_is_raised(scripted):
    s = scripted([(200, "text/event-stream", sse({"error": {"message": "upstream exploded"}}, "[DONE]"))])
    c = Client("openai", "k", s.url, "m", "m")
    with pytest.raises(AIError, match="upstream exploded"):
        c.stream("s", [("user", "hi", [])], lambda _t: None)


@pytest.mark.parametrize("provider,partial", [
    ("openai", {"choices": [{"delta": {"content": "保留这段"}}]}),
    ("anthropic", {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "保留这段"}}),
])
def test_interrupted_stream_keeps_received_text_without_retry(scripted, provider, partial):
    srv = scripted([(200, "text/event-stream", sse(partial))])
    deltas = []
    with pytest.raises(AIError, match="提前结束"):
        Client(provider, "k", srv.url, "m", "m").stream("s", [], deltas.append)
    assert deltas == ["保留这段"]
    assert len(srv.bodies) == 1


@pytest.mark.parametrize("event", [
    {"choices": [None]}, {"choices": [{"delta": 4}]}, {"choices": [{"delta": {"content": [1]}}]},
    "truncated-json", {"choices": []},
])
def test_bad_or_empty_answer_is_not_success(scripted, event):
    srv = scripted([(200, "text/event-stream", sse(event, "[DONE]"))])
    with pytest.raises(AIError):
        Client("openai", "k", srv.url, "m", "m").complete("s", [])


def test_compatible_finish_without_done_and_refusal(scripted):
    packet = {"choices": [{"delta": {"refusal": "无法回答"}, "finish_reason": "stop"}]}
    srv = scripted([(200, "text/event-stream", sse(packet))])
    assert Client("openai", "k", srv.url, "m", "m").complete("s", []) == "无法回答"


def test_cancellation_prevents_post_and_retry(scripted, monkeypatch):
    from sdd import ai
    monkeypatch.setattr(ai, "RETRY_DELAYS", (0.0,))
    srv = scripted([(429, "application/json", b'{"error":"try later"}')])
    client = Client("openai", "k", srv.url, "m", "m")
    with pytest.raises(AIError, match="已取消"):
        client.complete("s", [], cancel=lambda: True)
    assert not srv.bodies
    with pytest.raises(AIError, match="已取消"):
        client.complete("s", [], cancel=lambda: bool(srv.bodies))
    assert len(srv.bodies) == 1


def test_retry_after_date_and_long_wait(monkeypatch):
    from email.utils import formatdate
    from types import SimpleNamespace
    from sdd import ai
    monkeypatch.setattr(ai.time, "time", lambda: 100)
    for value, expected in [(formatdate(113, usegmt=True), 13), ("90", 90), ("nan", 1.5), ("oops", 1.5)]:
        assert ai._retry_after(SimpleNamespace(headers={"retry-after": value}), 1.5) == expected


def test_openai_retries_with_max_completion_tokens(scripted):
    reject = json.dumps({"error": {"message": "Unsupported parameter: 'max_tokens' is not supported with this "
                                              "model. Use 'max_completion_tokens' instead."}}).encode()
    ok = sse({"choices": [{"delta": {"content": "好"}}]}, "[DONE]")
    s = scripted([(400, "application/json", reject), (200, "text/event-stream", ok)])
    c = Client("openai", "k", s.url, "m", "m")
    assert c.stream("s", [("user", "hi", [ChatImage(PNG_1PX)])], lambda _t: None, max_tokens=123) == "好"
    assert s.bodies[0]["max_tokens"] == 123 and "max_completion_tokens" not in s.bodies[0]
    assert s.bodies[1]["max_completion_tokens"] == 123 and "max_tokens" not in s.bodies[1]


def test_openai_other_400_not_retried(scripted):
    s = scripted([(400, "application/json", json.dumps({"error": {"message": "bad image"}}).encode())])
    c = Client("openai", "k", s.url, "m", "m")
    with pytest.raises(AIError, match="bad image"):
        c.stream("s", [("user", "hi", [])], lambda _t: None)
    assert len(s.bodies) == 1


def test_openai_length_truncation_noted(scripted):
    s = scripted([(200, "text/event-stream",
                   sse({"choices": [{"delta": {"content": "半句"}, "finish_reason": "length"}]}, "[DONE]"))])
    c = Client("openai", "k", s.url, "m", "m")
    assert c.stream("s", [("user", "hi", [])], lambda _t: None) == "半句" + TRUNCATED_NOTE


def test_anthropic_max_tokens_noted_but_not_for_fast(scripted):
    body = sse({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "半句"}},
               {"type": "message_delta", "delta": {"stop_reason": "max_tokens"}},
               {"type": "message_stop"})
    s = scripted([(200, "text/event-stream", body), (200, "text/event-stream", body)])
    c = Client("anthropic", "k", s.url, "m", "m")
    assert c.stream("s", [("user", "hi", [])], lambda _t: None) == "半句" + TRUNCATED_NOTE
    # 快模型的输出要被当成 JSON 解析（划线），不能混进提示文字
    assert c.complete("s", [("user", "hi", [])], fast=True) == "半句"


def test_anthropic_stream_error_message_is_readable(scripted):
    s = scripted([(200, "text/event-stream",
                   sse({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}))])
    c = Client("anthropic", "k", s.url, "m", "m")
    with pytest.raises(AIError) as ei:
        c.stream("s", [("user", "hi", [])], lambda _t: None)
    assert str(ei.value) == "Overloaded"


def test_http_error_has_hint_and_message(scripted):
    s = scripted([(401, "application/json",
                   json.dumps({"type": "error", "error": {"type": "authentication_error",
                                                          "message": "invalid x-api-key"}}).encode())])
    c = Client("anthropic", "k", s.url, "m", "m")
    with pytest.raises(AIError) as ei:
        c.stream("s", [("user", "hi", [])], lambda _t: None)
    msg = str(ei.value)
    assert msg.startswith("HTTP 401") and "Key" in msg and "invalid x-api-key" in msg
    assert "{" not in msg          # 不再把原始 JSON 甩给用户


def test_gloss_skips_malformed_items(scripted):
    reply = {"terms": ["oops", {"text": "monad", "line": "0", "confusion": "x"},
                       {"text": "bad", "box": ["a", 1, 2, 3]}, {"text": ""}]}
    text = json.dumps(reply)
    s = scripted([(200, "text/event-stream", sse({"choices": [{"delta": {"content": text}}]}, "[DONE]")),
                  (200, "text/event-stream", sse({"choices": [{"delta": {"content": text}}]}, "[DONE]"))])
    c = Client("openai", "k", s.url, "m", "m")
    lines = [[{"text": "A", "rect": [0, 0, 10, 10]}, {"text": "monad", "rect": [20, 0, 50, 10]}]]
    got = c.gloss(PNG_1PX, lines, "", 100, 20)
    assert [(t["text"], t["confusion"]) for t in got] == [("monad", 0.5)]
    # 无 OCR：坐标不是数字的项被跳过，而不是让整次划线报错
    assert c.gloss(PNG_1PX, None, "", 100, 20) == []


def test_overloaded_is_retried_before_output(scripted, monkeypatch):
    from sdd import ai
    monkeypatch.setattr(ai, "RETRY_DELAYS", (0.0, 0.0))
    busy = json.dumps({"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}).encode()
    ok = sse({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "好"}}, {"type": "message_stop"})
    s = scripted([(529, "application/json", busy), (200, "text/event-stream", ok)])
    c = Client("anthropic", "k", s.url, "m", "m")
    assert c.stream("s", [("user", "hi", [])], lambda _t: None) == "好"
    assert len(s.bodies) == 2


def test_retries_are_bounded_and_auth_errors_not_retried(scripted, monkeypatch):
    from sdd import ai
    monkeypatch.setattr(ai, "RETRY_DELAYS", (0.0, 0.0))
    busy = json.dumps({"error": {"message": "rate limited"}}).encode()
    s = scripted([(429, "application/json", busy)] * 3)
    c = Client("openai", "k", s.url, "m", "m")
    with pytest.raises(AIError, match="rate limited"):
        c.stream("s", [("user", "hi", [])], lambda _t: None)
    assert len(s.bodies) == 3
    s2 = scripted([(401, "application/json", busy)])
    with pytest.raises(AIError, match="HTTP 401"):
        Client("openai", "k", s2.url, "m", "m").stream("s", [("user", "hi", [])], lambda _t: None)
    assert len(s2.bodies) == 1


def test_missing_image_becomes_text_only():
    from sdd import agents, ai
    note = ChatImage(b"", "【原图已丢失】")
    turns = [("user", "问", [note, ChatImage(PNG_1PX, "帧 1")])]
    a = ai._anthropic_messages(turns)[0]["content"]
    assert [b["type"] for b in a] == ["text", "text", "image", "text"] and a[0]["text"] == "【原图已丢失】"
    o = ai._openai_messages("s", turns)[1]["content"]
    assert [b["type"] for b in o] == ["text", "text", "image_url", "text"]
    blocks, images = agents._flatten("s", turns, for_codex=True)
    assert images == [turns[0][2][1]]                        # 空图不写成文件、不占 [图片 k] 序号
    assert any(v == "【原图已丢失】" for k, v in blocks if k == "text")


def test_locate_ignores_out_of_range_hint():
    from sdd.ai import locate
    lines = [[{"text": "foo", "rect": [0, 0, 30, 10]}], [{"text": "foo", "rect": [0, 20, 30, 10]}]]
    assert len(locate("foo", lines, 99)) == 2           # 行号不对：按全部行找，而不是只看第 0 行
    assert len(locate("foo", lines, 1)) == 1            # 行号有效且命中：只取那一行


def test_gloss_box_corners_normalized(scripted):
    text = json.dumps({"terms": [{"text": "foo", "box": [300, 400, 100, 200], "confusion": 0.7}]})
    s = scripted([(200, "text/event-stream", sse({"choices": [{"delta": {"content": text}}]}, "[DONE]"))])
    c = Client("openai", "k", s.url, "m", "m")
    t = c.gloss(PNG_1PX, None, "", 1000, 500)
    assert t[0]["rect"] == [100.0, 100.0, 200.0, 100.0]
