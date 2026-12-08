"""本机已安装、已登录的 Claude Code CLI / Codex CLI —— 免 API Key 的多模态推理后端。

安全约束（每一条都在代码里落实，并有测试）：
- 只做"图文推理"：
  * Claude 的参数与运行时约束：
    - --tools ""：无内置工具；--strict-mcp-config + 空 --mcp-config：无 MCP。
    - 作用域 CLAUDE_SCOPE，检测与推理完全相同：
      --safe-mode（禁用 CLAUDE.md、已安装插件、hooks、skills、自定义命令与 agents）、
      --setting-sources user（只加载用户设置：有的机器登录凭据在那里；不加载 project/local，即不读项目指令），
      --settings {"disableAllHooks":true}（优先级最高，显式关闭 hooks）。
    - --disable-slash-commands、--permission-mode dontAsk、--no-session-persistence。
    - 启动事件里出现工具、MCP、skills、命令或非内置插件 -> 立即中止。
    - 用 --include-hook-events 观察 hook 事件：出现任何 hook 事件（例如组织策略强制的 hooks）-> 立即中止。
  * Codex：--sandbox read-only、approval_policy=never、--ignore-user-config、--ignore-rules、--ephemeral、
    web_search=disabled、mcp_servers={}、project_doc_max_bytes=0（不读 AGENTS.md），并对本机 CLI
    实际存在的 shell/exec/apps/hooks/plugins/browser/computer_use/image_generation/view_image/
    multi_agent 等特性逐一 --disable。Codex 没有"关闭全部工具"的开关，所以再加一道运行时约束：
    事件流里一旦出现命令执行、文件修改、MCP、联网搜索等工具事件 -> 立即终止进程并报错。
  * 工作目录是新建的空临时目录（无项目指令文件、无可读的项目文件），结束后删除。
- 用户输入只作为数据：提示词走 stdin；图片走 stdin（Claude stream-json）或临时 PNG 文件（Codex -i）。
  argv 里只有固定的开关、程序内置的系统提示和经过白名单校验的模型名，从不拼接用户文本。
- 子进程限时、可取消；超时、取消、工具事件、正常结束、程序退出时都会清理整个进程树（sdd/proctree.py：
  Windows 用挂起创建并先绑定的 Job Object，不兼容时降级为 taskkill；POSIX 用独立会话 + killpg）；
  临时材料在 finally 中清理。
- 不读取、不复制任何 token / 凭据文件；登录状态只通过 CLI 自己的 `auth status` / `login status` 查询。
- Windows 上只调用原生 .exe（不经 cmd.exe 执行 npm 的 .cmd 包装，避免参数被 shell 解释）。
"""
from __future__ import annotations

import base64
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import proctree
from .i18n import tr
IS_WIN = sys.platform == "win32"
KINDS = ("claude", "codex")
MODEL_RE = re.compile(r"^[A-Za-z0-9._:\-\[\]]{1,80}$")


class CliError(Exception):
    pass


# ============================================================================ 检测
@dataclass
class AgentInfo:
    kind: str
    path: str = ""
    version: str = ""
    logged_in: Optional[bool] = None      # None = 无法确定
    detail: str = ""                      # 给用户看的简短说明（不含任何凭据）
    candidates: list = field(default_factory=list)

    @property
    def usable(self) -> bool:
        return bool(self.path) and self.logged_in is True

    def label(self) -> str:
        name = {"claude": "Claude CLI", "codex": "Codex CLI"}[self.kind]
        if not self.path:
            return tr("agents.not_found").format(name=name)
        if self.logged_in is True:
            return tr("agents.signed_in").format(name=name, version=self.version)
        if self.logged_in is False:
            return tr("agents.not_signed_in").format(name=name, version=self.version, detail=self.detail)
        return tr("agents.unknown_status").format(name=name, version=self.version, detail=self.detail)


def candidate_paths(kind: str, env=None) -> list[str]:
    """PATH 之外的常见安装位置（桌面启动的程序 PATH 往往不同于终端）。"""
    env = env if env is not None else os.environ
    exe = kind + (".exe" if IS_WIN else "")
    out = []
    w = shutil.which(exe, path=env.get("PATH"))
    if w:
        out.append(w)
    home = env.get("USERPROFILE") or env.get("HOME") or os.path.expanduser("~")
    if IS_WIN:
        local = env.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
        if kind == "codex":
            out.append(os.path.join(local, "Programs", "OpenAI", "Codex", "bin", "codex.exe"))
        else:
            out.append(os.path.join(home, ".local", "bin", "claude.exe"))
            out.append(os.path.join(local, "Programs", "claude", "claude.exe"))
    else:
        for d in (os.path.join(home, ".local", "bin"), os.path.join(home, ".npm-global", "bin"),
                  os.path.join(home, ".claude", "local"), "/usr/local/bin", "/opt/homebrew/bin", "/usr/bin"):
            out.append(os.path.join(d, kind))
    seen, res = set(), []
    for p in out:
        key = os.path.normcase(os.path.abspath(p))
        if key not in seen:
            seen.add(key)
            res.append(p)
    return res


def _quick(argv, timeout=20, cwd=None) -> tuple[int, str]:
    """短命令（--version / auth status / features list）。同样绑定进程树，超时时整棵树一起清掉。"""
    proc = proctree.spawn(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          cwd=cwd or tempfile.gettempdir())
    with _RUNNING_LOCK:
        _RUNNING.add(proc)
    try:
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proctree.kill_tree(proc)
            proc.communicate()
            raise
        if getattr(proc, "sdd_job", None) is not None:   # 主进程已退出：清掉它遗留的后代
            proctree.kill_tree(proc, wait=1)
        dec = lambda b: (b or b"").decode("utf-8", "replace")
        return proc.returncode, dec(out) + "\n" + dec(err)
    finally:
        proctree.release(proc)
        with _RUNNING_LOCK:
            _RUNNING.discard(proc)


def detect(kind: str, env=None, timeout=20) -> AgentInfo:
    info = AgentInfo(kind)
    info.candidates = candidate_paths(kind, env)
    for p in info.candidates:
        if os.path.isfile(p) and os.access(p, os.X_OK):
            if IS_WIN and not p.lower().endswith(".exe"):
                continue
            info.path = p
            break
    if not info.path:
        info.detail = tr("agents.executable_not_found")
        return info
    try:
        rc, out = _quick([info.path, "--version"], timeout)
        m = re.search(r"\d+\.\d+(\.\d+)?", out)
        info.version = m.group(0) if m else ""
        if rc != 0:
            info.logged_in = None
            info.detail = tr("agents.version_failed_rc").format(rc=rc)
            return info
        if kind == "claude":
            rc, out = _quick([info.path] + CLAUDE_SCOPE + ["auth", "status", "--json"], timeout)   # 与推理同一作用域
            try:
                d = json.loads(out[out.find("{"): out.rfind("}") + 1])
                info.logged_in = bool(d.get("loggedIn"))
                method = d.get("authMethod") or d.get("apiProvider") or ""
                info.detail = str(method)[:40] if info.logged_in else tr("agents.run_claude_terminal_sign_first")
            except ValueError:
                info.logged_in = None
                info.detail = tr("agents.could_read_sign_status_rc").format(rc=rc)
        else:
            rc, out = _quick([info.path, "login", "status"], timeout)
            low = out.lower()
            if rc == 0 and "logged in" in low and "not logged in" not in low:
                info.logged_in = True
                info.detail = tr("agents.chatgpt_sign_in") if "chatgpt" in low else tr("agents.signed_in_2")
            else:
                info.logged_in = False
                info.detail = tr("agents.run_codex_login_terminal_first")
    except subprocess.TimeoutExpired:
        info.logged_in = None
        info.detail = tr("agents.detection_timed_out")
    except OSError as e:
        info.logged_in = None
        info.detail = tr("agents.could_not_run").format(error=e.strerror or e)
    return info


class Registry:
    """后台检测结果（线程安全）。GUI 永不等待它；推理线程在需要时最多等待片刻。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.infos: dict[str, AgentInfo] = {}
        self.running = False

    def detect_async(self, on_done: Optional[Callable[[dict], None]] = None, env=None):
        with self._lock:
            if self.running:
                return
            self.running = True
            self._done.clear()

        def run():
            _codex_features_cache.clear()     # CLI 可能已升级：重新读取特性列表
            res = {}
            for k in KINDS:
                try:
                    res[k] = detect(k, env)
                except Exception as e:  # 检测失败也要透明地报告
                    res[k] = AgentInfo(k, detail=tr("agents.detection_error").format(error=e))
            with self._lock:
                self.infos = res
                self.running = False
            self._done.set()
            if on_done:
                on_done(res)

        threading.Thread(target=run, name="sdd-detect-cli", daemon=True).start()

    def set(self, infos: dict):
        with self._lock:
            self.infos = dict(infos)
        self._done.set()

    def wait(self, timeout: float) -> dict:
        self._done.wait(timeout)
        with self._lock:
            return dict(self.infos)

    @property
    def done(self) -> bool:
        return self._done.is_set()

    def first_usable(self) -> Optional[AgentInfo]:
        with self._lock:
            for k in KINDS:
                i = self.infos.get(k)
                if i and i.usable:
                    return i
        return None


REGISTRY = Registry()


# ============================================================================ 进程
_RUNNING: set = set()
_RUNNING_LOCK = threading.Lock()


def kill_tree(proc: subprocess.Popen):
    """立即结束 proc 及其全部后代：Windows 用 Job Object，降级时用 taskkill；POSIX 用 killpg。见 proctree。"""
    try:
        proctree.kill_tree(proc)
    except Exception:
        pass


def kill_all():
    """应用退出时调用：不留下任何 CLI 子进程。"""
    with _RUNNING_LOCK:
        procs = list(_RUNNING)
    for p in procs:
        kill_tree(p)


def run_cli(argv: list, stdin_text: str, cwd: str, on_line: Callable[[str], None], timeout: float,
            cancel: Optional[Callable[[], bool]] = None) -> tuple[int, str]:
    """运行子进程：stdin 一次性写入后关闭；逐行回调 stdout；超时/取消即杀进程树。返回 (rc, stderr 尾部)。"""
    proc = proctree.spawn(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
    with _RUNNING_LOCK:
        _RUNNING.add(proc)
    q: queue.Queue = queue.Queue()
    err_buf: list = []

    def pump_out():
        for raw in proc.stdout:
            q.put(raw.decode("utf-8", "replace"))
        q.put(None)

    def pump_err():
        for raw in proc.stderr:
            err_buf.append(raw.decode("utf-8", "replace"))
            del err_buf[:-60]

    def feed():
        try:
            proc.stdin.write(stdin_text.encode("utf-8"))
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass

    for fn in (pump_out, pump_err, feed):
        threading.Thread(target=fn, daemon=True).start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancel and cancel():
                raise CliError(tr("agents.cancelled"))
            if time.monotonic() > deadline:
                raise CliError(tr("agents.timed_out_s").format(seconds=int(timeout)))
            try:
                line = q.get(timeout=0.1)
            except queue.Empty:
                continue
            if line is None:
                break
            on_line(line)
        try:   # 正常结束：等主进程退出，并清掉它遗留的后代
            rc = proctree.finish(proc, max(1.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise CliError(tr("agents.timed_out_s").format(seconds=int(timeout))) from None
        return rc, "".join(err_buf)[-1500:]
    except BaseException:      # 取消、超时、工具事件（on_line 抛出）、其它异常：整棵树立即结束
        kill_tree(proc)
        raise
    finally:
        if proc.poll() is None:
            kill_tree(proc)
        proctree.release(proc)
        with _RUNNING_LOCK:
            _RUNNING.discard(proc)


# ============================================================================ 提示构造
def _flatten(system: str, turns, for_codex: bool):
    """多轮对话 -> 一条用户消息。返回 (content_blocks, images)。
    content_blocks: [("text", str) | ("image", ChatImage)]；Codex 不能在文字间插图，用 [图片 k] 占位。"""
    blocks = []
    images = []
    multi = len(turns) > 1
    if for_codex:
        blocks.append(("text", tr("agents.system_notes") + "\n" + system + "\n"))
    for idx, (role, text, imgs) in enumerate(turns):
        last = idx == len(turns) - 1
        if multi:
            head = (tr("agents.user_current_question") if (role == "user" and last) else
                    (tr("agents.user") if role == "user" else tr("agents.assistant_s_earlier_answer")))
            blocks.append(("text", "\n" + head))
        for im in imgs:
            images.append(im)
            k = len(images)
            if for_codex:
                blocks.append(("text", tr("agents.image").format(k=k) + (f" {im.label}" if im.label else "")))
            else:
                if im.label:
                    blocks.append(("text", im.label))
                blocks.append(("image", im))
        blocks.append(("text", text or tr("agents.see_image")))
    if multi:
        blocks.append(("text", "\n" + tr("agents.answer_only_final_user_current")))
    if for_codex and images:
        blocks.insert(1, ("text", tr("agents.message_includes_images_attached_order").format(n=len(images))))
    return blocks, images


# ============================================================================ Claude CLI
# 检测与推理共用的"作用域"，两边必须完全一致，否则可能检测说已登录、推理却 Not logged in。
# 只加载 user 设置：有的机器登录凭据来自用户设置，setting-sources 为空就变成未登录。
# 不加载 project/local，所以不读项目指令与项目配置。
# safe-mode 关闭 CLAUDE.md、skills、已安装插件、hooks、MCP、自定义命令/agents；
# 再用优先级最高的 --settings 显式 disableAllHooks，作为第二重保险。
CLAUDE_SCOPE = ["--safe-mode", "--setting-sources", "user", "--settings", '{"disableAllHooks":true}']
CLAUDE_LOCKDOWN = ["--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
                   "--disable-slash-commands", "--no-session-persistence", "--permission-mode", "dontAsk",
                   "--include-hook-events"] + CLAUDE_SCOPE


def _builtin_plugin(p) -> bool:
    return isinstance(p, dict) and (p.get("path") == "builtin" or str(p.get("source", "")).endswith("@builtin"))


def claude_violation(init: dict) -> str:
    """init 事件里出现任何超出"纯图文推理"的能力时返回说明，否则返回空串。"""
    for key in ("tools", "mcp_servers", "skills", "slash_commands"):
        if init.get(key):
            return f"{key}={init.get(key)}"
    extra = [p.get("name") if isinstance(p, dict) else p for p in init.get("plugins") or [] if not _builtin_plugin(p)]
    if extra:
        return f"plugins={extra}"
    return ""


def claude_argv(path: str, system: str, model: str = "") -> list:
    argv = [path, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
            "--include-partial-messages"] + CLAUDE_LOCKDOWN + ["--system-prompt", system]
    if model:
        if not MODEL_RE.match(model):
            raise CliError(tr("agents.invalid_model_name").format(model=repr(model)))
        argv += ["--model", model]
    return argv


def claude_stdin(system: str, turns) -> str:
    blocks, _ = _flatten(system, turns, for_codex=False)
    content = []
    for kind, v in blocks:
        if kind == "text":
            if content and content[-1]["type"] == "text":
                content[-1]["text"] += "\n" + v
            else:
                content.append({"type": "text", "text": v})
        else:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                         "data": base64.b64encode(v.png).decode("ascii")}})
    return json.dumps({"type": "user", "message": {"role": "user", "content": content}}, ensure_ascii=False) + "\n"


def run_claude(path: str, system: str, turns, on_delta, model="", timeout=180.0, cancel=None) -> str:
    tmp = tempfile.mkdtemp(prefix="sdd-claude-")
    state = {"text": [], "final": None, "error": None, "init": False, "streamed": False}

    def on_line(line):
        line = line.strip()
        if not line.startswith("{"):
            return
        try:
            ev = json.loads(line)
        except ValueError:
            return
        t = ev.get("type")
        if t == "system" and ev.get("subtype") == "init":
            state["init"] = True
            bad = claude_violation(ev)
            if bad:
                raise CliError(tr("agents.claude_cli_could_disable_tools").format(bad=bad))
        elif t == "system" and "hook" in str(ev.get("subtype", "")):
            # hooks 已全部关闭。仍然出现 hook 事件，说明有关不掉的东西在运行，例如组织策略强制的 hooks
            raise CliError(tr("agents.claude_cli_ran_hook_aborted").format(
                hook=ev.get("hook_name") or ev.get("subtype")))
        elif t == "stream_event":
            e = ev.get("event") or {}
            if e.get("type") == "content_block_start" and (e.get("content_block") or {}).get("type") in (
                    "tool_use", "server_tool_use"):
                raise CliError(tr("agents.claude_cli_tried_call_tool"))
            if e.get("type") == "content_block_delta" and (e.get("delta") or {}).get("type") == "text_delta":
                s = e["delta"].get("text", "")
                state["text"].append(s)
                state["streamed"] = True
                on_delta(s)
        elif t == "assistant":
            for c in (ev.get("message") or {}).get("content") or []:
                if c.get("type") in ("tool_use", "server_tool_use"):
                    raise CliError(tr("agents.claude_cli_tried_call_tool"))
                if c.get("type") == "text" and not state["streamed"]:
                    state["text"].append(c.get("text", ""))
                    on_delta(c.get("text", ""))
        elif t == "result":
            if ev.get("is_error") or ev.get("subtype") != "success":
                state["error"] = str(ev.get("result") or ev.get("subtype") or tr("agents.failed"))[:500]
            else:
                state["final"] = ev.get("result")

    try:
        rc, err = run_cli(claude_argv(path, system, model), claude_stdin(system, turns), tmp, on_line, timeout,
                          cancel)
    finally:
        proctree.remove_tree(tmp)   # 只删本次新建的目录；Windows 上对共享冲突有界重试
    if state["error"]:
        raise CliError(tr("agents.claude_cli_error") + state["error"])
    if rc != 0:
        raise CliError(tr("agents.claude_cli_exit_code").format(rc=rc, err=err.strip()[-400:] or tr("agents.no_output")))
    if not state["init"]:
        raise CliError(tr("agents.claude_cli_did_output_expected"))
    text = "".join(state["text"])
    if state["final"] is not None and not text:
        text = state["final"]
        on_delta(text)
    return text


# ============================================================================ Codex CLI
CODEX_DISABLE = ["shell_tool", "unified_exec", "apps", "hooks", "plugins", "remote_plugin", "browser_use",
                 "browser_use_external", "in_app_browser", "computer_use", "code_mode_host", "image_generation",
                 "view_image", "multi_agent", "multi_agent_v2", "sleep_tool", "goals", "skill_search",
                 "tool_suggest", "memories", "standalone_web_search", "apply_patch_freeform"]
CODEX_FORBIDDEN_ITEMS = {"command_execution", "file_change", "mcp_tool_call", "web_search", "collab_tool_call",
                         "image_generation", "tool_call", "function_call", "custom_tool_call", "patch_apply",
                         "computer_call", "local_shell_call", "dynamic_tool_call"}
CODEX_ALLOWED_ITEMS = {"agent_message", "reasoning", "error", "todo_list"}

_codex_features_cache: dict = {}


def codex_features(path: str) -> set:
    """本机 Codex 实际认识的特性名（只 --disable 存在的，避免不同版本报错）。"""
    if path not in _codex_features_cache:
        try:
            rc, out = _quick([path, "features", "list"], 30)
            names = {ln.split()[0] for ln in out.splitlines() if ln.strip() and re.match(r"^[a-z0-9_]+\s", ln)}
        except Exception:
            names = set()
        _codex_features_cache[path] = names
    return _codex_features_cache[path]


def codex_argv(path: str, workdir: str, image_paths: list, model: str = "", effort: str = "",
               features: Optional[set] = None) -> list:
    argv = [path, "exec", "--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
            "--ignore-rules", "--sandbox", "read-only", "-C", workdir,
            "-c", 'approval_policy="never"', "-c", 'web_search="disabled"', "-c", "mcp_servers={}",
            "-c", "project_doc_max_bytes=0", "--color", "never"]
    if effort in ("minimal", "low", "medium", "high"):
        argv += ["-c", f'model_reasoning_effort="{effort}"']
    feats = features if features is not None else set(CODEX_DISABLE)
    for f in CODEX_DISABLE:
        if f in feats:
            argv += ["--disable", f]
    if model:
        if not MODEL_RE.match(model):
            raise CliError(tr("agents.invalid_model_name").format(model=repr(model)))
        argv += ["-m", model]
    for p in image_paths:
        argv += ["-i", p]
    argv.append("-")  # 提示词从 stdin 读
    return argv


def run_codex(path: str, system: str, turns, on_delta, model="", fast=False, timeout=240.0, cancel=None) -> str:
    tmp = tempfile.mkdtemp(prefix="sdd-codex-")
    try:
        work = os.path.join(tmp, "work")
        os.mkdir(work)
        blocks, images = _flatten(system, turns, for_codex=True)
        paths = []
        for i, im in enumerate(images, 1):
            p = os.path.join(tmp, f"image{i:02d}.png")
            with open(p, "wb") as f:
                f.write(im.png)
            paths.append(p)
        prompt = "\n".join(v for k, v in blocks if k == "text")
        state = {"msgs": [], "error": None, "fatal": None, "events": 0}

        def on_line(line):
            line = line.strip()
            if not line.startswith("{"):
                return
            try:
                ev = json.loads(line)
            except ValueError:
                return
            state["events"] += 1
            t = ev.get("type", "")
            item = ev.get("item") or {}
            it = item.get("type")
            if it and it not in CODEX_ALLOWED_ITEMS:
                raise CliError(tr("agents.codex_cli_tried_use_tool").format(item=it))
            if t == "item.completed" and it == "agent_message":
                s = item.get("text", "")
                state["msgs"].append(s)
                on_delta(s)
            elif t in ("turn.failed", "error"):
                e = ev.get("error") or {}
                msg = (e.get("message") if isinstance(e, dict) else str(e)) or ev.get("message") or t
                state["fatal" if t == "turn.failed" else "error"] = msg

        rc, err = run_cli(codex_argv(path, work, paths, model, "low" if fast else "medium", codex_features(path)),
                          prompt, tmp, on_line, timeout, cancel)
    finally:
        proctree.remove_tree(tmp)   # 只删本次新建的目录；Windows 上对共享冲突有界重试
    if state["fatal"] or (state["error"] and not state["msgs"]):
        raise CliError(tr("agents.codex_cli_error") + str(state["fatal"] or state["error"])[:500])
    if rc != 0:
        raise CliError(tr("agents.codex_cli_exit_code").format(rc=rc, err=err.strip()[-400:] or tr("agents.no_output")))
    if not state["events"]:
        raise CliError(tr("agents.codex_cli_did_output_expected"))
    return "\n\n".join(state["msgs"])
