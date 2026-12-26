"""Agent 会话管理：画布上的一条链 ↔ 用户的 tmux/psmux 窗格里正在运行的交互式 Claude / Codex。

做什么：
- 接入已有会话 / 新建会话（选 Claude 或 Codex、选工作目录），接入时核对窗格里真的在跑 Agent；
- 用户在画布上**显式提交**一轮：每次发送前重新解析目标、核对 Agent 仍在、确认空闲且输入框里没有用户的草稿，
  然后把文字括号粘贴进输入框，核对输入框里确实是这段文字，再按一次回车；
- 显示当前进展，结束时收起过程，把最终回答写回节点；
- 画布打开时跟随已核对的记录，终端直接输入的轮次接到链尾；
- 程序重启后：核对所有会话；已经送达、还没收到回答的那一轮接着等。

不做什么（安全约束）：
- 不替用户批准任何东西（信任目录、工具权限）：看到审批提示只显示"等你在终端里确认"，提供"打开终端"；
- 不发送任何按键（除了提交用的那一次回车），不广播，不同时发给多个窗格，不往 shell 里发；
- 不自动发送任何屏幕内容：只有用户自己放进这一轮的图片，以文件路径交给 Agent 自己去看。
"""
from __future__ import annotations

import os
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field

from PySide6.QtCore import QFileSystemWatcher, QObject, QThreadPool, QTimer, Signal

from . import agentscreen as scr
from . import transcripts
from .mux import (MuxError, MuxTimeout, Mux, PaneInfo, _proc_table, agent_identity, find_exe, open_terminal, pane_agent,
                  process_started)
from .qtutil import attachment_images, run_task
from .store import DONE, DRAFT, ERROR, PENDING, AgentSession, Node

POLL = 0.5 if os.name != "nt" else 0.9      # 轮询间隔（psmux 的命令比 tmux 慢）
HISTORY_LINES = 6000
ECHO_TIMEOUT = 25.0


class SessionError(Exception):
    def __init__(self, msg: str, state: str = "unknown"):
        super().__init__(msg)
        self.state = state


class Cancelled(Exception):
    pass


STATE_TEXT = {
    "idle": "空闲",
    "busy": "正在运行",
    "approval": "等你在终端里确认",
    "draft": "终端里有未发送的输入",
    "dead": "窗格已退出",
    "missing": "会话不存在",
    "changed": "窗格已变化，需要重新确认",
    "replaced": "已不是接入时的那个 Agent",
    "ambiguous": "目标不唯一",
    "unverified": "没有认出 Claude / Codex",
    "nomux": "没有找到 tmux / psmux",
    "unknown": "状态未知",
    "checking": "正在核对…",
}
SENDABLE = ("idle",)


def state_message(state: str, detail: str = "") -> str:
    base = STATE_TEXT.get(state, state)
    return f"{base}（{detail}）" if detail and detail not in base else base


# ----------------------------------------------------------------------------- 线程里的阻塞步骤
def resolve(mux: Mux, ses_vals: dict) -> tuple:
    """重新解析并核对目标窗格与 Agent。返回 (PaneInfo, kind)。失败抛 SessionError（带状态）。"""
    if not mux.available:
        raise SessionError(f"没有找到 {mux.backend}", "nomux")
    try:
        target = (ses_vals["session"], ses_vals["window"], ses_vals["pane"], ses_vals["pane_id"])
        try:
            p = mux.verify_target(*target)
        except MuxTimeout:
            # 只重试只读查询。粘贴和回车超时后无法判断是否送达。
            p = mux.verify_target(*target)
    except MuxTimeout as e:
        raise SessionError(str(e), "unknown") from e
    except MuxError as e:
        msg = str(e)
        if "已经没有" in msg and not mux.has_session(ses_vals["session"]):
            raise SessionError(f"会话「{ses_vals['session']}」已经不存在", "missing")
        state = "ambiguous" if "无法确定" in msg else ("changed" if "换成" in msg or "已经没有" in msg else "missing")
        raise SessionError(msg, state)
    if p.dead:
        raise SessionError("窗格里的程序已经退出", "dead")
    ident = agent_identity(p)
    kind = ident["kind"]
    if not kind:
        raise SessionError(ident["why"], "unverified")
    if ses_vals.get("provider") and kind != ses_vals["provider"]:
        raise SessionError(f"窗格里运行的是 {kind}，不是 {ses_vals['provider']}", "unverified")
    if not ses_vals.get("skip_identity"):
        why = identity_mismatch(ses_vals, p, ident)
        if why:
            raise SessionError(why, "replaced")
    return p, kind


def identity_mismatch(ses_vals: dict, p: PaneInfo, ident: dict) -> str:
    """现在窗格里的 Agent 还是不是画布接入时的那一个？是 → 返回空串；不是 → 返回原因。
    会话名、窗口、窗格号、pane_id 都一样也不够（同名重建后全都会重复）：比的是进程。"""
    name = {"claude": "Claude", "codex": "Codex"}.get(ident["kind"], ident["kind"])
    tail = "画布已停止往这里发送，右键这条链选择怎么继续。"
    if not ses_vals.get("agent_pid") and not ses_vals.get("pane_pid"):
        return f"接入时没有记下 {name} 进程，无法确认还是原来那段对话。" + tail
    if ses_vals.get("pane_pid") and p.pid and p.pid != ses_vals["pane_pid"]:
        return "窗格里的进程换了，会话可能被关闭后同名重建。" + tail
    if ses_vals.get("agent_pid") and ident["pid"] and ident["pid"] != ses_vals["agent_pid"]:
        return f"{name} 重启过，或会话被重建。" + tail
    if ses_vals.get("agent_started") and ident["started"] and ident["started"] != ses_vals["agent_started"]:
        return f"{name} 已不是原来那个进程。" + tail
    return ""


def bind_identity(ses: AgentSession, p: PaneInfo, ident: dict = None):
    """把"现在窗格里的这个 Agent 进程"记成这条链的身份。"""
    ident = ident or agent_identity(p)
    ses.pane_pid, ses.agent_pid, ses.agent_started = p.pid, ident["pid"], ident["started"]


def same_agent(a: AgentSession, b: AgentSession) -> bool:
    """同一个窗格里的同一个 Agent 进程（同名重建后的窗格不算同一个）。"""
    return (a.session == b.session and a.pane_id == b.pane_id and a.socket == b.socket
            and a.window == b.window and a.pane == b.pane
            and a.pane_pid == b.pane_pid and a.agent_pid == b.agent_pid
            and (not a.agent_started or not b.agent_started or a.agent_started == b.agent_started))


def screen_of(mux: Mux, p: PaneInfo, provider: str, lines: int = HISTORY_LINES) -> scr.Screen:
    raw = mux.capture(p, lines)
    return scr.parse(raw, provider, lambda: mux.cursor(p))


def refusal(s: scr.Screen) -> str:
    if s.state == "busy":
        return "Agent 正在运行，等它结束再发。"
    if s.state == "approval":
        return "Agent 在等你确认，请到终端里处理。"
    if s.state == "draft":
        d = s.draft.replace("\n", " ")
        return f"终端输入框里有还没发出去的内容「{d[:30]}{'…' if len(d) > 30 else ''}」，请先发出或清掉。"
    return "没有认出 Agent 的输入框，请到终端里看一下。"


def lines_ran_together(sent: str, draft: str) -> bool:
    """逐行输入、行间按 Ctrl+J 之后：第二行的开头跑到了输入框的第一行里 = 换行丢了。"""
    rows = sent.split("\n")
    first = scr.norm(rows[0])
    rest = [scr.norm(r) for r in rows[1:] if scr.norm(r)]
    if not rest:
        return False
    head = scr.norm((draft or "").split("\n")[0])      # 输入框第一行（长行折行时只是它的开头）
    after_first = head[len(first):] if head.startswith(first) else head
    return rest[0][:12] in after_first


# ----------------------------------------------------------------------------- Agent 自己的记录（权威来源）
# 屏幕只用来判断"能不能安全地往输入框里放字"（审批、草稿、忙）。送达、结束、回答正文都以 Agent 自己写的记录为准：
# 屏幕会被重画、被截短、被用户滚动，长回答在屏幕上读不全（Windows 回执：屏幕 1 轮、回答 0 字；节点 300 字而记录 5186 字）。
DELIVER_TIMEOUT = 12.0       # 回车之后多久内必须看到送达（记录里出现这一问，或 Agent 开始忙、输入框清空）


def record_of(vals: dict, kind: str):
    """绑定的那段记录（Transcript）；没绑定、或文件还没建出来返回 None。"""
    tid = vals.get("transcript_id")
    if not isinstance(tid, str) or not tid:
        return None
    path = vals.get("transcript_path") or ""
    if path:
        cached = transcripts.load(kind, path)
        if cached is not None and cached.session_id.lower() == tid.lower():
            return cached
        vals.pop("transcript_path", None)
    found = transcripts.locate(kind, tid)
    if not found or found == path:
        return None
    rec = transcripts.load(kind, found)
    if rec is None or rec.session_id.lower() != tid.lower():
        return None
    vals["transcript_path"] = found
    return rec


def _record_stamp(path):
    try:
        st = os.stat(path)
        return st.st_mtime_ns, st.st_size, st.st_ino
    except OSError:
        return None


@dataclass
class _Observation:
    tid: str
    path: str
    stamp: tuple                 # 完整核对时的版本，用于发现窗格状态可能已经变化
    checked: float = field(default_factory=time.monotonic)
    read_stamp: tuple | None = None  # 画布已读到的版本，避免同目录其他会话写入时反复解析


def _follow_sizes(paths, stop, progress):
    """Windows 的 Codex 会保持写句柄打开，文件变长时修改时间和目录通知都可能延迟。
    所有可见会话共用一个后台任务，只查已核对文件的属性，静止时不读正文、不唤醒界面。"""
    seen = {}
    while not stop.wait(0.3):
        current = {}
        for path, initial in paths().items():
            if stop.is_set():
                return
            current[path] = _record_stamp(path)
            if current[path] != seen.get(path, initial):
                progress(path)
        seen = current


def record_index(rec, sent: str, start: int, truncated: bool = False, not_before: float = 0) -> int:
    """记录里"我们这一问"的序号（不早于 start）。**只按提问的文字认**：
    认不出就是还没写进记录——记录里多出来的另一轮可能是用户同时在终端里问的，不能当成我们这一问
    （Windows 回执：旧版把终端里先问的另一个问题数成了画布的问题）。同一句话问两次时取 start 之后的第一次。
    truncated：sent 只是识别键（旧版节点没存完整发送文字）。"""
    if rec is None or not sent:
        return -1
    for i in range(max(0, start), len(rec.turns)):
        turn = rec.turns[i]
        if not_before and turn.ts and not turn.since(not_before):
            continue
        if transcripts.prompt_matches(sent, turn.prompt, truncated):
            return i
    return -1


def record_rows(rec) -> list:
    """[(识别键, 提问, 回答, 是否结束, 提问时间, 过程, 是否中断)]，前四项与 _turn_rows 同形。
    过程（turn_progress）只给最后两轮：进行中的那一轮显示最新进展、刚结束的那一轮收起成"过程 N 步"。"""
    if rec is None:
        return None
    n = len(rec.turns)
    return [(t.key, t.prompt, t.answer or ("（已中断）" if t.interrupted else ""),
             t.complete, t.ts, turn_progress(t) if i >= n - 2 else None, t.interrupted)
            for i, t in enumerate(rec.turns)]


PROCESS_KEEP = 30       # 结束后在节点上留多少步（存档里；更早的只留计数）


def turn_progress(t, last: int = 8) -> dict:
    """一轮的工作过程摘要（跨线程传、存档用；不含工具输出）。进行中：最近 last 步；结束：收起用的 process_summary。"""
    if t.complete:
        return process_summary(t)
    return {"n": len(t.steps), "steps": [list(s) for s in t.steps[-last:]], "steers": list(t.steers), "tools": t.tools}


def process_summary(t) -> dict:
    """结束后只折叠工作过程，最终正文在节点里单独显示。"""
    steps = t.process_steps()
    return {"n": len(steps), "steps": [list(s) for s in steps[-PROCESS_KEEP:]], "steers": list(t.steers),
            "tools": t.tools, "done": True}


ERROR_ANSWER = re.compile(r"^(API Error|Error:|Request failed|unexpected status)", re.I)


def wait_not_scrolling(mux: Mux, p: PaneInfo, progress, cancel, poll: float = POLL, *, initial=None):
    """用户正在终端里滚动查看（复制模式）时不往里发任何键：等用户自己退出滚动。不替用户退出。"""
    told = False
    scrolling = mux.in_mode(p) if initial is None else initial
    while scrolling:
        if cancel():
            raise Cancelled()
        if not told:
            progress("scrolling")
            told = True
        time.sleep(max(poll, 0.3))
        scrolling = mux.in_mode(p)
    if told:
        progress("scrolled")
    if cancel():
        raise Cancelled()
    return told


def _unknown_directory(path):
    return not path or bool(re.fullmatch(r"[A-Za-z]:[\\/]", path))


def _record_directory(p, vals=None):
    """psmux 有时只返回盘符根目录，优先沿用实际启动目录。"""
    path = p.path or ""
    if _unknown_directory(path):
        known = (vals or {}).get("workdir", "")
        if not _unknown_directory(known):
            return known
    return path


def _current_record(p, vals, kind):
    """已核对的 Claude 进程可能在不换 PID 的情况下开始新对话。"""
    if kind != "claude" or not vals.get("agent_pid") or not vals.get("agent_started"):
        return ""
    identity = {"pid": vals["agent_pid"], "started": vals["agent_started"]}
    return claude_pid_session(identity, _record_directory(p, vals))


def _check_record(p, vals, kind):
    expected = vals.get("transcript_id")
    if expected:
        current = _current_record(p, vals, kind)
        if current and current != expected:
            raise SessionError("终端已切换对话，请核对输入框后再发送。", "changed")


def _checked_input(mux, vals, p, kind, progress, cancel, poll, lines=120, *, verify=False):
    """滚动可能在读屏期间开始。退出复制模式后重新核对进程、窗格和输入框。"""
    while True:
        if cancel():
            raise Cancelled()
        screen = screen_of(mux, p, kind, lines)
        # 只用读屏之后新查的窗格状态。粘贴后第二次核对时，list-panes 同时确认身份和复制模式。
        checked_at = time.monotonic()
        if verify:
            p, _ = resolve(mux, vals)
        mode = getattr(p, "in_mode", None) if verify else None
        if not wait_not_scrolling(mux, p, progress, cancel, poll, initial=mode):
            _check_record(p, vals, kind)
            if time.monotonic() - checked_at < 0.5:
                return screen
            # 慢查询期间可能已手输、切到审批框或重新开始滚动。只重读输入区。
            fresh = screen_of(mux, p, kind, 120)
            if not wait_not_scrolling(mux, p, progress, cancel, poll):
                if (screen.state, screen.draft, screen.has_input) != (fresh.state, fresh.draft, fresh.has_input):
                    raise SessionError("核对期间终端输入或状态发生变化，已停止发送。", fresh.state)
                _check_record(p, vals, kind)
                return screen
        verify = True


def confirm_delivery(mux: Mux, vals: dict, p: PaneInfo, kind: str, sent: str, r0: int, progress, cancel) -> None:
    """按过回车之后确认问题真的发出去了。没发出去（比如回车被复制模式吃掉了）就不假装在等回答。
    输入框里还是我们那段字、Agent 没开始忙：在不处于滚动模式时再按一次回车（只此一次）；仍不行就报"还在输入框里"。"""
    t0, retried = time.time(), False
    while True:
        if cancel():
            raise Cancelled()
        rec = record_of(vals, kind)
        if record_index(rec, sent, r0, not_before=vals.get("submitted_at", 0)) >= 0:
            return
        s = screen_of(mux, p, kind, 120)
        if rec is None and not s.draft and s.state in ("busy", "approval", "idle"):
            return  # 无可读记录时走屏幕回退，wait_turn 仍会核对提问
        if rec is not None and len(rec.turns) > r0:
            retried = True  # 同期出现另一问，绝不代按回车
        if not retried and time.time() - t0 > 2.5 and s.state == "draft" and _is_ours(s.draft, sent):
            s2 = _checked_input(mux, vals, p, kind, progress, cancel, POLL, verify=True)
            if cancel():
                raise Cancelled()
            if s2.state == "draft" and _is_ours(s2.draft, sent):
                mux.submit(p)
            retried = True
            continue
        if time.time() - t0 > DELIVER_TIMEOUT:
            if not _is_ours(s.draft, sent):
                raise SessionError("已尝试提交，但没有找到这条提问的回执。请先核对终端，稍后会继续同步。", "unknown")
            raise SessionError("问题停在终端输入框里，还没发出去：在终端里按回车，或清掉后在画布上重发。", "draft")
        time.sleep(0.25)


def _is_ours(draft: str, sent: str) -> bool:
    """忽略终端折行和灰色空格，保留大小写、符号与附件。折叠提示的字数/行数不能证明内容。"""
    visible = "".join(draft.split())
    return bool(visible) and visible == "".join(sent.split())


def _paste_chunks(text: str, kind: str):
    """让输入框可以逐段核对。Claude 一次粘贴三处换行、两种 CLI 一次粘贴长文时会折叠。"""
    start = 0
    while start < len(text):
        end = min(len(text), start + 640)
        if kind == "claude":
            part = text[start:end].split("\n", 3)
            if len(part) == 4:
                end -= len(part[3]) + 1
        yield text[start:end]
        start = end


def _await_echo(mux, p, kind, sent, cancel, *, progress=None, steering=False, slow=False):
    """终端可能连续多帧只画出同一个前缀。只在看到完整输入时继续。"""
    deadline = time.monotonic() + (5 + len(sent) / 60 if slow else 8)
    expected = "".join(sent.split())
    while True:
        if cancel():
            raise Cancelled()
        s = screen_of(mux, p, kind, 120)
        if cancel():
            raise Cancelled()
        state = "pasted" if steering else s.state
        visible = "".join(s.draft.split())
        changed = s.state == "approval" or (not steering and s.state == "busy")
        if not changed and visible and visible == expected:
            return
        if progress is not None and wait_not_scrolling(mux, p, progress, cancel):
            deadline = time.monotonic() + 8
            continue
        if changed:
            raise SessionError("粘贴时终端状态变了，没有按回车，请到终端里检查。", state)
        if not visible and time.monotonic() >= deadline and not steering:
            raise SessionError("没有认出粘贴的内容，没有按回车。核对问题完整后可直接在终端里按回车，"
                               "回答会收回到这里。", "draft")
        if not expected.startswith(visible) or time.monotonic() >= deadline:
            raise SessionError("没有在终端输入框里核对到完整内容，没有按回车。请到终端里检查。", state)
        time.sleep(0.15)


def _legacy_paste(mux, vals, p, kind, text, progress, cancel, poll):
    """只在旧版 psmux 明确拒绝 send-paste 时使用原有输入方式。"""
    if "\n" in text and not vals.get("newline"):
        ok = mux.probe_newline(p)
        vals["newline"] = "ctrlj" if ok else "flat"
        progress("newline:" + vals["newline"])
    s = _checked_input(mux, vals, p, kind, progress, cancel, poll)
    if s.state not in SENDABLE:
        raise SessionError(refusal(s), s.state)
    sent = mux.paste(p, text, newline=vals.get("newline") == "ctrlj")
    if "\n" in text and "\n" not in sent:
        progress("flattened")
    _await_echo(mux, p, kind, sent, cancel, progress=progress, slow=True)
    return sent


def send_and_wait(mux: Mux, ses_vals: dict, text: str, progress, cancel, poll: float = POLL,
                  max_wait: float = 0) -> dict:
    """发送一轮并等待最终回答（工作线程里运行）。"""
    p, kind = resolve(mux, ses_vals)
    # /clear 后的首次提问可能早于画布下次核对。起始轮次必须取自实际接收这一问的记录。
    current = _current_record(p, ses_vals, kind)
    if current and current != ses_vals.get("transcript_id"):
        if ses_vals.get("transcript_id") and ses_vals.get("from_queue"):
            raise SessionError("排队期间终端切换了对话，请核对后继续发送。", "changed")
        ses_vals.update(transcript_id=current, transcript_path="")
        progress("bind:" + current)
    # 首次读取历史可能较慢，放在核对输入框之前，避免核对和回车之间用户已经开始输入。
    rec = record_of(ses_vals, kind)
    r0 = len(rec.turns) if rec is not None else 0
    s = _checked_input(mux, ses_vals, p, kind, progress, cancel, poll, HISTORY_LINES)
    if s.state not in SENDABLE:
        raise SessionError(refusal(s), s.state)
    n0 = len(s.turns)
    text = text.strip().replace("\r\n", "\n")
    if not text:
        raise SessionError("请输入要发送的内容。", "draft")
    sent = ""
    for chunk in _paste_chunks(text, kind):
        if cancel():
            raise Cancelled()
        legacy = False
        try:
            mux.paste_chunk(p, chunk)
        except MuxError as e:
            if sent or mux.backend != "psmux" or not re.search(r"unknown command.*send-paste", str(e), re.I):
                raise
            legacy = True
            sent = _legacy_paste(mux, ses_vals, p, kind, text, progress, cancel, poll)
        else:
            sent += chunk
            _await_echo(mux, p, kind, sent, cancel, progress=progress)
        ready = _checked_input(mux, ses_vals, p, kind, progress, cancel, poll, verify=True)
        if ready.state != "draft" or not _is_ours(ready.draft, sent):
            raise SessionError("终端输入框变了，没有提交，请到终端里检查。", ready.state)
        if "\n" in sent and lines_ran_together(sent, ready.draft):
            raise SessionError("多行问题在输入框里连成了一行，没有提交，请到终端里检查或清掉。", "draft")
        if legacy:
            break
    key = scr.echo_key(sent)
    if cancel():
        # 用户已经"停止等待"：画布上这条已经退回草稿，此时再按回车就会悄悄发出去（之后还可能被重发一遍）。
        # 字留在终端输入框里，用户看得见
        raise Cancelled()
    ses_vals["submitted_at"] = time.time()
    # 回车命令本身可能超时，先记下尝试，避免队列把结果不明的消息再发一遍。
    progress(f"submitted:{ses_vals['submitted_at']}:{r0}")
    mux.submit(p)
    confirm_delivery(mux, ses_vals, p, kind, sent, r0, progress, cancel)
    progress("delivered")
    return wait_turn(mux, ses_vals, kind, key, n0, progress, cancel, poll, max_wait, r0=r0, sent=sent)


STEER_CHECKS = 2          # 插话前连续几次看到"忙、没有确认框、输入框是空的"
STEER_CONFIRM = 8.0       # 按回车后多久内要看到它进了 Agent（记录里排上了 / 并进了这一轮 / 输入框空了）


def steer_unsupported(backend: str) -> str:
    """不能中途插话的原因（空字符串 = 可以）。插话必须一次调用把整段放进去（Mux.paste_whole）：
    tmux 用括号粘贴，psmux 用 send-paste（Windows 实测 3.4.0 可用）。逐字输入永远不用。"""
    if backend not in ("tmux", "psmux"):
        return "这个终端后端不能整段粘贴，不能插话：可以排队发送（答完后自动发）。"
    return ""


NO_WHOLE_PASTE = "这个 psmux 不支持 send-paste（整段粘贴），插话需要它；没有往终端里输入任何字。可以排队发送，或升级 psmux。"


def _steer_count(rec, key: str, r0: int) -> int:
    """同一句话可以重复插入。上一轮的提问和排队转为插话的旧记录都不算新回执。"""
    total = sum(transcripts.compact(q) == key for q in rec.queued)
    for i in range(max(0, r0 - 1), len(rec.turns)):
        turn = rec.turns[i]
        if i >= r0 and transcripts.compact(turn.prompt) == key:
            total += 1
        total += sum(transcripts.compact(s) == key for s in turn.steers)
    return total


def steer_send(mux: Mux, ses_vals: dict, text: str, progress, cancel, poll: float = POLL) -> dict:
    """Agent 正在答的时候插一句（工作线程里运行）。整段一次放进去：tmux 括号粘贴，psmux send-paste（多行压成一行）。
    任何一步对不上就不按回车：
    - 按之前：连续两次看到 Agent 在忙、没有确认框、输入框认得出而且是空的（用户自己在终端里打了一半的字不碰）；
    - 粘贴之后：输入框里恰好是我们这段，Agent 仍在忙、没有冒出确认框，才按一次回车；
    - 回车只按一次，不重试；没进去就报"留在输入框里"，交给用户。"""
    why = steer_unsupported(mux.backend)
    if why:
        raise SessionError(why, "unsupported")
    p, kind = resolve(mux, ses_vals)
    rec = record_of(ses_vals, kind)
    r0 = len(rec.turns) if rec is not None else 0
    key = transcripts.compact(text)
    previous = _steer_count(rec, key, r0) if rec else 0

    def received():
        current = record_of(ses_vals, kind)
        return (rec is not None and current is not None and current.session_id == rec.session_id
                and _steer_count(current, key, r0) > previous)

    for k in range(STEER_CHECKS):
        s = _checked_input(mux, ses_vals, p, kind, progress, cancel, poll)
        if s.state == "approval":
            raise SessionError("终端里在等你确认，没有插话：先在终端里处理。", "approval")
        if s.state != "busy":
            raise SessionError("Agent 已经不忙了：改成正常发送。", s.state)
        if not s.has_input:
            raise SessionError("没有认出终端的输入框，没有插话。", "unknown")
        if s.draft:
            raise SessionError("终端输入框里已经有字，没有插话：先在终端里处理那段字。", "draft")
        if k + 1 < STEER_CHECKS:
            time.sleep(max(0.2, min(poll, 0.5)))
    try:
        sent = mux.paste_whole(p, text)
    except MuxError as e:
        if mux.backend == "psmux":
            raise SessionError(f"{NO_WHOLE_PASTE}（{str(e)[:80]}）", "unsupported")
        raise
    _await_echo(mux, p, kind, sent, cancel, progress=progress, steering=True)
    ready = _checked_input(mux, ses_vals, p, kind, progress, cancel, poll, verify=True)
    # 粘贴之后的失败一律报 "pasted"：字可能留在输入框里，界面不能再把这句改成正常发送（会发两遍）
    if ready.state == "approval" or not _is_ours(ready.draft, sent):
        raise SessionError("按回车之前终端变了（确认框或输入框内容），没有按回车，请到终端里检查。", "pasted")
    if ready.state != "busy" or not ready.has_input:
        raise SessionError("按回车之前终端状态变了，没有按回车。插话的字留在输入框里。", "pasted")
    if cancel():
        raise Cancelled()                            # 已取消：不再按回车，字留在输入框里
    mux.submit(p)
    t0 = time.time()
    while time.time() - t0 < STEER_CONFIRM:
        if cancel():
            raise Cancelled()
        if received():
            return {"ok": True, "how": "record"}
        s3 = screen_of(mux, p, kind, 120)
        if s3.state == "approval":
            break
        if not s3.draft:
            if not ses_vals.get("transcript_id"):
                return {"ok": True, "how": "screen"}    # 没有记录可核对：输入框空了就算交给 Agent 了
        time.sleep(0.3)
    if received():
        return {"ok": True, "how": "record"}
    s4 = screen_of(mux, p, kind, 120)
    if s4.draft and _is_ours(s4.draft, sent):
        raise SessionError("插话还停在终端输入框里（没有重按回车）：在终端里按回车，或清掉。", "pasted")
    return {"ok": True, "how": "unconfirmed"}


def wait_turn(mux: Mux, ses_vals: dict, kind: str, key: str, n0: int, progress, cancel, poll: float = POLL,
              max_wait: float = 0, resumed: bool = False, r0: int = None, tindex: int = None,
              sent: str = "") -> dict:
    """已绑定时由对应的记录确认结束，终端只提供审批等状态。没有绑定记录时按屏幕判断。"""
    t0 = time.monotonic()
    s = None
    next_screen = 0.0
    last_sig, stable, last_state = None, 0, ""
    prog_sig = None
    submitted_at = ses_vals.get("submitted_at", 0)
    if r0 is None:
        rec = record_of(ses_vals, kind)
        r0 = (tindex if tindex is not None else max(0, len(rec.turns) - 1)) if rec is not None else 0
    start = max(r0, tindex) if tindex is not None and tindex >= 0 else r0
    turn_started = ses_vals.get("turn_started") or 0
    matched = None

    def matching_index(record):
        nonlocal turn_started, matched
        lower = start
        if record is not None and not lower and n0 and not any(t.ts for t in record.turns):
            lower = n0
        index = record_index(record, sent or key, lower, truncated=not sent, not_before=submitted_at)
        if index >= 0:
            ts = record.turns[index].ts
            if ts and turn_started and ts != turn_started:
                raise SessionError("终端记录已变更，未找到原提问。", "changed")
            turn_started = ts or turn_started
            if matched != (index, turn_started):
                matched = index, turn_started
                progress(f"rec:{r0}:{index}:{turn_started}")
        return index

    while True:
        if cancel():
            raise Cancelled()
        if max_wait and time.monotonic() - t0 > max_wait:
            raise SessionError("等待超时。Agent 可能还在运行，稍后点「同步」收回回答。", "busy")
        path = ses_vals.get("transcript_path")
        stamp = _record_stamp(path) if path and last_sig else None
        rec = record_of(ses_vals, kind)
        ti = matching_index(rec)
        # 记录写完后，窗格可能已经退出或恢复成另一个进程。只读取绑定的这一轮，
        # 连续两次拿到同一份最终正文即可收回；不要把后续提问当成这一轮的变化。
        if ti >= 0 and rec.turns[ti].complete:
            t = rec.turns[ti]
            sig = (rec.session_id, ti, t.ts, t.answer, t.interrupted)
            if sig == last_sig:
                si = s.turn_for(key, after=n0)[0] if s else -1
                ans = t.answer or ("（已中断）" if t.interrupted else "")
                observed = (rec.session_id, path, stamp) if stamp and rec.path == path else None
                return {"answer": ans, "error": bool(ERROR_ANSWER.match(ans)), "tools": t.tools, "index": si,
                        "interrupted": t.interrupted, "key": t.key or key, "tindex": ti, "bind": rec.session_id,
                        "record_observed": observed,
                        "turns": _turn_rows(s) if s else [], "rec": record_rows(rec), "process": process_summary(t)}
            last_sig = sig
            time.sleep(min(poll, 0.2))
            continue
        if rec is not None:
            last_sig, stable = None, 0
        # 已绑定的记录可以直接跟随。只为审批框等终端状态定期核对窗格，
        # 无需为了收每一步进展、确认结束重复读取数千行历史。
        if rec is None or time.monotonic() >= next_screen:
            try:
                p, _ = resolve(mux, ses_vals)
                s = screen_of(mux, p, kind, 120 if rec is not None else HISTORY_LINES)
            except (SessionError, MuxError):
                # 查询 psmux 期间退出的 Agent 也可能刚把回答落盘。
                latest = record_of(ses_vals, kind)
                i = matching_index(latest)
                if i >= 0 and latest.turns[i].complete:
                    continue
                raise
            next_screen = time.monotonic() + 3.0
            if s.state in ("busy", "approval") and s.state != last_state:
                progress(s.state)
            if not ses_vals.get("transcript_id") and (s.turns or sent):
                bind_record(mux, p, kind, s, ses_vals, sent)
            # 第一次绑定或核对期间可能追加了记录。重新匹配，不依赖读取器是否复用对象。
            rec = record_of(ses_vals, kind)
            ti = matching_index(rec)
            if ti >= 0 and rec.turns[ti].complete:
                last_state = s.state
                continue
        if ti >= 0:
            t = rec.turns[ti]
            psig = (len(t.steps), t.steps[-1] if t.steps else None, len(t.steers))
            if psig != prog_sig:
                prog_sig = psig
                progress("steps:" + json.dumps(turn_progress(t), ensure_ascii=False))
        elif rec is not None and time.monotonic() - t0 >= ECHO_TIMEOUT:
            raise SessionError("Agent 的记录里没有找到这次提问，请到终端里核对；之后出现的回答会自动同步。", "unknown")
        if rec is not None:
            last_state = s.state
            time.sleep(poll)
            continue
        i, turn = s.turn_for(key, after=n0)
        last_state = s.state
        if turn is not None and s.state in ("idle", "draft") and turn.complete:
            ans, err = turn.outcome()
            sig = (len(s.turns), i, ans)
            stable = stable + 1 if sig == last_sig else 0
            last_sig = sig
            if stable >= 1:          # 连续两次一样：真正停下来了
                return {"answer": ans, "error": err, "tools": turn.used_tools(), "index": i, "key": turn.key or key,
                        "turns": _turn_rows(s)}
        else:
            stable, last_sig = 0, None
        if turn is None and s.state in ("idle", "draft") and time.monotonic() - t0 > ECHO_TIMEOUT:
            raise SessionError("终端里没有出现这条提问，请到终端里看一下。", "unknown")
        time.sleep(poll)


def check_session(mux: Mux, ses_vals: dict) -> dict:
    """核对 + 读出当前屏幕状态与轮次（工作线程里运行）。"""
    p, kind = resolve(mux, ses_vals)
    s = screen_of(mux, p, kind)
    out = {"state": s.state, "detail": s.detail, "kind": kind, "pane_id": p.pane_id, "turns": _turn_rows(s)}
    out.update(bind_record(mux, p, kind, s, ses_vals))
    tid = ses_vals.get("transcript_id")
    if tid:
        path = ses_vals.get("transcript_path") or transcripts.locate(kind, tid)
        stamp = _record_stamp(path) if path else None
        if path:
            ses_vals["transcript_path"] = path
        rec = record_of(ses_vals, kind) if path else None
        # 记录有可能被移动、替换；只对刚才读过并且核对过身份的文件启用空闲快路径。
        if rec is not None and stamp is not None and rec.path == path:
            out["record_observed"] = (tid, path, stamp)
        out["rec"] = record_rows(rec)
    else:
        out["rec"] = None
    return out


_NO_MATCH: dict = {}


def bind_record(mux: Mux, p: PaneInfo, kind: str, s, vals: dict, sent: str = "") -> dict:
    """找出这个 Agent 进程现在写的那段记录（工作线程里调用）。返回 {"bind": id, "bind_why": …}；没变化返回 {}。
    - Claude：pid 文件里的当前会话 id（/clear 之后会换成新的一段）；
    - 命令行里写明的 id；
    - 都没有时，屏幕上最近几轮能在记录里连续对上、且只有一份对得上（transcripts.find）。
    认不准就不绑定：之后照旧按屏幕工作。"""
    # 调用方刚核对过这个窗格及 Agent 的启动时间，不必在同一次检查里再枚举整棵进程树。
    if vals.get("agent_pid") and vals.get("agent_started"):
        ident = {"pid": vals["agent_pid"], "started": vals["agent_started"]}
    else:
        ident = agent_identity(p)
    # 同一进程的启动参数固定。绑定后只查 Claude 可随 /clear 变化的会话文件。
    cwd = _record_directory(p, vals)
    if vals.get("transcript_id"):
        sid = claude_pid_session(ident, cwd) if kind == "claude" else ""
    else:
        sid = bound_transcript_id(kind, cwd, ident)
    why = "pid" if sid else ""
    if not sid and not vals.get("transcript_id"):
        active = bool(s.turns and not s.turns[-1].complete and s.state in ("busy", "approval"))
        done = [t.key for t in s.turns if active or t.complete]
        submitted = vals.get("submitted_at", 0) if sent else 0
        miss = (ident["pid"], ident["started"], cwd, tuple(done[-6:]), submitted)
        if (done or submitted) and time.time() - _NO_MATCH.get(miss, 0) > (2 if active or submitted else 60):
            trn = transcripts.find(kind, cwd, done, sent=sent, submitted_at=submitted)
            if active and not submitted and trn is not None and not (
                    trn.turns and not trn.turns[-1].complete
                    and transcripts.prompt_matches(s.turns[-1].prompt, trn.turns[-1].prompt)):
                trn = None
            if trn is not None:
                sid, why = trn.session_id, "content"
            else:
                if len(_NO_MATCH) > 256:
                    _NO_MATCH.clear()
                _NO_MATCH[miss] = time.time()     # 同样的屏幕一分钟内不再按内容找（核对每几秒一次）
    if sid and sid != vals.get("transcript_id"):
        vals["transcript_id"] = sid
        vals["transcript_path"] = trn.path if why == "content" else ""
        return {"bind": sid, "bind_why": why}
    return {}


def last_complete(turns: list) -> int:
    for i in range(len(turns) - 1, -1, -1):
        if turns[i].complete:
            return i
    return -1


_CMDLINES: dict = {}


def _remember_cmdline(pid, started, command):
    if pid and started and command:
        if len(_CMDLINES) >= 256:
            _CMDLINES.clear()
        _CMDLINES[pid, started] = command


def agent_cmdline(pid: int) -> str:
    """读取已核对的 Agent 进程命令行，以识别 resume 的会话和启动参数。
    进程的命令行不会变：按 (pid, 启动时间) 缓存（Windows 上每读一次要起一个 PowerShell）。"""
    started = process_started(pid)
    cached = _CMDLINES.get((pid, started))
    if cached:
        return cached
    out = _read_cmdline(pid)
    _remember_cmdline(pid, started, out)
    return out


def _read_cmdline(pid: int) -> str:
    if pid and sys.platform == "win32":
        tool = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"),
                            "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        query = ("[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false);"
                 f"(Get-CimInstance Win32_Process -Filter 'ProcessId={int(pid)}').CommandLine")
        try:
            proc = subprocess.run([tool, "-NoProfile", "-NonInteractive", "-Command", query],
                                  capture_output=True, timeout=5, creationflags=subprocess.CREATE_NO_WINDOW)
            return proc.stdout.decode("utf-8", "replace").strip() if proc.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return ""
    if pid and sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                raw = f.read()
            # 每个参数之间是 \0。直接换成空格会丢掉参数边界：--settings '{"a":1}'、带空格的 --add-dir 路径
            # 在 resume_argv 里 shlex.split 回来就变了样，重新启动的 Agent 带着坏参数起不来。按 shell 规则引用后再拼
            import shlex
            args = [a.decode("utf-8", "replace") for a in raw.rstrip(b"\0").split(b"\0")] if raw else []
            return shlex.join(args)
        except OSError:
            return ""
    return ""


def _claude_pid_info(identity: dict) -> tuple[str, str]:
    """Claude Code 为每个交互进程写 <claude_home>/sessions/<pid>.json，里面是它**当前**的会话 id（/clear 之后会换）。
    先核对 pid 和进程启动时间（防 pid 复用），再取会话 id 和实际目录。"""
    pid = identity.get("pid") if identity else 0
    if not pid:
        return "", ""
    path = os.path.join(transcripts.claude_home(), "sessions", f"{pid}.json")
    try:
        with open(path, encoding="utf-8") as source:
            info = json.load(source)
        started = identity.get("started", "")
        if info.get("pid") != pid or not started or started.split(":", 1)[-1] != str(info.get("procStart")):
            return "", ""
        cwd = info.get("cwd")
        return str(uuid.UUID(info["sessionId"])), cwd if isinstance(cwd, str) else ""
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return "", ""


def claude_pid_session(identity: dict, cwd: str = "") -> str:
    sid, actual = _claude_pid_info(identity)
    # Windows psmux 对外部会话也会报告 C:\ ，即使 Claude 实际运行在另一个卷。
    if actual and not _unknown_directory(cwd) and not transcripts._same_dir(actual, cwd):
        return ""
    return sid


def bound_transcript_id(kind, cwd, identity, cmdline=None):
    """这个 Agent 进程现在写的是哪一段记录。Claude 优先认 pid 文件（反映 /clear 之后的新会话），其次命令行里的 id。"""
    if kind == "claude":
        sid = claude_pid_session(identity, cwd)
        if sid:
            return sid
    return transcripts.session_hint(agent_cmdline(identity["pid"]) if cmdline is None else cmdline)


def read_history(mux: Mux, p: PaneInfo, kind: str, chain_keys: list, pointer_key, vals: dict = None,
                 first_tindex: int = None) -> dict:
    """可以导入到链头后面的历史轮次（工作线程里调用）。
    来源优先用 Agent 自己保存的会话记录（完整，不受终端回滚长度限制），对不上时退回终端回滚。
    chain_keys：链上已有轮次的识别键；pointer_key：链已跟踪到的那一轮（None = 新接入，取屏幕上最后一个已结束的轮次）。
    返回 {"rows": [(提问, 回答)], "source": "transcript"|"screen", "path", "note"}，rows 都在链上最早一轮之前。"""
    trn = record_of(vals, kind) if vals and vals.get("transcript_id") else None
    if trn is not None and first_tindex is not None:
        # 已绑定的记录可以离线补入。窗格退出、被替换或正在滚动都不会改变这份历史。
        if not 0 <= first_tindex <= len(trn.turns):
            raise SessionError("记录长度已变化，无法定位链上的第一轮。请先同步。", "changed")
        earlier = trn.turns[:first_tindex]
        rows = [(t.prompt, t.answer or ("（已中断）" if t.interrupted else "（没有文字回答）")) for t in earlier]
        return {"rows": rows, "times": [t.ts for t in earlier],
                "source": "transcript", "path": trn.path, "note": ""}
    if p is None:
        p, kind = resolve(mux, vals)
    s = screen_of(mux, p, kind)
    done = [t for t in s.turns if t.complete]
    if pointer_key is None:
        pointer_key = done[-1].key if done else ""
    if trn is None:
        ident = agent_identity(p)
        cwd = _record_directory(p, vals)
        hint = bound_transcript_id(kind, cwd, ident)
        trn = transcripts.find(kind, cwd, [t.key for t in done], hint)
    note = ""
    if trn is not None:
        rows = [(t.prompt, t.answer or "（没有文字回答）") for t in trn.turns]
        keys = [t.key for t in trn.turns]
        if s.turns and not s.turns[-1].complete and keys and transcripts.same_key(keys[-1], s.turns[-1].key):
            rows, keys = rows[:-1], keys[:-1]     # 正在进行的那一轮：结束后由同步接上
        source, path = "transcript", trn.path
    else:
        rows = [(t.prompt, t.outcome()[0] or "（没有认出回答）") for t in done]
        keys = [t.key for t in done]
        source, path = "screen", ""
        note = "没有找到会话记录，只列出终端里还能看到的轮次"
    if pointer_key:
        end = transcripts.position_key(keys, pointer_key)
        if end < 0:
            raise SessionError("会话记录里找不到这条链的最后一轮，没有导入。", "unknown")
    else:
        end = len(keys) - 1
    expected = end - len(chain_keys) + 1
    j = expected
    if chain_keys:
        hits = [i for i in range(0, end + 1) if transcripts.same_key(chain_keys[0], keys[i])]
        if hits:
            j = min(hits, key=lambda i: abs(i - expected))
    j = max(0, min(j, len(rows)))
    return {"rows": rows[:j], "times": [t.ts for t in trn.turns[:j]] if trn else [],
            "source": source, "path": path, "note": note}


KEEP_FLAGS = {"claude": ("--model", "--effort", "--add-dir", "--permission-mode", "--settings", "--mcp-config"),
              "codex": ("-m", "--model", "-p", "--profile")}


def resume_argv(kind: str, exe: str, session_id: str, cmdline: str) -> list:
    """恢复同一段对话的命令行。保留原命令里的模型等少数参数；跳过权限的参数一律不带。"""
    import shlex
    try:
        if sys.platform == "win32" and cmdline:
            import ctypes
            nargs = ctypes.c_int()
            split = ctypes.windll.shell32.CommandLineToArgvW
            split.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_int)]
            split.restype = ctypes.POINTER(ctypes.c_wchar_p)
            ptr = split(cmdline, ctypes.byref(nargs))
            try:
                toks = list(ptr[:nargs.value]) if ptr else []
            finally:
                if ptr:
                    ctypes.windll.kernel32.LocalFree(ctypes.cast(ptr, ctypes.c_void_p))
        else:
            toks = shlex.split(cmdline) if cmdline else []
    except ValueError:
        toks = cmdline.split()
    keep = []
    i = 1
    while i < len(toks):
        t = toks[i]
        name, eq, val = t.partition("=")
        if name in KEEP_FLAGS.get(kind, ()):
            if not eq and i + 1 < len(toks):
                val = toks[i + 1]
                i += 1
            if not (name == "--permission-mode" and val == "bypassPermissions"):
                keep += [name, val]
        i += 1
    return ([exe, "--resume", session_id] if kind == "claude" else [exe, "resume", session_id]) + keep


def agent_exe(kind: str) -> str:
    from .agents import REGISTRY, candidate_paths
    info = REGISTRY.infos.get(kind)
    path = info.path if info is not None and getattr(info, "path", "") else ""
    return path or next((c for c in candidate_paths(kind) if os.path.isfile(c)), "") or (shutil.which(kind) or "")


def restart_agent(mux: Mux, vals: dict, wait: float = 25.0) -> dict:
    """见 SessionManager.restart_colored。工作线程里调用。"""
    p, kind = resolve(mux, vals)
    s = screen_of(mux, p, kind)
    if s.state not in SENDABLE:
        raise SessionError(f"{state_message(s.state)}：Agent 空闲时才能重新启动。", s.state)
    done = [t for t in s.turns if t.complete]
    ident = agent_identity(p)
    cmd = agent_cmdline(ident["pid"])
    cwd = _record_directory(p, vals)
    hint = bound_transcript_id(kind, cwd, ident, cmd)
    trn = transcripts.find(kind, cwd, [t.key for t in done], hint)
    if trn is None or not trn.session_id:
        raise SessionError("没有找到这段对话的会话记录，没有重新启动。"
                           "可以在终端里退出后用 resume 恢复，再点「同步」。", "unknown")
    exe = agent_exe(kind)
    if not exe:
        raise SessionError(f"没有找到 {kind} 命令", "unverified")
    argv = resume_argv(kind, exe, trn.session_id, cmd)
    p, _ = resolve(mux, vals)
    last_screen = screen_of(mux, p, kind)
    if last_screen.state not in SENDABLE or [t.key for t in last_screen.turns] != [t.key for t in s.turns]:
        raise SessionError("终端有了新的输入或活动，请等空闲后重试。", last_screen.state)
    try:
        mux.respawn(p, trn.cwd or cwd, argv)
    except MuxError as e:
        raise SessionError(f"没能在窗格里重新启动（{e}）。可以在终端里退出后运行：{' '.join(argv)}", "unknown")
    deadline, prev, verified_pid = time.time() + wait, None, 0
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            p2 = mux.verify_target(vals["session"], vals["window"], vals["pane"], vals["pane_id"])
        except MuxError:
            continue
        ident2 = agent_identity(p2)
        if ident2["kind"] != kind or ident2["pid"] == ident["pid"]:
            continue
        if verified_pid != ident2["pid"]:
            running_id = bound_transcript_id(kind, p2.path, ident2, agent_cmdline(ident2["pid"]))
            if running_id != trn.session_id:
                continue
            verified_pid = ident2["pid"]
        s2 = screen_of(mux, p2, kind)
        if s2.state == "idle":
            if done and not any(transcripts.same_key(done[-1].key, t.key) for t in s2.turns if t.complete):
                continue
            sig = (len(s2.turns), s2.turns[-1].key if s2.turns else "")
            if sig == prev:
                last = last_complete(s2.turns)
                return {"pane_pid": p2.pid, "agent_pid": ident2["pid"], "agent_started": ident2["started"],
                        "last_key": s2.turns[last].key if last >= 0 else "", "last_index": last,
                        "state": "idle", "detail": "空闲", "note": "", "transcript_id": trn.session_id}
            prev = sig
        elif s2.state in ("approval", "draft", "unknown"):
            prev = None
    raise SessionError("已重新启动，但 Agent 还没回到空闲，请到终端里看一下；"
                       "处理好后右键选「这还是同一段对话」。", "replaced")


# ----------------------------------------------------------------------------- 顺便问一句 / 一次性分叉（0.6.1）
# 从一段对话"现在"的状态问一句，只要一个回答：不进终端、不改那段对话、不建要管理的新会话。
# 只需要"哪种 Agent + 它自己的会话 id + 工作目录"——这些都来自本机的对话记录，**不需要 tmux/psmux**：
# 画布上的 Agent 链可以问，没有接终端、直接从本机记录选的对话也可以问。
#
# Claude（两种）：
#   btw  ：Claude Code 原生的「/btw 顺便问」（SDK 控制请求 side_question）。不用工具、只答一次、不写进那段对话。
#          `claude -p --resume <id> --input-format stream-json --output-format stream-json --verbose
#           --no-session-persistence`，从标准输入发 initialize 和 side_question，收到 control_response 就结束。
#          没有答案（空回答 / 报错 / 进程提前退出）时自动改用下面的 fork，并在回答里注明。
#   fork ：`claude --resume <id> --fork-session -p --output-format json --no-session-persistence`，问题从标准输入给。
#          可以读文件、跑只读命令；--fork-session 用新的会话 id，--no-session-persistence 不留记录文件。
# Codex：原生分叉 `codex exec fork <id> --ephemeral … -`（不留记录；Codex 要求那段对话至少有一轮）。
#   Windows 实测 0.172.0 通过；本机 0.169.0 的程序里也有 `codex exec fork`。
# 一律不带跳过权限的参数：非交互模式下需要批准的操作会被拒绝，Agent 只能读和回答。
FORK_TIMEOUT = 1800.0
BTW_TIMEOUT = 300.0
FORK_CONTEXT_CHARS = 24000
FORK_MODES = ("btw", "fork")


def _kept_flags(kind: str, exe: str, transcript_id: str, cmdline: str) -> list:
    keep = resume_argv(kind, exe, transcript_id or "x", cmdline)[3:]
    kept, i = [], 0
    while i < len(keep):
        if keep[i] == "--permission-mode":          # 分叉一律用默认权限（非交互模式下要批准的都会被拒绝）
            i += 2
            continue
        kept.append(keep[i])
        i += 1
    return kept


def fork_argv(kind: str, exe: str, transcript_id: str, cmdline: str, out_file: str = "", mode: str = "fork") -> list:
    kept = _kept_flags(kind, exe, transcript_id, cmdline)
    if kind == "claude":
        if mode == "btw":
            return [exe, "-p", "--resume", transcript_id, "--input-format", "stream-json",
                    "--output-format", "stream-json", "--verbose", "--no-session-persistence"] + kept
        return [exe, "--resume", transcript_id, "--fork-session", "-p", "--output-format", "json",
                "--no-session-persistence"] + kept
    # `codex exec [OPTIONS] fork [OPTIONS] <id> [PROMPT]`：-p/--profile 只属于 exec 那一级，要放在 fork 前面
    lead, rest, i = [], [], 0
    while i < len(kept):
        (lead if kept[i] in ("-p", "--profile") else rest).extend(kept[i:i + 2])
        i += 2
    return ([exe, "exec"] + lead + ["fork", transcript_id, "--ephemeral", "--skip-git-repo-check"] + rest
            + (["--output-last-message", out_file] if out_file else []) + ["-"])


def fork_context(rec, question: str) -> str:
    """把记录里最近的轮次（不超过 FORK_CONTEXT_CHARS 字）放在问题前面。0.6.1 起两种 Agent 都用原生分叉，
    这个只留给"没有原生分叉"的情况备用。"""
    parts, used = [], 0
    for t in reversed(rec.turns if rec is not None else []):
        piece = f"【我】{t.prompt}\n【你】{t.answer or '（没有文字回答）'}\n"
        if used + len(piece) > FORK_CONTEXT_CHARS and parts:
            break
        parts.append(piece[-FORK_CONTEXT_CHARS:])
        used += len(piece)
    if not parts:
        return question
    return ("下面是我们在这个项目里到目前为止的对话（供参考，只读）：\n\n" + "\n".join(reversed(parts))
            + "\n——\n现在请只回答下面这一个问题（这是一次性的提问，回答完就结束）：\n" + question)


class _NoBtw(Exception):
    """原生 btw 没给出答案：改用完整分叉。"""


def _popen(kind, argv, workdir):
    from .envutil import clean_env
    env = clean_env(os.environ)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        return subprocess.Popen(argv, cwd=workdir if workdir and os.path.isdir(workdir) else None, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                creationflags=flags)
    except OSError as e:
        raise SessionError(f"启动 {kind} 失败：{e}", "unknown")


def _run_once(proc, stdin_text: str, cancel, timeout: float, what: str):
    """把 stdin_text 写进去、关上标准输入，等进程结束（可取消、有超时）。返回 (退出码, 标准输出, 标准错误)。"""
    t0, first, out, err = time.time(), True, b"", b""
    try:
        while True:
            if cancel():
                proc.kill()
                raise Cancelled()
            if time.time() - t0 > timeout:
                proc.kill()
                raise SessionError(f"{what}等了 {int(timeout // 60)} 分钟还没有回答，已经停止。", "busy")
            try:
                o, e_ = proc.communicate(stdin_text.encode("utf-8") if first else None, timeout=0.5)
                out, err = o or b"", e_ or b""
                break
            except subprocess.TimeoutExpired:
                first = False
    finally:
        if proc.poll() is None:
            proc.kill()
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def _side_question(exe, tid, cmd, workdir, question, progress, cancel) -> str:
    """Claude 原生 btw。返回回答文字；没有答案时抛 _NoBtw（调用方改用完整分叉）。"""
    import queue
    import threading
    import uuid as _uuid
    proc = _popen("claude", fork_argv("claude", exe, tid, cmd, mode="btw"), workdir)
    progress("started")
    lines, errbuf = queue.Queue(), []

    def pump(stream, sink, eof):
        try:
            for raw in iter(stream.readline, b""):
                sink(raw.decode("utf-8", "replace"))
        except (OSError, ValueError):
            pass
        finally:
            if eof:
                lines.put(None)                               # 标准输出结束 = 进程退出了
    threading.Thread(target=pump, args=(proc.stdout, lines.put, True), daemon=True).start()
    threading.Thread(target=pump, args=(proc.stderr, errbuf.append, False), daemon=True).start()

    def send(obj):
        proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        proc.stdin.flush()
    init_id, ask_id = "sdd-init-" + _uuid.uuid4().hex[:8], "sdd-btw-" + _uuid.uuid4().hex[:8]
    t0, asked = time.time(), False
    try:
        try:
            send({"type": "control_request", "request_id": init_id, "request": {"subtype": "initialize"}})
        except OSError:
            raise _NoBtw("进程没有接收输入")

        def ask():
            try:
                send({"type": "control_request", "request_id": ask_id,
                      "request": {"subtype": "side_question", "question": question}})
            except OSError:
                raise _NoBtw("进程没有接收输入")
        while True:
            if cancel():
                raise Cancelled()
            if time.time() - t0 > BTW_TIMEOUT:
                raise _NoBtw("超时")
            try:
                ln = lines.get(timeout=0.3)
            except queue.Empty:
                continue
            if ln is None:                                    # 进程结束了还没有答案
                raise _NoBtw(("".join(errbuf).strip()[-300:]) or "进程提前结束")
            try:
                obj = json.loads(ln)
            except ValueError:
                continue
            if not isinstance(obj, dict) or obj.get("type") != "control_response":
                continue
            r = obj.get("response") or {}
            rid = r.get("request_id")
            if rid == init_id and not asked:
                asked = True
                ask()
                continue
            if rid != ask_id:
                continue
            if r.get("subtype") != "success":
                raise _NoBtw(str(r.get("error") or "出错"))
            body = r.get("response") or {}
            text = (body.get("response") if isinstance(body, dict) else body) or ""
            if not isinstance(text, str) or not text.strip():
                raise _NoBtw("空回答")
            return text.strip()
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()


def fork_target(vals: dict) -> tuple:
    """(provider, 会话 id)。"""
    return vals.get("provider") or "", vals.get("transcript_id") or ""


def run_fork(vals: dict, workdir: str, question: str, progress, cancel, mode: str = "btw") -> dict:
    """工作线程里运行：问一次，返回 {"answer", "error", "via"}。vals 只需要 provider、transcript_id（可选 agent_pid）。"""
    from . import diag
    kind, tid = fork_target(vals)
    exe = agent_exe(kind)
    diag.log("btw.run", kind=kind, mode=mode, exe=exe or "-", tid=(tid or "-")[:8],
             workdir_ok=bool(workdir and os.path.isdir(workdir)), chars=len(question))
    if not exe:
        raise SessionError(f"没有找到 {kind} 命令", "unverified")
    if not tid:
        raise SessionError("还没找到这段对话的会话记录，点「同步」后再试。", "unknown")
    cmd = agent_cmdline(vals.get("agent_pid") or 0) if vals.get("agent_pid") else ""
    note = ""
    if kind == "claude" and mode == "btw":
        try:
            return {"answer": _side_question(exe, tid, cmd, workdir, question, progress, cancel),
                    "error": False, "via": "btw"}
        except _NoBtw as e:
            diag.log("btw.fallback", reason=str(e)[-400:])
            note = "（顺便问没有回答，已改用完整分叉）\n\n"
    out_file = ""
    if kind == "codex":
        import tempfile
        fd, out_file = tempfile.mkstemp(prefix="sdd-fork-", suffix=".txt")
        os.close(fd)
    proc = _popen(kind, fork_argv(kind, exe, tid, cmd, out_file, mode="fork"), workdir)
    progress("started")
    try:
        rc, text, tail = _run_once(proc, question, cancel, FORK_TIMEOUT, "分叉")
    finally:
        if kind == "codex":
            try:
                with open(out_file, encoding="utf-8") as f:
                    got = f.read().strip()
            except OSError:
                got = ""
            try:
                os.remove(out_file)
            except OSError:
                pass
    text, tail = text.strip(), tail.strip()[-400:]
    diag.log("btw.exit", kind=kind, rc=rc, out_chars=len(text), stderr=tail[-300:])
    if kind == "codex":
        text = got or text
    elif text.startswith("{"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                text = str(obj.get("result") or "").strip()
                if obj.get("is_error"):
                    return {"answer": note + (text or tail or "（分叉出错，没有回答）"), "error": True, "via": "fork"}
        except ValueError:
            pass
    if rc != 0 and not text:
        raise SessionError(f"{kind} 分叉失败（退出码 {rc}）" + (f"：{tail}" if tail else ""), "unknown")
    return {"answer": note + (text or "（没有文字回答）"), "error": bool(rc), "via": "fork"}


def _turn_rows(s: scr.Screen) -> list:
    """[(识别键, 提示, 回答或报错, 是否结束)]：画布同步终端轮次用。"""
    return [(t.key, t.prompt, t.outcome()[0], t.complete) for t in s.turns]


# ----------------------------------------------------------------------------- 界面线程
class SessionManager(QObject):
    changed = Signal(str)            # 会话 id（状态变化）
    node_changed = Signal(str)       # 节点 id（回答写入、状态变化）
    notice = Signal(str)             # 给用户的一句话（显示在画布底部提示）
    progress = Signal(str)           # 节点 id：进行中这一轮的最新进展变了（只重画这个节点，不重新排版）

    def __init__(self, store, settings):
        super().__init__()
        self.store = store
        self.settings = settings
        self.live = {}               # 节点 id -> 进行中这一轮的进展（turn_progress + since）。只在内存里
        self._turns = {}             # session id -> 正在发送/等待的 Task
        self._turn_node = {}         # session id -> 节点 id
        self._checks = {}            # session id -> 核对 Task
        self._observed_records = {}  # 空闲时只检查已绑定记录；定期完整核对仍能发现换进程、/clear 和终端草稿。
        self._record_files = QFileSystemWatcher(self)
        self._record_files.fileChanged.connect(self._record_written)
        self._size_paths = {}
        self._size_task = None
        self._size_stop = None
        self._record_reads = {}
        self._written_paths = set()
        self._read_timer = QTimer(self, singleShot=True, interval=120, timeout=self._read_written)
        self._forks = {}             # 一次性分叉的节点 id -> Task
        self._idle_seen = {}         # session id -> 连续几次核对是空闲（排队发送的缓冲）
        self._steers = {}            # session id -> 正在送进去的插话 Task（同一会话一次一句）
        self._no_whole_paste = set()  # 试过 send-paste 不行的会话（旧版 psmux）
        self.poll = POLL
        self._timer = QTimer(self, interval=3000, timeout=self._poll_busy)
        self._closed = False
        self.store.subscribe(self._store_changed)
        self.active = True

    @property
    def active(self):
        return self._active

    @active.setter
    def active(self, visible):
        self._active = visible
        self._update_polling()
        self._watch_records()

    def _store_changed(self, kind, obj):
        if kind == "session":
            self._watch_records()
        if kind == "session" or (not self.active and kind in ("node", "delete")):
            self._update_polling()

    def _queued_in_background(self):
        waiting = {n.session_id for n in self.store.nodes.values() if self.store.is_queued(n)}
        active = set()
        for sid in waiting:
            ses = self.store.sessions.get(sid)
            if ses and not ses.queue_paused:
                pending = self.store.pending_block(sid)
                if pending and self.store.is_queued(pending[0]) and "compose" not in pending[0].meta:
                    active.add(sid)
        return active

    def _update_polling(self):
        needed = not self._closed and self.store.sessions and (self.active or self._queued_in_background())
        if needed and not self._timer.isActive():
            self._timer.start()
        elif not needed:
            self._timer.stop()

    # ------------------------------------------------------------ 后端
    def mux_for(self, ses: AgentSession) -> Mux:
        backend, exe = find_exe(ses.backend, getattr(self.settings, "mux_path", ""))
        return Mux(ses.backend or backend, exe, ses.socket)

    def default_mux(self, socket: str = "") -> Mux:
        backend, exe = find_exe("", getattr(self.settings, "mux_path", ""))
        return Mux(backend, exe, socket)

    def vals(self, ses: AgentSession) -> dict:
        observed = self._observed_records.get(ses.id)
        path = observed.path if observed and observed.tid == ses.transcript_id else ""
        return {"session": ses.session, "window": ses.window, "pane": ses.pane, "pane_id": ses.pane_id,
                "provider": ses.provider, "pane_pid": ses.pane_pid, "agent_pid": ses.agent_pid,
                "agent_started": ses.agent_started, "newline": ses.newline, "transcript_id": ses.transcript_id,
                "transcript_path": path, "workdir": ses.workdir}

    def _lost_turn(self, node: Node, message: str):
        """原提问已从记录中消失，保留节点，释放进行中的状态。"""
        self.finish_live(node)
        node.status, node.answer = ERROR, message
        for field in ("live", "waiting", "stopped", "tindex"):
            node.meta.pop(field, None)
        self.node_changed.emit(node.id)

    def _apply_bind(self, ses: AgentSession, res: dict):
        """核对时发现了（或换了）这个 Agent 的记录：绑定。链上已有的节点在下一次同步时和记录逐轮对齐（_align_record）。"""
        sid = res.get("bind")
        if not sid or sid == ses.transcript_id:
            return
        old = ses.transcript_id
        ses.transcript_id = sid
        if old and old != sid:
            ses.tindex, ses.aligned = -1, sid      # 新的一段（/clear）：里面的轮次都是之后发生的
            ses.last_index, ses.last_key = -1, ""
            self._watch_records()
            self.pause_queue(ses.id, "终端切换了对话，请核对后继续发送")
            for n in self.store.session_chain(ses.id)[1:]:
                if n.meta.get("live") and n.status == PENDING:   # 旧的一段里没等到结束的那一轮
                    self._lost_turn(n, "（终端里换了一段对话，没有等到回答）")
            self.notice.emit(f"{ses.provider_label} 换了一段对话，之后的轮次接在这条链后面")
        elif ses.created_by_app and not self.chain_keys(ses.id):
            ses.tindex, ses.aligned = -1, sid      # 本程序新建、还没有轮次
        else:
            ses.aligned = ""                       # 已有的链：下一次同步时对齐

    # ------------------------------------------------------------ 链上的节点 ↔ 记录里的轮次
    @staticmethod
    def _node_matches(n: Node, prompt: str) -> bool:
        """链上的这个节点是不是记录里提问为 prompt 的那一轮。
        画布发出的节点按实际发送的完整文字（含附图路径）认；旧节点只有用户写的文字或识别键，按开头认；
        带附图的还可以按图片文件名认（Windows 回执：记录里的第 26 轮有同一个附件文件名）。"""
        sent = n.meta.get("sent")
        if sent and transcripts.prompt_matches(sent, prompt):
            return True
        if sent and ("sent_prompt" in n.meta or len(sent) != 600):
            return False  # Old releases kept only the first 600 characters.
        files = [os.path.basename(f) for f in n.meta.get("files") or () if f]
        if files:
            return (all(f in prompt for f in files) and
                    transcripts.compact(prompt).startswith(transcripts.compact(n.prompt)))
        if n.prompt:
            return transcripts.prompt_matches(n.prompt, prompt)
        return transcripts.prompt_matches(n.meta.get("key", ""), prompt, truncated=True)

    def _same_turn(self, node: Node, row: tuple) -> bool:
        """记录截断后相同序号可能再次出现，连提问也可能相同。started 来自原记录。"""
        started = node.meta.get("started")
        if started and len(row) > 4 and row[4] and started != row[4]:
            return False
        return self._node_matches(node, row[1])

    def _set_answer(self, n: Node, row: tuple, i: int, tid: str) -> bool:
        """把记录里这一轮的最终回答写到节点上（一样就不动）。返回是否改了。"""
        n.meta.update({"tindex": i, "tid": tid})
        if len(row) > 4 and row[4]:
            n.meta["started"] = row[4]
        n.meta.pop("unplaced", None)
        if not row[3]:
            return False
        changed = False
        if len(row) > 6 and row[6] and not n.meta.get("interrupted"):
            n.meta["interrupted"] = True
            changed = True
        prog = row[5] if len(row) > 5 else None
        was_live = n.status == PENDING and n.meta.pop("live", False)
        if was_live:
            self.finish_live(n, prog)
        elif prog and prog.get("done") and (prog.get("n") or prog.get("steers")):
            previous = n.meta.get("process") or {}
            if any(previous.get(k) != v for k, v in prog.items()):
                n.meta["process"] = {**previous, **prog}
                changed = True
        ans = row[2] or ("（没有文字回答）" if was_live else "")
        if not ans or (n.answer == ans and n.status in (DONE, ERROR)):
            if changed:
                self.node_changed.emit(n.id)
            return changed
        if n.answer and n.meta.get("source") != "record":
            n.meta.setdefault("screen_answer", n.answer)          # 原来从屏幕上读的文字留着
        n.answer = ans
        n.status = ERROR if ERROR_ANSWER.match(ans) else DONE
        n.meta.update({"source": "record", "delivered": True, "key": row[0]})
        for k in ("stopped", "error", "waiting"):
            n.meta.pop(k, None)
        self.node_changed.emit(n.id)
        return True

    def _align_record(self, ses: AgentSession, rec: list) -> tuple:
        """链上的节点和记录逐轮对齐（每段记录做一次）。从链尾往前按提问找记录里的那一轮：
        - 记下 tindex（之后补历史、接新轮次都按序号，不再按文字猜；同一句话问两次也分得开）；
        - 回答和记录不一样的（旧版从屏幕上读的：读不全、读成中间的解说、停止等待后没收回）换成记录里的最终回答；
        - 两个对上的节点之间，记录里还有画布上没有的轮次（终端里问的、旧版漏接的）：按顺序插进去。
        返回 (改了回答的节点数, 插入的轮数, 是否对上了任何节点)。"""
        tid = ses.transcript_id
        chain = self.store.session_chain(ses.id)
        # 旧存档里正在进行的一问也要重新定位。否则它会永远停在等待中，
        # 而同一问已完成的记录会在队尾再生成一个节点。
        nodes = [n for n in chain[1:] if n.meta.get("tid") in (None, "", tid)
                 and (n.status in (DONE, ERROR) or (n.status == PENDING and n.meta.get("live")))]
        j, hits = len(rec) - 1, []
        for n in reversed(nodes):
            if j < 0:
                break
            ti = n.meta.get("tindex")
            if (isinstance(ti, int) and 0 <= ti <= j and (n.meta.get("tid") == tid or n.status == PENDING)
                    and self._same_turn(n, rec[ti])):
                hit = ti
            elif n.status == PENDING and n.meta.get("started"):
                hit = next((i for i in range(j, -1, -1) if len(rec[i]) > 4
                            and rec[i][4] == n.meta["started"] and self._node_matches(n, rec[i][1])), -1)
            else:
                hit = next((i for i in range(j, -1, -1) if self._same_turn(n, rec[i])), -1)
            if hit >= 0:
                hits.append((n, hit))
                j = hit - 1
        hits.reverse()
        fixed = sum(1 for n, i in hits if self._set_answer(n, rec[i], i, tid))
        inserted = 0
        pos = {n.id: k for k, n in enumerate(chain)}
        matched = {n.id for n, _ in hits}
        for (a, ia), (b, ib) in zip(hits, hits[1:]):
            between = chain[pos[a.id] + 1:pos[b.id]]
            if any(n.status in (DONE, ERROR) and n.id not in matched for n in between):
                continue                 # 中间有对不上的节点：可能就是其中一轮，不插，免得重复
            gap = [k for k in range(ia + 1, ib) if rec[k][3] and not ses.skip_record(k, rec[k][0])]
            inserted += self._insert_turns(ses, rec, gap, after=a.id)
        done = [i for n, i in hits if rec[i][3] and not n.meta.get("stopped")]
        if done:
            ses.tindex = max(ses.tindex, done[-1])
        if fixed or inserted:
            self.store.changed("node", None)
        return fixed, inserted, bool(hits)

    def _sent_draft_turn(self, d: Node, rec: list, lo: int) -> int:
        """链尾的草稿发送过（submit 记下了 sent_at），记录里 lo 之后、发送时刻之后有它那一问：返回序号，没有返回 -1。
        画布认为没送达（Windows 回执：粘贴没认出来，之后回车却生效了）时，回答照样收回到这个草稿上。"""
        if d is None or d.status != DRAFT or not d.meta.get("sent_at"):
            return -1
        if "sent_prompt" in d.meta and d.meta["sent_prompt"] != d.prompt:
            return -1  # The user has begun a different draft on this node.
        t0 = float(d.meta["sent_at"]) - 5
        for i in range(max(0, lo), len(rec)):
            ts = rec[i][4] if len(rec[i]) > 4 else 0
            if ts and ts < t0:
                continue
            if self._node_matches(d, rec[i][1]):
                return i
        return -1

    def _adopt(self, d: Node, row: tuple, i: int, tid: str, replace: Node = None):
        """草稿就是记录里的第 i 轮：把它变成那一轮（文字和附图都留着）。replace：之前替它接上的终端节点，由草稿顶替。"""
        if replace is not None and replace.id in self.store.nodes:
            d.parent = replace.parent
            d.x, d.y = replace.x, replace.y
            for c in self.store.children(replace.id):
                if c.id != d.id:
                    c.parent = d.id
            self.store.nodes.pop(replace.id, None)
        self._set_answer(d, row, i, tid)
        if not row[2]:
            d.answer = "（没有文字回答）"
        d.status = ERROR if ERROR_ANSWER.match(d.answer) else DONE
        d.meta["delivered"] = True
        for k in ("error", "queue", "from_queue"):
            d.meta.pop(k, None)
        self.node_changed.emit(d.id)

    def _insert_turns(self, ses: AgentSession, rows, indices, *, after=None, from_screen=False) -> int:
        """一次插入连续补回的已完成轮次，避免每一轮都拆下草稿、重查链尾再接回队列。"""
        if not indices:
            return 0
        after = after or self.store.settled_tail(ses.id).id
        empty = "（没有认出回答，请到终端里查看）" if from_screen else "（没有文字回答）"
        entries = [(rows[i][1], rows[i][2] or empty) for i in indices]
        nodes = self.store.insert_after(ses.id, after, entries)
        for n, i in zip(nodes, indices):
            row = rows[i]
            n.meta["key"] = row[0]
            if from_screen:
                n.meta.update(index=i, unplaced=True)
            else:
                n.meta.update(tid=ses.transcript_id, tindex=i, source="record")
                self._set_answer(n, row, i, ses.transcript_id)
                if ERROR_ANSWER.match(n.answer):
                    n.status = ERROR
            self.node_changed.emit(n.id)
        return len(nodes)

    # ------------------------------------------------------------ 接入 / 新建（同步调用，供对话框使用）
    def probe(self, session: str, socket: str = "") -> list:
        """列出会话里的窗格及核对结果：[(PaneInfo, kind, 依据)]。"""
        mux = self.default_mux(socket)
        if not mux.available:
            raise SessionError("没有找到 tmux / psmux，可以在「设置 → Agent」里指定路径。", "nomux")
        if not mux.has_session(session):
            raise SessionError(f"没有叫「{session}」的会话", "missing")
        return [(p,) + pane_agent(p) for p in mux.list_panes(session)]

    def list_sessions(self, socket: str = "") -> list:
        """[(会话名, 在跑的 Agent 种类或空串)]，给"接入"对话框的下拉列表用（工作线程里调用）。"""
        mux = self.default_mux(socket)
        if not mux.available:
            raise SessionError("没有找到 tmux / psmux，可以在「设置 → Agent」里指定路径。", "nomux")
        out = []
        table = None
        for name in mux.list_sessions():
            try:
                panes = mux.list_panes(name)
            except MuxError:
                continue
            table = table if table is not None else _proc_table()
            kinds = [pane_agent(p, table)[0] for p in panes]
            out.append((name, next((k for k in kinds if k), "")))
        return out

    # 接入 / 新建都分两步：prepare_* 只做阻塞的探测（可以放在工作线程里），commit 在界面线程里写入画布。
    def attach(self, session: str, pane_target: str = "", socket: str = "", x=None, y=None) -> Node:
        return self.commit(self.prepare_attach(session, pane_target, socket), x, y)

    def create(self, provider: str, workdir: str, name: str = "", socket: str = "", x=None, y=None,
               command: list = None, wait: float = 8.0) -> Node:
        return self.commit(self.prepare_create(provider, workdir, name, socket, command, wait), x, y)

    def commit(self, ses: AgentSession, x=None, y=None) -> Node:
        dup = next((s for s in self.store.sessions.values() if same_agent(s, ses)), None)
        if dup is not None and dup.root in self.store.nodes:
            # 同一个窗格已经在画布上：不建第二条链（两条链往同一个 Agent 里输入就等于分叉了）
            self.check(dup.id)
            return self.store.nodes[dup.root]
        head = self.store.add_session(ses, x, y)
        self.changed.emit(ses.id)
        if ses.created_by_app:
            QTimer.singleShot(1500, lambda: self.check(ses.id))
        else:                        # 接入：马上核对一次，选了"从第几轮开始"的已有轮次随之接到链上
            QTimer.singleShot(0, lambda: self.check(ses.id))
        return head

    def run_async(self, prepare, done, fail):
        """prepare 在工作线程里跑；成功后在界面线程里 commit，并把会话头交给 done。"""
        def ok(ses):
            try:
                done(self.commit(ses))
            except Exception as e:      # noqa
                fail(str(e))
        return run_task(tagged(lambda *_: prepare()), ok, lambda msg: fail(split_msg(msg)[1]))

    def history(self, session: str, pane_target: str = "", socket: str = "") -> dict:
        """接入前预览可以导入的历史（工作线程里调用）：read_history 的结果，另加 existing = 这个窗格已经在画布上。
        已经在画布上时，列出的是那条链最早一轮之前的轮次。"""
        p, kind = self._pick_pane(session, pane_target, socket)
        mux = self.default_mux(socket)
        probe = AgentSession("probe", mux.backend, session, kind, p.window, p.pane, p.pane_id, p.path, socket)
        bind_identity(probe, p)
        dup = next((s for s in list(self.store.sessions.values()) if same_agent(s, probe)), None)
        if dup is not None:
            res = read_history(mux, p, kind, self.chain_keys(dup.id), dup.last_key, self.vals(dup),
                               self.first_tindex(dup.id))
        else:
            res = read_history(mux, p, kind, [], None)
        res["existing"] = dup is not None
        return res

    def chain_keys(self, sid: str) -> list:
        """链上已有轮次（不含会话头、草稿）的识别键，按链的顺序。"""
        out = []
        for n in self.store.session_chain(sid)[1:]:
            if n.status == DRAFT:
                continue
            out.append(n.meta.get("key") or scr.echo_key(n.prompt))
        return out

    def first_tindex(self, sid: str):
        """链上最早一轮在 Agent 记录里的序号；没有轮次时 = 已跟踪到的位置之后；不知道返回 None。"""
        ses = self.store.sessions.get(sid)
        nodes = [n for n in self.store.session_chain(sid)[1:] if n.status != DRAFT]
        if not nodes:
            return (ses.tindex + 1) if ses is not None and ses.transcript_id else None
        ti = nodes[0].meta.get("tindex")
        if ses is not None and nodes[0].meta.get("tid") not in (None, ses.transcript_id):
            return None                  # 最早一轮属于之前的另一段记录（/clear 之前）
        return ti if isinstance(ti, int) else None

    def import_history(self, sid: str, start: int, done=None, fail=None, preview=None):
        """把记录里第 start 轮起、链上最早一轮之前的轮次插到会话头后面（链上已有的轮次保持不动）。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            return None
        mux, vals = self.mux_for(ses), self.vals(ses)
        keys, last, first = self.chain_keys(sid), ses.last_key, self.first_tindex(sid)

        def work(*_):
            res = read_history(mux, None, vals["provider"], keys, last, vals, first)
            if preview is not None and (res["path"] != preview["path"] or res["rows"] != preview["rows"]):
                raise SessionError("预览的内容已经变化，请重新选择历史轮次。", "changed")
            return res

        def ok(res):
            s = self.store.sessions.get(sid)
            if s is None:
                return
            current = self.chain_keys(sid)
            # 记录序号固定了导入区间，链尾追加新轮次不影响链头。屏幕模式仍须整链一致。
            anchored = first is not None and res["source"] == "transcript" and bool(s.transcript_id)
            if (s.transcript_id != vals["transcript_id"] or self.first_tindex(sid) != first
                    or (current[:len(keys)] if anchored else current) != keys):
                msg = "导入期间链上有了变化，没有导入。请再选一次。"
                self.notice.emit(msg)
                if fail:
                    fail(msg)
                return
            rows = res["rows"][max(0, start):]
            nodes = self.store.insert_history(sid, rows)
            if res["source"] == "transcript" and res["path"] and s.transcript_id:
                for i, n in enumerate(nodes, max(0, start)):
                    n.meta.update({"tindex": i, "tid": s.transcript_id, "source": "record"})
                    if res["times"][i]:
                        n.created = res["times"][i]
                        n.meta["started"] = n.created
            for n in nodes:
                self.node_changed.emit(n.id)
            self.notice.emit(f"已导入 {len(nodes)} 轮历史" if nodes else "没有更早的历史")
            self.changed.emit(sid)
            if done:
                done(nodes)

        def bad(msg):
            text = split_msg(msg)[1]
            self.notice.emit(text)
            if fail:
                fail(text)
        return run_task(tagged(work), ok, bad)

    def history_for(self, sid: str, done, fail):
        """画布上已有的链：列出可以导入的更早轮次（异步）。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            return None
        mux, vals = self.mux_for(ses), self.vals(ses)
        keys, last, first = self.chain_keys(sid), ses.last_key, self.first_tindex(sid)

        def work(*_):
            return read_history(mux, None, vals["provider"], keys, last, vals, first)
        return run_task(tagged(work), done, lambda msg: fail(split_msg(msg)[1]))

    # ------------------------------------------------------------ 以彩色重新启动（同一段对话）
    def restart_colored(self, sid: str, done=None, fail=None):
        """窗格里的 Agent 是带着 NO_COLOR 启动的，进程的环境改不了：结束它，在同一个窗格里用清理过的环境
        恢复**同一段对话**（claude --resume <id> / codex resume <id>）。只在用户确认后调用；Agent 必须空闲。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            return None
        mux, vals = self.mux_for(ses), self.vals(ses)

        def work(*_):
            return restart_agent(mux, vals)

        def ok(r):
            s = self.store.sessions.get(sid)
            if s is None:
                return
            s.pane_pid, s.agent_pid, s.agent_started = r["pane_pid"], r["agent_pid"], r["agent_started"]
            s.newline = ""
            if r.get("transcript_id") and r["transcript_id"] != s.transcript_id:
                s.transcript_id = r["transcript_id"]
                s.tindex = -1 if not self.chain_keys(sid) else s.tindex
                s.aligned = "" if self.chain_keys(sid) else s.transcript_id     # 恢复出来的记录里有旧轮次：重新对齐
            # 恢复后屏幕上重画的旧轮次不当成新轮次导入：从现在开始跟踪
            s.last_key, s.last_index = r["last_key"], r["last_index"]
            s.state, s.state_detail, s.checked = r["state"], r["detail"], time.time()
            self.store.changed("node", None)
            self.changed.emit(sid)
            self.notice.emit(r["note"] or f"已重新启动 {s.provider_label}")
            if done:
                done(r)

        def bad(msg):
            text = split_msg(msg)[1]
            self.notice.emit(text)
            if fail:
                fail(text)
        return run_task(tagged(work), ok, bad)

    def _pick_pane(self, session: str, pane_target: str = "", socket: str = "") -> tuple:
        found = self.probe(session, socket)
        agents = [(p, k, why) for p, k, why in found if k]
        if pane_target:
            hits = [t for t in found if f"{t[0].window}.{t[0].pane}" == pane_target]
            if len(hits) != 1:
                raise SessionError(f"会话「{session}」里没有窗格 {pane_target}", "changed")
            if not hits[0][1]:
                raise SessionError(f"窗格 {pane_target} 里没有运行 Claude / Codex：{hits[0][2]}", "unverified")
            p, kind, _ = hits[0]
        elif len(agents) == 1:
            p, kind, _ = agents[0]
        elif not agents:
            raise SessionError(f"会话「{session}」里没有正在运行的 Claude / Codex"
                               + (f"：{found[0][2]}" if len(found) == 1 else ""), "unverified")
        else:
            raise SessionError(f"会话「{session}」里有 {len(agents)} 个窗格在运行 Agent，请选择一个", "ambiguous")
        return p, kind

    def prepare_attach(self, session: str, pane_target: str = "", socket: str = "") -> AgentSession:
        """接入已有会话。多窗格时必须指定 pane_target（窗口.窗格），除非只有一个窗格在跑 Agent。
        已有的轮次不在这里导入：接入后由 import_history 按用户选的起点插到会话头后面。"""
        p, kind = self._pick_pane(session, pane_target, socket)
        mux = self.default_mux(socket)
        ses = AgentSession("as_" + uuid.uuid4().hex[:10], mux.backend, session, kind, p.window, p.pane, p.pane_id,
                           p.path, socket)
        bind_identity(ses, p)
        s = screen_of(mux, p, kind)
        last = last_complete(s.turns)
        ses.attached_turns = last + 1
        if last >= 0:                 # 还没结束的那一轮不算"已有"：它结束后照常接到链上
            ses.last_key, ses.last_index = s.turns[last].key, last
        # 绑定这个进程自己的记录。接入前已经结束的轮次算"已有"（不自动导入，可以选起点补进来）
        vals = self.vals(ses)
        b = bind_record(mux, p, kind, s, vals)
        if b.get("bind"):
            ses.transcript_id = b["bind"]
            rec = record_of(vals, kind)
            if kind == "claude" and _unknown_directory(p.path):
                current, actual = _claude_pid_info({"pid": ses.agent_pid, "started": ses.agent_started})
                if current == ses.transcript_id and actual:
                    ses.workdir = actual
            done = [i for i, t in enumerate(rec.turns) if t.complete] if rec is not None else []
            ses.tindex = done[-1] if done else -1
            ses.attached_turns = len(done)
            ses.aligned = ses.transcript_id          # 链上还没有轮次：没有要对齐的
        ses.state, ses.state_detail, ses.checked = s.state, s.detail, time.time()
        return ses

    def prepare_create(self, provider: str, workdir: str, name: str = "", socket: str = "",
                       command: list = None, wait: float = 8.0) -> AgentSession:
        """新建会话并在里面启动交互式 Claude / Codex（不加任何跳过权限的参数）。"""
        from .agents import REGISTRY, candidate_paths
        if provider not in ("claude", "codex"):
            raise SessionError("请选择 Claude 或 Codex", "unknown")
        mux = self.default_mux(socket)
        if not mux.available:
            raise SessionError("没有找到 tmux / psmux，可以在「设置 → Agent」里指定路径。", "nomux")
        if command is None:
            info = REGISTRY.infos.get(provider)
            path = info.path if info is not None and info.path else ""
            if not path:
                path = next((c for c in candidate_paths(provider) if os.path.isfile(c)), "")
            if not path:
                raise SessionError(f"没有找到 {provider} 命令", "unverified")
            command = [path]
            if provider == "claude":
                # 事先定好会话 id：记录文件从第一问起就是这一份，不用再猜
                command += ["--session-id", str(uuid.uuid4())]
        name = name or f"sdd-{provider}-{uuid.uuid4().hex[:4]}"
        try:
            p = mux.new_session(name, workdir, command)
        except MuxError as e:
            raise SessionError(str(e), "unknown")
        # 等 Agent 进程起来（不等它的界面：信任提示之类留给用户在终端里处理）
        deadline = time.time() + wait
        kind = ""
        while time.time() < deadline:
            try:
                p = mux.verify_target(name, p.window, p.pane, p.pane_id)
            except MuxError:
                break
            ident = agent_identity(p)
            kind = ident["kind"]
            if kind:
                break
            time.sleep(0.15)
        if kind != provider:
            raise SessionError(f"新会话「{name}」已建立，但没有认出 {provider}，请到终端里看一下。", "unverified")
        ses = AgentSession("as_" + uuid.uuid4().hex[:10], mux.backend, name, provider, p.window, p.pane, p.pane_id,
                           workdir, socket, created_by_app=True)
        bind_identity(ses, p, ident)
        # Windows 直接启动的原生 Agent，启动参数已知。壳脚本和子进程仍按真实命令行识别。
        if (sys.platform == "win32" and ses.agent_pid == p.pid
                and os.path.basename(command[0]).lower() in (provider, provider + ".exe")):
            _remember_cmdline(ses.agent_pid, ses.agent_started, subprocess.list2cmdline(command))
        if provider == "claude" and command is not None and "--session-id" in command:
            ses.transcript_id = ses.aligned = command[command.index("--session-id") + 1]
        ses.state, ses.state_detail, ses.checked = "checking", "", time.time()
        return ses

    # ------------------------------------------------------------ 终端直接输入
    def _watch_records(self):
        """只跟踪完整核对时认过的文件。隐藏画布时释放监听，文件被替换或系统不支持时由定时核对接手。"""
        for sid, observed in list(self._observed_records.items()):
            ses = self.store.sessions.get(sid)
            if ses is None or ses.transcript_id != observed.tid:
                self._observed_records.pop(sid)
        active = self._observed_records if self.active and not self._closed else {}
        for sid in self._record_reads.keys() - active.keys():
            self._record_reads.pop(sid).cancel()
        paths = {obs.path for obs in active.values()}
        watching = set(self._record_files.files())
        self._written_paths.intersection_update(paths)
        # 首次挂上监听前，文件可能在后台核对结束后又追加了一行。
        if watching - paths:
            self._record_files.removePaths(list(watching - paths))
        if paths - watching:
            self._written_paths.update(paths - watching)
            self._record_files.addPaths(list(paths - watching))
        if sys.platform == "win32":
            # 用一次替换发布快照，后台遍历时不原地修改。增删会话共用同一个任务。
            self._size_paths = {obs.path: obs.read_stamp or obs.stamp for sid, obs in active.items()
                                if self.store.sessions[sid].provider == "codex"}
            if self._size_paths and self._size_task is None:
                stop = self._size_stop = threading.Event()
                self._size_task = run_task(lambda progress: _follow_sizes(lambda: self._size_paths, stop, progress),
                                           on_delta=self._record_written)
            elif not self._size_paths and self._size_task is not None:
                self._size_task.cancel()
                self._size_stop.set()
                self._size_task = self._size_stop = None
        if not self._written_paths:
            self._read_timer.stop()
        elif not self._read_timer.isActive():
            self._read_timer.start()

    def _observe(self, ses, observation):
        if observation and observation[0] == ses.transcript_id:
            self._observed_records[ses.id] = _Observation(*observation)
        else:
            self._observed_records.pop(ses.id, None)
        self._watch_records()

    def _record_written(self, path):
        if self.active and not self._closed:
            self._written_paths.add(path)
            if not self._read_timer.isActive():
                self._read_timer.start()

    def _read_written(self):
        paths, self._written_paths = self._written_paths, set()
        for sid, observed in self._observed_records.items():
            path = observed.path
            if path not in paths or sid in self._turns:
                continue
            if sid in self._checks or sid in self._record_reads:
                # 任务完成时再读一遍，不能丢掉读取过程中到达的最后一次通知。
                self._written_paths.add(path)
            else:
                self._read_append(sid, observed)

    def _read_append(self, sid, observed):
        """合并短时间内的多次写入。只更新画布，不改变窗格状态、核对时间或触发队列。"""
        ses = self.store.sessions[sid]
        tid, path = observed.tid, observed.path
        old = observed.read_stamp or observed.stamp
        kind = ses.provider

        def read(_):
            stamp = _record_stamp(path)
            if stamp is None or stamp == old or stamp[2] != old[2] or stamp[1] < old[1]:
                return None
            rec = transcripts.load(kind, path)
            if rec is not None and rec.session_id.lower() == tid.lower():
                after = _record_stamp(path)
                if after and after[2] == old[2] and after[1] >= stamp[1]:
                    return stamp, record_rows(rec)

        def done(result):
            self._record_reads.pop(sid, None)
            if path in self._written_paths or sid in self._checks:
                self._record_written(path)
            if (result is not None and self._observed_records.get(sid) is observed
                    and self.store.sessions.get(sid) is ses and ses.transcript_id == tid
                    and sid not in self._turns and sid not in self._checks):
                observed.read_stamp, rows = result
                if self._reconcile(ses, [], ses.state, rows):
                    self.changed.emit(sid)

        self._record_reads[sid] = run_task(read, done, lambda _: done(None), pool=QThreadPool.globalInstance())

    # ------------------------------------------------------------ 核对（异步）
    def check(self, sid: str, then=None):
        ses = self.store.sessions.get(sid)
        if self._closed or ses is None or sid in self._checks:
            return
        if sid in self._turns:       # 正在等一轮：等它结束时会自己核对
            return
        mux, vals = self.mux_for(ses), self.vals(ses)

        def state_of(s):
            # checked 只供更新器判断新鲜度。空闲核对时，时间变化无需触发重排和保存。
            return s.state, s.state_detail, s.transcript_id, s.aligned, s.tindex, s.last_index, s.last_key

        def done(res):
            self._checks.pop(sid, None)
            s = self.store.sessions.get(sid)
            if s is None:
                return
            before = state_of(s)
            s.state, s.state_detail, s.checked = res["state"], res["detail"], time.time()
            self._apply_bind(s, res)
            self._observe(s, res.get("record_observed"))
            updated = self._reconcile(s, res["turns"], res["state"], res.get("rec"))
            if updated or before != state_of(s):
                self.changed.emit(sid)
            self._dispatch(s, res["state"])
            if then:
                then(s)

        def fail(msg):
            self._checks.pop(sid, None)
            s = self.store.sessions.get(sid)
            if s is None:
                return
            st, text = split_msg(msg)
            if self._observed_records.pop(sid, None):
                self._watch_records()
            changed = (s.state, s.state_detail) != (st, text)
            s.state, s.state_detail, s.checked = st, text, time.time()
            if changed:
                self.changed.emit(sid)
            if then:
                then(s)

        ses.state, ses.state_detail = ("checking", "正在核对…") if ses.state == "unknown" else (ses.state,
                                                                                              ses.state_detail)
        self._checks[sid] = run_task(tagged(lambda *_: check_session(mux, vals)), done, fail)

    def check_all(self):
        for sid in list(self.store.sessions):
            self.check(sid)

    def _poll_busy(self):
        """定时核对。空闲的会话也要看：用户随时可能直接在终端里提问（旧版只看"忙"的会话，
        终端里发起的一轮在空闲画布上一直不出现）。忙的每 3 秒、空闲的每 6 秒、找不到的每 30 秒。"""
        queued = self._queued_in_background() if not self.active else set()
        if self._closed or (not self.active and not queued):
            self._timer.stop()
            return
        self._tick = getattr(self, "_tick", 0) + 1
        for sid, s in list(self.store.sessions.items()):
            if sid in self._turns or (not self.active and sid not in queued):
                continue
            observed = self._observed_records.get(sid)
            if s.state == "idle" and observed and observed.tid == s.transcript_id and not self.store.queue_of(sid):
                if time.monotonic() - observed.checked < 30 and _record_stamp(observed.path) == observed.stamp:
                    continue
                self.check(sid)
                continue
            if s.state in ("busy", "approval", "checking", "draft"):
                self.check(sid)
            elif s.state in ("missing", "dead", "nomux"):
                if self._tick % 10 == 0:
                    self.check(sid)
            elif self._tick % 2 == 0:
                self.check(sid)

    # ------------------------------------------------------------ 终端里进行的轮次 → 接到链尾
    def _reconcile(self, ses: AgentSession, turns: list, state: str, rec: list = None):
        """把画布还没有表示的、已经结束的轮次接到链尾（origin="terminal"）。
        rec：绑定的 Agent 记录的轮次（record_rows）。有就以它为准（完整、不受屏幕重画和滚动影响），否则用屏幕。"""
        if ses.id in self._turns:
            return 0
        chain = self.store.session_chain(ses.id)
        tail = chain[-1] if chain else None
        settled = self.store.settled_tail(ses.id)
        if tail is None or settled is None or (settled.status == PENDING and not settled.meta.get("live")):
            return 0
        if rec is not None and ses.transcript_id:
            return self._reconcile_record(ses, chain, rec, state)
        recovered = 0
        stopped = [n for n in chain if n.meta.get("stopped")]
        for n in stopped:            # 停止等待过的那一轮：它自己的回答结束后收回到它自己身上
            idx = _locate(turns, n.meta.get("key", ""), ses.last_index + 1)
            if idx < 0 or idx <= ses.last_index:
                continue             # 还没出现在记录里（或者只找到更早的同一句话）
            if not turns[idx][3]:
                return 0             # 还没结束：后面的轮次也先不接
            n.status, n.answer = DONE, turns[idx][2] or "（没有认出回答，请到终端里查看）"
            n.meta.pop("stopped", None)
            n.meta["index"] = idx
            ses.last_key, ses.last_index = turns[idx][0], idx
            recovered += 1
            self.node_changed.emit(n.id)
        start = 0
        if ses.last_key or ses.last_index >= 0:
            idx = _locate(turns, ses.last_key, ses.last_index)
            if idx < 0:
                # 记录对不上（/clear、滚屏历史被截断……）：不猜，只从现在开始跟踪
                if turns:
                    ses.last_key, ses.last_index = turns[-1][0], len(turns) - 1
                ses.state_detail = "终端记录与画布对不上，从现在开始跟踪"
                return 0
            start = idx + 1
        missing = []
        for i in range(start, len(turns)):
            key, prompt, final, complete = turns[i]
            if not complete:
                break
            if not (key and key in ses.skip_keys):
                missing.append(i)
            ses.last_key, ses.last_index = key, i
        added = self._insert_turns(ses, turns, missing, from_screen=True)
        if added:
            self.notice.emit(f"已同步终端里的 {added} 轮对话")
        if added or recovered:
            self.store.changed("node", None)
        return added + recovered

    def _follow_rewritten_tail(self, ses, chain, rec):
        """同一记录回退后又出现了时间更新的轮次。保留旧回答，从新分支第一问重新跟随。"""
        cursor = ses.tindex
        if cursor < 0 or not rec:
            return
        for node in reversed(chain):
            meta = node.meta
            if meta.get("tid") != ses.transcript_id or meta.get("tindex") != cursor:
                continue
            started = meta.get("started")
            if not started:
                return
            last = min(cursor, len(rec) - 1)
            if len(rec[last]) <= 4 or not rec[last][4] or rec[last][4] <= started:
                return  # 仅仅读到重写中的半截文件，不能倒退游标
            first = last
            while first and len(rec[first - 1]) > 4 and rec[first - 1][4] and rec[first - 1][4] > started:
                first -= 1
            ses.tindex = first - 1
            ses.last_key = rec[first - 1][0] if first else ""
            skipped = ses.skipped_turns.get(ses.transcript_id)
            if skipped:
                ses.skipped_turns[ses.transcript_id] = [i for i in skipped if i < first]
            self.pause_queue(ses.id, "终端记录已变更，请核对后继续发送")
            return

    def _reconcile_record(self, ses: AgentSession, chain: list, rec: list, state: str = "") -> int:
        tid = ses.transcript_id
        changed = 0
        if ses.aligned != tid:
            fixed, inserted, any_hit = self._align_record(ses, rec)
            if not any_hit and ses.tindex < 0:
                # 链上一个节点都对不上（例如旧版接入、链上只有草稿）：不把记录里已有的轮次全倒进来，从现在开始跟
                pos = transcripts.position_key([r[0] for r in rec], ses.last_key) if ses.last_key else -1
                # 绑定可能晚于接入。只跳过接入前已存在的历史，保留两次轮询之间已答完的提问。
                first_new = next((i for i, r in enumerate(rec) if len(r) > 4 and r[4] and r[4] >= ses.created), len(rec))
                done = [i for i, r in enumerate(rec[:first_new]) if r[3]]
                ses.tindex = pos if 0 <= pos < first_new else (done[-1] if done else -1)
            ses.aligned = tid
            if fixed:
                self.notice.emit(f"已补全 {fixed} 个节点的回答")
            if inserted:
                self.notice.emit(f"已补上漏掉的 {inserted} 轮终端对话")
            changed += fixed + inserted
            chain = self.store.session_chain(ses.id)
        self._follow_rewritten_tail(ses, chain, rec)
        # 同一轮可能分批写入，尤其是 final_answer 后才写出的 task_complete。
        # 从上次游标往前核对，避免下一轮先到时漏掉修订。只修改已定位且提问相符的节点。
        for node in reversed(chain[1:]):
            i = node.meta.get("tindex")
            if node.meta.get("tid") != tid or not isinstance(i, int) or not 0 <= i <= ses.tindex:
                continue
            if i < ses.tindex - 2:
                break
            if (i < len(rec) and node.status in (DONE, ERROR) and not node.meta.get("stopped")
                    and self._same_turn(node, rec[i])):
                changed += self._set_answer(node, rec[i], i, tid)
        # 期间按屏幕接上的轮次（当时记录还读不到）：放到记录里它的位置，免得再接一次
        for n in [n for n in chain[1:] if n.meta.get("unplaced")]:
            hit = next((i for i in range(ses.tindex + 1, len(rec)) if self._node_matches(n, rec[i][1])), -1)
            if hit >= 0 and rec[hit][3]:
                changed += self._set_answer(n, rec[hit], hit, tid)
                ses.tindex = hit
        # 停止等待过（或等待出错）但已经送达的那一轮：它自己的回答结束后收回到它自己身上
        for n in [n for n in chain if n.meta.get("stopped")]:
            if n.meta.get("tid") not in (None, "", tid):
                continue
            ti = n.meta.get("tindex")
            if not isinstance(ti, int):
                ti = next((i for i in range(ses.tindex + 1, len(rec)) if self._same_turn(n, rec[i])), None)
            if ti is None or ti >= len(rec) or ti <= ses.tindex:
                continue
            if not self._same_turn(n, rec[ti]):
                self._lost_turn(n, "（终端记录已变更，未找到原提问）")
                changed += 1
                continue
            if not rec[ti][3]:
                return changed           # 还没结束：后面的轮次也先不接
            self._set_answer(n, rec[ti], ti, tid)
            n.meta.pop("stopped", None)
            if not rec[ti][2]:
                n.status, n.answer = DONE, "（没有文字回答）"
            ses.tindex, ses.last_key = ti, rec[ti][0]
            changed += 1
            self.node_changed.emit(n.id)
        block = self.store.pending_block(ses.id)
        draft = block[0] if block else None      # 链尾没发出的那一段里的第一条
        if draft is not None and draft.meta.get("sent_at"):
            # 草稿其实已经送达，而且之前已经被当成"终端里的一轮"接上了：由草稿顶替那个节点
            i = self._sent_draft_turn(draft, rec, 0)
            if 0 <= i <= ses.tindex and rec[i][3] and len(rec[i]) > 4 and rec[i][4]:
                dup = next((n for n in chain[1:-1] if n.meta.get("tindex") == i and n.meta.get("tid") == tid), None)
                if dup is not None and dup.origin == "terminal":
                    self._adopt(draft, rec[i], i, tid, replace=dup)
                    self.notice.emit("这个草稿其实已发出，已和终端里的那一轮合并")
                    changed += 1
                    draft = None
        live_by_turn = {n.meta.get("tindex"): n for n in chain[1:] if n.meta.get("live")
                        and n.status == PENDING and n.meta.get("tid") == tid}
        start = max(0, ses.tindex + 1)
        draft_index = self._sent_draft_turn(draft, rec, start)
        added, missing = 0, []
        for i in range(start, len(rec)):
            key, prompt, final, complete = rec[i][:4]
            live = live_by_turn.get(i)
            if live is not None and not self._same_turn(live, rec[i]):
                self._lost_turn(live, "（终端记录已变更，未找到原提问）")
                changed += 1
                live = None
            if missing and (live is not None or i == draft_index or not complete):
                added += self._insert_turns(ses, rec, missing)
                missing.clear()
            prog = rec[i][5] if len(rec[i]) > 5 else None
            if live is not None:
                # 终端里正在进行、已经先放到链上的那一轮：结束了就写上回答
                if not complete:
                    w = state if state in ("busy", "approval") else "busy"
                    if live.meta.get("waiting") != w:
                        live.meta["waiting"] = w
                        self.node_changed.emit(live.id)
                    if prog:
                        self.set_live(live.id, prog)
                    break
                self._set_answer(live, rec[i], i, tid)
                ses.tindex, ses.last_key = i, key
                changed += 1
                continue
            if not complete:
                # 终端里刚开始的一轮：提问马上出现在链上（Agent 运行中），不等它答完
                # （Windows 回执：任务开始后画布上一直没有提问节点，直到回复结束才出现）
                if ses.skip_record(i, key):
                    break
                if i == draft_index:
                    n, draft = draft, None                  # 画布以为没发出去的草稿：就是这一轮
                    n.meta.pop("error", None)
                else:
                    parent = self.store.settled_tail(ses.id)
                    n, = self.store.insert_after(ses.id, parent.id, [(prompt, "")])
                    n.meta = {"key": key}
                n.status = PENDING
                for k in ("queue", "from_queue"):
                    n.meta.pop(k, None)
                n.meta.update({"tindex": i, "tid": tid, "live": True, "delivered": True,
                               "waiting": state if state in ("busy", "approval") else "busy"})
                if len(rec[i]) > 4 and rec[i][4]:
                    n.meta.setdefault("started", rec[i][4])
                changed += 1
                self.node_changed.emit(n.id)
                if prog:
                    self.set_live(n.id, prog)
                break
            if i == draft_index:
                self._adopt(draft, rec[i], i, tid)           # 画布以为没发出去的草稿：回答收回到它身上
                self.notice.emit("这个草稿其实已发出，回答已收回")
                ses.tindex, ses.last_key = i, key
                draft = None
                changed += 1
                continue
            if not ses.skip_record(i, key):
                missing.append(i)
            ses.tindex, ses.last_key = i, key
        added += self._insert_turns(ses, rec, missing)
        if added:
            self.notice.emit(f"已同步终端里的 {added} 轮对话")
        if added or changed:
            self.store.changed("node", None)
        return added + changed

    # ------------------------------------------------------------ 发送一轮
    def busy(self, sid: str) -> bool:
        return sid in self._turns

    def prepare_text(self, node: Node) -> str:
        """提示 + 附图文件（Agent 用自己的工具打开图片；圈画已经合成在图里）。"""
        text = node.prompt.strip()
        files = []
        notes = []
        if node.attachments:
            d = os.path.join(self.store.data_dir, "agent_files", node.session_id)
            os.makedirs(d, exist_ok=True)
            k = 0
            for a in node.attachments:
                for im in attachment_images(self.store, a, int(getattr(self.settings, "max_video_frames", 8))):
                    if not im.png:
                        notes.append(im.label)
                        continue
                    k += 1
                    path = os.path.join(d, f"{node.id}-{k}.png")
                    with open(path, "wb") as f:
                        f.write(im.png)
                    files.append((path, (im.label or "").replace("\n", " ")))
        if notes:
            text = "\n".join(filter(None, (text, *notes)))
        if files:
            lines = [f"[附图 {i + 1}] {p}" + (f"  （{lab}）" if lab else "") for i, (p, lab) in enumerate(files)]
            text = (text or "请看附图。") + "\n\n" + "\n".join(lines) + \
                "\n（以上是图片文件，请打开查看；红色笔迹是我圈出的重点。）"
        node.meta["files"] = [p for p, _ in files]
        return text

    def submit(self, node: Node) -> bool:
        """用户在画布上显式提交这一轮。node 必须是会话链尾的草稿。"""
        ses = self.store.sessions.get(node.session_id)
        if ses is None:
            return False
        tail = self.store.session_tail(ses.id)
        block = self.store.pending_block(ses.id)
        first = block[0] if block else None
        if (tail is not node and first is not node) or node.status not in (DRAFT, ERROR):
            # 链尾，或者排队消息里的第一条（后面还排着别的）
            self._fail_node(node, "只能从链尾发送。")
            return False
        if self.busy(ses.id) or ses.id in self._steers:
            self._fail_node(node, "上一轮或插话还没结束，请稍后再发。", keep_draft=True)
            return False
        try:
            text = self.prepare_text(node)
        except OSError as e:
            self._fail_node(node, f"附图写入失败：{e}", keep_draft=True)
            return False
        node.status, node.answer = PENDING, ""
        node.meta.update({"key": scr.echo_key(text), "delivered": False, "sent_at": time.time(), "sent": text, "sent_prompt": node.prompt})
        if node.meta.pop("queue", None):
            node.meta["from_queue"] = True           # 没送达时回到队列里（见 on_fail），而不是变成出错的草稿
        for k in ("error", "stopped", "tindex", "tid", "r0", "unplaced", "submitted_at", "flattened",
                  "interrupted", "started", "live", "waiting"):
            node.meta.pop(k, None)
        self.node_changed.emit(node.id)
        vals = self.vals(ses)
        vals["from_queue"] = bool(node.meta.get("from_queue"))
        self._start(ses, node, lambda progress, cancel, mux=self.mux_for(ses):
                    send_and_wait(mux, vals, text, progress, cancel, self.poll,
                                  float(getattr(self.settings, "agent_wait_max", 0) or 0)))
        return True

    # ------------------------------------------------------------ 排队发送（0.6.6）
    QUEUE_IDLE_CHECKS = 2        # 连续几次核对都是"空闲、输入框是空的"才发下一条（Agent 刚答完时可能马上接着跑自己的队列）
    TRANSIENT = ("busy", "approval", "draft", "checking", "unknown")    # 这些情况下没发出去：留在队列里，稍后再试

    def pause_queue(self, sid: str, why: str):
        ses = self.store.sessions.get(sid)
        if ses is None or not self.store.queue_of(sid):
            return
        if ses.queue_paused != why:
            ses.queue_paused = why
            self._update_polling()
            self.notice.emit(f"排队的消息暂停发送：{why}")
            self.changed.emit(sid)
            for n in self.store.queue_of(sid):
                self.node_changed.emit(n.id)

    def resume_queue(self, sid: str):
        """用户点「继续发送」。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            return
        ses.queue_paused = ""
        self._update_polling()
        self._idle_seen[sid] = 0
        self.changed.emit(sid)
        for n in self.store.queue_of(sid):
            self.node_changed.emit(n.id)
        self.check(sid)

    def _dispatch(self, ses: AgentSession, state: str, draft_empty: bool = True):
        """核对结果出来后：该发排队的下一条了吗？只走平常的"空闲才发"那条路（不会往忙着的终端里打字）。"""
        sid = ses.id
        if ses.queue_paused or self.busy(sid) or sid in self._steers or state != "idle" or not draft_empty:
            self._idle_seen[sid] = 0
            return
        pending = self.store.pending_block(sid)
        if not pending or not self.store.is_queued(pending[0]) or "compose" in pending[0].meta:
            # 正在编辑时，即使把文字全删了也要等保存或撤销。此时无需再约一次空闲检查。
            self._idle_seen[sid] = 0
            return
        prev = self.store.settled_tail(sid)
        if prev is not None and prev.status == PENDING:
            self._idle_seen[sid] = 0
            return
        if prev is not None and prev.origin != "session" and prev.status == ERROR:
            self.pause_queue(sid, "停止等待了上一轮" if prev.meta.get("stopped") else "上一轮出错了")
            return
        if prev is not None and prev.meta.get("interrupted"):
            self.pause_queue(sid, "上一轮被中断了")
            return
        self._idle_seen[sid] = self._idle_seen.get(sid, 0) + 1
        if self._idle_seen[sid] < self.QUEUE_IDLE_CHECKS:
            QTimer.singleShot(int(max(0.3, self.poll * 2) * 1000), lambda: self.check(sid))
            return
        self._idle_seen[sid] = 0
        head = pending[0]
        from . import diag
        diag.log("queue.send", session=sid, node=head.id, chars=len(head.prompt or ""),
                 left=sum(self.store.is_queued(n) for n in pending[1:]))
        self.submit(head)

    # ------------------------------------------------------------ 插话（0.6.6，只用 tmux）
    def running_node(self, sid: str):
        """这个会话正在进行的那一轮（画布发的或终端里开始的）。"""
        st = self.store.settled_tail(sid)
        return st if st is not None and st.status == PENDING and st.origin != "session" else None

    def steer_block(self, sid: str) -> str:
        """现在不能插话的原因（空字符串 = 可以）。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            return "会话已经不在画布上"
        why = steer_unsupported(self.mux_for(ses).backend)
        if why:
            return why
        if sid in self._no_whole_paste:
            return NO_WHOLE_PASTE
        if self.running_node(sid) is None:
            return "Agent 没有在答：直接发送就行"
        if sid in self._steers:
            return "上一句插话还在送进去"
        return ""

    def steer(self, sid: str, text: str, done=None, fail=None) -> bool:
        """Agent 正在答的时候插一句。送进去以后记在正在进行的那一轮上（meta["steers"]），不新建节点。"""
        text = (text or "").strip()
        why = self.steer_block(sid)
        if not why and not text:
            why = "插话不能是空的"
        if not why and text.startswith("/"):
            why = "插话不能是斜杠命令（终端会把它当命令执行）"
        if why:
            self.notice.emit(f"没有插话：{why}")
            if fail:
                fail(why, "refused")
            return False
        ses = self.store.sessions[sid]
        n = self.running_node(sid)
        nid = n.id
        mux, vals = self.mux_for(ses), self.vals(ses)
        from . import diag
        diag.log("steer.start", session=sid, node=nid, chars=len(text))

        def ok(res):
            self._steers.pop(sid, None)
            diag.log("steer.done", session=sid, node=nid, how=res.get("how"))
            node = self.store.nodes.get(nid)
            if node is not None:
                node.meta.setdefault("steers", []).append({"text": text, "at": time.time(), "how": res.get("how")})
                lv = self.live.get(nid)
                if lv is not None:
                    steps = list(lv.get("steps") or [])
                    if ["steer", text] not in steps and ("steer", text) not in steps:
                        self.set_live(nid, dict(lv, steps=(steps + [["steer", text]])[-8:]))
                self.node_changed.emit(nid)
                self.store.changed("node", node)
            self.notice.emit("插话已送进去" if res.get("how") != "unconfirmed" else
                             "插话已按回车，暂时没在记录里看到，稍后看一下终端")
            if done:
                done(res)

        def bad(msg):
            self._steers.pop(sid, None)
            st, why = split_msg(msg)
            if st == "unsupported":
                self._no_whole_paste.add(sid)        # 这个 psmux 没有 send-paste：之后按钮灰掉、说明原因（重启程序再试）
            diag.log("steer.fail", session=sid, node=nid, state=st)
            self.notice.emit(f"没有插话：{why}")
            if fail:
                fail(why, st)
        self._steers[sid] = run_task(tagged(lambda progress, cancel: steer_send(mux, vals, text, progress, cancel,
                                                                                self.poll)), ok, bad,
                                     with_cancel=True)
        return True

    def resume_pending(self):
        """重启后：已经送达、还没收到回答的那一轮接着等（不会再发一次）。"""
        for n in list(self.store.nodes.values()):
            if n.origin == "fork" and n.status == PENDING and n.id not in self._forks:
                # 顺便问 / 分叉是后台的一次性进程，程序退出时已经结束了：标出来，可以再问一次
                n.status, n.answer = ERROR, "（程序重启时还没有回答，右键可以再问一次）"
                self.node_changed.emit(n.id)
                continue
            if n.session_id and n.status == PENDING and n.meta.get("resume"):
                if n.meta.get("live"):
                    n.meta.pop("resume", None)          # 终端里进行的一轮：由核对按记录收回答，不用专门等
                    continue
                ses = self.store.sessions.get(n.session_id)
                if ses is None or self.busy(ses.id):
                    continue
                n.meta.pop("resume", None)
                key, sent = n.meta.get("key", ""), n.meta.get("sent", "")
                r0, ti = n.meta.get("r0"), n.meta.get("tindex")

                vals = self.vals(ses)
                vals["submitted_at"] = n.meta.get("submitted_at", n.meta.get("sent_at", 0))
                vals["turn_started"] = n.meta.get("started", 0)

                def work(progress, cancel, mux=self.mux_for(ses), vals=vals, key=key, r0=r0, ti=ti,
                         sent=sent):
                    return wait_turn(mux, vals, vals["provider"], key, 0, progress, cancel, self.poll, resumed=True,
                                     r0=r0, tindex=ti, sent=sent)
                self._start(ses, n, work)

    def _start(self, ses: AgentSession, node: Node, work):
        sid, nid = ses.id, node.id
        # 发送前已启动的空闲核对可能晚于发送、甚至晚于本轮回答返回。
        # 本轮自行核对目标与记录，过期的屏幕快照不能再修改链尾。
        old_check = self._checks.pop(sid, None)
        if old_check is not None:
            old_check.cancel()
        old_read = self._record_reads.pop(sid, None)
        if old_read is not None:
            old_read.cancel()
        ses.state, ses.state_detail = "busy", "等待回答"
        self.changed.emit(sid)

        def on_progress(msg):
            n = self.store.nodes.get(nid)
            s = self.store.sessions.get(sid)
            if n is None or s is None:
                return
            if msg == "delivered":
                n.meta["delivered"] = True
                self.store.changed("node", n)
            elif msg.startswith("bind:"):
                self._apply_bind(s, {"bind": msg.split(":", 1)[1]})
                self.changed.emit(sid)
            elif msg.startswith("submitted:"):
                _, when, r0 = msg.split(":")
                n.meta.update({"submitted_at": float(when), "r0": int(r0)})
                if s.transcript_id:
                    n.meta["tid"] = s.transcript_id
                self.store.changed("node", n)
            elif msg.startswith("newline:"):
                s.newline = msg.split(":", 1)[1]        # 记住这个 Agent 进程的换行方式，之后不再探测
                self.store.changed("node", None)
            elif msg == "flattened":
                n.meta["flattened"] = True
                self.notice.emit("多行问题已合并成一行发送，换行处标成 ⏎")
            elif msg.startswith("rec:"):
                _, r0, ti, started = msg.split(":")
                n.meta.update(r0=int(r0), tindex=int(ti))
                if float(started):
                    n.meta["started"] = float(started)
                self.store.changed("node", n)
            elif msg == "scrolling":
                n.meta["waiting"] = "scrolling"
                s.state_detail = "终端在滚动查看，退出滚动后自动发送"
                self.notice.emit("终端在滚动查看，退出滚动后自动发送")
                self.changed.emit(sid)
            elif msg == "scrolled":
                n.meta.pop("waiting", None)
                self.changed.emit(sid)
            elif msg.startswith("steps:"):
                try:
                    prog = json.loads(msg[6:])
                except ValueError:
                    return
                self.set_live(nid, prog)
                return                                  # 只重画这个节点
            elif msg in ("busy", "approval"):
                s.state = msg
                s.state_detail = STATE_TEXT[msg]
                n.meta["waiting"] = msg
                self.changed.emit(sid)
            self.node_changed.emit(nid)

        def on_done(res):
            self._turns.pop(sid, None)
            self._turn_node.pop(sid, None)
            n = self.store.nodes.get(nid)
            s = self.store.sessions.get(sid)
            if n is not None:
                self.finish_live(n, res.get("process"))
                n.meta.pop("from_queue", None)
                if res.get("interrupted"):
                    n.meta["interrupted"] = True         # 排队的下一条不会自动接着发
                n.status = ERROR if res.get("error") else DONE
                n.meta.pop("waiting", None)
                n.meta["delivered"] = True
                n.meta.update({"key": res["key"], "index": res["index"], "tools": res["tools"]})
                if s is not None and res.get("bind"):
                    self._apply_bind(s, res)
                if res.get("tindex") is not None:
                    n.meta.update({"tindex": res["tindex"], "tid": s.transcript_id if s is not None else ""})
                    n.meta["source"] = "record"          # 回答取自 Agent 自己的记录（完整正文）
                    n.meta.pop("unplaced", None)
                else:
                    n.meta["unplaced"] = True            # 按屏幕读的：记录读得到后放到它在记录里的位置
                n.answer = res["answer"] or "（没有认出回答，请到终端里查看）"
                self.node_changed.emit(nid)
            if s is not None:
                s.last_key, s.last_index = res["key"], res["index"]
                ti = res.get("tindex")
                if ti is not None and n is not None and s.transcript_id and s.aligned == s.transcript_id:
                    # 我们这一问之前，记录里还有画布上没有的轮次（用户同时在终端里问的）：按顺序插在它前面
                    rec = res.get("rec") or []
                    gap = [k for k in range(s.tindex + 1, min(ti, len(rec)))
                           if rec[k][3] and not s.skip_record(k, rec[k][0])]
                    if gap and n.parent:
                        added = self._insert_turns(s, rec, gap, after=n.parent)
                        if added:
                            self.notice.emit(f"已同步终端里的 {added} 轮对话")
                if ti is not None:
                    s.tindex = max(s.tindex, ti)
                s.state, s.state_detail, s.checked = "idle", "空闲", time.time()
                if res.get("record_observed"):
                    self._observe(s, res["record_observed"])
                self._reconcile(s, res["turns"], "idle", res.get("rec"))     # 期间在终端里多进行的轮次也接上
                self.changed.emit(sid)
                if self.store.queue_of(sid):
                    # 还有排队的消息：过一会儿核对终端（确实空闲、输入框是空的）再发下一条
                    QTimer.singleShot(int(max(0.3, self.poll * 2) * 1000), lambda: self.check(sid))
            self.store.changed("node", n)

        def on_fail(msg):
            self._turns.pop(sid, None)
            self._turn_node.pop(sid, None)
            n = self.store.nodes.get(nid)
            s = self.store.sessions.get(sid)
            st, msg = split_msg(msg)
            if s is not None:
                s.state, s.state_detail, s.checked = st, msg, time.time()
                self.changed.emit(sid)
            if n is not None:
                if self.live.pop(nid, None) is not None:
                    self.progress.emit(nid)
                delivered = n.meta.get("delivered")
                if not delivered and n.meta.pop("from_queue", None):
                    # 排队的消息没发出去：回到队列。Agent 又忙起来了 / 输入框里有字 / 待确认 → 稍后自动再试；
                    # 其他原因（窗格换了、会话没了……）→ 暂停，等用户处理
                    # sent_at / sent 留着：万一字其实停在终端输入框里、用户在终端按了回车，
                    # 核对时认出"这条其实已经发出"，收回到它身上，不会再发一遍（见 _reconcile_record）
                    n.status, n.answer = DRAFT, ""
                    n.meta["queue"] = {"at": n.meta.get("sent_at") or time.time()}
                    if n.meta.get("submitted_at"):
                        self.pause_queue(sid, "已尝试提交，尚未确认送达，请先核对终端")
                    elif st not in self.TRANSIENT:
                        self.pause_queue(sid, msg)
                    self.store.changed("node", n)
                    self.node_changed.emit(nid)
                    return
                if not delivered:
                    # 没送达：回到草稿，文字和图都还在，处理好终端里的情况后直接再发
                    n.status = DRAFT
                    n.meta["error"] = msg
                    n.answer = ""
                else:
                    n.status = ERROR
                    n.answer = f"**没有收到回答**：{msg}"
                    n.meta["stopped"] = True     # 已经送达：之后 Agent 在记录里写完这一轮时，回答收回到这个节点
                self.node_changed.emit(nid)
                self.notice.emit(msg)

        t = run_task(tagged(work), on_done, on_fail, on_progress, with_cancel=True)
        self._turns[sid] = t
        self._turn_node[sid] = nid

    def set_live(self, nid: str, prog: dict):
        """进行中这一轮的最新进展（内存里）。since = 开始计时的时间（发出时间，没有就是第一次看到它的时间）。"""
        n = self.store.nodes.get(nid)
        if n is None or not isinstance(prog, dict):
            return
        old = self.live.get(nid) or {}
        since = old.get("since") or n.meta.get("sent_at") or n.meta.get("started") or time.time()
        if old.get("n") == prog.get("n") and old.get("steers") == prog.get("steers") and \
                old.get("steps") == prog.get("steps"):
            return
        self.live[nid] = {**prog, "since": since}
        self.progress.emit(nid)

    def finish_live(self, n: Node, process: dict = None):
        """这一轮结束：过程收起成节点上的一行摘要（存档里只留最近 PROCESS_KEEP 步），内存里的进展清掉。"""
        live = self.live.pop(n.id, None) or {}
        if isinstance(process, dict) and (process.get("n") or process.get("steers")):
            since = live.get("since") or n.meta.get("sent_at")
            n.meta["process"] = {**process, "secs": int(time.time() - since) if since else None}
        if live:
            self.progress.emit(n.id)

    def stop_waiting(self, nid: str):
        """停止等待（不会打断终端里的 Agent）。之后在终端里的结果会在同步时作为终端轮次接上。"""
        n = self.store.nodes.get(nid)
        if n is None or not n.session_id:
            return
        sid = n.session_id
        steer = self._steers.pop(sid, None)
        if steer is not None:
            steer.cancel()
        t = self._turns.pop(sid, None)
        self._turn_node.pop(sid, None)
        if t is not None:
            t.cancel()
        s = self.store.sessions.get(sid)
        if n.status == PENDING:
            n.meta.pop("live", None)
            n.meta.pop("waiting", None)
            if n.meta.get("delivered"):
                # 已送达的这一轮仍属于这个节点：停止等待只是不再自动收回答，点"同步"会把它收回来
                n.status = ERROR
                n.meta["stopped"] = True
                n.answer = "（已停止等待，Agent 结束后点「同步」收回回答）"
            else:
                n.status = DRAFT
                if n.meta.pop("from_queue", None):
                    n.meta["queue"] = {"at": n.meta.get("sent_at") or time.time()}
        self.live.pop(nid, None)
        self.node_changed.emit(nid)
        if s is not None:
            self.pause_queue(sid, "停止等待了上一轮")     # 用户主动停下来：后面排着的先别自动发
            s.state = "checking"
            self.changed.emit(sid)
            QTimer.singleShot(200, lambda: self.check(sid))

    def _fail_node(self, node: Node, msg: str, keep_draft: bool = False):
        node.meta["error"] = msg
        if not keep_draft and node.status not in (DRAFT,):
            node.status = ERROR
        self.node_changed.emit(node.id)
        self.notice.emit(msg)

    # ------------------------------------------------------------ 窗格里换了一个 Agent 进程之后：由用户决定
    def prepare_rebind(self, sid: str) -> dict:
        """用户确认"这还是同一段对话"（比如在终端里用 resume 恢复了它）：把现在的进程记成这条链的身份。
        工作线程里调用。现在这个进程已经属于画布上另一条链时拒绝（两条链往同一个 Agent 里输入就是分叉）。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            raise SessionError("会话已经不在画布上", "missing")
        mux = self.mux_for(ses)
        p, kind = resolve(mux, dict(self.vals(ses), skip_identity=True))
        ident = agent_identity(p)
        probe = AgentSession("probe", ses.backend, ses.session, kind, p.window, p.pane, p.pane_id, "", ses.socket)
        bind_identity(probe, p, ident)
        other = next((s for s in self.store.sessions.values() if s.id != sid and same_agent(s, probe)), None)
        if other is not None:
            raise SessionError("这个 Agent 已接在另一条链上。", "ambiguous")
        s = screen_of(mux, p, kind)
        return {"pane_pid": p.pid, "agent_pid": ident["pid"], "agent_started": ident["started"],
                "turns": len(s.turns), "last_key": s.turns[-1].key if s.turns else "", "state": s.state,
                "detail": s.detail}

    def rebind(self, sid: str, done=None, fail=None):
        def ok(r):
            ses = self.store.sessions.get(sid)
            if ses is None:
                return
            ses.pane_pid, ses.agent_pid, ses.agent_started = r["pane_pid"], r["agent_pid"], r["agent_started"]
            ses.newline = ""                         # 新进程：换行方式重新探测
            # 只从现在开始跟踪：新进程屏幕上已有的内容不当成这条链的新轮次导入
            ses.last_key, ses.last_index = r["last_key"], r["turns"] - 1
            ses.state, ses.state_detail, ses.checked = r["state"], r["detail"], time.time()
            self.store.changed("node", None)
            self.changed.emit(sid)
            self.notice.emit("已继续用这条链")
            if done:
                done(ses)

        def bad(msg):
            st, text = split_msg(msg)
            self.notice.emit(text)
            if fail:
                fail(text)
        return run_task(tagged(lambda *_: self.prepare_rebind(sid)), ok, bad)

    def attach_replacement(self, sid: str, done, fail):
        """把窗格里现在的 Agent 接成画布上**新的一条链**（旧链保留为历史，不再发送）。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            return None
        return self.run_async(lambda: self.prepare_attach(ses.session, f"{ses.window}.{ses.pane}", ses.socket),
                              done, fail)

    # ------------------------------------------------------------ 一次性分叉
    def fork_once(self, sid: str, nid: str):
        """节点 nid（origin="fork"）：带着那段对话现在的全部上下文单独回答一次。
        在后台跑，不碰终端（也不需要终端）；可以和终端里正在进行的轮次同时进行。
        sid 为空时，对话来自节点自己记下的本机记录（meta：provider、transcript_id、workdir）。"""
        n = self.store.nodes.get(nid)
        if n is None:
            return None
        ses = self.store.sessions.get(sid) if sid else None
        if ses is not None:
            vals, workdir = self.vals(ses), ses.workdir
        elif n.meta.get("transcript_id"):
            vals = {"provider": n.meta.get("provider", ""), "transcript_id": n.meta["transcript_id"]}
            workdir = n.meta.get("workdir", "")
        else:
            from . import diag
            diag.log("btw.skip", node=nid, why="没有会话也没有记录 id")
            return None
        mode = n.meta.get("mode") or "btw"
        question = n.prompt
        from . import diag
        t0 = time.time()
        diag.log("btw.start", node=nid, session=sid or "-", provider=vals.get("provider", ""),
                 tid=(vals.get("transcript_id") or "-")[:8], mode=mode)
        n.status, n.answer = PENDING, ""
        n.meta.pop("error", None)
        self.node_changed.emit(nid)

        def done(res):
            m = self.store.nodes.get(nid)
            if m is None:
                return
            m.status = ERROR if res.get("error") else DONE
            m.answer = res.get("answer") or "（没有文字回答）"
            m.meta["source"] = "fork"
            m.meta["via"] = res.get("via", "")
            diag.log("btw.done", node=nid, via=res.get("via", ""), error=bool(res.get("error")),
                     chars=len(m.answer), secs=round(time.time() - t0, 1))
            self._forks.pop(nid, None)
            self.node_changed.emit(nid)
            self.store.changed("node", m)

        def fail(msg):
            m = self.store.nodes.get(nid)
            self._forks.pop(nid, None)
            diag.log("btw.fail", node=nid, msg=msg[-500:], secs=round(time.time() - t0, 1))
            if m is None:
                return
            m.status, m.answer = ERROR, f"**分叉失败**：{split_msg(msg)[1]}"
            self.node_changed.emit(nid)
            self.notice.emit(split_msg(msg)[1])
            self.store.changed("node", m)

        t = run_task(tagged(lambda progress, cancel: run_fork(vals, workdir, question, progress, cancel, mode)),
                     done, fail, None, with_cancel=True)
        self._forks[nid] = t
        return t

    def stop_fork(self, nid: str):
        t = self._forks.pop(nid, None)
        if t is not None:
            t.cancel()

    # ------------------------------------------------------------ 外部终端
    def open_terminal(self, sid: str, verify: float = 4.0) -> dict:
        """阻塞版（工作线程 / 测试用）：打开外部终端并确认接上了会话。见 mux.open_terminal。"""
        ses = self.store.sessions.get(sid)
        if ses is None:
            return {"ok": False, "argv": [], "tried": [], "command": ""}
        mux = self.mux_for(ses)
        if not mux.has_session(ses.session):
            raise SessionError(f"会话「{ses.session}」已经不存在", "missing")
        return open_terminal(mux, ses.session, verify)

    def open_terminal_async(self, sid: str, done, fail):
        """界面用：在工作线程里打开并确认，结果（dict）交给 done，错误文字交给 fail。"""
        return run_task(tagged(lambda *_: self.open_terminal(sid)), done, lambda msg: fail(split_msg(msg)[1]))

    def shutdown(self):
        self._closed = True
        self._timer.stop()
        self._watch_records()
        for tasks in (self._turns, self._checks, self._forks, self._steers):
            for task in tasks.values():
                task.cancel()
            tasks.clear()


TAG = "\x1f"


def tagged(fn):
    """工作线程里抛出的 SessionError 只能以字符串跨线程：把状态编码在前面，界面线程再拆开。"""
    def run(*a):
        try:
            return fn(*a)
        except SessionError as e:
            raise RuntimeError(f"{TAG}{e.state}{TAG}{e}") from None
        except MuxError as e:
            raise RuntimeError(f"{TAG}unknown{TAG}{e}") from None
    return run


def split_msg(msg: str) -> tuple:
    if msg.startswith(TAG) and msg.count(TAG) >= 2:
        _, st, rest = msg.split(TAG, 2)
        return st, rest
    return "unknown", msg


def _locate(turns: list, key: str, index: int) -> int:
    """在终端记录里找到"画布已表示的最后一轮"。同一句话出现多次时取离记下的序号最近的那个。"""
    if not key:
        return index if 0 <= index < len(turns) else (-1 if index >= 0 else -1)
    hits = [i for i, t in enumerate(turns) if t[0] and (t[0].startswith(key[:24]) or key.startswith(t[0][:24]))]
    if not hits:
        return -1
    return min(hits, key=lambda i: (abs(i - index), -i))
