"""markdown 数学公式（0.6.4）：定界、排版成图片、嵌进文档并和文字基线对齐、纯文本近似。合成数据。"""
import os

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QTextDocument

from sdd import mathtex

ART = os.path.join(os.path.dirname(__file__), "artifacts")
SAMPLE = r"""室温记为 \(T_k\)。
\[
T_{\mathrm{mid}}=\operatorname{median}(18,21,24),\qquad
\underbrace{T_2-T_1}_{\text{change}}=3.
\]"""


def test_opentype_renderer_draws_matrix_without_fallback(qapp):
    from sdd.mathlayout import typeset
    image, baseline, w, h = typeset(r"\begin{pmatrix}a&b\\c&d\end{pmatrix}", 16, QColor("white"), True, 2)
    assert 0 < baseline < h and w > 20
    assert image.hasAlphaChannel() and image.devicePixelRatio() == 2.0


def test_extract_delimiters_and_skips_code_and_prices():
    md = r"a \(x\) b \[y\] c $$z$$ d $w$ 价格 $5 和 $10，`$k$` 和 ```" + "\n$q$\n```"
    got = [(tex, disp) for _a, _b, tex, disp in mathtex.extract(md)]
    assert got == [("x", False), ("y", True), ("z", True), ("w", False)]
    assert mathtex.extract("没有公式") == []
    assert mathtex.extract("costs $5 to $10") == []


def test_render_sample_is_nonempty_and_cached(qapp):
    img, base, w, h = mathtex.render(r"T_{\mathrm{mid}}=\operatorname{median}(18,21,24)", 13, QColor("white"),
                                     True, 2.0)
    assert not img.isNull() and img.devicePixelRatio() == 2.0
    assert 0 < base < h and w > 100
    assert mathtex.render(r"T_{\mathrm{mid}}=\operatorname{median}(18,21,24)", 13, QColor("white"), True, 2.0)[0] \
        is img                                                            # 同样的公式不重复排版
    # 认不出的命令也不会抛异常
    assert not mathtex.render(r"\foo{x}^{", 13, QColor("white"))[0].isNull()


@pytest.mark.parametrize("tex", [r"\frac{a+b}{2}", r"\sqrt[3]{x^2+y^2}", r"\sum_{i=1}^{n} i^2", r"\int_0^1 f\,dx",
                                 r"\begin{pmatrix}1&2\\3&4\end{pmatrix}", r"f(x)=\begin{cases}1&x>0\\0&x\le0\end{cases}",
                                 r"\hat{\theta}=\bar{x}\pm\sigma", r"\left(\frac{i}{n}\right)", r"\mathbb{R}^n",
                                 r"\overbrace{a+b}^{\text{和}}", r"x'"])
def test_render_constructs(qapp, tex):
    img, base, w, h = mathtex.render(tex, 13, QColor("white"), True, 1.0)
    assert w > 4 and h > 8
    ink = sum(1 for y in range(img.height()) for x in range(0, img.width(), 2) if img.pixelColor(x, y).alpha() > 60)
    assert ink > 10


def _doc(md, dpr=2.0, max_w=0):
    doc = QTextDocument()
    f = QFont()
    f.setPixelSize(13)
    doc.setDefaultFont(f)
    n = mathtex.apply_markdown(doc, md, 13, QColor("white"), dpr, max_w)
    doc.setTextWidth(420)
    return doc, n


def _images(doc):
    out = []
    blk = doc.begin()
    while blk.isValid():
        it = blk.begin()
        while not it.atEnd():
            fr = it.fragment()
            if fr.charFormat().isImageFormat():
                out.append((blk, fr.charFormat().toImageFormat()))
            it += 1
        blk = blk.next()
    return out


def test_apply_markdown_embeds_images_and_centers_display(qapp):
    doc, n = _doc(SAMPLE)
    assert n == 2
    imgs = _images(doc)
    assert [im.name() for _b, im in imgs] == ["sddmath:0", "sddmath:1"]
    for _b, im in imgs:
        res = doc.resource(QTextDocument.ImageResource, im.name())
        assert res is not None and im.width() > 0 and im.height() > 0       # setMarkdown 之后资源还在
    assert imgs[1][0].blockFormat().alignment() & Qt.AlignHCenter
    assert "T_{" not in doc.toPlainText() and "\\[" not in doc.toPlainText()


def test_inline_math_sits_on_text_baseline(qapp):
    """行内公式：图片里的公式基线 = 文字基线（误差 1.5px 以内）。"""
    doc, _ = _doc(r"温度 \(T_k\) 和 \(\hat{\theta}\) 以及 \(\frac{a}{b}\) 。", dpr=1.0)
    doc.size()
    blk = doc.begin()
    line = blk.layout().lineAt(0)
    text_base = line.y() + line.ascent()
    for _b, im in _images(doc):
        tex = {"sddmath:0": "T_k", "sddmath:1": r"\hat{\theta}", "sddmath:2": r"\frac{a}{b}"}[im.name()]
        _img, base, _w, h = mathtex.render(tex, 13, QColor("white"), False, 1.0)
        # AlignBaseline：图片底边在"基线 + 图片字体的 descent"
        from PySide6.QtGui import QFontMetricsF
        f = im.font() if im.font().pixelSize() > 0 else doc.defaultFont()
        bottom = text_base + QFontMetricsF(f).descent()
        img_top = bottom - im.height()
        assert abs((img_top + base) - text_base) <= max(1.5, (h - base) - QFontMetricsF(f).descent() + 0.5), tex


def test_wide_display_math_is_scaled_to_fit(qapp):
    doc, _ = _doc(r"\[\int_0^1 f(x)\,dx \approx \frac{1}{n}\sum_{i=1}^{n} f\left(\frac{i}{n}\right) + "
                  r"\alpha\beta\gamma\delta\epsilon\zeta\eta\theta\iota\kappa\lambda\mu\nu\xi\pi\rho\]", max_w=200)
    (_b, im), = _images(doc)
    assert im.width() <= 200.5


def test_to_plain():
    assert mathtex.to_plain(SAMPLE).splitlines()[0] == "室温记为 Tₖ。"
    plain = mathtex.to_plain(SAMPLE)
    assert "T_mid=median(18,21,24)" in plain and "T₂-T₁=3." in plain and "\\" not in plain
    assert mathtex.to_plain(r"\(\frac{a+b}{2}\) 与 \(\sqrt{x}\)") == "(a+b)/2 与 √x"
    assert mathtex.to_plain("价格 $5 和 $10") == "价格 $5 和 $10"


def test_screenshot(qapp):
    """深色底上的样张（看着改用）。"""
    doc, _ = _doc(SAMPLE + "\n\n行内 \\(\\sum_{i=1}^n i^2\\) 与 \\(\\alpha\\le\\beta\\)。", dpr=2.0)
    doc.setTextWidth(380)
    img = QImage(800, int(doc.size().height() * 2) + 20, QImage.Format_ARGB32)
    img.setDevicePixelRatio(2.0)
    img.fill(QColor("#1f2230"))
    p = QPainter(img)
    from PySide6.QtGui import QAbstractTextDocumentLayout, QPalette
    ctx = QAbstractTextDocumentLayout.PaintContext()
    ctx.palette.setColor(QPalette.Text, QColor("white"))
    doc.documentLayout().draw(p, ctx)
    p.end()
    os.makedirs(ART, exist_ok=True)
    img.save(os.path.join(ART, "v064_math.png"))
