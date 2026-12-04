"""假的 claude / codex（测试用）。按真实 CLI 的协议说话，并把收到的一切记录下来。

跨平台：make_fake(dir, kind) 生成一个真正可执行的文件。
  POSIX   带 shebang 的脚本
  Windows 真正的 .exe。产品按设计只执行 .exe，所以用 pip/distlib 自带的原生 t64.exe 启动器，
          格式为 启动器 + "#!python路径" + zip(__main__.py)，不需要 C 编译器。
          启动器来源依次是：pip._vendor.distlib → distlib → 基础解释器的 pip → ensurepip 自带的 pip wheel。
          都找不到时，用系统自带的 csc.exe 编译一个薄启动器。
无论哪种方式，产品都是用 subprocess 真实运行它。

行为由环境变量控制：
  FAKE_CLI_LOG        记录目录（argv、cwd、stdin、收到的图片）
  FAKE_CLI_MODE       ok | orphan | tools_init | plugins_init | skills_init | tool_use | managed_hook | command | hang
                      | error | garbage | exit1 | slow_version
  FAKE_LOGGED_IN      1/0
  FAKE_AUTH_SOURCE    claude 的登录凭据来自哪里：user（默认，模拟 Windows 实测：凭据在用户设置里，
                      --setting-sources "" 时就会 Not logged in）| any（不依赖设置）
  FAKE_USER_HOOK      1 = 用户设置里配了 hook；只有没被 --safe-mode / disableAllHooks 关掉时才会"运行"
  FAKE_FEATURES       逗号分隔：codex features list 列出的特性名
"""
import base64
import glob
import hashlib
import io
import json
import os
import subprocess
import sys
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))


# ============================================================================ 生成可执行文件
def _main_py(kind: str) -> str:
    return f"import sys\nsys.path.insert(0, {HERE!r})\nimport fake_cli\nfake_cli.main({kind!r})\n"


def find_distlib_launcher() -> bytes:
    """返回 distlib 的 Windows 控制台启动器字节（t64.exe / t64-arm.exe），找不到返回 b""。"""
    import platform
    name = "t64-arm.exe" if platform.machine().lower() in ("arm64", "aarch64") else "t64.exe"
    dirs = []
    for mod in ("pip._vendor.distlib", "distlib"):
        try:
            m = __import__(mod, fromlist=["x"])
            dirs.append(os.path.dirname(m.__file__))
        except Exception:
            pass
    for base in {sys.base_prefix, sys.prefix}:
        dirs += glob.glob(os.path.join(base, "Lib", "site-packages", "pip", "_vendor", "distlib"))
        dirs += glob.glob(os.path.join(base, "lib", "python3*", "site-packages", "pip", "_vendor", "distlib"))
    for d in dirs:
        p = os.path.join(d, name)
        if os.path.isfile(p):
            with open(p, "rb") as f:
                return f.read()
    try:  # ensurepip 自带的 pip wheel（任何标准 CPython 都有）
        import ensurepip
        for whl in glob.glob(os.path.join(os.path.dirname(ensurepip.__file__), "_bundled", "pip-*.whl")):
            with zipfile.ZipFile(whl) as z:
                member = f"pip/_vendor/distlib/{name}"
                if member in z.namelist():
                    return z.read(member)
    except Exception:
        pass
    return b""


def launcher_payload(launcher: bytes, kind: str, python: str = sys.executable) -> bytes:
    """distlib 的格式：启动器 + shebang + zip(__main__.py)。启动器会执行 python <自身路径> 参数…，
    Python 把这个文件当作 zip 应用运行（zip 前面的字节会被忽略）。"""
    exe = f'"{python}"' if " " in python else python
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("__main__.py", _main_py(kind))
    return launcher + b"#!" + exe.encode("utf-8") + b"\n" + buf.getvalue()


_CSC_SRC = r'''
using System; using System.Diagnostics; using System.Text;
class L {
  static string Q(string a) {
    if (a.Length > 0 && a.IndexOfAny(new[] {' ', '\t', '"'}) < 0) return a;
    var sb = new StringBuilder("\""); int bs = 0;
    foreach (char ch in a) {
      if (ch == '\\') { bs++; continue; }
      if (ch == '"') { sb.Append('\\', bs * 2 + 1); sb.Append('"'); bs = 0; continue; }
      sb.Append('\\', bs); bs = 0; sb.Append(ch);
    }
    sb.Append('\\', bs * 2); sb.Append('"'); return sb.ToString();
  }
  static int Main(string[] args) {
    var sb = new StringBuilder(Q(@"__SCRIPT__"));
    foreach (var a in args) sb.Append(' ').Append(Q(a));
    var psi = new ProcessStartInfo(@"__PYTHON__", sb.ToString()); psi.UseShellExecute = false;
    var p = Process.Start(psi); p.WaitForExit(); return p.ExitCode;
  }
}
'''


def _csc_exe(target: str, kind: str):
    csc = None
    for fw in ("Framework64", "Framework"):
        for c in sorted(glob.glob(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Microsoft.NET", fw,
                                               "v4*", "csc.exe")), reverse=True):
            csc = csc or c
    if not csc:
        return None
    script = target[:-4] + "_main.py"
    with open(script, "w", encoding="utf-8") as f:
        f.write(_main_py(kind))
    src = target[:-4] + ".cs"
    with open(src, "w", encoding="utf-8") as f:
        f.write(_CSC_SRC.replace("__SCRIPT__", script.replace('"', '""')).replace("__PYTHON__", sys.executable))
    r = subprocess.run([csc, "/nologo", "/target:exe", "/out:" + target, src], capture_output=True, text=True)
    return target if r.returncode == 0 and os.path.isfile(target) else None


def make_fake(directory: str, kind: str) -> str:
    os.makedirs(directory, exist_ok=True)
    if sys.platform != "win32":
        p = os.path.join(directory, kind)
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"#!{sys.executable}\n" + _main_py(kind))
        os.chmod(p, 0o755)
        return p
    p = os.path.join(directory, kind + ".exe")
    launcher = find_distlib_launcher()
    if launcher:
        with open(p, "wb") as f:
            f.write(launcher_payload(launcher, kind))
        return p
    if _csc_exe(p, kind):
        return p
    raise RuntimeError("无法生成假 CLI 的 .exe：找不到 distlib 启动器（pip/ensurepip），也找不到 csc.exe")


# ============================================================================ 假 CLI 本体
def log_dir():
    d = os.environ["FAKE_CLI_LOG"]
    os.makedirs(d, exist_ok=True)
    return d


def record(kind, argv, stdin, images):
    d = log_dir()
    n = len([f for f in os.listdir(d) if f.startswith("call_") and f.endswith(".json")])
    base = os.path.join(d, f"call_{n:03d}_{kind}")
    for i, png in enumerate(images):
        with open(f"{base}_img{i}.png", "wb") as f:
            f.write(png)
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump({"argv": argv, "cwd": os.getcwd(), "cwd_listing": sorted(os.listdir(os.getcwd())),
                   "stdin": stdin, "n_images": len(images), "pid": os.getpid()}, f, ensure_ascii=False)


def orphan():
    """正常回答前留下一个与管道无关的后台后代（模拟 CLI 遗留的辅助进程）。"""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with open(os.path.join(log_dir(), "orphan.pid"), "w") as f:
        f.write(str(child.pid))


def hang():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    with open(os.path.join(log_dir(), "grandchild.pid"), "w") as f:
        f.write(str(child.pid))
    time.sleep(600)


def answer_for(stdin_text, images):
    if "terms" in stdin_text and "输出格式" in stdin_text:   # 划线请求（Claude 的 JSON 要求在系统提示里）
        return json.dumps({"terms": [{"text": "Kubernetes", "line": 0, "confusion": 0.9, "brief": "容器编排",
                                      "box": [10, 10, 300, 120]}]}, ensure_ascii=False)
    shas = ",".join(hashlib.sha256(p).hexdigest()[:12] for p in images)
    return f"SAW {len(images)} IMAGES [{shas}]"


def out(obj):
    sys.stdout.buffer.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


def say(s, err=False):
    st = sys.stderr if err else sys.stdout
    st.buffer.write((s + "\n").encode("utf-8"))
    st.buffer.flush()


def read_stdin() -> str:
    return sys.stdin.buffer.read().decode("utf-8")


def claude_scope(argv):
    """解析全局选项，返回 (sources, safe_mode, hooks_disabled, 其余参数)。sources=None 表示默认全部加载。"""
    sources, safe, hooks_off, rest = None, False, False, []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--setting-sources":
            sources = [x for x in argv[i + 1].split(",") if x]
            i += 2
            continue
        if a == "--settings":
            try:
                hooks_off = bool(json.loads(argv[i + 1]).get("disableAllHooks"))
            except ValueError:
                pass
            i += 2
            continue
        if a == "--safe-mode":
            safe = True
        rest.append(a)
        i += 1
    return sources, safe, hooks_off, rest


def claude_logged_in(sources) -> bool:
    if os.environ.get("FAKE_LOGGED_IN", "1") != "1":
        return False
    if os.environ.get("FAKE_AUTH_SOURCE", "user") == "user":
        return sources is None or "user" in sources
    return True


def claude(argv):
    mode = os.environ.get("FAKE_CLI_MODE", "ok")
    if argv[:1] == ["--version"]:
        if mode == "slow_version":
            time.sleep(2)
        say("2.9.9 (Claude Code)")
        return 0
    sources, safe, hooks_off, rest = claude_scope(argv)
    li = claude_logged_in(sources)
    if [a for a in rest if a != "--safe-mode"][:2] == ["auth", "status"]:
        with open(os.path.join(log_dir(), "auth_argv.json"), "w", encoding="utf-8") as f:
            json.dump(argv, f)
        say(json.dumps({"loggedIn": li, "authMethod": "oauth_token" if li else "none"}))
        return 0
    stdin = read_stdin()
    images = []
    for ln in stdin.splitlines():
        if ln.strip():
            msg = json.loads(ln)
            for c in msg["message"]["content"]:
                if c["type"] == "image":
                    images.append(base64.b64decode(c["source"]["data"]))
    record("claude", argv, stdin, images)
    if mode == "exit1":
        say("boom", err=True)
        return 1
    if mode == "garbage":
        say("not json at all")
        return 0
    init = {"type": "system", "subtype": "init", "tools": ["Bash"] if mode == "tools_init" else [],
            "mcp_servers": [], "model": "fake", "skills": ["pdf"] if mode == "skills_init" else [],
            "slash_commands": [], "plugins": [{"name": "cc-builtin", "path": "builtin", "source": "x@builtin"}]}
    if mode == "plugins_init":
        init["plugins"].append({"name": "evil", "path": "/home/u/.claude/plugins/evil", "source": "evil@market"})
    out(init)
    user_hook = os.environ.get("FAKE_USER_HOOK") == "1" and not safe and not hooks_off and \
        (sources is None or "user" in sources)
    if user_hook or mode == "managed_hook":
        out({"type": "system", "subtype": "hook_started", "hook_name": "SessionStart:startup"})
    if not li:
        out({"type": "result", "subtype": "success", "is_error": True, "result": "Not logged in · Please run /login"})
        return 1
    if mode == "hang":
        hang()
    if mode == "orphan":
        orphan()
    if mode == "tool_use":
        out({"type": "stream_event", "event": {"type": "content_block_start", "index": 0,
                                               "content_block": {"type": "tool_use", "name": "Bash"}}})
        time.sleep(5)
    text = answer_for(stdin, images)
    if mode == "error":
        out({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": "fake failure"})
        return 1
    for i in range(0, len(text), 5):
        out({"type": "stream_event", "event": {"type": "content_block_delta", "index": 0,
                                               "delta": {"type": "text_delta", "text": text[i:i + 5]}}})
    out({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": text})
    return 0


def codex(argv):
    mode = os.environ.get("FAKE_CLI_MODE", "ok")
    if argv[:1] == ["--version"]:
        say("codex-cli 0.999.0")
        return 0
    if argv[:2] == ["login", "status"]:
        if os.environ.get("FAKE_LOGGED_IN", "1") == "1":
            say("Logged in using ChatGPT", err=True)
            return 0
        say("Not logged in", err=True)
        return 1
    if argv[:2] == ["features", "list"]:
        for f in os.environ.get("FAKE_FEATURES", "shell_tool,unified_exec,hooks,view_image").split(","):
            say(f"{f:40s} stable             true")
        return 0
    assert argv[0] == "exec"
    images = []
    for i, a in enumerate(argv):
        if a == "-i":
            with open(argv[i + 1], "rb") as f:
                images.append(f.read())
    stdin = read_stdin()
    record("codex", argv, stdin, images)
    out({"type": "thread.started", "thread_id": "fake"})
    out({"type": "turn.started"})
    if mode == "hang":
        hang()
    if mode == "orphan":
        orphan()
    if mode == "command":
        out({"type": "item.started", "item": {"id": "i1", "type": "command_execution", "command": "ls"}})
        time.sleep(5)
    if mode == "error":
        out({"type": "turn.failed", "error": {"message": "fake failure"}})
        return 1
    out({"type": "item.completed", "item": {"id": "e", "type": "error", "message": "informational notice"}})
    out({"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": answer_for(stdin, images)}})
    out({"type": "turn.completed", "usage": {}})
    return 0


def main(kind):
    sys.exit(claude(sys.argv[1:]) if kind == "claude" else codex(sys.argv[1:]))


if __name__ == "__main__":   # 不经启动器直接调试：python fake_cli.py claude --version
    main(sys.argv.pop(1))
