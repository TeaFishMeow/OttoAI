"""闭合圈画只描边、不填充（Windows 实测回归：画布卡片 paint 持有实心 brush，圈内被填黑挡住数字）。"""
import math

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QPainter
from PySide6.QtWidgets import QStyleOptionGraphicsItem


def circle(cx, cy, r, n=48):
    from sdd.store import Stroke
    return Stroke("#ff3b30", 5, [[cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n)]
                                 for k in range(n + 1)])


def test_draw_strokes_never_fills_even_with_solid_brush(qapp):
    from sdd.qtutil import draw_strokes
    img = QImage(200, 200, QImage.Format_ARGB32)
    img.fill(QColor("#22cc44"))
    p = QPainter(img)
    p.setBrush(QColor("black"))                     # 调用方遗留的实心 brush
    draw_strokes(p, [circle(100, 100, 60)])
    assert p.brush().color() == QColor("black")     # restore：不改变调用方状态
    p.end()
    assert img.pixelColor(100, 100) == QColor("#22cc44")          # 圈内保持原色
    assert img.pixelColor(130, 100) == QColor("#22cc44")
    ring = img.pixelColor(160, 100)
    assert ring.red() > 200 and ring.green() < 120                # 圈本身画出来了


def test_render_attachment_and_video_frames_keep_inside(qapp, home):
    from sdd.qtutil import image_png, render_attachment
    from sdd.store import Attachment, Store
    st = Store(str(home))
    img = QImage(200, 200, QImage.Format_RGB888)
    img.fill(QColor("#22cc44"))
    cap = st.add_capture_png(image_png(img), 200, 200)
    att = Attachment(cap.id, [circle(100, 100, 60)])
    out = QImage.fromData(render_attachment(st, att))
    assert out.pixelColor(100, 100).green() > 180 and out.pixelColor(100, 100).red() < 80


def _green_count(img):
    n = 0
    for y in range(0, img.height(), 2):
        for x in range(0, img.width(), 2):
            c = img.pixelColor(x, y)
            if c.green() > 170 and c.red() < 90 and c.blue() < 110:
                n += 1
    return n


def test_canvas_draft_card_paint_keeps_circle_inside(qapp, home):
    """真实的 NodeItem.paint 路径：同一草稿，有无闭合圈，图片的可见面积几乎不变（只少了圈线本身）。"""
    from sdd.app import App
    from sdd.qtutil import image_png
    app = App(qapp)
    c = app.canvas
    try:
        img = QImage(240, 160, QImage.Format_RGB888)
        img.fill(QColor("#22cc44"))
        cap = app.store.add_capture_png(image_png(img), 240, 160)
        c.start_carry(cap.id)
        c.drop_carry(QPointF(0, 0))
        n = app.store.nodes[c.selected_id]
        item = c.items[n.id]

        def paint():
            r = item.boundingRect()
            out = QImage(int(r.width()) + 2, int(r.height()) + 2, QImage.Format_ARGB32)
            out.fill(QColor("white"))
            p = QPainter(out)
            p.translate(-r.left(), -r.top())
            p.setBrush(QColor("black"))
            item.paint(p, QStyleOptionGraphicsItem(), None)
            p.end()
            return out

        before = _green_count(paint())
        n.attachments[0].strokes.append(circle(120, 80, 55))
        item.update()
        after = _green_count(paint())
        assert before > 500
        assert after > before * 0.8, (before, after)   # 填充 bug 时会少掉圈内整块（约 1/2 以上）
    finally:
        c.hide()
        app.tray.hide()
