"""Canvas answer selection preserves readable text and copyable TeX."""
import os
import sys

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app, send_mouse  # noqa: E402,F401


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


def test_idle_canvas_has_no_polling_timers(app):
    c = app.canvas
    c.show_canvas()
    QApplication.processEvents()
    assert not c._flush.isActive()
    assert not c._anim.isActive()
    n = app.store.add_node(None, 'Question', status='pending')
    c.sync()
    assert c._anim.isActive()
    n.status = 'done'
    c._mark_dirty(n.id)
    c._flush_dirty()
    assert not c._anim.isActive()
