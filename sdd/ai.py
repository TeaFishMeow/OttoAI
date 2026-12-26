"""模型调用。只用标准库 urllib，支持流式。

provider:
- anthropic: Messages API
- openai: 任何 OpenAI 兼容的 /chat/completions（含本地 Ollama、LM Studio、各家中转）
- mock: 离线演示，确定性输出，用于测试与无 key 试用
"""
from __future__ import annotations

import base64
import json
import math
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Callable, Iterable, Optional

SYSTEM_CHAT = (
    "你是一个常驻桌面的助手。用户会截取屏幕片段（可能带有红色圈画标记，标记处是用户关心的位置）并提问。"
    "回答简洁、直接、用中文（除非用户用别的语言）。优先回答圈画处。使用 Markdown。"
)

SYSTEM_GLOSS = (
    "你是阅读辅助器。用户在看屏幕上的一段内容，你要找出其中【这个读者】可能看不懂的词、术语、缩写、梗、专有名词、"
    "复杂短语或符号，并估计困惑度 confusion（0~1：1=几乎肯定看不懂，0.5=可能不懂，0.2=大多数人懂）。"
    "务必覆盖从低到高的不同困惑度（便于读者用阈值滑块调节），通常给 12~40 个。"
    "每项给一句极短的中文解释 brief（不超过 30 字）。只输出 JSON，不要任何其他文字。"
)


@dataclass
class ChatImage:
    png: bytes
    label: str = ""                # 放在图片前的文字说明（例如录屏帧的时间戳）


class AIError(Exception):
    pass


# ---------------------------------------------------------------- HTTP
TRUNCATED_NOTE = "\n\n（回答达到长度上限，后面被截断了。可以接着问「继续」。）"

_HTTP_HINTS = {
    401: "Key 无效或已过期，请在设置里检查",
    403: "没有权限使用这个模型或接口",
    404: "地址或模型名不对，请在设置里检查服务地址和模型",
    413: "请求太大（图片过多或过大），可以减少上下文图片数后再试",
    429: "请求太频繁或额度用完了，稍后再试",
    529: "服务暂时过载，稍后再试",
}


def _error_text(payload) -> str:
    """从各家错误 JSON 里取出人能读的那句：{"error":{"message":...}} / {"error":"..."} / {"message":...}。"""
    if isinstance(payload, dict):
        err = payload.get("error", payload)
        if isinstance(err, dict):
            return str(err.get("message") or err.get("type") or err)
        return str(err)
    return str(payload)


class _HTTPFail(AIError):
    def __init__(self, code: int, body: str):
        self.code, self.body = code, body
        try:
            detail = _error_text(json.loads(body))
        except ValueError:
            detail = body
        detail = detail.strip()[:600]
        hint = _HTTP_HINTS.get(code) or ("服务端出错，稍后再试" if code >= 500 else "")
        super().__init__(f"HTTP {code}" + (f"（{hint}）" if hint else "") + (f"：{detail}" if detail else ""))


RETRY_CODES = (429, 500, 502, 503, 504, 529)
RETRY_DELAYS = (1.5, 4.0)          # 还没开始输出时，限流/过载最多再试两次


def _retry_after(e, default: float) -> float:
    value = e.headers.get("retry-after") if e.headers else None
    if not value:
        return default
    try:
        delay = float(value)
    except (TypeError, ValueError):
        try:
            delay = parsedate_to_datetime(value).timestamp() - time.time()
        except (ValueError, TypeError, OverflowError, OSError):
            return default
    return max(0.0, delay) if math.isfinite(delay) else default


def _post(url: str, headers: dict, body: dict, timeout=120, cancel: Optional[Callable[[], bool]] = None):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"content-type": "application/json", **headers})
    for attempt in range(len(RETRY_DELAYS) + 1):
        if cancel and cancel():
            raise AIError("已取消")
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            with e:
                try:
                    body_text = e.read(16000).decode("utf-8", "replace")[:4000]
                except (OSError, HTTPException):
                    body_text = str(e.reason)
            if e.code not in RETRY_CODES or attempt >= len(RETRY_DELAYS):
                raise _HTTPFail(e.code, body_text) from None
            delay = _retry_after(e, RETRY_DELAYS[attempt])
            if delay > 15:    # 长期限流由用户稍后重试，尊重服务端给出的等待时间
                raise _HTTPFail(e.code, body_text) from None
            end = time.monotonic() + delay
            while (remaining := end - time.monotonic()) > 0:
                if cancel and cancel():
                    raise AIError("已取消") from None
                time.sleep(min(0.1, remaining))
        except urllib.error.URLError as e:
            raise AIError(f"网络错误：{e.reason}") from None
        except (OSError, HTTPException) as e:
            raise AIError(f"网络错误：{e or type(e).__name__}") from None


def _sse_events(resp) -> Iterable[dict]:
    """读出有内容的事件。截断的 JSON 不能静默跳过，否则会丢掉回答中的一段。"""
    try:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data:
                continue
            if data == "[DONE]":
                yield {"type": "message_stop"}
                return
            try:
                event = json.loads(data)
            except ValueError:
                raise AIError("回答数据不完整，已保留收到的内容。") from None
            if not isinstance(event, dict):
                raise AIError("服务返回了无法识别的回答格式。")
            if event.get("type") == "error" or event.get("error"):
                raise AIError(_error_text(event))
            yield event
    except (OSError, HTTPException) as e:
        # 流到一半断线/超时：给出可读的原因，已经收到的部分由调用方保留
        raise AIError(f"连接中断：{e or type(e).__name__}") from None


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
            if im.png:                     # 空 png = 只有文字说明（例如原图文件已丢失）
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                            "data": _b64(im.png)}})
        content.append({"type": "text", "text": text or "（见图）"})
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
            if im.png:
                content.append({"type": "image_url", "image_url": {"url": "data:image/png;base64," + _b64(im.png)}})
        content.append({"type": "text", "text": text or "（见图）"})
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
                raise AIError(f"没有检测到 {kind} CLI，请在设置里点「重新检测」")
            if not info.usable:
                raise AIError(info.label())
            self.agent = info
        return self.provider

    # turns: [(role, text, [ChatImage])]
    def stream(self, system: str, turns, on_delta: Callable[[str], None], fast=False,
               max_tokens=4096, cancel: Optional[Callable[[], bool]] = None) -> str:
        model = self.fast_model if fast else self.chat_model
        out = []
        truncated = False
        finished = False

        def emit(t):
            if not isinstance(t, str):
                raise AIError("服务返回了无法识别的文本格式。")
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
                raise AIError(f"无法启动 {self.agent.path}：{e}") from None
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
                raise AIError("未设置 Anthropic API Key，请在设置里填写")
            body = {"model": model, "max_tokens": max_tokens, "system": system,
                    "messages": _anthropic_messages(turns), "stream": True}
            resp = _post(self.base + "/v1/messages",
                         {"x-api-key": self.key, "anthropic-version": "2023-06-01"}, body, cancel=cancel)
        elif self.provider == "openai":
            body = {"model": model, "max_tokens": max_tokens, "stream": True,
                    "messages": _openai_messages(system, turns)}
            headers = {"authorization": "Bearer " + self.key} if self.key else {}
            try:
                resp = _post(self.base + "/chat/completions", headers, body, cancel=cancel)
            except _HTTPFail as e:
                # 较新的 OpenAI 模型（o 系列、gpt-5 等）拒绝 max_tokens，只认 max_completion_tokens；
                # 各家兼容服务多数只认 max_tokens。先按通用写法发，被明确拒绝时换一次参数名。
                if e.code != 400 or "max_completion_tokens" not in e.body:
                    raise
                body["max_completion_tokens"] = body.pop("max_tokens")
                resp = _post(self.base + "/chat/completions", headers, body, cancel=cancel)
        else:
            raise AIError(f"未知 provider：{self.provider}")

        with resp:
            for ev in _sse_events(resp):
                if cancel and cancel():
                    return "".join(out)
                typ = ev.get("type")
                if typ == "message_stop":
                    finished = True
                    break
                if self.provider == "anthropic":
                    delta = ev.get("delta") or {}
                    if not isinstance(delta, dict):
                        raise AIError("服务返回了无法识别的回答格式。")
                    if typ == "content_block_delta" and delta.get("type") == "text_delta":
                        emit(delta.get("text"))
                    elif typ == "message_delta" and delta.get("stop_reason"):
                        finished = True
                        truncated = delta["stop_reason"] == "max_tokens"
                    continue
                choices = ev.get("choices") or []
                if not isinstance(choices, list):
                    raise AIError("服务返回了无法识别的回答格式。")
                for choice in choices:
                    if not isinstance(choice, dict) or not isinstance(choice.get("delta") or {}, dict):
                        raise AIError("服务返回了无法识别的回答格式。")
                    delta = choice.get("delta") or {}
                    text = delta.get("content") or delta.get("refusal")
                    if text:
                        emit(text)
                    if choice.get("finish_reason"):
                        finished = True
                        truncated = choice["finish_reason"] == "length"
        answer = "".join(out)
        if not answer.strip():
            raise AIError("模型没有返回文字，请检查服务地址和模型设置。")
        if not finished:
            raise AIError("连接提前结束，回答可能不完整。已保留收到的内容。")
        if truncated and not fast:
            emit(TRUNCATED_NOTE)
            return answer + TRUNCATED_NOTE
        return answer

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
            ask = (f"读者画像：{profile}\n\n下面是屏幕截图 OCR 的逐行文本（行号: 内容）。"
                   "术语 text 必须是某一行中原样出现的连续片段。\n"
                   f"{listing}\n\n输出格式："
                   '{"terms":[{"text":"原文片段","line":行号,"confusion":0.0,"brief":"一句话解释"}]}')
        else:
            ask = (f"读者画像：{profile}\n\n请直接阅读截图。为每个术语给出它在图中的位置 box=[x0,y0,x1,y1]，"
                   "坐标按图片宽高归一化到 0~1000。输出格式："
                   '{"terms":[{"text":"原文片段","box":[x0,y0,x1,y1],"confusion":0.0,"brief":"一句话解释"}]}')
        raw = self.complete(SYSTEM_GLOSS, [("user", ask, [ChatImage(png)])], fast=True, max_tokens=4096,
                            cancel=cancel)
        data = parse_json(raw)
        items = data.get("terms", []) if isinstance(data, dict) else []
        out = []
        if not isinstance(items, list):
            items = []
        for it in items:
            if not isinstance(it, dict):          # 模型偶尔混进字符串或别的结构：跳过这一项，不让整次划线失败
                continue
            text = str(it.get("text", "")).strip()
            if not text:
                continue
            conf = _clamp(it.get("confusion", 0.5))
            brief = str(it.get("brief", ""))
            if lines:
                hint = it.get("line")
                if isinstance(hint, str) and hint.strip().isdigit():
                    hint = int(hint)
                for rect in locate(text, lines, hint):
                    out.append({"text": text, "rect": rect, "confusion": conf, "brief": brief})
            else:
                b = it.get("box")
                if isinstance(b, list) and len(b) == 4:
                    try:
                        x0, y0, x1, y1 = [float(v) for v in b]
                    except (TypeError, ValueError):
                        continue
                    x0, x1 = min(x0, x1), max(x0, x1)
                    y0, y1 = min(y0, y1), max(y0, y1)
                    out.append({"text": text, "confusion": conf, "brief": brief,
                                "rect": [x0 * img_w / 1000, y0 * img_h / 1000,
                                         (x1 - x0) * img_w / 1000, (y1 - y0) * img_h / 1000]})
        return out

    def explain(self, term: str, png: bytes, context_text: str, profile: str, on_delta, cancel=None) -> str:
        ask = (f"读者画像：{profile}\n截图中的文字：\n{context_text[:3000]}\n\n"
               f"请结合截图上下文解释「{term}」：它在这里是什么意思、为什么出现在这里。"
               "3~6 句话，必要时给一个小例子。不要寒暄。")
        return self.stream(SYSTEM_CHAT, [("user", ask, [ChatImage(png)])], on_delta, fast=True,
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
    hinted = isinstance(line_hint, int) and not isinstance(line_hint, bool) and 0 <= line_hint < len(lines)
    if hinted:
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
        if found and li == order[0] and hinted:
            break
    return found


def _mock_chat(turns):
    role, text, images = turns[-1]
    n_img = sum(len(t[2]) for t in turns)
    n_vid = sum(1 for t in turns for im in t[2] if im.label.startswith("【录屏"))
    depth = sum(1 for t in turns if t[0] == "user")
    vid = f"（其中含 {n_vid} 段录屏）" if n_vid else ""
    times = [im.label.split("t=")[-1] for t in turns for im in t[2] if "t=" in im.label]
    tl = f"\n\n录屏帧时间点：{', '.join(times)}" if times else ""
    reply = (f"**（离线演示模式）** 第 {depth} 轮提问，上下文共 {n_img} 张截图{vid}。{tl}\n\n"
             f"你问的是：「{text.strip() or '（只有图）'}」\n\n"
             "在设置里填入 API Key 或登录本机 CLI 即可得到真实回答。")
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
                            "brief": f"（演示）「{t}」的一句话解释"})
    return out
