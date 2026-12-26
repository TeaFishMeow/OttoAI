"""0.6.0 画布：提示词条形态、圆点/词条悬停预览、多选（Ctrl+单击 / Ctrl+拖选）与批量拖动和整理、
挂点连线（不再左进右出）、Agent 会话的一次性分叉。"""
import os
import shutil
import uuid

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_ui import app, wait_until  # noqa: F401
from test_ui_v05 import menus  # noqa: F401

ART = os.path.join(os.path.dirname(__file__), "artifacts")


def mouse(widget, etype, pos, mods=Qt.NoModifier, button=Qt.LeftButton, buttons=Qt.LeftButton):
    ev = QMouseEvent(etype, QPointF(pos), QPointF(widget.mapToGlobal(pos)), button, buttons, mods)
    QApplication.sendEvent(widget, ev)


def vp(c, it, local=QPointF(30, 12)) -> QPoint:
    return c.view.mapFromScene(it.mapToScene(local))


def click(c, it, mods=Qt.NoModifier, local=QPointF(30, 12)):
    v = c.view.viewport()
    p = vp(c, it, local)
    mouse(v, QEvent.MouseButtonPress, p, mods)
    mouse(v, QEvent.MouseButtonRelease, p, mods, Qt.LeftButton, Qt.NoButton)


def forest(app):
    st = app.store
    from sdd.store import DONE
    a = st.add_node(None, "根问题：为什么这样", status=DONE, answer="**根**的回答", x=0, y=0)
    kids = [st.add_node(a.id, f"追问 {i}", status=DONE, answer=f"回答 {i}", x=600 + 40 * i, y=300 * i)
            for i in range(4)]
    tail = st.add_node(kids[0].id, "再追问", status=DONE, answer="尾巴", x=1300, y=0)
    app.canvas.sync()
    return a, kids, tail


def show(app, w=1400, h=900):
    c = app.canvas
    c.setGeometry(0, 0, w, h)
    c.show_canvas()
    QTest.qWait(50)
    return c


# ---------------------------------------------------------------- 提示词条形态 + 悬停预览
def test_prompt_pill_mode_and_hover_preview(app):
    c = show(app)
    a, kids, tail = forest(app)
    c.select(None)
    c.select(kids[1].id, frame=False)
    QTest.keyClick(c, Qt.Key_4)
    it = c.items[kids[1].id]
    assert app.store.nodes[kids[1].id].mode == "prompt" and it.mode == "prompt"
    assert it._size.height() == 24 and 72 <= it._size.width() <= 300
    assert it.actions() == []                                         # 词条上不放悬停按钮
    c.select(None)
    c.center_on(kids[1].id)
    c.want_preview(it)
    QTest.qWait(400)
    assert c.preview.isVisible() and c.preview.node is it.node
    assert c.preview._qp.toPlainText() == "追问 1" and c.preview._a.toPlainText() == "回答 1"
    c.grab().save(os.path.join(ART, "v06_preview.png"))
    c.drop_preview(it)
    assert not c.preview.isVisible()
    # 圆点也有预览；双击词条 = 卡片
    app.store.nodes[kids[2].id].mode = "dot"
    c.refresh_modes()
    c.want_preview(c.items[kids[2].id])
    QTest.qWait(400)
    assert c.preview.isVisible() and c.preview.node.id == kids[2].id
    c.items[kids[1].id].mouseDoubleClickEvent(None)
    assert app.store.nodes[kids[1].id].mode == "card"


# ---------------------------------------------------------------- 多选：Ctrl+单击、一起拖动、L 整理选中、Esc 取消
def test_ctrl_click_pick_group_drag_and_tidy(app, menus):
    c = show(app)
    a, kids, tail = forest(app)
    for k in kids[1:3]:
        click(c, c.items[k.id], Qt.ControlModifier)
    assert c.picked == {kids[1].id, kids[2].id}
    assert "L 整理" in c.hint.text() and not c.composer.isVisible()
    click(c, c.items[kids[1].id], Qt.ControlModifier)                 # 再 Ctrl+单击 = 移出
    assert c.picked == {kids[2].id}
    click(c, c.items[kids[3].id], Qt.ControlModifier)
    click(c, c.items[kids[1].id], Qt.ControlModifier)
    before = {k.id: (app.store.nodes[k.id].x, app.store.nodes[k.id].y) for k in kids}
    # 拖其中一个：选中的三个一起动，没选中的不动
    v = c.view.viewport()
    p0 = vp(c, c.items[kids[2].id])
    mouse(v, QEvent.MouseButtonPress, p0)
    for step in range(1, 6):
        mouse(v, QEvent.MouseMove, p0 + QPoint(20 * step, 10 * step), Qt.NoModifier, Qt.NoButton, Qt.LeftButton)
    mouse(v, QEvent.MouseButtonRelease, p0 + QPoint(100, 50), Qt.NoModifier, Qt.LeftButton, Qt.NoButton)
    z = c.view.transform().m11()
    for k in kids[1:]:
        nx, ny = app.store.nodes[k.id].x, app.store.nodes[k.id].y
        assert abs(nx - before[k.id][0] - 100 / z) < 2 and abs(ny - before[k.id][1] - 50 / z) < 2
    assert (app.store.nodes[kids[0].id].x, app.store.nodes[kids[0].id].y) == before[kids[0].id]
    assert len(c.picked) == 3                                          # 拖动不改变多选
    # 批量改显示：1 = 圆点
    QTest.keyClick(c, Qt.Key_1)
    assert all(app.store.nodes[k.id].mode == "dot" for k in kids[1:]) and app.store.nodes[kids[0].id].mode == "auto"
    # 右键其中一个 = 批量菜单
    c.right_click(c.items[kids[1].id], QPoint(5, 5), QPoint(5, 5))
    name, texts = menus["menus"][-1]
    assert name == "sdd-picked-menu" and texts[0].startswith("整理选中")
    # L = 整理选中
    QTest.keyClick(c, Qt.Key_L)
    c.finish_moves()
    assert "已整理选中的 3 个节点" in c.hint.text()
    from sdd import layout
    pos = {k.id: (app.store.nodes[k.id].x, app.store.nodes[k.id].y) for k in kids[1:]}
    assert layout.overlaps(app.store, c._size_of, pos) == []
    QTest.keyClick(c, Qt.Key_Escape)
    assert c.picked == set() and c.isVisible()                         # 第一次 Esc 只取消选择


def test_ctrl_drag_rubber_band(app):
    c = show(app)
    a, kids, tail = forest(app)
    c.fit_all()
    v = c.view.viewport()
    r = c.items[kids[1].id].sceneBoundingRect().united(c.items[kids[2].id].sceneBoundingRect())
    p0 = c.view.mapFromScene(r.topLeft() - QPointF(10, 10))
    p1 = c.view.mapFromScene(r.bottomRight() + QPointF(10, 10))
    start = QPoint(p0.x(), p0.y())
    mouse(v, QEvent.MouseButtonPress, start, Qt.ControlModifier)
    assert c.view.band is not None
    mouse(v, QEvent.MouseMove, p1, Qt.ControlModifier, Qt.NoButton, Qt.LeftButton)
    c.grab().save(os.path.join(ART, "v06_band.png"))
    mouse(v, QEvent.MouseButtonRelease, p1, Qt.ControlModifier, Qt.LeftButton, Qt.NoButton)
    assert {kids[1].id, kids[2].id} <= c.picked
    assert a.id not in c.picked
    # 普通单击空白 = 取消选择
    far = c.view.mapFromScene(r.bottomRight() + QPointF(3000, 3000))
    mouse(v, QEvent.MouseButtonPress, far)
    mouse(v, QEvent.MouseButtonRelease, far, Qt.NoModifier, Qt.LeftButton, Qt.NoButton)
    assert c.picked == set()
    # Windows 可以把最后几次移动合并到松手里。
    mouse(v, QEvent.MouseButtonPress, start, Qt.ControlModifier)
    mouse(v, QEvent.MouseButtonRelease, p1, Qt.ControlModifier, Qt.LeftButton, Qt.NoButton)
    assert {kids[1].id, kids[2].id} <= c.picked
    assert a.id not in c.picked


def test_modified_keys_do_not_trigger_canvas_letters(app, monkeypatch):
    c = show(app)
    root, _, _ = forest(app)
    c.select(root.id, frame=False)
    actions = []
    monkeypatch.setattr(c, "node_action", lambda *args: actions.append(args))
    monkeypatch.setattr(c, "tidy", lambda scope: actions.append(scope))
    c.view.setFocus()
    for key in (Qt.Key_1, Qt.Key_B, Qt.Key_G, Qt.Key_H, Qt.Key_L):
        QTest.keyClick(c.view, key, Qt.ControlModifier)
    assert not c.picked and root.mode == "auto" and not c.b_hist.isChecked()
    assert not actions
    QTest.keyClick(c.view, Qt.Key_L, Qt.ControlModifier | Qt.ShiftModifier)
    assert actions == ["scale"]


# ---------------------------------------------------------------- 连线：挂点到挂点，按位置自适应
def test_edge_routes_follow_layout():
    from PySide6.QtCore import QRectF
    from sdd.canvas import edge_path
    # 同一行：水平直线
    p = edge_path(QPointF(0, 12), QRectF(0, 0, 280, 120), QPointF(352, 12), QRectF(352, 0, 280, 120))
    assert p.elementCount() == 2
    # 挂件：先往下再往右（拐点在父挂点正下方）
    p = edge_path(QPointF(0, 12), QRectF(0, 0, 280, 120), QPointF(44, 158), QRectF(44, 146, 280, 120))
    pts = [QPointF(p.elementAt(i).x, p.elementAt(i).y) for i in range(p.elementCount())]
    assert pts[1].x() == 0 and pts[-1] == QPointF(44, 158)
    # 换行：经过下一行上方的空白（y 在两行之间），从左外侧进到子挂点
    p = edge_path(QPointF(2000, 12), QRectF(2000, 0, 280, 120), QPointF(0, 220), QRectF(0, 208, 280, 120))
    ys = [p.elementAt(i).y for i in range(p.elementCount())]
    assert any(120 < y < 208 for y in ys) and min(p.elementAt(i).x for i in range(p.elementCount())) < 0


def test_hub_is_left_top_and_dot_center(app):
    c = show(app)
    a, kids, tail = forest(app)
    it = c.items[kids[1].id]
    assert it.hub() == it.mapToScene(QPointF(0, 12))
    app.store.nodes[kids[1].id].mode = "dot"
    c.refresh_modes()
    assert c.items[kids[1].id].hub() == it.mapToScene(QPointF(12, 12))
    c.tidy("all")
    c.finish_moves()
    c.grab().save(os.path.join(ART, "v06_tidy_edges.png"))


# ---------------------------------------------------------------- 一次性分叉
tmux_only = pytest.mark.skipif(not shutil.which("tmux") or os.name == "nt", reason="需要 tmux（POSIX）")


@tmux_only
def test_fork_once_from_session(app, menus, tmp_path, monkeypatch):
    from test_sessions_tmux import SOCK, prompts, tm, type_and_send  # noqa: F401
    from fake_agent import install
    from sdd import sessions
    from sdd.store import DONE
    cfg = tmp_path / "claude-cfg"
    cfg.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    path = install(str(tmp_path / "bin"))
    log = tmp_path / "agent.log"
    monkeypatch.setenv("FAKE_AGENT_LOG", str(log))
    monkeypatch.setenv("FAKE_AGENT_DELAY", "0.3")
    monkeypatch.setattr(sessions, "agent_exe", lambda kind: path)
    work = tmp_path / "work"
    work.mkdir()
    try:
        mgr = app.sessions
        mgr.poll = 0.1
        sid = str(uuid.uuid4())
        head = mgr.create("claude", str(work), name="forkt", socket=SOCK, command=[path, "--session-id", sid])
        c = app.canvas
        c.show_canvas()
        c.place_session_head(head)
        ses = app.store.sessions[head.session_id]
        mgr.check(ses.id)
        assert wait_until(lambda: ses.state == "idle", 15)
        type_and_send(c, "主线第一问")
        t1 = app.store.session_tail(ses.id)
        assert wait_until(lambda: t1.status == DONE, 20)
        # 菜单里有「顺便问 / 分叉」；默认走 Claude 原生的顺便问（side_question）
        monkeypatch.setattr(type(c), "ask_fork_text", lambda self, s: "如果换一种做法呢？")
        menus["pick"] = "顺便问一句"
        c.node_menu(c.items[t1.id], QPoint(5, 5))
        f = next(n for n in app.store.nodes.values() if n.origin == "fork")
        assert f.parent == t1.id and not f.session_id and f.meta["fork_of"] == ses.id
        assert f.meta["transcript_id"] == sid and f.meta["mode"] == "btw"
        assert wait_until(lambda: f.status == DONE, 15), (f.status, f.answer)
        assert f.answer == f"BTW 如果换一种做法呢？ | 来自 {sid}" and f.meta["via"] == "btw"
        entry = next(x for x in prompts(log) if "btw" in x)
        assert "--input-format" in entry["argv"] and "--no-session-persistence" in entry["argv"]
        assert "--fork-session" not in entry["argv"]
        assert not any("dangerously" in a or a == "bypassPermissions" for a in entry["argv"])
        # 选「完整分叉」：--fork-session -p
        monkeypatch.setattr(type(c), "ask_fork_text", lambda self, s: ("读一下文件再答", "fork"))
        c.node_menu(c.items[t1.id], QPoint(5, 5))
        f2 = next(n for n in app.store.nodes.values() if n.origin == "fork" and n.prompt == "读一下文件再答")
        assert wait_until(lambda: f2.status == DONE, 15), (f2.status, f2.answer)
        assert f2.answer == f"FORK 读一下文件再答 | 来自 {sid} | fork=True" and f2.meta["via"] == "fork"
        entry = next(x for x in prompts(log) if "fork" in x)
        assert "--fork-session" in entry["argv"] and "--no-session-persistence" in entry["argv"]
        assert not any("dangerously" in a or a == "bypassPermissions" for a in entry["argv"])
        # 终端里的对话不受影响：链尾还是主线那一轮，终端只收到过主线的问题
        assert app.store.session_tail(ses.id) is t1
        assert [x["prompt"] for x in prompts(log) if "prompt" in x] == ["主线第一问"]
        # 分叉的叶子不能接着问；会话照常往下接
        c.select(f.id)
        c.on_send("追问分叉")
        assert "不能接着问" in c.hint.text()
        assert not app.store.children(f.id)
        c.node_action(t1.id, "continue")
        c.on_send("主线第二问")
        t2 = app.store.session_tail(ses.id)
        assert t2.prompt == "主线第二问" and t2.parent == t1.id
        assert wait_until(lambda: t2.status == DONE, 20)
        assert f.parent == t1.id
        c.grab().save(os.path.join(ART, "v06_fork.png"))
    finally:
        tm("kill-server", check=False)


def test_fork_argv_never_bypasses():
    from sdd.sessions import fork_argv
    cmd = "claude --model opus --permission-mode bypassPermissions --dangerously-skip-permissions --effort high"
    argv = fork_argv("claude", "/bin/claude", "abc", cmd)
    assert argv[:8] == ["/bin/claude", "--resume", "abc", "--fork-session", "-p", "--output-format", "json",
                        "--no-session-persistence"]
    assert "--model" in argv and "high" in argv
    assert "--permission-mode" not in argv and not any("dangerously" in a for a in argv)
    btw = fork_argv("claude", "/bin/claude", "abc", cmd, mode="btw")
    assert btw[:4] == ["/bin/claude", "-p", "--resume", "abc"] and "--no-session-persistence" in btw
    assert "--fork-session" not in btw and "--permission-mode" not in btw
    assert not any("dangerously" in a for a in btw)
    # Codex：原生分叉 exec fork <id> --ephemeral（不留记录），问题从标准输入
    cx = fork_argv("codex", "/bin/codex", "id", "codex -m gpt --dangerously-bypass-approvals-and-sandbox", "/tmp/o")
    assert cx[:5] == ["/bin/codex", "exec", "fork", "id", "--ephemeral"] and cx[-1] == "-"
    assert "--output-last-message" in cx and "gpt" in cx and not any("dangerously" in a for a in cx)
    cp = fork_argv("codex", "/bin/codex", "id", "codex --profile work -m gpt", "")
    assert cp == ["/bin/codex", "exec", "--profile", "work", "fork", "id", "--ephemeral", "--skip-git-repo-check",
                  "-m", "gpt", "-"]                                    # --profile 属于 exec 那一级


def test_fork_context_keeps_recent_turns():
    from sdd import transcripts as tr
    from sdd.sessions import FORK_CONTEXT_CHARS, fork_context
    rec = tr.Transcript("codex", "", "x", turns=[tr.HTurn(f"问{i}" + "长" * 3000, f"答{i}", complete=True)
                                                 for i in range(20)])
    text = fork_context(rec, "新问题")
    assert text.endswith("新问题") and "问19" in text and "问0长" not in text
    assert len(text) < FORK_CONTEXT_CHARS + 4000


# ---------------------------------------------------------------- 0.6.1：顺便问不需要 tmux/psmux
def _fake_claude(tmp_path, monkeypatch):
    from fake_agent import install
    from sdd import sessions
    path = install(str(tmp_path / "bin"))
    log = tmp_path / "agent.log"
    monkeypatch.setenv("FAKE_AGENT_LOG", str(log))
    monkeypatch.setattr(sessions, "agent_exe", lambda kind: path)
    return path, log


def _read_log(log):
    import json
    return [json.loads(x) for x in open(log, encoding="utf-8")] if os.path.exists(log) else []


@pytest.mark.parametrize("how", ["null", "error", "exit"])
def test_btw_falls_back_to_full_fork(tmp_path, monkeypatch, how):
    """原生顺便问没给出答案（空回答 / 报错 / 进程退出）：自动改用完整分叉，回答里注明。"""
    from sdd.sessions import run_fork
    _, log = _fake_claude(tmp_path, monkeypatch)
    monkeypatch.setenv("FAKE_AGENT_BTW", how)
    res = run_fork({"provider": "claude", "transcript_id": "tid-1"}, str(tmp_path), "随机编号是多少",
                   lambda *_: None, lambda: False, "btw")
    assert res["via"] == "fork" and not res["error"]
    assert "已改用完整分叉" in res["answer"] and res["answer"].endswith("FORK 随机编号是多少 | 来自 tid-1 | fork=True")
    kinds = [("btw" in x, "fork" in x) for x in _read_log(log)]
    assert kinds == [(True, False), (False, True)]


def test_btw_needs_a_record(tmp_path, monkeypatch):
    from sdd.sessions import SessionError, run_fork
    _fake_claude(tmp_path, monkeypatch)
    with pytest.raises(SessionError):
        run_fork({"provider": "claude", "transcript_id": ""}, str(tmp_path), "q", lambda *_: None, lambda: False)


def test_codex_native_fork(tmp_path, monkeypatch):
    """Codex：exec fork <id> --ephemeral，读 --output-last-message 的文件；不再把记录贴进问题里。"""
    import json
    import sys
    from sdd import sessions
    from fake_agent import make_exe
    log = tmp_path / "codex.log"
    # 和真的 Codex 一样按 UTF-8 读标准输入、写文件（Windows 上默认是本地代码页）
    exe = make_exe(str(tmp_path / "bin"), "codex", f"""import json, sys
sys.stdin.reconfigure(encoding="utf-8")
argv = sys.argv[1:]
q = sys.stdin.read()
open({str(log)!r}, "a", encoding="utf-8").write(json.dumps({{"argv": argv, "q": q}}, ensure_ascii=False) + "\\n")
out = argv[argv.index("--output-last-message") + 1]
open(out, "w", encoding="utf-8").write("CODEX " + q.strip() + " | " + argv[2])
""")
    monkeypatch.setattr(sessions, "agent_exe", lambda kind: exe)
    res = sessions.run_fork({"provider": "codex", "transcript_id": "019a-thread"}, str(tmp_path), "编号？",
                            lambda *_: None, lambda: False)
    assert res == {"answer": "CODEX 编号？ | 019a-thread", "error": False, "via": "fork"}
    entry = json.loads(open(log, encoding="utf-8").read().splitlines()[0])
    assert entry["argv"][:4] == ["exec", "fork", "019a-thread", "--ephemeral"] and entry["q"] == "编号？"


def test_btw_from_local_record_without_terminal(app, tmp_path, monkeypatch, request):
    """不接终端：从本机记录列表选一段对话，顺便问一句。画布上是一个独立的叶子，不能接着问。"""
    import json
    from sdd import transcripts
    from sdd.store import DONE
    import shutil
    import tempfile
    from pathlib import Path
    cfg = tmp_path / "c"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfg))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nx"))
    # 工作目录要短：Claude 把它整个变成项目文件夹名，放在 tmp_path 下时路径会重复一遍，
    # Windows 上超过 260 字符（FileNotFoundError）
    work = Path(tempfile.mkdtemp(prefix="sdd"))
    request.addfinalizer(lambda: shutil.rmtree(work, ignore_errors=True))
    d = cfg / "projects" / transcripts.claude_slug(str(work))
    d.mkdir(parents=True)
    tid = str(uuid.uuid4())
    rows = [{"type": "user", "cwd": str(work), "message": {"role": "user", "content": "记住编号 7f3a"}},
            {"type": "assistant", "message": {"id": "m1", "role": "assistant", "stop_reason": "end_turn",
                                              "content": [{"type": "text", "text": "记住了"}]}},
            {"type": "system", "subtype": "turn_duration"}]
    (d / f"{tid}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    (d / "empty.jsonl").write_text("", encoding="utf-8")                                 # 没有轮次的不列出
    recs = transcripts.recent_records()
    assert [(r.provider, r.session_id, r.cwd, r.turns, r.last) for r in recs] == \
        [("claude", tid, str(work), 1, "记住编号 7f3a")]
    _, log = _fake_claude(tmp_path, monkeypatch)
    c = show(app)
    assert not app.store.sessions
    monkeypatch.setattr(type(c), "ask_fork_record", lambda self: (recs[0], "编号是多少？", "btw"))
    n = c.fork_record(QPointF(100, 100))
    assert n.parent is None and n.origin == "fork" and not n.session_id
    assert n.meta["transcript_id"] == tid and n.meta["workdir"] == str(work)
    assert wait_until(lambda: n.status == DONE, 15), (n.status, n.answer)
    assert n.answer == f"BTW 编号是多少？ | 来自 {tid}"
    c.select(n.id)
    c.on_send("追问")
    assert not app.store.children(n.id)
    # 再问一次：同一段记录，新的叶子
    m = c.refork(n.id)
    assert m is not None and m.id != n.id and m.meta["transcript_id"] == tid
    assert wait_until(lambda: m.status == DONE, 15)
    assert [x["btw"] for x in _read_log(log)] == ["编号是多少？", "编号是多少？"]


def test_fork_dialog_modes(app):
    from sdd.canvas import ForkDialog
    from sdd import transcripts
    c = show(app)
    recs = [transcripts.RecordInfo("codex", "a", "", "/x/codexproj", 0, 2, "上一问"),
            transcripts.RecordInfo("claude", "b", "", "/x/claudeproj", 0, 3, "又一问")]
    dlg = ForkDialog(c, "", "", records=recs)
    assert dlg.record() is recs[0] and dlg.mode_box.isHidden()         # Codex 只有一种
    dlg.list.setCurrentRow(1)
    assert dlg.record() is recs[1] and not dlg.mode_box.isHidden()
    dlg.edit.setPlainText("  问题  ")
    dlg.mode_box.setCurrentIndex(1)
    assert dlg.result_value() == ("问题", "fork")
    dlg.deleteLater()


# ---------------------------------------------------------------- 0.6.1 回执：列表要快、界面线程不等；叶子不显示输入框
def _write_claude(d, tid, cwd, n_turns, pad=0):
    import json
    rows = []
    for i in range(n_turns):
        rows.append({"type": "user", "cwd": cwd, "message": {"role": "user", "content": f"第 {i} 问"}})
        rows.append({"type": "assistant", "message": {"id": f"m{i}", "role": "assistant", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": "答" + "很长的回答" * pad}]}})
        rows.append({"type": "system", "subtype": "turn_duration"})
    (d / f"{tid}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def test_recent_records_reads_only_the_tail(tmp_path, monkeypatch):
    """长记录只读末尾：最后一问、工作目录都对；第二次打开走缓存；不会完整解析。
    （测试数据总共约 2 MB：这台机器的磁盘很满，不要写大文件。）"""
    from sdd import transcripts
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "nocodex"))
    d = tmp_path / "cfg" / "projects" / "p"
    d.mkdir(parents=True)
    for k in range(30):
        _write_claude(d, f"{k:08d}-0000-0000-0000-000000000000", f"/w/proj{k}", 2)
    for k in range(3):                                                                           # 最近修改的
        _write_claude(d, f"big{k:05d}-0000-0000-0000-000000000000", f"/w/big{k}", 120, pad=300)   # 每份约 550 KB
    full, reads = [], []
    monkeypatch.setattr(transcripts, "load", lambda *a: full.append(a))                         # 不许完整解析
    real = transcripts._tail_lines
    monkeypatch.setattr(transcripts, "_tail_lines", lambda p, size, n: reads.append((p, size, n)) or real(p, size, n))
    recs = transcripts.recent_records()
    assert len(recs) == 30 and not full
    big = next(r for r in recs if r.cwd == "/w/big1")
    assert big.turns == -1 and big.last == "第 119 问"                                           # 只读了末尾：不知道总轮数
    assert all(n == transcripts.TAIL_STEPS[0] for p, size, n in reads if "big" in p)             # 末尾 256 KB 就够了
    small = next(r for r in recs if r.cwd == "/w/proj5")
    assert small.turns == 2 and small.last == "第 1 问"
    reads.clear()
    assert [r.session_id for r in transcripts.recent_records()] == [r.session_id for r in recs]
    assert not reads                                                                            # 第二次走缓存


def test_record_dialog_fills_without_blocking(app, tmp_path, monkeypatch):
    """对话框立刻出现，列表在工作线程里逐条填进来；读的时候界面线程不等。"""
    import threading
    from sdd import transcripts
    from sdd.canvas import ForkDialog
    gate = threading.Event()
    recs = [transcripts.RecordInfo("claude", f"id{i}", "", f"/w/p{i}", 0, 1, f"问{i}") for i in range(3)]

    def slow(limit=30, providers=(), each=None, cancel=None):
        for r in recs:
            gate.wait(5)
            each(r)
        return recs
    monkeypatch.setattr(transcripts, "recent_records", slow)
    c = show(app)
    dlg, task = c.open_record_dialog()
    assert isinstance(dlg, ForkDialog) and dlg.list.count() == 0 and "正在读取" in dlg.status.text()
    assert not dlg.ok_btn.isEnabled()
    gate.set()
    assert wait_until(lambda: dlg.list.count() == 3, 5)
    assert wait_until(lambda: dlg.done_loading, 5) and dlg.status.text() == ""     # 读完不再写数量
    dlg.edit.setPlainText("问一句")
    assert dlg.ok_btn.isEnabled() and dlg.record() is recs[0]
    dlg.reject()
    assert task.cancelled


def test_fork_leaf_composer_is_not_an_input(app, tmp_path, monkeypatch):
    """选中一次性叶子：没有输入框、预设、发送键；只有「再问一次」（进行中是「停止」）。打字回车也发不出去。"""
    from sdd.store import DONE, PENDING
    c = show(app)
    calls = []
    monkeypatch.setattr(app.sessions, "fork_once", lambda sid, nid: calls.append(nid))
    leaf = app.store.add_node(None, "顺便问", status=DONE, answer="答", origin="fork", x=0, y=0)
    leaf.meta = {"provider": "claude", "transcript_id": "t", "workdir": str(tmp_path), "mode": "btw"}
    c.sync()
    c.select(leaf.id)
    comp = c.composer
    assert comp.isVisible() and comp.edit.isHidden() and comp.bottom_box.isHidden()
    assert not comp.leaf_box.isHidden() and not comp.b_reask.isHidden()
    assert comp.b_stop.isHidden() and comp.b_tail.isHidden()           # 不是从画布上的会话分出的：没有「到会话末尾」
    assert "不能接着问" in comp.label.toolTip()
    comp._send("硬要追问")
    assert not app.store.children(leaf.id)
    comp.b_reask.click()
    assert len(calls) == 1
    again = app.store.nodes[calls[0]]
    assert again.status == PENDING and c.selected_id == again.id
    assert not comp.b_stop.isHidden() and comp.b_reask.isHidden()      # 进行中：只能停止
    leaf.answer = "可以，但要注意 ABA 问题；这里写入频率不高，锁的开销可以忽略。"
    c.select(leaf.id)
    QTest.qWait(50)
    c.grab().save(os.path.join(ART, "v063_leaf.png"))
    plain = app.store.add_node(None, "普通", status=DONE, answer="a", x=0, y=600)
    c.sync()
    c.select(plain.id)
    assert not comp.edit.isHidden() and not comp.bottom_box.isHidden() and comp.leaf_box.isHidden()
