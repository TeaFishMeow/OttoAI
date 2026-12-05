"""从产品 Logo 矢量原稿生成桌面应用、README 与 Windows 安装包的图标。"""
import struct
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def main():
    assets = Path(__file__).resolve().parent.parent / "assets"
    renderer = QSvgRenderer(str(assets / "icon.svg"))
    if not renderer.isValid():
        raise ValueError("无法读取 assets/icon.svg")

    master = QImage(1024, 1024, QImage.Format_ARGB32_Premultiplied)
    master.fill(Qt.transparent)
    with QPainter(master) as painter:
        renderer.render(painter)
    sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
    header = bytearray(struct.pack("<HHH", 0, 1, len(sizes)))
    payload = bytearray()
    for size in sizes:
        image = master.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        if not image.save(buffer, "PNG"):
            raise OSError(f"无法生成 {size}px 图标")
        png = bytes(buffer.data())
        # ICO 的 256px 用 0 表示，每个目录项指向一个内嵌的透明 PNG。
        dim = size % 256
        offset = 6 + 16 * len(sizes) + len(payload)
        header.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png), offset))
        payload.extend(png)
        if size == 256:
            (assets / "icon.png").write_bytes(png)
    (assets / "icon.ico").write_bytes(header + payload)


if __name__ == "__main__":
    main()
