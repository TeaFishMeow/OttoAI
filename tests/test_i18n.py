"""i18n: catalog completeness, Chinese default, English lookup, fallback, headless smoke."""
import ast
import json
import re
from pathlib import Path

import pytest

from sdd import i18n

PKG = Path(__file__).resolve().parent.parent / "sdd"


def _constant_texts(tree: ast.Module) -> dict:
    """Module-level NAME -> the strings it can hold: a string constant, or a dict of strings.
    Used to follow tr(NAME), tr(NAME[key]) and tr(NAME.get(...)) back to their source text."""
    out = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        value = node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            texts = {value.value}
        elif isinstance(value, (ast.Tuple, ast.List)):
            texts = {e.value for e in value.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)}
        elif isinstance(value, ast.Dict):
            texts = {v.value for v in value.values if isinstance(v, ast.Constant) and isinstance(v.value, str)}
        else:
            continue
        for target in node.targets:
            if isinstance(target, ast.Name):
                out[target.id] = texts
    return out


def _tr_argument_names(arg: ast.expr) -> set:
    """The module-level names a tr() argument reads: NAME, NAME[...] or NAME.get(...)."""
    if isinstance(arg, ast.Name):
        return {arg.id}
    if isinstance(arg, ast.Subscript) and isinstance(arg.value, ast.Name):
        return {arg.value.id}
    if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Attribute) and isinstance(arg.func.value, ast.Name):
        return {arg.func.value.id}
    return set()


def _conditional_keys(arg: ast.expr) -> set:
    """Keys inside tr("a" if cond else "b") / tr(x or "b"): every string branch is a possible key."""
    if isinstance(arg, ast.IfExp):
        return _conditional_keys(arg.body) | _conditional_keys(arg.orelse)
    if isinstance(arg, ast.BoolOp):
        return set().union(*(_conditional_keys(v) for v in arg.values))
    if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
        return {arg.value}
    return set()


def tr_keys() -> set:
    """Every catalog key the package can look up: tr() literals, tr() of module-level string
    constants / string-valued dicts, plus labels held in tables."""
    from sdd import canvas, icons, theme

    keys = set()
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        consts = _constant_texts(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.add(arg.value)
                keys |= _conditional_keys(arg)
                for name in _tr_argument_names(arg):
                    keys |= consts.get(name, set())
    keys |= {label for _icon, label, _key in canvas.NODE_ACTIONS.values()}
    keys |= {canvas.NODE_ACTIONS[n][2] for n in ("open", "card")}          # "double-click" shortcut hints
    keys |= {label for _mode, label, _icon, _key in canvas.MODE_CHOICES}
    keys |= {text for _mode, text, _tip in canvas.ForkDialog.MODES}
    keys |= {tip for _mode, _text, tip in canvas.ForkDialog.MODES}
    keys |= {canvas.CanvasOverlay.TIP_CAPTURE, canvas.CanvasOverlay.TIP_RECORD, canvas.CanvasOverlay.TIP_GLOSS,
             canvas.CanvasOverlay.TIDY_SCALE, canvas.CanvasOverlay.TIDY_SCALE_TIP, canvas.CanvasOverlay.LEAF_NO_FOLLOWUP}
    from sdd import config

    keys |= set(config.DEFAULT_PRESETS)          # stored as catalog keys, translated when shown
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
    key = "settings_dialog.save"
    assert i18n.set_language("zh") == "zh"
    assert i18n.tr(key) == "保存"
    # No catalog configured: the key itself comes back.
    i18n._catalog = {}
    assert i18n.tr(key) == key


def test_english_lookup():
    assert i18n.set_language("en") == "en"
    assert i18n.tr("settings_dialog.save") == "Save"
    assert i18n.tr("canvas.cancel") == "Cancel"


def test_fallback_to_key_when_missing():
    i18n.set_language("en")
    assert i18n.tr("no.such_key") == "no.such_key"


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
    """A sample of entries must actually differ from the Chinese text."""
    en = i18n.catalog("en")
    zh = i18n.catalog("zh")
    for key in ("settings_dialog.save", "canvas.cancel", "canvas.send", "app.quit", "canvas.settings"):
        assert en[key] != zh[key]


CJK = re.compile(r"[\u4e00-\u9fff]")


def test_catalog_keys_are_ascii_identifiers():
    """The requirement: no Chinese text as a catalog key; stable ASCII "<namespace>.<slug>" keys."""
    for lang in ("zh", "en"):
        cat = i18n.catalog(lang)
        assert cat, f"{lang}.json must not be empty"
        bad = [k for k in cat if CJK.search(k)]
        assert not bad, f"{lang}.json has CJK keys: {bad[:5]}"
        malformed = [k for k in cat if not re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)+", k)]
        assert not malformed, f"{lang}.json has malformed keys: {malformed[:5]}"


def test_literal_tr_keys_exist_in_both_catalogs():
    """Every literal key passed to tr("...") anywhere in the package is in both catalogs."""
    en, zh = i18n.catalog("en"), i18n.catalog("zh")
    used = set()
    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    used.add(arg.value)
    assert used
    assert not used - set(en), f"missing from en.json: {sorted(used - set(en))[:10]}"
    assert not used - set(zh), f"missing from zh.json: {sorted(used - set(zh))[:10]}"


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
