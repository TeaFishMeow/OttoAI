"""本机 CLI 后端（Claude CLI / Codex CLI）的测试。覆盖：
- 检测，以及检测与推理使用同一作用域；
- 免 Key 自动选择、锁定参数，数据只走 stdin 或图片附件；
- 工具、插件、hook 一出现就中止；
- 超时和取消时杀掉进程树，临时材料清理，失败如实报错；
- 所有多模态路径（截图、圈画、录屏抽帧、划线、历史解释）都经同一接口把图片真正交给 CLI。

假 CLI 由 tests/fake_cli.make_fake 生成真正的可执行文件：POSIX 上是 shebang 脚本，Windows 上是 .exe 启动器。
测试用 subprocess 实际运行它，放在隔离的临时 HOME / USERPROFILE / LOCALAPPDATA 下的标准安装位置，不碰真实账号。"""
import glob
import hashlib
import json
import os
import subprocess
import sys
import time

import pytest
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from sdd import agents
from sdd.agents import AgentInfo, REGISTRY
from sdd.ai import AIError, ChatImage, Client

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import fake_cli  # noqa: E402

MARK = "USERTEXT-秘密 $(touch /tmp/pwned) ; & | `id` \" ' --tools Bash"
IS_WIN = sys.platform == "win32"


def isolated_env(tmp_path):
    """隔离的用户目录。PATH 只含一个空目录（Windows 再加 System32），保证真实安装的 CLI 一个也找不到。"""
    home = tmp_path / "home"
    local = home / "AppData" / "Local"
    empty = tmp_path / "emptybin"
    for d in (home, local, empty):
        d.mkdir(parents=True, exist_ok=True)
    path = [str(empty)]
    if IS_WIN:
        path.append(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"))
    return {"PATH": os.pathsep.join(path), "HOME": str(home), "USERPROFILE": str(home),
            "LOCALAPPDATA": str(local), "APPDATA": str(home / "AppData" / "Roaming")}


def install_fakes(env):
    """把假 CLI 放到产品会查找的标准位置（Windows 上就是那两个已知 .exe 路径）。"""
    home = env["HOME"]
    if IS_WIN:
        dirs = {"claude": os.path.join(home, ".local", "bin"),
                "codex": os.path.join(env["LOCALAPPDATA"], "Programs", "OpenAI", "Codex", "bin")}
    else:
        dirs = {"claude": os.path.join(home, ".local", "bin"), "codex": os.path.join(home, ".local", "bin")}
    return {k: fake_cli.make_fake(d, k) for k, d in dirs.items()}


@pytest.fixture
def fake(tmp_path, monkeypatch):
    env = isolated_env(tmp_path)
    paths = install_fakes(env)
    # 子进程（假 CLI）也只看到隔离的用户目录
    for k in ("HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA"):
        monkeypatch.setenv(k, env[k])
    logd = tmp_path / "log"
    monkeypatch.setenv("FAKE_CLI_LOG", str(logd))
    monkeypatch.setenv("FAKE_CLI_MODE", "ok")
    monkeypatch.setenv("FAKE_LOGGED_IN", "1")
    monkeypatch.setenv("FAKE_AUTH_SOURCE", "user")
    monkeypatch.delenv("FAKE_USER_HOOK", raising=False)
    agents._codex_features_cache.clear()
    yield {"paths": paths, "log": logd, "env": env}
    agents.kill_all()
    REGISTRY.set({})


def calls(logd, kind):
    out = []
    for f in sorted(glob.glob(str(logd / f"call_*_{kind}.json"))):
        with open(f, encoding="utf-8") as fh:
            d = json.load(fh)
        d["images"] = [open(p, "rb").read() for p in sorted(glob.glob(f[:-5] + "_img*.png"))]
        if kind == "claude":   # stream-json：解码出文本部分，便于断言
            d["raw_stdin"] = d["stdin"]
            d["stdin"] = "\n".join(c["text"] for ln in d["stdin"].splitlines() if ln.strip()
                                   for c in json.loads(ln)["message"]["content"] if c["type"] == "text")
        out.append(d)
    return out


def png(color="#204080", w=40, h=30):
    from sdd.qtutil import image_png
    img = QImage(w, h, QImage.Format_RGB888)
    img.fill(QColor(color))
    return image_png(img)


def sha12(b):
    return hashlib.sha256(b).hexdigest()[:12]


def client(kind, fake, **cli):
    REGISTRY.set({k: agents.detect(k, fake["env"]) for k in agents.KINDS})
    c = Client(kind + "-cli", cli={"timeout": cli.pop("timeout", 30), **cli})
    return c


def _alive(pid):
    if IS_WIN:
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k32.GetExitCodeProcess(ctypes.c_void_p(h), ctypes.byref(code))
        k32.CloseHandle(ctypes.c_void_p(h))
        return code.value == 259                         # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # 僵尸进程也算已结束
        with open(f"/proc/{pid}/stat") as f:
            return f.read().split()[2] != "Z"
    except OSError:
        return True


# ---------------------------------------------------------------- 假 CLI 本身
def test_fake_cli_is_a_real_executable(fake):
    for k, p in fake["paths"].items():
        assert os.path.isfile(p) and (p.endswith(".exe") if IS_WIN else os.access(p, os.X_OK))
        r = subprocess.run([p, "--version"], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and ("2.9.9" if k == "claude" else "0.999.0") in r.stdout


def test_windows_launcher_payload_format(tmp_path, monkeypatch):
    """distlib 格式 = 启动器 + shebang + zip(__main__.py)。在任何平台上都能直接用 python 运行这个载荷，
    以此验证 zip 部分正确；Windows 上原生 t64.exe 启动器做的也正是 `python <自身> 参数…`。"""
    launcher = fake_cli.find_distlib_launcher() or b"MZ" + b"\0" * 4094
    p = tmp_path / "claude.exe"
    p.write_bytes(fake_cli.launcher_payload(launcher, "claude"))
    monkeypatch.setenv("FAKE_CLI_LOG", str(tmp_path / "log"))
    r = subprocess.run([sys.executable, str(p), "--safe-mode", "--setting-sources", "user", "auth", "status", "--json"],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and json.loads(r.stdout)["loggedIn"] is True, r.stderr
    if IS_WIN:
        assert launcher[:2] == b"MZ" and len(launcher) > 4096, "Windows 上必须找到真正的 distlib 启动器"


# ---------------------------------------------------------------- 检测
def test_detect_logged_in_and_out(qapp, fake, monkeypatch):
    for k in agents.KINDS:
        i = agents.detect(k, fake["env"])
        assert os.path.normcase(i.path) == os.path.normcase(fake["paths"][k]) and i.logged_in is True and i.usable, i
        assert i.version and "已登录" in i.label()
    monkeypatch.setenv("FAKE_LOGGED_IN", "0")
    for k in agents.KINDS:
        i = agents.detect(k, fake["env"])
        assert i.logged_in is False and not i.usable and "未登录" in i.label()
    empty = fake["env"]["PATH"].split(os.pathsep)[0]
    i = agents.detect("claude", {"PATH": empty, "HOME": empty, "USERPROFILE": empty, "LOCALAPPDATA": empty})
    assert not i.path and "未找到" in i.label()


def test_windows_known_paths(monkeypatch):
    monkeypatch.setattr(agents, "IS_WIN", True)
    env = {"PATH": "", "USERPROFILE": r"C:\Users\u", "LOCALAPPDATA": r"C:\Users\u\AppData\Local"}
    cx = agents.candidate_paths("codex", env)
    cl = agents.candidate_paths("claude", env)
    assert os.path.join(env["LOCALAPPDATA"], "Programs", "OpenAI", "Codex", "bin", "codex.exe") in cx
    assert os.path.join(env["USERPROFILE"], ".local", "bin", "claude.exe") in cl


def test_detection_is_background(qapp, fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLI_MODE", "slow_version")   # --version 需要 2 秒
    reg = agents.Registry()
    got = []
    t0 = time.monotonic()
    reg.detect_async(got.append, env=fake["env"])
    assert time.monotonic() - t0 < 0.3 and not reg.done      # 立即返回，不阻塞
    infos = reg.wait(30)
    assert reg.done and got and infos["claude"].usable


def test_auto_prefers_explicit_key_then_cli_then_mock(qapp, fake, home):
    from sdd.config import Settings
    s = Settings()
    REGISTRY.set({k: agents.detect(k, fake["env"]) for k in agents.KINDS})
    assert s.effective_provider == "claude-cli"
    s.anthropic_key = "sk-explicit"
    assert s.effective_provider == "anthropic"                 # 显式 API 配置优先、保留
    s.anthropic_key = ""
    REGISTRY.set({"claude": AgentInfo("claude", detail="x"), "codex": agents.detect("codex", fake["env"])})
    assert s.effective_provider == "codex-cli"
    REGISTRY.set({})
    assert s.effective_provider == "mock"


def test_explicit_cli_not_logged_in_fails_transparently(qapp, fake, monkeypatch):
    monkeypatch.setenv("FAKE_LOGGED_IN", "0")
    c = client("claude", fake)
    with pytest.raises(AIError, match="未登录"):
        c.stream("sys", [("user", "hi", [])], lambda t: None)
    assert calls(fake["log"], "claude") == []                  # 没有偷偷跑推理，也没有退回 mock


# ---------------------------------------------------------------- Claude：检测与推理同一作用域（Windows 实测回归）
def _sub(seq, sub):
    return any(seq[i:i + len(sub)] == sub for i in range(len(seq) - len(sub) + 1))


def test_empty_setting_sources_reproduces_windows_logout(fake):
    """假 CLI 复现 Windows 实测：凭据在用户设置里，--setting-sources "" 就 Not logged in。"""
    p = fake["paths"]["claude"]
    st = lambda *scope: json.loads(subprocess.run([p, *scope, "auth", "status", "--json"], capture_output=True,
                                                  text=True, timeout=60).stdout)["loggedIn"]
    assert st() is True
    assert st("--setting-sources", "") is False
    assert st("--safe-mode", "--setting-sources", "user") is True
    assert "" not in agents.CLAUDE_SCOPE[agents.CLAUDE_SCOPE.index("--setting-sources") + 1:][:1]


def test_claude_detection_and_inference_use_identical_scope(qapp, fake):
    c = client("claude", fake)
    assert REGISTRY.infos["claude"].usable
    ans = c.stream("s", [("user", "x", [ChatImage(png())])], lambda t: None)
    assert ans.startswith("SAW 1 IMAGES")
    auth_argv = json.load(open(fake["log"] / "auth_argv.json", encoding="utf-8"))
    infer_argv = calls(fake["log"], "claude")[-1]["argv"]
    scope = agents.CLAUDE_SCOPE
    assert auth_argv == scope + ["auth", "status", "--json"]
    assert _sub(infer_argv, scope)
    assert scope[:3] == ["--safe-mode", "--setting-sources", "user"]
    assert json.loads(scope[scope.index("--settings") + 1]) == {"disableAllHooks": True}


@pytest.mark.parametrize("source", ["user", "any"])
@pytest.mark.parametrize("logged", ["1", "0"])
def test_claude_detection_agrees_with_inference(qapp, fake, monkeypatch, source, logged):
    monkeypatch.setenv("FAKE_AUTH_SOURCE", source)
    monkeypatch.setenv("FAKE_LOGGED_IN", logged)
    info = agents.detect("claude", fake["env"])
    try:
        agents.run_claude(info.path or fake["paths"]["claude"], "s", [("user", "x", [])], lambda t: None, timeout=30)
        worked = True
    except agents.CliError as e:
        worked = False
        assert "Not logged in" in str(e)
    assert info.usable == worked == (logged == "1")


def test_user_hooks_do_not_run(qapp, fake, monkeypatch):
    monkeypatch.setenv("FAKE_USER_HOOK", "1")      # 用户设置里有 hook；safe-mode + disableAllHooks 下不会运行
    c = client("claude", fake)
    # 产品遇到 hook 事件会中止；能正常回答 = 没有 hook 运行
    assert c.stream("s", [("user", "x", [])], lambda t: None).startswith("SAW")
    # 对照：不带锁定作用域时，同一个假 CLI 确实会运行用户 hook
    msg = json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "x"}]}})
    r = subprocess.run([fake["paths"]["claude"], "-p", "--output-format", "stream-json"], input=msg + "\n",
                       capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert "hook_started" in r.stdout


# ---------------------------------------------------------------- Claude CLI
def test_claude_lockdown_and_data_via_stdin(qapp, fake):
    c = client("claude", fake, claude_model="sonnet")
    a, b = png("#ff0000"), png("#00ff00")
    deltas = []
    ans = c.stream("系统提示", [("user", "第一问", [ChatImage(a, "帧 1 t=0.0s")]), ("assistant", "第一答", []),
                               ("user", MARK, [ChatImage(b)])], deltas.append)
    assert ans == f"SAW 2 IMAGES [{sha12(a)},{sha12(b)}]" and len(deltas) > 1   # 流式、图片字节原样送达
    rec = calls(fake["log"], "claude")[-1]
    argv = rec["argv"]
    for flag in ("-p", "--input-format", "--output-format", "--strict-mcp-config", "--safe-mode",
                 "--disable-slash-commands", "--no-session-persistence", "--include-hook-events"):
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--setting-sources") + 1] == "user"        # 不加载 project/local：无项目指令
    assert json.loads(argv[argv.index("--settings") + 1]) == {"disableAllHooks": True}
    assert argv[argv.index("--mcp-config") + 1] == '{"mcpServers":{}}'
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert not any(MARK in x or "第一问" in x for x in argv)   # 用户输入从不进入命令行
    assert MARK in rec["stdin"] and "第一答" in rec["stdin"] and "帧 1 t=0.0s" in rec["stdin"]
    assert rec["cwd_listing"] == [] and "sdd-claude-" in rec["cwd"]
    assert not os.path.exists(rec["cwd"])                      # 临时目录已清理


def test_claude_model_name_is_validated(qapp, fake):
    c = client("claude", fake, claude_model="sonnet --tools Bash")
    with pytest.raises(AIError, match="模型名不合法"):
        c.stream("s", [("user", "x", [])], lambda t: None)


@pytest.mark.parametrize("mode,msg", [("tools_init", "未能禁用工具"), ("plugins_init", "plugins=\\['evil'\\]"),
                                      ("skills_init", "skills="), ("managed_hook", "运行了 hook"),
                                      ("tool_use", "试图调用工具"), ("error", "fake failure"),
                                      ("exit1", "退出码 1"), ("garbage", "stream-json")])
def test_claude_failures_are_transparent(qapp, fake, monkeypatch, mode, msg):
    monkeypatch.setenv("FAKE_CLI_MODE", mode)
    c = client("claude", fake)
    t0 = time.monotonic()
    with pytest.raises(AIError, match=msg):
        c.stream("s", [("user", "x", [ChatImage(png())])], lambda t: None)
    assert time.monotonic() - t0 < 4                           # 工具调用：立即中止，不等它跑完


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_timeout_kills_process_tree(qapp, fake, monkeypatch, kind):
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    c = client(kind, fake, timeout=2)
    t0 = time.monotonic()
    with pytest.raises(AIError, match="超时"):
        c.stream("s", [("user", "x", [ChatImage(png())])], lambda t: None)
    assert time.monotonic() - t0 < 6
    rec = calls(fake["log"], kind)[-1]
    gpid = int(open(fake["log"] / "grandchild.pid").read())
    time.sleep(0.3)
    assert not _alive(rec["pid"]) and not _alive(gpid)          # 整棵进程树都被杀掉
    assert not os.path.exists(rec["cwd"])
    assert not agents._RUNNING


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_cancel_kills_promptly(qapp, fake, monkeypatch, kind):
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    c = client(kind, fake, timeout=60)
    ready = fake["log"] / "grandchild.pid"
    requested = []
    def cancel_when_started():
        if ready.exists() and ready.read_text().strip():
            requested.append(time.monotonic())
            return True
        return False
    with pytest.raises(AIError, match="已取消"):
        c.stream("s", [("user", "x", [])], lambda t: None, cancel=cancel_when_started)
    assert requested and time.monotonic() - requested[0] < 4
    gpid = int(ready.read_text())
    time.sleep(0.3)
    assert not _alive(gpid)


# ---------------------------------------------------------------- Codex CLI
def test_codex_lockdown_images_as_attachments(qapp, fake, monkeypatch):
    monkeypatch.setenv("FAKE_FEATURES", "shell_tool,unified_exec,hooks,apps")
    agents._codex_features_cache.clear()
    c = client("codex", fake, codex_model="gpt-5.5")
    a, b = png("#123456"), png("#abcdef")
    ans = c.stream("系统提示", [("user", MARK, [ChatImage(a, "帧 1/2 · t=0.0s"), ChatImage(b, "帧 2/2 · t=1.0s")])],
                   lambda t: None, fast=True)
    assert ans == f"SAW 2 IMAGES [{sha12(a)},{sha12(b)}]"
    rec = calls(fake["log"], "codex")[-1]
    argv = rec["argv"]
    assert argv[0] == "exec" and argv[-1] == "-"
    for flag in ("--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config", "--ignore-rules"):
        assert flag in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only"
    cfg = [argv[i + 1] for i, x in enumerate(argv) if x == "-c"]
    for c_ in ('approval_policy="never"', 'web_search="disabled"', "mcp_servers={}", "project_doc_max_bytes=0",
               'model_reasoning_effort="low"'):
        assert c_ in cfg
    disabled = [argv[i + 1] for i, x in enumerate(argv) if x == "--disable"]
    assert sorted(disabled) == ["apps", "hooks", "shell_tool", "unified_exec"]   # 只关本机存在的特性
    imgs = [argv[i + 1] for i, x in enumerate(argv) if x == "-i"]
    assert len(imgs) == 2 and all("sdd-codex-" in p for p in imgs)
    assert not any(os.path.exists(p) for p in imgs)                             # 结束后已删除
    workdir = argv[argv.index("-C") + 1]
    assert rec["cwd_listing"] == [] or rec["cwd"] != workdir
    assert not any(MARK in x for x in argv)
    assert MARK in rec["stdin"] and "[图片 1] 帧 1/2 · t=0.0s" in rec["stdin"] and "系统提示" in rec["stdin"]


@pytest.mark.parametrize("mode,msg", [("command", "试图使用工具"), ("error", "fake failure")])
def test_codex_failures_are_transparent(qapp, fake, monkeypatch, mode, msg):
    monkeypatch.setenv("FAKE_CLI_MODE", mode)
    c = client("codex", fake)
    t0 = time.monotonic()
    with pytest.raises(AIError, match=msg):
        c.stream("s", [("user", "x", [])], lambda t: None)
    assert time.monotonic() - t0 < 4


# ---------------------------------------------------------------- 全部多模态路径走同一接口
def wait_until(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_all_multimodal_paths_reach_cli(qapp, home, fake, kind):
    from sdd.app import App
    from sdd.store import DONE, Stroke
    REGISTRY.set({k: agents.detect(k, fake["env"]) for k in agents.KINDS})
    if kind == "codex":
        REGISTRY.set({"claude": AgentInfo("claude"), "codex": agents.detect("codex", fake["env"])})
    app = App(qapp)
    app.settings.provider = "auto"                             # 无 Key -> 自动用已登录的 CLI
    assert app.settings.effective_provider == f"{kind}-cli"
    c = app.canvas
    try:
        # 1) 截图 + 圈画
        img = QImage(200, 100, QImage.Format_ARGB32)
        img.fill(QColor("white"))
        from sdd.qtutil import image_png
        cap = app.store.add_capture_png(image_png(img), 200, 100)
        c.start_carry(cap.id)
        c.drop_carry(QPointF(0, 0))
        n = app.store.nodes[c.selected_id]
        n.attachments[0].strokes.append(Stroke("#ff3b30", 6, [[20, 50], [180, 50]]))
        c.composer.edit.setPlainText(MARK)
        QTest.keyClick(c.composer.edit, Qt.Key_Return)
        assert wait_until(lambda: n.status == DONE), n.answer
        rec = calls(fake["log"], kind)[-1]
        sent = QImage.fromData(rec["images"][0])
        assert sent.pixelColor(100, 50).red() > 200 and sent.pixelColor(100, 50).green() < 120   # 圈画送达
        assert n.answer.startswith("SAW 1 IMAGES")

        # 2) 录屏：代表帧序列（合成变化帧）
        from tests.test_record import Grabber
        g = Grabber(cut_at=8)
        app.settings.record_fps = 25
        rec_ = app._on_record_selected(QImage(), QRect(0, 0, 320, 200), None, QApplication.primaryScreen(),
                                       grab_fn=g, show_chrome=False)
        assert wait_until(lambda: g.k >= 20)
        app.toggle_record()
        c.drop_carry(c.items[n.id].sceneBoundingRect().center())    # 从上一个节点分叉
        d = app.store.nodes[c.selected_id]
        app.settings.max_video_frames = 5
        c.composer.edit.setPlainText("录屏里发生了什么？")
        QTest.keyClick(c.composer.edit, Qt.Key_Return)
        assert wait_until(lambda: d.status == DONE), d.answer
        rec = calls(fake["log"], kind)[-1]
        assert rec["n_images"] == 1 + 5                          # 上一轮截图 + 5 个代表帧
        assert "t=0.0s" in rec["stdin"] and "【录屏】" in rec["stdin"] and "录屏里发生了什么？" in rec["stdin"]
        assert MARK in rec["stdin"]                               # 多轮上下文一并作为数据传入

        # 3) 划线（快速模型）+ 4) 从历史重新打开后解释
        from sdd import ocr
        old = ocr.recognize
        ocr.recognize = lambda png_, lang="", scale=1.0: [[{"text": "Kubernetes", "rect": [10, 10, 100, 20]}]]
        try:
            app._on_gloss_selected(img, QRect(0, 0, 200, 100), None, QApplication.primaryScreen())
            ov = app.gloss_overlay
            assert wait_until(lambda: ov.gloss.status == "done"), ov.gloss.error
            assert [t.text for t in ov.gloss.terms] == ["Kubernetes"]
            assert calls(fake["log"], kind)[-1]["images"][0] == app.store.capture_png(ov.capture_id)
            gid, cid = ov.gloss.id, ov.capture_id
            ov.close()
        finally:
            ocr.recognize = old
        app.open_gloss_view(cid, gid)
        ov2 = app.gloss_overlay
        t = ov2.gloss.terms[0]
        app.store.explain_cache.clear()
        t.detail = ""
        ov2._explain(t)
        assert wait_until(lambda: bool(t.detail))
        last = calls(fake["log"], kind)[-1]
        assert last["images"][0] == app.store.capture_png(cid) and "Kubernetes" in last["stdin"]
        ov2.close()
        assert len(app.store.nodes) == 2                          # 没有隐式节点
    finally:
        c.hide()
        app.tray.hide()


def test_stop_answer_kills_cli(qapp, home, fake, monkeypatch):
    from sdd.app import App
    from sdd.store import ERROR
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    REGISTRY.set({k: agents.detect(k, fake["env"]) for k in agents.KINDS})
    app = App(qapp)
    app.settings.provider = "claude-cli"
    c = app.canvas
    try:
        n = app.store.add_node(None, "q", status="done", answer="a")
        c.sync()
        c.select(n.id)
        c.composer.edit.setPlainText("会卡住的问题")
        QTest.keyClick(c.composer.edit, Qt.Key_Return)
        child = app.store.children(n.id)[0]
        assert wait_until(lambda: os.path.exists(fake["log"] / "grandchild.pid"))
        c.stop_answer(child.id)
        assert child.status == ERROR and "已停止" in child.answer
        gpid = int(open(fake["log"] / "grandchild.pid").read())
        assert wait_until(lambda: not _alive(gpid), 5)
        assert wait_until(lambda: not agents._RUNNING, 5)
    finally:
        c.hide()
        app.tray.hide()


def _cli_check_report(tmp_path, fake, lang_env):
    import subprocess
    root = os.path.dirname(HERE)
    env = {**os.environ, **fake["env"], "SDD_HOME": str(tmp_path / "h"), "QT_QPA_PLATFORM": "offscreen",
           "SDD_CLICHECK_TIMEOUT": "20", **lang_env}
    env.pop("SDD_NO_CLI_DETECT", None)
    r = subprocess.run([sys.executable, "-m", "sdd", "--cli-check", "codex"], cwd=root, env=env,
                       capture_output=True, text=True, timeout=240)
    return r, (tmp_path / "h" / "clicheck.txt").read_text(encoding="utf-8")


def test_cli_check_entrypoint_with_fake_cli(tmp_path, fake):
    """python -m sdd --cli-check codex：入口、检测、报告都打通；假 CLI 答不出代码，必须如实报 FAILED。
    界面语言跟随系统 locale，所以这里显式钉成中文（C.UTF-8 不是 en*），断言才是确定的。"""
    r, report = _cli_check_report(tmp_path, fake, {"LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"})
    assert "Codex CLI 0.999.0：已登录" in report
    assert "[FAIL] 截图" in report and "RESULT: FAILED" in report and r.returncode == 1   # 不冒充成功
    assert "临时目录残留：无" in report


def test_cli_check_entrypoint_labels_in_english_locale(tmp_path, fake):
    """同一个子进程，在英文 locale 下同一状态渲染成英文：证明 label 真的本地化了。"""
    _r, report = _cli_check_report(tmp_path, fake, {"LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8"})
    assert "Codex CLI 0.999.0: signed in" in report


def test_closing_gloss_cancels_explain(qapp, home, fake, monkeypatch):
    from sdd.app import App
    from sdd.store import Term, new_id
    REGISTRY.set({k: agents.detect(k, fake["env"]) for k in agents.KINDS})
    app = App(qapp)
    app.settings.provider = "codex-cli"
    try:
        img = QImage(200, 100, QImage.Format_RGB888)
        img.fill(QColor("white"))
        app._on_gloss_selected(img, QRect(0, 0, 200, 100), None, QApplication.primaryScreen())
        ov = app.gloss_overlay
        assert wait_until(lambda: ov.gloss.status == "done")
        monkeypatch.setenv("FAKE_CLI_MODE", "hang")
        t = Term(new_id("term"), "Zorvex", [10, 10, 50, 16], 0.9)
        ov.gloss.terms.append(t)
        ov._explain(t)
        assert wait_until(lambda: os.path.exists(fake["log"] / "grandchild.pid"))
        gpid = int(open(fake["log"] / "grandchild.pid").read())
        ov.close()                                                # 关闭蒙版 -> 解释的 CLI 子进程被杀
        assert wait_until(lambda: not _alive(gpid), 5)
        assert wait_until(lambda: not agents._RUNNING, 5)
        assert t.detail == ""                                      # 不会冒充有解释
    finally:
        app.canvas.hide()
        app.tray.hide()
