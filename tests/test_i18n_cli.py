"""CLI i18n: selfcheck / clicheck / btwcheck output text renders English under en, Chinese by default.

Assertions read the real catalog. EN_EXTRA only fills keys not merged yet (same convention
as tests/test_i18n_modules); test_scoped_keys_are_in_the_catalog fails loudly once a key is
merged but still listed in EN_EXTRA.
"""
import ast
import re
from pathlib import Path

import pytest

from sdd import i18n

CJK = re.compile(r"[\u4e00-\u9fff]")
PKG = Path(__file__).resolve().parent.parent / "sdd"
FILES = ["selfcheck.py", "clicheck.py", "btwcheck.py"]
GAPS = Path("/tmp/i18n-keys-gaps-cli.json")

# Only the keys not yet merged into en.json (mirrors /tmp/i18n-keys-gaps-cli.json).
EN_EXTRA = {
    "OCR 识别合成英文": "OCR recognizes synthetic English",
    "无 OCR 引擎，将退化为模型给框": "No OCR engine; falls back to the model providing boxes",
    "注册测试快捷键": "Register test hotkey",
    "中键模式关闭时不安装鼠标钩子": "No mouse hook installed when middle-button mode is off",
    "WM_HOTKEY 回调": "WM_HOTKEY callback",
    "安装中键低级鼠标钩子 (x64 句柄)": "Install middle-button low-level mouse hook (x64 handle)",
    "快捷键/钩子": "Hotkey / hooks",
    "SetWindowDisplayAffinity(排除截图)": "SetWindowDisplayAffinity (exclude from capture)",
    "非 Windows 跳过": "skipped off Windows",
    "排除截图": "Exclude from capture",
    "录屏完成": "Recording finished",
    "录到多帧": "Multiple frames recorded",
    "{n} 帧": "{n} frames",
    "画面变化被录下": "Visual changes recorded",
    "{moving}/{total} 帧有变化": "{moving}/{total} frames changed",
    "红框/控制条没有被录进去": "Red border / control bar not recorded",
    "顶边红像素 {n}": "{n} red pixels on the top edge",
    "  请用 系统媒体播放器 打开上面的 .avi 确认可以播放":
        "  Open the .avi above in the system media player to confirm it plays",
    "(默认)": "(default)",
    "字体：{family}  拉丁字形=有": "Font: {family}  Latin glyphs=present",
    "字体：{family}  拉丁字形=缺失！合成图会是方框，结果无效":
        "Font: {family}  Latin glyphs=MISSING! Synthetic images will be boxes, results invalid",
    "\n=== {kind}-cli ===  App 构造 {startup:.2f}s（检测在后台），检测完成={done}":
        "\n=== {kind}-cli ===  App constructed in {startup:.2f}s (detection in background), detection done={done}",
    "  检测 {kind}: {label}  path={path}": "  Detected {kind}: {label}  path={path}",
    "  无 Key 时自动选择：{provider}": "  Auto-selected without a key: {provider}",
    "  [{result}] {item:6s} {secs:5.1f}s  期望={expect}  回答={answer!r}":
        "  [{result}] {item:6s} {secs:5.1f}s  expected={expect}  answer={answer!r}",
    "检测": "Detection",
    "无结果": "no result",
    "已安装且已登录": "installed and signed in",
    "图里用大号深蓝色字写着一个 6 位代码。只回答这个代码本身。":
        "A 6-character code is written in large dark-blue letters in the image. Answer only the code itself.",
    "图中有一个单词被红色圆圈圈住了。只回答被圈住的那个单词。":
        "One word in the image is circled in red. Answer only the circled word.",
    "这是一段屏幕录像。画面中央的大号单词随时间变化。按出现的先后顺序列出这些单词，用空格分隔，只输出单词。":
        "This is a screen recording. A large word in the center changes over time. List the words in "
        "the order they appear, space-separated, output only the words.",
    "{words}（{kind}，{frames} 帧，送 ≤8 代表帧）":
        "{words} ({kind}, {frames} frames, ≤8 representative frames sent)",
    "{status} {error} {n} 个词：{terms}": "{status} {error} {n} terms: {terms}",
    "历史解释": "History explain",
    "（失败或超时）": "(failed or timed out)",
    "{fake} = {color}色水果": "{fake} = a {color} fruit",
    "无隐式节点": "No implicit nodes",
    "节点数 {n}": "{n} nodes",
    "请写一篇 1500 字左右的说明文，介绍图里这些单词各自代表的事物。":
        "Write a ~1500-character explanatory essay introducing what each of these words in the image represents.",
    "进程 {pids} 已结束={gone} 节点={status}": "processes {pids} ended={gone} node={status}",
    "CLI 进程在 10s 内结束": "CLI process ends within 10s",
    "异常": "Exception",
    "ShuoDeDaoLi {version} cli-check · {platform} · frozen={frozen} · PATH 条目 {path_entries}":
        "ShuoDeDaoLi {version} cli-check · {platform} · frozen={frozen} · PATH entries {path_entries}",
    "\n临时目录残留：{left}；仍在运行的 CLI 子进程：{n}":
        "\nLeftover temp dirs: {left}; CLI subprocesses still running: {n}",
    "无": "none",
    "[{result}] {name}：{detail}": "[{result}] {name}: {detail}",
    "  {kind}：{path}": "  {kind}: {path}",
    "没有找到": "not found",
    "环境": "Environment",
    "至少找到一种 Agent 命令": "at least one Agent command found",
    "  本机记录：{n} 段，用时 {secs:.2f}s": "  Local records: {n}, took {secs:.2f}s",
    "    {provider}:{sid} · {turns} 轮 · {mins} 分钟前修改":
        "    {provider}:{sid} · {turns} turns · modified {mins} min ago",
    "长": "long",
    "  画布会话 {provider}:{tid} · 在本机记录列表里={listed} · 链上 {turns} 轮":
        "  Canvas session {provider}:{tid} · in local record list={listed} · {turns} turns on chain",
    "  读画布存档失败：{error}": "  Failed to read canvas store: {error}",
    "记录": "Records",
    "{n} 段": "{n} conversations",
    "{kind}:{sid} · {size:.1f} MB · 最长一行 {longest:.1f} MB":
        "{kind}:{sid} · {size:.1f} MB · longest line {longest:.1f} MB",
    "    列表漏掉：{row}": "    Missing from list: {row}",
    "列表完整": "List complete",
    "最近的记录里，有已结束一轮的都在列表里":
        "In recent records, every one with a finished turn is listed",
    "漏掉 {n} 段": "{n} missing",
    "目标": "Target",
    "记录 id「{arg}」": "record id \"{arg}\"",
    "在本机记录列表里找不到": "not found in the local record list",
    "匹配到 {n} 段，请写长一点": "matched {n} records, please give more characters",
    "没有改问别的对话，后面的检查跳过": "Did not switch to another conversation; remaining checks skipped",
    "没有可以问的记录，后面的检查跳过": "No record to ask; remaining checks skipped",
    "  目标：{provider}:{sid}": "  Target: {provider}:{sid}",
    "  对话框：{state}": "  Dialog: {state}",
    "  列表：{status}，{rows} 段，读完用时 {secs}s": "  List: {status}, {rows} records, loaded in {secs}s",
    "对话框": "Dialog",
    "弹出了": "shown",
    "10 秒内没有看到对话框": "no dialog within 10 seconds",
    "选中记录": "Record selected",
    "目标那段在列表里": "target record is in the list",
    "列表里找不到目标那段": "target record not in the list",
    "确认": "Confirm",
    "「问」可点={ok}，点后关闭={closed}": "\"Ask\" enabled={ok}, closed after click={closed}",
    "建出叶子": "Leaf created",
    "节点 {id}": "node {id}",
    "回答": "Answer",
    "状态 {status} · 方式 {via} · {secs:.1f}s · 回答 {chars} 字":
        "status {status} · via {via} · {secs:.1f}s · answer {chars} chars",
    " · 含 OK": " · contains OK",
    "  会话入口对话框：{state}": "  Session-entry dialog: {state}",
    "会话入口": "Session entry",
    "会话入口回答": "Session-entry answer",
    "  画布存档里没有绑定这段记录的会话：跳过会话入口":
        "  No canvas session bound to this record: skipping session entry",
    "  画布存档里没有绑定 Claude 的会话：跳过会话入口":
        "  No canvas session bound to Claude: skipping session entry",
    "\n诊断日志（临时画布）：": "\nDiagnostic log (temporary canvas):",
}


@pytest.fixture(autouse=True)
def restore_language():
    yield
    i18n.set_language("zh")


@pytest.fixture
def english(monkeypatch):
    """Switch to English, filling in catalog entries that are not merged yet."""
    def use():
        i18n.set_language("en")
        catalog = dict(i18n._catalog)
        for key, value in EN_EXTRA.items():
            catalog.setdefault(key, value)
        monkeypatch.setattr(i18n, "_catalog", catalog)
    return use


def _tr_keys() -> set:
    keys = set()
    for name in FILES:
        tree = ast.parse((PKG / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "tr" and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    keys.add(arg.value)
    return keys


def test_scoped_keys_are_in_the_catalog():
    """Every tr() literal in the scoped modules is either in en.json or listed in EN_EXTRA."""
    keys = _tr_keys()
    assert keys, "no tr() calls found in the CLI modules"
    en = i18n.catalog("en")
    unmerged = keys - set(en)
    assert unmerged <= set(EN_EXTRA), f"missing from en.json and EN_EXTRA: {sorted(unmerged - set(EN_EXTRA))}"
    # Fallbacks that the catalog already provides must be dropped so the real translations are tested.
    stale = set(EN_EXTRA) & set(en)
    assert not stale, f"remove from EN_EXTRA, now in en.json: {sorted(stale)}"


def test_gap_file_matches_emitted_keys():
    """The hand-off file /tmp/i18n-keys-gaps-cli.json covers every CLI key the catalog lacks."""
    import json
    if not GAPS.exists():
        pytest.skip("gap hand-off file not present")
    gaps = json.loads(GAPS.read_text(encoding="utf-8"))
    en = i18n.catalog("en")
    unmerged = _tr_keys() - set(en)
    assert unmerged <= set(gaps), f"not in the gap file: {sorted(unmerged - set(gaps))}"


def test_selfcheck_labels_english_and_chinese_default(english):
    """A selfcheck check label is Chinese by default and English under en."""
    from sdd import selfcheck

    i18n.set_language("zh")
    assert selfcheck.tr("录屏完成") == "录屏完成"
    english()
    assert selfcheck.tr("录屏完成") == "Recording finished"
    assert not CJK.search(selfcheck.tr("画面变化被录下"))


def test_btwcheck_and_clicheck_text_is_translated(english):
    from sdd import btwcheck, clicheck

    english()
    assert btwcheck.tr("对话框") == "Dialog"
    assert not CJK.search(btwcheck.tr("状态 {status} · 方式 {via} · {secs:.1f}s · 回答 {chars} 字").format(
        status="done", via="btw", secs=1.5, chars=2))
    assert clicheck.tr("clicheck.screenshot") == "Screenshot"     # the key clicheck.py passes for the screenshot item
    assert not CJK.search(clicheck.tr("请写一篇 1500 字左右的说明文，介绍图里这些单词各自代表的事物。"))


def test_formatting_keeps_chinese_output_byte_identical():
    """tr(template).format(...) in Chinese is the original string, placeholders filled."""
    i18n.set_language("zh")
    assert i18n.tr("{n} 帧").format(n=8) == "8 帧"
    assert i18n.tr("节点 {id}").format(id="abc") == "节点 abc"
