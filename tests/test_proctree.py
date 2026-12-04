"""CLI 子进程树的生命周期（sdd/proctree.py）。

- 先绑定 Job 再恢复运行；
- 取消、超时、工具事件、正常结束、退出时整棵树都被清掉，而且不误伤无关进程；
- Job 不兼容时安全降级。

后端用"记录型"包装：
- Windows 上包装真实的 Win32 Job Object（WinJobs）；
- POSIX 上包装以进程组模拟的 Job。
所以同一套断言在两个平台上都检查真实的清理效果。Windows 上另外直接核对：孙进程确实在我们的 Job 里。
distlib 启动器自己会建一个允许 silent breakaway 的嵌套 Job，这项核对就是要证明孙进程仍然逃不出我们这一层。"""
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

import pytest

from sdd import agents, proctree
from sdd.ai import AIError, ChatImage
from tests.test_agents import _alive, calls, client, fake, png  # noqa: F401  (fake 是 fixture)

IS_WIN = sys.platform == "win32"


class PosixGroupJobs:
    """POSIX 上的"Job"：子进程本来就在自己的会话/进程组里，终止 Job = killpg。"""

    def create(self):
        return {"pgid": None}

    def assign(self, job, pid):
        job["pgid"] = pid
        return True

    def resume(self, pid):
        return True

    def terminate(self, job):
        try:
            os.killpg(job["pgid"], signal.SIGKILL)
        except OSError:
            pass
        return True

    def close(self, job):
        pass


class Recording:
    """记录调用顺序；fail 里的步骤会被模拟为失败（用来验证降级）。"""

    def __init__(self, inner, fail=()):
        self.inner, self.fail, self.events = inner, set(fail), []

    def create(self):
        self.events.append(("create",))
        return None if "create" in self.fail else self.inner.create()

    def assign(self, job, pid):
        self.events.append(("assign", pid))
        return False if "assign" in self.fail else self.inner.assign(job, pid)

    def resume(self, pid):
        self.events.append(("resume", pid))
        if "resume_once" in self.fail:
            self.fail.discard("resume_once")
            return False
        return self.inner.resume(pid)

    def terminate(self, job):
        self.events.append(("terminate",))
        return self.inner.terminate(job)

    def close(self, job):
        self.events.append(("close",))
        self.inner.close(job)

    def active(self, job):
        f = getattr(self.inner, "active", None)
        n = f(job) if f else 0
        self.events.append(("active", n))
        return n

    def names(self):
        return [e[0] for e in self.events]


@pytest.fixture
def backend(monkeypatch):
    def make(*fail):
        b = Recording(proctree.WinJobs() if IS_WIN else PosixGroupJobs(), fail)
        monkeypatch.setattr(proctree, "BACKEND", b)
        return b
    return make


def wait_until(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def pid_file(fake, name):
    p = fake["log"] / name
    return int(p.read_text()) if p.exists() else None


# ---------------------------------------------------------------- 先绑定再运行；取消 -> 终止 Job
@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_bound_before_resume_and_cancel_terminates_job(qapp, fake, backend, monkeypatch, kind):
    b = backend()
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    c = client(kind, fake, timeout=60)
    b.events.clear()
    seen = {}

    def cancel():
        g = pid_file(fake, "grandchild.pid")
        if g is None:
            return False
        if IS_WIN and "in_job" not in seen:
            proc = next(iter(agents._RUNNING))
            seen["in_job"] = b.inner.contains(proc.sdd_job, g)
        seen.setdefault("t", time.monotonic())
        return True

    with pytest.raises(AIError, match="已取消"):
        c.stream("s", [("user", "x", [])], lambda t: None, cancel=cancel)
    gpid = pid_file(fake, "grandchild.pid")
    assert wait_until(lambda: not _alive(gpid), 3)
    n = b.names()
    pid = b.events[1][1]
    assert n[:3] == ["create", "assign", "resume"] and b.events[2] == ("resume", pid)   # 先绑定，后恢复
    assert "terminate" in n and n[-1] == "close"
    assert not _alive(calls(fake["log"], kind)[-1]["pid"])
    if IS_WIN:
        assert seen["in_job"] is True, "孙进程必须在我们的 Job 里（不能经由启动器的嵌套 Job 逃逸）"


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_timeout_terminates_job(qapp, fake, backend, monkeypatch, kind):
    b = backend()
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    c = client(kind, fake, timeout=2)
    b.events.clear()
    with pytest.raises(AIError, match="超时"):
        c.stream("s", [("user", "x", [])], lambda t: None)
    assert "terminate" in b.names()
    assert wait_until(lambda: not _alive(pid_file(fake, "grandchild.pid")), 3)


@pytest.mark.parametrize("kind,mode", [("claude", "tool_use"), ("codex", "command")])
def test_tool_event_terminates_job(qapp, fake, backend, monkeypatch, kind, mode):
    b = backend()
    monkeypatch.setenv("FAKE_CLI_MODE", mode)
    c = client(kind, fake)
    b.events.clear()
    with pytest.raises(AIError, match="试图"):
        c.stream("s", [("user", "x", [ChatImage(png())])], lambda t: None)
    assert "terminate" in b.names()
    assert wait_until(lambda: not _alive(calls(fake["log"], kind)[-1]["pid"]), 3)


# ---------------------------------------------------------------- 正常结束：遗留的后台后代也被清掉
@pytest.mark.parametrize("kind", ["claude", "codex"])
@pytest.mark.parametrize("which", ["default", "recorded"])
def test_normal_end_cleans_leftover_descendants(qapp, fake, backend, monkeypatch, kind, which):
    if which == "recorded":
        backend()
    monkeypatch.setenv("FAKE_CLI_MODE", "orphan")
    c = client(kind, fake)
    assert c.stream("s", [("user", "x", [])], lambda t: None).startswith("SAW")    # 回答正常
    opid = pid_file(fake, "orphan.pid")
    assert opid and wait_until(lambda: not _alive(opid), 3)
    assert not agents._RUNNING


def test_detection_commands_are_bound_too(qapp, fake, backend):
    b = backend()
    info = agents.detect("codex", fake["env"])
    assert info.usable
    n = b.names()
    assert n.count("create") == n.count("close") >= 2 and n.count("assign") == n.count("resume")


# ---------------------------------------------------------------- 不兼容 Job 时的安全降级
@pytest.mark.parametrize("fail", ["create", "assign", "resume_once"])
def test_degrades_safely_when_job_unavailable(qapp, fake, backend, monkeypatch, fail):
    b = backend(fail)
    c = client("claude", fake)
    b.events.clear()
    assert c.stream("s", [("user", "x", [])], lambda t: None).startswith("SAW")    # 仍能正常工作
    if fail == "resume_once":   # 无法恢复的那个进程被结束，并改用不挂起的方式重新启动
        first = b.events[2][1]
        assert b.events[2][0] == "resume" and not _alive(first)
        assert calls(fake["log"], "claude")[-1]["pid"] != first or not IS_WIN
    assert "terminate" not in b.names() or fail == "resume_once"
    # 降级后取消仍然清掉整棵树（Windows 用 taskkill，POSIX 用 killpg）
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    t0 = {}

    def cancel():
        if pid_file(fake, "grandchild.pid") is None:
            return False
        t0.setdefault("t", time.monotonic())
        return True

    with pytest.raises(AIError, match="已取消"):
        c.stream("s", [("user", "x", [])], lambda t: None, cancel=cancel)
    assert wait_until(lambda: not _alive(pid_file(fake, "grandchild.pid")), 10)
    assert not agents._RUNNING


# ---------------------------------------------------------------- 退出：kill_all 清掉每棵树，不误伤无关进程
def test_kill_all_kills_trees_but_not_unrelated(qapp, fake, monkeypatch):
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        errs = []
        threads = []
        for kind in ("claude", "codex"):
            c = client(kind, fake, timeout=60)

            def run(c=c):
                try:
                    c.stream("s", [("user", "x", [])], lambda t: None)
                except AIError as e:
                    errs.append(str(e))
            t = threading.Thread(target=run)
            t.start()
            threads.append(t)
            assert wait_until(lambda: pid_file(fake, "grandchild.pid") is not None, 30)
            (fake["log"] / "grandchild.pid").rename(fake["log"] / f"grandchild_{kind}.pid")
        procs = list(agents._RUNNING)
        assert len(procs) == 2
        t0 = time.monotonic()
        agents.kill_all()
        for t in threads:
            t.join(15)
        gpids = [pid_file(fake, f"grandchild_{k}.pid") for k in ("claude", "codex")]
        assert wait_until(lambda: not any(_alive(g) for g in gpids), 3)
        assert all(p.poll() is not None for p in procs) and len(errs) == 2
        assert time.monotonic() - t0 < 10
        assert unrelated.poll() is None and _alive(unrelated.pid)       # 无关进程不受影响
        assert not agents._RUNNING
    finally:
        unrelated.kill()
        unrelated.wait()


@pytest.mark.skipif(not IS_WIN, reason="只在 Windows 上有真实的 Job Object")
def test_windows_uses_native_job_by_default(qapp, fake):
    assert isinstance(proctree.BACKEND, proctree.WinJobs)
    p = proctree.spawn([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert p.sdd_mode == "job" and p.sdd_job is not None
        assert proctree.BACKEND.contains(p.sdd_job, p.pid) is True
        t0 = time.monotonic()
        proctree.kill_tree(p)
        assert p.poll() is not None and time.monotonic() - t0 < 2
    finally:
        proctree.release(p)



# ---------------------------------------------------------------- Job 真正清空后才返回（Windows 实测回归）
class _StubBackend:
    def __init__(self, seq):
        self.seq, self.calls = list(seq), []

    def terminate(self, job):
        self.calls.append("terminate")
        return True

    def active(self, job):
        n = self.seq.pop(0) if self.seq else self.last
        self.last = n
        self.calls.append(n)
        return n


class _StubProc:
    def __init__(self, backend):
        self.sdd_job, self.sdd_backend = object(), backend


def test_terminate_job_waits_until_no_active_processes():
    """TerminateJobObject 是异步的：模拟 ActiveProcesses 依次为 3、2、0，必须等到 0 才返回。"""
    b = _StubBackend([3, 2, 0])
    proctree._terminate_job(_StubProc(b))
    assert b.calls == ["terminate", 3, 2, 0]


def test_terminate_job_drain_is_bounded(monkeypatch):
    monkeypatch.setattr(proctree, "JOB_DRAIN_TIMEOUT", 0.2)
    b = _StubBackend([1])
    b.last = 1
    t0 = time.monotonic()
    proctree._terminate_job(_StubProc(b))          # 永远不清空也不会卡住取消
    assert 0.15 < time.monotonic() - t0 < 1.0


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_timeout_drains_job_and_removes_cwd(qapp, fake, backend, monkeypatch, kind):
    b = backend()
    monkeypatch.setenv("FAKE_CLI_MODE", "hang")
    c = client(kind, fake, timeout=2)
    b.events.clear()
    with pytest.raises(AIError, match="超时"):
        c.stream("s", [("user", "x", [])], lambda t: None)
    rec = calls(fake["log"], kind)[-1]
    n = b.names()
    i = n.index("terminate")
    assert "active" in n[i:] and b.events[n.index("active", i)][0] == "active"
    if IS_WIN:
        assert [e for e in b.events if e[0] == "active"][-1][1] == 0      # 真实 Job 确实清空
    assert not os.path.exists(rec["cwd"])                               # 不等待即可断言：返回前已删除


# ---------------------------------------------------------------- 临时目录：共享冲突的有界重试
def _tree(tmp_path):
    d = tmp_path / "sdd-claude-x"
    (d / "sub").mkdir(parents=True)
    (d / "sub" / "img1.png").write_bytes(b"x")
    sib = tmp_path / "sibling"
    sib.mkdir()
    (sib / "keep.txt").write_text("keep")
    return d, sib


def _sharing_violation(path):
    e = PermissionError(13, "另一个程序正在使用此文件，进程无法访问。", str(path))
    e.winerror = 32            # ERROR_SHARING_VIOLATION
    return e


def test_remove_tree_retries_sharing_violation(tmp_path, monkeypatch):
    d, sib = _tree(tmp_path)
    real = shutil.rmtree
    tries = []

    def flaky(path, **kw):
        tries.append(time.monotonic())
        if len(tries) <= 3:
            raise _sharing_violation(path)
        return real(path, **kw)
    monkeypatch.setattr(proctree, "_rmtree", flaky)
    # 对照：以前那种只试一次、忽略错误的做法，会把目录留下
    try:
        flaky(str(d))
    except PermissionError:
        pass
    assert d.exists()
    tries.clear()
    assert proctree.remove_tree(str(d)) is True
    assert len(tries) == 4 and not d.exists()
    assert (sib / "keep.txt").read_text() == "keep"                  # 不碰别的目录
    assert tries[-1] - tries[0] < 1.0                                  # 退避很短，不拖慢取消


def test_remove_tree_missing_is_success(tmp_path):
    t0 = time.monotonic()
    assert proctree.remove_tree(str(tmp_path / "never-existed")) is True
    assert time.monotonic() - t0 < 0.1


def test_remove_tree_gives_up_bounded(tmp_path, monkeypatch):
    d, sib = _tree(tmp_path)

    def locked(path, **kw):
        raise _sharing_violation(path)
    monkeypatch.setattr(proctree, "_rmtree", locked)
    t0 = time.monotonic()
    assert proctree.remove_tree(str(d), timeout=0.3) is False
    assert 0.25 < time.monotonic() - t0 < 1.0 and d.exists() and sib.exists()


def test_remove_tree_clears_readonly(tmp_path):
    d, sib = _tree(tmp_path)
    f = d / "sub" / "img1.png"
    os.chmod(f, stat.S_IREAD)
    if not IS_WIN:
        os.chmod(d / "sub", stat.S_IREAD | stat.S_IEXEC)   # POSIX 上目录无写权限才会删不掉文件
    assert proctree.remove_tree(str(d)) is True and not d.exists() and sib.exists()


@pytest.mark.skipif(not IS_WIN, reason="真实的共享冲突/目录占用只在 Windows 上存在")
def test_remove_tree_real_windows_sharing_violation(tmp_path):
    """真实复现：一个正在退出的进程把临时目录当作当前目录，并打开着其中的文件。"""
    d, sib = _tree(tmp_path)
    ready = tmp_path / "ready"
    code = ("import os, sys, time; f = open('sub/img1.png', 'rb'); "
            f"open({str(ready)!r}, 'w').close(); time.sleep(0.6)")
    p = subprocess.Popen([sys.executable, "-c", code], cwd=str(d))
    try:
        assert wait_until(ready.exists, 20)
        shutil.rmtree(str(d), ignore_errors=True)            # 旧做法：单次尝试
        assert d.exists()                                    # 复现：目录被留下
        t0 = time.monotonic()
        assert proctree.remove_tree(str(d)) is True          # 新做法：有界重试直到占用释放
        assert not d.exists() and sib.exists() and time.monotonic() - t0 < 3.0
    finally:
        p.kill()
        p.wait()
