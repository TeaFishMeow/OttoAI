"""外部终端：只有"会话真的被接上"才算成功；一种方式没接上就换下一种；都不行给出可复制的手动命令。
Windows 回执：从产品启动 wt，wt 返回 0，但会话的 session_attached 始终为 0、也找不到新窗口。
这里用假的 _launch / attached_count 模拟各平台，不需要 tmux。"""
from sdd import i18n
from sdd import mux as M


class FakeMux(M.Mux):
    def __init__(self, attach_on=None, count=0):
        super().__init__("psmux", r"C:\tools\psmux.exe")
        self.attach_on = attach_on        # 哪个 argv[0] 启动后会真的接上
        self.count = count
        self.launched = []

    def attached_count(self, session):
        return self.count

    def env(self):
        return {}


def run(monkeypatch, m, which=None):
    monkeypatch.setattr(M, "IS_WIN", True)
    monkeypatch.delenv("SDD_TERMINAL", raising=False)
    monkeypatch.setattr(M.shutil, "which", lambda n: which if n in ("wt.exe", "wt") else None)

    def launch(mux, argv):
        mux.launched.append(argv)
        if mux.attach_on is not None and argv[0] == mux.attach_on:
            mux.count += 1
    monkeypatch.setattr(M, "_launch", launch)
    return M.open_terminal(m, "work", verify=0.3, poll=0.05)


def test_windows_terminal_selects_color_scheme_and_attaches(monkeypatch):
    wt = r"C:\Users\u\AppData\Local\Microsoft\WindowsApps\wt.exe"
    m = FakeMux(attach_on=wt)
    r = run(monkeypatch, m, wt)
    assert [a[0] for a in m.launched] == [wt]
    assert r["argv"][r["argv"].index("--colorScheme") + 1] == "Solarized Dark"
    assert r["ok"] is True and r["argv"][0] == wt
    assert r["argv"][-3:] == ["attach-session", "-t", "=work"]


def test_new_console_fallback_when_windows_terminal_did_not_attach(monkeypatch):
    m = FakeMux(attach_on=r"C:\tools\psmux.exe")
    r = run(monkeypatch, m, r"C:\wt.exe")
    assert r["ok"] is True and [a[0] for a in m.launched] == [r"C:\wt.exe", m.exe]


def test_return_code_is_not_success(monkeypatch):
    """回执里的情况：每种方式都"启动成功"，会话却没被接上 → 报告失败并给出手动命令，不假装成功。"""
    m = FakeMux(attach_on=None)
    r = run(monkeypatch, m, r"C:\wt.exe")
    assert r["ok"] is False and len(m.launched) == 2
    zh = i18n.catalog("zh")              # reasons may be catalog keys or already translated text
    assert all("没有接上" in zh.get(why, why) for _a, why in r["tried"])
    assert r["command"] == r"C:\tools\psmux.exe attach-session -t =work"


def test_nested_session_markers_are_removed_from_child_env(monkeypatch):
    """Windows 回执：从已有 psmux 环境启动产品时，父环境带着这四个变量，新控制台和 wt 都没有接上会话。"""
    env = {"TMUX": "x", "TMUX_PANE": "%1", "PSMUX_SESSION": "s", "PSMUX_TARGET_SESSION": "s",
           "psmux_pane": "%2", "PATH": "p", "PSMUX_CONFIG": "c", "TMUXINATOR_CONFIG": "t", "USERPROFILE": "u"}
    assert M.clean_env(env) == {"PATH": "p", "PSMUX_CONFIG": "c", "TMUXINATOR_CONFIG": "t", "USERPROFILE": "u"}
    seen = {}
    monkeypatch.setattr(M.os, "environ", env)
    monkeypatch.setattr(M.subprocess, "Popen", lambda argv, env=None, **kw: seen.update(env=env, kw=kw))
    m = M.Mux("psmux", r"C:\tools\psmux.exe")
    monkeypatch.setattr(M, "IS_WIN", True)
    M._launch(m, m.attach_argv("work"))
    assert "TMUX" not in seen["env"] and "PSMUX_SESSION" not in seen["env"] and seen["env"]["PATH"] == "p"
    assert "creationflags" in seen["kw"]                 # 直接 attach：开新控制台


def test_unknown_attach_count_is_reported_as_unconfirmed(monkeypatch):
    m = FakeMux(attach_on=None)
    m.attached_count = lambda s: None
    r = run(monkeypatch, m, None)
    assert r["ok"] is None and len(m.launched) == 1
