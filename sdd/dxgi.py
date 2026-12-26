"""按画布所在的屏幕选输出它的那块显卡（Windows / DXGI）。

笔记本双显卡：外屏接独显、内屏接核显。Qt 的 D3D11 RHI 默认用第一块适配器；用别的显卡输出 RGB 帧时，
每一帧都要跨显卡拷到显示器的适配器上（Windows 上实测内屏 2560×1600 240Hz 只能跑 60 帧左右）。
Qt 6 没有设置适配器的 API，但创建 RHI 之前读环境变量 QT_D3D_ADAPTER_INDEX（见 Qt6Gui 里的日志
"Adapter %d: ... using this adapter"）。这里用 DXGI 枚举适配器和它输出的显示器，把屏幕对上适配器。

拿不到（非 Windows、DXGI 不可用、远程桌面）时返回 (None, "")，让 Qt 用默认适配器。"""
from __future__ import annotations

import ctypes
import os
import sys
import uuid

IS_WIN = sys.platform == "win32"
_ENV = "QT_D3D_ADAPTER_INDEX"
_ADAPTERS = None


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", ctypes.c_uint32), ("HighPart", ctypes.c_int32)]


class _ADAPTER_DESC1(ctypes.Structure):
    _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", ctypes.c_uint32),
                ("DeviceId", ctypes.c_uint32), ("SubSysId", ctypes.c_uint32), ("Revision", ctypes.c_uint32),
                ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                ("SharedSystemMemory", ctypes.c_size_t), ("AdapterLuid", _LUID), ("Flags", ctypes.c_uint32)]


class _OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("DeviceName", ctypes.c_wchar * 32), ("DesktopCoordinates", ctypes.c_long * 4),
                ("AttachedToDesktop", ctypes.c_int32), ("Rotation", ctypes.c_uint32),
                ("Monitor", ctypes.c_void_p)]


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


def _call(ptr: int, index: int, restype, argtypes, *args):
    """调用 COM 对象的第 index 个虚函数。ptr 是对象地址（即第一个成员：虚表指针的地址）。"""
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.c_void_p))[0]
    fn = ctypes.cast(vtbl, ctypes.POINTER(ctypes.c_void_p))[index]
    return ctypes.CFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn)(ptr, *args)


def _enum_adapters():
    if not IS_WIN:
        return []
    try:
        dxgi = ctypes.WinDLL("dxgi")
        create = dxgi.CreateDXGIFactory1
        create.argtypes = [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        create.restype = ctypes.c_long
        iid = _guid("770aae78-f26f-4dba-a829-253c83d1b387")      # IID_IDXGIFactory1
        factory = ctypes.c_void_p()
        if create(ctypes.byref(iid), ctypes.byref(factory)) != 0 or not factory.value:
            return []
        out, base = [], factory.value
        try:
            i = 0
            while True:
                adapter = ctypes.c_void_p()
                # IDXGIFactory1::EnumAdapters1(12)
                hr = _call(base, 12, ctypes.c_long, [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
                           i, ctypes.byref(adapter))
                if hr != 0 or not adapter.value:
                    break
                ap = adapter.value
                try:
                    desc = _ADAPTER_DESC1()
                    # IDXGIAdapter1::GetDesc1(10)
                    if _call(ap, 10, ctypes.c_long, [ctypes.POINTER(_ADAPTER_DESC1)], ctypes.byref(desc)) != 0:
                        desc.Description = ""
                    outputs = []
                    j = 0
                    while True:
                        output = ctypes.c_void_p()
                        # IDXGIAdapter::EnumOutputs(7)
                        hr = _call(ap, 7, ctypes.c_long, [ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)],
                                   j, ctypes.byref(output))
                        if hr != 0 or not output.value:
                            break
                        op = output.value
                        try:
                            od = _OUTPUT_DESC()
                            # IDXGIOutput::GetDesc(7)
                            if _call(op, 7, ctypes.c_long, [ctypes.POINTER(_OUTPUT_DESC)], ctypes.byref(od)) == 0:
                                r = od.DesktopCoordinates
                                outputs.append({"device": od.DeviceName,
                                                "rect": (int(r[0]), int(r[1]), int(r[2]), int(r[3])),
                                                "attached": bool(od.AttachedToDesktop)})
                        finally:
                            _call(op, 2, ctypes.c_uint32, [])       # Release
                        j += 1
                    out.append({"index": i, "description": desc.Description or "",
                                "vendor": int(desc.VendorId), "device": int(desc.DeviceId),
                                "flags": int(desc.Flags), "outputs": outputs})
                finally:
                    _call(ap, 2, ctypes.c_uint32, [])
                i += 1
        finally:
            _call(base, 2, ctypes.c_uint32, [])
        return out
    except Exception:
        return []


def adapters(refresh: bool = False):
    """枚举 DXGI 适配器：[{index, description, vendor, device, outputs: [{device, rect, attached}]}]。"""
    global _ADAPTERS
    if _ADAPTERS is None or refresh:
        _ADAPTERS = _enum_adapters()
    return _ADAPTERS


def _norm(s: str) -> str:
    return (s or "").strip().lower().replace("(r)", "").replace("(tm)", "").replace("®", "").replace("™", "")


def same_adapter(a: str, b: str) -> bool:
    """两个显卡名字是不是同一块（"NVIDIA GeForce RTX 5070 Ti Laptop GPU" 与 DXGI 的描述一致）。"""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return False
    return a == b or a in b or b in a or a.split("/")[0].strip() == b.split("/")[0].strip()


def _monitor_device(px: int, py: int) -> str:
    if not IS_WIN:
        return ""
    try:
        from ctypes import wintypes as W
        u = ctypes.WinDLL("user32")

        class MONITORINFOEX(ctypes.Structure):
            _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT), ("dwFlags", W.DWORD),
                        ("szDevice", W.WCHAR * 32)]

        u.MonitorFromPoint.argtypes = [W.POINT, W.DWORD]
        u.MonitorFromPoint.restype = W.HMONITOR
        u.GetMonitorInfoW.argtypes = [W.HMONITOR, ctypes.POINTER(MONITORINFOEX)]
        mon = u.MonitorFromPoint(W.POINT(int(px), int(py)), 2)       # MONITOR_DEFAULTTONEAREST
        mi = MONITORINFOEX()
        mi.cbSize = ctypes.sizeof(mi)
        if mon and u.GetMonitorInfoW(mon, ctypes.byref(mi)):
            return mi.szDevice
    except Exception:
        pass
    return ""


def screen_point(scr):
    """屏幕中心在 Windows 物理坐标里的位置（Qt 的屏幕原点不缩放、尺寸按 DPR 缩放，同 winhooks.physical_to_logical）。"""
    g = scr.geometry()
    dpr = scr.devicePixelRatio() or 1.0
    return int(g.x() + g.width() * dpr / 2), int(g.y() + g.height() * dpr / 2)


def adapter_for_screen(scr):
    """(适配器序号, 描述)：按屏幕输出的显示器（DXGI_OUTPUT_DESC.DeviceName）匹配；拿不到再按显卡名匹配。"""
    ads = adapters()
    if not ads:
        return None, ""
    try:
        px, py = screen_point(scr)
    except Exception:
        return (0, ads[0]["description"]) if len(ads) == 1 else (None, "")
    mon = _monitor_device(px, py)
    if mon:
        m = _norm(mon)
        for ad in ads:
            for o in ad["outputs"]:
                if _norm(o["device"]) == m:
                    return ad["index"], ad["description"]
    try:
        from .winhooks import screen_adapter
        name = screen_adapter(px, py)
    except Exception:
        name = ""
    if name:
        for ad in ads:
            if same_adapter(name, ad["description"]):
                return ad["index"], ad["description"]
    # 显示器坐标落在某个输出矩形里
    for ad in ads:
        for o in ad["outputs"]:
            l, t, r, b = o["rect"]
            if l <= px < r and t <= py < b:
                return ad["index"], ad["description"]
    if len(ads) == 1:
        return ads[0]["index"], ads[0]["description"]
    return None, ""


def select_for_screen(scr):
    """给这块屏选显卡并写 QT_D3D_ADAPTER_INDEX（必须在创建 QRhi 之前调用）。返回 (序号, 描述)。"""
    explicit = os.environ.get("SDD_COMPOSITOR_ADAPTER", "").strip()
    if explicit:
        try:
            idx = int(explicit)
            desc = next((a["description"] for a in adapters() if a["index"] == idx), "")
            os.environ[_ENV] = str(idx)
            return idx, desc
        except Exception:
            pass
    idx, desc = adapter_for_screen(scr)
    if idx is None:
        if os.environ.get("_SDD_ADAPTER_SET") == "1":
            os.environ.pop(_ENV, None)
            os.environ.pop("_SDD_ADAPTER_SET", None)
        return None, ""
    os.environ[_ENV] = str(idx)
    os.environ["_SDD_ADAPTER_SET"] = "1"
    return idx, desc
