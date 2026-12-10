"""真实 CLI 验收（ShuoDeDaoLi.exe --cli-check [claude|codex|both]，或 python tools/cli_acceptance.py）。

用本机已安装且已登录的 Claude CLI / Codex CLI，走产品自己的代码路径（App → 画布/划线 → Client → agents），
喂只有"看图"才能答对的随机合成图。不读取任何 API Key / token；数据目录用一次性临时目录，结束即删。

  1 截图     图里随机 6 位代码，问"代码是什么"
  2 圈画     一行 5 个随机词，红圈圈住其中一个，问"被圈住的是哪个"
  3 录屏     经 Recorder 真实录成 AVI 的合成录屏，依次出现 4 个随机词，问出现顺序
  4 划线     划线（快速模型）要划出图中的生造词
  5 历史解释 关闭后从历史重新打开，点词解释；含义只写在图里（OCR 关闭，文字上下文里没有）
报告写到 数据目录\\clicheck.txt。
"""
import json
import math
import os
import random
import re
import shutil
import sys
import tempfile
import time

from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from .i18n import tr

ALPHA = "ACDEFHJKMNPRTUVWXY3479"
WORDS = ["APPLE", "RIVER", "TIGER", "CLOUD", "PIANO", "MANGO", "ROBOT", "CANDLE", "LEMON", "ROCKET",
         "PEPPER", "BRIDGE", "CASTLE", "GUITAR", "PLANET", "SALMON", "TURTLE", "VIOLIN", "WALNUT", "ZEBRA"]
FRUITS = [("purple", "紫"), ("orange", "橙"), ("green", "绿")]


def _img(w, h, bg="#fff7d6"):
    img = QImage(w, h, QImage.Format_RGB888)
    img.fill(QColor(bg))
    return img


_FAMILY = {"name": ""}


def _ensure_font(log=print) -> str:
    """合成图上的字必须真的画得出来。Windows 的 offscreen 平台不会自动加载系统字体，字会全变成方框，
    所以显式注册 C:\\Windows\\Fonts 里的字体。最后检查拉丁字母是否有字形。"""
    from PySide6.QtGui import QFontDatabase, QFontMetrics
    if sys.platform == "win32":
        fonts = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")
        for fn in ("arialbd.ttf", "arial.ttf", "consolab.ttf", "consola.ttf", "segoeui.ttf"):
            fid = QFontDatabase.addApplicationFont(os.path.join(fonts, fn))
            fams = QFontDatabase.applicationFontFamilies(fid) if fid >= 0 else []
            if fams and not _FAMILY["name"]:
                _FAMILY["name"] = fams[0]
    f = QFont(_FAMILY["name"]) if _FAMILY["name"] else QFont()
    ok = all(QFontMetrics(f).inFont(ch) for ch in "AZ09")
    log(tr("clicheck.font_latin_glyphs_present" if ok else "clicheck.font_latin_glyphs_missing_synthetic").format(
        family=f.family() or tr("clicheck.default")))
    return f.family()


def _text(img, s, x, y, px=56, color="#1a237e", bold=True):
    p = QPainter(img)
    p.setRenderHint(QPainter.TextAntialiasing)
    f = QFont(_FAMILY["name"]) if _FAMILY["name"] else QFont()
    f.setPixelSize(px)
    f.setBold(bold)
    p.setFont(f)
    p.setPen(QColor(color))
    p.drawText(x, y, s)
    w = p.fontMetrics().horizontalAdvance(s)
    p.end()
    return w


def _wait(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        QApplication.processEvents()
        if cond():
            return True
        time.sleep(0.02)
    return cond()


def _norm(s):
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _ask(app, prompt, timeout):
    from .store import DONE, ERROR
    c = app.canvas
    n = app.store.nodes[c.selected_id]
    answered = n.status in (DONE, ERROR) and n.question
    c.composer.edit.setPlainText(prompt)
    QTest.keyClick(c.composer.edit, Qt.Key_Return)
    node = app.store.children(n.id)[-1] if answered else n
    _wait(lambda: node.status in (DONE, ERROR), timeout)
    return node


def _leftovers():
    tmp = tempfile.gettempdir()
    try:
        return sorted(d for d in os.listdir(tmp) if d.startswith(("sdd-claude-", "sdd-codex-")))
    except OSError:
        return []


def run_kind(kind, timeout, log):
    from . import agents
    from .app import App
    from .qtutil import image_png
    from .store import DONE, Stroke, Term, new_id

    res = []
    home = tempfile.mkdtemp(prefix="sdd-clicheck-")
    old_home = os.environ.get("SDD_HOME")
    os.environ["SDD_HOME"] = home
    t0 = time.monotonic()
    app = App(QApplication.instance())
    startup = time.monotonic() - t0
    if app.hooks:                       # 不和正在运行的说的道理抢快捷键
        app.hooks.stop()
    infos = agents.REGISTRY.wait(90)
    log(tr("clicheck.cli_app_constructed_s_detection").format(
        kind=kind, startup=startup, done=agents.REGISTRY.done))
    for k, i in infos.items():
        log(tr("clicheck.detected_path").format(kind=k, label=i.label(), path=i.path or '-'))
    app.settings.provider = "auto"
    log(tr("clicheck.auto_selected_without_a_key").format(provider=app.settings.effective_provider))
    app.settings.provider = f"{kind}-cli"
    app.settings.cli_timeout = timeout
    c = app.canvas

    def record(item, ok, dt, answer, expect):
        r = {"kind": kind, "item": item, "ok": bool(ok), "secs": round(dt, 1), "expect": expect,
             "answer": (answer or "").strip().replace("\n", " ")[:200]}
        res.append(r)
        log(tr("clicheck.s_expected_answer").format(
            result='PASS' if ok else 'FAIL', item=item, secs=dt, expect=expect, answer=r['answer']))

    try:
        if not infos.get(kind) or not infos[kind].usable:
            record(tr("clicheck.detection"), False, 0, infos[kind].label() if infos.get(kind) else tr("clicheck.no_result"),
                   tr("clicheck.installed_and_signed_in"))
            return res

        # 1 截图
        cd = "".join(random.choice(ALPHA) for _ in range(6))
        img = _img(520, 200)
        _text(img, cd, 40, 120, px=64)
        cap = app.store.add_capture_png(image_png(img), img.width(), img.height())
        c.start_carry(cap.id)
        c.drop_carry(QPointF(0, 0))
        t = time.monotonic()
        n = _ask(app, tr("clicheck.6_character_code_written_large"), timeout)
        record(tr("clicheck.screenshot"), n.status == DONE and cd in _norm(n.answer), time.monotonic() - t, n.answer, cd)

        # 2 圈画
        words = random.sample(WORDS, 5)
        target = random.randrange(5)
        img = _img(900, 160, "#ffffff")
        x, boxes = 20, []
        for w in words:
            adv = _text(img, w, x, 95, px=34, color="#222222")
            boxes.append((x, adv))
            x += adv + 40
        cap = app.store.add_capture_png(image_png(img), img.width(), img.height())
        c.start_carry(cap.id)
        c.drop_carry(QPointF(0, 2000))
        node = app.store.nodes[c.selected_id]
        bx, bw = boxes[target]
        cx, cy, rx, ry = bx + bw / 2, 82, bw / 2 + 16, 34
        pts = [[cx + rx * math.cos(a / 40 * 2 * math.pi), cy + ry * math.sin(a / 40 * 2 * math.pi)] for a in range(41)]
        node.attachments[0].strokes.append(Stroke("#ff3b30", 5, pts))
        t = time.monotonic()
        n = _ask(app, tr("clicheck.one_word_image_circled_red"), timeout)
        others = [w for i, w in enumerate(words) if i != target]
        ok = n.status == DONE and words[target] in _norm(n.answer) and not any(w in _norm(n.answer) for w in others)
        record(tr("clicheck.annotate"), ok, time.monotonic() - t, n.answer, words[target])

        # 3 录屏：真实 Recorder，合成帧每秒换一个词
        seq = random.sample(WORDS, 4)
        app.settings.record_fps = 8
        app.settings.max_video_frames = 8
        st = {"t": None}

        def grab():
            if st["t"] is None:
                st["t"] = time.monotonic()
            k = min(3, int(time.monotonic() - st["t"]))
            im = _img(480, 200, ["#e3f2fd", "#fce4ec", "#e8f5e9", "#fff3e0"][k])
            _text(im, f"{k + 1}/4", 20, 40, px=22, color="#555555", bold=False)
            _text(im, seq[k], 60, 130, px=60)
            return im
        app._on_record_selected(QImage(), QRect(0, 0, 480, 200), None, QApplication.primaryScreen(),
                                grab_fn=grab, show_chrome=False)
        _wait(lambda: st["t"] is not None and time.monotonic() - st["t"] > 4.3, 15)
        app.toggle_record()
        _wait(lambda: c.carry is not None, 15)
        c.drop_carry(QPointF(0, 4000))
        vcap = app.store.captures[app.store.nodes[c.selected_id].attachments[0].capture_id]
        t = time.monotonic()
        n = _ask(app, tr("clicheck.screen_recording_large_word_center"),
                 timeout)
        order = list(dict.fromkeys(re.findall("|".join(seq), (n.answer or "").upper())))
        record(tr("app.record_screen"), n.status == DONE and order == seq, time.monotonic() - t, n.answer,
               tr("clicheck.frames_8_representative_frames_sent").format(
                   words=" ".join(seq), kind=vcap.kind, frames=len(vcap.frame_times)))

        # 4 划线 + 5 历史解释
        fake = "".join(random.choice("BDFGKLMPRSTVZ") + random.choice("AEIOU") for _ in range(3)).upper() + "X"
        color_en, color_zh = random.choice(FRUITS)
        img = _img(900, 220, "#ffffff")
        _text(img, "Weekend market notes", 20, 50, px=30, color="#333333")
        _text(img, f"We bought fresh {fake} and some bread.", 20, 110, px=30, color="#111111", bold=False)
        _text(img, f"({fake} = a {color_en} fruit from the hills)", 20, 170, px=26, color="#555555", bold=False)
        t = time.monotonic()
        app._on_gloss_selected(img, QRect(0, 0, 900, 220), None, QApplication.primaryScreen())
        ov = app.gloss_overlay
        _wait(lambda: ov.gloss.status in ("done", "error", "cancelled"), timeout)
        terms = [x.text for x in ov.gloss.terms]
        hit = any(fake in _norm(x) for x in terms)
        record(tr("clicheck.underline"), ov.gloss.status == "done" and hit, time.monotonic() - t,
               tr("clicheck.terms").format(status=ov.gloss.status, error=ov.gloss.error or "", n=len(terms),
                                           terms=terms[:10]), fake)
        gid, cid = ov.gloss.id, ov.capture_id
        ov.close()
        app.open_gloss_view(cid, gid)
        ov2 = app.gloss_overlay
        tm = next((x for x in ov2.gloss.terms if fake in _norm(x.text)), None)
        if tm is None:   # 划线没划到也要单独测解释路径
            tm = Term(new_id("term"), fake, [20, 80, 200, 40], 0.9)
            ov2.gloss.terms.append(tm)
        tm.detail = ""
        app.store.explain_cache.clear()
        t = time.monotonic()
        ov2._explain(tm)
        _wait(lambda: bool(tm.detail), timeout)
        ans = tm.detail or ""
        ok = (color_zh in ans or color_en in ans.lower()) and ("果" in ans or "fruit" in ans.lower())
        record(tr("clicheck.history_explain"), ok, time.monotonic() - t, ans or tr("clicheck.failed_or_timed_out"),
               tr("clicheck.a_fruit").format(fake=fake, color=color_zh))
        ov2.close()
        res.append({"kind": kind, "item": tr("clicheck.no_implicit_nodes"), "ok": len(app.store.nodes) == 3,
                    "answer": tr("clicheck.nodes").format(n=len(app.store.nodes))})

        # 6 停止回答：真实 CLI 进程（树）被杀掉
        from .store import ERROR
        c.select(n.id)
        c.composer.edit.setPlainText(tr("clicheck.write_1500_character_explanatory_essay"))
        QTest.keyClick(c.composer.edit, Qt.Key_Return)
        kid = app.store.children(n.id)[-1]
        _wait(lambda: bool(agents._RUNNING), 30)
        procs = list(agents._RUNNING)
        _wait(lambda: False, 1.5)
        t = time.monotonic()
        c.stop_answer(kid.id)
        gone = _wait(lambda: not agents._RUNNING and all(p.poll() is not None for p in procs), 10)
        record(tr("canvas.stop_answering"), bool(procs) and gone and kid.status == ERROR, time.monotonic() - t,
               tr("clicheck.processes_ended_node").format(pids=[p.pid for p in procs], gone=gone, status=kid.status),
               tr("clicheck.cli_process_ends_within_10s"))
    except Exception as e:  # 透明报告，不吞错
        import traceback
        record(tr("btwcheck.exception"), False, 0, traceback.format_exc(limit=4), str(e))
    finally:
        for w in (app.gloss_overlay, c):
            if w is not None:
                w.hide()
        app.tray.hide()
        if app.hooks:
            app.hooks.stop()
        agents.kill_all()
        for tm in (c._save_timer, c._flush, c._anim):   # 临时数据目录马上要删：停掉延迟保存
            tm.stop()
        app.store._listeners.clear()
        if old_home is None:
            os.environ.pop("SDD_HOME", None)
        else:
            os.environ["SDD_HOME"] = old_home
        shutil.rmtree(home, ignore_errors=True)
    return res


def run(which="both", out_path="", timeout=None) -> int:
    from . import __version__
    from .config import data_dir
    os.environ["SDD_OCR"] = "none"           # 答案只能来自图片本身
    os.environ.pop("SDD_NO_CLI_DETECT", None)
    out_path = out_path or os.path.join(data_dir(), "clicheck.txt")
    timeout = int(timeout or os.environ.get("SDD_CLICHECK_TIMEOUT", "240"))
    QApplication.instance() or QApplication(sys.argv)
    lines = []

    def log(s):
        print(s, flush=True)
        lines.append(s)

    log(tr("clicheck.shuodedaoli_cli_check_frozen_path").format(
        version=__version__, platform=sys.platform, frozen=getattr(sys, 'frozen', False),
        path_entries=len(os.environ.get('PATH', '').split(os.pathsep))))
    _ensure_font(log)
    before = _leftovers()
    allres = []
    for kind in (["claude", "codex"] if which == "both" else [which]):
        allres += run_kind(kind, timeout, log)
    from . import agents
    left = [d for d in _leftovers() if d not in before]
    log(tr("clicheck.leftover_temp_dirs_cli_subprocesses").format(
        left=left or tr("btwcheck.none"), n=len(agents._RUNNING)))
    bad = [r for r in allres if not r["ok"]]
    log("RESULT: " + ("ALL OK" if not bad and not left else f"FAILED {len(bad)}: "
                      + ", ".join(f"{r['kind']}/{r['item']}" for r in bad)))
    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
        f.write("\nJSON " + json.dumps(allres, ensure_ascii=False) + "\n")
    print("report:", out_path)
    return 1 if bad or left else 0
