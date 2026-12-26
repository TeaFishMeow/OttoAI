"""纯逻辑：数据模型、节点重要性、上下文构造、OCR 定位、JSON 解析、快捷键解析、HTTP 流式。"""
from sdd import ai, layout
from sdd.ai import Client, ChatImage, locate, parse_json
from sdd.store import DONE, DRAFT, Gloss, Store, Term
from sdd.winhooks import parse_hotkey

PNG_1PX = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                        "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")


def make_tree(st):
    a = st.add_node(None, "根问题", status=DONE, answer="a")
    b = st.add_node(a.id, "链1", status=DONE, answer="b")
    c = st.add_node(b.id, "链2", status=DONE, answer="c")
    d1 = st.add_node(c.id, "分叉1", status=DONE, answer="d1")
    d2 = st.add_node(c.id, "分叉2", status=DONE, answer="d2")
    return a, b, c, d1, d2


def test_store_roundtrip(home):
    st = Store(str(home))
    cap = st.add_capture_png(PNG_1PX, 1, 1, [10, 20, 1, 1])
    a, b, c, d1, d2 = make_tree(st)
    from sdd.store import Attachment
    st.nodes[d2.id].attachments.append(Attachment(cap.id))
    st.save()
    st2 = Store(str(home))
    assert set(st2.nodes) == set(st.nodes)
    assert [n.id for n in st2.path_to(d2.id)] == [a.id, b.id, c.id, d2.id]
    assert st2.nodes[d2.id].attachments[0].capture_id == cap.id
    assert st2.capture_png(cap.id) == PNG_1PX
    st2.delete_subtree(c.id)
    assert set(st2.nodes) == {a.id, b.id}


def test_interrupted_stream_recovers(home):
    st = Store(str(home))
    n = st.add_node(None, "q", status="streaming", answer="半截")
    st.save()
    assert Store(str(home)).nodes[n.id].status == DONE


def test_resolve_mode(home):
    st = Store(str(home))
    a, b, c, d1, d2 = make_tree(st)
    m = lambda n, act=None: layout.resolve_mode(st, n, act)
    assert m(a) == "card"          # 根
    assert m(b) == "dot"           # 直链中间：不重要
    assert m(c) == "card"          # 分叉点：重要
    assert m(d1) == "card"         # 叶子
    assert m(d1, d1.id) == "open"  # 当前激活
    assert m(b, c.id) == "dot"     # 激活节点的父亲不跟着变大（「点一个，周围也展开」）
    b.mode = "open"                # 用户覆盖优先
    assert m(b) == "open"
    draft = st.add_node(d1.id, "", status=DRAFT)
    assert m(draft) == "open"


def test_visible_terms_threshold():
    ts = [Term("1", "a", [0, 0, 1, 1], 0.2), Term("2", "b", [0, 0, 1, 1], 0.6), Term("3", "c", [0, 0, 1, 1], 0.9)]
    assert len(layout.visible_terms(ts, 0.0)) == 3
    assert [t.text for t in layout.visible_terms(ts, 0.5)] == ["b", "c"]
    assert layout.visible_terms(ts, 0.95) == []


def test_build_context_image_budget(home):
    from sdd.store import Attachment
    st = Store(str(home))
    caps = [st.add_capture_png(PNG_1PX, 1, 1).id for _ in range(6)]
    a = st.add_node(None, "q1", caps[:3], DONE, answer="ans1")
    b = st.add_node(a.id, "q2", caps[3:6], DRAFT)
    turns = layout.build_context(st, b.id, max_images=4)
    assert [t[0] for t in turns] == ["user", "assistant", "user"]
    assert len(turns[2][2]) == 3 and len(turns[0][2]) == 1
    assert "省略" in turns[0][1]


def test_locate_latin_and_partial():
    lines = [[{"text": "The", "rect": [0, 0, 30, 10]}, {"text": "monad", "rect": [40, 0, 50, 10]},
              {"text": "transformer", "rect": [100, 0, 110, 10]}]]
    r = locate("monad transformer", lines)
    assert len(r) == 1 and r[0][0] == 40 and abs(r[0][0] + r[0][2] - 210) < 1e-6
    r2 = locate("trans", lines)  # 词内片段，按字符比例插值
    assert abs(r2[0][0] - 100) < 1e-6 and abs(r2[0][2] - 50) < 1e-6


def test_locate_cjk_chars():
    chars = "我们使用梯度下降法"
    lines = [[{"text": ch, "rect": [i * 20, 5, 20, 20]} for i, ch in enumerate(chars)]]
    r = locate("梯度下降", lines, 0)
    assert r == [[80, 5, 80, 20]]
    assert ai.join_words(["梯", "度", "SGD", "法"]) == "梯度 SGD 法"


def test_parse_json_fenced():
    assert parse_json('```json\n{"terms": []}\n```') == {"terms": []}
    assert parse_json('好的：{"terms":[{"text":"x"}]} 完') == {"terms": [{"text": "x"}]}
    assert parse_json("garbage") == {}


def test_hotkey_parse():
    assert parse_hotkey("Ctrl+Alt+Q") == (0x0003, ord("Q"))
    assert parse_hotkey("Win+Shift+F9") == (0x000C, 0x78)
    assert parse_hotkey("Ctrl+Alt+Space") == (0x0003, 0x20)
    assert parse_hotkey("Ctrl+Alt") is None
    assert parse_hotkey("Ctrl+Bogus") is None


def test_mock_gloss_and_chat():
    c = Client("mock")
    lines = [[{"text": "Kubernetes", "rect": [0, 0, 100, 10]}, {"text": "is", "rect": [110, 0, 20, 10]}]]
    out = c.gloss(b"", lines, "", 200, 20)
    assert out and out[0]["text"] == "Kubernetes" and 0 < out[0]["confusion"] <= 1
    got = []
    txt = c.stream("", [("user", "hi", [])], got.append)
    assert "离线演示" in txt and "".join(got) == txt


def test_anthropic_stream_and_gloss(fake_api):
    c = Client("anthropic", "sk-test-synthetic", fake_api.url, "claude-sonnet-5-5", "claude-haiku-5-5")
    deltas = []
    out = c.stream("sys", [("user", "问题", [ChatImage(PNG_1PX)]), ("assistant", "答", []), ("user", "再问", [])],
                   deltas.append)
    assert out == "假回答：你好，**世界**。" and len(deltas) > 1
    req = fake_api.requests[-1]
    hdrs = {k.lower(): v for k, v in req["headers"].items()}
    assert req["path"] == "/v1/messages" and hdrs["x-api-key"] == "sk-test-synthetic"
    assert hdrs["anthropic-version"] == "2023-06-01"
    body = req["body"]
    assert body["model"] == "claude-sonnet-5-5" and body["stream"] is True
    assert body["messages"][0]["content"][0]["type"] == "image"
    assert [m["role"] for m in body["messages"]] == ["user", "assistant", "user"]

    fake_api.gloss_reply = {"terms": [{"text": "monad", "line": 0, "confusion": 0.8, "brief": "一种抽象"}]}
    lines = [[{"text": "A", "rect": [0, 0, 10, 10]}, {"text": "monad", "rect": [20, 0, 50, 10]}]]
    terms = c.gloss(PNG_1PX, lines, "读者", 100, 20)
    assert terms == [{"text": "monad", "rect": [20.0, 0, 50.0, 10], "confusion": 0.8, "brief": "一种抽象"}]
    assert fake_api.requests[-1]["body"]["model"] == "claude-haiku-5-5"


def test_openai_stream_no_ocr_boxes(fake_api):
    c = Client("openai", "k", fake_api.url, "gpt-x", "gpt-mini")
    assert c.complete("s", [("user", "hi", [ChatImage(PNG_1PX)])]) == "假回答：你好，**世界**。"
    req = fake_api.requests[-1]
    assert req["path"] == "/chat/completions"
    assert req["body"]["messages"][1]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
    fake_api.gloss_reply = {"terms": [{"text": "foo", "box": [100, 200, 300, 400], "confusion": 2}]}
    t = c.gloss(PNG_1PX, None, "", 1000, 500)
    assert t[0]["rect"] == [100.0, 100.0, 200.0, 100.0] and t[0]["confusion"] == 1.0


def test_pin_term(home):
    st = Store(str(home))
    cap = st.add_capture_png(PNG_1PX, 1, 1)
    g = st.add_gloss(cap.id)
    t = Term("t1", "Kubernetes", [10, 10, 50, 12], 0.9, "容器编排", "详细解释")
    g.terms = [t]
    n = st.pin_term(g, t)
    assert n.status == DONE and n.answer == "详细解释" and n.origin == "gloss"
    assert n.attachments[0].capture_id == cap.id and n.attachments[0].strokes  # 自动框出该词


def test_pin_distinct_meanings_and_restore_legacy_pin(home):
    st = Store(str(home))
    g = st.add_gloss(st.add_capture_png(PNG_1PX, 1, 1).id)
    a = Term("a", "调", [10, 10, 16, 18], .9, "旋律的调性", "音乐")
    b = Term("b", "调", [80, 20, 16, 18], .9, "调整速度", "操作")
    g.terms = [a, b]
    old = st.pin_term(g, b)
    old.meta.clear()
    old.answer = "后来改过的答案"
    st.save()
    st = Store(str(home))
    g = st.glosses[g.id]
    assert st.pinned_node(g.capture_id, a.text, a.brief) is None
    assert st.pin_term(g, b).id == old.id
    assert st.pin_term(g, a).answer == a.detail
    assert st.pin_count(g.capture_id) == 2
    assert st.pinned_texts(g.capture_id) == {"调"}
    st.save()
    st = Store(str(home))
    assert st.pin_term(g, a).id != old.id and len(st.nodes) == 2
