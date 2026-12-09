"""OpenType MATH layout for the native answer document."""
import math

from PySide6.QtCore import QByteArray, QRectF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer


def typeset(tex, px, color, display, dpr):
    # Import on the first formula. Opening a canvas without math needs no font parser.
    import ziafont
    from ziamath import Math

    ziafont.config.svg2 = False  # Qt SVG reads the SVG 1.1 path representation.
    formula = Math.fromlatex(tex, size=px, color=color.name(), inline=not display)
    if any(ord(c) > 127 and not formula.font.glyphindex(c) for c in tex):
        return None  # Let Qt use its system fallback fonts for mixed-language annotations.
    renderer = QSvgRenderer(QByteArray(formula.svg().encode("utf-8")))
    bounds = renderer.viewBoxF()
    if not renderer.isValid() or bounds.isEmpty():
        return None
    w, h = bounds.width(), bounds.height()
    width, height = math.ceil(w * dpr), math.ceil(h * dpr)
    if width * height > 4_000_000 or max(width, height) > 16384:
        return None
    img = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    img.setDevicePixelRatio(dpr)
    with QPainter(img) as painter:
        painter.setOpacity(color.alphaF())
        renderer.render(painter, QRectF(0, 0, w, h))
    return img, -bounds.top(), w, h
