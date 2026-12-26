"""顺便问（btw）整条路径的本机诊断：ShuoDeDaoLi.exe --btw-check [记录 id 前缀] [--no-ask]
                                  或 python -m sdd --btw-check …

把"点了没反应"拆开逐段测，每段 PASS / FAIL：
  1 环境      版本、Claude / Codex 可执行文件
  2 记录      读本机记录列表的耗时、条数；画布存档里绑定的会话能不能在列表里找到
  3 对话框    在一次性的临时画布上，弹出**真实的**顺便问对话框（本机记录列表），自动选中目标那段、填问题、点「问」，
              记录对话框的窗口状态（可见 / 在屏幕内 / 已激活）和有没有建出叶子
  4 回答      （不加 --no-ask 时）真的问一次"只回复 OK"，看原生 btw 是否答出来、多久、有没有退回完整分叉
  5 会话入口  画布存档里有绑定 Claude 的会话时：在临时画布上复刻这条会话（同一段记录、同一个进程号），
              从会话节点右键的「顺便问一句」再走一遍
只读：真实的画布存档和对话记录都不改（问题用 --no-session-persistence，不写进那段对话）。
报告写到 数据目录\\btwcheck.txt；不含对话内容、提问原文和目录名，只有 id 前缀、条数、耗时、状态。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

from PySide6.QtCore import QPoint, QPointF, QTimer
from PySide6.QtWidgets import QApplication

QUESTION = "这是一次连通性检查。请只回复两个大写字母 OK，不要别的内容。"


def _wait(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def drive_dialog(question: str, pick_tid: str = "", seen: dict = None, load_timeout: float = 20.0) -> dict:
    """下一个弹出的顺便问对话框：等本机记录读完、选中 pick_tid 那段、填问题、点「问」。结果写进 seen。"""
    from . import diag
    seen = seen if seen is not None else {}
    t0 = time.time()

    def step():
        dlg = QApplication.activeModalWidget()
        if dlg is None or dlg.objectName() != "sdd-fork-dialog":
            if time.time() - t0 < 10:
                QTimer.singleShot(30, step)
            else:
                seen["no_dialog"] = True
            return
        if "state" not in seen:
            seen["state"] = diag.window_state(dlg)
        if dlg.list is not None:
            if not dlg.done_loading and time.time() - t0 < load_timeout:
                QTimer.singleShot(30, step)
                return
            seen["load_secs"] = round(time.time() - t0, 2)
            seen["status"] = dlg.status.text() or f"{len(dlg.records)} 段"
            ids = [r.session_id for r in dlg.records]
            seen["rows"] = len(ids)
            if pick_tid:
                # 扫描和打开列表之间，目标可能被移走或被更新的记录挤出列表。
                seen["found"] = ids.count(pick_tid) == 1
                if not seen["found"]:
                    dlg.reject()
                    return
                dlg.list.setCurrentRow(ids.index(pick_tid))
        dlg.edit.setPlainText(question)
        seen["ok_enabled"] = dlg.ok_btn.isEnabled()
        dlg.ok_btn.click()
        QApplication.processEvents()
        seen["closed_by_ok"] = not dlg.isVisible()
        if dlg.isVisible():                      # 没点上：别让诊断永远卡在模态对话框里
            dlg.reject()
    QTimer.singleShot(0, step)
    return seen


def run(arg: str = "", ask: bool = True, out_path: str = "") -> int:
    from . import __version__, diag, transcripts
    from .config import data_dir
    from .sessions import agent_exe
    from .store import DONE, ERROR, Store
    real_home = data_dir()
    out_path = out_path or os.path.join(real_home, "btwcheck.txt")
    QApplication.instance() or QApplication(sys.argv)
    lines, bad = [], []

    home_dir = os.path.expanduser("~")

    def log(s):
        if home_dir and len(home_dir) > 3:
            s = s.replace(home_dir, "~")           # 报告里不出现用户名目录
        if sys.stdout is not None:
            print(s, flush=True)
        lines.append(s)

    def check(name, ok, detail):
        log(f"[{'PASS' if ok else 'FAIL'}] {name}：{detail}")
        if not ok:
            bad.append(name)

    log(f"ShuoDeDaoLi {__version__} btw-check · {sys.platform} · frozen={getattr(sys, 'frozen', False)}")
    # 1 环境
    exes = {k: agent_exe(k) or "" for k in ("claude", "codex")}
    for k, p in exes.items():
        log(f"  {k}：{p or '没有找到'}")
    check("环境", bool(exes["claude"] or exes["codex"]), "至少找到一种 Agent 命令")

    # 2 记录 + 画布存档里的会话（只读）
    t = time.monotonic()
    recs = transcripts.recent_records(transcripts.PICK_LIMIT,
                                      index=os.path.join(real_home, "record_index.json"))   # 和顺便问的列表一样多
    secs = time.monotonic() - t
    ids = {r.session_id: r for r in recs}
    log(f"  本机记录：{len(recs)} 段，用时 {secs:.2f}s")
    for r in recs[:8]:
        log(f"    {r.provider}:{r.session_id[:8]} · {r.turns if r.turns >= 0 else '长'} 轮 · "
            f"{int((time.time() - r.mtime) // 60)} 分钟前修改")
    bound = []
    try:
        st = Store(real_home)
        for s in st.sessions.values():
            bound.append(s)
            log(f"  画布会话 {s.provider}:{(s.transcript_id or '-')[:8]} · 在本机记录列表里={s.transcript_id in ids}"
                f" · 链上 {len(st.session_chain(s.id)) - 1} 轮")
    except Exception as e:
        log(f"  读画布存档失败：{e}")
    check("记录", bool(recs), f"{len(recs)} 段")
    # 列表没收的记录：完整解析一遍看有没有已结束的一轮（有 = 列表漏了它）。只记 id 前缀、大小、最长一行
    missed = []
    for kind, p in transcripts.record_files()[:90]:
        if transcripts.summarize(kind, p) is not None:
            continue
        tr = transcripts.load(kind, p)
        if tr is None or not any(t.complete for t in tr.turns):
            continue
        longest = 0
        try:
            with open(p, "rb") as f:
                for ln in f:
                    longest = max(longest, len(ln))
            size = os.path.getsize(p)
        except OSError:
            size = -1
        missed.append(f"{kind}:{tr.session_id[:8]} · {size / 1048576:.1f} MB · 最长一行 {longest / 1048576:.1f} MB")
    for m in missed:
        log("    列表漏掉：" + m)
    check("列表完整", not missed, "最近的记录里，有已结束一轮的都在列表里" if not missed else f"漏掉 {len(missed)} 段")

    # 目标：参数给的 id 前缀 → 画布上绑定 Claude 的会话 → 最近的 Claude 记录
    # 指定了 id 却找不到：明确失败，不悄悄改问另一段对话
    target = None
    if arg:
        hits = [r for r in recs if r.session_id.startswith(arg)]
        if len(hits) != 1:
            check("目标", False, f"记录 id「{arg[:12]}」" + ("在本机记录列表里找不到" if not hits
                                                          else f"匹配到 {len(hits)} 段，请写长一点"))
            log("没有改问别的对话，后面的检查跳过")
            return _finish(lines, bad, out_path)
        target = hits[0]
    if target is None:
        target = next((ids[s.transcript_id] for s in bound if s.provider == "claude" and s.transcript_id in ids), None)
    if target is None:
        target = next((r for r in recs if r.provider == "claude"), None) or (recs[0] if recs else None)
    if target is None:
        log("没有可以问的记录，后面的检查跳过")
        return _finish(lines, bad, out_path)
    log(f"  目标：{target.provider}:{target.session_id[:8]}")

    # 3～5 在一次性的临时画布上
    from . import agents
    from .app import App
    home = tempfile.mkdtemp(prefix="sdd-btwcheck-")
    old_home = os.environ.get("SDD_HOME")
    os.environ["SDD_HOME"] = home
    app = App(QApplication.instance())
    if app.hooks:
        app.hooks.stop()
    c = app.canvas
    try:
        c.show_canvas()
        _wait(lambda: False, 0.5)
        if not ask:
            app.sessions.fork_once = lambda sid, nid: None       # 只测到建出叶子为止
        seen = drive_dialog(QUESTION, target.session_id)
        n = c.fork_record(QPointF(200, 200))
        log(f"  对话框：{seen.get('state')}")
        log(f"  列表：{seen.get('status', '-')}，{seen.get('rows', '-')} 段，读完用时 {seen.get('load_secs', '-')}s")
        check("对话框", bool(seen.get("state")) and not seen.get("no_dialog"),
              "弹出了" if seen.get("state") else "10 秒内没有看到对话框")
        check("选中记录", bool(seen.get("found")), "目标那段在列表里" if seen.get("found") else "列表里找不到目标那段")
        check("确认", bool(seen.get("ok_enabled")) and bool(seen.get("closed_by_ok")),
              f"「问」可点={seen.get('ok_enabled')}，点后关闭={seen.get('closed_by_ok')}")
        check("建出叶子", n is not None, f"节点 {n.id if n is not None else '无'}")
        if n is not None and ask:
            t = time.monotonic()
            _wait(lambda: n.status in (DONE, ERROR), 330)
            ok = n.status == DONE and "OK" in (n.answer or "").upper()
            check("回答", ok, f"状态 {n.status} · 方式 {n.meta.get('via', '-')} · {time.monotonic() - t:.1f}s · "
                            f"回答 {len(n.answer or '')} 字" + (" · 含 OK" if "OK" in (n.answer or "").upper() else ""))

        # 5 会话入口：复刻画布存档里绑定 Claude 的会话（只复制数据，不连终端）
        # 指定了 id 时只复刻绑定在那段上的会话，不去问别的对话
        ses0 = next((s for s in bound if s.provider == "claude" and s.transcript_id
                     and (not arg or s.transcript_id == target.session_id)), None)
        if ses0 is not None:
            from dataclasses import asdict
            from .store import AgentSession
            ses = AgentSession(**asdict(ses0))
            ses.state = "idle"
            head = app.store.add_session(ses, 900, 200)
            t1 = app.store.add_node(head.id, "（复刻的一轮）", (), DONE, 1100, 200, answer="", session_id=ses.id)
            c.sync()
            seen2 = drive_dialog(QUESTION)
            m = c.fork_session(ses.id)
            log(f"  会话入口对话框：{seen2.get('state')}")
            check("会话入口", m is not None and m.parent == t1.id, f"节点 {m.id if m is not None else '无'}")
            if m is not None and ask:
                t = time.monotonic()
                _wait(lambda: m.status in (DONE, ERROR), 330)
                ok = m.status == DONE and "OK" in (m.answer or "").upper()
                check("会话入口回答", ok, f"状态 {m.status} · 方式 {m.meta.get('via', '-')} · "
                                       f"{time.monotonic() - t:.1f}s · 回答 {len(m.answer or '')} 字")
        else:
            log("  画布存档里没有绑定" + ("这段记录的" if arg else " Claude 的") + "会话：跳过会话入口")
    except Exception as e:
        diag.exception("btwcheck", e)
        check("异常", False, f"{type(e).__name__}: {e}")
    finally:
        try:
            p = diag.path()
            if os.path.exists(p):
                log("\n诊断日志（临时画布）：")
                with open(p, encoding="utf-8") as f:
                    for ln in f.read().splitlines()[-60:]:
                        log("  " + ln[:900])
        except OSError:
            pass
        for w in (app.gloss_overlay, c):
            if w is not None:
                w.hide()
        app.tray.hide()
        c.shutdown_typesetting()
        agents.kill_all()
        for nid in list(app.sessions._forks):
            app.sessions.stop_fork(nid)
        for tm in (c._save_timer, c._flush, c._anim):
            tm.stop()
        app.store._listeners.clear()
        if old_home is None:
            os.environ.pop("SDD_HOME", None)
        else:
            os.environ["SDD_HOME"] = old_home
        shutil.rmtree(home, ignore_errors=True)
    return _finish(lines, bad, out_path)


def _finish(lines, bad, out_path) -> int:
    lines.append("RESULT: " + ("ALL OK" if not bad else "FAILED: " + ", ".join(bad)))
    if sys.stdout is not None:
        print(lines[-1])
    try:
        os.makedirs(os.path.dirname(out_path), exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        if sys.stdout is not None:
            print("report:", out_path)
    except OSError:
        pass
    return 1 if bad else 0
