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

from .i18n import tr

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
            if not dlg.status.text().startswith(("共", "没有", "读取失败")) and time.time() - t0 < load_timeout:
                QTimer.singleShot(30, step)
                return
            seen["load_secs"] = round(time.time() - t0, 2)
            seen["status"] = dlg.status.text()
            ids = [r.session_id for r in dlg.records]
            seen["rows"] = len(ids)
            if pick_tid:
                seen["found"] = pick_tid in ids
                if pick_tid in ids:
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
        log(tr("btwcheck.text_2").format(result='PASS' if ok else 'FAIL', name=name, detail=detail))
        if not ok:
            bad.append(name)

    log(f"ShuoDeDaoLi {__version__} btw-check · {sys.platform} · frozen={getattr(sys, 'frozen', False)}")
    # 1 环境
    exes = {k: agent_exe(k) or "" for k in ("claude", "codex")}
    for k, p in exes.items():
        log(tr("btwcheck.text").format(kind=k, path=p or tr("btwcheck.not_found")))
    check(tr("btwcheck.environment"), bool(exes["claude"] or exes["codex"]), tr("btwcheck.least_one_agent_command_found"))

    # 2 记录 + 画布存档里的会话（只读）
    t = time.monotonic()
    recs = transcripts.recent_records(transcripts.PICK_LIMIT)          # 和顺便问的列表一样多
    secs = time.monotonic() - t
    ids = {r.session_id: r for r in recs}
    log(tr("btwcheck.local_records_took_s").format(n=len(recs), secs=secs))
    for r in recs[:8]:
        log(tr("btwcheck.turns_modified_min_ago").format(
            provider=r.provider, sid=r.session_id[:8], turns=r.turns if r.turns >= 0 else tr("btwcheck.long"),
            mins=int((time.time() - r.mtime) // 60)))
    bound = []
    try:
        st = Store(real_home)
        for s in st.sessions.values():
            bound.append(s)
            log(tr("btwcheck.canvas_session_local_record_list").format(
                provider=s.provider, tid=(s.transcript_id or '-')[:8], listed=s.transcript_id in ids,
                turns=len(st.session_chain(s.id)) - 1))
    except Exception as e:
        log(tr("btwcheck.failed_to_read_canvas_store").format(error=e))
    check(tr("btwcheck.records"), bool(recs), tr("btwcheck.conversations").format(n=len(recs)))
    # 列表没收的记录：完整解析一遍看有没有已结束的一轮（有 = 列表漏了它）。只记 id 前缀、大小、最长一行
    missed = []
    for kind, p in transcripts.record_files()[:90]:
        if transcripts.summarize(kind, p) is not None:
            continue
        rec = transcripts.load(kind, p)
        if rec is None or not any(t.complete for t in rec.turns):
            continue
        longest = 0
        try:
            with open(p, "rb") as f:
                for ln in f:
                    longest = max(longest, len(ln))
            size = os.path.getsize(p)
        except OSError:
            size = -1
        missed.append(tr("btwcheck.mb_longest_line_mb").format(
            kind=kind, sid=rec.session_id[:8], size=size / 1048576, longest=longest / 1048576))
    for m in missed:
        log(tr("btwcheck.missing_from_list").format(row=m))
    check(tr("btwcheck.list_complete"), not missed,
          tr("btwcheck.recent_records_every_one_finished") if not missed
          else tr("btwcheck.missing").format(n=len(missed)))

    # 目标：参数给的 id 前缀 → 画布上绑定 Claude 的会话 → 最近的 Claude 记录
    # 指定了 id 却找不到：明确失败，不悄悄改问另一段对话
    target = None
    if arg:
        hits = [r for r in recs if r.session_id.startswith(arg)]
        if len(hits) != 1:
            check(tr("btwcheck.target_2"), False,
                  tr("btwcheck.record_id").format(arg=arg[:12])
                  + (tr("btwcheck.found_local_record_list") if not hits
                     else tr("btwcheck.matched_records_please_give_more").format(n=len(hits))))
            log(tr("btwcheck.did_switch_another_conversation_remaining"))
            return _finish(lines, bad, out_path)
        target = hits[0]
    if target is None:
        target = next((ids[s.transcript_id] for s in bound if s.provider == "claude" and s.transcript_id in ids), None)
    if target is None:
        target = next((r for r in recs if r.provider == "claude"), None) or (recs[0] if recs else None)
    if target is None:
        log(tr("btwcheck.record_ask_remaining_checks_skipped"))
        return _finish(lines, bad, out_path)
    log(tr("btwcheck.target").format(provider=target.provider, sid=target.session_id[:8]))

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
        log(tr("btwcheck.dialog").format(state=seen.get('state')))
        log(tr("btwcheck.list_records_loaded_in_s").format(
            status=seen.get('status', '-'), rows=seen.get('rows', '-'), secs=seen.get('load_secs', '-')))
        check(tr("btwcheck.dialog_2"), bool(seen.get("state")) and not seen.get("no_dialog"),
              tr("btwcheck.shown") if seen.get("state") else tr("btwcheck.no_dialog_within_10_seconds"))
        check(tr("btwcheck.record_selected"), bool(seen.get("found")),
              tr("btwcheck.target_record_list_2") if seen.get("found") else tr("btwcheck.target_record_list"))
        check(tr("btwcheck.confirm"), bool(seen.get("ok_enabled")) and bool(seen.get("closed_by_ok")),
              tr("btwcheck.ask_enabled_closed_after_click").format(
                  ok=seen.get('ok_enabled'), closed=seen.get('closed_by_ok')))
        check(tr("btwcheck.leaf_created"), n is not None,
              tr("btwcheck.node").format(id=n.id if n is not None else tr("btwcheck.none")))
        if n is not None and ask:
            t = time.monotonic()
            _wait(lambda: n.status in (DONE, ERROR), 330)
            ok = n.status == DONE and "OK" in (n.answer or "").upper()
            check(tr("btwcheck.answer"), ok,
                  tr("btwcheck.status_via_s_answer_chars").format(
                      status=n.status, via=n.meta.get('via', '-'), secs=time.monotonic() - t,
                      chars=len(n.answer or ''))
                  + (tr("btwcheck.contains_ok") if "OK" in (n.answer or "").upper() else ""))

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
            log(tr("btwcheck.session_entry_dialog").format(state=seen2.get('state')))
            check(tr("btwcheck.session_entry"), m is not None and m.parent == t1.id,
                  tr("btwcheck.node").format(id=m.id if m is not None else tr("btwcheck.none")))
            if m is not None and ask:
                t = time.monotonic()
                _wait(lambda: m.status in (DONE, ERROR), 330)
                ok = m.status == DONE and "OK" in (m.answer or "").upper()
                check(tr("btwcheck.session_entry_answer"), ok,
                      tr("btwcheck.status_via_s_answer_chars").format(
                          status=m.status, via=m.meta.get('via', '-'), secs=time.monotonic() - t,
                          chars=len(m.answer or '')))
        else:
            log(tr("btwcheck.canvas_session_bound_record_skipping") if arg
                 else tr("btwcheck.canvas_session_bound_claude_skipping"))
    except Exception as e:
        diag.exception("btwcheck", e)
        check(tr("btwcheck.exception"), False, f"{type(e).__name__}: {e}")
    finally:
        try:
            p = diag.path()
            if os.path.exists(p):
                log(tr("btwcheck.diagnostic_log_temporary_canvas"))
                with open(p, encoding="utf-8") as f:
                    for ln in f.read().splitlines()[-60:]:
                        log("  " + ln[:900])
        except OSError:
            pass
        for w in (app.gloss_overlay, c):
            if w is not None:
                w.hide()
        app.tray.hide()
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
