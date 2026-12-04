"""生成 assets/icon.ico 与 icon.png（构建时用）。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from sdd.qtutil import app_icon  # noqa: E402

app = QApplication([])
out = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")
os.makedirs(out, exist_ok=True)
pm = app_icon().pixmap(256, 256)
pm.save(os.path.join(out, "icon.png"))
ok = pm.save(os.path.join(out, "icon.ico"))
print("icon.ico", "ok" if ok else "FAILED (no ico plugin) - png only")
