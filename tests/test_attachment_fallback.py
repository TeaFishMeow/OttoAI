"""缺失图片、坏帧、读帧失败时仍可发送同一分支的其他内容。"""
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtGui import QImage

from sdd.qtutil import attachment_images, image_png
from sdd.sessions import SessionManager
from sdd.store import Attachment, Node, Store, Stroke
from sdd.video import AviReader, AviWriter


def picture():
    img = QImage(64, 36, QImage.Format_RGB32)
    img.fill(0xffffffff)
    return img


def test_terminal_does_not_create_empty_files_for_missing_images(qapp, home):
    st = Store(str(home))
    bad = st.add_capture_png(b"invalid", 20, 20)
    good = st.add_capture_png(image_png(picture()), 64, 36)
    node = Node("n", None, "看图", attachments=[Attachment(bad.id), Attachment(good.id)], session_id="s")
    mgr = SessionManager(st, SimpleNamespace())
    try:
        text = mgr.prepare_text(node)
        assert "丢失或损坏" in text and "[附图 1]" in text and "[附图 2]" not in text
        assert len(node.meta["files"]) == 1
        assert QImage(node.meta["files"][0]).width() == 64
        assert len(list((home / "agent_files").rglob("*.png"))) == 1
        node.attachments = [Attachment("no-such-capture")]
        assert "丢失或损坏" in mgr.prepare_text(node)
        assert not node.meta["files"]
    finally:
        mgr.shutdown()


@pytest.mark.parametrize("failure", ["bad_jpeg", "read_error", "missing_video", "missing_both"])
def test_unreadable_video_uses_only_the_posters_strokes(qapp, home, monkeypatch, failure):
    st = Store(str(home))
    cid, path = st.new_video_path()
    writer = AviWriter(path, 64, 36, 10)
    writer.add_jpeg(b"invalid")
    writer.add_jpeg(b"bad")
    writer.close()
    st.add_video_capture(cid, image_png(picture()), 64, 36, [0, 0, 64, 36], .2, 10, [0, .1], [0, 1], 1)
    if failure.startswith("missing"):
        Path(path).unlink()
    if failure == "missing_both":
        Path(st.capture_path(cid)).unlink()
    if failure == "read_error":
        def fail(*args):
            raise OSError("in use")
        monkeypatch.setattr(AviReader, "frames", fail)
    strokes = [Stroke("#ff0000", 3, [[5, 6], [25, 6]], 0), Stroke("#00ff00", 3, [[5, 16], [25, 16]], 1)]
    images = attachment_images(st, Attachment(cid, strokes))
    assert len(images) == 1
    if failure == "missing_both":
        assert not images[0].png and "已丢失" in images[0].label
    else:
        assert "预览帧" in images[0].label
        img = QImage.fromData(images[0].png)
        assert img.pixelColor(15, 6).name() == "#ffffff"
        assert img.pixelColor(15, 16).name() == "#00ff00"


def test_damaged_frame_skipped_with_accurate_counts(qapp, home):
    from sdd.recorder import _jpeg
    st = Store(str(home))
    cid, path = st.new_video_path()
    writer = AviWriter(path, 64, 36, 10)
    for data in (_jpeg(picture()), b"bad", _jpeg(picture())):
        writer.add_jpeg(data)
    writer.close()
    st.add_video_capture(cid, image_png(picture()), 64, 36, [0, 0, 64, 36], .3, 10, [0, .1, .2], [0, 1, 2], 2)
    images = attachment_images(st, Attachment(cid))
    assert len(images) == 2 and all(im.png for im in images)
    assert "部分帧损坏" in images[0].label and "帧 1/2" in images[0].label
    assert "帧 2/2" in images[1].label and "t=0.2s" in images[1].label
