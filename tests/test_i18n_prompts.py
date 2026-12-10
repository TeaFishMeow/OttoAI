"""Model prompt / message localization: Chinese stays byte-identical, English is translated, missing keys fall back."""
import urllib.error

import pytest

from sdd import ai, i18n


@pytest.fixture(autouse=True)
def restore_language():
    yield
    i18n.set_language("zh")


def _english_with(extra: dict, monkeypatch):
    """Real English catalog plus not-yet-merged keys, so these tests do not depend on catalog rollout."""
    catalog = dict(i18n.catalog("en"))
    catalog.update(extra)
    monkeypatch.setattr(i18n, "_catalog", catalog)
    return catalog


def test_chinese_prompt_is_unchanged():
    i18n.set_language("zh")
    zh = i18n.catalog("zh")
    assert ai.system_chat() == zh[ai.SYSTEM_CHAT]
    assert ai.system_gloss() == zh[ai.SYSTEM_GLOSS]
    assert "用中文" in ai.system_chat()


def test_english_prompt_differs_and_instructs_in_english():
    i18n.set_language("en")
    chat = ai.system_chat()
    gloss = ai.system_gloss()
    assert chat != i18n.catalog("zh")[ai.SYSTEM_CHAT]
    assert gloss != i18n.catalog("zh")[ai.SYSTEM_GLOSS]
    assert "Markdown" in chat and "用中文" not in chat
    assert "JSON" in gloss


def test_missing_prompt_key_falls_back_to_key(monkeypatch):
    i18n.set_language("en")
    monkeypatch.setattr(i18n, "_catalog", {})
    assert ai.system_chat() == ai.SYSTEM_CHAT
    assert ai.system_gloss() == ai.SYSTEM_GLOSS


def test_ai_error_message_is_translated(monkeypatch):
    i18n.set_language("en")
    _english_with({"ai.network_error": "Network error: {reason}"}, monkeypatch)

    def boom(*_a, **_k):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    with pytest.raises(ai.AIError) as err:
        ai._post("http://127.0.0.1:1/x", {}, {})
    assert str(err.value) == "Network error: timed out"

    # Chinese default stays byte-identical to the old message.
    i18n.set_language("zh")
    with pytest.raises(ai.AIError) as err:
        ai._post("http://127.0.0.1:1/x", {}, {})
    assert str(err.value) == "网络错误：timed out"


def test_mock_demo_answer_is_translated():
    i18n.set_language("en")
    reply = "".join(ai._mock_chat([("user", "what is this", [ai.ChatImage(b"png")])]))
    assert "Offline demo mode" in reply
    assert "You asked: “what is this”" in reply
    assert "离线演示" not in reply

    i18n.set_language("zh")
    zh = "".join(ai._mock_chat([("user", "what is this", [ai.ChatImage(b"png")])]))
    assert zh.startswith("**（离线演示模式）** 第 1 轮提问，上下文共 1 张截图。")
    assert "你问的是：「what is this」" in zh
