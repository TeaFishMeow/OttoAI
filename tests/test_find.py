"""从全景、缩略节点和输入框进入查找，使用真实键盘焦点。"""
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from test_ui import app, wait_until  # noqa: F401


def _key(key, mods=Qt.NoModifier):
    QTest.keyClick(QApplication.focusWidget(), key, mods)
    QApplication.processEvents()


def test_search_cancels_back_to_draft_and_keeps_prior_selection(app):
    c = app.canvas
    first = app.store.add_node(None, "一段问题", status="done", answer="短回答")
    app.store.add_node(first.id, "第二问", status="done", answer="提到频率")
    c.show_canvas()
    c.sync()
    c.select(first.id, frame=False)
    c.composer.edit.setPlainText("尚未发出的追问")
    c.composer.edit.setFocus()
    QApplication.processEvents()
    _key(Qt.Key_F, Qt.ControlModifier)
    assert c.finder.edit.hasFocus()
    c.finder.edit.setText("频率")
    assert wait_until(lambda: c.finder.results.rowCount() == 1)
    assert c.selected_id == first.id
    _key(Qt.Key_Escape)
    assert c.isVisible() and not c.finder.isVisible() and c.composer.edit.hasFocus()
    assert c.composer.edit.toPlainText() == "尚未发出的追问"
    assert c.selected_id == first.id


def test_search_uses_last_typed_query_and_navigates_to_formula(app):
    c = app.canvas
    n = app.store.add_node(None, "滤波器 🎶", status="done",
                           answer="first\n\n" * 90 + r"\[\frac{1}{2\pi RC}\]" + "\n\nlast\n\n" * 50)
    n.mode = "dot"
    other = app.store.add_node(None, "测试", status="done", answer="未命中")
    c.show_canvas()
    c.sync()
    c.view.scale(0.12, 0.12)
    c.b_find.click()
    c.finder.edit.setText(r"滤波器 \frac")
    assert wait_until(lambda: c.finder.results.rowCount() == 1)
    c.finder.edit.setText(r"\frac")
    _key(Qt.Key_Return)
    assert c.selected_id == n.id and not c.finder.isVisible()
    it = c.items[n.id]
    assert n.mode == "dot" and it.mode == "open"
    assert it.scroll > it.answer_view_h()
    assert c.view.transform().m11() >= 0.7
    _key(Qt.Key_C, Qt.ControlModifier)
    assert QApplication.clipboard().text() == r"\[\frac{1}{2\pi RC}\]"
    c.select(other.id, frame=False)
    assert it.mode == n.mode == "dot"
    assert not it.selected_text()


def test_search_arrows_and_stale_results(app):
    c = app.canvas
    first = app.store.add_node(None, "One", status="done", answer="之前\n\n" * 120 + "🌿 Focus word")
    second = app.store.add_node(None, "Two", status="done", answer="Focus")
    first.created, second.created = 1, 2
    c.show_canvas()
    c.sync()
    QApplication.processEvents()
    c.open_find()
    assert c.finder.edit.hasFocus()
    c.finder.edit.setText("focus")
    _key(Qt.Key_Down)
    assert c.finder.list.currentIndex().data(Qt.UserRole) == first.id
    _key(Qt.Key_Return)
    it = c.items[first.id]
    assert it.selected_text() == "Focus" and it.scroll > 0
    c.open_find()
    c.finder.edit.setText("two")
    assert wait_until(lambda: c.finder.results.rowCount() == 1)
    app.store.delete_subtree(second.id)
    c.sync()
    _key(Qt.Key_Return)
    assert c.finder.isVisible() and c.finder.results.rowCount() == 0
    assert c.selected_id == first.id
    _key(Qt.Key_Escape)


def test_visiting_results_restores_each_branches_text_and_selection(app):
    from PySide6.QtGui import QTextCursor
    from sdd.store import Store
    c = app.canvas
    a = app.store.add_node(None, "原问题", status="done", answer="原回答")
    b = app.store.add_node(None, "另一个话题", status="done", answer="搜索命中")
    c.show_canvas()
    c.sync()
    c.select(a.id, frame=False)
    edit = c.composer.edit
    text = "🎵 原来的\n追问"
    edit.setPlainText(text)
    cur = edit.textCursor()
    cur.setPosition(3)
    cur.setPosition(6, QTextCursor.KeepAnchor)
    edit.setTextCursor(cur)
    QApplication.processEvents()
    c.open_find()
    c.finder.edit.setText("搜索命中")
    _key(Qt.Key_Return)
    assert c.selected_id == b.id and not edit.toPlainText()
    edit.undo()
    assert not edit.toPlainText()
    edit.setPlainText("这一条还要继续写")
    c.select(a.id, frame=False)
    assert edit.toPlainText() == text and edit.textCursor().selectedText() == "原来的"
    app.store.save()
    snapshot = Store(app.store.data_dir)
    assert snapshot.nodes[a.id].meta["compose"] == text
    assert snapshot.nodes[b.id].meta["compose"] == "这一条还要继续写"
    edit.clear()
    c.select(b.id, frame=False)
    assert edit.toPlainText() == "这一条还要继续写" and "compose" not in a.meta


def test_click_during_search_debounce_and_deleted_focus_target(app):
    from PySide6.QtWidgets import QPushButton
    from PySide6.QtCore import QCoreApplication, QEvent
    c = app.canvas
    a = app.store.add_node(None, "甲", status="done")
    b = app.store.add_node(None, "乙", status="done")
    c.show_canvas()
    c.sync()
    c.select(a.id, frame=False)
    button = QPushButton(c)
    button.show()
    button.setFocus()
    QApplication.processEvents()
    c.open_find()
    button.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    c.finder.edit.setText("甲")
    assert wait_until(lambda: c.finder.results.rowCount() == 1)
    c.finder.edit.setText("乙")
    c.finder.list.clicked.emit(c.finder.list.currentIndex())
    assert c.finder.isVisible() and c.selected_id == a.id
    assert c.finder.list.currentIndex().data(Qt.UserRole) == b.id
    _key(Qt.Key_Return)
    assert c.selected_id == b.id
