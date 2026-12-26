"""OpenType MATH layout for the native answer document.

ZiaMath typesets MathML with the STIX Two Math font. We own the TeX → MathML step so that the output follows
what readers know from KaTeX / MathJax:

- ``align`` / ``equation`` / ``gather`` are shown unnumbered (a chat answer has no equation references);
  ``\\tag{…}`` is kept and set flush right with a quad of space;
- large operators (∫ ∑ ∏ …) keep their text size inline and their display size in display math. ZiaMath marks
  them stretchy, so an inline ``\\int_a^b`` grew to the height of its own limits;
- ``cases`` columns are a quad apart, like amsmath;
- a function name followed by a parenthesis (``\\sin(x)``) gets no operator space, like TeX;
- text the math font cannot draw (Chinese in ``\\text{}``, emoji) is measured with the UI font, reserved as a
  space inside the formula and painted by Qt at the laid-out baseline. The rest of the formula stays typeset.
"""
import math
import re
import xml.etree.ElementTree as ET

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import QFont, QFontMetricsF, QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

_MML = "{http://www.w3.org/1998/Math/MathML}"
LARGE_OPS = set("∫∬∭∮∯∰∱∲∳⨌∑∏∐⋃⋂⨁⨂⨀⨄⨆⋁⋀")
FENCES = set("([{|‖⟨⌊⌈")
_REL = r"(?:=|<|>|\\(?:approx|equiv|le|leq|ge|geq|ne|neq|sim|simeq|cong|propto|to|rightarrow|Rightarrow|implies|iff|mapsto|coloneqq)(?![a-zA-Z]))"


def raster(w, h, dpr):
    """Limit backing pixels without changing text metrics or clipping either end of a formula."""
    width, height = max(1, math.ceil(w * dpr)), max(1, math.ceil(h * dpr))
    if width * height > 4_000_000 or max(width, height) > 16384:
        # Allow for rounding up the final dimensions.
        dpr *= min(16383 / max(width, height), math.sqrt(3_960_000 / (width * height)))
        width, height = max(1, math.ceil(w * dpr)), max(1, math.ceil(h * dpr))
    img = QImage(width, height, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    img.setDevicePixelRatio(dpr)
    return img


# ===================================================================================== TeX
def normalize(tex: str):
    """Returns (tex, tag). Numbered environments become their unnumbered layout forms."""
    tag = None
    m = re.search(r"\\tag\*?\{([^{}]*)\}", tex)
    if m:
        tag = m.group(1)
        tex = tex[:m.start()] + tex[m.end():]
    tex = re.sub(r"\\(?:nonumber|notag)(?![a-zA-Z])|\\label\{[^{}]*\}", "", tex)
    tex = re.sub(r"\\(begin|end)\{(?:align|alignat|flalign|eqnarray)\*?\}", r"\\\1{aligned}", tex)
    tex = re.sub(r"\\(begin|end)\{gather\*?\}", r"\\\1{gathered}", tex)
    tex = re.sub(r"\\(?:begin|end)\{equation\*?\}", "", tex)
    tex = re.sub(r"\\(begin|end)\{split\}", r"\\\1{aligned}", tex)
    # A scripted function such as log₂ can lose its operator spacing when
    # converted to an msub. Keep a thin space after a numeric coefficient.
    tex = re.sub(r'(?<=\d)\s*(?=\\(?:log|ln|exp|sin|cos|tan|lim)\b|\\log_)', r'\\,', tex)
    # ∫_{-∞}^{∞}∫…：STIX 的积分号是斜的，紧挨着的两个积分的上下限会撞上后一个积分号。留一个细空。
    tex = _ADJACENT_INTS.sub(r"\1\\,", tex)
    return tex.strip(), tag


_INT = r"\\(?:i{1,3}nt|oint)(?![a-zA-Z])"
_LIMITS = r"(?:\s*[_^]\s*(?:\{(?:[^{}]|\{[^{}]*\})*\}|\\[a-zA-Z]+|[^\s{}\\]))+"
_ADJACENT_INTS = re.compile(rf"({_INT}{_LIMITS})\s*(?={_INT})")


def _top_level(tex: str):
    """Positions of relation symbols outside braces, \\left…\\right and environments."""
    out, depth, i = [], 0, 0
    while i < len(tex):
        ch = tex[i]
        if ch == "\\":
            m = re.match(r"\\(left|right|begin|end)(?![a-zA-Z])", tex[i:])
            if m:
                depth += 1 if m.group(1) in ("left", "begin") else -1
                i += len(m.group())
                continue
            if depth == 0:
                r = re.match(_REL, tex[i:])
                if r:
                    out.append((i, i + len(r.group())))
                    i += len(r.group())
                    continue
            i += 2 if i + 1 < len(tex) and not tex[i + 1].isalpha() else 1
            while i < len(tex) and tex[i].isalpha():
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0 and ch in "=<>":
            out.append((i, i + 1))
        i += 1
    return out


def break_lines(tex: str):
    """A long equation chain becomes an aligned block with one relation per line, as a typesetter would set it.
    Returns None when the formula has no top-level relation to break at (or already uses an environment)."""
    if "\\begin" in tex or "\\\\" in tex or "&" in tex:
        return None
    rels = _top_level(tex)
    # Neighbouring symbols such as "<=" or "= -" stay together.
    stops = [a for k, (a, b) in enumerate(rels) if k == 0 or a > rels[k - 1][1]]
    if len(stops) < 2 or stops[0] == 0:
        return None
    lines = [tex[:stops[0]] + "&" + tex[stops[0]:stops[1]]]
    for k in range(1, len(stops)):
        end = stops[k + 1] if k + 1 < len(stops) else len(tex)
        lines.append("&" + tex[stops[k]:end])
    return "\\begin{aligned}" + "\\\\".join(line.strip() for line in lines) + "\\end{aligned}"


# ===================================================================================== MathML
def _tag(el):
    return el.tag.replace(_MML, "")


def _text(el):
    return "".join(el.itertext())


class _Run:
    """A piece of text set by Qt inside a formula."""
    __slots__ = ("text", "key", "em", "el", "ascent", "descent")

    def __init__(self, text, key, em, el, ascent, descent):
        self.text, self.key, self.em, self.el, self.ascent, self.descent = text, key, em, el, ascent, descent


def _prepare(root, has_glyph, text_font: QFont):
    runs = []
    parents = {c: p for p in root.iter() for c in p}
    ref = QFont(text_font)
    ref.setPixelSize(100)
    fm = QFontMetricsF(ref)
    for el in list(root.iter()):
        tag = _tag(el)
        if tag == "mo":
            txt = _text(el).strip()
            if txt and all(c in LARGE_OPS for c in txt):
                el.set("stretchy", "false")
        elif tag == "mtable":
            parent = parents.get(el)
            if parent is not None:
                kids = list(parent)
                i = kids.index(el)
                if (i > 0 and _tag(kids[i - 1]) == "mo" and _text(kids[i - 1]).strip() == "{"
                        and i == len(kids) - 1):
                    el.set("columnspacing", "1em")
        elif tag == "mi" and len(_text(el)) > 1:
            parent = parents.get(el)
            if parent is not None:
                kids = list(parent)
                i = kids.index(el)
                nxt = kids[i + 1] if i + 1 < len(kids) else None
                if nxt is not None and _tag(nxt) == "mo" and _text(nxt).strip() in FENCES:
                    # Function application to a parenthesis: no operator gap (TeX: Op followed by Open).
                    el.tag = _MML + "mtext" if el.tag.startswith(_MML) else "mtext"
                    el.set("mathvariant", "normal")
        if tag in ("mi", "mn", "mo", "mtext", "ms"):
            txt = _text(el)
            if txt and any(not c.isspace() and not has_glyph(c) for c in txt):
                key = f"sddtext{len(runs)}"
                em = max(1e-3, fm.horizontalAdvance(txt) / 100)
                el.clear()
                el.tag = _MML + "mspace" if el.tag.startswith(_MML) else "mspace"
                el.set("id", key)
                runs.append(_Run(txt, key, em, el, fm.ascent() / 100, fm.descent() / 100))
    return runs


def _reserve(runs, sizes):
    """Placeholder size in px at the glyph size each run gets in the layout (scripts are smaller)."""
    for run in runs:
        px = sizes.get(run.key, 0.0)
        run.el.set("width", f"{run.em * px:.3f}px")
        run.el.set("height", f"{run.ascent * px:.3f}px")
        run.el.set("depth", f"{run.descent * px:.3f}px")
    return runs


def _locate(node, x, y, found):
    key = getattr(node, "element", None)
    key = key.get("id") if key is not None else None
    if key and key.startswith("sddtext"):
        found[key] = (x, y, node)
    for (dx, dy), child in zip(getattr(node, "nodexy", ()), getattr(node, "nodes", ())):
        _locate(child, x + dx, y + dy, found)


_FONT = None


def _math_font():
    global _FONT
    if _FONT is None:
        from ziamath import Math
        _FONT = Math.fromlatex("x", size=10).font
    return _FONT


def _mathml(tex, display):
    from ziamath.tex import tex2mml
    return tex2mml(tex, inline=not display)


def typeset(tex, px, color, display, dpr, text_font=None):
    # Import on the first formula. Opening a canvas without math needs no font parser.
    import ziafont
    from ziamath import Math

    ziafont.config.svg2 = False  # Qt SVG reads the SVG 1.1 path representation.
    tex, tag = normalize(tex)
    if not tex:
        return None
    if tag is not None:
        tex = f"{tex}\\qquad\\text{{({tag})}}"
    font = _math_font()
    text_font = QFont(text_font) if text_font is not None else QFont()
    root = ET.fromstring(_mathml(tex, display))
    runs = _prepare(root, lambda c: bool(font.glyphindex(c)), text_font)
    style = ET.Element(_MML + "mstyle", {"mathcolor": color.name(), "displaystyle": "true" if display else "false"})
    style.extend(list(root))
    for child in list(root):
        root.remove(child)
    root.append(style)
    found = {}
    if runs:
        # First pass: learn the glyph size each placeholder ends up at (subscripts, limits, \frac parts…).
        _reserve(runs, {r.key: px for r in runs})
        _locate(Math(ET.tostring(root, encoding="unicode"), size=px).node, 0.0, 0.0, found)
        _reserve(runs, {k: v[2].glyphsize for k, v in found.items()})
    formula = Math(ET.tostring(root, encoding="unicode"), size=px)
    renderer = QSvgRenderer(QByteArray(formula.svg().encode("utf-8")))
    bounds = renderer.viewBoxF()
    if not renderer.isValid() or bounds.isEmpty():
        return None
    w, h = bounds.width(), bounds.height()
    img = raster(w, h, dpr)
    with QPainter(img) as painter:
        painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        painter.setOpacity(color.alphaF())
        renderer.render(painter, QRectF(0, 0, w, h))
        if runs:
            found.clear()
            _locate(formula.node, 0.0, 0.0, found)
            painter.setPen(color)
            for run in runs:
                hit = found.get(run.key)
                if hit is None:
                    continue
                x, y, node = hit
                f = QFont(text_font)
                f.setPixelSize(max(1, round(node.glyphsize)))
                painter.setFont(f)
                painter.drawText(QPointF(x - bounds.left(), y - bounds.top()), run.text)
    return img, -bounds.top(), w, h
