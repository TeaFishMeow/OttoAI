"""子进程探针：在指定缩放比（QT_SCALE_FACTOR）下真实渲染画布与划线工具条，输出几何数据 JSON。
只用合成数据；由 tests/test_ui_v04.py::test_high_dpi_render 调用。"""
import json
import os
import sys

# 输出编码与父进程约定为 UTF-8（Windows 中文系统默认 GBK）；结果行本身是纯 ASCII JSON，带固定前缀
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
RESULT_TAG = "SDD_HIDPI_JSON "
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["SDD_NO_CLI_DETECT"] = "1"
os.environ["SDD_OCR"] = "none"

from PySide6.QtCore import QPointF, QRect  # noqa: E402
from PySide6.QtGui import QColor, QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

qapp = QApplication([])
from sdd.app import App  # noqa: E402
from sdd.qtutil import image_png  # noqa: E402

out_png, w, h = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
a = App(qapp)
a.settings.provider = "mock"
c = a.canvas
img = QImage(640, 200, QImage.Format_ARGB32)
img.fill(QColor("#fafafa"))
cap = a.store.add_capture_png(image_png(img), 640, 200)
from sdd.store import DONE  # noqa: E402
root = a.store.add_node(None, "解释一下这是什么", [cap.id], DONE, 0, 0, answer="合成回答。" * 20)
c.sync()
c.show_canvas()
c.setGeometry(0, 0, w, h)
c.update_provider_label()
c.select(root.id)
c.center_on(root.id)
c.items[root.id].hover = True
QApplication.processEvents()
pm = c.grab()
pm.save(out_png)
tb = c.toolbar.geometry()
comp = c.composer.geometry()
r = c.items[root.id].sceneBoundingRect()
node = QRect(c.view.mapFromScene(r.topLeft()), c.view.mapFromScene(r.bottomRight()))
ic = c.b_hist.icon().pixmap(c.b_hist.iconSize(), c.devicePixelRatioF())
print(RESULT_TAG + json.dumps({
    "dpr": c.devicePixelRatioF(),
    "grab_w": pm.width(), "grab_dpr": pm.devicePixelRatio(),
    "win": [c.width(), c.height()],
    "toolbar": [tb.x(), tb.y(), tb.width(), tb.height()],
    "composer": [comp.x(), comp.y(), comp.width(), comp.height()],
    "node": [node.x(), node.y(), node.width(), node.height()],
    "icon_px": [ic.width(), ic.height(), ic.devicePixelRatio()],
    "chips_visible": all(not b.isHidden() and c.composer.rect().contains(b.mapTo(c.composer, b.rect().bottomRight()))
                         for b in c.composer.preset_buttons()),
}, ensure_ascii=True), flush=True)
a.tray.hide()
