"""读懂终端里的 Claude / Codex：用协作者在 Windows psmux 3.4.0 上实测采到的屏幕（tests/fixtures/windows）。
纯函数，不需要 Qt、不需要 tmux。"""
import json
import os

import pytest

from sdd import agentscreen as scr

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "windows")


def raw(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def typed_obs():
    with open(os.path.join(FIX, "typed-observations.json"), encoding="utf-8") as f:
        return json.load(f)


def cur(s):
    x, y = s.split(",")
    return int(x), int(y)


# ---------------------------------------------------------------- 颜色：SGR 不能被当成"其他控制序列"删掉
def test_sgr_survives_and_dim_marks_placeholder():
    lines = scr.parse_ansi("\x1b[0;1m›\x1b[0m \x1b[0;2mAsk Codex to do anything\x1b[0m")
    assert lines[0].text == "› Ask Codex to do anything"
    assert lines[0].visible().strip() == "›"                 # 淡色占位提示不算输入
    # 其他控制序列照样去掉（光标移动、清行、OSC 标题）
    lines = scr.parse_ansi("\x1b]0;title\x07\x1b[2K\x1b[3Ghello\x1b[?25l")
    assert lines[0].text == "hello"


@pytest.mark.parametrize("color", ["38;5;153", "38;2;183;199;255", "38:2::183:199:255"])
def test_claude_highlighted_slash_command_is_unsent_user_input(color):
    rule = "─" * 60
    lines = ["❯ 上一问", "● 已完成", "", "  ❯ /clear          Start a new session", rule,
             f"❯\xa0\x1b[{color}m/clear\x1b[0m", rule]
    screen = scr.parse("\n".join(lines), "claude")
    assert (screen.state, screen.draft) == ("draft", "/clear")
    assert [turn.prompt for turn in screen.turns] == ["上一问"]


def test_ansi_color_components_do_not_leak_into_text_style():
    line, = scr.parse_ansi("\x1b[38;5;246m占位\x1b[38;5;231m输入\x1b[38;2;2;90;39m文本\x1b[39m结束")
    assert line.visible() == "输入文本结束"


# ---------------------------------------------------------------- Windows 实测：空闲
@pytest.mark.parametrize("name,provider,cursor", [
    ("claude-idle.ansi", "claude", (2, 27)),
    ("codex-idle.ansi", "codex", (2, 26)),
    ("claude-one-turn.ansi", "claude", (2, 27)),
    ("claude-after-typed.ansi", "claude", (2, 27)),
    ("codex-after-typed.ansi", "codex", (2, 26)),
    ("codex-tool-turn.ansi", "codex", (2, 26)),
])
def test_windows_idle_screens(name, provider, cursor):
    s = scr.parse(raw(name), cursor=cursor)
    assert s.provider == provider
    assert s.state == "idle" and s.draft == "", (name, s.state, s.draft)
    assert all(t.complete for t in s.turns)


def test_windows_mux_preview_regression():
    """mux-preview.json 是修复前的输出：Codex 被判成 draft（占位提示），回答里混进了 "Worked for 5s • 23:44"。"""
    with open(os.path.join(FIX, "mux-preview.json"), encoding="utf-8") as f:
        before = json.load(f)
    assert before["codex"]["state"] == "draft" and "Worked for" in before["codex"]["answers"][0]
    s = scr.parse(raw("codex-idle.ansi"), cursor=(2, 26))
    assert s.state == "idle" and [t.final() for t in s.turns] == ["已记住"]
    # 即使拿不到光标，Codex 的占位提示仍然靠颜色认出来
    assert scr.parse(raw("codex-idle.ansi")).state == "idle"


def test_windows_codex_final_answer_after_tool():
    s = scr.parse(raw("codex-tool-turn.ansi"), cursor=(2, 26))
    want = raw("tool-expected.txt").strip()
    assert [t.final() for t in s.turns] == ["已记住", want]
    assert [t.used_tools() for t in s.turns] == [0, 1]
    # 中途解说（"我会读取…"）、工具调用、工具输出、计时行都不进回答
    s = scr.parse(raw("codex-after-typed.ansi"), cursor=(2, 26))
    assert [t.final() for t in s.turns] == ["已记住", want, "84FAEE99"]
    assert all("Worked" not in t.final() and "Read sample" not in t.final() for t in s.turns)


def test_windows_claude_turns():
    s = scr.parse(raw("claude-after-typed.ansi"), cursor=(2, 27))
    assert [t.prompt for t in s.turns] == ["把桔梗的两个字倒序，只回答倒序后的两个字。", "刚才倒过顺序后的两个字是什么？只回那两个字。"]
    assert [t.final() for t in s.turns] == ["梗桔", "梗桔"]          # "✻ Churned for 5s" 不进回答


# ---------------------------------------------------------------- Windows 实测：用户真的敲了"和占位提示一样的字"
def test_windows_typed_placeholder_text_is_a_draft():
    """协作者实测：敲下与占位提示逐字相同的文字后，旧版判成 idle（会往用户的字里粘贴）。
    Claude：颜色丢了，两种屏幕逐字节相同，只能看光标；Codex：占位提示是淡色、敲的字不是。"""
    obs = typed_obs()
    assert raw("claude-typed-placeholder.ansi").replace("\x1b[0m", "").splitlines()[27] == \
        raw("claude-idle.ansi").replace("\x1b[0m", "").splitlines()[27]          # 逐字相同
    for prov, name, idle in (("claude", "claude-typed-placeholder.ansi", "claude-idle.ansi"),
                             ("codex", "codex-typed-placeholder.ansi", "codex-idle.ansi")):
        o = obs[prov]
        assert o["classified"] == "idle"                                          # 旧版的错误结论
        s = scr.parse(raw(name), cursor=cur(o["cursor"]))
        assert s.state == "draft" and s.draft == o["typed"], (prov, s.state, s.draft)
        s = scr.parse(raw(idle), cursor=cur(o["idleCursor"]))
        assert s.state == "idle", prov
    # Codex 不需要光标：敲的字不是淡色
    assert scr.parse(raw("codex-typed-placeholder.ansi")).state == "draft"
    # Claude 拿不到光标时：宁可当成草稿（不发送），也不往可能是用户敲的字里粘贴
    assert scr.parse(raw("claude-idle.ansi")).state == "draft"


# ---------------------------------------------------------------- Linux 实测（tools/session_acceptance.py 采到的真实屏幕）
LFIX = os.path.join(os.path.dirname(__file__), "fixtures", "linux")


def lraw(name):
    with open(os.path.join(LFIX, name), encoding="utf-8") as f:
        return f.read()


def test_linux_real_claude_session():
    """Claude Code 2.1.332：工具调用被折叠成一行灰字 "Read 1 file"（没有 ⏺ Read(…)）；回答前是 ●。"""
    want = lraw("claude-session.expected.txt").split()
    s = scr.parse(lraw("claude-session.ansi"), cursor=(2, 47))
    assert s.provider == "claude" and s.state == "idle"
    assert [t.final() for t in s.turns] == want
    assert [t.used_tools() for t in s.turns] == [0, 1, 0]


def test_linux_real_codex_errors_and_update_menu():
    """Codex 0.169.0：启动时的"Update available"选择菜单不是草稿；401 报错作为这一轮的结果显示出来。"""
    s = scr.parse(lraw("codex-start.ansi"), cursor=(1, 47))
    assert s.state == "approval" and "菜单" in s.detail and s.draft == ""
    s = scr.parse(lraw("codex-session.ansi"), cursor=(2, 46))
    assert s.provider == "codex" and s.state == "idle" and len(s.turns) == 3
    for t in s.turns:
        ans, err = t.outcome()
        assert err and "401 Unauthorized" in ans and t.final() == ""


# ---------------------------------------------------------------- 合成：忙碌 / 审批 / 普通草稿
def test_busy_approval_and_plain_draft():
    rule = "─" * 40
    busy = f" ✻ Claude Code\n\n> 问题\n\n✻ Thinking… (esc to interrupt)\n{rule}\n❯ \n{rule}\n"
    assert scr.parse(busy).state == "busy"
    appr = (f" ✻ Claude Code\n\n> 跑一下\n\n⏺ Bash(rm -rf build)\n\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n")
    assert scr.parse(appr).state == "approval"
    draft = f" ✻ Claude Code\n{rule}\n❯ 我在终端里打了一半\n{rule}\n"
    s = scr.parse(draft, cursor=(20, 2))
    assert s.state == "draft" and s.draft == "我在终端里打了一半"


def test_question_mentioning_approval_is_not_an_approval_dialog():
    """用户的问题里写了 approve / Do you want to proceed?：回显在屏幕上，但这不是审批框。"""
    rule = "─" * 40
    s = (f" ✻ Claude Code\n\n> please approve the PR. Do you want to proceed? say yes\n\n⏺ 好的，已经看过。\n\n"
         f"{rule}\n❯ \n{rule}\n")
    p = scr.parse(s, cursor=(2, 7))
    assert p.state == "idle" and p.turns[-1].final() == "好的，已经看过。"


def test_full_redraw_copies_in_history_are_read_once():
    """整屏重画（清屏 / 改窗口大小）后，tmux 滚动历史里会留下整页旧副本；同一轮只能算一次，且以最新一份为准。"""
    rule = "─" * 40
    old = f" ✻ Claude Code\n\n> 问一\n\n⏺ 答一（还没写完\n\n✻ Working… (esc to interrupt)\n{rule}\n❯ \n{rule}\n"
    new = f" ✻ Claude Code\n\n> 问一\n\n⏺ 答一。\n\n> 问二\n\n⏺ 答二。\n\n{rule}\n❯ \n{rule}\n"
    s = scr.parse(old + old + new, cursor=(2, 30))
    assert s.state == "idle"
    assert [(t.prompt, t.final()) for t in s.turns] == [("问一", "答一。"), ("问二", "答二。")]
    win = raw("codex-tool-turn.ansi")
    assert [t.final() for t in scr.parse(win + win, cursor=(2, 26)).turns] == ["已记住", "LAMP-15B9048C"]


def test_echo_key_matches_flattened_psmux_input():
    """psmux 上多行提问被压成一行发送；回显的识别键仍然以第一行开头。"""
    from sdd.mux import Mux
    text = "这张图里哪里有问题？\n\n[附图 1] C:\\x\\a.png  （截图）\n（以上是图片文件）"
    flat = Mux.one_line(text)
    assert "\n" not in flat and flat.startswith("这张图里哪里有问题？")
    assert scr.echo_key(flat).startswith(scr.echo_key(text)[:10])
