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


def test_chinese_inline_math_and_streaming_code():
    text = r"令$x=1$，则$y=2x$。对比价格 $5 和 $10，a$b$c。"
    assert [tex for _, _, tex, _ in mathtex.extract(text)] == ["x=1", "y=2x"]
    for fence in ("```", "~~~"):
        partial = f"前面有 $t$。\n{fence}latex\n" + r"\(x\)" + "\n$hidden$"
        assert [tex for _, _, tex, _ in mathtex.extract(partial)] == ["t"]
        complete = partial + f"\n{fence}\n后面有$k$。"
        assert [tex for _, _, tex, _ in mathtex.extract(complete)] == ["t", "k"]


def test_markdown_math_fence_is_distinct_from_code(qapp):
    fence = '```math\nx^2 + y^2 = z^2\n```'
    assert mathtex.extract(fence[:-3]) == []
    assert mathtex.extract(fence.replace('math', 'latex')) == []
    assert mathtex.extract(fence) == [(0, len(fence), 'x^2 + y^2 = z^2', True)]
    text = '$a$\n\n' + fence + '\n\n$b$'
    doc, count = _doc(text)
    assert count == 3
    assert list(mathtex.formula_sources(doc).values()) == ['$a$', fence, '$b$']
    assert '```' not in doc.toPlainText()


def test_incomplete_math_preview_respects_code_and_prices():
    for formula in (r"\[\frac{1}", r"\(n=\log_", r"$$\sqrt{", r"$\frac", r"\begin{aligned}a&="):
        s = "Text $x$ " + formula
        assert mathtex.streaming_text(s, mathtex.extract(s)) == "Text $x$ …"
    for s in ("Price $12", r"Example `\[x`",
              "~~~python\n" + r"print('\[x')", r"\(x\)", r"\\[a]"):
        assert mathtex.streaming_text(s, mathtex.extract(s)) == s


def test_selection_copies_table_cells_and_exact_formula_source(qapp):
    from PySide6.QtGui import QTextCursor
    md = "🎻 小提琴\n\n|音|频率|\n|---|---|\n|A4|$f_0$|\n|A5|" + r"\(880\,Hz\)" + "|\n\n$$ x^2 $$"
    doc, count = _doc(md)
    assert count == 3
    cur = QTextCursor(doc)
    cur.select(QTextCursor.Document)
    text = mathtex.selection_text(cur)
    assert "🎻 小提琴\n音\t频率\nA4\t$f_0$\nA5\t" + r"\(880\,Hz\)" in text
    assert text.endswith("$$ x^2 $$")
    assert not any(ch in text for ch in "\ufffc\ufdd0\ufdd1")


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


def test_preview_preserves_display_alignment_and_pixel_density(qapp):
    doc = QTextDocument()
    mathtex.apply_markdown(doc, r'正文 $x$ 和 $$\frac{a}{b}$$', 13, QColor('white'), 2, preview=True)
    inline, display = _images(doc)
    assert not (inline[0].blockFormat().alignment() & Qt.AlignHCenter)
    assert display[0].blockFormat().alignment() & Qt.AlignHCenter
    for _, fmt in (inline, display):
        image = doc.resource(QTextDocument.ImageResource, fmt.name())
        assert image.devicePixelRatio() == 2
        assert fmt.width() == image.width() / 2


def test_standalone_inline_math_keeps_paragraph_alignment(qapp):
    doc, _ = _doc(r'$x^2$')
    (block, _), = _images(doc)
    assert not (block.blockFormat().alignment() & Qt.AlignHCenter)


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


def test_large_native_and_fallback_formula_rasters_are_bounded(qapp, monkeypatch):
    from sdd import mathlayout
    for w, h in ((25000.1, 20.5), (1500, 2000), (5, 30000)):
        image = mathlayout.raster(w, h, 2)
        assert not image.isNull() and max(image.width(), image.height()) <= 16384
        assert image.width() * image.height() <= 4_000_000
        assert image.deviceIndependentSize().width() >= w - 0.1
        assert image.deviceIndependentSize().height() >= h - 0.1
    monkeypatch.setattr(mathlayout, "typeset", lambda *_: None)
    img, _, w, _ = mathtex.render("z+" * 1200, 18, QColor("white"), True, 2)
    assert img.width() <= 16384 < w * 2
    assert not img.isNull()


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


# ------------------------------------------------------------------ 0.8.x 排版质量：和 KaTeX / MathJax 的习惯一致
def test_inline_large_operators_keep_text_size(qapp):
    """ZiaMath 把 ∫ ∑ 当作可伸缩符号：行内的 \\int_a^b 曾被拉到上下限那么高，把整行撑开。"""
    from sdd.mathlayout import typeset
    white = QColor("white")
    for tex in (r"\int_a^b f(x)\,dx", r"\sum_{n=1}^\infty n^{-2}"):
        inline_h = typeset(tex, 20, white, False, 1)[3]
        display_h = typeset(tex, 20, white, True, 1)[3]
        assert inline_h < 20 * 2.4, tex
        assert display_h > inline_h * 1.3, tex


def test_numbered_environments_render_unnumbered_and_tag_kept(qapp):
    from sdd.mathlayout import normalize, typeset
    white = QColor("white")
    align = r"\begin{align} a &= b \\ &= c \end{align}"
    aligned = r"\begin{aligned} a &= b \\ &= c \end{aligned}"
    assert normalize(align)[0] == aligned
    assert abs(typeset(align, 20, white, True, 1)[2] - typeset(aligned, 20, white, True, 1)[2]) < 0.5
    assert normalize(r"E=mc^2 \tag{3}") == ("E=mc^2", "3")
    assert typeset(r"E=mc^2 \tag{3}", 20, white, True, 1)[2] > typeset("E=mc^2", 20, white, True, 1)[2] + 30


def test_cases_columns_are_a_quad_apart_and_functions_hug_parentheses(qapp):
    from sdd.mathlayout import typeset
    white = QColor("white")
    tight = typeset(r"\begin{matrix}0 & x<0\end{matrix}", 20, white, True, 1)[2]
    cases = typeset(r"\begin{cases}0 & x<0\end{cases}", 20, white, True, 1)[2]
    assert cases > tight + 10                         # 1em 列距，而不是 0.3em
    # \sin(x) 与 \sin x：前者没有运算符间隙
    assert typeset(r"\sin(x)", 20, white, True, 1)[2] < typeset(r"\sin\,(x)", 20, white, True, 1)[2] - 2


def test_chinese_annotation_stays_in_opentype_layout(qapp, monkeypatch):
    """含中文的公式不再整条退回近似排版：中文由 Qt 画在 ZiaMath 留出的位置上，并且按脚标字号缩小。"""
    from sdd import mathlayout
    calls = []
    monkeypatch.setattr(mathtex, "_L", lambda *a: calls.append(a))
    mathtex._render.cache_clear()
    img, base, w, h = mathtex.render(r"\underbrace{f_1-f_2}_{\text{频率差}}", 20, QColor("white"), True, 2)
    assert not calls and not img.isNull()
    plain = mathlayout.typeset(r"\underbrace{f_1-f_2}_{\text{abc}}", 20, QColor("white"), True, 2)
    assert abs(w - plain[2]) < 25 and h > 40
    # 中文的笔画确实画上去了（脚标区域里有墨迹）
    k = img.devicePixelRatio()
    ink = sum(1 for y in range(int(h * 0.7 * k), img.height()) for x in range(img.width())
              if img.pixelColor(x, y).alpha() > 80)
    assert ink > 30


def test_long_equation_chain_breaks_at_relations_instead_of_shrinking(qapp):
    from sdd.mathlayout import break_lines
    tex = (r"\mathcal{F}\{f*g\}(\omega)=\int_{-\infty}^{\infty}\left(\int f(\tau)g(t-\tau)\,d\tau\right)"
           r"e^{-i\omega t}dt=\int f(\tau)e^{-i\omega\tau}d\tau\int g(u)e^{-i\omega u}du=F(\omega)G(\omega)")
    broken = break_lines(tex)
    assert broken.startswith(r"\begin{aligned}") and broken.count(r"\\") == 2 and broken.count("&=") == 3
    assert break_lines(r"a<=b") is None and break_lines("x=1") is None
    assert break_lines(r"\begin{cases}a\end{cases}") is None
    doc, _ = _doc("$$" + tex + "$$", max_w=420)
    (_b, im), = _images(doc)
    natural = mathtex.render(tex, 13 * mathtex.DISPLAY_SCALE, QColor("white"), True, 2.0)
    assert im.width() <= 420.5
    # 换成三行后几乎不需要缩小：高度明显大于整条缩成一行的高度
    assert im.height() > natural[3] * 420 / natural[2] * 2


def test_inline_math_in_table_cell_shares_the_text_baseline(qapp):
    doc, _ = _doc("|a|b|\n|---|---|\n|$\\mu$|线密度|")
    doc.size()
    baselines = []
    blk = doc.begin()
    while blk.isValid():
        if blk.text() in ("\ufffc", "线密度"):
            line = blk.layout().lineAt(0)
            baselines.append(doc.documentLayout().blockBoundingRect(blk).top() + line.y() + line.ascent())
        blk = blk.next()
    assert len(baselines) == 2 and abs(baselines[0] - baselines[1]) <= 1.0
