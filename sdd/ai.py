"""模型调用。只用标准库 urllib，支持流式。

provider:
- anthropic: Messages API
- openai: 任何 OpenAI 兼容的 /chat/completions（含本地 Ollama、LM Studio、各家中转）
- mock: 离线演示，确定性输出，用于测试与无 key 试用
"""
from __future__ import annotations

import base64
import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Callable, Iterable, Optional
from .i18n import tr

# Prompt text lives in the catalogs under these keys; translate at call time so a
# language switch applies without reimporting this module.
SYSTEM_CHAT = "ai.chat_system_prompt"

SYSTEM_GLOSS = "ai.gloss_system_prompt"


def system_chat() -> str:
    return tr(SYSTEM_CHAT)


def system_gloss() -> str:
    return tr(SYSTEM_GLOSS)


@dataclass
class ChatImage:
    png: bytes
    label: str = ""                # 放在图片前的文字说明（例如录屏帧的时间戳）


class AIError(Exception):
    pass


# ---------------------------------------------------------------- HTTP
def _post(url: str, headers: dict, body: dict, timeout=120):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"content-type": "application/json", **headers})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        msg = e.read().decode("utf-8", "replace")[:800]
        raise AIError(f"HTTP {e.code}: {msg}") from None
    except urllib.error.URLError as e:
        raise AIError(tr("ai.network_error").format(reason=e.reason)) from None


def _sse_lines(resp) -> Iterable[str]:
    for raw in resp:
        line = raw.decode("utf-8", "replace").strip()
        if line.startswith("data:"):
            yield line[5:].strip()


def _b64(png: bytes) -> str:
    return base64.b64encode(png).decode("ascii")


# ---------------------------------------------------------------- 消息构造
def _anthropic_messages(turns):
    msgs = []
    for role, text, images in turns:
        content = []
        for im in images:
            if im.label:
                content.append({"type": "text", "text": im.label})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                        "data": _b64(im.png)}})
        content.append({"type": "text", "text": text or tr("agents.see_image")})
        if msgs and msgs[-1]["role"] == role:
            msgs[-1]["content"].extend(content)
        else:
            msgs.append({"role": role, "content": content})
    return msgs


def _openai_messages(system, turns):
    msgs = [{"role": "system", "content": system}]
    for role, text, images in turns:
        if role == "assistant":
            msgs.append({"role": "assistant", "content": text})
            continue
        content = []
        for im in images:
            if im.label:
                content.append({"type": "text", "text": im.label})
            content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + _b64(im.png)}})
        content.append({"type": "text", "text": text or tr("agents.see_image")})
        msgs.append({"role": "user", "content": content})
    return msgs


# ---------------------------------------------------------------- 客户端
class Client:
    def __init__(self, provider: str, key: str = "", base: str = "", chat_model: str = "",
                 fast_model: str = "", cli: Optional[dict] = None):
        self.provider = provider
        self.key = key
        self.base = base.rstrip("/")
        self.chat_model = chat_model
        self.fast_model = fast_model
        self.cli = cli or {}       # claude_model / claude_fast_model / codex_model / timeout
        self.agent = None          # 解析后的 agents.AgentInfo（CLI 后端）

    @classmethod
    def from_settings(cls, s) -> "Client":
        p = s.effective_provider
        base = s.anthropic_base if p == "anthropic" else s.openai_base
        cli = {"claude_model": s.claude_cli_model, "claude_fast_model": s.claude_cli_fast_model,
               "codex_model": s.codex_cli_model, "timeout": s.cli_timeout}
        return cls(p, s.key_for(p), base, s.chat_model, s.fast_model, cli)

    def resolve(self, wait: float = 30.0) -> str:
        """在推理线程里解析 auto / CLI 后端（可能等待后台检测完成；GUI 线程不调用它）。失败透明：抛错而不是冒充。"""
        from .agents import REGISTRY
        if self.provider == "auto":
            REGISTRY.wait(wait)
            info = REGISTRY.first_usable()
            self.provider = (info.kind + "-cli") if info else "mock"
        if self.provider in ("claude-cli", "codex-cli"):
            kind = self.provider.split("-")[0]
            infos = REGISTRY.wait(wait)
            info = infos.get(kind)
            if info is None:
                raise AIError(tr("ai.cli_detected_click_detect_again").format(kind=kind))
            if not info.usable:
                raise AIError(info.label())
            self.agent = info
        return self.provider

    # turns: [(role, text, [ChatImage])]
    def stream(self, system: str, turns, on_delta: Callable[[str], None], fast=False,
               max_tokens=2048, cancel: Optional[Callable[[], bool]] = None) -> str:
        model = self.fast_model if fast else self.chat_model
        out = []

        def emit(t):
            out.append(t)
            on_delta(t)

        self.resolve()
        if self.provider in ("claude-cli", "codex-cli"):
            from . import agents
            timeout = float(self.cli.get("timeout") or 180)
            try:
                if self.provider == "claude-cli":
                    m = self.cli.get("claude_fast_model" if fast else "claude_model") or ""
                    agents.run_claude(self.agent.path, system, turns, emit, m, timeout, cancel)
                else:
                    agents.run_codex(self.agent.path, system, turns, emit, self.cli.get("codex_model") or "",
                                     fast, timeout, cancel)
            except agents.CliError as e:
                raise AIError(str(e)) from None
            except OSError as e:
                raise AIError(tr("ai.could_not_start").format(path=self.agent.path, err=e)) from None
            return "".join(out)

        if self.provider == "mock":
            for chunk in _mock_chat(turns):
                if cancel and cancel():
                    break
                time.sleep(0.02)
                emit(chunk)
            return "".join(out)

        if self.provider == "anthropic":
            if not self.key:
                raise AIError(tr("ai.anthropic_api_key_set_enter"))
            body = {"model": model, "max_tokens": max_tokens, "system": system,
                    "messages": _anthropic_messages(turns), "stream": True}
            resp = _post(self.base + "/v1/messages",
                         {"x-api-key": self.key, "anthropic-version": "2023-06-01"}, body)
            with resp:
                for data in _sse_lines(resp):
                    if cancel and cancel():
                        break
                    try:
                        ev = json.loads(data)
                    except ValueError:
                        continue
                    if ev.get("type") == "content_block_delta" and ev["delta"].get("type") == "text_delta":
                        emit(ev["delta"]["text"])
                    elif ev.get("type") == "error":
                        raise AIError(str(ev.get("error")))
            return "".join(out)

        if self.provider == "openai":
            body = {"model": model, "max_tokens": max_tokens, "stream": True,
                    "messages": _openai_messages(system, turns)}
            headers = {"authorization": "Bearer " + self.key} if self.key else {}
            resp = _post(self.base + "/chat/completions", headers, body)
            with resp:
                for data in _sse_lines(resp):
                    if data == "[DONE]" or (cancel and cancel()):
                        break
                    try:
                        ev = json.loads(data)
                    except ValueError:
                        continue
                    for ch in ev.get("choices", []):
                        t = (ch.get("delta") or {}).get("content")
                        if t:
                            emit(t)
            return "".join(out)
        raise AIError(tr("ai.unknown_provider").format(provider=self.provider))

    def complete(self, system, turns, fast=False, max_tokens=2048, cancel=None) -> str:
        return self.stream(system, turns, lambda _t: None, fast=fast, max_tokens=max_tokens, cancel=cancel)

    # ------------------------------------------------ 划线：找出可能看不懂的词
    def gloss(self, png: bytes, lines: Optional[list], profile: str, img_w: int, img_h: int,
              cancel=None) -> list[dict]:
        """lines: OCR 结果 [[{text, rect:[x,y,w,h]}...], ...]；None 表示无 OCR，需要模型给框。
        返回 [{text, rect, confusion, brief}]（rect 已定位到图片像素坐标）。"""
        self.resolve()
        if self.provider == "mock":
            return _mock_gloss(lines)
        if lines:
            listing = "\n".join(f"{i}: {join_words([w['text'] for w in ln])}" for i, ln in enumerate(lines))
            ask = tr("ai.reader_profile_below_screen_capture").format(profile=profile, listing=listing) + \
                '{"terms":[{"text":"原文片段","line":行号,"confusion":0.0,"brief":"一句话解释"}]}'
        else:
            ask = tr("ai.reader_profile_read_screenshot_directly").format(profile=profile) + \
                '{"terms":[{"text":"原文片段","box":[x0,y0,x1,y1],"confusion":0.0,"brief":"一句话解释"}]}'
        raw = self.complete(system_gloss(), [("user", ask, [ChatImage(png)])], fast=True, max_tokens=4096,
                            cancel=cancel)
        data = parse_json(raw)
        items = data.get("terms", []) if isinstance(data, dict) else []
        out = []
        for it in items:
            text = str(it.get("text", "")).strip()
            if not text:
                continue
            conf = _clamp(it.get("confusion", 0.5))
            brief = str(it.get("brief", ""))
            if lines:
                for rect in locate(text, lines, it.get("line")):
                    out.append({"text": text, "rect": rect, "confusion": conf, "brief": brief})
            else:
                b = it.get("box")
                if isinstance(b, list) and len(b) == 4:
                    x0, y0, x1, y1 = [float(v) for v in b]
                    out.append({"text": text, "confusion": conf, "brief": brief,
                                "rect": [x0 * img_w / 1000, y0 * img_h / 1000,
                                         (x1 - x0) * img_w / 1000, (y1 - y0) * img_h / 1000]})
        return out

    def explain(self, term: str, png: bytes, context_text: str, profile: str, on_delta, cancel=None) -> str:
        ask = tr("ai.reader_profile_text_screenshot_using").format(profile=profile, text=context_text[:3000], term=term)
        return self.stream(system_chat(), [("user", ask, [ChatImage(png)])], on_delta, fast=True,
                           max_tokens=800, cancel=cancel)


# ---------------------------------------------------------------- 工具函数
def _clamp(v) -> float:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 0.5


def parse_json(raw: str):
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    try:
        return json.loads(raw)
    except ValueError:
        pass
    i, j = raw.find("{"), raw.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(raw[i:j + 1])
        except ValueError:
            return {}
    return {}


def _is_cjk(ch: str) -> bool:
    return "　" <= ch <= "鿿" or "＀" <= ch <= "￯"


def join_words(words: list[str]) -> str:
    """OCR 单词拼回行文本：CJK 之间不加空格。"""
    out = ""
    for w in words:
        if out and not (_is_cjk(out[-1]) and w and _is_cjk(w[0])):
            out += " "
        out += w
    return out


def _norm(s: str) -> str:
    return "".join(ch.lower() for ch in s if not ch.isspace())


def locate(term: str, lines: list, line_hint=None) -> list[list[float]]:
    """在 OCR 行里定位 term，返回所有出现处的矩形（按字符比例插值，支持跨词与词内片段）。"""
    needle = _norm(term)
    if not needle:
        return []
    order = list(range(len(lines)))
    if isinstance(line_hint, int) and 0 <= line_hint < len(lines):
        order.remove(line_hint)
        order.insert(0, line_hint)
    found = []
    for li in order:
        words = lines[li]
        chars = []  # (word_index, char_index, word_len)
        hay = ""
        for wi, w in enumerate(words):
            t = _norm(w["text"])
            for ci, ch in enumerate(t):
                chars.append((wi, ci, len(t)))
                hay += ch
        start = 0
        while True:
            k = hay.find(needle, start)
            if k < 0:
                break
            a, b = chars[k], chars[k + len(needle) - 1]
            ra, rb = words[a[0]]["rect"], words[b[0]]["rect"]
            x0 = ra[0] + ra[2] * a[1] / a[2]
            x1 = rb[0] + rb[2] * (b[1] + 1) / b[2]
            ys = [words[i]["rect"] for i in range(a[0], b[0] + 1)]
            y0 = min(r[1] for r in ys)
            y1 = max(r[1] + r[3] for r in ys)
            found.append([x0, y0, max(2.0, x1 - x0), y1 - y0])
            start = k + len(needle)
        if found and li == order[0] and isinstance(line_hint, int):
            break
    return found


def _mock_chat(turns):
    role, text, images = turns[-1]
    n_img = sum(len(t[2]) for t in turns)
    n_vid = sum(1 for t in turns for im in t[2] if im.label.startswith("【录屏"))
    depth = sum(1 for t in turns if t[0] == "user")
    vid = tr("ai.including_recording_segments").format(n=n_vid) if n_vid else ""
    times = [im.label.split("t=")[-1] for t in turns for im in t[2] if "t=" in im.label]
    tl = ("\n\n" + tr("ai.recording_frame_timestamps").format(times=", ".join(times))) if times else ""
    reply = tr("ai.offline_demo_mode_question_context").format(
        depth=depth, n_img=n_img, vid=vid, tl=tl, question=text.strip() or tr("ai.image_only"))
    for i in range(0, len(reply), 6):
        yield reply[i:i + 6]


def _mock_gloss(lines):
    out = []
    if not lines:
        return out
    seen = set()
    for ln in lines:
        for w in ln:
            t = w["text"].strip(".,;:!?()[]\"'“”，。：；！？（）")
            if len(t) < 4 or t.lower() in seen:
                continue
            seen.add(t.lower())
            conf = min(1.0, (len(t) - 3) / 9 + (0.25 if any(c.isupper() for c in t[1:]) else 0))
            for rect in locate(t, [ln]):
                out.append({"text": t, "rect": rect, "confusion": round(conf, 2),
                            "brief": tr("ai.demo_explanation_of").format(term=t)})
    return out
