"""i18n: catalog completeness, Chinese default, English lookup, fallback, headless smoke."""
import ast
import json
from pathlib import Path

import pytest

from sdd import i18n

PKG = Path(__file__).resolve().parent.parent / "sdd"


def tr_keys() -> set:
    """Every catalog key the package can look up: tr() literals plus labels held in tables."""
    from sdd import canvas, icons, theme

    keys = set()
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.add(arg.value)
    keys |= {label for _icon, label, _key in canvas.NODE_ACTIONS.values()}
    keys |= {key for _icon, _label, key in canvas.NODE_ACTIONS.values() if "双击" in key}
    keys |= {label for _mode, label, _icon, _key in canvas.MODE_CHOICES}
    keys |= {text for _mode, text, tip in canvas.ForkDialog.MODES} | {tip for _mode, _t, tip in canvas.ForkDialog.MODES}
    keys |= {canvas.CanvasOverlay.TIP_CAPTURE, canvas.CanvasOverlay.TIP_RECORD, canvas.CanvasOverlay.TIP_GLOSS,
             canvas.CanvasOverlay.TIDY_SCALE, canvas.CanvasOverlay.TIDY_SCALE_TIP, canvas.CanvasOverlay.LEAF_NO_FOLLOWUP}
    keys |= set(icons.NAMES.values())
    keys |= {v["label"] for v in theme.THEMES.values()}
    return keys


@pytest.fixture(autouse=True)
def restore_language():
    yield
    i18n.set_language("zh")


def test_catalog_completeness():
    keys = tr_keys()
    en = i18n.catalog("en")
    zh = i18n.catalog("zh")
    assert keys, "expected tr() calls in the package"
    assert not keys - set(en), f"missing from en.json: {sorted(keys - set(en))[:10]}"
    assert not keys - set(zh), f"missing from zh.json: {sorted(keys - set(zh))[:10]}"
    assert not set(en) - keys, f"orphan keys in en.json: {sorted(set(en) - keys)[:10]}"
    assert set(en) == set(zh), "zh.json and en.json must have the same keys"
    assert all(v for v in en.values()), "every English entry must be non-empty"


def test_chinese_default_is_unchanged():
    src = "保存"
    assert i18n.set_language("zh") == "zh"
    assert i18n.tr(src) == src
    # No catalog configured: the key itself is the Chinese source text.
    i18n._catalog = {}
    assert i18n.tr(src) == src


def test_english_lookup():
    assert i18n.set_language("en") == "en"
    assert i18n.tr("保存") == "Save"
    assert i18n.tr("取消") == "Cancel"


def test_fallback_to_source_when_missing():
    i18n.set_language("en")
    assert i18n.tr("没有这条翻译的原文") == "没有这条翻译的原文"


def test_auto_follows_system_locale(monkeypatch):
    monkeypatch.setattr(i18n, "system_language", lambda: "en")
    assert i18n.resolve("auto") == "en"
    assert i18n.set_language("auto") == "en"
    monkeypatch.setattr(i18n, "system_language", lambda: "zh")
    assert i18n.resolve("auto") == "zh"


def test_unknown_locale_means_chinese(monkeypatch):
    monkeypatch.setattr("locale.getlocale", lambda: ("fr_FR", "UTF-8"))
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    monkeypatch.setenv("LANG", "fr_FR.UTF-8")
    assert i18n.system_language() == "zh"


def test_english_catalog_is_natural_not_source(qapp):
    """A sample of entries must actually differ from the Chinese source."""
    en = i18n.catalog("en")
    for key in ("保存", "取消", "发送", "退出", "设置"):
        assert en[key] != key


def test_headless_widgets_with_english(qapp, home):
    """Construct the main widgets offscreen with language=en without error."""
    from sdd.canvas import CanvasOverlay
    from sdd.config import Settings
    from sdd.settings_dialog import SettingsDialog
    from sdd.store import Store

    assert i18n.set_language("en") == "en"
    s = Settings()
    canvas = CanvasOverlay(Store(str(home)), s, lambda: None)
    dialog = SettingsDialog(s)
    try:
        assert canvas.composer.b_send.toolTip().endswith("Shift+Enter for a new line")
        labels = [dialog.language.itemText(i) for i in range(dialog.language.count())]
        assert labels == ["Auto", "中文", "English"]
    finally:
        canvas.deleteLater()
        dialog.deleteLater()
