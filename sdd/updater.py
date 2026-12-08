"""检查与准备升级（0.8.0）。纯 Python，不依赖 Qt，可单测。

- 只看 GitHub 上**已发布的稳定版**（/releases/latest 不含草稿和预发布）。
- 安装版：下载签名安装包，核对 SHA256SUMS.txt 与 Authenticode 签名，再静默覆盖安装。
- 便携版：下载 ZIP，核对后解压到旁边的新目录，旧目录原样保留。
- 数据目录（画布、截图、会话绑定）在 %APPDATA%，与程序目录无关，两种升级都不碰它。

签名规则：正在运行的程序带签名 → 新版必须由同一签名者签名且有效；
正在运行的程序没有签名（自己构建的版本）→ 只要求校验和一致，新版若带签名则必须有效。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import __version__
from .i18n import tr

REPO = "TeaFishMeow/OttoAI"
RELEASES_URL = f"https://github.com/{REPO}/releases"
LATEST_API = f"https://api.github.com/repos/{REPO}/releases/latest"
SUMS_NAME = "SHA256SUMS.txt"
EXE_NAME = "ShuoDeDaoLi.exe"
UNINSTALLER = "unins000.exe"          # Inno Setup 写在安装目录里的卸载程序：有它就是安装版
CHECK_INTERVAL = 12 * 3600


class UpdateError(RuntimeError):
    pass


# ---------------------------------------------------------------- 版本号
_VER = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:[-.]?(a|b|rc|alpha|beta)\.?(\d*))?$", re.I)
_PRE_RANK = {"a": 0, "alpha": 0, "b": 1, "beta": 1, "rc": 2}


def parse_version(s: str) -> Optional[tuple]:
    """'v0.8.1' → (0, 8, 1, 3, 0)；预发布排在同号正式版之前：'0.8.1-rc.2' → (0, 8, 1, 2, 2)。认不出返回 None。"""
    m = _VER.match((s or "").strip())
    if not m:
        return None
    major, minor, patch, pre, n = m.groups()
    rank = _PRE_RANK[pre.lower()] if pre else 3
    return int(major), int(minor), int(patch), rank, int(n or 0)


def is_newer(remote: str, local: str = __version__) -> bool:
    r, l_ = parse_version(remote), parse_version(local)
    return r is not None and l_ is not None and r > l_


# ---------------------------------------------------------------- Release 描述
@dataclass
class Asset:
    name: str
    url: str
    size: int = 0


@dataclass
class Release:
    version: str
    tag: str
    page: str
    notes: str = ""
    assets: dict = field(default_factory=dict)      # name -> Asset

    def installer(self) -> Optional[Asset]:
        return self.assets.get(f"OttoAI-{self.version}-windows-x64-setup.exe")

    def portable(self) -> Optional[Asset]:
        return self.assets.get(f"OttoAI-{self.version}-windows-x64.zip")

    def sums(self) -> Optional[Asset]:
        return self.assets.get(SUMS_NAME)


def parse_release(data: dict) -> Optional[Release]:
    """GitHub API 的一条 release → Release。草稿、预发布、标签不是版本号的返回 None。"""
    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None
    tag = str(data.get("tag_name") or "")
    v = parse_version(tag)
    if v is None or v[3] != 3:
        return None
    version = tag[1:] if tag[:1] in "vV" else tag
    assets = {}
    for a in data.get("assets") or []:
        name, url = a.get("name"), a.get("browser_download_url")
        if name and url:
            assets[name] = Asset(name, url, int(a.get("size") or 0))
    return Release(version, tag, data.get("html_url") or f"{RELEASES_URL}/tag/{tag}",
                   (data.get("body") or "")[:4000], assets)


def _request(url: str, accept: str = "application/octet-stream"):
    return urllib.request.Request(url, headers={"Accept": accept, "User-Agent": f"OttoAI-updater/{__version__}"})


def _latest_from_release_page(timeout):
    # Shared networks can exhaust GitHub's unauthenticated API quota. The public
    # latest link still resolves to the stable tag, and the manifest names its assets.
    with urllib.request.urlopen(_request(RELEASES_URL + "/latest", "text/html"), timeout=timeout) as page:
        dest = page.geturl()
    prefix = RELEASES_URL + "/tag/"
    if not dest.startswith(prefix):
        raise UpdateError(tr("updater.could_determine_github_stable_release"))
    tag = dest[len(prefix):]
    release = parse_release({"tag_name": tag, "html_url": dest})
    if release is None:
        raise UpdateError(tr("updater.unrecognized_stable_release_tag"))
    if is_newer(tag):
        base = f"{RELEASES_URL}/download/{tag}/"
        with urllib.request.urlopen(_request(base + SUMS_NAME), timeout=timeout) as response:
            names = parse_sums(response.read(65536).decode("utf-8"))
        for name in (SUMS_NAME, f"OttoAI-{release.version}-windows-x64.zip",
                     f"OttoAI-{release.version}-windows-x64-setup.exe"):
            if name == SUMS_NAME or name in names:
                release.assets[name] = Asset(name, base + name)
    return release


def fetch_latest(url: str = LATEST_API, timeout: float = 15) -> Optional[Release]:
    """最新的稳定版；没有发布过（404）返回 None。网络错误抛出。"""
    if not getattr(sys, "frozen", False):
        url = os.environ.get("SDD_UPDATE_URL") or url
    try:
        with urllib.request.urlopen(_request(url, "application/vnd.github+json"), timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        if url == LATEST_API and e.code in (403, 429):
            try:
                return _latest_from_release_page(timeout)
            except (OSError, ValueError) as fallback_error:
                raise UpdateError(tr("updater.checking_github_stable_release_failed").format(error=fallback_error)) from None
        raise UpdateError(tr("updater.update_check_failed_http").format(code=e.code)) from None
    except (OSError, ValueError) as e:
        raise UpdateError(tr("updater.update_check_failed").format(error=e)) from None
    return parse_release(data)


# ---------------------------------------------------------------- 运行方式
def install_kind(exe: str = "", frozen: Optional[bool] = None) -> str:
    """installer：安装版；portable：便携版；source：从源码运行（不自动升级）。"""
    frozen = getattr(sys, "frozen", False) if frozen is None else frozen
    if not frozen:
        return "source"
    exe = exe or sys.executable
    return "installer" if os.path.exists(os.path.join(os.path.dirname(exe), UNINSTALLER)) else "portable"


# ---------------------------------------------------------------- 下载与核对
def parse_sums(text: str) -> dict:
    """sha256sum 格式：'<hex>  <name>' 或 '<hex> *<name>'。"""
    out = {}
    for line in text.splitlines():
        m = re.match(r"^([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m:
            out[m.group(2)] = m.group(1).lower()
    return out


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url: str, dest: str, progress: Callable[[int], None] = None, cancel: Callable[[], bool] = None,
             timeout: float = 30) -> str:
    tmp = dest + ".part"
    try:
        with urllib.request.urlopen(_request(url), timeout=timeout) as r, open(tmp, "wb") as f:
            total = int(r.headers.get("content-length") or 0)
            got, last = 0, -1
            while True:
                if cancel and cancel():
                    raise UpdateError(tr("agents.cancelled"))
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                pct = got * 100 // total if total else -1
                if progress and pct != last:
                    progress(pct)
                    last = pct
        os.replace(tmp, dest)
    except UpdateError:
        raise
    except OSError as e:
        raise UpdateError(tr("updater.download_failed").format(error=e)) from None
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return dest


def authenticode(path: str) -> tuple:
    """(状态, 签名者 Subject)。状态：Valid / NotSigned / HashMismatch / … ；非 Windows 返回 ('Unsupported', '')。"""
    if sys.platform != "win32":
        return "Unsupported", ""
    ps = ("$s = Get-AuthenticodeSignature -LiteralPath $env:SDD_SIG_PATH; "
          "[Console]::Out.WriteLine($s.Status.ToString()); "
          "if ($s.SignerCertificate) { [Console]::Out.WriteLine($s.SignerCertificate.Subject) }")
    env = dict(os.environ, SDD_SIG_PATH=path)
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
                           capture_output=True, text=True, timeout=60, env=env,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"Error: {e}", ""
    lines = [ln.strip() for ln in r.stdout.splitlines() if ln.strip()]
    return (lines[0] if lines else "Error"), (lines[1] if len(lines) > 1 else "")


def check_signature(new_file: str, current_exe: str, sig: Callable[[str], tuple] = authenticode) -> str:
    """返回空字符串表示通过，否则是原因。"""
    cur_status, cur_subject = sig(current_exe)
    new_status, new_subject = sig(new_file)
    if cur_status == "Unsupported" and sys.platform != "win32":
        return ""
    if cur_status not in ("Valid", "NotSigned"):
        return tr("updater.could_verify_signature_current_program").format(status=cur_status)
    if cur_status == "Valid":
        if new_status != "Valid":
            return tr("updater.new_version_s_signature_invalid").format(status=new_status)
        if new_subject != cur_subject:
            return tr("updater.new_version_signed_different_signer").format(subject=new_subject)
        return ""
    if new_status not in ("Valid", "NotSigned"):
        return tr("updater.new_version_s_signature_invalid").format(status=new_status)
    return ""


def _safe_extract(zf: zipfile.ZipFile, dest: str):
    root = os.path.realpath(dest)
    for m in zf.infolist():
        target = os.path.realpath(os.path.join(dest, m.filename))
        if target != root and not target.startswith(root + os.sep):
            raise UpdateError(tr("updater.archive_contains_unsafe_path").format(name=m.filename))
    zf.extractall(dest)


def _find_exe(folder: str) -> str:
    for base, _dirs, files in os.walk(folder):
        if EXE_NAME in files and os.path.isdir(os.path.join(base, "_internal")):
            return os.path.join(base, EXE_NAME)
    raise UpdateError(tr("updater.not_found_in_the_archive").format(name=EXE_NAME))


def portable_target(current_exe: str, version: str) -> str:
    """便携版新目录：放在当前程序目录旁边，叫 OttoAI-<版本>；不可写就放到 %LOCALAPPDATA%\\OttoAI。"""
    parent = os.path.dirname(os.path.dirname(os.path.abspath(current_exe)))
    if not os.access(parent, os.W_OK):
        parent = os.path.join(os.environ.get("LOCALAPPDATA") or tempfile.gettempdir(), "OttoAI")
    base = os.path.join(parent, f"OttoAI-{version}")
    out, k = base, 2
    while os.path.exists(out):
        out, k = f"{base}-{k}", k + 1
    return out


@dataclass
class Prepared:
    kind: str           # installer | portable
    version: str
    path: str           # 安装包路径，或新便携目录里的 exe


def prepare(rel: Release, kind: str, current_exe: str, progress: Callable[[str], None] = None,
            cancel: Callable[[], bool] = None, workdir: str = "",
            sig: Callable[[str], tuple] = authenticode) -> Prepared:
    """下载、核对，便携版还解压。全部通过才返回；任何一步不对都抛 UpdateError，不留半成品。"""
    say = progress or (lambda s: None)
    asset = rel.installer() if kind == "installer" else rel.portable()
    if asset is None:
        package = tr("updater.installer") if kind == "installer" else tr("updater.portable_package")
        raise UpdateError(tr("updater.does_not_provide_a").format(version=rel.version, package=package))
    if rel.sums() is None:
        raise UpdateError(tr("updater.is_missing").format(version=rel.version, name=SUMS_NAME))
    if workdir:
        os.makedirs(workdir, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="OttoAI-update-", dir=workdir or None)
    sums_path = download(rel.sums().url, os.path.join(workdir, SUMS_NAME), cancel=cancel)
    with open(sums_path, "r", encoding="utf-8") as f:
        expected = parse_sums(f.read()).get(asset.name)
    if not expected:
        raise UpdateError(tr("updater.does_not_list").format(sums=SUMS_NAME, name=asset.name))
    dest = os.path.join(workdir, asset.name)
    download(asset.url, dest, lambda p: say(tr("updater.downloading").format(version=rel.version)
                                            + (tr("updater.text").format(pct=p) if p >= 0 else "…")), cancel)
    say(tr("updater.verifying"))
    if sha256_file(dest) != expected:
        os.remove(dest)
        raise UpdateError(tr("updater.downloaded_file_match_published_checksum"))
    if kind == "installer":
        why = check_signature(dest, current_exe, sig)
        if why:
            os.remove(dest)
            raise UpdateError(why)
        return Prepared(kind, rel.version, dest)

    target = portable_target(current_exe, rel.version)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    staging = tempfile.mkdtemp(prefix=".OttoAI-", dir=os.path.dirname(target))
    try:
        say(tr("updater.extracting"))
        with zipfile.ZipFile(dest) as zf:
            _safe_extract(zf, staging)
        exe = _find_exe(staging)
        why = check_signature(exe, current_exe, sig)
        if why:
            raise UpdateError(why)
        os.rename(os.path.dirname(exe), target)
        shutil.rmtree(staging, ignore_errors=True)
    except (OSError, zipfile.BadZipFile) as e:
        shutil.rmtree(staging, ignore_errors=True)
        raise UpdateError(tr("updater.extraction_failed").format(error=e)) from None
    except UpdateError:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    finally:
        if os.path.exists(dest):
            os.remove(dest)
    return Prepared(kind, rel.version, os.path.join(target, EXE_NAME))


def launch(p: Prepared, pid: int) -> None:
    """启动安装包或新便携版。它们会先等 pid 退出，所以调用后应立即退出本程序。"""
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if p.kind == "installer":
        argv = [p.path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                f"/DIR={os.path.dirname(sys.executable)}", f"/WAITPID={pid}"]
    else:
        argv = [p.path, f"--wait-pid={pid}", "--updated"]
    subprocess.Popen(argv, close_fds=True, creationflags=flags, cwd=os.path.dirname(p.path))


# ---------------------------------------------------------------- 什么时候能升级
def blockers(store, sessions=None, recorder=None) -> list:
    """升级前要等的事情（空列表 = 现在就可以升级）。
    正在回答的普通提问、Agent 正在回答或等你批准、还有排队没发出的消息、正在录屏。"""
    from .store import PENDING, STREAMING
    out = []
    if recorder is not None and getattr(recorder, "state", "") == "recording":
        out.append(tr("updater.recording_the_screen"))
    answering = [n for n in store.nodes.values() if n.status in (PENDING, STREAMING)]
    agent_busy = [s for s in store.sessions.values() if s.state in ("busy", "approval")]
    if sessions is not None:
        turns = set(getattr(sessions, "_turns", {})) | set(getattr(sessions, "_forks", {}))
    else:
        turns = set()
    # 会话里的一轮看会话状态，不看节点：找不到会话时节点会一直是"等待"，不能因此永远不升级
    if agent_busy or turns:
        waiting_ok = any(s.state == "approval" for s in agent_busy)
        out.append(tr("updater.the_agent_is_answering")
                   + (tr("updater.waiting_you_confirm_terminal") if waiting_ok else ""))
    if any(not n.session_id for n in answering):
        out.append(tr("updater.answer_still_progress"))
    queued = sum(len(store.queue_of(sid)) for sid in store.sessions)
    if queued:
        paused = any(s.queue_paused for s in store.sessions.values() if store.queue_of(s.id))
        out.append(tr("updater.queued_messages_remaining").format(n=queued)
                   + (tr("updater.queue_paused_continues_after_you") if paused else ""))
    return out


# ---------------------------------------------------------------- 新版启动时等旧版退出
def wait_for_pid(pid: int, timeout: float = 90) -> bool:
    """等进程退出。返回是否已经退出。"""
    if pid <= 0 or pid == os.getpid():
        return True
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k.WaitForSingleObject.restype = wintypes.DWORD
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        SYNCHRONIZE = 0x00100000
        h = k.OpenProcess(SYNCHRONIZE, False, pid)
        if not h:
            return ctypes.get_last_error() == 87  # ERROR_INVALID_PARAMETER，原进程已退出
        try:
            return k.WaitForSingleObject(h, int(timeout * 1000)) == 0
        finally:
            k.CloseHandle(h)
    end = time.time() + timeout
    while time.time() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            pass
        time.sleep(0.2)
    return False
