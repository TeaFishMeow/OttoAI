"""升级：版本比较、Release 解析、下载核对、便携版解压、什么时候可以升级。只用本地假服务和合成数据。"""
import hashlib
import json
import os
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sdd import updater
from sdd.store import DRAFT, PENDING, Store


@pytest.fixture(autouse=True)
def chinese_messages():
    """Messages are localized at runtime: assert against the Chinese catalog, then restore the language."""
    from sdd import i18n
    before = i18n.language()
    i18n.set_language("zh")
    yield
    i18n.set_language(before)


def catalog_text(key: str) -> str:
    """The Chinese text of a catalog key (what a user sees with the default Chinese UI)."""
    from sdd import i18n
    return i18n.catalog("zh")[key]


def test_version_order():
    assert updater.is_newer("v0.8.1", "0.8.0")
    assert updater.is_newer("0.10.0", "0.9.9")
    assert not updater.is_newer("v0.8.0", "0.8.0")
    assert not updater.is_newer("0.7.9", "0.8.0")
    assert updater.is_newer("0.8.0", "0.8.0-rc.2")
    assert not updater.is_newer("0.8.0-rc.2", "0.8.0")
    assert not updater.is_newer("nightly", "0.8.0")


def test_update_rechecks_idle_terminal_before_handoff(tmp_path, qapp):
    from types import SimpleNamespace
    import time
    from sdd.update_tray import UpdateController

    store, ses, _ = _store_with_session(tmp_path)
    checked, launched = [], []
    app = SimpleNamespace(store=store, sessions=SimpleNamespace(active=False, check=checked.append),
                          recorder=None, quit_for_update=launched.append, notify=lambda *args: None)
    controller = UpdateController(app, kind="installer")
    controller.release = updater.parse_release(_release())
    controller.prepared = updater.Prepared("installer", "0.9.0", "setup.exe")
    controller.state = "waiting"
    controller._waiting_since = time.time()
    controller._tick()
    assert checked == [ses.id] and not launched
    ses.checked, ses.state = time.time(), "busy"
    app.sessions.check_all = lambda: None
    controller._tick()
    assert not launched
    ses.checked, ses.state = time.time(), "idle"
    controller._tick()
    assert launched == [controller.prepared]


def _release(**kw):
    d = {"tag_name": "v0.9.0", "html_url": "https://example.invalid/r", "draft": False, "prerelease": False,
         "assets": [{"name": "OttoAI-0.9.0-windows-x64-setup.exe", "browser_download_url": "u1", "size": 3},
                    {"name": "OttoAI-0.9.0-windows-x64.zip", "browser_download_url": "u2"},
                    {"name": "SHA256SUMS.txt", "browser_download_url": "u3"}]}
    d.update(kw)
    return d


def test_parse_release_only_stable():
    r = updater.parse_release(_release())
    assert r.version == "0.9.0" and r.installer().url == "u1" and r.portable().url == "u2" and r.sums().url == "u3"
    assert updater.parse_release(_release(draft=True)) is None
    assert updater.parse_release(_release(prerelease=True)) is None
    assert updater.parse_release(_release(tag_name="v0.9.0-rc.1")) is None
    assert updater.parse_release(_release(tag_name="latest")) is None


def test_parse_sums():
    h = "a" * 64
    assert updater.parse_sums(f"{h}  x.zip\n{'B' * 64} *y.exe\nbad line\n") == {"x.zip": h, "y.exe": "b" * 64}


def test_api_quota_falls_back_to_stable_tag_and_manifest(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError
    name = "OttoAI-0.9.0-windows-x64.zip"

    def urlopen(request, timeout):
        if request.full_url == updater.LATEST_API:
            raise HTTPError(request.full_url, 403, "rate limit exceeded", {}, None)
        if request.full_url.endswith("/latest"):
            page = BytesIO()
            page.geturl = lambda: updater.RELEASES_URL + "/tag/v0.9.0"
            return page
        assert request.full_url == updater.RELEASES_URL + "/download/v0.9.0/SHA256SUMS.txt"
        return BytesIO(f"{'a' * 64}  {name}\n".encode())

    monkeypatch.setattr(updater.urllib.request, "urlopen", urlopen)
    r = updater.fetch_latest()
    assert r.version == "0.9.0" and r.portable().name == name and r.installer() is None


def test_install_kind(tmp_path):
    exe = tmp_path / "ShuoDeDaoLi.exe"
    exe.write_bytes(b"")
    assert updater.install_kind(str(exe), frozen=False) == "source"
    assert updater.install_kind(str(exe), frozen=True) == "portable"
    (tmp_path / "unins000.exe").write_bytes(b"")
    assert updater.install_kind(str(exe), frozen=True) == "installer"


def test_signature_rules():
    def sig(table):
        return lambda p: table[p]
    assert updater.check_signature("new", "cur", sig({"cur": ("Valid", "CN=A"), "new": ("Valid", "CN=A")})) == ""
    assert updater.check_signature("new", "cur", sig({"cur": ("Valid", "CN=A"), "new": ("Valid", "CN=B")})) == (
        catalog_text("updater.new_version_signed_different_signer").format(subject="CN=B"))
    assert updater.check_signature("new", "cur", sig({"cur": ("Valid", "CN=A"), "new": ("NotSigned", "")})) == (
        catalog_text("updater.new_version_s_signature_invalid").format(status="NotSigned"))
    assert updater.check_signature("new", "cur", sig({"cur": ("NotSigned", ""), "new": ("NotSigned", "")})) == ""
    assert updater.check_signature("new", "cur", sig({"cur": ("NotSigned", ""),
                                                      "new": ("HashMismatch", "CN=A")})) == (
        catalog_text("updater.new_version_s_signature_invalid").format(status="HashMismatch"))


class _Files:
    def __init__(self, files: dict):
        self.files = files

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(h):
                body = files.get(h.path.lstrip("/"))
                if body is None:
                    h.send_response(404)
                    h.end_headers()
                    return
                h.send_response(200)
                h.send_header("content-length", str(len(body)))
                h.end_headers()
                h.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def files():
    made = []

    def make(d):
        s = _Files(d)
        made.append(s)
        return s
    yield make
    for s in made:
        s.server.shutdown()


def _portable_zip(version="0.9.0") -> bytes:
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(f"OttoAI-{version}/ShuoDeDaoLi.exe", b"new exe")
        z.writestr(f"OttoAI-{version}/_internal/base_library.zip", b"x")
    return buf.getvalue()


def _serve_release(files, payload: bytes, name: str, sums_override=None):
    sums = sums_override or f"{hashlib.sha256(payload).hexdigest()}  {name}\n"
    srv = files({name: payload, "SHA256SUMS.txt": sums.encode()})
    rel = updater.parse_release(_release(assets=[{"name": name, "browser_download_url": f"{srv.url}/{name}"},
                                                 {"name": "SHA256SUMS.txt",
                                                  "browser_download_url": f"{srv.url}/SHA256SUMS.txt"}]))
    return rel


def _current(tmp_path):
    cur = tmp_path / "apps" / "ShuoDeDaoLi" / "ShuoDeDaoLi.exe"
    cur.parent.mkdir(parents=True)
    cur.write_bytes(b"old exe")
    return str(cur)


def test_prepare_portable_extracts_next_to_current(tmp_path, files):
    rel = _serve_release(files, _portable_zip(), "OttoAI-0.9.0-windows-x64.zip")
    cur = _current(tmp_path)
    seen = []
    p = updater.prepare(rel, "portable", cur, seen.append, workdir=str(tmp_path / "work"), sig=lambda p: ("NotSigned", ""))
    assert p.kind == "portable" and p.path.endswith("ShuoDeDaoLi.exe")
    assert os.path.dirname(p.path) == str(tmp_path / "apps" / "OttoAI-0.9.0")
    assert os.path.isdir(os.path.join(os.path.dirname(p.path), "_internal"))
    assert open(p.path, "rb").read() == b"new exe"
    assert open(cur, "rb").read() == b"old exe"                     # 旧目录原样保留
    assert any(s.startswith(catalog_text("updater.downloading").format(version=rel.version)) for s in seen)
    assert not os.path.exists(os.path.join(str(tmp_path / "work"), "OttoAI-0.9.0-windows-x64.zip"))


def test_prepare_rejects_bad_checksum(tmp_path, files):
    rel = _serve_release(files, _portable_zip(), "OttoAI-0.9.0-windows-x64.zip",
                         sums_override="0" * 64 + "  OttoAI-0.9.0-windows-x64.zip\n")
    cur = _current(tmp_path)
    with pytest.raises(updater.UpdateError, match=catalog_text("updater.downloaded_file_match_published_checksum")):
        updater.prepare(rel, "portable", cur, workdir=str(tmp_path / "work"), sig=lambda p: ("NotSigned", ""))
    assert sorted(os.listdir(tmp_path / "apps")) == ["ShuoDeDaoLi"]   # 没留下半成品


def test_prepare_rejects_zip_slip(tmp_path, files):
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../evil.txt", b"x")
    rel = _serve_release(files, buf.getvalue(), "OttoAI-0.9.0-windows-x64.zip")
    cur = _current(tmp_path)
    with pytest.raises(updater.UpdateError, match="压缩包里有不安全的路径："):
        updater.prepare(rel, "portable", cur, workdir=str(tmp_path / "work"), sig=lambda p: ("NotSigned", ""))
    assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "apps" / "evil.txt").exists()


def test_prepare_installer_checks_signer(tmp_path, files):
    name = "OttoAI-0.9.0-windows-x64-setup.exe"
    rel = _serve_release(files, b"setup", name)
    cur = _current(tmp_path)
    work = str(tmp_path / "work")

    def sig(path):
        return ("Valid", "CN=OttoAI") if path == cur else ("Valid", "CN=Someone Else")
    with pytest.raises(updater.UpdateError, match="新版签名者与当前版本不一致："):
        updater.prepare(rel, "installer", cur, workdir=work, sig=sig)
    assert not os.path.exists(os.path.join(work, name))
    p = updater.prepare(rel, "installer", cur, workdir=work, sig=lambda path: ("Valid", "CN=OttoAI"))
    assert p.kind == "installer" and open(p.path, "rb").read() == b"setup"


def test_fetch_latest_from_local_api(tmp_path, files, monkeypatch):
    srv = files({"latest": json.dumps(_release()).encode()})
    monkeypatch.setenv("SDD_UPDATE_URL", f"{srv.url}/latest")
    assert updater.fetch_latest().version == "0.9.0"
    monkeypatch.setenv("SDD_UPDATE_URL", f"{srv.url}/none")
    assert updater.fetch_latest() is None


# ---------------------------------------------------------------- 什么时候可以升级
class _Sessions:
    def __init__(self):
        self._turns, self._forks = {}, {}


def _store_with_session(tmp_path):
    from sdd.store import AgentSession
    st = Store(str(tmp_path))
    ses = AgentSession(id="ses_1", backend="tmux", session="work", provider="claude", state="idle")
    head = st.add_session(ses)
    return st, ses, head


def test_blockers(tmp_path):
    st, ses, head = _store_with_session(tmp_path)
    sm = _Sessions()
    assert updater.blockers(st, sm) == []

    ses.state = "busy"
    assert catalog_text("updater.the_agent_is_answering") in updater.blockers(st, sm)
    ses.state = "idle"
    sm._turns["ses_1"] = object()
    assert catalog_text("updater.the_agent_is_answering") in updater.blockers(st, sm)
    sm._turns.clear()

    q = st.add_node(head.id, prompt="下一条", session_id=ses.id)
    q.status, q.meta["queue"] = DRAFT, {"at": 0}
    assert catalog_text("updater.queued_messages_remaining").format(n=1) in updater.blockers(st, sm)
    st.unlink(q.id)
    assert updater.blockers(st, sm) == []

    n = st.add_node(None, prompt="普通提问")
    n.status = PENDING
    assert catalog_text("updater.answer_still_progress") in updater.blockers(st, sm)
    n.status = "done"

    class Rec:
        state = "recording"
    assert updater.blockers(st, sm, Rec()) == [catalog_text("updater.recording_the_screen")]


def test_blockers_ignore_orphan_session_turn(tmp_path):
    """会话已经找不到、节点还在"等待"：不能因此永远不升级。"""
    st, ses, head = _store_with_session(tmp_path)
    n = st.add_node(head.id, prompt="上一轮", session_id=ses.id)
    n.status = PENDING
    ses.state = "missing"
    assert updater.blockers(st, _Sessions()) == []


def test_store_survives_reload(tmp_path):
    """升级 = 新程序读同一个数据目录：画布节点、截图、会话绑定都要读得回来。"""
    st, ses, head = _store_with_session(tmp_path)
    cap = st.add_capture_png(b"\x89PNG fake", 2, 2)
    st.add_node(None, prompt="带图的问题")
    st.save()
    st2 = Store(str(tmp_path))
    assert cap.id in st2.captures and os.path.exists(os.path.join(str(tmp_path), st2.captures[cap.id].file))
    assert "ses_1" in st2.sessions and st2.sessions["ses_1"].root == head.id
    assert any(n.prompt == "带图的问题" for n in st2.nodes.values())
