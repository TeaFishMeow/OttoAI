"""设置窗口保存前的检查：写错的快捷键、重复的快捷键、用 API 却没填模型名。"""
from sdd.config import Settings


def make(qapp, **kw):
    from sdd import theme
    from sdd.settings_dialog import SettingsDialog
    theme.apply(theme.DEFAULT, qapp)
    return SettingsDialog(Settings(**kw))


def test_defaults_pass(qapp, home):
    d = make(qapp)
    assert d.problems() == []
    d.close()


def test_bad_and_duplicate_hotkeys_block_save(qapp, home):
    d = make(qapp)
    d.hk_cap.setText("Ctrl+Bogus")
    d.hk_rec.setText(d.hk_glo.text())
    probs = d.problems()
    assert [w for _t, w, _m in probs] == [d.hk_cap, d.hk_rec]
    assert "无法识别" in probs[0][2] and "同一组" in probs[1][2]
    d.accept()                                     # 有问题：不关闭，切到快捷键页并显示原因
    assert d.result() == 0 and not d.err.isHidden()
    assert d.tabs.currentIndex() == d._tab_keys.index("keys")
    d.hk_cap.setText("")                           # 留空 = 不用这个快捷键
    d.hk_rec.setText("Ctrl+Alt+R")
    assert d.problems() == []
    d.close()


def test_empty_model_only_matters_when_using_api(qapp, home):
    d = make(qapp, provider="mock")
    d.chat.setText("")
    assert d.problems() == []
    d.provider.setCurrentIndex(d.provider.findData("openai"))
    assert [w for _t, w, _m in d.problems()] == [d.chat]
    d.close()
