"""Win32 签名：所有句柄/WPARAM/LPARAM/LRESULT 必须是指针宽度（x64 上 8 字节）。
回归 Windows 实测问题：GetModuleHandleW 无 restype -> 句柄被截断 -> SetWindowsHookExW 失败(126)。
这里在任何平台上用假的 DLL 对象检查声明本身；真实调用由 tools/win_selfcheck.py 在 Windows 上验证。"""
import ctypes
from ctypes import wintypes

from sdd import winhooks


class FakeFn:
    argtypes = None
    restype = ctypes.c_int


class FakeLib:
    def __init__(self):
        self.fns = {}

    def __getattr__(self, name):
        if name.startswith("__") or name == "fns":
            raise AttributeError(name)
        return self.fns.setdefault(name, FakeFn())


PTR = ctypes.sizeof(ctypes.c_void_p)


def test_pointer_sized_signatures():
    u, k = FakeLib(), FakeLib()
    winhooks.declare_win32(u, k)
    # 返回句柄的函数
    for lib, name in ((k, "GetModuleHandleW"), (u, "SetWindowsHookExW"), (u, "WindowFromPoint"),
                      (u, "GetForegroundWindow")):
        assert ctypes.sizeof(lib.fns[name].restype) == PTR, name
    assert ctypes.sizeof(u.fns["CallNextHookEx"].restype) == PTR
    assert ctypes.sizeof(u.fns["DispatchMessageW"].restype) == PTR
    # 接收句柄/消息参数的函数
    assert u.fns["UnhookWindowsHookEx"].argtypes == [wintypes.HHOOK]
    a = u.fns["CallNextHookEx"].argtypes
    assert ctypes.sizeof(a[0]) == ctypes.sizeof(a[2]) == ctypes.sizeof(a[3]) == PTR
    a = u.fns["SetWindowsHookExW"].argtypes
    assert ctypes.sizeof(a[2]) == PTR  # HINSTANCE
    a = u.fns["PostThreadMessageW"].argtypes
    assert ctypes.sizeof(a[2]) == ctypes.sizeof(a[3]) == PTR
    for name in ("RegisterHotKey", "UnregisterHotKey", "SetWindowDisplayAffinity", "SetForegroundWindow",
                 "BringWindowToTop", "GetWindowThreadProcessId"):
        assert ctypes.sizeof(u.fns[name].argtypes[0]) == PTR, name
    # 钩子回调本身：返回 LRESULT，参数 WPARAM/LPARAM
    assert ctypes.sizeof(winhooks.LRESULT) == PTR
    assert ctypes.sizeof(winhooks.MSLLHOOKSTRUCT) == (32 if PTR == 8 else 24)
    assert winhooks.MSLLHOOKSTRUCT.dwExtraInfo.offset == (24 if PTR == 8 else 20)
    assert u.fns["WindowFromPoint"].argtypes == [winhooks.POINT32] and ctypes.sizeof(winhooks.POINT32) == 8


def test_hook_only_when_needed_flag():
    h = winhooks.HookThread({}, lambda n: None, lambda *a: None, middle_drag=False)
    h.start()  # 非 Windows 为空操作；Windows 上不会安装鼠标钩子
    assert h.hook_installed is False
    h.stop()
