"""Windows 全局快捷键（RegisterHotKey）与"中键模式"低级鼠标钩子（WH_MOUSE_LL）。

都跑在同一个后台线程的消息循环里，通过回调把事件交给 Qt（回调里只 emit Qt 信号）。
非 Windows 平台上整个模块是空操作，便于在 Linux 上开发测试。

中键模式的细节：
- 中键按下时先"吞掉"（应用收不到），记录起点；
- 移动超过阈值 -> 认为是拖动截图，通知 Qt 开始框选；松开时通知结束；
- 没移动就松开 -> 用 SendInput 原样补发一次中键点击（带注入标记，钩子放行），
  所以浏览器里中键点开链接、自动滚动等都不受影响。
"""
from __future__ import annotations

import sys
import threading
from typing import Callable, Optional

IS_WIN = sys.platform == "win32"

MODS = {"ctrl": 0x0002, "control": 0x0002, "alt": 0x0001, "shift": 0x0004, "win": 0x0008, "super": 0x0008}
MOD_NOREPEAT = 0x4000
NAMED_VK = {
    "space": 0x20, "tab": 0x09, "enter": 0x0D, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08,
    "insert": 0x2D, "delete": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28, "`": 0xC0, "-": 0xBD, "=": 0xBB,
    "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE, ",": 0xBC, ".": 0xBE, "/": 0xBF, "\\": 0xDC,
    "pause": 0x13, "scrolllock": 0x91, "printscreen": 0x2C,
}


def parse_hotkey(s: str) -> Optional[tuple[int, int]]:
    """'Ctrl+Alt+Q' -> (mods, vk)。无法解析返回 None。"""
    if not s:
        return None
    parts = [p.strip().lower() for p in s.replace(" ", "").split("+") if p.strip()]
    if not parts:
        return None
    mods, vk = 0, None
    for p in parts:
        if p in MODS:
            mods |= MODS[p]
        elif len(p) == 1 and (p.isalpha() or p.isdigit()):
            vk = ord(p.upper())
        elif p.startswith("f") and p[1:].isdigit() and 1 <= int(p[1:]) <= 24:
            vk = 0x70 + int(p[1:]) - 1
        elif p in NAMED_VK:
            vk = NAMED_VK[p]
        else:
            return None
    if vk is None:
        return None
    return mods, vk


def _wintypes():
    import ctypes
    from ctypes import wintypes
    LRESULT = ctypes.c_ssize_t
    HOOKPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM) \
        if hasattr(ctypes, "WINFUNCTYPE") else ctypes.CFUNCTYPE(LRESULT, ctypes.c_int, wintypes.WPARAM,
                                                                 wintypes.LPARAM)

    # 显式宽度：与 Windows ABI 一致（LONG/DWORD=4 字节，ULONG_PTR=指针宽度），在任何平台上布局相同
    class POINT32(ctypes.Structure):
        _fields_ = [("x", ctypes.c_int32), ("y", ctypes.c_int32)]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [("pt", POINT32), ("mouseData", ctypes.c_uint32), ("flags", ctypes.c_uint32),
                    ("time", ctypes.c_uint32), ("dwExtraInfo", ctypes.c_size_t)]

    return LRESULT, HOOKPROC, MSLLHOOKSTRUCT, POINT32


LRESULT = HOOKPROC = MSLLHOOKSTRUCT = POINT32 = None


def declare_win32(user32, kernel32):
    """为用到的每个 Win32 函数声明完整签名。
    关键：句柄（HMODULE/HHOOK/HWND）与 WPARAM/LPARAM/LRESULT 在 x64 上是 8 字节，
    ctypes 默认按 int（4 字节）处理返回值会截断句柄——这就是 GetModuleHandleW(None)
    返回值被截断、SetWindowsHookExW 失败(126) 的原因。"""
    global LRESULT, HOOKPROC, MSLLHOOKSTRUCT, POINT32
    import ctypes
    from ctypes import wintypes as w
    LRESULT, HOOKPROC, MSLLHOOKSTRUCT, POINT32 = _wintypes()
    sig = {
        (kernel32, "GetModuleHandleW"): ([w.LPCWSTR], w.HMODULE),
        (kernel32, "GetCurrentThreadId"): ([], w.DWORD),
        (kernel32, "GetCurrentProcessId"): ([], w.DWORD),
        (user32, "SetWindowsHookExW"): ([ctypes.c_int, HOOKPROC, w.HINSTANCE, w.DWORD], w.HHOOK),
        (user32, "UnhookWindowsHookEx"): ([w.HHOOK], w.BOOL),
        (user32, "CallNextHookEx"): ([w.HHOOK, ctypes.c_int, w.WPARAM, w.LPARAM], LRESULT),
        (user32, "RegisterHotKey"): ([w.HWND, ctypes.c_int, w.UINT, w.UINT], w.BOOL),
        (user32, "UnregisterHotKey"): ([w.HWND, ctypes.c_int], w.BOOL),
        (user32, "GetMessageW"): ([ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT], w.BOOL),
        (user32, "TranslateMessage"): ([ctypes.POINTER(w.MSG)], w.BOOL),
        (user32, "DispatchMessageW"): ([ctypes.POINTER(w.MSG)], LRESULT),
        (user32, "PostThreadMessageW"): ([w.DWORD, w.UINT, w.WPARAM, w.LPARAM], w.BOOL),
        (user32, "SendInput"): ([w.UINT, ctypes.c_void_p, ctypes.c_int], w.UINT),
        (user32, "WindowFromPoint"): ([POINT32], w.HWND),
        (user32, "GetWindowThreadProcessId"): ([w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD),
        (user32, "GetForegroundWindow"): ([], w.HWND),
        (user32, "SetForegroundWindow"): ([w.HWND], w.BOOL),
        (user32, "BringWindowToTop"): ([w.HWND], w.BOOL),
        (user32, "AttachThreadInput"): ([w.DWORD, w.DWORD, w.BOOL], w.BOOL),
        (user32, "SetWindowDisplayAffinity"): ([w.HWND, w.DWORD], w.BOOL),
    }
    for (lib, name), (args, res) in sig.items():
        fn = getattr(lib, name)
        fn.argtypes = args
        fn.restype = res
    return sig


_LIBS = None


def win32_libs():
    """私有的 WinDLL 实例（不污染全局 ctypes.windll 上别人设置的签名）。"""
    global _LIBS
    if _LIBS is None:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        declare_win32(user32, kernel32)
        _LIBS = (user32, kernel32)
    return _LIBS


class HookThread:
    """hotkeys: {name: "Ctrl+Alt+Q"}；on_hotkey(name)；
    on_mid(event, x, y) event ∈ {"start", "end", "cancel"}，坐标为物理像素。"""

    DRAG_THRESHOLD = 6

    def __init__(self, hotkeys: dict, on_hotkey: Callable[[str], None],
                 on_mid: Callable[[str, int, int], None], middle_drag: bool):
        self.hotkeys = dict(hotkeys)
        self.on_hotkey = on_hotkey
        self.on_mid = on_mid
        self.middle_drag = middle_drag
        self.failed: list[str] = []
        self._thread: Optional[threading.Thread] = None
        self._tid = 0
        self._ready = threading.Event()
        self.hook_installed = False

    def start(self):
        if not IS_WIN:
            return
        self._thread = threading.Thread(target=self._run, name="sdd-hooks", daemon=True)
        self._thread.start()
        self._ready.wait(3)

    def stop(self):
        if not IS_WIN or not self._thread:
            return
        user32, _k = win32_libs()
        user32.PostThreadMessageW(self._tid, 0x0012, 0, 0)  # WM_QUIT
        self._thread.join(2)
        self._thread = None

    # ------------------------------------------------------------ 线程主体
    def _run(self):
        import ctypes
        from ctypes import wintypes

        user32, kernel32 = win32_libs()
        self._tid = kernel32.GetCurrentThreadId()

        ids = {}
        labels = {"capture": "截图提问", "canvas": "打开画布", "gloss": "划线读屏", "record": "录屏"}
        for i, (name, spec) in enumerate(self.hotkeys.items(), start=1):
            if not (spec or "").strip():
                continue                          # 设置里留空 = 不用这个快捷键，不算失败
            hk = parse_hotkey(spec)
            label = labels.get(name, name)
            if not hk:
                self.failed.append(f"{label}：无法识别 {spec}")
                continue
            if not user32.RegisterHotKey(None, i, hk[0] | MOD_NOREPEAT, hk[1]):
                self.failed.append(f"{label}：{spec} 已被其他程序占用")
                continue
            ids[i] = name

        WM_MOUSEMOVE, WM_MBUTTONDOWN, WM_MBUTTONUP = 0x0200, 0x0207, 0x0208
        LLMHF_INJECTED = 0x01
        state = {"down": False, "drag": False, "x": 0, "y": 0}

        def send_middle_click():
            class MOUSEINPUT(ctypes.Structure):
                _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                            ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                            ("dwExtraInfo", ctypes.c_size_t)]

            class INPUT(ctypes.Structure):
                class _U(ctypes.Union):
                    _fields_ = [("mi", MOUSEINPUT), ("_pad", ctypes.c_byte * 32)]
                _anonymous_ = ("u",)
                _fields_ = [("type", wintypes.DWORD), ("u", _U)]

            arr = (INPUT * 2)()
            arr[0].type = arr[1].type = 0
            arr[0].mi.dwFlags = 0x0020  # MIDDLEDOWN
            arr[1].mi.dwFlags = 0x0040  # MIDDLEUP
            user32.SendInput(2, ctypes.cast(arr, ctypes.c_void_p), ctypes.sizeof(INPUT))

        my_pid = kernel32.GetCurrentProcessId()

        def over_own_window(pt):
            """光标下是我们自己的窗口（画布蒙版等）时不拦截中键，画布里中键拖动 = 平移。"""
            hwnd = user32.WindowFromPoint(pt)
            if not hwnd:
                return False
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            return pid.value == my_pid

        def proc(nCode, wParam, lParam):
            # 全局钩子：系统里每一次鼠标移动都会进到这里（要拿 GIL）。没按中键时的移动是绝大多数，
            # 不解结构体、不做判断，立刻交还，免得界面线程忙时拖慢整个系统的指针。
            if wParam == WM_MOUSEMOVE and not state["down"]:
                return user32.CallNextHookEx(None, nCode, wParam, lParam)
            if nCode == 0 and self.middle_drag:
                info = ctypes.cast(lParam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                injected = info.flags & LLMHF_INJECTED
                x, y = info.pt.x, info.pt.y
                if wParam == WM_MBUTTONDOWN and not injected and not over_own_window(info.pt):
                    state.update(down=True, drag=False, x=x, y=y)
                    return 1
                if wParam == WM_MOUSEMOVE and state["down"] and not state["drag"]:
                    if abs(x - state["x"]) + abs(y - state["y"]) > self.DRAG_THRESHOLD:
                        state["drag"] = True
                        self.on_mid("start", state["x"], state["y"])
                elif wParam == WM_MBUTTONUP and state["down"] and not injected:
                    was_drag = state["drag"]
                    state.update(down=False, drag=False)
                    if was_drag:
                        self.on_mid("end", x, y)
                    else:
                        threading.Thread(target=send_middle_click, daemon=True).start()
                    return 1
            return user32.CallNextHookEx(None, nCode, wParam, lParam)

        hook = None
        if self.middle_drag:  # 只在需要时安装全局鼠标钩子
            self._proc = HOOKPROC(proc)  # 保持引用，防止被回收
            hook = user32.SetWindowsHookExW(14, self._proc, kernel32.GetModuleHandleW(None), 0)
            if not hook:
                self.failed.append(f"中键模式无法启用（错误码 {ctypes.get_last_error()}）")
        self.hook_installed = bool(hook)
        self._ready.set()

        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312 and msg.wParam in ids:  # WM_HOTKEY
                try:
                    self.on_hotkey(ids[msg.wParam])
                except Exception as e:
                    print("[hooks]", e, file=sys.stderr)
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        for i in ids:
            user32.UnregisterHotKey(None, i)
        if hook:
            user32.UnhookWindowsHookEx(hook)


def exclude_from_capture(winid: int):
    """让蒙版窗口不出现在截图里（Win10 2004+），这样在蒙版打开时截屏/实时划线也能拍到下面真实的屏幕。"""
    if not IS_WIN:
        return False
    try:
        u, _k = win32_libs()
        return bool(u.SetWindowDisplayAffinity(int(winid), 0x11))
    except Exception:
        return False


def gpu_alpha_window(winid) -> str:
    """GPU（OpenGL）画的半透明顶层窗口：去掉 WS_EX_LAYERED，改由 DWM 按逐像素 alpha 直接在 GPU 上合成。

    Qt 给"无边框 + 透明背景"的窗口一律加 WS_EX_LAYERED。分层窗口里的 OpenGL 画面每一帧都要从显存读回内存、
    再由 CPU 合成：Windows 4K 实测每帧被这一步卡住约 25ms（34 帧/秒，比软件路线还慢）。
    不分层 + DwmEnableBlurBehindWindow（区域给一个空矩形 → 不模糊，只打开 alpha 合成），
    和 GLFW 的透明帧缓冲是同一个做法。Qt 改窗口不透明度时会把 WS_EX_LAYERED 加回去，所以淡入淡出之后要再调一次。
    返回做了什么（诊断用）；不是 Windows 返回空串。"""
    if not IS_WIN:
        return ""
    try:
        import ctypes
        from ctypes import wintypes as W
        u = ctypes.WinDLL("user32", use_last_error=True)
        g = ctypes.WinDLL("gdi32")
        d = ctypes.WinDLL("dwmapi")
        LONG_PTR = ctypes.c_ssize_t
        u.GetWindowLongPtrW.argtypes = [W.HWND, ctypes.c_int]
        u.GetWindowLongPtrW.restype = LONG_PTR
        u.SetWindowLongPtrW.argtypes = [W.HWND, ctypes.c_int, LONG_PTR]
        u.SetWindowLongPtrW.restype = LONG_PTR
        u.SetWindowPos.argtypes = [W.HWND, W.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, W.UINT]
        g.CreateRectRgn.argtypes = [ctypes.c_int] * 4
        g.CreateRectRgn.restype = W.HRGN
        g.DeleteObject.argtypes = [W.HGDIOBJ]

        class BLURBEHIND(ctypes.Structure):
            _fields_ = [("dwFlags", W.DWORD), ("fEnable", W.BOOL), ("hRgnBlur", W.HRGN),
                        ("fTransitionOnMaximized", W.BOOL)]
        d.DwmEnableBlurBehindWindow.argtypes = [W.HWND, ctypes.POINTER(BLURBEHIND)]
        hwnd = W.HWND(int(winid))
        GWL_EXSTYLE, WS_EX_LAYERED = -20, 0x00080000
        ex = u.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
        did = []
        if ex & WS_EX_LAYERED:
            u.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, ex & ~WS_EX_LAYERED)
            did.append("unlayered")
        rgn = g.CreateRectRgn(0, 0, -1, -1)
        bb = BLURBEHIND(0x1 | 0x2, True, rgn, False)          # DWM_BB_ENABLE | DWM_BB_BLURREGION
        hr = d.DwmEnableBlurBehindWindow(hwnd, ctypes.byref(bb))
        g.DeleteObject(rgn)
        did.append(f"blurbehind={hr & 0xffffffff:#x}")
        if "unlayered" in did:   # SWP_NOMOVE|NOSIZE|NOZORDER|NOACTIVATE|FRAMECHANGED
            u.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0002 | 0x0001 | 0x0004 | 0x0010 | 0x0020)
        return " ".join(did)
    except Exception as e:
        return f"error {e}"


def screen_adapter(x: int, y: int) -> str:
    """物理坐标 (x, y) 所在显示器由哪块显卡输出（"NVIDIA GeForce …" / "Intel(R) …"）。诊断用：
    笔记本上内屏常接核显，独显画的帧要跨显卡拷过去。拿不到返回空串。"""
    if not IS_WIN:
        return ""
    try:
        import ctypes
        from ctypes import wintypes as W
        u = ctypes.WinDLL("user32")

        class MONITORINFOEX(ctypes.Structure):
            _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD),
                        ("szDevice", W.WCHAR * 32)]

        class DISPLAY_DEVICE(ctypes.Structure):
            _fields_ = [("cb", W.DWORD), ("DeviceName", W.WCHAR * 32), ("DeviceString", W.WCHAR * 128),
                        ("StateFlags", W.DWORD), ("DeviceID", W.WCHAR * 128), ("DeviceKey", W.WCHAR * 128)]
        u.MonitorFromPoint.argtypes = [W.POINT, W.DWORD]
        u.MonitorFromPoint.restype = W.HMONITOR
        u.GetMonitorInfoW.argtypes = [W.HMONITOR, ctypes.POINTER(MONITORINFOEX)]
        u.EnumDisplayDevicesW.argtypes = [W.LPCWSTR, W.DWORD, ctypes.POINTER(DISPLAY_DEVICE), W.DWORD]
        mon = u.MonitorFromPoint(W.POINT(int(x), int(y)), 2)          # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFOEX()
        mi.cbSize = ctypes.sizeof(mi)
        if not u.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return ""
        i = 0
        while True:
            dd = DISPLAY_DEVICE()
            dd.cb = ctypes.sizeof(dd)
            if not u.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
                return ""
            if dd.DeviceName == mi.szDevice:
                return dd.DeviceString
            i += 1
    except Exception:
        return ""


def force_foreground(winid):
    """从托盘/快捷键唤起时确保蒙版拿到键盘焦点（Windows 对抢前台有限制）。"""
    if not IS_WIN:
        return
    try:
        u, k = win32_libs()
        hwnd = int(winid)
        fg = u.GetForegroundWindow()
        t_fg = u.GetWindowThreadProcessId(fg, None) if fg else 0
        t_me = k.GetCurrentThreadId()
        attached = bool(t_fg and t_fg != t_me and u.AttachThreadInput(t_fg, t_me, True))
        u.BringWindowToTop(hwnd)
        u.SetForegroundWindow(hwnd)
        if attached:
            u.AttachThreadInput(t_fg, t_me, False)
    except Exception as e:
        print("[force_foreground]", e, file=sys.stderr)


def physical_to_logical(x: int, y: int):
    """物理像素 -> Qt 逻辑坐标（多显示器/缩放下尽量准确）。"""
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QGuiApplication
    for scr in QGuiApplication.screens():
        g = scr.geometry()
        dpr = scr.devicePixelRatio()
        # Qt 在 Windows 上：屏幕原点（物理）= 逻辑原点 * 1（原点不缩放），尺寸按 dpr 缩放
        px0, py0 = g.x(), g.y()
        if px0 <= x < px0 + g.width() * dpr and py0 <= y < py0 + g.height() * dpr:
            return QPoint(int(px0 + (x - px0) / dpr), int(py0 + (y - py0) / dpr))
    return QPoint(x, y)
