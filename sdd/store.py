"""数据模型。纯 Python，不依赖 Qt，可单测。

核心设计：**图片（Capture）是唯一的枢纽**。
- 画布节点（Node）通过 Attachment 引用 Capture，圈画笔迹属于"这一次引用"，而不是图片本身；
  同一张图可以在多个分叉里被不同地圈画。
- 划线会话（Gloss）也只是引用 Capture 的一层"解读"。
- 所以"把划线的图搬到画布"= 新建一个引用同一 Capture 的节点，无需拷贝；
  在画布上对该图"继续划线"= 按 capture_id 找回（或新建）Gloss 会话。
- 划线历史永远完整保存在 glosses 里；只有用户显式"钉到画布"的东西才会变成节点，画布不会被淹没。

0.5.0：Agent 会话（tmux / psmux 窗格里正在运行的交互式 Claude / Codex）。
- AgentSession 记录"画布上的这条链对应哪个会话的哪个窗格"；
- 会话的节点（session_id 非空）只能是**一条链**：会话头（origin="session"）是根，每一轮接在链尾。
  这条规则在 Store.add_node 里强制执行（ChainError），界面的各个入口只是把用户的动作导向链尾，
  所以不管从哪里进来（放下图片、快捷键、重新发送、钉词……）都不可能在会话里分叉。
- 普通画布节点照旧可以任意分叉。
"""
from __future__ import annotations

import dataclasses
import json
import os
import shutil
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

from .transcripts import PARSER_VERSION


class ChainError(ValueError):
    """试图在 Agent 会话里分叉，或把会话节点挂到普通节点下。"""


def _known(cls, d: dict) -> dict:
    """只保留 dataclass 认识的字段：新版本写出的文件里多出来的字段不会让旧字段读取失败。"""
    names = {f.name for f in dataclasses.fields(cls)}
    return {k: v for k, v in d.items() if k in names}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


@dataclass
class Capture:
    """截图或录屏。录屏也是一种 Capture：file 是代表帧（海报）PNG，video 是 MJPEG AVI。
    这样画布、划线、跟随鼠标、分叉等所有以"图片"为线索的流程对录屏自动成立。"""
    id: str
    file: str                      # 相对 data_dir 的 png 路径（录屏时为海报帧）
    w: int
    h: int
    src: list = field(default_factory=lambda: [0, 0, 0, 0])  # 屏幕上的来源矩形(逻辑像素)
    created: float = field(default_factory=time.time)
    kind: str = "image"            # image | video
    video: str = ""                # 相对 data_dir 的 .avi 路径
    duration: float = 0.0
    fps: float = 0.0
    frame_times: list = field(default_factory=list)   # 每帧相对开始的秒数
    frame_diff: list = field(default_factory=list)    # 每帧相对前一帧的变化量
    poster_index: int = 0


@dataclass
class Stroke:
    color: str
    width: float
    points: list                   # [[x, y], ...] 图片像素坐标
    t: Optional[int] = None        # 录屏：画在第几帧上；None = 图片/所有帧


@dataclass
class Attachment:
    capture_id: str
    strokes: list = field(default_factory=list)   # list[Stroke]


# Node.status
DRAFT, PENDING, STREAMING, DONE, ERROR = "draft", "pending", "streaming", "done", "error"
# Node.mode: auto 由结构决定；其余是用户显式覆盖
MODES = ("auto", "dot", "prompt", "card", "open")


@dataclass
class Node:
    id: str
    parent: Optional[str]
    prompt: str = ""
    attachments: list = field(default_factory=list)  # list[Attachment]
    answer: str = ""
    status: str = DRAFT
    x: float = 0.0
    y: float = 0.0
    w: float = 440.0               # open 模式下的尺寸，可由用户拖拽调整
    h: float = 420.0
    mode: str = "auto"
    origin: str = ""               # "" | "gloss" | "session"（会话头） | "terminal"（在终端里进行的一轮）
    #                                 | "fork"（0.6.0：从 Agent 会话一次性分叉出的叶子，不属于会话链、不能追问）
    created: float = field(default_factory=time.time)
    session_id: str = ""           # 0.5.0：属于哪个 Agent 会话（空 = 普通画布节点）
    meta: dict = field(default_factory=dict)   # 会话簿记、划线语境、整理时的位置等


@dataclass
class AgentSession:
    """画布上的一条会话链 ↔ 用户的一个 tmux/psmux 窗格（里面跑着交互式 Claude 或 Codex）。

    目标总是**完全限定**的：会话名 + 窗口序号 + 窗格序号 + 窗格 id。每次发送前都重新解析并核对，
    任何一项对不上就不发（Windows psmux 上不同会话的窗格 id 可能重复，所以不能只认 %N）。"""
    id: str
    backend: str                   # tmux | psmux
    session: str                   # 会话名
    provider: str = ""             # claude | codex
    window: str = ""               # 窗口序号
    pane: str = ""                 # 窗格序号
    pane_id: str = ""              # %N
    workdir: str = ""
    socket: str = ""               # tmux -L <socket>；空 = 默认服务器（测试用独立 socket）
    created_by_app: bool = False
    root: str = ""                 # 会话头节点 id
    state: str = "unknown"         # idle | busy | approval | draft | dead | missing | ambiguous | unverified | unknown
    state_detail: str = ""
    checked: float = 0.0           # 上次核对时间
    created: float = field(default_factory=time.time)
    # 画布已经表示到终端记录里的哪一轮（用来把"只在终端里进行的轮次"接到链上，且不重复）
    last_key: str = ""
    last_index: int = -1
    attached_turns: int = 0        # 接入时终端里已有的轮数（只做说明，不导入）
    skip_keys: list = field(default_factory=list)   # 用户在画布上删掉的轮次：同步时不再接回来
    # 身份：接入时窗格里的那个 Agent 进程。名字、窗口、窗格号、pane_id 在"关掉再用同名新建"后都可能一样
    # （Windows psmux 实测），只有进程（PID + 启动时间）能说明"还是不是原来那段对话"
    pane_pid: int = 0
    agent_pid: int = 0
    agent_started: str = ""
    newline: str = ""              # psmux 输入框换行方式：""=未探测 · "ctrlj"=Ctrl+J 可用 · "flat"=压成一行
    # 0.5.3：这个 Agent 进程自己写的会话记录（Claude 的会话 id / Codex 的 rollout id）。绑定后送达、结束、回答都以它为准
    transcript_id: str = ""
    tindex: int = -1               # 画布已经表示到记录里的第几轮（-1 = 还没有）
    aligned: str = ""              # 0.5.4：链上的节点已经和哪一段记录逐轮对齐过（补全回答、补上漏掉的轮次）
    parser: int = PARSER_VERSION   # 0.6.6：记下 tindex 时用的是哪一版记录解析（轮次编号可能变，见 load）
    queue_paused: str = ""         # 0.6.6：排队的消息暂停发送的原因（空 = 不暂停）。上一轮出错、被中断、程序重启后都会暂停
    skipped_turns: dict = field(default_factory=dict)    # 记录 id → 删除的轮次编号。相同文字以后可以再问。

    def skip_record(self, index: int, key: str) -> bool:
        if index in self.skipped_turns.get(self.transcript_id, ()):
            return True
        # 老存档只有识别键。仅在补齐早期缺口时使用，不能挡住用户以后再说「继续」。
        return bool(key and index <= self.tindex and key in self.skip_keys)

    @property
    def target(self) -> str:
        """session:window.pane（不带 = 前缀；精确匹配前缀由 mux 层按后端添加）。"""
        return f"{self.session}:{self.window}.{self.pane}" if self.window != "" else self.session

    @property
    def provider_label(self) -> str:
        return {"claude": "Claude", "codex": "Codex"}.get(self.provider, self.provider or "Agent")


@dataclass
class Term:
    id: str
    text: str
    rect: list                     # [x, y, w, h] 图片像素坐标
    confusion: float               # 0..1，越高越可能看不懂
    brief: str = ""                # 快速模型给的一句话解释
    detail: str = ""               # 点开后现场生成的详细解释


@dataclass
class Gloss:
    id: str
    capture_id: str
    terms: list = field(default_factory=list)       # list[Term]
    status: str = "pending"        # pending | done | error
    error: str = ""
    created: float = field(default_factory=time.time)


class Store:
    """所有持久状态。修改后调用 changed() 通知监听者并延迟保存。"""

    VERSION = 2       # 1 = 0.2–0.4；2 = 0.5.0（Agent 会话、Node.session_id/meta）

    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        os.makedirs(os.path.join(data_dir, "captures"), exist_ok=True)
        self.captures: dict[str, Capture] = {}
        self.nodes: dict[str, Node] = {}
        self.glosses: dict[str, Gloss] = {}
        self.sessions: dict[str, AgentSession] = {}
        self.explain_cache: dict[str, str] = {}      # 同一张截图、同一语义下复用
        self.loaded_version = self.VERSION
        self._listeners: list[Callable[[str, object], None]] = []
        self._lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._revision = 0
        self._written = 0
        self.load()

    # ---------- 监听 ----------
    def subscribe(self, fn: Callable[[str, object], None]):
        self._listeners.append(fn)

    def changed(self, kind: str = "any", obj: object = None):
        for fn in list(self._listeners):
            fn(kind, obj)

    # ---------- 持久化 ----------
    @property
    def path(self) -> str:
        return os.path.join(self.data_dir, "store.json")

    def load(self):
        """先读正式存档，再尝试写完但还没换名的临时文件。

        只有内容无法解析时才隔离原件。读取或换名失败必须中止启动，
        否则稍后的自动保存会把暂时打不开的存档覆盖成空画布。
        """
        self.load_error = ""
        kept = []
        for path in (self.path, self.path + ".tmp"):
            try:
                self._load_from(path)
            except FileNotFoundError:
                continue
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
                self._reset()
                stamp = time.strftime("%Y%m%d-%H%M%S")
                name = f"store.corrupt-{stamp}-{uuid.uuid4().hex[:10]}.json"
                os.replace(path, os.path.join(self.data_dir, name))
                kept.append(name)
                continue
            if path != self.path:
                os.replace(path, self.path)
                self.load_error = "已从上次保存的临时文件恢复画布。"
            break
        if kept:
            action = self.load_error or "已从空画布开始。"
            self.load_error = f"画布存档损坏，{action}原文件已保留为 {'、'.join(kept)}"

    def _reset(self):
        self.captures, self.nodes, self.glosses, self.sessions = {}, {}, {}, {}
        self.explain_cache = {}
        self.loaded_version = self.VERSION

    def _load_from(self, path: str):
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("存档顶层不是对象")
        self.loaded_version = int(d.get("version", 1))
        self.captures = {c["id"]: Capture(**_known(Capture, c)) for c in d.get("captures", [])}
        migrated = set()
        for s in d.get("sessions", []):
            ses = AgentSession(**_known(AgentSession, s))
            ses.state, ses.state_detail = "unknown", ""
            if int(s.get("parser", 0)) < PARSER_VERSION and ses.provider == "codex":
                ses.tindex, ses.aligned = -1, ""       # 轮次编号变了：下次核对时按提问文字重新对齐
                ses.skipped_turns = {}
                migrated.add(ses.id)
            ses.parser = PARSER_VERSION
            self.sessions[ses.id] = ses
        for n in d.get("nodes", []):
            n["attachments"] = [Attachment(a["capture_id"], [Stroke(**_known(Stroke, s)) for s in a.get("strokes", [])])
                                for a in n.get("attachments", [])]
            node = Node(**_known(Node, n))
            if node.session_id and node.session_id not in self.sessions:
                node.session_id = ""                  # 会话记录丢失：退化成普通节点，不丢内容
            elif node.session_id in migrated:
                for k in ("tindex", "r0"):
                    node.meta.pop(k, None)          # 旧编号：按文字重新找
            if node.status in (PENDING, STREAMING):   # 上次退出时中断
                if node.session_id and node.meta.get("delivered"):
                    # Agent 在终端里照常运行，回答不会因为本程序退出而丢：保持等待，启动后由会话管理器接着收
                    node.status = PENDING
                    node.meta["resume"] = True
                elif node.session_id:
                    node.status = ERROR
                    node.answer = node.answer or "发送被中断，没有送达，可以重发。"
                else:
                    node.status = ERROR if not node.answer else DONE
            self.nodes[node.id] = node
        for ses in self.sessions.values():
            if self.queue_of(ses.id) and not ses.queue_paused:
                # 程序没在运行的时候，终端里可能发生了别的事：不自动接着发，等用户确认
                ses.queue_paused = "程序重启过：看一下终端，没问题再继续发送"
        for g in d.get("glosses", []):
            g["terms"] = [Term(**_known(Term, t)) for t in g.get("terms", [])]
            gl = Gloss(**_known(Gloss, g))
            if gl.status == "pending":
                gl.status = "error"
                gl.error = "中断"
            self.glosses[gl.id] = gl
        self.explain_cache = d.get("explain_cache") or {}

    @staticmethod
    def explanation_key(capture_id: str, text: str, brief: str) -> str:
        # 旧版仅以词的小写作键，无法判断来自哪个语境。旧解释仍随各自的 Term.detail 保留。
        return json.dumps([capture_id, text.strip(), brief.strip()], ensure_ascii=False)

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "version": self.VERSION,
                "captures": [asdict(c) for c in self.captures.values()],
                "nodes": [asdict(n) for n in self.nodes.values()],
                "glosses": [asdict(g) for g in self.glosses.values()],
                "sessions": [asdict(s) for s in self.sessions.values()],
                "explain_cache": self.explain_cache.copy(),
            }

    @property
    def backup_path(self) -> str:
        return os.path.join(self.data_dir, "store.v1.backup.json")

    def prepare_save(self):
        """在修改节点的线程取快照。后台写入时画布可以继续接收输入和回答。"""
        with self._lock:
            self._revision += 1
            return self._revision, self.to_dict()

    def write_snapshot(self, snapshot):
        revision, data = snapshot
        with self._write_lock:
            # 隐藏、退出或升级时的同步保存可能先落盘。较早的后台任务不能覆盖它。
            if revision <= self._written:
                return
            self._write(data)
            self._written = revision

    def save(self):
        self.write_snapshot(self.prepare_save())

    def _write(self, d):
        if self.loaded_version < self.VERSION and os.path.exists(self.path) and not os.path.exists(self.backup_path):
            # 迁移：第一次用新格式覆盖旧文件前，原样留一份（0.4.x 读不了 0.5 的新字段时可以回退）
            shutil.copy2(self.path, self.backup_path)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(json.dumps(d, ensure_ascii=False, separators=(",", ":")))
            f.flush()
            os.fsync(f.fileno())        # 先落盘再换名：否则断电后可能换来一个空的 store.json
        os.replace(tmp, self.path)
        self.loaded_version = self.VERSION

    # ---------- 图片 ----------
    def add_capture_png(self, png: bytes, w: int, h: int, src=None) -> Capture:
        cid = new_id("cap")
        rel = os.path.join("captures", cid + ".png")
        with open(os.path.join(self.data_dir, rel), "wb") as f:
            f.write(png)
        c = Capture(cid, rel.replace("\\", "/"), w, h, list(src or [0, 0, w, h]))
        self.captures[cid] = c
        self.changed("capture", c)
        return c

    def new_video_path(self) -> tuple[str, str]:
        """为一次录屏预分配 id 与 .avi 路径（录制过程中直接流式写入）。"""
        cid = new_id("vid")
        return cid, os.path.join(self.data_dir, "captures", cid + ".avi")

    def add_video_capture(self, cid: str, poster_png: bytes, w: int, h: int, src, duration: float, fps: float,
                          frame_times: list, frame_diff: list, poster_index: int) -> Capture:
        rel = "captures/" + cid + ".png"
        with open(os.path.join(self.data_dir, rel), "wb") as f:
            f.write(poster_png)
        c = Capture(cid, rel, w, h, list(src or [0, 0, w, h]), kind="video", video="captures/" + cid + ".avi",
                    duration=round(duration, 3), fps=round(fps, 3), frame_times=[round(t, 3) for t in frame_times],
                    frame_diff=[round(d, 2) for d in frame_diff], poster_index=poster_index)
        self.captures[cid] = c
        self.changed("capture", c)
        return c

    def video_path(self, cid: str) -> str:
        return os.path.join(self.data_dir, self.captures[cid].video)

    def capture_path(self, cid: str) -> str:
        return os.path.join(self.data_dir, self.captures[cid].file)

    def capture_png(self, cid: str) -> bytes:
        with open(self.capture_path(cid), "rb") as f:
            return f.read()

    # ---------- 节点树 ----------
    def children(self, nid: Optional[str]) -> list[Node]:
        return sorted((n for n in self.nodes.values() if n.parent == nid), key=lambda n: n.created)

    def child_index(self) -> dict:
        """一次遍历的临时索引。与 children 一样，时间相同的节点按插入顺序排列。"""
        kids = {}
        for n in self.nodes.values():
            kids.setdefault(n.parent, []).append(n.id)
        for siblings in kids.values():
            if len(siblings) > 1:
                siblings.sort(key=lambda nid: self.nodes[nid].created)
        return kids

    def chain_children(self, nid: Optional[str]) -> list[Node]:
        """会话链上的下一轮（不含一次性分叉出的叶子）。"""
        return [c for c in self.children(nid) if c.origin != "fork"]

    def roots(self) -> list[Node]:
        return self.children(None)

    def path_to(self, nid: str) -> list[Node]:
        out, seen = [], set()
        cur = self.nodes.get(nid)
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            out.append(cur)
            cur = self.nodes.get(cur.parent) if cur.parent else None
        return list(reversed(out))

    def chain_violation(self, parent: Optional[str], session_id: str = "", origin: str = "") -> str:
        """新节点挂到 parent 下是否违反"会话是一条链"。返回原因（空串 = 允许）。
        - 普通节点下面只能挂普通节点（会话不能从普通对话里长出来）；
        - 会话节点下面只能挂同一会话的节点，而且只能挂在**链尾**；
        - 会话头必须是根。"""
        p = self.nodes.get(parent) if parent else None
        if parent and p is None:
            return "父节点不存在"
        if origin == "fork":
            # 一次性分叉的叶子：挂在会话的一轮（或会话头）下面，自己不属于会话；
            # 0.6.1：也可以是根（从本机对话记录直接问的，不需要画布上有那段会话）
            if session_id or (p is not None and not p.session_id):
                return "一次性分叉只能从 Agent 会话里分出"
            return ""
        if p is not None and p.origin == "fork":
            return "一次性分叉是叶子，不能接着问"
        if p is None:
            if session_id and origin != "session":
                return "会话的一轮必须接在会话链上"
            return ""
        if not p.session_id:
            return "不能把 Agent 会话接在普通节点下面" if session_id else ""
        if session_id != p.session_id:
            return "会话链上不能分叉"
        if self.chain_children(p.id):
            return "只能接在会话的最后一轮后面"
        return ""

    def add_node(self, parent: Optional[str], prompt: str = "", capture_ids=(), status=DRAFT,
                 x=None, y=None, answer: str = "", origin: str = "", session_id: str = "") -> Node:
        with self._lock:
            why = self.chain_violation(parent, session_id, origin)
            if why:
                raise ChainError(why)
            n = Node(new_id("n"), parent, prompt, [Attachment(c) for c in capture_ids], answer, status,
                     origin=origin, session_id=session_id)
            if x is None or y is None:
                n.x, n.y = self.auto_position(parent)
            else:
                n.x, n.y = x, y
            self.nodes[n.id] = n
        self.changed("node", n)
        return n

    # ---------- Agent 会话 ----------
    def add_session(self, ses: AgentSession, x=None, y=None) -> Node:
        """登记会话并建会话头节点（根）。"""
        self.sessions[ses.id] = ses
        head = self.add_node(None, f"{ses.provider_label} · {ses.session}", (), DONE, x, y,
                             origin="session", session_id=ses.id)
        head.mode = "card"
        ses.root = head.id
        self.changed("session", ses)
        return head

    def session_of(self, nid: Optional[str]) -> Optional[AgentSession]:
        n = self.nodes.get(nid) if nid else None
        return self.sessions.get(n.session_id) if n is not None and n.session_id else None

    def session_chain(self, sid: str) -> list[Node]:
        """会话头 → 链尾（含会话头）。"""
        ses = self.sessions.get(sid)
        cur = self.nodes.get(ses.root) if ses else None
        if cur is None:
            return []
        # 同步、排队和悬停操作都会走这条路径。每轮全表找一次孩子会让长会话阻塞界面。
        following = {}
        for n in self.nodes.values():
            if n.origin != "fork" and n.parent is not None:
                old = following.get(n.parent)
                if old is None or n.created < old.created:
                    following[n.parent] = n
        out, seen = [], set()
        while cur is not None and cur.id not in seen:
            seen.add(cur.id)
            out.append(cur)
            cur = following.get(cur.id)
        return out

    def session_tail(self, sid: str) -> Optional[Node]:
        ch = self.session_chain(sid)
        return ch[-1] if ch else None

    # ---------- 0.6.6：排队发送 ----------
    # 排队的消息 = 链尾的草稿节点 + meta["queue"]。上一轮答完后按顺序一条条发出，发出的那条就是下一轮。
    # 用草稿而不是新状态：旧版打开新存档时只会把它们看成普通草稿，不会出错。
    @staticmethod
    def is_queued(n: Optional[Node]) -> bool:
        return n is not None and n.status == DRAFT and bool(n.meta.get("queue"))

    def pending_block(self, sid: str) -> list[Node]:
        """链尾一段还没发出的节点（排队的消息 / 草稿），按顺序。终端里进行的轮次要插在它们前面。"""
        out = []
        for n in reversed(self.session_chain(sid)[1:]):
            if n.status != DRAFT:
                break
            out.append(n)
        return list(reversed(out))

    def queue_of(self, sid: str) -> list[Node]:
        return [n for n in self.pending_block(sid) if self.is_queued(n)]

    def settled_tail(self, sid: str) -> Optional[Node]:
        """链上最后一个已经发出（或者正在进行）的节点：排队的消息之前的那一个。"""
        chain = self.session_chain(sid)
        while len(chain) > 1 and chain[-1].status == DRAFT:
            chain.pop()
        return chain[-1] if chain else None

    def unlink(self, nid: str) -> Optional[str]:
        """从链上拿掉一个节点，它的下一轮接到它的父节点上（不像 delete_subtree 那样连后面的一起删）。"""
        n = self.nodes.get(nid)
        if n is None:
            return None
        with self._lock:
            for c in self.children(nid):
                c.parent = n.parent
            self.nodes.pop(nid, None)
        self.changed("delete", nid)
        return n.parent

    @staticmethod
    def swap_content(a: Node, b: Node):
        """两条排队消息换位置：只换内容（提示词、附图、簿记），节点和连线不动——不会把链接断。"""
        a.prompt, b.prompt = b.prompt, a.prompt
        a.attachments, b.attachments = b.attachments, a.attachments
        a.meta, b.meta = b.meta, a.meta

    def insert_history(self, sid: str, rows: list) -> list[Node]:
        """把历史轮次 [(提问, 回答)] 按顺序插到会话头后面；链上原有的轮次接在它们后面、整体右移，链仍是一条。"""
        ses = self.sessions.get(sid)
        return self.insert_after(sid, ses.root if ses else "", rows, {"history": True})

    def insert_after(self, sid: str, after_id: str, rows: list, meta: dict = None) -> list[Node]:
        """把轮次 [(提问, 回答)] 按顺序插到链上 after_id 这个节点后面；它后面原有的节点接在新节点后面、整体右移。"""
        after = self.nodes.get(after_id) if after_id else None
        if after is None or after.session_id != sid or not rows:
            return []
        from .agentscreen import echo_key
        step = 520.0
        with self._lock:
            chain = self.session_chain(sid)
            if after not in chain:
                return []
            siblings = self.children(after.id)
            old = [n for n in siblings if n.origin != "fork"]
            # 接在链尾时避开已有的分叉，和直接新增一轮时的摆放规则一致。
            y0 = after.y
            if not old or old[0].status == DRAFT:
                forks = [n.y for n in siblings if n.origin == "fork"]
                if forks:
                    y0 = max(forks) + 300
            for n in chain[chain.index(after) + 1:]:
                n.x += step * len(rows)
                if n.meta.get("home"):
                    x, y = n.meta["home"]
                    n.meta["home"] = [x + step * len(rows), y]
            out, parent = [], after
            for i, (prompt, answer) in enumerate(rows):
                n = Node(new_id("n"), parent.id, prompt or "（终端里的一轮）", [], answer or "", DONE,
                         origin="terminal", session_id=sid)
                n.x, n.y = after.x + step * (i + 1), y0
                n.meta = dict(meta or {}, key=echo_key(prompt))
                self.nodes[n.id] = n
                out.append(n)
                parent = n
            for c in old:
                c.parent = parent.id
        self.changed("node", None)
        return out

    def remove_session(self, sid: str):
        """从画布移除整个会话（不会关闭终端里的会话）。"""
        ses = self.sessions.get(sid)
        if ses is None:
            return
        if ses.root in self.nodes:
            self.delete_subtree(ses.root)
        self.sessions.pop(sid, None)
        self.changed("session", None)

    def auto_position(self, parent: Optional[str]) -> tuple[float, float]:
        if parent is None or parent not in self.nodes:
            ys = [n.y for n in self.roots()]
            return 0.0, (max(ys) + 520 if ys else 0.0)
        p = self.nodes[parent]
        sibs = self.children(parent)
        x = p.x + 520
        y = (max(s.y for s in sibs) + 300) if sibs else p.y
        return x, y

    def delete_subtree(self, nid: str):
        # 终端历史可以比 Python 递归上限更长。按原来的子节点优先顺序通知监听者。
        kids = self.child_index()
        stack, seen, order = [nid], set(), []
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            order.append(current)
            stack.extend(kids.get(current, ()))
        for current in reversed(order):
            self.nodes.pop(current, None)
            self.changed("delete", current)

    # ---------- 划线 ----------
    def add_gloss(self, capture_id: str) -> Gloss:
        g = Gloss(new_id("gl"), capture_id)
        self.glosses[g.id] = g
        self.changed("gloss", g)
        return g

    def gloss_for_capture(self, capture_id: str) -> Optional[Gloss]:
        cands = [g for g in self.glosses.values() if g.capture_id == capture_id and g.status == "done"]
        return max(cands, key=lambda g: g.created) if cands else None

    def gloss_history(self) -> list[Gloss]:
        return sorted(self.glosses.values(), key=lambda g: (g.created, g.id), reverse=True)

    @staticmethod
    def gloss_haystack(g: Gloss) -> str:
        """供搜索的文本：日期（多种写法）+ 术语 + 一句话解释 + 已生成的解释 + 错误信息。"""
        lt = time.localtime(g.created)
        dates = " ".join(time.strftime(f, lt) for f in ("%Y-%m-%d %H:%M", "%Y/%m/%d", "%m-%d", "%m/%d",
                                                         "%Y年%m月%d日", "%-m月%-d日" if os.name != "nt" else "%#m月%#d日"))
        parts = [dates, g.error, g.status]
        for t in g.terms:
            parts += [t.text, t.brief, t.detail]
        return "\n".join(parts).lower()

    def search_glosses(self, query: str = "") -> list[Gloss]:
        """全部持久化的划线会话（新的在前）。query 按空格分词，每个词都要命中（不区分大小写）。
        不截断——分页由界面负责。"""
        words = [w for w in query.lower().split() if w]
        out = self.gloss_history()
        if words:
            out = [g for g in out if all(w in self.gloss_haystack(g) for w in words)]
        return out

    @staticmethod
    def pin_prompt(term_text: str) -> str:
        return f"「{term_text}」是什么意思？"

    def _legacy_brief(self, capture_id: str, text: str, node: Node) -> str:
        """旧版没有记录词义。优先用钉词时画的方框定位，其次用答案匹配。"""
        terms = [t for g in self.glosses.values() if g.capture_id == capture_id
                 for t in g.terms if t.text.strip() == text]
        strokes = node.attachments[0].strokes
        if strokes and strokes[0].points:
            for t in terms:
                if strokes[0].points[0] == [t.rect[0] - 3, t.rect[1] - 3]:
                    return t.brief.strip()
        for t in terms:
            if node.answer in (t.brief, t.detail):
                return t.brief.strip()
        return terms[0].brief.strip() if terms else ""

    def pinned_terms(self, capture_id: str) -> dict[tuple[str, str], Node]:
        """同一张图里的同形词可以有不同解释。用和解释缓存相同的语境识别。"""
        out = {}
        for n in self.nodes.values():
            if n.origin == "gloss" and n.attachments and n.attachments[0].capture_id == capture_id \
                    and n.prompt.startswith("「") and n.prompt.endswith("」是什么意思？"):
                text = n.prompt[1:-len("」是什么意思？")].strip()
                brief = n.meta.get("gloss_brief")
                if brief is None:
                    brief = self._legacy_brief(capture_id, text, n)
                out.setdefault((text, brief), n)
        return out

    def pinned_node(self, capture_id: str, term_text: str, brief: Optional[str] = None) -> Optional[Node]:
        pins = self.pinned_terms(capture_id)
        if brief is None:
            return next((n for (text, _), n in pins.items() if text == term_text.strip()), None)
        return pins.get((term_text.strip(), brief.strip()))

    def pinned_texts(self, capture_id: str) -> set:
        return {text for text, _ in self.pinned_terms(capture_id)}

    def pin_count(self, capture_id: str) -> int:
        return len(self.pinned_terms(capture_id))

    def pin_term(self, gloss: Gloss, term: Term, parent: Optional[str] = None) -> Node:
        """把一个划线术语钉到画布：变成一个普通的、已回答的问答节点，之后可以从它分叉。
        同一个词义再钉一次返回已有的节点。"""
        old = self.pinned_node(gloss.capture_id, term.text, term.brief)
        if old is not None:
            return old
        if parent and self.nodes.get(parent) is not None and self.nodes[parent].session_id:
            parent = None       # 钉词是一个普通的已回答节点：不会挂进 Agent 会话的链里
        ans = term.detail or term.brief
        n = self.add_node(parent, self.pin_prompt(term.text), [gloss.capture_id], DONE,
                          answer=ans, origin="gloss")
        n.meta["gloss_brief"] = term.brief.strip()
        # 在图上框出这个词，方便日后回看上下文
        x, y, w, h = term.rect
        pad = 3
        n.attachments[0].strokes.append(Stroke("#ffb020", 3, [[x - pad, y - pad], [x + w + pad, y - pad],
                                                             [x + w + pad, y + h + pad], [x - pad, y + h + pad],
                                                             [x - pad, y - pad]]))
        self.changed("node", n)
        return n
