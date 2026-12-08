"""OCR：拿到每个词的精确位置，划线才能准确贴在文字下方。

优先级：
1. Windows 自带 OCR（Windows.Media.Ocr，通过 pywinrt），本地、快、免费、离线。
2. tesseract 命令行（如果在 PATH 上）。
3. 都没有 -> 返回 None，由视觉模型直接给出位置（较不准）。

返回格式：lines = [[{"text": str, "rect": [x, y, w, h]}, ...], ...]，坐标为输入图片像素。
"""
from __future__ import annotations

import asyncio
import csv
import io
import os
import shutil
import subprocess
import sys
import tempfile
from typing import Optional

from .i18n import tr

_backend_cache: Optional[str] = None


def backend() -> str:
    global _backend_cache
    if _backend_cache is None:
        _backend_cache = "none"
        if os.environ.get("SDD_OCR") == "none":
            pass
        elif sys.platform == "win32":
            try:
                import winrt.windows.media.ocr  # noqa: F401
                _backend_cache = "windows"
            except Exception:
                pass
        if _backend_cache == "none" and os.environ.get("SDD_OCR") != "none" and shutil.which("tesseract"):
            _backend_cache = "tesseract"
    return _backend_cache


def recognize(png: bytes, lang: str = "", scale: float = 1.0) -> Optional[list]:
    """scale：调用方若已把图放大了 scale 倍再传进来，结果坐标会除回去。"""
    b = backend()
    try:
        if b == "windows":
            lines = asyncio.run(_win_ocr(png, lang))
        elif b == "tesseract":
            lines = _tesseract(png, lang)
        else:
            return None
    except Exception as e:  # OCR 失败不应让划线整体失败
        print("[ocr] failed:", repr(e), file=sys.stderr)
        return None
    if scale != 1.0:
        for ln in lines:
            for w in ln:
                w["rect"] = [v / scale for v in w["rect"]]
    return lines


async def _win_ocr(png: bytes, lang: str):
    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter, InMemoryRandomAccessStream

    stream = InMemoryRandomAccessStream()
    writer = DataWriter(stream)
    writer.write_bytes(png)
    await writer.store_async()
    writer.detach_stream()
    stream.seek(0)
    decoder = await BitmapDecoder.create_async(stream)
    bmp = await decoder.get_software_bitmap_async()
    engine = None
    if lang:
        try:
            from winrt.windows.globalization import Language
            engine = OcrEngine.try_create_from_language(Language(lang))
        except Exception:
            engine = None
    if engine is None:
        engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError(tr("ocr.ocr_language_pack_installed_windows"))
    res = await engine.recognize_async(bmp)
    lines = []
    for line in res.lines:
        words = []
        for w in line.words:
            r = w.bounding_rect
            words.append({"text": w.text, "rect": [r.x, r.y, r.width, r.height]})
        if words:
            lines.append(words)
    return lines


_TESS_LANG = {"zh-Hans-CN": "chi_sim+eng", "zh-CN": "chi_sim+eng", "en-US": "eng", "ja-JP": "jpn+eng"}


def _tesseract(png: bytes, lang: str):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "in.png")
        with open(p, "wb") as f:
            f.write(png)
        args = ["tesseract", p, "stdout", "--psm", "3", "tsv"]
        tl = _TESS_LANG.get(lang)
        if tl:
            args[3:3] = ["-l", tl]
        out = subprocess.run(args, capture_output=True, timeout=60, check=True).stdout.decode("utf-8", "replace")
    groups: dict = {}
    for row in csv.DictReader(io.StringIO(out), delimiter="\t", quoting=csv.QUOTE_NONE):
        t = (row.get("text") or "").strip()
        if row.get("level") != "5" or not t:
            continue
        key = (row["block_num"], row["par_num"], row["line_num"])
        groups.setdefault(key, []).append(
            {"text": t, "rect": [float(row["left"]), float(row["top"]), float(row["width"]), float(row["height"])]})
    return list(groups.values())


def lines_text(lines: Optional[list]) -> str:
    from .ai import join_words
    if not lines:
        return ""
    return "\n".join(join_words([w["text"] for w in ln]) for ln in lines)
