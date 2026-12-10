"""UI i18n: scoped widgets render English under language=en and keep the Chinese source by default."""
import re

import pytest

from sdd import i18n

CJK = re.compile(r"[\u4e00-\u9fff]")


@pytest.fixture(autouse=True)
def restore_language():
    yield
    i18n.set_language("zh")


def test_icon_button_label_and_tooltip(qapp):
    from sdd.icons import IconButton
    i18n.set_language("zh")
    zh = IconButton("sdd-i18n-close", "close")
    assert zh.accessibleName() == "关闭" and zh.toolTip() == "关闭"
    i18n.set_language("en")
    en = IconButton("sdd-i18n-close", "close")
    assert en.accessibleName() == "Close" and en.toolTip() == "Close"
    assert not CJK.search(en.toolTip())
    assert zh.accessibleName() == "关闭"       # already-built widget keeps its text


def test_icon_button_shortcut_tooltip(qapp):
    from sdd.icons import IconButton
    i18n.set_language("en")
    b = IconButton("sdd-i18n-capture", "capture", shortcut="Ctrl+Alt+A")
    assert "（" not in b.toolTip() and "(Ctrl+Alt+A)" in b.toolTip()
    i18n.set_language("zh")
    b2 = IconButton("sdd-i18n-capture", "capture", shortcut="Ctrl+Alt+A")
    assert b2.toolTip() == "截图（Ctrl+Alt+A）"


def test_fork_dialog_modes(qapp):
    from sdd.canvas import ForkDialog
    i18n.set_language("zh")
    zh = ForkDialog(None, "claude", "会话名", records=[])
    assert zh.mode_box.itemText(0) == "顺便问 · 快，不用工具"
    i18n.set_language("en")
    en = ForkDialog(None, "claude", "会话名", records=[])
    assert en.mode_box.itemText(0) == "Side question · fast, no tools"
    assert not CJK.search(en.mode_box.itemText(0))
    assert en.mode_box.toolTip().startswith("Claude native /btw")


def test_leaf_no_followup_flash_is_translated(home, qapp):
    from sdd.canvas import CanvasOverlay
    from sdd.config import Settings
    from sdd.store import DONE, Store

    def leaf_flash():
        store = Store(home)
        leaf = store.add_node(None, "一次性的问题", (), DONE, 0, 0, answer="答", origin="fork")
        c = CanvasOverlay(store, Settings(), lambda: None)
        c.select(leaf.id, frame=False)
        c.node_action(leaf.id, "branch")
        c.hide()
        return c._flash_text

    i18n.set_language("zh")
    zh = leaf_flash()
    i18n.set_language("en")
    en = leaf_flash()
    assert zh == "一次性提问不能接着问：到会话末尾问，或者再问一次"
    assert not CJK.search(en) and en != zh


def test_gloss_toolbar_labels(qapp):
    from sdd.gloss import Toolbar
    i18n.set_language("en")
    en = Toolbar(None, 0.5)
    assert en.b_freeze.text() == "Freeze" and en.b_live.text() == "Follow"
    assert en.slider.accessibleName() == "Confusion threshold"
    en.deleteLater()
    i18n.set_language("zh")
    zh = Toolbar(None, 0.5)
    assert zh.b_freeze.text() == "冻结" and zh.b_live.text() == "跟随"
    zh.deleteLater()
