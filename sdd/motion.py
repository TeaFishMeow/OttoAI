"""动效（v0.7.0）：按屏幕刷新率走的帧时钟 + 苹果式的缓动曲线 / 阻尼。

为什么不用 QPropertyAnimation：Qt 的动画驱动固定约 16ms 一拍（≈60Hz），144 / 240Hz 屏上也只有 60 帧。
这里用一个 PreciseTimer，间隔按屏幕刷新率算（240Hz → 4ms）；所有动画都按经过的真实时间求值，
哪一帧被重画拖慢了也只是少一帧，不会变慢或跳动。

关闭动效（一切立即到位）：
- 离屏 / minimal 平台（测试、截图）；
- 环境变量 SDD_MOTION=0（SDD_MOTION=1 强制打开，测试动效本身用）；
- Windows「显示动画」关闭（设置 → 辅助功能 → 视觉效果 → 动画效果），相当于 macOS 的「减弱动态效果」。
"""
from __future__ import annotations

import math
import os
import sys
import time

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication

_reduce_cache = (0.0, False)


def _system_reduce_motion() -> bool:
    global _reduce_cache
    now = time.monotonic()
    if now - _reduce_cache[0] < 5.0:
        return _reduce_cache[1]
    off = False
    if sys.platform == "win32":
        try:
            import ctypes
            val = ctypes.c_int(1)
            # SPI_GETCLIENTAREAANIMATION = 0x1042：「在 Windows 中显示动画」
            if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(val), 0):
                off = not val.value
        except Exception:
            off = False
    _reduce_cache = (now, off)
    return off


def enabled() -> bool:
    env = os.environ.get("SDD_MOTION")
    if env == "0":
        return False
    if env == "1":
        return True
    if QGuiApplication.platformName() in ("offscreen", "minimal"):
        return False
    return not _system_reduce_motion()


# ------------------------------------------------------------------ 曲线
def bezier(x1: float, y1: float, x2: float, y2: float):
    """CSS / Core Animation 的 cubic-bezier(x1, y1, x2, y2)：返回 t∈[0,1] → 进度 的函数。"""
    def coord(t, a, b):
        return ((1 - 3 * b + 3 * a) * t + (3 * b - 6 * a)) * t * t + 3 * a * t

    def slope(t, a, b):
        return 3 * (1 - 3 * b + 3 * a) * t * t + 2 * (3 * b - 6 * a) * t + 3 * a

    def f(x):
        if x <= 0:
            return 0.0
        if x >= 1:
            return 1.0
        t = x
        for _ in range(8):                      # 牛顿迭代，失败时二分
            d = slope(t, x1, x2)
            if abs(d) < 1e-6:
                break
            t2 = t - (coord(t, x1, x2) - x) / d
            if not 0 <= t2 <= 1:
                break
            t = t2
        else:
            return coord(t, y1, y2)
        lo, hi = 0.0, 1.0
        t = x
        for _ in range(30):
            v = coord(t, x1, x2)
            if abs(v - x) < 1e-5:
                break
            lo, hi = (t, hi) if v < x else (lo, t)
            t = (lo + hi) / 2
        return coord(t, y1, y2)
    return f


EASE_IN_OUT = bezier(0.42, 0.0, 0.58, 1.0)     # UIKit .easeInOut
EASE_OUT = bezier(0.0, 0.0, 0.58, 1.0)         # UIKit .easeOut
# 接近 iOS 默认弹簧（response 0.35~0.5、不回弹）的"快起慢停"：大部分位移在前 1/3 完成，尾巴很长很轻
SMOOTH = bezier(0.2, 0.8, 0.2, 1.0)
# 带一点点回弹的（≈ dampingFraction 0.82），只给"出现"类的小东西用
SNAPPY = bezier(0.3, 1.25, 0.5, 1.0)


def spring(t: float, response: float = 0.4, damping: float = 0.86) -> float:
    """SwiftUI 的 .spring(response:dampingFraction:) 的位移进度（初速度 0，从 0 走到 1），t 单位秒。"""
    if t <= 0:
        return 0.0
    w0 = 2 * math.pi / response
    if damping >= 1:
        return 1 - (1 + w0 * t) * math.exp(-w0 * t)
    wd = w0 * math.sqrt(1 - damping * damping)
    return 1 - math.exp(-damping * w0 * t) * (math.cos(wd * t) + damping * w0 / wd * math.sin(wd * t))


def approach(cur: float, target: float, dt: float, tau: float) -> float:
    """临界阻尼式的跟随：每一帧走剩下距离的 1 - e^(-dt/τ)。与帧率无关（60 / 240Hz 轨迹相同）。"""
    if tau <= 0:
        return target
    return target + (cur - target) * math.exp(-dt / tau)


def scroll_step(current: float, target: float, velocity: float, dt: float):
    """临界阻尼的解析解。连续滚轮输入保留速度，目标因文档重排缩短时也不越界。"""
    omega = 32.0
    distance = target - current
    if velocity * distance <= 0:
        velocity = 0.0
    elif abs(velocity) > omega * abs(distance):
        velocity = omega * distance
    slope = omega * distance - velocity
    decay = math.exp(-omega * dt)
    return target - (distance + slope * dt) * decay, (velocity + omega * slope * dt) * decay


def lerp(a, b, t):
    return a + (b - a) * t


# ------------------------------------------------------------------ 帧时钟
_preferred = None          # (屏幕名, 刷新率)：画布所在的那块屏


def prefer_screen(screen=None):
    """让帧时钟按这块屏的刷新率走（双屏 165 + 240 时不能取最大值，否则 165 屏上会打拍子、一顿一顿）。"""
    global _preferred
    if screen is None:
        if _preferred is not None:
            _preferred = None
            if _ticker is not None:
                _ticker.retune()
        return
    try:
        name, hz = screen.name(), float(screen.refreshRate() or 0)
    except Exception:
        return
    if not name or hz < 24:
        return
    hz = max(30.0, min(hz, 500.0))
    if _preferred != (name, hz):
        _preferred = (name, hz)
        if _ticker is not None:
            _ticker.retune()


def refresh_hz() -> float:
    if _preferred is not None:
        name, hz = _preferred
        try:
            for s in QGuiApplication.screens():
                if s.name() == name:
                    cur = float(s.refreshRate() or 0)
                    return max(30.0, min(cur if cur >= 24 else hz, 500.0))
        except Exception:
            pass
        prefer_screen(None)
    hz = 60.0
    try:
        for s in QGuiApplication.screens():
            hz = max(hz, float(s.refreshRate() or 0))
    except Exception:
        pass
    return max(30.0, min(hz, 500.0))


class Ticker(QObject):
    """全局帧时钟：订阅者 fn(now, dt) 返回 True 继续、False 结束。没有订阅者时停表，不空转。"""

    def __init__(self):
        super().__init__()
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._subs: dict = {}
        self._last = 0.0
        self._frame_ms = 16
        self._swap_timeout = 24

    def add(self, key, fn):
        self._subs[key] = fn
        if not self._timer.isActive():
            # 每轮动画只枚举一次屏幕，交换帧时只重置兜底定时器。
            hz = refresh_hz()
            self._swap_timeout = max(2, round(1500.0 / hz))
            self._frame_ms = max(1, round(1000.0 / hz))
            self._timer.setInterval(self._frame_ms)
            self._last = time.perf_counter()
            self._timer.start()

    def retune(self):
        """画布换到了另一块刷新率不同的屏：更新兜底定时器的节拍（不打断正在走的动画）。"""
        if not self._subs:
            return
        old = self._frame_ms
        hz = refresh_hz()
        self._swap_timeout = max(2, round(1500.0 / hz))
        self._frame_ms = max(1, round(1000.0 / hz))
        if self._timer.isActive() and self._timer.interval() == old:
            self._timer.setInterval(self._frame_ms)

    def on_swap(self):
        """GPU 视口每交换一帧调用一次（QOpenGLWidget.frameSwapped）：动画就在这时前进一步，
        于是每个画面刚好推进一次、按显示器的节拍走（像 CADisplayLink），不会和刷新率"打拍子"
        （165Hz 屏上 6ms 的定时器 = 166.7Hz，每隔半秒多一帧或少一帧，看起来是一顿）。
        定时器退为兜底：放宽到 1.5 帧，只在画面没在刷新（没有交换）时才走。"""
        if not self._subs:
            return
        now = time.perf_counter()
        if now - self._last >= 0.0015:
            self._advance(now)
        if self._subs:
            self._timer.start(self._swap_timeout)

    def remove(self, key):
        self._subs.pop(key, None)
        if not self._subs:
            self._timer.stop()

    def has(self, key) -> bool:
        return key in self._subs

    def _tick(self):
        # 交换中断后恢复正常帧率，避免一直以 1.5 帧为间隔运行。
        if not self._subs:
            return
        if self._timer.interval() != self._frame_ms:
            self._timer.setInterval(self._frame_ms)
        self._advance(time.perf_counter())

    def _advance(self, now):
        dt = min(0.05, max(0.0, now - self._last))    # 卡了一下（拖窗口、断点）也别一步跳太远
        self._last = now
        for key, fn in list(self._subs.items()):
            if self._subs.get(key) is not fn:
                continue
            try:
                keep = fn(now, dt)
            except Exception as exc:          # 一个动画出错不能拖垮整个时钟：记日志、停掉它
                keep = False
                try:
                    from . import diag
                    diag.exception("motion.tick", exc)
                except Exception:
                    pass
            if not keep and self._subs.get(key) is fn:
                del self._subs[key]
        if not self._subs:
            self._timer.stop()


_ticker = None


def ticker() -> Ticker:
    global _ticker
    if _ticker is None:
        _ticker = Ticker()
    return _ticker


class Anim:
    """一段按时间走的过渡。step(e) 收到已经过曲线的进度 0..1；finish() 立刻跳到终点。"""

    def __init__(self, key, duration, step, curve=SMOOTH, done=None):
        self.key, self.duration, self.step, self.curve, self.done = key, max(1e-3, duration), step, curve, done
        self.t0 = time.perf_counter()
        self.running = True

    def _frame(self, now, _dt):
        if not self.running:
            return False
        x = min(1.0, (now - self.t0) / self.duration)
        self.step(self.curve(x) if x < 1 else 1.0)
        if x >= 1:
            self._end()
            return False
        return True

    def _end(self):
        self.running = False
        if _running.get(self.key) is self:
            del _running[self.key]
        if self.done is not None:
            d, self.done = self.done, None
            d()

    def finish(self):
        if self.running:
            ticker().remove(self.key)
            self.step(1.0)
            self._end()

    def cancel(self):
        """停在当前位置，不调用 done。"""
        self.running = False
        self.done = None
        if _running.get(self.key) is self:
            del _running[self.key]
            ticker().remove(self.key)


def animate(key, duration, step, curve=SMOOTH, done=None) -> Anim:
    """同一个 key 的新动画顶替旧的（旧的停在原处，不跳终点）。动效关闭时立即 step(1) + done。"""
    old = _running.get(key)
    if old is not None and old.running:
        old.cancel()
    a = Anim(key, duration, step, curve, done)
    if not enabled():
        a.finish()
        return a
    _running[key] = a
    ticker().add(key, a._frame)
    return a


def stop(key):
    a = _running.pop(key, None)
    if a is not None:
        a.cancel()
    ticker().remove(key)


_running: dict = {}


# ------------------------------------------------------------------ 小部件的出现 / 消失
def fade_in(widget, duration=0.2, dx=0.0, dy=0.0):
    """小部件淡入，可选从 (dx, dy) 像素外滑到原位。用 QGraphicsOpacityEffect，结束后立即拿掉（效果会让重画变贵）。
    滑动期间外面又 move() 了它（比如输入框跟着节点走）：以新位置为准，不再滑。"""
    if not enabled() or widget is None:
        return
    from PySide6.QtWidgets import QGraphicsOpacityEffect
    eff = QGraphicsOpacityEffect(widget)
    eff.setOpacity(0.0)
    widget.setGraphicsEffect(eff)
    base = widget.pos()
    state = {"last": None}

    def step(e):
        try:
            eff.setOpacity(min(1.0, e * 1.15))
            if dx or dy:
                if state["last"] is not None and widget.pos() != state["last"]:
                    return                           # 被别人挪过了
                p = base.__class__(int(round(base.x() + dx * (1 - e))), int(round(base.y() + dy * (1 - e))))
                widget.move(p)
                state["last"] = p
        except RuntimeError:              # 小部件已经删掉
            stop(("fade", id(widget)))

    def done():
        try:
            if widget.graphicsEffect() is eff:
                widget.setGraphicsEffect(None)
        except RuntimeError:
            pass
    step(0.0)
    animate(("fade", id(widget)), duration, step, SMOOTH, done)


def window_fade(win, to: float, duration=0.16, done=None):
    """顶层窗口的整体不透明度过渡（打开 / 隐藏画布、对话框）。"""
    if not enabled():
        win.setWindowOpacity(to)
        if done:
            done()
        return
    start = win.windowOpacity()

    def step(e):
        try:
            win.setWindowOpacity(lerp(start, to, e))
        except RuntimeError:
            stop(("wfade", id(win)))
    animate(("wfade", id(win)), duration, step, EASE_OUT, done)
