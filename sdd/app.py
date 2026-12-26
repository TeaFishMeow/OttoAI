"""入口：托盘常驻 + 全局快捷键 + 三个蒙版的调度。"""
from __future__ import annotations

import os
import sys
import tempfile
from contextlib import contextmanager

from PySide6.QtCore import QObject, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QCursor
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMenu, QMessageBox, QSystemTrayIcon

from . import APP_NAME, __version__, agents, theme
from .ai import Client
from .canvas import CanvasOverlay
from .capture import RegionSelector
from .config import data_dir, load_settings, save_settings
from .gloss import Explanations, GlossOverlay
from .icons import icon
from .qtutil import STYLE, app_icon, image_png
from PySide6.QtGui import QColor

# 托盘菜单是系统原生样式（Windows 上通常是浅色），图标用中性深灰，深浅背景都看得清
MENU_INK = QColor("#5b6270")
from .recorder import Recorder
from .sessions import SessionManager
from .settings_dialog import SettingsDialog
from .store import Store
from .winhooks import IS_WIN, HookThread, physical_to_logical


class Bridge(QObject):
    hotkey = Signal(str)
    mid = Signal(str, int, int)
    agents = Signal(object)


class App(QObject):
    def __init__(self, qapp, *, diagnostic=False):
        super().__init__()
        self.qapp = qapp
        self.settings = load_settings()
        self.settings.theme = theme.apply(getattr(self.settings, "theme", theme.DEFAULT), qapp)
        self.store = Store(data_dir())
        self.canvas = CanvasOverlay(self.store, self.settings, self.client, autosave=not diagnostic)
        self.canvas.request_gloss_view.connect(self.open_gloss_view)
        self.canvas.request_settings.connect(self.open_settings)
        self.canvas.request_capture.connect(self.start_from_canvas)
        self.canvas.toggle_middle.connect(self.set_middle_drag)
        self.canvas.request_session.connect(self.open_session_dialog)
        self.canvas.theme_chosen.connect(self.set_theme)
        # Agent 会话（tmux / psmux 里的交互式 Claude / Codex）
        self.sessions = SessionManager(self.store, self.settings)
        self.sessions.active = False                  # 画布显示时才轮询忙碌的会话
        self.canvas.set_sessions(self.sessions)
        self.session_dialog = None
        QTimer.singleShot(0, self.sessions.resume_pending)   # 上次退出时已送达、还没收到回答的那一轮接着等
        self.selector = None
        self.gloss_overlay = None
        self.explanations = Explanations(self)
        self.recorder = None
        self._quit_after_record = False
        self.settings_dialog = None

        self.bridge = Bridge()
        self.bridge.hotkey.connect(self.on_hotkey, Qt.QueuedConnection)
        self.bridge.mid.connect(self.on_mid, Qt.QueuedConnection)
        self.bridge.agents.connect(self._on_agents, Qt.QueuedConnection)
        self.hooks = None
        if diagnostic:
            # 临时自检与常驻实例可以并行，避免抢占全局热键、显示第二个托盘或启动更新检查。
            self.tray = QSystemTrayIcon(self)
            self.detect_agents()
            return
        self.start_hooks()
        from .update_tray import UpdateController
        self.updates = UpdateController(self)
        self.updates.changed.connect(self._refresh_update_actions)
        self._last_balloon = ""
        self._make_tray()
        self.detect_agents()
        refresh_autostart()
        self.updates.start()

    # ------------------------------------------------------------ 本机 CLI（免 Key）
    def detect_agents(self):
        """后台检测本机已安装/已登录的 Claude CLI、Codex CLI；不阻塞界面。"""
        if os.environ.get("SDD_NO_CLI_DETECT"):   # 测试/诊断：不探测，保留已注入的结果
            if not agents.REGISTRY.done:
                agents.REGISTRY.set({})
            return
        agents.REGISTRY.detect_async(self.bridge.agents.emit)

    def _on_agents(self, infos):
        self.canvas.update_provider_label()
        if self.settings_dialog is not None:
            self.settings_dialog.show_agents(infos)

    def client(self) -> Client:
        return Client.from_settings(self.settings)

    # ------------------------------------------------------------ 快捷键
    def start_hooks(self):
        if self.hooks:
            self.hooks.stop()
        s = self.settings
        self.hooks = HookThread({"capture": s.hotkey_capture, "canvas": s.hotkey_canvas, "gloss": s.hotkey_gloss,
                                 "record": s.hotkey_record},
                                self.bridge.hotkey.emit, self.bridge.mid.emit, s.middle_drag)
        self.hooks.start()
        if self.hooks.failed:
            QTimer.singleShot(1200, lambda: self.notify("快捷键不可用", "\n".join(self.hooks.failed)
                                                        + "\n可在设置里更换。"))

    def on_hotkey(self, name):
        {"capture": self.start_capture, "canvas": self.canvas.toggle, "gloss": self.start_gloss,
         "record": self.toggle_record}[name]()

    def start_from_canvas(self, mode):
        """画布工具条上的 截图/录屏/划线读屏：先隐藏画布（不截到自己），再开始框选。"""
        self.canvas.hide_canvas()
        fn = {"capture": self.start_capture, "record": self.toggle_record, "gloss": self.start_gloss}[mode]
        QTimer.singleShot(180, fn)

    def show_history(self):
        """从划线蒙版跳到划线历史（画布左侧面板）。"""
        if self.gloss_overlay is not None:
            self.gloss_overlay.close()
        self.canvas.show_canvas()
        self.canvas.b_hist.setChecked(True)
        self.canvas.history.search.setFocus()

    def set_middle_drag(self, on):
        if self.settings.middle_drag == on and (self.hooks is None or self.hooks.middle_drag == on):
            return
        self.settings.middle_drag = on
        save_settings(self.settings)
        if self.hooks:  # 鼠标钩子只在中键模式开启时安装：重启钩子线程
            self.start_hooks()
        if hasattr(self, "act_mid"):
            self.act_mid.setChecked(on)
        self.canvas.b_mid.setChecked(on)

    def on_mid(self, ev, x, y):
        if ev == "start":
            if self.selector is not None:
                return
            self._open_selector(self._on_capture_selected, "", external=True,
                                start=physical_to_logical(x, y))
        elif ev == "end" and self.selector is not None and self.selector.external:
            self.selector.finish_external()

    # ------------------------------------------------------------ 截图提问
    def _open_selector(self, on_selected, hint, external=False, start=None, mode="capture"):
        if self.selector is not None:
            self.selector.close()
        selector = RegionSelector(hint, external, start, mode=mode)
        self.selector = selector
        selector.selected.connect(on_selected)
        selector.destroyed.connect(lambda *_: setattr(self, "selector", None) if self.selector is selector else None)
        selector.show()

    def start_capture(self):
        self._open_selector(self._on_capture_selected, "")

    def _on_capture_selected(self, img, rect, frozen, screen):
        cap = self.store.add_capture_png(image_png(img), img.width(), img.height(),
                                         [rect.x(), rect.y(), rect.width(), rect.height()])
        self.canvas.start_carry(cap.id)

    # ------------------------------------------------------------ 录屏
    def toggle_record(self):
        """同一个快捷键：没在录 -> 框选并开始；正在录 -> 完成。"""
        if self.recorder is not None:
            self.recorder.stop()
            return
        self._open_selector(self._on_record_selected, "", mode="record")

    def _on_record_selected(self, img, rect, frozen, screen, grab_fn=None, show_chrome=True):
        s = self.settings
        rec = Recorder(self.store, screen, rect, s.record_fps, int(s.record_max_seconds),
                       hotkey=s.hotkey_record, grab_fn=grab_fn, show_chrome=show_chrome)
        self.recorder = rec
        rec.finished.connect(self._on_record_finished)
        rec.cancelled.connect(self._on_record_finished)
        rec.failed.connect(self._on_record_failed)
        rec.start()
        self._update_record_action()
        return rec

    def _on_record_failed(self, message):
        self.notify("录屏失败", message)
        self._on_record_finished()

    def _on_record_finished(self, cid=""):
        self.recorder = None
        self._update_record_action()
        if self._quit_after_record:
            QTimer.singleShot(0, self.quit)
        elif cid:
            self.canvas.start_carry(cid)

    def _update_record_action(self):
        if hasattr(self, "act_rec"):
            rec = self.recorder is not None and self.recorder.state == "recording"
            self.act_rec.setText(("完成录屏" if rec else "录屏") + f"\t{self.settings.hotkey_record}")

    # ------------------------------------------------------------ 划线
    def start_gloss(self):
        if self.gloss_overlay is not None:
            self.gloss_overlay.close()
        self._open_selector(self._on_gloss_selected, "", mode="gloss")

    def _on_gloss_selected(self, img, rect, frozen, screen):
        cap = self.store.add_capture_png(image_png(img), img.width(), img.height(),
                                         [rect.x(), rect.y(), rect.width(), rect.height()])
        self._show_gloss(GlossOverlay(self, cap.id, rect, frozen, screen))

    def open_gloss_view(self, capture_id, gloss_id):
        g = self.store.glosses.get(gloss_id) if gloss_id else self.store.gloss_for_capture(capture_id)
        try:
            overlay = GlossOverlay(self, capture_id, None, gloss=g, viewer=True)
        except FileNotFoundError as e:
            self.canvas.flash(str(e))
            return
        self.canvas.hide_canvas()
        self._show_gloss(overlay)

    def _show_gloss(self, ov):
        if self.gloss_overlay is not None:
            self.gloss_overlay.close()
        self.gloss_overlay = ov
        ov.closed.connect(lambda: setattr(self, "gloss_overlay", None) if self.gloss_overlay is ov else None)
        ov.show()

    # ------------------------------------------------------------ Agent 会话 / 主题
    def open_session_dialog(self, preset: str = ""):
        if self.session_dialog is not None:
            self.session_dialog.raise_()
            self.session_dialog.activateWindow()
            return
        from .session_dialog import SessionDialog
        d = SessionDialog(self.sessions, self.settings, preset)
        d.setWindowIcon(app_icon())
        d.setWindowFlag(Qt.WindowStaysOnTopHint)
        d.placed.connect(self.canvas.place_session_head)
        self.session_dialog = d
        d.finished.connect(lambda _r: setattr(self, "session_dialog", None))
        d.open()
        return d

    def set_theme(self, name: str):
        self.settings.theme = theme.apply(name, self.qapp)
        save_settings(self.settings)

    # ------------------------------------------------------------ 托盘
    def _make_tray(self, first=True):
        self.tray = QSystemTrayIcon(app_icon(), self)
        self.tray.setToolTip(f"说的道理 {__version__}")
        m = QMenu()
        s = self.settings
        # 升级：有新版时才出现在最上面
        self.act_update = m.addAction("", self._on_update_action)
        f = self.act_update.font()
        f.setBold(True)
        self.act_update.setFont(f)
        self.act_update_now = m.addAction("立即升级", self.updates.install_now)
        self.act_update_cancel = m.addAction("取消升级", self.updates.cancel)
        self.sep_update = m.addSeparator()
        m.addAction(icon("capture", MENU_INK), f"截图提问\t{s.hotkey_capture}", self.start_capture)
        self.act_rec = m.addAction(icon("record", MENU_INK), f"录屏\t{s.hotkey_record}", self.toggle_record)
        m.addAction(icon("card", MENU_INK), f"打开画布\t{s.hotkey_canvas}", self.canvas.show_canvas)
        m.addAction(icon("read", MENU_INK), f"划线读屏\t{s.hotkey_gloss}", self.start_gloss)
        m.addAction(icon("history", MENU_INK), "划线历史", self.show_history)
        m.addSeparator()
        self.act_mid = QAction(icon("mouse", MENU_INK), "中键模式", m, checkable=True,
                               checked=s.middle_drag)
        self.act_mid.toggled.connect(self.set_middle_drag)
        m.addAction(self.act_mid)
        if IS_WIN:
            self.act_auto = QAction("开机自启", m, checkable=True, checked=autostart_enabled())
            self.act_auto.toggled.connect(set_autostart)
            m.addAction(self.act_auto)
        m.addAction(icon("settings", MENU_INK), "设置…", self.open_settings)
        m.addAction(icon("folder", MENU_INK), "数据目录", lambda: open_path(self.store.data_dir))
        about = m.addMenu(f"关于 {__version__}")
        about.addAction("检查更新", lambda: self.updates.check(True))
        self.act_update_auto = QAction("自动检查更新", about, checkable=True,
                                       checked=bool(getattr(s, "update_check", True)))
        self.act_update_auto.toggled.connect(self.updates.set_auto)
        about.addAction(self.act_update_auto)
        about.addSeparator()
        about.addAction("主页", lambda: open_url(f"https://github.com/{updater_repo()}"))
        about.addAction("许可证", self.open_licenses)
        m.addSeparator()
        m.addAction(icon("close", MENU_INK), "退出", self.quit)
        self.tray_menu = m
        self.tray.setContextMenu(m)
        self.tray.activated.connect(lambda r: self.canvas.toggle() if r == QSystemTrayIcon.Trigger else None)
        self.tray.messageClicked.connect(self._on_balloon_clicked)
        self._refresh_update_actions()
        self.tray.show()
        if first:
            if getattr(self.store, "load_error", ""):
                self.notify("说的道理 · 画布存档有问题", self.store.load_error + "（点这里打开数据目录）", "store")
            elif "--updated" in sys.argv:
                self.notify("说的道理", f"已升级到 {__version__}")

    def notify(self, title, msg, kind=""):
        self._last_balloon = kind
        if QSystemTrayIcon.isSystemTrayAvailable() and self.tray.isVisible():
            self.tray.showMessage(title, msg, app_icon(), 6000 if kind else 4000)
        else:
            print(f"[{title}] {msg}")

    # ------------------------------------------------------------ 升级
    def _on_balloon_clicked(self):
        if self._last_balloon == "update":
            self.updates.upgrade()
        elif self._last_balloon == "store":
            open_path(self.store.data_dir)

    def _on_update_action(self):
        u = self.updates
        if u.state in ("available", "failed"):
            u.upgrade()

    def _refresh_update_actions(self):
        if not hasattr(self, "act_update"):
            return
        u = self.updates
        text = u.menu_text()
        self.act_update.setText(text)
        self.act_update.setVisible(bool(text))
        self.act_update.setEnabled(u.state in ("available", "failed"))
        self.act_update_now.setVisible(u.state == "waiting")
        self.act_update_cancel.setVisible(u.state in ("downloading", "waiting"))
        self.sep_update.setVisible(bool(text))
        if u.state in ("downloading", "waiting", "installing"):
            self.tray.setToolTip(f"说的道理 {__version__} · {text}")
        else:
            self.tray.setToolTip(f"说的道理 {__version__}")

    def quit_for_update(self, prepared):
        """保存一切，启动安装包 / 新便携版（它们会等本进程退出），然后退出。"""
        from . import updater
        self.store.save()
        save_settings(self.settings)
        try:
            updater.launch(prepared, os.getpid())
        except OSError as e:
            self.updates.state, self.updates.detail = "failed", f"无法启动新版：{e}"
            self.updates.changed.emit()
            self.notify("升级没有完成", f"无法启动新版：{e}")
            return
        self.quit()

    def open_licenses(self):
        base = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else \
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("licenses", "LICENSE"):
            p = os.path.join(base, name)
            if os.path.exists(p):
                open_path(p)
                return
        open_url(f"https://github.com/{updater_repo()}/blob/main/LICENSE")

    def open_settings(self):
        d = SettingsDialog(self.settings)
        d.setWindowIcon(app_icon())
        d.setWindowFlag(Qt.WindowStaysOnTopHint)
        d.redetect.connect(self.detect_agents)
        d.theme_preview.connect(lambda nm: theme.apply(nm, self.qapp))
        if agents.REGISTRY.done:
            d.show_agents(agents.REGISTRY.infos)
        self.settings_dialog = d
        before = theme.NAME
        ok = d.exec()
        self.settings_dialog = None
        if not ok and theme.NAME != before:
            theme.apply(before, self.qapp)            # 取消：恢复预览前的主题
        if ok:
            d.apply()
            self.settings.theme = theme.apply(self.settings.theme, self.qapp)
            save_settings(self.settings)
            self.canvas.composer.set_presets(self.settings.presets)
            self.canvas.update_provider_label()
            self.canvas.refresh_tips()
            self.canvas.reposition_overlays()
            self.canvas.view.bg_dirty()                   # 蒙版不透明度画在背景缓存里
            self.canvas.b_mid.setChecked(self.settings.middle_drag)
            self.start_hooks()
            self._make_tray_labels()

    def _make_tray_labels(self):
        self.tray.hide()
        self.tray.deleteLater()
        self._make_tray(first=False)

    def quit(self):
        if self.recorder is not None:
            self._quit_after_record = True
            self.recorder.stop()
            return
        if self.gloss_overlay is not None:
            self.gloss_overlay.close()
        self.explanations.cancel()
        self.canvas.shutdown_typesetting()
        self.sessions.shutdown()      # 只停止等待；终端里的 Agent 照常运行，下次启动接着收回答
        self.store.save()
        save_settings(self.settings)
        if self.hooks:
            self.hooks.stop()
        agents.kill_all()  # 不留下任何 CLI 子进程
        self.tray.hide()
        self.qapp.quit()


@contextmanager
def diagnostic_app(prefix):
    """把一次 CLI 自检用到的画布、会话和磁盘文件限制在同一次调用里。"""
    with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as home:
        previous = os.environ.get("SDD_HOME")
        os.environ["SDD_HOME"] = home
        try:
            app = App(QApplication.instance(), diagnostic=True)
            try:
                yield app
            finally:
                c = app.canvas
                c.hide()
                if app.gloss_overlay is not None:
                    app.gloss_overlay.close()
                app.explanations.cancel()
                app.sessions.shutdown()
                for task in c._tasks.values():
                    task.cancel()
                agents.kill_all()
                theme.unsubscribe(c._on_theme)
                for timer in (c._session_sync, c._flush, c._anim):
                    timer.stop()
                c.shutdown_typesetting()
                app.store._listeners.clear()
                c.deleteLater()
                app.deleteLater()
        finally:
            if previous is None:
                os.environ.pop("SDD_HOME", None)
            else:
                os.environ["SDD_HOME"] = previous


# ---------------------------------------------------------------- 系统集成
def _run_key():
    import winreg
    return winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0,
                          winreg.KEY_ALL_ACCESS)


def _launch_cmd():
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pyw = sys.executable.replace("python.exe", "pythonw.exe")
    return f'"{pyw}" -m sdd'


def autostart_enabled():
    try:
        import winreg
        with _run_key() as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(on):
    import winreg
    with _run_key() as k:
        if on:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, _launch_cmd())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


def refresh_autostart():
    """开机自启指向的是另一个目录里的程序（便携版搬到了新目录、改用安装版）时，改成指向现在这个。
    只在打包版、默认数据目录下做：源码运行和测试实例不碰使用者的自启项。"""
    if not IS_WIN or not getattr(sys, "frozen", False) or os.environ.get("SDD_HOME"):
        return
    try:
        import winreg
        with _run_key() as k:
            cur, _t = winreg.QueryValueEx(k, APP_NAME)
            if cur != _launch_cmd():
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, _launch_cmd())
    except OSError:
        pass


def updater_repo():
    from .updater import REPO
    return REPO


def open_url(url):
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QDesktopServices
    QDesktopServices.openUrl(QUrl(url))


_RUNNING_MUTEX = None


def hold_running_mutex():
    """安装程序用这个命名互斥量判断"说的道理"是否还在运行（覆盖安装前要等它退出）。"""
    global _RUNNING_MUTEX
    if IS_WIN and _RUNNING_MUTEX is None:
        import ctypes
        from ctypes import wintypes
        create = ctypes.WinDLL("kernel32").CreateMutexW
        create.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        create.restype = wintypes.HANDLE
        _RUNNING_MUTEX = create(None, False, "ShuoDeDaoLi-Running")


def open_path(p):
    if IS_WIN:
        os.startfile(p)  # noqa
    else:
        import subprocess
        subprocess.Popen(["xdg-open", p])


def main():
    # 公式精排、记录解析等后台线程是纯 Python，会占着 GIL。默认每 5ms 才交还一次，界面线程每次从 Qt 回到
    # Python（绘制、事件、动画的每一帧要来回很多次）都可能多等 5ms，流式回答时实测单次排版 p90 32ms、最长 78ms。
    # 1ms 时为 p90 约 15ms、最长约 30ms，后台多出的切换开销可以忽略。
    sys.setswitchinterval(0.001)
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    qapp = QApplication(sys.argv)
    qapp.setQuitOnLastWindowClosed(False)
    qapp.setApplicationName(APP_NAME)
    qapp.setWindowIcon(app_icon())
    qapp.setStyleSheet(STYLE)
    from . import diag, motion
    diag.install()                    # 未捕获的异常写进 数据目录\logs\sdd.log（打包版没有控制台）
    if motion.enabled():              # 菜单 / 工具提示 / 下拉框淡入（系统关了动画时保持 Qt 默认）
        for fx in (Qt.UI_FadeMenu, Qt.UI_FadeTooltip, Qt.UI_AnimateCombo):
            QApplication.setEffectEnabled(fx, True)

    if "--btw-check" in sys.argv:     # 顺便问整条路径的本机诊断（真实记录、真实对话框、真实 CLI）
        from .btwcheck import run as btw_run
        i = sys.argv.index("--btw-check")
        arg = sys.argv[i + 1] if len(sys.argv) > i + 1 and not sys.argv[i + 1].startswith("--") else ""
        return btw_run(arg, ask="--no-ask" not in sys.argv)
    if "--package-check" in sys.argv:
        from .selfcheck import check_package
        return check_package()
    if "--selfcheck" in sys.argv:
        from .selfcheck import run
        return run()
    if "--cli-check" in sys.argv:     # 用本机已登录的 Claude/Codex CLI 做合成图验收
        from .clicheck import run as cli_run
        i = sys.argv.index("--cli-check")
        which = sys.argv[i + 1] if len(sys.argv) > i + 1 and sys.argv[i + 1] in ("claude", "codex", "both") else "both"
        return cli_run(which)

    # 升级后启动的新便携版：先等旧版完全退出（否则会被单实例逻辑转交给旧版）
    for a in sys.argv:
        if a.startswith("--wait-pid="):
            from .updater import wait_for_pid
            try:
                if not wait_for_pid(int(a.split("=", 1)[1])):
                    return 1
            except ValueError:
                pass

    # 单实例（每个数据目录一个）：再次启动 = 打开画布
    from .config import instance_name
    name = instance_name()
    sock = QLocalSocket()
    sock.connectToServer(name)
    if sock.waitForConnected(300):
        sock.write(b"show")
        sock.flush()
        sock.waitForBytesWritten(300)
        if sys.stdout is not None:          # 打包的窗口程序没有 stdout
            print(f"handed off to running instance {name}", flush=True)
        return 0
    QLocalServer.removeServer(name)
    server = QLocalServer()
    server.listen(name)
    if not os.environ.get("SDD_HOME"):
        hold_running_mutex()

    try:
        app = App(qapp)
    except OSError as exc:
        server.close()
        QMessageBox.critical(None, "说的道理 · 启动失败",
                             f"无法打开或保存应用数据。请检查文件占用、磁盘空间和读写权限后重试。\n\n{exc}")
        return 1

    def on_conn():
        c = server.nextPendingConnection()
        c.readyRead.connect(lambda: (c.readAll(), app.canvas.show_canvas()))

    server.newConnection.connect(on_conn)
    qapp.aboutToQuit.connect(app.canvas.shutdown_typesetting)
    if "--canvas" in sys.argv:
        QTimer.singleShot(300, app.canvas.show_canvas)
    return qapp.exec()


if __name__ == "__main__":
    sys.exit(main())
