"""Runtime UI localization.

Every user-facing string lives in a JSON catalog under sdd/locales/, keyed by
the Chinese source text used in the code. Chinese (zh.json) and English
(en.json) are both plain data; code only holds the keys.

Catalogs are loaded once at startup (set_language) and can be reloaded in
tests (load_catalog). tr() never raises: a missing catalog or key falls back
to the key (the Chinese source text).

Usage::

    from .i18n import tr
    label.setText(tr("保存"))
    self.notify(tr("录屏失败"), msg)
"""
from __future__ import annotations

import json
import os
from pathlib import Path

LANGUAGES = ("auto", "zh", "en")
SOURCE = "zh"
LOCALES_DIR = Path(__file__).resolve().parent / "locales"

_lang = SOURCE
_catalog: dict[str, str] = {}


def _catalog_path(lang: str) -> Path:
    return LOCALES_DIR / f"{lang}.json"


def _read(lang: str) -> dict:
    try:
        with open(_catalog_path(lang), encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): str(v) for k, v in data.items() if isinstance(v, str)}
    except (OSError, ValueError):
        return {}


def system_language() -> str:
    """UI language from the system locale; unknown locales mean Chinese."""
    import locale
    try:
        name = locale.getlocale()[0] or ""
    except (ValueError, TypeError):
        name = ""
    name = name or os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    return "en" if name.strip().lower().startswith("en") else SOURCE


def resolve(setting: str) -> str:
    """A saved setting (auto | zh | en) -> the language actually used."""
    if setting in ("zh", "en"):
        return setting
    return system_language()


def load_catalog(lang: str) -> dict:
    return _read(lang)


def set_language(setting: str) -> str:
    """Apply a setting (auto | zh | en); returns the effective language."""
    global _lang, _catalog
    _lang = resolve(setting)
    _catalog = load_catalog(_lang)
    return _lang


def language() -> str:
    return _lang


def catalog(lang: str = "en") -> dict:
    return load_catalog(lang)


def tr(text: str) -> str:
    """Translate a source key; unknown keys stay as-is."""
    if not _catalog:
        return text
    return _catalog.get(text, text)
