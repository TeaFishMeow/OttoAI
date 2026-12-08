"""托盘里的升级流程（0.8.0）：检查 → 一键下载并核对 → 等 Agent 答完、排队消息发完 → 退出并安装 → 新版自动启动。"""
from __future__ import annotations

import os
import sys
import time

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices

from . import APP_NAME, __version__, diag, updater
from .config import save_settings
from .i18n import tr
from .qtutil import run_task

class UpdateController(QObject):
    changed = Signal()

    # idle · checking · available · downloading · waiting · installing · failed
    def __init__(self, app, kind: str = ""):
        super().__init__()
        self.app = app
        self.kind = kind or updater.install_kind()
        self.state = "idle"
        self.release = None
        self.prepared = None
        self.detail = ""
        self._first_detail = True
        self._task = None
        self._announced = set()
        self._waiting_since = 0.0
        self._ticks = 0
        self._periodic = QTimer(self, interval=updater.CHECK_INTERVAL * 1000, timeout=lambda: self.check(False))
        self._wait = QTimer(self, interval=3000, timeout=self._tick)

    # ------------------------------------------------------------ 检查
    @property
    def settings(self):
        return self.app.settings

    def start(self):
        if os.environ.get("SDD_NO_UPDATE_CHECK"):
            return
        if getattr(self.settings, "update_check", True):
            QTimer.singleShot(20_000, lambda: self.check(False))
        self._periodic.start()

    def check(self, manual: bool = True):
        if self.state in ("checking", "downloading", "waiting", "installing"):
            return
        if not manual and not getattr(self.settings, "update_check", True):
            return
        prev = self.state
        self.state = "checking"
        self.changed.emit()

        def done(rel):
            self._task = None
            if rel is not None and updater.is_newer(rel.version):
                self.release, self.state = rel, "available"
                self.changed.emit()
                if manual or rel.version not in self._announced:
                    self._announced.add(rel.version)
                    how = tr("update_tray.click_here_to_upgrade") if self.kind != "source" else tr("update_tray.click_here_open_download_page")
                    self.app.notify(tr("update_tray.is_available").format(app=tr("app.shuodedaoli"), version=rel.version),
                                    tr("update_tray.current_upgrade_tray_menu").format(current=__version__, how=how), kind="update")
                return
            self.state = "idle" if prev != "available" else prev
            self.changed.emit()
            if manual:
                self.app.notify(tr("update_tray.already_up_to_date"), f"{APP_NAME} {__version__}")

        def fail(msg):
            self._task = None
            self.state = "available" if self.release else "idle"
            self.changed.emit()
            diag.log("update.check_failed", error=msg)
            if manual:
                self.app.notify(tr("update_tray.update_check_failed"), msg)

        self._task = run_task(lambda _p: updater.fetch_latest(), done, fail)

    # ------------------------------------------------------------ 升级
    def upgrade(self):
        """托盘菜单 / 通知气泡上的"升级"。"""
        rel = self.release
        if rel is None:
            return
        if self.state == "failed":
            self.state = "available"
        if self.state != "available":
            return
        asset = rel.installer() if self.kind == "installer" else rel.portable()
        if self.kind == "source" or asset is None or sys.platform != "win32":
            QDesktopServices.openUrl(QUrl(rel.page))
            return
        self.state, self.detail = "downloading", tr("update_tray.downloading").format(version=rel.version)
        self.changed.emit()
        diag.log("update.start", version=rel.version, kind=self.kind)
        self._wait.start()            # 下载的同时就开始看能不能升级

        def work(progress, cancel):
            return updater.prepare(rel, self.kind, sys.executable, progress, cancel)

        def on_progress(text):
            self.detail = text
            self.changed.emit()

        def done(p):
            self._task = None
            self.prepared = p
            self.state = "waiting"
            self._waiting_since = time.time()
            self.changed.emit()
            self._tick()

        def fail(msg):
            self._task = None
            self._wait.stop()
            self.state, self.detail = "failed", msg
            self.changed.emit()
            diag.log("update.failed", version=rel.version, error=msg)
            self.app.notify(tr("app.upgrade_did_not_finish"), tr("update_tray.current_version_keeps_working_retry").format(msg=msg))

        self._task = run_task(work, done, fail, on_progress, with_cancel=True)

    def cancel(self):
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._wait.stop()
        self.prepared = None
        self.state, self.detail = ("available" if self.release else "idle"), ""
        self.changed.emit()

    def blockers(self) -> list:
        return updater.blockers(self.app.store, self.app.sessions, self.app.recorder)

    def _tick(self):
        if self.state not in ("downloading", "waiting"):
            self._wait.stop()
            return
        self._ticks += 1
        b = self.blockers()
        if b and not self.app.sessions.active and self._ticks % 3 == 0:
            self.app.sessions.check_all()      # 画布收起时会话不轮询：升级在等它，就主动核对一下状态
        if self.state == "downloading":
            return
        if b:
            self._waiting_since = time.time()
            text = "；".join(b)
            if text != self.detail:
                first = self._first_detail
                self._first_detail = False
                self.detail = text
                self.changed.emit()
                if first:
                    self.app.notify(tr("update_tray.downloaded").format(version=self.release.version),
                                    tr("update_tray.auto_upgrading_after_you_upgrade").format(what=text.split('（')[0]))
            return
        # A user can start a turn directly in the terminal while the canvas is hidden.
        # Wait for an observation made after the download before handing off the app.
        stale = [sid for sid, session in self.app.store.sessions.items() if session.checked < self._waiting_since]
        if stale:
            for sid in stale:
                self.app.sessions.check(sid)
            self.detail = tr("update_tray.checking_terminal_sessions")
            self._first_detail = True
            self.changed.emit()
            return
        self.install_now()

    def install_now(self):
        """不再等待，立即退出并安装。会话绑定和已送达的一轮会在新版启动后接着收。"""
        if self.prepared is None:
            return
        self._wait.stop()
        self.state, self.detail = "installing", tr("update_tray.upgrading_to").format(version=self.prepared.version)
        self.changed.emit()
        diag.log("update.install", version=self.prepared.version, kind=self.prepared.kind)
        self.app.quit_for_update(self.prepared)

    # ------------------------------------------------------------ 菜单文字
    def menu_text(self) -> str:
        rel = self.release
        if self.state == "available" and rel is not None:
            if self.kind == "source":
                return tr("update_tray.new_version_open_download_page").format(version=rel.version)
            return tr("update_tray.upgrade_to").format(version=rel.version)
        if self.state == "downloading":
            return self.detail or tr("update_tray.downloading_2")
        if self.state == "waiting":
            return (tr("update_tray.upgrade_to_waiting").format(version=rel.version, detail=self.detail)
                    if self.detail else tr("update_tray.upgrading_to").format(version=rel.version))
        if self.state == "installing":
            return self.detail
        if self.state == "failed":
            return tr("update_tray.upgrade_failed_click_to_retry")
        return ""

    def set_auto(self, on: bool):
        self.settings.update_check = bool(on)
        save_settings(self.settings)
        if on and self.state == "idle":
            self.check(False)
