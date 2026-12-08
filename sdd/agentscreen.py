"""读懂交互式 Claude Code / Codex 在终端里画出来的屏幕。纯函数，不依赖 Qt、不碰进程，可单测。

输入是 `tmux capture-pane -p -e -J` 的文本（带 SGR 颜色/属性序列、折行已拼接）。输出：
- 状态：idle（输入框空、没在跑）/ busy（"esc to interrupt"、Working…）/ approval（等用户在终端里批准）/
  draft（输入框里有用户在终端里敲了但没发出去的字）/ unknown（认不出输入框）；
- 对话轮次：每轮 = 用户的一条输入（提示回显）+ 这一轮的**最终回答**。
  最终回答 = 这一轮最后一次工具调用之后的正文块；工具调用（⏺ Bash(…) / • Ran …）、工具输出（⎿ / └）、
  中途的解说、思考/计时状态行、界面边框和提示回显都不算。认不出就返回空串，绝不把整段记录塞给用户。

两个 CLI 的画法写在 SIGNATURES 里（全部集中在这一处，CLI 改版时只改这里）。"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from .i18n import tr

# ------------------------------------------------------------------------------ 画法特征
SIGNATURES = {
    "claude": {
        "user": re.compile(r"^\s{0,2}[>❯](?:\s|$)"),                 # 历史里的用户回显 "> 问题"
        "bullet": re.compile(r"^\s{0,2}[⏺●]\s?"),                    # 助手块
        # 工具调用：Name( 紧挨着括号（"Bash(ls)"、"Web Search(…)"、"Read(a.py)"），或 MCP 工具 "x - y (MCP)(…)"
        "tool": re.compile(r"^\s{0,2}[⏺●]\s+[A-Za-z][\w.:/-]*(?: [A-Z][\w.:/-]*)*\(|"
                           r"^\s{0,2}[⏺●]\s+.{1,80}\(MCP\)"),
        "tool_out": re.compile(r"^\s*⎿"),
        # 2.1.x 把连续的工具调用折叠成一行灰字摘要："  Read 1 file"、"  Searched for 2 patterns, read 3 files"
        "tool_summary": re.compile(r"^\s{1,4}(Read|Searched|Listed|Edited|Wrote|Ran|Fetched|Updated|Created|Called|"
                                   r"Found|Explored)\b.*\b\d+\s+(files?|patterns?|director(y|ies)|commands?|"
                                   r"tools?|lines?|pages?|items?|results?)\b"),
        "status": re.compile(r"^\s*[✻✶✳✢·*✽⏺●]?\s*\w+…\s*(\(|$)|esc to interrupt", re.I),
        "composer": re.compile(r"^\s*[│|]?\s*[>❯](?:\s(.*?))?\s*[│|]?\s*$"),
        "identity": re.compile(r"Claude Code|\? for shortcuts|⏺", re.I),
        # 启动横幅。整屏重画时（窗口大小变化、清屏）tmux 会把旧屏幕整页推进滚动历史，记录因此出现好几份；
        # 只从最后一份横幅开始读，才不会把同一轮接到画布上好几次。
        "banner": re.compile(r"Claude Code v\d|Welcome to Claude Code|^\s*✻ Claude Code"),
        # 输入框里的占位提示。正常情况下它是淡色的（靠颜色就能认出来），但 Windows psmux 的 capture-pane
        # 会丢掉 Claude 的灰色（实测：占位提示原样输出、不带任何 SGR），所以再按文字认一次。
        "placeholder": re.compile(r'^Try "[^"]*"$'),
    },
    "codex": {
        "user": re.compile(r"^\s{0,2}›(?:\s|$)"),
        "bullet": re.compile(r"^\s{0,2}[•◦]\s?"),
        "tool": re.compile(r"^\s{0,2}[•◦]\s+(Ran|Running|Explored|Exploring|Edited|Editing|Read|Reading|Search|"
                           r"Searched|Listed|Updated Plan|Called|Calling|Applied|Applying|Deleted|Added|Viewed|"
                           r"Waited|Web search|Searching|Worked|Interrupted)\b"),
        "tool_out": re.compile(r"^\s*(└|│)\s"),
        # "Worked for 5s • 23:44"：Linux 上前面有一条 ─ 分隔线，Windows psmux 上没有（实测）
        "status": re.compile(r"^\s*[•◦]?\s*Working\b|esc to interrupt|^\s*(─+\s*)?Worked for\b", re.I),
        "composer": re.compile(r"^\s*›(?:\s(.*?))?\s*$"),
        "identity": re.compile(r"OpenAI Codex|context left|⏎ send", re.I),
        "banner": re.compile(r">_ OpenAI Codex|OpenAI Codex \(v"),
        "placeholder": re.compile(r"^(Ask Codex to do anything|Implement \{feature\}|Find and fix a bug in @filename|"
                                  r"Explain this codebase|Summarize recent commits|Write tests for @filename|"
                                  r"Improve documentation in @filename|Run /review on my current changes)$"),
    },
}
# 一轮里 Agent 报的错：Codex "■ unexpected status 401 Unauthorized …"；Claude "⎿  API Error: 529 …"
ERROR_LINE = re.compile(r"^\s{0,2}■\s+(.+)$|^\s*⎿\s+((?:API )?Error:?\s.+)$")
# 选择菜单里当前选中的一项："› 1. Update now"、"❯ 1. Yes"。出现在输入框的位置（或输入框下面）= 停在菜单上
MENU_SEL = re.compile(r"^\s*[›❯>]\s*\d+\.\s+\S")
BUSY = re.compile(r"esc to interrupt|esc to cancel\)|\bWorking \(|ctrl\+c to interrupt", re.I)
# Claude 的进行中那一行："✻ Running… (12s · ↓ 300 tokens)"——转圈的符号 + 一个词 + 省略号（只看输入框正上方）
SPINNER = re.compile(r"^\s*[✻✶✳✢✽✺·*]\s+[A-Z][a-z]+(ing)?…")
APPROVAL = re.compile(
    r"Do you want to (proceed|make this edit|create|allow|run)|Do you trust the (files|contents)|"
    r"trust (the files in )?this (folder|directory)|Would you like to (run|make|allow|apply)|"
    r"Allow (this|command|Codex)|Press enter to confirm|Yes, (proceed|and don't ask|allow|I trust)|"
    r"Esc to cancel", re.I)
# 注意：不再匹配裸词 approve / requires approval——用户的问题里出现 "approve" 时（回显在屏幕上），
# 旧版会一直认为在等审批（测试 test_refuses_over_terminal_draft_and_never_approves 发现）。
# 界面装饰只认顶格的：回答里的表格（缩进两格的 "  │ a │ b │"）不会被当成装饰丢掉
RULE = re.compile(r"^[╭╰├┌└╮╯─━═▔▁][─━═\s╮╯╭╰]*$|^[─━═]{8,}")
BOX_EDGE = re.compile(r"^[│|].*[│|]\s*$")
SGR = re.compile(r"\x1b\[([0-9;:]*)m")
# 除 SGR 以外的控制序列（OSC、其余 CSI、字符集切换……）。CSI 的结束字节排除 m：
# 早先的写法把 SGR 也一起删了，导致淡色的占位提示被当成用户草稿（Windows 实测 mux-preview 的 state=draft）。
OTHER_ESC = re.compile(r"\x1b\][^\x07\x1b]*(\x07|\x1b\\)|\x1b\[[0-9;:?<=>]*[ -/]*[@-ln-~]|\x1b[()#][0-9A-Za-z]|"
                       r"\x1b[=>78DEHM]")


# ------------------------------------------------------------------------------ ANSI
@dataclass
class Line:
    text: str                       # 去掉控制序列后的文本
    faint: list = field(default_factory=list)   # 与 text 等长：该字符是否是"淡色"（dim 或灰色前景 → 占位提示）

    def visible(self) -> str:
        """去掉淡色字符后的文本（输入框里的占位提示是淡色的，用户真正敲的字不是）。
        空白一律保留：Claude 会把输入框里的单个空格画成灰色（Windows 实测 SGR 0;38;5;246），
        去掉它会把「的 cycle」读成「的cycle」。淡色占位文字去掉后剩下的只是空白，调用方会 strip。"""
        return "".join(ch for ch, f in zip(self.text, self.faint) if not f or ch.isspace())


def _is_gray(params: list, i: int) -> tuple:
    """解析一个前景色参数，返回 (是否灰色, 消耗的参数个数)。"""
    p = params[i]
    if p in (90, 30 + 0 + 8):          # 亮黑 = 灰
        return True, 1
    if p == 38 and i + 2 < len(params) + 1 and i + 1 < len(params):
        if params[i + 1] == 5 and i + 2 < len(params):
            n = params[i + 2]
            return (232 <= n <= 248 or n in (8, 59, 102, 145, 242, 243, 244, 245, 246)), 3
        if params[i + 1] == 2 and i + 4 < len(params):
            r, g, b = params[i + 2:i + 5]
            return (max(r, g, b) - min(r, g, b) < 24 and 70 <= max(r, g, b) <= 175), 5
    return False, 1


def parse_ansi(raw: str) -> list:
    """把带 SGR 的终端文本拆成 Line 列表，标记淡色字符。其余控制序列直接丢掉。"""
    out = []
    dim = gray = False
    for rawline in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        rawline = OTHER_ESC.sub("", rawline)
        text, faint = [], []
        pos = 0
        for m in SGR.finditer(rawline):
            seg = rawline[pos:m.start()]
            text.append(seg)
            faint += [dim or gray] * len(seg)
            pos = m.end()
            try:
                params = [int(x) for x in re.split(r"[;:]", m.group(1)) if x != ""] or [0]
            except ValueError:
                params = [0]
            i = 0
            while i < len(params):
                p = params[i]
                if p == 0:
                    dim = gray = False
                elif p == 2:
                    dim = True
                elif p == 22:
                    dim = False
                elif p == 39:
                    gray = False
                elif 30 <= p <= 37 or 91 <= p <= 97:
                    gray = False
                elif p in (90, 38):
                    g, k = _is_gray(params, i)
                    gray = g
                    i += k
                    continue
                elif p == 48 and i + 1 < len(params):       # 背景色：跳过参数
                    i += 3 if params[i + 1] == 5 else 5
                    continue
                i += 1
        seg = rawline[pos:]
        text.append(seg)
        faint += [dim or gray] * len(seg)
        out.append(Line("".join(text), faint))
    return out


def plain_lines(raw: str) -> list:
    return [ln.text for ln in parse_ansi(raw)]


def norm(s: str) -> str:
    """比较用：NFKC、去掉首尾符号与空白、压缩空白、小写。"""
    s = unicodedata.normalize("NFKC", s or "")
    return re.sub(r"\s+", " ", s).strip().lower()


def echo_key(prompt: str) -> str:
    """一条提示在终端回显里的识别键：第一行非空文字的前 40 个字符。"""
    for ln in (prompt or "").splitlines():
        if ln.strip():
            return norm(ln)[:40]
    return ""


# ------------------------------------------------------------------------------ 屏幕结构
@dataclass
class Block:
    kind: str                       # user | text | tool | status
    lines: list

    def body(self) -> str:
        """去掉前导符号与统一缩进后的正文。"""
        out = []
        for i, s in enumerate(self.lines):
            if i == 0:
                s = re.sub(r"^\s{0,2}[>❯⏺●•◦›]\s?", "", s)
            else:
                s = s[2:] if s.startswith("  ") else s.lstrip() if not s.strip() else s
            out.append(s.rstrip())
        while out and not out[-1].strip():
            out.pop()
        while out and not out[0].strip():
            out.pop(0)
        return "\n".join(out)


@dataclass
class Turn:
    prompt: str                     # 回显里的用户输入（可能被 CLI 截断或折叠成 [Pasted text …]）
    blocks: list
    complete: bool = False          # 后面还有下一轮，或者屏幕已空闲

    @property
    def key(self) -> str:
        return echo_key(self.prompt)

    def final(self) -> str:
        """最后一次工具调用之后的正文块（可能有好几段）。没有就返回空串。"""
        last_tool = -1
        for i, b in enumerate(self.blocks):
            if b.kind == "tool":
                last_tool = i
        texts = [b.body() for b in self.blocks[last_tool + 1:] if b.kind == "text" and b.body().strip()]
        return "\n\n".join(texts).strip()

    def used_tools(self) -> int:
        return sum(1 for b in self.blocks if b.kind == "tool")

    def error(self) -> str:
        """这一轮里 Agent 报的错（Codex 的 "■ unexpected status 401 …"、Claude 的 "⎿ API Error: …"）；没有返回空串。"""
        out = ""
        for b in self.blocks:
            for ln in b.lines:
                m = ERROR_LINE.match(ln)
                if m:
                    out = (m.group(1) or m.group(2)).strip()
        return out

    def outcome(self) -> tuple:
        """(回答, 是否出错)。没有正文、但有报错时，把报错当作这一轮的结果。"""
        f = self.final()
        if f:
            return f, False
        e = self.error()
        return (tr("agentscreen.agent_error").format(err=e), True) if e else ("", False)


@dataclass
class Screen:
    provider: str
    state: str                      # idle | busy | approval | draft | unknown
    draft: str                      # 输入框里用户敲了但没发出去的字
    turns: list
    detail: str = ""
    has_input: bool = False         # 认出了输入框（忙的时候也看：插话前要确认输入框在、而且是空的）

    def turn_for(self, key: str, after: int = 0):
        """找"我们发出去的那一轮"：优先按回显匹配（从后往前，且不早于 after），否则按序号 after。"""
        if key:
            for i in range(len(self.turns) - 1, after - 1, -1):
                if i >= 0 and (self.turns[i].key.startswith(key[:24]) or key.startswith(self.turns[i].key[:24])
                               and len(self.turns[i].key) >= 8):
                    return i, self.turns[i]
            for i in range(len(self.turns) - 1, after - 1, -1):     # CLI 把长粘贴折叠成占位
                if i >= 0 and re.match(r"\[(pasted text|image)", self.turns[i].key):
                    return i, self.turns[i]
        if 0 <= after < len(self.turns):
            return after, self.turns[after]
        return -1, None


def _placeholder_by_cursor(line: "Line", draft: str, sig: dict, cursor) -> bool:
    """颜色信息丢失时（Windows psmux 上的 Claude），占位提示和"用户真的敲了同样的字"在文本上一模一样
    （实测 claude-idle 与 claude-typed-placeholder 逐字节相同）。区别只在光标：占位提示时光标停在输入起点
    （实测 x=2），敲过字时光标在文字末尾（实测 x=35 / 26）。
    - 不是已知占位提示 → 不是占位（是草稿）；
    - 是已知占位提示：有光标信息就按光标判断；没有光标信息时按"草稿"处理——宁可不发，也不往用户敲的字里粘贴。"""
    if not draft or sig.get("placeholder") is None or not sig["placeholder"].match(draft):
        return False
    if cursor is None:
        return False
    t = line.text
    m = re.search(r"[>❯›]", t)
    start = (m.end() + 1) if m else 2              # 提示符后面一个空格之后，就是输入起点
    return cursor[0] <= start


def _find_composer(lines: list, sig: dict, cursor=None):
    """从底部往上找输入框那一行。返回 (行号, 草稿文字)；找不到返回 (-1, "")。
    cursor：(x, y) 窗格里的光标位置（可选），只用来区分"丢了颜色的占位提示"和"用户敲的同样的字"。"""
    # Both Windows clients render wrapped input on indented rows. The prompt itself
    # may be empty when the editor scrolls or the first input character is a newline.
    lo = max(0, len(lines) - 80)
    for i in range(len(lines) - 1, lo - 1, -1):
        line = lines[i]
        if not sig["composer"].match(line.text):
            continue
        near_rule = any(RULE.match(lines[j].text) or lines[j].text.strip().startswith(("╭", "╰"))
                        for j in range(max(0, i - 2), min(len(lines), i + 3)) if j != i)
        boxed = bool(i and RULE.match(lines[i - 1].text))
        end = i + 1
        extra = []
        while end < len(lines):
            ln = lines[end]
            if RULE.match(ln.text):
                break
            if BOX_EDGE.match(ln.text):
                extra.append(ln.visible().strip()[1:-1].strip())
            elif ln.text.startswith("  ") and ln.text.strip():
                extra.append(ln.visible()[2:].strip())
            elif not ln.text.strip() and end + 1 < len(lines) and (
                    (boxed and any(RULE.match(row.text) for row in lines[end + 1:])) or
                    (lines[end + 1].text.startswith("  ") and lines[end + 1].visible().strip()
                     and " · " not in lines[end + 1].text and not sig["bullet"].match(lines[end + 1].text))):
                extra.append("")
            else:
                break
            end += 1
        if not near_rule and end < len(lines) - 5:
            continue
        # 提示符按原文找、只在它后面去掉淡色字：Claude 忙的时候把 "❯ " 画成灰色（Windows 回执：
        # "\x1b[0;38;5;246m❯ \x1b[0m把本轮最终编号改为…"），旧版先去淡色再找提示符，提示符没了 → 草稿读成空，插话不按回车
        mt = sig["composer"].match(line.text)
        k = mt.start(1) if mt and mt.group(1) is not None else -1
        draft = ("".join(ch for ch, f in zip(line.text[k:], line.faint[k:]) if not f or ch.isspace())
                 if k >= 0 else "").replace("\xa0", " ").strip()
        if _placeholder_by_cursor(line, draft, sig, cursor):
            draft = ""
        return i, "\n".join([draft, *extra]).strip()
    return -1, ""


def _is_echo(t: str, sig: dict) -> bool:
    """历史里的用户回显（"> 问题" / "› 问题"）。审批框的选项行 " ❯ 1. Yes" 不算回显。"""
    return bool(sig["user"].match(t)) and not re.match(r"^\s*[>❯›]\s*\d+\.\s", t)


def detect_provider(text: str) -> str:
    if SIGNATURES["codex"]["identity"].search(text) and not re.search(r"Claude Code", text):
        return "codex"
    if SIGNATURES["claude"]["identity"].search(text):
        return "claude"
    return ""


def parse(raw: str, provider: str = "", cursor=None) -> Screen:
    """cursor：(x, y) 窗格光标（tmux/psmux 的 #{cursor_x},#{cursor_y}）；没有就传 None。"""
    lines = parse_ansi(raw)
    while lines and not lines[-1].text.strip():
        lines.pop()
    joined = "\n".join(ln.text for ln in lines)
    provider = provider or detect_provider(joined) or "claude"
    sig = SIGNATURES[provider]
    ci, draft = _find_composer(lines, sig, cursor)

    def scan(seg):
        # 用户问题的回显（"> 问题"）不参与状态判断：问题里写了 "Do you want to proceed?" 也不是审批框
        return "\n".join(ln.text for ln in seg if not _is_echo(ln.text, sig))
    tail = scan(lines[max(0, len(lines) - 14):])
    below = scan(lines[ci:]) if ci >= 0 else tail
    above_tail = scan(lines[max(0, (ci if ci >= 0 else len(lines)) - 6):(ci if ci >= 0 else len(lines))])
    lo = max(0, len(lines) - 16)
    menu = any(MENU_SEL.match(lines[k].text) for k in range(max(lo, ci if ci >= 0 else lo), len(lines)))
    if APPROVAL.search(tail) and (ci < 0 or APPROVAL.search(above_tail + "\n" + below)):
        state, detail = "approval", tr("agentscreen.waiting_you_confirm_terminal")
    elif menu:
        # 例如 Codex 启动时的"Update available"、信任目录、模型选择：不是输入框，画布不替用户选
        state, detail = "approval", tr("agentscreen.stopped_on_a_selection_menu")
        draft = ""
    elif BUSY.search(tail) or (ci >= 0 and (BUSY.search(above_tail) or any(
            SPINNER.match(ln.text) for ln in lines[max(0, ci - 6):ci] if not _is_echo(ln.text, sig)))):
        # 输入框里粘贴了长文字（插话）时输入框变高，"esc to interrupt" 那一行可能被挤出最后 14 行：
        # 也看输入框正上方几行（Windows 回执：Claude 工具还在跑、已经粘贴了字，旧版判成空闲）
        state, detail = "busy", tr("agentscreen.running")
    elif ci < 0:
        state, detail = "unknown", tr("agentscreen.input_box_not_recognized")
    elif draft:
        state, detail = "draft", tr("agentscreen.unsent_input_in_the_terminal")
    else:
        state, detail = "idle", tr("agentscreen.idle")
    body = lines[:ci] if ci >= 0 else lines
    starts = [k for k, ln in enumerate(body) if sig["banner"].search(ln.text) and not _is_echo(ln.text, sig)
              and not sig["bullet"].match(ln.text)]
    if starts:
        body = body[starts[-1]:]          # 整屏重画留下的旧副本：只读最后一份
    # 去掉输入框上方的边框/状态行
    while body and (not body[-1].text.strip() or RULE.match(body[-1].text) or sig["status"].search(body[-1].text)
                    or body[-1].text.strip().startswith(("╭", "╰"))):
        body.pop()
    turns = _turns([ln.text for ln in body], sig)
    for t in turns[:-1]:
        t.complete = True
    if turns and state == "idle":
        turns[-1].complete = True
    return Screen(provider, state, draft, turns, detail, ci >= 0)


def _turns(lines: list, sig: dict) -> list:
    turns, cur, blk = [], None, None

    def close():
        nonlocal blk
        if blk is not None and cur is not None and blk.kind != "user":
            cur.blocks.append(blk)
        blk = None

    for s in lines:
        if RULE.match(s) or BOX_EDGE.match(s) and not sig["user"].match(s):
            close()          # 欢迎框、分隔线：界面装饰
            continue
        if sig["user"].match(s) and not sig["bullet"].match(s):
            close()
            cur = Turn(re.sub(r"^\s{0,2}[>❯›]\s?", "", s).strip(), [])
            turns.append(cur)
            blk = Block("user", [s])
            continue
        if sig["bullet"].match(s):
            close()
            kind = "tool" if sig["tool"].match(s) else ("status" if sig["status"].search(s) else "text")
            blk = Block(kind, [s])
            continue
        if cur is not None and re.match(r"^\s{0,2}■\s", s):
            close()
            cur.blocks.append(Block("error", [s]))     # Codex 的报错行（顶格 ■）
            continue
        if cur is not None and sig.get("tool_summary") is not None and sig["tool_summary"].match(s) \
                and (blk is None or blk.kind != "text"):
            close()
            blk = Block("tool", [s])      # 折叠的工具摘要：算一次工具调用，不进回答
            continue
        if sig["tool_out"].match(s):
            if blk is not None and blk.kind == "tool":
                blk.lines.append(s)
            else:
                close()
                blk = Block("tool", [s])
            continue
        if sig["status"].search(s) and not s.startswith("    "):
            close()
            continue
        if blk is None:
            continue
        if blk.kind == "user":
            if s.strip() and (s.startswith("  ") or s.startswith("\t")):
                cur.prompt += "\n" + s.strip()          # 多行提示的后续行
                continue
            if not s.strip():
                blk = None
            continue
        if s.strip() == "" or s.startswith(" ") or s.startswith("\t"):
            blk.lines.append(s)
        else:
            # 顶格的非标记行：多半是 CLI 的提示/装饰，不并进回答
            close()
    close()
    return turns
