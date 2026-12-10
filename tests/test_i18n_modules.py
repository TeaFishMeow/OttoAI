"""Module i18n: updater/agents/config/layout/qtutil/video keys render English under en, Chinese by default.

Assertions read the real catalog. EN_EXTRA only fills keys not merged yet (same convention
as test_i18n_prompts); test_scoped_keys_are_in_the_catalog fails loudly once a key is merged
but still missing from EN_EXTRA's source list.
"""
import os
import re

import pytest

from sdd import i18n

CJK = re.compile(r"[\u4e00-\u9fff]")

EN_EXTRA = {}


@pytest.fixture(autouse=True)
def restore_language():
    yield
    i18n.set_language("zh")


@pytest.fixture
def english(monkeypatch):
    """Switch to English, filling in catalog entries that are not merged yet."""
    def use():
        i18n.set_language("en")
        catalog = dict(i18n._catalog)
        for key, value in EN_EXTRA.items():
            catalog.setdefault(key, value)
        monkeypatch.setattr(i18n, "_catalog", catalog)
    return use


def test_scoped_keys_are_in_the_catalog():
    """Every tr() literal in the scoped modules is either in en.json or listed in EN_EXTRA."""
    import ast
    from pathlib import Path
    pkg = Path(__file__).resolve().parent.parent / "sdd"
    files = ["updater.py", "agents.py", "config.py", "layout.py", "qtutil.py", "ocr.py", "video.py", "winhooks.py"]
    keys = set()
    for name in files:
        tree = ast.parse((pkg / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.add(arg.value)
    en = i18n.catalog("en")
    unmerged = keys - set(en)
    assert unmerged <= set(EN_EXTRA), f"missing from en.json and EN_EXTRA: {sorted(unmerged - set(EN_EXTRA))}"
    # Fallbacks that the catalog already provides must be dropped so the real translations are tested.
    stale = set(EN_EXTRA) & set(en)
    assert not stale, f"remove from EN_EXTRA, now in en.json: {sorted(stale)}"


def test_updater_errors_and_signature_reasons(tmp_path, english):
    from sdd import updater

    i18n.set_language("zh")
    with pytest.raises(updater.UpdateError) as zh:
        updater.download("http://127.0.0.1:9/never", str(tmp_path / "x"), timeout=1)
    assert str(zh.value).startswith("下载失败：")

    english()
    with pytest.raises(updater.UpdateError) as en:
        updater.download("http://127.0.0.1:9/never", str(tmp_path / "x"), timeout=1)
    assert not CJK.search(str(en.value)) and str(en.value).startswith("Download failed")

    # signature check reasons are shown in the update tray failure text
    def sig(path):
        return ("Valid", "CN=OttoAI") if path == "cur" else ("Valid", "CN=Someone Else")

    i18n.set_language("zh")
    assert updater.check_signature("new", "cur", sig) == "新版签名者与当前版本不一致：CN=Someone Else"
    english()
    assert not CJK.search(updater.check_signature("new", "cur", sig))


def test_updater_blockers_are_translated(tmp_path, english):
    from sdd import updater
    from sdd.store import Store

    class Rec:
        state = "recording"

    st = Store(str(tmp_path))
    i18n.set_language("zh")
    assert updater.blockers(st, None, Rec()) == ["正在录屏"]
    english()
    assert updater.blockers(st, None, Rec()) == ["Recording the screen"]


def test_agent_label_is_translated(english):
    from sdd.agents import AgentInfo

    missing = AgentInfo("claude")
    i18n.set_language("zh")
    assert missing.label() == "Claude CLI：未找到"
    english()
    en = missing.label()
    assert not CJK.search(en) and en != "Claude CLI：未找到"

    i18n.set_language("zh")
    logged_in = AgentInfo("codex", path="/bin/codex", version="1.2.3", logged_in=True)
    assert logged_in.label() == "Codex CLI 1.2.3：已登录"
    english()
    assert logged_in.label() == "Codex CLI 1.2.3: signed in"

    unknown = AgentInfo("codex", path="/bin/codex", version="1.2.3", detail="why")
    i18n.set_language("zh")
    assert unknown.label() == "Codex CLI 1.2.3：状态未知（why）"


def test_default_presets_and_profile_translate(english):
    from sdd.config import DEFAULT_PRESETS, Settings

    i18n.set_language("zh")
    zh = Settings()
    assert zh.presets == [i18n.tr(k) for k in DEFAULT_PRESETS] == ["解释一下这是什么", "这里哪里有问题？",
                                                                  "翻译成中文", "总结要点", "下一步我该怎么做？"]
    assert zh.profile == "中文母语，熟悉日常英语和基础编程概念。"

    english()
    en = Settings()
    assert len(en.presets) == len(DEFAULT_PRESETS)
    assert all(not CJK.search(p) for p in en.presets)
    assert en.presets[0] == "Explain what this is" and en.presets[0] != zh.presets[0]
    assert not CJK.search(en.profile) and en.profile != zh.profile
    other = Settings()
    en.presets.append("extra")
    assert len(other.presets) == len(DEFAULT_PRESETS)      # fresh list per instance


def test_layout_context_text_is_translated(home, english):
    from sdd.layout import build_context
    from sdd.store import ERROR, Store

    st = Store(home)
    bad = st.add_node(None, "问", status=ERROR, answer="")
    leaf = st.add_node(bad.id, "又问")
    i18n.set_language("zh")
    assert build_context(st, leaf.id)[1][1] == "（上次回答失败）"
    english()
    assert not CJK.search(build_context(st, leaf.id)[1][1])


def test_video_error_is_translated(tmp_path, english):
    from sdd.video import AviReader

    p = tmp_path / "not.avi"
    p.write_bytes(b"nope")
    i18n.set_language("zh")
    with pytest.raises(ValueError, match="不是 AVI 文件"):
        AviReader(str(p))
    english()
    with pytest.raises(ValueError) as en:
        AviReader(str(p))
    assert not CJK.search(str(en.value)) and str(en.value) != "不是 AVI 文件"


def test_video_frame_labels_are_translated(home, english):
    from sdd.qtutil import attachment_images
    from sdd.store import Attachment, Capture, Store
    from sdd.video import AviWriter

    st = Store(home)
    w = AviWriter(os.path.join(home, "clip.avi"), 4, 4, 10.0)
    for _ in range(2):
        w.add_jpeg(b"\xff\xd8fake\xff\xd9")
    w.close()
    cap = Capture("c1", "poster.png", 4, 4)
    cap.kind, cap.video, cap.fps, cap.duration = "video", "clip.avi", 10.0, 0.2
    st.captures[cap.id] = cap
    att = Attachment(cap.id)

    i18n.set_language("zh")
    zh = [im.label for im in attachment_images(st, att)]
    assert zh[0].startswith("【录屏】时长 0.2 秒") and "帧 1/2 · t=0.0s" in zh[0]
    english()
    en = [im.label for im in attachment_images(st, att)]
    assert len(en) == len(zh) == 2
    assert not CJK.search("".join(en)) and en != zh


def test_agent_prompt_assembly_is_translated(english):
    from sdd.agents import _flatten

    turns = [("user", "q1", []), ("assistant", "a1", []), ("user", "q2", [])]
    i18n.set_language("zh")
    zh = "\n".join(v for k, v in _flatten("sys", turns, for_codex=False)[0] if k == "text")
    assert "【用户·当前问题】" in zh and "【助手之前的回答】" in zh
    english()
    en = "\n".join(v for k, v in _flatten("sys", turns, for_codex=False)[0] if k == "text")
    assert not CJK.search(en) and "[User · current question]" in en
    # Codex gets the system block and image placeholders as text
    from sdd.ai import ChatImage
    img = ChatImage(b"png", "frame-label")
    with_img = [("user", "q1", [img]), ("user", "q2", [])]
    codex = "\n".join(v for k, v in _flatten("sys", with_img, for_codex=True)[0] if k == "text")
    assert not CJK.search(codex) and "[System notes]" in codex and "[Image 1] frame-label" in codex


