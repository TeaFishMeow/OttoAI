"""Canvas answer selection preserves readable text and copyable TeX."""
import os
import sys

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app, send_mouse, wait_until  # noqa: E402,F401


def test_answer_can_be_selected_and_copied(app):
    c = app.canvas
    c.setGeometry(0, 0, 1200, 800)
    c.show_canvas()
    n = app.store.add_node(None, '问题 🎨 Question', status='done', answer=r'能量 🎨 \(E=mc^2\) is conserved.')
    n.mode = 'open'
    c.sync()
    c.select(n.id, frame=False)
    it = c.items[n.id]
    QApplication.processEvents()
    ar = it.answer_rect()
    p0 = c.view.mapFromScene(it.mapToScene(ar.topLeft() + QPointF(3, 8)))
    p1 = c.view.mapFromScene(it.mapToScene(ar.topLeft() + QPointF(170, 8)))
    vp = c.view.viewport()
    send_mouse(vp, QEvent.MouseButtonPress, p0)
    send_mouse(vp, QEvent.MouseMove, p1, Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, p1, Qt.LeftButton, Qt.NoButton)
    assert it._answer_selection.hasSelection()
    # Selecting across an embedded image copies its original LaTeX source.
    QTest.keyClick(vp, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClick(vp, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text().strip() == n.answer
    pos = c.view.mapFromScene(it.mapToScene(it._prompt_rect.center()))
    send_mouse(vp, QEvent.MouseButtonPress, pos)
    send_mouse(vp, QEvent.MouseButtonRelease, pos, Qt.LeftButton, Qt.NoButton)
    QTest.keyClick(vp, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClick(vp, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == n.prompt
    assert not c.grab().isNull()


def test_follow_up_formula_round_trip(app):
    from sdd.find import _excerpt
    from sdd.mathtex import preview_text
    c = app.canvas
    c.show_canvas()
    tex = '\\[\n' + r'n=12\log_2\left(\frac{880}{440}\right)=12' + '\n\\]'
    prompt = tex + '\n把 **880** 改成 660 Hz 呢？'
    n = app.store.add_node(None, prompt, status='done', answer=r'约为 $7$ 个半音。')
    n.mode = 'card'
    c.sync()
    it = c.items[n.id]
    summary = it._prompt_p.toPlainText()
    assert summary == preview_text(prompt) and '12 log₂' in summary and '880/440' in summary
    assert '\\' not in summary and '**' not in summary
    assert '880/440' in _excerpt('引言' * 120 + prompt, ['440'])
    n.mode = 'open'
    c.sync()
    c.select(n.id, frame=False)
    it.highlight_match('440')
    assert it.selected_text() == tex
    assert wait_until(lambda: it._prompt_task is None and it._math_task is None, 20)
    assert it.selected_text() == tex
    doc = it._prompt_doc
    assert doc.toPlainText().count('\ufffc') == 1 and '**' not in doc.toPlainText()
    assert not it.prompt_elided
    c.view.centerOn(it)
    QApplication.processEvents()
    block = doc.findBlock(it._prompt_selection[0])
    line = block.layout().lineAt(0)
    center = doc.documentLayout().blockBoundingRect(block).topLeft() + line.naturalTextRect().center()
    m = doc.documentMargin()
    local = it._prompt_rect.topLeft() + center - QPointF(m, m)
    vp = c.view.viewport()
    pos = c.view.mapFromScene(it.mapToScene(local))
    it.clear_text_selection()
    QTest.mouseClick(vp, Qt.LeftButton, Qt.NoModifier, pos)
    assert it.selected_text() == tex
    QTest.keyClick(vp, Qt.Key_A, Qt.ControlModifier)
    QTest.keyClick(vp, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text().strip() == tex + '\n把 880 改成 660 Hz 呢？'
    assert n.prompt == prompt and not c.grab().isNull()


def test_rich_prompt_selection_after_formula_and_replacement(app):
    c = app.canvas
    n = app.store.add_node(None, '🎵 $f_1$ **音高** 和 `code`', status='done', answer='Answer')
    n.mode = 'open'
    c.sync()
    it = c.items[n.id]
    it.highlight_match('音高')
    assert it.selected_text() == '音高'
    n.prompt = 'Replacement'
    c.sync()
    assert c.math_pool.waitForDone(10000)
    QApplication.processEvents()
    assert it._prompt_doc is None and not it.selected_text()
    assert it._prompt_p.toPlainText() == n.prompt


def test_elided_prompt_uses_visible_text_for_drag_and_copy(app):
    from sdd.canvas import PROMPT_CARD_LINES, PROMPT_LINES
    c = app.canvas
    c.show_canvas()
    prompt = "🎵 intro\r\nx   🎸\r\nthird line   is long " + "音阶" * 45
    n = app.store.add_node(None, prompt, status="done", answer="answer")
    n.mode = "card"
    c.sync()
    it = c.items[n.id]
    c.view.centerOn(it)
    QApplication.processEvents()
    para = it._prompt_p
    line, offset, end = para.display_line(PROMPT_CARD_LINES - 1, PROMPT_CARD_LINES)
    assert offset > 0 and end > offset + 12
    area = it._prompt_rect
    y = area.y() + line.y() + line.height() / 2
    start = QPointF(area.x() + 1, y)
    hit = QPointF(area.x() + line.cursorToX(12)[0], y)
    assert it._prompt_at(hit)
    assert it._prompt_position(hit) == offset + 12
    assert it._prompt_position(QPointF(area.right(), y)) == end
    vp = c.view.viewport()
    p0, p1 = [c.view.mapFromScene(it.mapToScene(pos)) for pos in (start, hit)]
    send_mouse(vp, QEvent.MouseButtonPress, p0)
    send_mouse(vp, QEvent.MouseMove, p1, Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, p1, Qt.LeftButton, Qt.NoButton)
    assert it.selected_text() == "x   🎸\nthird"
    assert it.mode == "card"
    n.mode, n.w = "open", 260
    c.sync()
    area = it._prompt_rect
    line, offset, end = para.display_line(PROMPT_LINES - 1, PROMPT_LINES, area.width() - it._more_width)
    assert line.naturalTextWidth() <= area.width() - it._more_width + 1
    assert it._prompt_position(area.bottomRight()) == end
    it._prompt_selection = (offset, end)
    assert line.textLength() == end - offset + 1
    assert it.selected_text().startswith("third line   ")
    assert "…" not in it.selected_text()


def test_long_answer_drag_and_live_selection(app):
    from sdd import motion
    c = app.canvas
    c.show_canvas()
    n = app.store.add_node(None, "question", status="streaming", answer="Opening **line**.\n\n" * 80)
    n.mode, n.h = "open", 200
    c.sync()
    c.select(n.id, frame=False)
    it = c.items[n.id]
    c.view.centerOn(it.sceneBoundingRect().center())
    QApplication.processEvents()
    vp = c.view.viewport()
    ar = it.answer_rect()
    start = c.view.mapFromScene(it.mapToScene(ar.topLeft() + QPointF(1, 8)))
    end = c.view.mapFromScene(it.mapToScene(ar.bottomLeft() + QPointF(55, 32)))
    send_mouse(vp, QEvent.MouseButtonPress, start)
    send_mouse(vp, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
    assert wait_until(lambda: it.scroll > 50)
    send_mouse(vp, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    assert not motion.ticker().has(("select", id(it)))
    first = it.selected_text()
    assert first.startswith("Opening line.") and first.count("Opening") > 2
    n.answer += "the final word"
    n.status = "done"
    it.relayout()
    assert it.selected_text() == first
    n.answer = "replacement"
    it.relayout()
    assert not it.selected_text()


def test_search_and_select_inside_long_prompt_without_pushing_answer_offscreen(app):
    from sdd import motion
    c = app.canvas
    c.show_canvas()
    prompt = ("🎸 older line\n" * 140) + "find me\n" + ("recent line\n" * 40)
    n = app.store.add_node(None, prompt, status="done", answer="Answer\n\n" * 100)
    c.sync()
    c._visit_result(n.id, "find me")
    it = c.items[n.id]
    assert it.selected_text() == "find me" and it._prompt_scroll > 0
    assert it.body().height() <= n.h and it.answer_view_h() > 60
    line = it._prompt_p._lay.lineForTextPosition(it._prompt_selection[0])
    area = it._prompt_view()
    top = line.y() - it._prompt_scroll
    assert 0 <= top <= area.height() - line.height()
    c.view.centerOn(it.sceneBoundingRect().center())
    QApplication.processEvents()
    start = c.view.mapFromScene(it.mapToScene(area.topLeft() + QPointF(1, top + line.height() / 2)))
    end = c.view.mapFromScene(it.mapToScene(area.bottomLeft() + QPointF(45, 32)))
    old = it._prompt_scroll
    vp = c.view.viewport()
    send_mouse(vp, QEvent.MouseButtonPress, start)
    send_mouse(vp, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
    assert wait_until(lambda: it._prompt_scroll > old + 50)
    send_mouse(vp, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    assert it.scroll == 0 and not motion.ticker().has(("select", id(it)))
    assert it.selected_text().startswith("find me\nrecent")
    it.scroll_by(-100)
    assert it.scroll > 0
    it.scroll_by(100000, prompt=True)
    assert it._prompt_scroll == 0 and it.scroll > 0


def test_double_click_word_formula_and_prompt_follow_keyboard_focus(app):
    c = app.canvas
    c.show_canvas()
    n = app.store.add_node(None, "One 🎵\r\nSecond line", status="done", answer=r"Selection 🎨 $x^2$ end")
    n.mode = "open"
    c.sync()
    c.select(n.id, frame=False)
    it = c.items[n.id]
    c.view.centerOn(it.sceneBoundingRect().center())
    QApplication.processEvents()
    vp = c.view.viewport()

    def double_click(pos):
        p = c.view.mapFromScene(it.mapToScene(pos))
        send_mouse(vp, QEvent.MouseButtonPress, p)
        send_mouse(vp, QEvent.MouseButtonRelease, p, Qt.LeftButton, Qt.NoButton)
        send_mouse(vp, QEvent.MouseButtonDblClick, p)
        send_mouse(vp, QEvent.MouseButtonRelease, p, Qt.LeftButton, Qt.NoButton)
        assert it.mode == "open" and c.view.hasFocus()
        QTest.keyClick(QApplication.focusWidget(), Qt.Key_C, Qt.ControlModifier)
        return QApplication.clipboard().text()

    ar = it.answer_rect()
    assert double_click(ar.topLeft() + QPointF(12, 8)) == "Selection"
    block = it._answer_doc.begin()
    line = block.layout().lineAt(0)
    index = len("Selection 🎨 ".encode("utf-16-le")) // 2
    x = (line.cursorToX(index)[0] + line.cursorToX(index + 1)[0]) / 2
    assert double_click(ar.topLeft() + QPointF(x, line.height() / 2)) == "$x^2$"
    line = it._prompt_p._lay.lineAt(1)
    assert double_click(it._prompt_rect.topLeft() + QPointF(12, line.y() + line.height() / 2)) == "Second"


def test_card_drag_selects_summary_before_auto_expand(app):
    c = app.canvas
    c.show_canvas()
    n = app.store.add_node(None, 'Question', status='done', answer='Readable summary')
    c.sync()
    it = c.items[n.id]
    c.view.centerOn(it.sceneBoundingRect().center())
    QApplication.processEvents()
    assert it.mode == 'card'
    vp = c.view.viewport()
    origin = it._snippet_rect().topLeft()
    start, end = [c.view.mapFromScene(it.mapToScene(origin + QPointF(x, 7)))
                  for x in (1, it._snippet_rect().width() - 1)]
    send_mouse(vp, QEvent.MouseButtonPress, start)
    send_mouse(vp, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    assert it.mode == 'card' and it.selected_text() == 'Readable summary'
    QTest.keyClick(vp, Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == 'Readable summary'
    send_mouse(vp, QEvent.MouseButtonPress, start)
    send_mouse(vp, QEvent.MouseButtonRelease, start, Qt.LeftButton, Qt.NoButton)
    assert it.mode == 'open'


def test_card_summary_typesets_math_and_copies_source(app):
    """卡片里的回答开头和展开后一样排版：公式是排好的图（不是 X_k=∑ 这样的近似文字），拖选复制出 LaTeX 原文。"""
    c = app.canvas
    c.show_canvas()
    answer = "频谱满足 $X_k=\\sum_n x_n$ 与 $\\frac{a}{b}$。\n\n" + "后面的段落。" * 200
    n = app.store.add_node(None, 'Question', status='done', answer=answer)
    c.sync()
    it = c.items[n.id]
    assert it.mode == 'card'
    assert wait_until(lambda: it._snip_task is None, 20)
    doc = it._snip_doc
    assert doc is not None and doc.toPlainText().count('\ufffc') == 2
    assert len(doc.toPlainText()) < 600                       # 只排开头，长回答不整篇排版
    c.view.centerOn(it.sceneBoundingRect().center())
    QApplication.processEvents()
    area = it._snippet_rect()
    line = doc.begin().layout().lineAt(0)
    y = line.y() + line.height() / 2
    vp = c.view.viewport()
    start = c.view.mapFromScene(it.mapToScene(area.topLeft() + QPointF(1, y)))
    end = c.view.mapFromScene(it.mapToScene(area.topLeft() + QPointF(line.naturalTextWidth() - 1, y)))
    send_mouse(vp, QEvent.MouseButtonPress, start)
    send_mouse(vp, QEvent.MouseMove, end, Qt.NoButton, Qt.LeftButton)
    send_mouse(vp, QEvent.MouseButtonRelease, end, Qt.LeftButton, Qt.NoButton)
    assert it.mode == 'card'
    assert it.selected_text().startswith('频谱满足 $X_k=\\sum_n x_n$')
    QTest.keyClick(vp, Qt.Key_C, Qt.ControlModifier)
    assert '$X_k=\\sum_n x_n$' in QApplication.clipboard().text()
    assert not c.grab().isNull()


def test_card_summary_cut_keeps_formulas_and_code_whole():
    from sdd.canvas import _snippet_markdown
    md = "a" * 350 + "$$\n" + "x+" * 300 + "y\n$$\n\n" + "b" * 50
    cut = _snippet_markdown(md)
    assert cut.endswith("$$") and cut.count("$$") == 2
    code = "c" * 350 + "\n```\n" + "line\n" * 50 + "```\n\nafter"
    assert _snippet_markdown(code).endswith("```")
    assert _snippet_markdown("short") == "short"


def test_long_math_answer_keeps_selection_and_reading_position(app, monkeypatch):
    import threading
    from PySide6.QtGui import QTextCursor
    from sdd import mathtex

    c = app.canvas
    c.show_canvas()
    n = app.store.add_node(None, "series", status="done",
                           answer="\n\n".join(fr"🎵 Row {i}: $x_{i}$ and \[\frac{{{i}}}{{2}}\]" for i in range(14)))
    n.mode, n.h = "open", 240
    gui = threading.get_ident()
    started, release = threading.Event(), threading.Event()
    render = mathtex.render

    def slow_render(*args):
        assert threading.get_ident() != gui
        started.set()
        assert release.wait(15)
        return render(*args)

    monkeypatch.setattr(mathtex, "render", slow_render)
    try:
        c.sync()
        it = c.items[n.id]
        preview = it._answer_doc
        assert wait_until(started.is_set)
        it.highlight_match("Row 7")
        assert it.scroll > 0
        before = it._line_y(it._answer_selection.selectionStart()) - it.scroll
        cur = QTextCursor(preview)
        cur.select(QTextCursor.Document)
        text = mathtex.selection_text(cur)
        assert "$x_7$" in text and r"\[\frac{7}{2}\]" in text
    finally:
        release.set()
    assert wait_until(lambda: it._math_task is None, 20)
    assert it._answer_doc is not preview and it._answer_doc.thread() == QApplication.instance().thread()
    assert it.selected_text() == "Row 7"
    assert abs(it._line_y(it._answer_selection.selectionStart()) - it.scroll - before) < 1
    cur = QTextCursor(it._answer_doc)
    cur.select(QTextCursor.Document)
    assert mathtex.selection_text(cur) == text


def test_wide_formula_preview_keeps_the_original_click_target(app):
    c = app.canvas
    c.show_canvas()
    tex = r"\[\int_{-\infty}^{\infty} f(t)e^{-i\omega t}\,dt+\sum_{n=1}^{N} x_n e^{-i\omega n} = F(\omega)+X(\omega)\]"
    n = app.store.add_node(None, "Spectrum", status="done", answer=tex + "\n\n" + "Next paragraph\n\n" * 18)
    n.mode, n.w, n.h = "open", 260, 250
    c.sync()
    it = c.items[n.id]
    assert wait_until(lambda: it._math_task is None, 20)
    doc = it._answer_doc
    pos, = doc._sdd_wide_formulas
    c.view.centerOn(it)
    QApplication.processEvents()
    ar = it.answer_rect()
    point = QPointF(ar.center().x(), ar.top() + it._line_y(pos) - it._answer_margin())
    assert it._answer_position(point, Qt.ExactHit) == pos
    vp = c.view.viewport()
    p = c.view.mapFromScene(it.mapToScene(point))
    send_mouse(vp, QEvent.MouseMove, p, Qt.NoButton, Qt.NoButton)
    assert wait_until(c.preview.isVisible)
    assert c.preview._w > n.w and c.preview._formula is not None
    assert c.view.itemAt(p) is it
    assert not c.grab().isNull()
    send_mouse(vp, QEvent.MouseButtonPress, p)
    assert not c.preview.isVisible()
    send_mouse(vp, QEvent.MouseButtonRelease, p, Qt.LeftButton, Qt.NoButton)
    send_mouse(vp, QEvent.MouseButtonDblClick, p)
    send_mouse(vp, QEvent.MouseButtonRelease, p, Qt.LeftButton, Qt.NoButton)
    assert it.selected_text() == tex
    c.want_preview(it, pos)
    it.scroll_by(-40)
    assert not c._preview_timer.isActive() and not c.preview.isVisible()


def test_cancelled_typesetting_cannot_replace_new_answer(app):
    c = app.canvas
    n = app.store.add_node(None, "Q", status="done", answer=r"Text $\sqrt{x}$ " * 20)
    n.mode = "open"
    c.sync()
    it = c.items[n.id]
    old = it._math_task
    n.answer = "A later answer"
    c.sync()
    assert old.cancelled and it._math_task is None
    assert c.math_pool.waitForDone(10000)
    QApplication.processEvents()
    assert it._answer_doc.toPlainText() == n.answer


def test_shutdown_drains_both_prompt_and_answer_before_canvas_deletion(app):
    from sdd.qtutil import Task

    c = app.canvas
    n = app.store.add_node(None, r"求 $f(x)$", status="done", answer=r"$f(x)=\sqrt{x}$ " * 20)
    n.mode = "open"
    c.sync()
    item = c.items[n.id]
    tasks = item._prompt_task, item._math_task
    assert all(tasks)
    c.shutdown_typesetting()
    assert c.math_pool.activeThreadCount() == 0
    QApplication.processEvents()
    assert all(t.cancelled and t not in Task._alive for t in tasks)
    assert item._prompt_doc is None and item._math_task is None


def test_streamed_text_keeps_settled_math_while_new_formulas_load(app):
    from sdd.store import STREAMING
    c = app.canvas
    tex = r"\[\frac{440}{2^{1/12}}\]"
    n = app.store.add_node(None, "Q", status=STREAMING, answer="A\n\n" + tex)
    n.mode = "open"
    c.sync()
    it = c.items[n.id]
    assert wait_until(lambda: it._math_task is None, 20)
    old = it._answer_doc
    key, = old._sdd_formula_images
    it.highlight_match("440")
    assert it.selected_text() == tex
    n.answer += "\n\nSecond paragraph"
    c.sync()
    assert it._math_task is None and it._answer_doc is not old
    assert it._answer_doc._sdd_formula_images[key] is old._sdd_formula_images[key]
    n.answer += " with $f_0$"
    c.sync()
    assert it._math_task is not None and it.selected_text() == tex
    assert it._answer_doc._sdd_formula_images[key] is old._sdd_formula_images[key]
    assert wait_until(lambda: it._math_task is None, 20)
    assert it.selected_text() == tex and len(it._answer_doc._sdd_formula_images) == 2


def test_unclosed_streaming_formula_does_not_flash_raw_commands(app):
    from sdd.store import STREAMING, DONE

    prefix = "先看 $f_1$。\n\n"
    partial = r"\[12\log_2\left(\frac{880}"
    n = app.store.add_node(None, "问题", status=STREAMING, answer=prefix + partial)
    n.mode = "open"
    c = app.canvas
    c.sync()
    it = c.items[n.id]
    assert wait_until(lambda: it._math_task is None, 20)
    old = it._answer_doc
    assert "frac" not in old.toPlainText() and old.toPlainText().endswith("…")
    assert n.answer == prefix + partial
    it.highlight_match("先看")
    n.answer += r"{440}\right)"
    c.sync()
    assert it._answer_doc is old
    n.answer += r"\]"
    c.sync()
    assert wait_until(lambda: it._math_task is None, 20)
    assert it.selected_text() == "先看"
    assert it._answer_doc.toPlainText().count("\ufffc") == 2
    n.answer = partial
    c.sync()
    n.status = DONE
    c.sync()
    assert "frac" in it._answer_doc.toPlainText()


def test_resize_reuses_markdown_until_formula_needs_scaling(app, monkeypatch):
    from sdd import mathtex
    c = app.canvas
    n = app.store.add_node(None, 'Q', status='done', answer='Hello $x^2$')
    n.mode = 'open'
    c.sync()
    it = c.items[n.id]
    assert wait_until(lambda: it._math_task is None, 20)
    original = mathtex.apply_markdown
    calls = []

    def count(*args, **kwargs):
        if kwargs.get('preview'):
            calls.append(kwargs['max_w'])
        return original(*args, **kwargs)

    monkeypatch.setattr(mathtex, 'apply_markdown', count)
    it._update_docs(420)
    it._update_docs(350)
    assert not calls
    it._update_docs(8)
    it._update_docs(350)
    assert calls == [8, 350]
    assert wait_until(lambda: it._math_task is None, 20)


def test_release_without_move_and_shift_click(app):
    c = app.canvas
    c.show_canvas()
    n = app.store.add_node(None, 'Question', status='done', answer='First second third')
    n.mode = 'open'
    c.sync()
    c.select(n.id, frame=False)
    it = c.items[n.id]
    c.view.centerOn(it)
    QApplication.processEvents()
    vp = c.view.viewport()
    block = it._answer_doc.begin()
    line = block.layout().lineAt(0)

    def at(index):
        local = it.answer_rect().topLeft() + QPointF(line.cursorToX(index)[0], line.height() / 2)
        return c.view.mapFromScene(it.mapToScene(local))

    send_mouse(vp, QEvent.MouseButtonPress, at(0))
    send_mouse(vp, QEvent.MouseButtonRelease, at(5), Qt.LeftButton, Qt.NoButton)
    assert it.selected_text() == 'First'
    QTest.mouseClick(vp, Qt.LeftButton, Qt.ShiftModifier, at(12))
    assert it.selected_text() == 'First second'


def test_scroll_reuses_strip_and_releases_at_rest(app):
    from sdd import motion
    c = app.canvas
    c.show_canvas()
    n = app.store.add_node(None, 'Question', status='done', answer='paragraph\n\n' * 100)
    n.mode, n.h = 'open', 240
    c.sync()
    it = c.items[n.id]
    c.view.centerOn(it)
    it.scroll_by(-12, direct=True)
    c.view.viewport().grab()
    strip = c.view._scroll_strip
    assert strip is not None and it.scroll == 12
    it.scroll_by(-8, direct=True)
    c.view.viewport().grab()
    assert c.view._scroll_strip is strip and it.scroll == 20
    assert not motion.ticker().has(('scroll', id(it)))
    assert wait_until(lambda: not c.view._scroll_idle.isActive())
    assert c.view._scroll_strip is None


def test_idle_canvas_has_no_polling_timers(app):
    c = app.canvas
    c.show_canvas()
    QApplication.processEvents()
    assert not c._flush.isActive()
    assert not c._anim.isActive()
    n = app.store.add_node(None, 'Question', status='pending')
    c.sync()
    c.view.centerOn(c.items[n.id])
    QApplication.processEvents()
    assert c._anim.isActive()
    c.view.centerOn(10000, 10000)
    c._animate()
    assert not c._anim.isActive()
    c.view.centerOn(c.items[n.id])
    c.view.viewport().grab()
    assert c._anim.isActive()
    n.mode = "dot"
    c.sync()
    c._animate()
    assert not c._anim.isActive()
    n.mode = "open"
    c.sync()
    assert c._anim.isActive()
    n.status = 'done'
    c._mark_dirty(n.id)
    c._flush_dirty()
    assert not c._anim.isActive()
