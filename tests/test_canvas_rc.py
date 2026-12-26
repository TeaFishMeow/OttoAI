"""复测1 的离屏事件及长文性能回归。"""
import os
import statistics
import sys
import threading
import time

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

sys.path.insert(0, os.path.dirname(__file__))
from test_ui import app, send_mouse, wait_until
from sdd import mathtex


def center(c, it):
    c.view.centerOn(it.sceneBoundingRect().center())
    QApplication.processEvents()
    return c.view.viewport()


def test_dot_drag(app):
    c = app.canvas
    c.show_canvas()
    nodes = []
    for i in range(3):
        nodes.append(c.store.add_node(nodes[-1].id if nodes else None, f'Question {i}', status='done',
                                      answer='Content', x=600*i, y=0))
    c.sync()
    n = nodes[1]
    it = c.items[n.id]
    v = center(c, it)
    p = c.view.mapFromScene(it.mapToScene(it.body().center()))
    assert it.mode == 'dot' and c.view.itemAt(p) is it
    x, y, w, h = n.x, n.y, n.w, n.h
    send_mouse(v, QEvent.MouseButtonPress, p)
    for i in range(1, 6):
        send_mouse(v, QEvent.MouseMove, p + QPoint(14*i, 7*i), Qt.NoButton, Qt.LeftButton)
    send_mouse(v, QEvent.MouseButtonRelease, p + QPoint(70, 35), Qt.LeftButton, Qt.NoButton)
    z = c.view.transform().m11()
    assert abs((n.x-x)*z-70) < 2 and abs((n.y-y)*z-35) < 2 and (w, h) == (n.w, n.h)


def test_selection_during_math(app, monkeypatch):
    c = app.canvas
    c.show_canvas()
    release = threading.Event()
    original = mathtex.render

    def slow(*args, **kwargs):
        assert release.wait(20)
        return original(*args, **kwargs)

    monkeypatch.setattr(mathtex, 'render', slow)
    try:
        n = c.store.add_node(None, 'Question', status='done', answer=r'Select 8745 $Q=\frac{x}{y}$ more')
        c.sync()
        it = c.items[n.id]
        assert it.mode == 'card' and it._snip_task is not None
        v = center(c, it)
        line = it._snip_doc.begin().layout().lineAt(0)
        origin = it._snippet_rect().topLeft()
        a, b = [c.view.mapFromScene(it.mapToScene(origin + QPointF(x, line.y()+line.height()/2))) for x in (1, 58)]
        send_mouse(v, QEvent.MouseButtonPress, a)
        send_mouse(v, QEvent.MouseMove, b, Qt.NoButton, Qt.LeftButton)
        text = it.selected_text()
        assert text.startswith('Sel')
        release.set()
        assert wait_until(lambda: it._snip_task is None, 30)
        assert it._drag and it.selected_text() == text
        send_mouse(v, QEvent.MouseButtonRelease, b, Qt.LeftButton, Qt.NoButton)
        assert it.selected_text().startswith('Sel')
    finally:
        release.set()


def test_oversized(app):
    c = app.canvas
    c.show_canvas()
    n = c.store.add_node(None, 'Test', status='done', answer='Read the letters. '*300)
    n.w, n.h, n.mode = 1120, 330, 'open'
    c.sync()
    it = c.items[n.id]

    def letters(layer):
        img = QImage(4600, 1500, QImage.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(4)
        img.fill(Qt.transparent)
        with QPainter(img) as p:
            p.translate(15, 24)
            if layer:
                assert it._paint_layered(p, live=True)
            else:
                it._paint_body(p)
        return sum(img.pixelColor(x, y).lightness() > 140 for y in range(250, 1150, 2) for x in range(4190, 4450, 2))

    a, b = letters(False), letters(True)
    print('wide card readable pixels', a, b)
    assert a > 10 and b/a > .75


@pytest.mark.parametrize('body', [r'Use $f=x^2$ and $\alpha$ '+'\n\n', 'Hello\n\n```text\n'+'ordinary line of code\n'*20000+'\n```\n'], ids=['math', 'code'])
def test_bounded_snippet(app, body):
    c = app.canvas
    c.show_canvas()
    text = body * max(1, 300000//len(body))
    n = c.store.add_node(None, 'Question', status='done', answer=text)
    start = time.perf_counter()
    c.sync()
    elapsed = time.perf_counter() - start
    it = c.items[n.id]
    times = []
    for _ in range(3):
        start = time.perf_counter()
        it.relayout()
        times.append(time.perf_counter()-start)
    print('snippet', len(text), 'sync ms', elapsed*1000, 'relayout ms', statistics.median(times)*1000)
    assert it._snip_doc.characterCount() <= 1601 and n.answer == text
