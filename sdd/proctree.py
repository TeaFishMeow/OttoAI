"""CLI 子进程树的生命周期：spawn / kill_tree / release。目标是快速清理，而且只清理我们自己派生的进程。

Windows（首选）：Job Object
  1. 以 CREATE_SUSPENDED 创建子进程，此时它还没执行任何代码，也就派生不出任何后代；
  2. 先把它放进新建的 Job，然后再恢复运行。此后它派生的所有后代都自动属于这个 Job：
     Job 不设 BREAKAWAY_OK，子进程自己建的嵌套 Job 即使允许 silent breakaway，也逃不出我们这一层；
  3. 杀树用 TerminateJobObject，在进程内同步调用、立即生效，不再依赖外部 taskkill.exe 的启动与遍历延迟；
  4. 正常结束时同样终止 Job，清掉 CLI 遗留的后台后代，然后关闭句柄；
  5. 设置 KILL_ON_JOB_CLOSE：即使我们自己崩溃，系统也会回收整棵树。
  安全降级（不兼容 Job 的环境，例如老系统不支持嵌套 Job、或宿主 Job 不允许）：
  - 无法创建 Job，或无法把进程放进 Job → 照常恢复运行，杀树退回 taskkill /T /F（以前的做法）+ TerminateProcess；
  - 无法恢复挂起的进程 → 杀掉这个挂起进程（它尚未执行任何代码），再以不挂起的方式重新启动并走降级。
  降级时只会以我们自己子进程的 PID 为根去杀，不会波及无关进程。

POSIX：start_new_session=True，子进程成为新会话和新进程组的组长，杀树用 killpg(SIGKILL)。
  正常结束时，用 waitid(WNOWAIT) 先确认组长已退出但尚未回收：组长没被回收，它的 PID（也就是组号）就不会被复用，
  这时 killpg 只会清掉同组里遗留的后代，然后再回收组长。
"""
from __future__ import annotations

import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time

IS_WIN = sys.platform == "win32"
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200


# ============================================================================ Windows Job 后端
class WinJobs:
    """真实的 Win32 实现。所有函数都声明完整签名：句柄在 x64 上是 8 字节。"""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as w
        self.ct = ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        nt = ctypes.WinDLL("ntdll")
        H = w.HANDLE
        sig = {
            "CreateJobObjectW": ([ctypes.c_void_p, w.LPCWSTR], H),
            "SetInformationJobObject": ([H, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
            "AssignProcessToJobObject": ([H, H], w.BOOL),
            "TerminateJobObject": ([H, w.UINT], w.BOOL),
            "IsProcessInJob": ([H, H, ctypes.POINTER(w.BOOL)], w.BOOL),
            "QueryInformationJobObject": ([H, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.c_void_p], w.BOOL),
            "OpenProcess": ([w.DWORD, w.BOOL, w.DWORD], H),
            "CloseHandle": ([H], w.BOOL),
            "CreateToolhelp32Snapshot": ([w.DWORD, w.DWORD], H),
            "Thread32First": ([H, ctypes.c_void_p], w.BOOL),
            "Thread32Next": ([H, ctypes.c_void_p], w.BOOL),
            "OpenThread": ([w.DWORD, w.BOOL, w.DWORD], H),
            "ResumeThread": ([H], w.DWORD),
        }
        for name, (args, res) in sig.items():
            f = getattr(k, name)
            f.argtypes, f.restype = args, res
        nt.NtResumeProcess.argtypes, nt.NtResumeProcess.restype = [H], ctypes.c_long
        self.k, self.nt, self.w = k, nt, w

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in
                        ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                         "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        class THREADENTRY32(ctypes.Structure):
            _fields_ = [("dwSize", w.DWORD), ("cntUsage", w.DWORD), ("th32ThreadID", w.DWORD),
                        ("th32OwnerProcessID", w.DWORD), ("tpBasePri", ctypes.c_long),
                        ("tpDeltaPri", ctypes.c_long), ("dwFlags", w.DWORD)]
        class ACCOUNTING(ctypes.Structure):       # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
            _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                        ("ThisPeriodTotalUserTime", ctypes.c_longlong),
                        ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                        ("TotalPageFaultCount", w.DWORD), ("TotalProcesses", w.DWORD),
                        ("ActiveProcesses", w.DWORD), ("TotalTerminatedProcesses", w.DWORD)]
        self.EXTENDED, self.THREADENTRY32, self.ACCOUNTING = EXTENDED, THREADENTRY32, ACCOUNTING

    def create(self):
        job = self.k.CreateJobObjectW(None, None)
        if not job:
            return None
        info = self.EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x00002000          # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE，不允许 breakaway
        if not self.k.SetInformationJobObject(job, 9, self.ct.byref(info), self.ct.sizeof(info)):
            self.k.CloseHandle(job)
            return None
        return job

    def _open(self, pid, access):
        return self.k.OpenProcess(access, False, pid)

    def assign(self, job, pid) -> bool:
        h = self._open(pid, 0x0100 | 0x0001 | 0x1000)                # SET_QUOTA | TERMINATE | QUERY_LIMITED
        if not h:
            return False
        try:
            return bool(self.k.AssignProcessToJobObject(job, h))
        finally:
            self.k.CloseHandle(h)

    def resume(self, pid) -> bool:
        h = self._open(pid, 0x0800)                                  # PROCESS_SUSPEND_RESUME
        if h:
            try:
                if self.nt.NtResumeProcess(h) == 0:
                    return True
            finally:
                self.k.CloseHandle(h)
        # 退路：用文档化的 Toolhelp 枚举该进程的线程并逐一恢复
        snap = self.k.CreateToolhelp32Snapshot(0x4, 0)               # TH32CS_SNAPTHREAD
        if not snap or snap == self.w.HANDLE(-1).value:
            return False
        ok = False
        try:
            te = self.THREADENTRY32()
            te.dwSize = self.ct.sizeof(te)
            more = self.k.Thread32First(snap, self.ct.byref(te))
            while more:
                if te.th32OwnerProcessID == pid:
                    th = self.k.OpenThread(0x0002, False, te.th32ThreadID)   # THREAD_SUSPEND_RESUME
                    if th:
                        ok = self.k.ResumeThread(th) != 0xFFFFFFFF or ok
                        self.k.CloseHandle(th)
                more = self.k.Thread32Next(snap, self.ct.byref(te))
        finally:
            self.k.CloseHandle(snap)
        return ok

    def terminate(self, job) -> bool:
        return bool(self.k.TerminateJobObject(job, 1))

    def close(self, job):
        self.k.CloseHandle(job)

    def active(self, job):
        """Job 里仍存活的进程数；查询失败返回 None。"""
        info = self.ACCOUNTING()
        if not self.k.QueryInformationJobObject(job, 1, self.ct.byref(info), self.ct.sizeof(info), None):
            return None
        return int(info.ActiveProcesses)

    def contains(self, job, pid):
        """调试与测试用：pid 是否在 job 里。进程已不存在时返回 None。"""
        h = self._open(pid, 0x1000)
        if not h:
            return None
        try:
            r = self.w.BOOL()
            self.k.IsProcessInJob(h, job, self.ct.byref(r))
            return bool(r.value)
        finally:
            self.k.CloseHandle(h)


def _init_backend():
    if not IS_WIN:
        return None
    try:
        return WinJobs()
    except Exception:
        return None


BACKEND = _init_backend()     # 测试可以替换成模拟实现；None 表示不用 Job（POSIX，或 Windows 上初始化失败）
_LOCK = threading.Lock()


# ============================================================================ 公共接口
def _base_kwargs():
    if IS_WIN:
        return {"creationflags": CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def spawn(argv, **kw) -> subprocess.Popen:
    """启动子进程，并尽可能在它运行任何代码之前把它绑定到 Job。返回的 proc 上附带：
    proc.sdd_job：Job 句柄，降级时为 None；proc.sdd_mode："job" | "fallback" | "posix"。"""
    backend = BACKEND
    job = backend.create() if backend else None
    base = _base_kwargs()
    if job is not None and IS_WIN:
        base["creationflags"] |= CREATE_SUSPENDED
    try:
        proc = subprocess.Popen(argv, **base, **kw)
    except BaseException:
        if job is not None:
            backend.close(job)
        raise
    proc.sdd_job, proc.sdd_mode = None, ("posix" if not IS_WIN else "fallback")
    proc.sdd_backend = backend
    if job is None:
        return proc
    if backend.assign(job, proc.pid):
        proc.sdd_job, proc.sdd_mode = job, "job"
    else:
        backend.close(job)
    if backend.resume(proc.pid):          # 先绑定，后恢复
        return proc
    # 挂起的进程无法恢复：它还没执行任何代码，直接结束它，再以不挂起的方式重来
    _terminate_one(proc)
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    release(proc)
    for s in (proc.stdin, proc.stdout, proc.stderr):
        try:
            s and s.close()
        except OSError:
            pass
    proc = subprocess.Popen(argv, **_base_kwargs(), **kw)
    proc.sdd_job, proc.sdd_mode, proc.sdd_backend = None, "fallback", backend
    return proc


def _terminate_one(proc):
    try:
        proc.kill()
    except OSError:
        pass


JOB_DRAIN_TIMEOUT = 2.0


def _terminate_job(proc, drain: float = None):
    """终止 Job，并有界地等它真正清空。
    TerminateJobObject 是异步的：调用返回、甚至根进程退出时，后代可能还在退出途中，
    仍然占着当前目录和文件句柄。等 ActiveProcesses 归 0，才说明整棵树都已退出。"""
    with _LOCK:
        job = getattr(proc, "sdd_job", None)
        if job is None:
            return
        backend = proc.sdd_backend
        backend.terminate(job)
    active = getattr(backend, "active", None)
    if active is None:
        return
    end = time.monotonic() + (JOB_DRAIN_TIMEOUT if drain is None else drain)
    while time.monotonic() < end:
        with _LOCK:
            if proc.sdd_job is None:        # 已被 release
                return
            n = active(proc.sdd_job)
        if not n:                           # 0 = 清空；None = 查询失败，不再等待
            return
        time.sleep(0.005)


def kill_tree(proc: subprocess.Popen, wait: float = 5.0):
    """立即结束 proc 及其全部后代。可重复调用。"""
    job = getattr(proc, "sdd_job", None)
    if job is not None:
        _terminate_job(proc)
        _terminate_one(proc)              # 兜底：Job 终止失败时，至少保证直接子进程被结束
    elif IS_WIN:
        if proc.poll() is None:
            try:                          # 降级：以我们自己子进程的 PID 为根杀进程树（必须在杀根之前）
                tk = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
                subprocess.run([tk, "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=10,
                               creationflags=CREATE_NO_WINDOW)
            except Exception:
                pass
            _terminate_one(proc)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)   # 新会话的组号就是子进程 PID（proc 尚未被回收，PID 不会被复用）
        except OSError:
            pass
        _terminate_one(proc)
    try:
        proc.wait(timeout=wait)
    except subprocess.TimeoutExpired:
        pass


def finish(proc: subprocess.Popen, timeout: float) -> int:
    """正常结束：等主进程退出，再清掉它遗留的后代，返回退出码。超时则抛出 TimeoutExpired。"""
    if not IS_WIN and hasattr(os, "waitid") and getattr(proc, "sdd_mode", "") == "posix":
        end = time.monotonic() + timeout
        try:
            # WNOWAIT：确认已退出但不回收，PID / 组号仍归我们所有，killpg 不会误伤无关进程
            while os.waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG) is None:
                if time.monotonic() > end:
                    raise subprocess.TimeoutExpired(proc.args, timeout)
                time.sleep(0.02)
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except OSError:
                pass
        except ChildProcessError:      # 已被别处回收
            pass
        return proc.wait(timeout=5)
    rc = proc.wait(timeout=timeout)
    _terminate_job(proc)          # 主进程已退出：清掉遗留的后台后代，并等它们真正退出
    return rc


# ============================================================================ 临时目录
_rmtree = shutil.rmtree          # 测试可替换，用来模拟共享冲突
RMTREE_TIMEOUT = 3.0


def _inside(path, root) -> bool:
    try:
        return os.path.commonpath([os.path.abspath(path), os.path.abspath(root)]) == os.path.abspath(root)
    except ValueError:
        return False


def _make_handler(root):
    def handler(func, path, exc_info):
        """rmtree 的错误回调：
        - 文件不存在，算成功；
        - 权限错误，去掉只读属性后重试一次（Windows 的只读文件；POSIX 上是其父目录无写权限）。
          只改 root 之内的路径；
        - 其余错误抛出，交给外层的有界重试（例如共享冲突）。"""
        exc = exc_info[1] if isinstance(exc_info, tuple) else exc_info
        if isinstance(exc, FileNotFoundError):
            return
        if isinstance(exc, PermissionError) and _inside(path, root):
            try:
                os.chmod(path, stat.S_IWRITE | stat.S_IREAD | (stat.S_IEXEC if os.path.isdir(path) else 0))
                parent = os.path.dirname(os.path.abspath(path))
                if not IS_WIN and _inside(parent, root):
                    os.chmod(parent, stat.S_IRWXU)
                func(path)
                return
            except FileNotFoundError:
                return
            except OSError:
                pass
        raise exc
    return handler


def remove_tree(path: str, timeout: float = RMTREE_TIMEOUT) -> bool:
    """可靠删除"本次调用自己新建的"临时目录。只操作传入的这一个路径，不碰其它目录。
    Windows 上目录或其中文件仍被正在退出的进程占用（共享冲突，或当前目录未释放）时，
    以递增间隔有界重试；路径已不存在算成功。返回最终是否已删除。"""
    if not path:
        return True
    end = time.monotonic() + timeout
    delay = 0.01
    handler = _make_handler(path)
    while True:
        try:
            if sys.version_info >= (3, 12):
                _rmtree(path, onexc=handler)
            else:
                _rmtree(path, onerror=handler)
        except FileNotFoundError:
            return True
        except OSError:
            pass
        if not os.path.lexists(path):
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(min(delay, max(0.0, end - time.monotonic())))
        delay = min(delay * 2, 0.2)


def release(proc: subprocess.Popen):
    """关闭 Job 句柄（KILL_ON_JOB_CLOSE 会顺带结束任何残余）。可重复调用。"""
    with _LOCK:
        job = getattr(proc, "sdd_job", None)
        if job is not None:
            proc.sdd_job = None
            try:
                proc.sdd_backend.close(job)
            except Exception:
                pass
