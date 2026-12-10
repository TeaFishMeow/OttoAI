"""读本地 Agent 自己保存的原始会话记录（0.5.1）。纯函数，不依赖 Qt，可单测。

终端回滚只留最近几千行，早的轮次会滚走；Claude Code / Codex 自己把整段对话存在本机：
- Claude Code：<CLAUDE_CONFIG_DIR 或 ~/.claude>/projects/<工作目录把非字母数字换成 -> / <会话 id>.jsonl
- Codex：<CODEX_HOME 或 ~/.codex>/sessions/YYYY/MM/DD/rollout-…-<会话 id>.jsonl（首行 session_meta 带 cwd）

找哪个文件**不靠猜**：同一工作目录下可能有好几段对话，只有记录里的提问和终端屏幕上的提问对得上，才认定是这一段。
屏幕上一轮都没有时，只认命令行里明确写着的会话 id（--session-id / --resume）。"""
from __future__ import annotations

import glob
import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache
from .i18n import tr

from .agentscreen import echo_key, norm

MAX_FILES = 60                     # 没有会话 id、只能按内容找时，最多看这个目录里最近修改的这么多份
SKIP_PREFIX = ("<command-", "<local-command-", "<bash-", "<user-memory-input", "[request interrupted",
               "<environment_context", "<user_instructions", "caveat:")


@dataclass
class HTurn:
    prompt: str
    answer: str = ""
    tools: int = 0
    complete: bool = False          # Agent 已经结束这一轮（Claude：stop_reason=end_turn；Codex：final_answer / task_complete）
    interrupted: bool = False       # 被用户中断（Esc）
    ts: float = 0.0                 # 提问写进记录的时间（epoch 秒；记录里没有时间戳时为 0）
    # 0.6.6：这一轮的工作过程（显示"最新进展"用）。[(种类, 一行标题)]：tool = 调用工具，say = 中途的说明，steer = 中途追问
    steps: list = field(default_factory=list)
    steers: list = field(default_factory=list)      # 这一轮进行中用户插进来的追问（不另起一轮）

    @property
    def key(self) -> str:
        return echo_key(self.prompt)


@dataclass
class Transcript:
    provider: str
    path: str
    session_id: str
    cwd: str = ""
    turns: list = field(default_factory=list)
    # Claude：输入框里排着、还没交给模型的消息（queue-operation enqueue 之后还没 remove / dequeue 的）
    queued: list = field(default_factory=list)


PARSER_VERSION = 2      # 2 = 0.6.6：Codex 进行中的一轮里插进来的提问不再算新的一轮（轮次编号会变）
STEP_MAX = 200          # 一轮最多记这么多步（更早的丢掉，只留计数）


def _one_line(s, n: int = 120) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def tool_title(name: str, args) -> str:
    """一步工具调用的一行标题：动词 + 对象。只取显示需要的一小段，不含工具输出。"""
    a = args if isinstance(args, dict) else {}
    if isinstance(args, str):
        try:
            a = json.loads(args)
        except ValueError:
            a = {"command": args}
    low = (name or "").lower()

    def base(p):
        return os.path.basename(str(p).rstrip("\\/")) or str(p)
    cmd = a.get("command") or a.get("cmd")
    if isinstance(cmd, list):
        cmd = " ".join(str(x) for x in cmd[2:] if x) if cmd[:2] in (["bash", "-lc"], ["bash", "-c"]) \
            else " ".join(str(x) for x in cmd)
    if cmd and low in ("bash", "shell", "exec_command", "local_shell", "local_shell_call", "powershell",
                       "container.exec", "shell_command"):
        return tr("transcripts.run").format(cmd=_one_line(cmd, 100))
    path = a.get("file_path") or a.get("path") or a.get("notebook_path")
    if low in ("read",) and path:
        return tr("transcripts.read").format(file=base(path))
    if low in ("edit", "multiedit", "write", "notebookedit") and path:
        return (tr("transcripts.write") if low == "write" else tr("transcripts.edit_2")).format(file=base(path))
    if low in ("apply_patch",):
        files = re.findall(r"\*\*\* (?:Update|Add|Delete) File: (.+)", str(a.get("input") or args or ""))
        return tr("transcripts.edit").format(files=", ".join(base(f) for f in files[:3])) if files \
            else tr("transcripts.edit_file")
    if low in ("grep", "glob", "search") and (a.get("pattern") or a.get("query")):
        return tr("transcripts.find").format(pattern=_one_line(a.get("pattern") or a.get("query"), 80))
    if low in ("task", "agent"):
        return tr("transcripts.sub_agent").format(what=_one_line(a.get("description") or a.get("prompt") or "", 80))
    if low in ("webfetch", "web_fetch"):
        return tr("transcripts.open").format(url=_one_line(a.get("url", ""), 80))
    if low in ("websearch", "web_search"):
        return tr("transcripts.search").format(query=_one_line(a.get("query", ""), 80))
    if low in ("todowrite", "update_plan"):
        return tr("transcripts.update_plan")
    if cmd:
        return f"{name} " + _one_line(cmd, 90)
    return name or tr("transcripts.tool")


def _add_step(turn, kind: str, title: str):
    if turn is None or not title:
        return
    step = (kind, _one_line(title))
    if kind != "tool" and turn.steps and turn.steps[-1] == step:
        return                         # 同一句说明写了两遍（Codex 的事件和条目各一份）
    turn.steps.append(step)
    if len(turn.steps) > STEP_MAX:
        del turn.steps[:len(turn.steps) - STEP_MAX]


def same_key(a: str, b: str) -> bool:
    """短句完整匹配。长句允许终端截短末尾。"""
    return bool(a and b and (a == b or
                (min(len(a), len(b)) >= 12 and (a.startswith(b) or b.startswith(a)))))


def compact(text: str) -> str:
    """比较"发出去的这段话"和"记录里的提问"用：去掉所有空白和换行标记 ⏎，NFKC、小写。
    psmux 不能输入换行时多行会压成一行（换行处 ⏎），Claude 还会把行尾空白去掉，这些都不算差别。"""
    t = unicodedata.normalize("NFKC", text or "").replace("⏎", "")
    t = re.sub(r"\s+", "", t).lower()
    return re.sub(r"\[image(#\d+)?\]", "", t)      # Claude 把图片单独记成一段，位置可能在正文前后


def prompt_matches(sent: str, prompt: str, truncated: bool = False) -> bool:
    """记录里这一轮的提问是不是我们发的那段话：去掉空白后，完整文字相同。
    「继续」不会认成「继续完成这个任务」，「好」不会认成「好的」。
    truncated：sent 只是识别键（第一行的前 40 个字，旧版节点只存了它），此时它是记录提问的开头即可（至少 12 个字）。"""
    a, b = compact(sent), compact(prompt)
    if not a or not b:
        return False
    if truncated:
        return a == b or (len(a) >= 12 and b.startswith(a))
    return a == b


def _ts(o: dict) -> float:
    """记录行的时间戳（ISO 8601，例如 2026-11-27T08:01:02.345Z）→ epoch 秒；没有或认不出返回 0。"""
    v = o.get("timestamp") if isinstance(o, dict) else None
    if not isinstance(v, str) or not v:
        return 0.0
    try:
        from datetime import datetime
        return datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _skip(text: str) -> bool:
    t = norm(text)
    return not t or t.startswith(SKIP_PREFIX)


def _lines(path: str):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    yield json.loads(ln)
                except ValueError:
                    continue
    except OSError:
        return


# ------------------------------------------------------------------------------------- Claude Code
def claude_home() -> str:
    return os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")


def claude_slug(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", cwd or "")


def parse_claude(path: str, lines=None) -> Transcript:
    sid = os.path.splitext(os.path.basename(path))[0]
    out = Transcript("claude", path, sid)
    cur, buf = None, []
    message_id = None
    message_has_text = False

    def close():
        if cur is not None:
            cur.answer = "\n\n".join(x for x in buf if x.strip()).strip()

    seen = set()
    for o in (_lines(path) if lines is None else lines):
        if not isinstance(o, dict) or o.get("isSidechain"):
            continue
        out.cwd = out.cwd or o.get("cwd", "")
        t = o.get("type")
        msg = o.get("message") or {}
        c = msg.get("content")
        if t == "queue-operation":
            # Agent 忙时用户按了回车：先排在输入框里（enqueue），到下一个工具间隙并进这一轮（remove + queued_command），
            # 或者这一轮结束后单独成一轮（dequeue，之后是普通的提问行）
            op, text = o.get("operation"), o.get("content")
            if op == "enqueue" and isinstance(text, str):
                out.queued.append(text)
            elif op in ("remove", "dequeue") and out.queued:
                if isinstance(text, str) and text in out.queued:
                    out.queued.remove(text)
                else:
                    out.queued.pop(0)
            continue
        if t == "attachment":
            a = o.get("attachment") or {}
            origin = (a.get("origin") or {}).get("kind", "human") if isinstance(a.get("origin"), dict) else "human"
            # Windows 实测 Claude Code 2.1.332：attachment.type=queued_command, humanTurn=true（不一定带 origin）
            human = a.get("humanTurn") is True or origin == "human"
            if a.get("type") == "queued_command" and a.get("commandMode", "prompt") == "prompt" and human:
                text = a.get("prompt")
                if isinstance(text, list):
                    text = "\n".join(x.get("text", "") for x in text if isinstance(x, dict))
                if cur is not None and isinstance(text, str) and text.strip():
                    cur.steers.append(text.strip())          # 并进了正在进行的这一轮：不是新的一轮
                    _add_step(cur, "steer", text)
                    if out.queued and text.strip() in [q.strip() for q in out.queued]:
                        out.queued = [q for q in out.queued if q.strip() != text.strip()]
            continue
        if t == "user":
            if o.get("isMeta") or o.get("isCompactSummary"):
                continue
            if isinstance(c, list):
                if any(isinstance(x, dict) and x.get("type") == "tool_result" for x in c):
                    continue
                parts = []
                for x in c:
                    if isinstance(x, dict) and x.get("type") == "text":
                        parts.append(x.get("text", ""))
                    elif isinstance(x, dict) and x.get("type") == "image":
                        parts.append("[Image]")
                text = "\n".join(parts)
            else:
                text = c if isinstance(c, str) else ""
            if norm(text).startswith("[request interrupted"):
                if cur is not None:                       # Esc 中断：这一轮到此为止
                    cur.complete = cur.interrupted = True
                continue
            if _skip(text):
                continue
            close()
            if cur is not None:
                cur.complete = True                       # 下一条提问开始了：上一轮一定已经结束
            cur, buf = HTurn(text.strip(), ts=_ts(o)), []
            out.turns.append(cur)
            message_id, message_has_text = None, False
        elif t == "system" and o.get("subtype") == "turn_duration" and cur is not None:
            cur.complete = True
        elif t == "assistant" and cur is not None and isinstance(c, list):
            # 同一条助手消息（同一个 message.id）会分几行写：先 thinking、再 text、再 tool_use……
            # 每一行都可能已经带着最终的 stop_reason（实测：只有 thinking 的那一行就写了 end_turn）。
            # 所以"结束"= 这条消息带结束标记、而且已经写出了正文；只有 thinking 时还要等后面的行。
            mid = msg.get("id") or ""
            if mid and mid != message_id:
                message_id, message_has_text = mid, False
                buf = []
            elif not mid and all(isinstance(x, dict) and x.get("type") == "thinking" for x in c):
                message_has_text = False
            for x in c:
                if not isinstance(x, dict):
                    continue
                if x.get("type") == "tool_use":
                    cur.tools += 1
                    buf = []                      # 回答 = 最后一次工具调用之后的正文
                    message_has_text = False
                    k = x.get("id") or (mid, cur.tools)
                    if k not in seen:
                        seen.add(k)
                        _add_step(cur, "tool", tool_title(x.get("name", ""), x.get("input")))
                elif x.get("type") == "text" and x.get("text", "").strip():
                    buf.append(x["text"])
                    message_has_text = True
                    k = (mid, x["text"][:80])
                    if k not in seen:
                        seen.add(k)
                        _add_step(cur, "say", x["text"])
            ended = msg.get("stop_reason") in ("end_turn", "stop_sequence", "max_tokens", "refusal")
            cur.complete = ended and message_has_text
    close()
    return out


def claude_files(cwd: str, hint: str = "") -> list:
    base = os.path.join(claude_home(), "projects")
    files = []
    if hint:
        files += glob.glob(os.path.join(base, "*", glob.escape(hint) + ".jsonl"))
    # 只看这个工作目录对应的项目文件夹（Windows 上盘符大小写可能不同）。
    # 以前找不到文件夹时会把所有项目的全部记录都解析一遍：记录多的机器上每次核对都要几十秒。
    pool = []
    if cwd:
        slug = claude_slug(cwd)
        d = os.path.join(base, slug)
        if not os.path.isdir(d) and os.path.isdir(base):
            d = next((os.path.join(base, x) for x in os.listdir(base) if x.lower() == slug.lower()), d)
        if os.path.isdir(d):
            pool = glob.glob(os.path.join(d, "*.jsonl"))
    pool.sort(key=_mtime, reverse=True)
    return _uniq(files + pool[:MAX_FILES])


# ------------------------------------------------------------------------------------- Codex
def codex_home() -> str:
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def parse_codex(path: str, lines=None) -> Transcript:
    m = re.search(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$", path, re.I)
    out = Transcript("codex", path, m.group(1) if m else "")
    # 各版 CLI 会把同一轮同时写成事件和模型消息。每次 task_complete
    # 只选一套记录，避免重复导入或把发给模型的系统上下文当成用户问题。
    events, messages = [], []

    def text(parts):
        return "\n".join(x["text"] for x in parts or () if isinstance(x, dict)
                         and isinstance(x.get("text"), str)).strip()

    now = [0.0]
    open_task = [False]     # task_started 之后、task_complete / turn_aborted 之前

    def update(turns, role, body, phase):
        if not body or _skip(body):
            return
        if role == "user":
            if open_task[0] and turns and not turns[-1].complete:
                # 进行中的这一轮里用户又发了一句（Codex 的"插话"）：并进这一轮，不是新的一轮。
                # 0.6.6 之前当成新的一轮，前一轮就被判成"已结束、回答为空"，而 Codex 其实还在做
                turns[-1].steers.append(body.strip())
                _add_step(turns[-1], "steer", body)
                return
            if turns:
                turns[-1].complete = True         # 下一条提问开始了：上一轮已经结束
            turns.append(HTurn(body.strip(), ts=now[0]))
        elif turns and role == "assistant" and phase in (None, "final_answer"):
            turns[-1].answer = body.strip()
            _add_step(turns[-1], "say", body)
            if phase == "final_answer":
                turns[-1].complete = True
        elif turns and role == "assistant" and phase == "commentary":
            _add_step(turns[-1], "say", body)          # 中途的说明（"先看一下测试……"）

    def finish(final="", ended=""):
        selected = events or messages
        if events and messages:
            # 两套记录按提问对齐：事件里没有正文的回答，用模型消息里的 final_answer 补上（每一轮都补，不只最后一轮）
            by_prompt = {}
            for m in messages:
                by_prompt.setdefault(m.prompt, []).append(m)
            for e in events:
                same = by_prompt.get(e.prompt)
                if same:
                    m = same.pop(0)
                    if not e.answer:
                        e.answer = m.answer
                    e.complete = e.complete or m.complete
                    # 插话可能只出现在模型消息里（Windows 实测 Codex 0.172.0：第二个 response_item.message(role=user)）
                    for s in m.steers:
                        if s not in e.steers:
                            e.steers.append(s)
                            _add_step(e, "steer", s)
        if selected and final:
            selected[-1].answer = final
        if selected and ended:
            selected[-1].complete = True
            selected[-1].interrupted = ended == "aborted"
        if out.turns and selected:
            out.turns[-1].complete = True
        out.turns.extend(selected)
        events.clear()
        messages.clear()

    for o in (_lines(path) if lines is None else lines):
        if not isinstance(o, dict):
            continue
        p = o.get("payload") or {}
        now[0] = _ts(o)
        if o.get("type") == "session_meta":
            out.session_id = p.get("id") or out.session_id
            out.cwd = p.get("cwd") or out.cwd
            continue
        if o.get("type") == "response_item" and p.get("type") == "message":
            parts = p.get("content") or []
            if p.get("role") == "user" and any(isinstance(part, dict) and
                    str(part.get("text", "")).lstrip().startswith("<environment_context>") for part in parts):
                continue  # Codex may put AGENTS.md and the environment in the same context message.
            update(messages, p.get("role"), text(parts), p.get("phase"))
        elif o.get("type") == "response_item" and p.get("type") in ("function_call", "custom_tool_call",
                                                                     "local_shell_call"):
            args = p.get("arguments") if p.get("type") == "function_call" else (p.get("input") or p.get("action"))
            title = tool_title(p.get("name") or p.get("type"), args)
            for turns in (events, messages):
                if turns:
                    turns[-1].tools += 1
                    _add_step(turns[-1], "tool", title)
        elif o.get("type") == "event_msg":
            kind = p.get("type")
            if kind == "task_started":
                finish()
                open_task[0] = True
            elif kind == "task_complete":
                finish(p.get("last_agent_message") or "", "complete")
                open_task[0] = False
            elif kind == "turn_aborted":
                finish("", "aborted")
                open_task[0] = False
            elif kind in ("user_message", "agent_message"):
                update(events, "user" if kind == "user_message" else "assistant", p.get("message"), p.get("phase"))
            elif kind == "item_completed":
                item = p.get("item") or {}
                role = {"UserMessage": "user", "AgentMessage": "assistant"}.get(item.get("type"))
                if role:
                    update(events, role, text(item.get("content")), item.get("phase"))
    finish()
    return out


@lru_cache(maxsize=16384)
def _codex_cwd(path: str, stamp: float) -> str:
    for o in _lines(path):
        if isinstance(o, dict) and o.get("type") == "session_meta":
            return (o.get("payload") or {}).get("cwd", "")
        break
    return ""


def codex_meta_cwd(path: str) -> str:
    return _codex_cwd(path, _mtime(path))


def codex_files(cwd: str, hint: str = "") -> list:
    pool = glob.glob(os.path.join(codex_home(), "sessions", "*", "*", "*", "rollout-*.jsonl"))
    pool.sort(key=_mtime, reverse=True)
    if hint:
        return [p for p in pool if os.path.basename(p).lower().endswith(hint.lower() + ".jsonl")]
    if cwd:
        pool = [p for p in pool[:MAX_FILES * 10] if _same_dir(codex_meta_cwd(p), cwd)]
    return pool[:MAX_FILES]


# ------------------------------------------------------------------------------------- 已绑定的那一段
def locate(provider: str, session_id: str) -> str:
    """会话 id 对应的记录文件；还没有（Claude 在第一条提问之前不建文件）返回空串。"""
    if not session_id:
        return ""
    if provider == "claude":
        hits = glob.glob(os.path.join(claude_home(), "projects", "*", glob.escape(session_id) + ".jsonl"))
    elif provider == "codex":
        hits = glob.glob(os.path.join(codex_home(), "sessions", "*", "*", "*", f"rollout-*{glob.escape(session_id)}.jsonl"))
    else:
        hits = []
    hits.sort(key=_mtime, reverse=True)
    return hits[0] if hits else ""


_cache: dict = {}


def load(provider: str, path: str) -> Transcript | None:
    """读一段记录；文件没变（大小、修改时间都一样）就用上次的结果——等回答时每秒都要读，记录可能有几 MB。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    stamp = (st.st_size, st.st_mtime_ns)
    hit = _cache.get(path)
    if hit and hit[0] == stamp:
        return hit[1]
    tr = parse_claude(path) if provider == "claude" else parse_codex(path)
    if len(_cache) > 160:
        _cache.clear()
    _cache[path] = (stamp, tr)
    return tr


# ------------------------------------------------------------------------------------- 找到"这一段"
def session_hint(cmdline: str) -> str:
    """命令行里明确写着的会话 id（claude --session-id/--resume X，codex resume X）。没有返回空串。"""
    m = re.search(r"(?:--session-id|--resume|-r|\bresume)[\s=]+([0-9a-f]{8}-[0-9a-f-]{27})", cmdline or "", re.I)
    return m.group(1) if m else ""


def find(provider: str, cwd: str, screen_keys: list, hint: str = "") -> Transcript | None:
    """screen_keys：终端屏幕上已结束轮次的识别键（按顺序）。返回对得上的那段记录；找不到返回 None。"""
    files = claude_files(cwd, hint) if provider == "claude" else codex_files(cwd, hint) if provider == "codex" else []
    keys = [k for k in screen_keys if k][-6:]
    best = None
    for path in files:
        if hint and not os.path.basename(path).lower().endswith(hint.lower() + ".jsonl"):
            continue
        tr = load(provider, path)
        if tr is None:
            continue
        if hint:
            if tr.session_id.lower() == hint.lower():
                return tr
            continue
        if not keys or not _same_dir(tr.cwd, cwd):
            continue
        tk = [t.key for t in tr.turns]
        if any(all(same_key(a, b) for a, b in zip(keys, tk[i:i + len(keys)]))
               for i in range(len(tk) - len(keys) + 1)):
            if best is not None:
                return None
            best = tr
    return best


def position_key(keys: list, key: str) -> int:
    """keys 里与 key 对得上的最靠后的一处。找不到返回 -1。"""
    for i in range(len(keys) - 1, -1, -1):
        if same_key(key, keys[i]):
            return i
    return -1


def _mtime(p: str) -> float:
    try:
        return os.path.getmtime(p)
    except OSError:
        return 0.0


def _uniq(xs: list) -> list:
    seen, out = set(), []
    for x in xs:
        k = os.path.normcase(os.path.abspath(x))
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out


def _same_dir(a: str, b: str) -> bool:
    if not a or not b:
        return False
    f = (lambda s: os.path.normcase(os.path.normpath(s)).rstrip("\\/"))
    return f(a) == f(b)


# ------------------------------------------------------------------------------------- 本机最近的对话（0.6.1）
@dataclass
class RecordInfo:
    provider: str
    session_id: str
    path: str
    cwd: str
    mtime: float
    turns: int
    last: str                        # 最后一问（显示用）


# 列表先只读记录的末尾：256 KB → 1 MB → 4 MB。末尾里还认不出结束的一轮，就把整个文件过一遍（_skim）。
# 不设字节上限：Windows 回执里一段 67 MB 的 Codex 对话，4 问都在开头 3 MB，后面 64 MB 全是工具输出——
# 只读末尾无论读多少都是 0 轮。
TAIL_STEPS = (256 * 1024, 1024 * 1024, 4 * 1024 * 1024)
_summary: dict = {}                             # 路径 -> ((大小, 修改时间), RecordInfo 或 None)
BULKY = 64 * 1024
# 大行里只有这些类型确定与"轮次"无关（工具结果、推理、用量），直接跳过不解析。只看行首 4 KB 里的真实 JSON 键：
# 正文里引用的同样字样是转义过的（\"type\"），匹配不上
_BULKY_SKIP = re.compile(rb'"type"\s*:\s*"(?:tool_result|function_call_output|custom_tool_call_output|'
                         rb'exec_command_output_delta|reasoning|token_count)"')


def _skim(path: str):
    """整个文件逐行读：普通行照常解析；超过 64 KB、行首表明是工具输出之类的行跳过（解析几 MB 的工具结果最费时）。"""
    try:
        with open(path, "rb") as f:
            for ln in f:
                if len(ln) > BULKY and _BULKY_SKIP.search(ln, 0, 4096):
                    continue
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    yield json.loads(ln.decode("utf-8", "replace"))
                except ValueError:
                    continue
    except OSError:
        return


def _tail_lines(path: str, size: int, n: int):
    """文件末尾 n 字节里的完整 JSON 行（读到的第一行可能是半行，丢掉）。"""
    with open(path, "rb") as f:
        start = max(0, size - n)
        f.seek(start)
        data = f.read()
    if start:
        cut = data.find(b"\n")
        data = data[cut + 1:] if cut >= 0 else b""
    out = []
    for ln in data.split(b"\n"):
        if len(ln) > BULKY and _BULKY_SKIP.search(ln, 0, 4096):
            continue
        ln = ln.strip()
        if ln:
            try:
                out.append(json.loads(ln.decode("utf-8", "replace")))
            except ValueError:
                pass
    return out, start == 0


def summarize(provider: str, path: str):
    """列表用的一行摘要：会话 id、工作目录、最后一问、是否已有结束的一轮。按 (大小, 修改时间) 缓存。
    通常只读文件末尾几百 KB（Windows 回执：完整解析 30 条记录要 12 秒）；末尾里认不出结束的一轮时才过整个文件。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    stamp = (st.st_size, st.st_mtime_ns)
    hit = _summary.get(path)
    if hit and hit[0] == stamp:
        return hit[1]
    info = None
    steps = [n for n in TAIL_STEPS if n < st.st_size] + [None]       # None = 整个文件
    for n in steps:
        try:
            if n is None:
                rows, whole = _skim(path), True
            else:
                rows, whole = _tail_lines(path, st.st_size, n)
        except OSError:
            break
        tr = parse_claude(path, rows) if provider == "claude" else parse_codex(path, rows)
        if provider == "codex":
            tr.cwd = tr.cwd or codex_meta_cwd(path)     # 首行 session_meta 带工作目录：只读一行
        if tr.session_id and any(t.complete for t in tr.turns):
            info = RecordInfo(provider, tr.session_id, path, tr.cwd, st.st_mtime,
                              len(tr.turns) if whole else -1,
                              " ".join((tr.turns[-1].prompt or "").split())[:80])
            break
        if whole:
            break
    if len(_summary) > 4096:
        _summary.clear()
    _summary[path] = (stamp, info)
    return info


def record_files(providers=("claude", "codex")) -> list:
    """[(provider, 路径)]，按修改时间从新到旧。只列文件名和修改时间，不读内容。"""
    pool = []
    if "claude" in providers:
        pool += [("claude", p) for p in glob.glob(os.path.join(claude_home(), "projects", "*", "*.jsonl"))]
    if "codex" in providers:
        pool += [("codex", p) for p in glob.glob(os.path.join(codex_home(), "sessions", "*", "*", "*", "rollout-*.jsonl"))]
    stamped = [(_mtime(p), k, p) for k, p in pool]
    stamped.sort(key=lambda x: x[0], reverse=True)
    return [(k, p) for _, k, p in stamped]


PICK_LIMIT = 300      # 顺便问的记录列表最多列多少段（边读边显示，有筛选框）。原来是 30：第 59 段永远选不到


def recent_records(limit: int = 30, providers=("claude", "codex"), each=None, cancel=None) -> list:
    """本机最近修改的 Agent 对话记录（所有工作目录），至少有一轮已结束的才列出。
    「顺便问一句」不需要终端，选一段本机对话就能问（tmux/psmux 都不用）。只读，不改任何记录。
    each(info)：每认出一条就回调一次（界面边读边显示）；cancel() 为真时停下。"""
    out = []
    for kind, path in record_files(providers)[:limit * 3]:
        if cancel is not None and cancel():
            break
        info = summarize(kind, path)
        if info is None:
            continue
        out.append(info)
        if each is not None:
            each(info)
        if len(out) >= limit:
            break
    return out
