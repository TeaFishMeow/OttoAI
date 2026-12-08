"""tmux / psmux（Windows 上的 tmux 兼容实现）后端。唯一执行 tmux/psmux 命令的地方。

安全约束（全部在这一层落实，界面层绕不过去）：
- 目标总是完全限定的 `=会话:窗口.窗格`，从不只用窗格 id（psmux 上不同会话的 %N 可能重复），
  也从不用"当前窗格"之类的隐式目标；解析结果还要和 list-panes 的输出逐项核对（verify_target）。
- 只提供"把一段文字放进输入框"和"按一次回车"这两种写操作；
  没有发送任意按键、没有 synchronize-panes、没有批量发送的接口。
  psmux 上"放文字"内部会用到 Ctrl+J（行间换行），以及空输入框上一次 Ctrl+J + 退格的能力探测（probe_newline）；
  这两个键只作用于 Agent 的输入框内容，不会做出任何选择或确认。
- 命令行参数是列表，不经过 shell。tmux 上用户文字通过临时文件 load-buffer；psmux 上 paste-buffer 不可用
  （Windows 实测返回 1），改用 send-keys -l（字面输入，文字是 argv 里的一项）。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from typing import Optional
from .i18n import tr


IS_WIN = sys.platform == "win32"
NAME_RE = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")       # 会话名：不含 : . 空格（避免目标解析歧义）
FMT = "\t".join(["#{session_name}", "#{window_index}", "#{pane_index}", "#{pane_id}", "#{pane_pid}",
                 "#{pane_current_command}", "#{pane_dead}", "#{pane_active}", "#{window_name}",
                 "#{pane_width}", "#{pane_height}", "#{pane_current_path}"])
# psmux 的已知安装位置（协作者机器上的便携版位置也放在这里，找不到就跳过）
PSMUX_CANDIDATES = [r"D:\new-agentomy\latest\psmux-3.4.0\psmux.exe"]
NO_WINDOW = 0x08000000 if IS_WIN else 0
NEW_CONSOLE = 0x00000010 if IS_WIN else 0


class MuxError(Exception):
    pass


_NESTED_RE = re.compile(r"^(TMUX|TMUX_PANE|PSMUX_\w*(SESSION|PANE|TARGET|WINDOW|CLIENT)\w*)$", re.I)


def clean_env(environ, keep_no_color: bool = None) -> dict:
    """去掉 tmux / psmux 的"当前会话"标记（TMUX、TMUX_PANE、PSMUX_SESSION、PSMUX_TARGET_SESSION……），
    以及启动器带进来的"关掉颜色"的变量（NO_COLOR、TERM=dumb、FORCE_COLOR=0）：
    Windows 实测启动器进程带着 NO_COLOR=1、TERM=dumb，它们经由本程序进到 psmux 服务器和外部终端，
    窗格里的 Claude / Codex 和外部终端于是全是黑白。用户自己设了 NO_COLOR 时保留（见 user_wants_no_color）。"""
    if keep_no_color is None:
        keep_no_color = user_wants_no_color()
    out = {}
    for k, v in environ.items():
        if _NESTED_RE.match(k):
            continue
        if not keep_no_color and _color_off(k, v):
            continue
        out[k] = v
    return out


def _color_off(k: str, v: str) -> bool:
    ku = k.upper()
    return ku == "NO_COLOR" or (ku == "TERM" and v.strip().lower() == "dumb") or \
        (ku == "FORCE_COLOR" and v.strip().lower() in ("0", "false"))


def user_wants_no_color() -> bool:
    """用户是否自己要求不要颜色：SDD_KEEP_NO_COLOR=1，或（Windows）用户/系统环境变量里设了 NO_COLOR。
    启动器临时带进来的 NO_COLOR 不算（Windows 回执：用户/系统环境里都没有 NO_COLOR，启动器进程里却有）。"""
    if os.environ.get("SDD_KEEP_NO_COLOR", "").strip() not in ("", "0"):
        return True
    if not IS_WIN:
        return False
    try:
        import winreg
        for root, sub in ((winreg.HKEY_CURRENT_USER, r"Environment"),
                          (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment")):
            try:
                with winreg.OpenKey(root, sub) as h:
                    v, _t = winreg.QueryValueEx(h, "NO_COLOR")
                    if str(v).strip():
                        return True
            except OSError:
                continue
    except ImportError:
        pass
    return False


@dataclass
class PaneInfo:
    session: str
    window: str
    pane: str
    pane_id: str
    pid: int
    command: str
    dead: bool
    active: bool
    window_name: str = ""
    width: int = 0
    height: int = 0
    path: str = ""

    @property
    def target(self) -> str:
        return f"{self.session}:{self.window}.{self.pane}"

    def label(self) -> str:
        return tr("mux.window").format(target=self.target, pane_id=self.pane_id, command=self.command or '?', window=self.window_name)


def find_exe(kind: str = "", override: str = "") -> tuple:
    """返回 (backend, exe)。override：用户在设置里指定的路径。"""
    if override:
        base = os.path.basename(override).lower()
        return ("psmux" if "psmux" in base else "tmux"), override
    if IS_WIN:
        for name in ("psmux.exe", "tmux.exe"):
            w = shutil.which(name)
            if w:
                return ("psmux" if name.startswith("psmux") else "tmux"), w
        for p in PSMUX_CANDIDATES:
            if os.path.isfile(p):
                return "psmux", p
        return "psmux", ""
    w = shutil.which("tmux")
    return "tmux", w or ""


class Mux:
    def __init__(self, backend: str = "tmux", exe: str = "", socket: str = "", timeout: float = 8.0):
        self.backend = backend
        self.exe = exe
        self.socket = socket
        self.timeout = timeout

    # ------------------------------------------------------------ 基础
    @classmethod
    def for_session(cls, ses, override: str = ""):
        backend, exe = find_exe(ses.backend, override)
        return cls(ses.backend or backend, exe, ses.socket)

    @property
    def available(self) -> bool:
        return bool(self.exe) and os.path.isfile(self.exe)

    def argv(self, *args) -> list:
        out = [self.exe]
        if self.socket:
            out += ["-L", self.socket]
        return out + [str(a) for a in args]

    def env(self) -> dict:
        """子进程环境：去掉"我在某个 tmux/psmux 会话里"的标记。
        本程序可能是从 tmux/psmux 的窗格里启动的：带着这些变量时，命令可能默认落到"当前"会话，
        attach 会被当成嵌套而不接上（Windows 实测：父环境带 TMUX / TMUX_PANE / PSMUX_SESSION /
        PSMUX_TARGET_SESSION 时，新控制台和 wt 都没有增加客户端；去掉后新控制台正常接上）。"""
        return clean_env(os.environ)

    def run(self, *args, timeout: float = None) -> str:
        if not self.available:
            raise MuxError(tr("mux.could_not_find").format(backend=self.backend, exe=self.exe or tr("mux.not_installed")))
        try:
            r = subprocess.run(self.argv(*args), capture_output=True, timeout=timeout or self.timeout,
                               env=self.env(), stdin=subprocess.DEVNULL, creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            raise MuxError(tr("mux.did_not_respond").format(backend=self.backend, cmd=args[0]))
        except OSError as e:
            raise MuxError(tr("mux.could_not_run").format(backend=self.backend, err=e))
        out = r.stdout.decode("utf-8", "replace")
        if r.returncode != 0:
            err = (r.stderr.decode("utf-8", "replace") or out).strip()
            raise MuxError(err or tr("mux.failed").format(cmd=args[0], rc=r.returncode))
        return out

    def exact(self, session: str) -> str:
        """精确匹配会话名（tmux 的 = 前缀：不做前缀/通配匹配）。"""
        return "=" + session

    def qualified(self, session: str, window: str, pane: str) -> str:
        return f"{self.exact(session)}:{window}.{pane}"

    # ------------------------------------------------------------ 查询
    def list_sessions(self) -> list:
        try:
            out = self.run("list-sessions", "-F", "#{session_name}")
        except MuxError as e:
            if re.search(r"no server|no sessions|error connecting|failed to connect", str(e), re.I):
                return []
            raise
        return [s for s in out.splitlines() if s.strip()]

    def has_session(self, session: str) -> bool:
        if self.backend == "psmux":
            try:
                self.run("has-session", "-t", self.exact(session))
                return True
            except MuxError:
                # A transient server error should not invalidate a pane that still exists.
                return session in self.list_sessions()
        return session in self.list_sessions()

    def list_panes(self, session: str) -> list:
        out = self.run("list-panes", "-s", "-t", self.exact(session), "-F", FMT)
        panes = []
        for ln in out.splitlines():
            f = ln.split("\t")
            if len(f) < 9:
                continue
            f += [""] * (12 - len(f))
            try:
                pid = int(f[4] or 0)
            except ValueError:
                pid = 0
            panes.append(PaneInfo(f[0], f[1], f[2], f[3], pid, f[5], f[6] == "1", f[7] == "1", f[8],
                                  int(f[9] or 0) if f[9].isdigit() else 0, int(f[10] or 0) if f[10].isdigit() else 0,
                                  f[11]))
        # 只信任确实属于这个会话的窗格（有的实现会把 -s 理解成全部会话）
        return [p for p in panes if p.session == session]

    def verify_target(self, session: str, window: str, pane: str, pane_id: str) -> PaneInfo:
        """重新解析目标并逐项核对。任何一项对不上都抛 MuxError，绝不猜。"""
        panes = self.list_panes(session)
        hits = [p for p in panes if p.window == str(window) and p.pane == str(pane)]
        if not hits:
            raise MuxError(tr("mux.session_no_longer_has_pane").format(session=session, target=f"{window}.{pane}"))
        if len(hits) > 1:
            raise MuxError(tr("mux.session_has_several_panes_named").format(session=session, target=f"{window}.{pane}"))
        p = hits[0]
        if pane_id and p.pane_id != pane_id:
            raise MuxError(tr("mux.pane_was_replaced_another_please").format(target=f"{window}.{pane}"))
        same_id = [q for q in panes if pane_id and q.pane_id == pane_id]
        if len(same_id) > 1:
            raise MuxError(tr("mux.session_has_duplicate_pane_id").format(session=session, pane_id=pane_id))
        return p

    def capture(self, p: PaneInfo, lines: int = 2000, escapes: bool = True) -> str:
        args = ["capture-pane", "-p", "-J", "-S", f"-{int(lines)}", "-t", self.qualified(p.session, p.window, p.pane)]
        if escapes:
            args.insert(2, "-e")
        return self.run(*args)

    def cursor(self, p: PaneInfo):
        """窗格里的光标 (x, y)；拿不到返回 None。用来区分丢了颜色的占位提示和用户敲的字（见 agentscreen）。"""
        try:
            out = self.run("display-message", "-p", "-t", self.qualified(p.session, p.window, p.pane),
                           "#{cursor_x},#{cursor_y}").strip()
            x, y = out.split(",")[:2]
            return int(x), int(y)
        except (MuxError, ValueError):
            return None

    def in_mode(self, p: PaneInfo) -> bool:
        """用户是不是正在这个窗格里滚动查看（tmux/psmux 的复制模式）。
        复制模式下按键交给复制模式而不是 Agent：此时按回车只会选中文字，问题就停在输入框里没发出去。
        只读查询；查不到（旧版 psmux 不认这个格式）当作不在滚动。"""
        try:
            out = self.run("display-message", "-p", "-t", self.qualified(p.session, p.window, p.pane),
                           "#{pane_in_mode}").strip()
        except MuxError:
            return False
        return out == "1"

    # ------------------------------------------------------------ 写（只有两种）
    _buf_seq = 0
    _buf_lock = threading.Lock()

    LINE_MARK = " ⏎ "         # 没法安全输入换行时，换行处的可见标记（不是悄悄删掉）
    NEWLINE_KEY = "C-j"       # Claude Code 与 Codex 的输入框里 Ctrl+J = 换行（不提交）

    @classmethod
    def one_line(cls, text: str) -> str:
        """psmux 输入的兜底：多行压成一行，换行处留一个可见的 ⏎（换行在 send-keys 里等于回车，会提前提交）。"""
        flat = cls.LINE_MARK.join(ln.strip() for ln in (text or "").strip().splitlines())
        return re.sub(r"⏎\s+⏎", "⏎ ⏎", flat)

    def _literal(self, p: PaneInfo, s: str):
        # 实测可用的形式就是 `send-keys -l -t 目标 文字`；不确定 psmux 认不认 `--`，
        # 所以不加，改为保证文字不以 - 开头（否则会被当成选项）
        if s:
            self.run("send-keys", "-l", "-t", self.qualified(p.session, p.window, p.pane),
                     (" " + s) if s.startswith("-") else s)

    def probe_newline(self, p: PaneInfo, settle: float = 0.4) -> Optional[bool]:
        """psmux 上能否用 Ctrl+J 在输入框里换行？**只在输入框为空、Agent 空闲时调用**。
        按一次 Ctrl+J：光标下移一行 = 换行成功，随即按一次退格删掉它（输入框回到原样）；
        光标不动 = 不支持（空输入框上即使被当成回车，Claude / Codex 也什么都不做）。
        返回 True / False；拿不到光标返回 None（当作不支持）。"""
        import time
        before = self.cursor(p)
        if before is None:
            return None
        self.run("send-keys", "-t", self.qualified(p.session, p.window, p.pane), self.NEWLINE_KEY)
        time.sleep(settle)
        after = self.cursor(p)
        if after is None or after == before:
            return False
        ok = after[1] == before[1] + 1
        self.run("send-keys", "-t", self.qualified(p.session, p.window, p.pane), "BSpace")
        time.sleep(settle)
        return ok

    def paste(self, p: PaneInfo, text: str, newline: bool = False) -> str:
        """把文字放进该窗格的输入框（不提交）。返回实际放进去的文字。
        - tmux：load-buffer + paste-buffer -p（括号粘贴），多行文字不会被当成多次回车；
        - psmux：Windows 实测 paste-buffer -p -d 返回 1，所以逐行 send-keys -l（按字面输入）。
          newline=True（已用 probe_newline 确认过 Ctrl+J 是换行）时行与行之间按 Ctrl+J，换行原样保留；
          否则压成一行，换行处留 ⏎。文字始终是 argv 里的一项，不经过 shell。"""
        if self.backend == "psmux":
            lines = (text or "").strip().replace("\r\n", "\n").split("\n")
            if not newline or len(lines) == 1:
                flat = self.one_line(text)
                self._literal(p, flat)
                return flat
            for i, ln in enumerate(lines):
                if i:
                    self.run("send-keys", "-t", self.qualified(p.session, p.window, p.pane), self.NEWLINE_KEY)
                self._literal(p, ln.rstrip())
            return "\n".join(ln.rstrip() for ln in lines)
        with Mux._buf_lock:
            Mux._buf_seq += 1
            name = f"sdd-{os.getpid()}-{Mux._buf_seq}"
        fd, path = tempfile.mkstemp(prefix="sdd-paste-", suffix=".txt")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(text.encode("utf-8"))
            self.run("load-buffer", "-b", name, path)
            self.run("paste-buffer", "-p", "-d", "-b", name, "-t", self.qualified(p.session, p.window, p.pane))
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
        return text

    def paste_whole(self, p: PaneInfo, text: str) -> str:
        """一次调用把整段文字放进输入框（不提交）——Agent 忙的时候插话只能用这种：
        逐字输入的过程中终端里如果冒出确认框，后面的字可能被当成选择。
        - tmux：括号粘贴（paste）；
        - psmux：`send-paste -t 窗格 <UTF-8 的 Base64>`（Windows 实测 psmux 3.4.0 接受，虽然 list-commands 里没有）。
          多行压成一行（换行处留 ⏎）：不确定 send-paste 里的换行会不会被当成回车提前提交。
          不支持就报 MuxError，此时什么都没有输入（不会退回逐字输入）。返回实际放进去的文字。"""
        if self.backend != "psmux":
            return self.paste(p, text)
        import base64
        flat = self.one_line(text)
        self.run("send-paste", "-t", self.qualified(p.session, p.window, p.pane),
                 base64.b64encode(flat.encode("utf-8")).decode("ascii"))
        return flat

    def submit(self, p: PaneInfo):
        """按一次回车（提交输入框里的内容）。"""
        self.run("send-keys", "-t", self.qualified(p.session, p.window, p.pane), "Enter")

    # ------------------------------------------------------------ 会话
    def new_session(self, name: str, workdir: str, command: list, width: int = 160, height: int = 48) -> PaneInfo:
        if not NAME_RE.match(name):
            raise MuxError(tr("mux.session_names_may_only_use"))
        if self.has_session(name):
            raise MuxError(tr("mux.a_session_named_already_exists").format(name=name))
        if not os.path.isdir(workdir):
            raise MuxError(tr("mux.working_directory_does_not_exist").format(directory=workdir))
        env_args = self.pane_color_args()
        self.run("new-session", "-d", "-s", name, "-c", workdir, "-x", width, "-y", height, *env_args, *command)
        panes = self.list_panes(name)
        if len(panes) != 1:
            raise MuxError(tr("mux.new_session_has_wrong_number").format(name=name, n=len(panes)))
        return panes[0]

    def pane_color_args(self) -> list:
        """只覆盖本次创建或恢复的进程，已运行的其他会话使用自己的环境。"""
        if user_wants_no_color():
            return []
        return ["-e", "NO_COLOR=", "-e", "COLORTERM=truecolor", "-e", "FORCE_COLOR=3"]

    def respawn(self, p: PaneInfo, workdir: str, command: list):
        """在同一个窗格里结束现在的程序，换成 command（新进程用清理过的服务器环境）。只在用户确认后调用。"""
        args = ["respawn-pane", "-k", "-t", self.qualified(p.session, p.window, p.pane)]
        if workdir and os.path.isdir(workdir):
            args += ["-c", workdir]
        args += self.pane_color_args()
        if self.backend == "psmux":
            self.run(*args, subprocess.list2cmdline(command))
        else:
            self.run(*args, *command)

    def attach_argv(self, session: str) -> list:
        return self.argv("attach-session", "-t", self.exact(session))

    def attached_count(self, session: str) -> Optional[int]:
        """这个会话当前接着几个客户端（终端）；查不到返回 None。"""
        try:
            if self.backend == "psmux":
                # psmux 3.4 的 session_attached 只表示是否有人连接。
                clients = self.run("list-clients", "-t", self.exact(session),
                                   "-F", "#{client_session}\t#{client_pid}")
                return len({pid for line in clients.splitlines()
                            for name, sep, pid in [line.partition("\t")] if sep and name == session and pid})
            out = self.run("list-sessions", "-F", "#{session_name}\t#{session_attached}")
        except MuxError:
            return None
        for ln in out.splitlines():
            name, _, n = ln.partition("\t")
            if name == session:
                try:
                    return int(n.strip() or 0)
                except ValueError:
                    return None
        return None

    def attach_command(self, session: str) -> str:
        """给用户手动复制的命令（只用于显示）。"""
        return subprocess.list2cmdline(self.attach_argv(session)) if IS_WIN else \
            " ".join("'" + a.replace("'", "'\\''") + "'" if re.search(r"[^\w@%+=:,./-]", a) else a
                     for a in self.attach_argv(session))


# ================================================================================ 进程核对
AGENT_NAMES = {"claude": "claude", "codex": "codex"}
AGENT_CMDLINE = {"claude": re.compile(r"(@anthropic-ai[/\\]claude-code|[/\\]claude(\.exe|\.js|\.cmd)?(\s|$))", re.I),
                 "codex": re.compile(r"(@openai[/\\]codex|[/\\]codex(\.exe|\.js|\.cmd)?(\s|$)|codex-cli)", re.I)}


def _proc_table() -> dict:
    """{pid: (ppid, 名字, 命令行)}。Linux 读 /proc；Windows 用 Toolhelp 快照；其他平台返回空。"""
    out = {}
    if sys.platform.startswith("linux"):
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                with open(f"/proc/{d}/stat", "rb") as f:
                    st = f.read().decode("utf-8", "replace")
                name = st[st.find("(") + 1:st.rfind(")")]
                ppid = int(st[st.rfind(")") + 2:].split()[1])
                with open(f"/proc/{d}/cmdline", "rb") as f:
                    cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace")
                out[int(d)] = (ppid, name, cmd)
            except (OSError, ValueError, IndexError):
                continue
    elif IS_WIN:
        try:
            out = _win_proc_table()
        except Exception:      # noqa
            out = {}
    return out


def _win_proc_table() -> dict:
    import ctypes
    from ctypes import wintypes as w

    class PE(ctypes.Structure):
        _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ProcessID", w.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", w.DWORD), ("cntThreads", w.DWORD),
                    ("th32ParentProcessID", w.DWORD), ("pcPriClassBase", ctypes.c_long), ("dwFlags", w.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.Process32FirstW.argtypes = [w.HANDLE, ctypes.POINTER(PE)]
    k.Process32FirstW.restype = w.BOOL
    k.Process32NextW.argtypes = [w.HANDLE, ctypes.POINTER(PE)]
    k.Process32NextW.restype = w.BOOL
    k.CloseHandle.argtypes = [w.HANDLE]
    snap = k.CreateToolhelp32Snapshot(0x2, 0)
    if not snap or snap == w.HANDLE(-1).value:
        return {}
    out = {}
    try:
        e = PE()
        e.dwSize = ctypes.sizeof(PE)
        ok = k.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            out[int(e.th32ProcessID)] = (int(e.th32ParentProcessID), e.szExeFile, e.szExeFile)
            ok = k.Process32NextW(snap, ctypes.byref(e))
    finally:
        k.CloseHandle(snap)
    return out


def _base(name: str) -> str:
    n = os.path.basename(name or "").lower()
    return n[:-4] if n.endswith(".exe") else n


def classify_process(name: str, cmdline: str) -> str:
    b = _base(name)
    for kind, want in AGENT_NAMES.items():
        if b == want:
            return kind
    if b in ("node", "bun", "deno"):
        for kind, rx in AGENT_CMDLINE.items():
            if rx.search(cmdline or ""):
                return kind
    return ""


def process_started(pid: int) -> str:
    """进程的启动时间（不透明字符串，只用来比较"还是不是同一个进程"——PID 会被复用）。拿不到返回空串。"""
    if not pid:
        return ""
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                st = f.read().decode("utf-8", "replace")
            return "lnx:" + st[st.rfind(")") + 2:].split()[19]          # 第 22 项 starttime
        except (OSError, IndexError):
            return ""
    if IS_WIN:
        try:
            import ctypes
            from ctypes import wintypes as w
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
            k.OpenProcess.restype = w.HANDLE
            k.GetProcessTimes.argtypes = [w.HANDLE] + [ctypes.POINTER(w.FILETIME)] * 4
            k.GetProcessTimes.restype = w.BOOL
            k.CloseHandle.argtypes = [w.HANDLE]
            h = k.OpenProcess(0x1000, False, int(pid))                 # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                return ""
            try:
                c, e, kt, ut = w.FILETIME(), w.FILETIME(), w.FILETIME(), w.FILETIME()
                if not k.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(kt), ctypes.byref(ut)):
                    return ""
                return f"win:{(c.dwHighDateTime << 32) | c.dwLowDateTime}"
            finally:
                k.CloseHandle(h)
        except Exception:      # noqa
            return ""
    return ""


def agent_process(p: PaneInfo, table: Optional[dict] = None) -> tuple:
    """窗格里的 Agent 进程。返回 (kind, pid, 依据)；kind 为空 = 没找到（pid 为 0）。
    依据进程树（窗格的进程及其后代，按层次从近到远，取最靠近窗格的那一个），不看屏幕内容：屏幕上的字谁都可以打出来。"""
    if p.dead:
        return "", 0, tr("mux.the_pane_has_exited")
    direct = classify_process(p.command, "")
    table = table if table is not None else _proc_table()
    if p.pid and table:
        kids = {}
        for pid, (ppid, _n, _c) in table.items():
            kids.setdefault(ppid, []).append(pid)
        level, seen = [p.pid], set()
        while level:
            nxt = []
            for x in sorted(level):
                if x in seen:
                    continue
                seen.add(x)
                if x in table:
                    k = classify_process(table[x][1], table[x][2])
                    if k:
                        return k, x, tr("mux.process_pid").format(name=table[x][1], pid=x)
                nxt += kids.get(x, [])
            level = nxt
        if direct:
            return direct, 0, tr("mux.current_command").format(cmd=p.command)
        return "", 0, tr("mux.pane_running_claude_codex").format(cmd=p.command or tr('mux.unknown'))
    if direct:
        return direct, 0, tr("mux.current_command").format(cmd=p.command)
    return "", 0, tr("mux.pane_running_claude_codex").format(cmd=p.command or tr('mux.unknown'))


def agent_identity(p: PaneInfo, table: Optional[dict] = None) -> dict:
    """{"kind", "pid", "started", "why"}：用来判断"还是不是画布接入时的那个 Agent 进程"。"""
    kind, pid, why = agent_process(p, table)
    return {"kind": kind, "pid": pid, "started": process_started(pid), "why": why}


def pane_agent(p: PaneInfo, table: Optional[dict] = None) -> tuple:
    """这个窗格里是否真的在运行 Claude / Codex？返回 (kind, 依据)。kind 为空 = 没找到。"""
    kind, _pid, why = agent_process(p, table)
    return kind, why


# ================================================================================ 外部终端
def terminal_candidates(mux: Mux, session: str) -> list:
    """能打开外部终端并 attach 到**同一个**会话的几种方式，按优先级排列。每项是完整 argv（不经过 shell）。
    Windows Terminal 为这一个窗口选择配色，普通文字也能和默认黑白控制台区分。"""
    attach = mux.attach_argv(session)
    custom = os.environ.get("SDD_TERMINAL", "")
    if custom:                       # 例如 "wezterm start --"；测试里用它换成可观察的"终端"
        return [custom.split() + attach]
    if IS_WIN:
        wt = shutil.which("wt.exe") or shutil.which("wt")
        if wt and not any(";" in arg for arg in attach):
            tab = [wt, "-w", "new", "new-tab", "--suppressApplicationTitle",
                   "--title", tr("mux.shuodedaoli").format(session=session)]
            if not user_wants_no_color():
                tab += ["--colorScheme", "Solarized Dark", "--tabColor", "#268b87"]
            return [tab + attach, attach]
        return [attach]
    if sys.platform == "darwin":
        script = " ".join("'" + a.replace("'", "'\\''") + "'" for a in attach)
        return [["osascript", "-e", f'tell application "Terminal" to do script "{script}"']]
    out = []
    for term, pre in (("x-terminal-emulator", ["-e"]), ("gnome-terminal", ["--"]), ("konsole", ["-e"]),
                      ("kitty", []), ("alacritty", ["-e"]), ("wezterm", ["start", "--"]), ("xterm", ["-e"])):
        w = shutil.which(term)
        if w:
            out.append([w] + pre + attach)
    return out


def terminal_argv(mux: Mux, session: str) -> list:
    c = terminal_candidates(mux, session)
    if not c:
        raise MuxError(tr("mux.usable_terminal_program_found_you"))
    return c[0]


def _launch(mux: Mux, argv: list):
    env = mux.env()
    if IS_WIN and argv and argv[0] == mux.exe:
        subprocess.Popen(argv, env=env, creationflags=NEW_CONSOLE, close_fds=True)
    else:
        subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=not IS_WIN, close_fds=True)


def open_terminal(mux: Mux, session: str, verify: float = 4.0, poll: float = 0.25) -> dict:
    """打开外部终端并**确认它真的接上了会话**（会话的 session_attached 变多），而不是只看启动命令的返回码。
    一种方式没接上就试下一种。返回 {"ok": True/False/None, "argv": 最后一次用的 argv, "tried": [...], "command": 手动命令}；
    ok=None 表示查不到接入数（无法确认）。会阻塞最多 verify × 方式数 秒：请在工作线程里调用。"""
    import time
    cands = terminal_candidates(mux, session)
    res = {"ok": False, "argv": [], "tried": [], "command": mux.attach_command(session)}
    before = mux.attached_count(session)
    for argv in cands:
        res["argv"] = argv
        try:
            _launch(mux, argv)
        except OSError as e:
            res["tried"].append((argv[0], tr("mux.failed_to_start").format(err=e)))
            continue
        if before is None:
            res["ok"] = None
            res["tried"].append((argv[0], tr("mux.started_cannot_check_whether_attached")))
            return res
        t0 = time.time()
        while time.time() - t0 < verify:
            n = mux.attached_count(session)
            if n is not None and n > before:
                res["ok"] = True
                res["tried"].append((argv[0], tr("mux.attached")))
                return res
            time.sleep(poll)
        res["tried"].append((argv[0], tr("mux.did_attach_session_within_s").format(n=f"{verify:.0f}")))
    return res
