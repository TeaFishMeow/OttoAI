"""i18n for terminal sessions: session/mux errors and status text render English under language=en."""
import pytest

from sdd import i18n


@pytest.fixture(autouse=True)
def restore_language():
    yield
    i18n.set_language("zh")


def test_mux_error_is_english():
    from sdd.mux import Mux, MuxError

    i18n.set_language("en")
    m = Mux("tmux", exe="")
    with pytest.raises(MuxError) as e:
        m.run("list-sessions")
    assert "tmux" in str(e.value) and "没有找到" not in str(e.value)


def test_session_state_message_is_english():
    from sdd.sessions import state_message

    i18n.set_language("en")
    assert state_message("idle") == "Idle"
    assert state_message("missing") == "The session does not exist"


def test_chinese_default_unchanged():
    from sdd.sessions import state_message

    i18n.set_language("zh")
    assert state_message("idle") == "空闲"
    assert state_message("busy", "正在运行") == "正在运行"
