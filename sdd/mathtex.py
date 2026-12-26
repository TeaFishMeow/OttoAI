"""Markdown 数学公式。ZiaMath 使用 STIX Two Math 排版，Qt 负责文档基线、缓存与绘制。

含系统字体字符的混排及未完成的输入可使用原生绘制：
- 定界：\\( … \\)、\\[ … \\]、$$ … $$、$ … $（$ 两侧不能是空格，后面不能紧跟数字，避免把价格当公式）；
  代码块和行内代码里的不处理；
- 上下标、\\frac / \\dfrac / \\tfrac / \\binom、\\sqrt[n]{}、\\underbrace / \\overbrace（带 _ / ^ 标注）、
  \\overline / \\underline、\\hat \\bar \\vec \\tilde \\dot \\ddot、\\left … \\right、
  \\text / \\mathrm / \\mathbf / \\mathit / \\mathbb / \\mathcal / \\operatorname、\\sum \\int \\prod \\lim 等大算子、
  希腊字母和常用关系 / 运算符号、\\quad \\qquad \\, \\; \\! 等间距、
  matrix / pmatrix / bmatrix / vmatrix / cases / aligned / align* / gathered / array 环境；
- 认不出的命令照原样（灰色）画出来，不吞字。

API：
    extract(md) -> [(start, end, tex, display)]
    render(tex, px, color, display=False, dpr=1.0) -> (QImage, baseline_from_top_px)   # 逻辑像素
    apply_markdown(doc, md, px, color, dpr=1.0)      # 代替 doc.setMarkdown(md)
    to_plain(md) -> str                               # 卡片摘要 / 预览里用的纯文本近似
"""
from __future__ import annotations

import re
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, Qt, QUrl
from PySide6.QtGui import (QBrush, QColor, QFont, QFontDatabase, QFontMetricsF, QImage, QPainter, QPainterPath, QPen,
                           QTextCharFormat, QTextCursor, QTextDocument, QTextFrameFormat, QTextImageFormat,
                           QTextLength, QTextTable)

# ===================================================================================== 定界
_CODE = re.compile(
    # 流式代码块在闭合前一直延伸到当前回答的结尾。
    r"^ {0,3}(?P<fence>`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}(?P=fence)[`~]*[ \t]*\r?$|\Z)"
    r"|(?<!`)(?P<ticks>`+)(?!`).+?(?<!`)(?P=ticks)(?!`)", re.M | re.S)
_MATH = re.compile(
    r"(?<!\\)\\\[(?P<d1>.+?)\\\]"                              # \[ … \]
    r"|(?<!\\)\$\$(?P<d2>.+?)\$\$"                             # $$ … $$
    r"|(?P<d3>(?<!\\)\\begin\{(?P<env>equation\*?|align\*?|aligned|gather\*?|gathered|[pbBvV]?matrix|cases)\}"
    r".*?\\end\{(?P=env)\})"
    r"|(?<!\\)\\\((?P<i1>.+?)\\\)"                             # \( … \)
    r"|(?<![\\$a-zA-Z0-9_])\$(?P<i2>[^\s$](?:[^$\n]*?[^\s$\\])?)\$(?![a-zA-Z0-9_])",  # 中文可紧挨 $ … $
    re.S)


def extract(md: str):
    """[(start, end, tex, display)]：md 里的公式片段（代码块 / 行内代码里的不算）。"""
    if not md or not any(token in md for token in ('\\', '$', '```', '~~~')):
        return []
    # 每段正文单独匹配，代码里的定界符不会吞掉后面真正的公式。
    start = 0
    spans, out = [], []
    for code in _CODE.finditer(md):
        spans.append((start, code.start()))
        start = code.end()
        # GitHub Markdown 的 math 围栏明确要求排版。普通代码块、latex
        # 示例和流式输出中尚未闭合的围栏仍按代码显示。
        fence = code.group('fence')
        if fence:
            lines = code.group().splitlines()
            if (len(lines) >= 3 and lines[0].lstrip()[len(fence):].strip() == 'math'
                    and lines[-1].strip().startswith(fence) and not lines[-1].strip().strip(fence[0])):
                tex = '\n'.join(lines[1:-1]).strip()
                if tex:
                    out.append((code.start(), code.end(), tex, True))
    spans.append((start, len(md)))
    for a, b in spans:
        for m in _MATH.finditer(md, a, b):
            display = m.group("d1") or m.group("d2") or m.group("d3")
            tex = (display or m.group("i1") or m.group("i2")).strip()
            if m.group("env") in ("equation", "equation*"):
                tex = tex[tex.index("}") + 1:tex.rindex("\\end")].strip()
            if tex:
                out.append((m.start(), m.end(), tex, bool(display)))
    return sorted(out)


_OPEN_FORMULA = re.compile(
    r"(?<!\\)(?:\\\[|\\\(|\$\$|\\begin\{(?:equation\*?|align\*?|aligned|gather\*?|gathered|[pbBvV]?matrix|cases)\})"
    r"|(?<![\\$a-zA-Z0-9_])\$(?=[^\s$])(?=[^$\n]*[\\^_])")


def streaming_text(md: str, spans: list) -> str:
    """只暂缓最后一段尚未闭合的公式。存档、已完成的回答和代码里的例子保留原文。"""
    last = spans[-1][1] if spans else 0
    paragraph = md.rfind("\n\n", last)
    if paragraph >= 0:
        last = paragraph + 2
    match = _OPEN_FORMULA.search(md, last)
    if match is None:
        return md
    for code in _CODE.finditer(md):
        if code.start() > match.start():
            break
        if code.end() > match.start():
            match = _OPEN_FORMULA.search(md, code.end())
            if match is None:
                return md
    return md[:match.start()] + "…"


# ===================================================================================== 字体
_SERIF = None


def _serif_family() -> str:
    global _SERIF
    if _SERIF is None:
        have = set(QFontDatabase.families())
        _SERIF = next((f for f in ("STIX Two Math", "Latin Modern Math", "Cambria Math", "STIX Two Text", "Cambria",
                                   "FreeSerif", "DejaVu Serif", "Times New Roman", "Noto Serif", "Liberation Serif")
                       if f in have), "serif")
    return _SERIF


def _font(px: float, style: str = "it", text=False) -> QFont:
    f = QFont() if text else QFont(_serif_family())
    if not text:
        f.setStyleHint(QFont.Serif)
    f.setPixelSize(max(6, int(round(px))))
    f.setItalic(style in ("it", "bfit"))
    f.setBold(style in ("bf", "bfit"))
    return f


# ===================================================================================== 符号表
GREEK = {n: c for n, c in zip(
    "alpha beta gamma delta epsilon varepsilon zeta eta theta vartheta iota kappa lambda mu nu xi pi varpi rho "
    "varrho sigma varsigma tau upsilon phi varphi chi psi omega".split(),
    "αβγδϵεζηθϑικλμνξπϖρϱσςτυϕφχψω")}
GREEK.update({n: c for n, c in zip("Gamma Delta Theta Lambda Xi Pi Sigma Upsilon Phi Psi Omega".split(),
                                    "ΓΔΘΛΞΠΣΥΦΨΩ")})
# 关系 / 二元运算 / 其他：(字符, 类别)
SYMBOLS = {
    "le": ("≤", "rel"), "leq": ("≤", "rel"), "ge": ("≥", "rel"), "geq": ("≥", "rel"), "neq": ("≠", "rel"),
    "ne": ("≠", "rel"), "approx": ("≈", "rel"), "sim": ("∼", "rel"), "simeq": ("≃", "rel"), "equiv": ("≡", "rel"),
    "cong": ("≅", "rel"), "propto": ("∝", "rel"), "ll": ("≪", "rel"), "gg": ("≫", "rel"), "in": ("∈", "rel"),
    "notin": ("∉", "rel"), "ni": ("∋", "rel"), "subset": ("⊂", "rel"), "supset": ("⊃", "rel"),
    "subseteq": ("⊆", "rel"), "supseteq": ("⊇", "rel"), "to": ("→", "rel"), "rightarrow": ("→", "rel"),
    "leftarrow": ("←", "rel"), "gets": ("←", "rel"), "Rightarrow": ("⇒", "rel"), "Leftarrow": ("⇐", "rel"),
    "Leftrightarrow": ("⇔", "rel"), "leftrightarrow": ("↔", "rel"), "iff": ("⟺", "rel"), "implies": ("⟹", "rel"),
    "mapsto": ("↦", "rel"), "longrightarrow": ("⟶", "rel"), "perp": ("⊥", "rel"), "parallel": ("∥", "rel"),
    "mid": ("∣", "rel"), "coloneqq": ("≔", "rel"), "doteq": ("≐", "rel"), "prec": ("≺", "rel"), "succ": ("≻", "rel"),
    "uparrow": ("↑", "rel"), "downarrow": ("↓", "rel"),
    "pm": ("±", "bin"), "mp": ("∓", "bin"), "times": ("×", "bin"), "div": ("÷", "bin"), "cdot": ("⋅", "bin"),
    "ast": ("∗", "bin"), "star": ("⋆", "bin"), "circ": ("∘", "bin"), "bullet": ("∙", "bin"), "oplus": ("⊕", "bin"),
    "otimes": ("⊗", "bin"), "cup": ("∪", "bin"), "cap": ("∩", "bin"), "setminus": ("∖", "bin"), "wedge": ("∧", "bin"),
    "land": ("∧", "bin"), "vee": ("∨", "bin"), "lor": ("∨", "bin"), "odot": ("⊙", "bin"),
    "infty": ("∞", "ord"), "partial": ("∂", "ord"), "nabla": ("∇", "ord"), "forall": ("∀", "ord"),
    "exists": ("∃", "ord"), "nexists": ("∄", "ord"), "emptyset": ("∅", "ord"), "varnothing": ("∅", "ord"),
    "neg": ("¬", "ord"), "lnot": ("¬", "ord"), "angle": ("∠", "ord"), "triangle": ("△", "ord"), "ell": ("ℓ", "ord"),
    "hbar": ("ℏ", "ord"), "Re": ("ℜ", "ord"), "Im": ("ℑ", "ord"), "aleph": ("ℵ", "ord"), "prime": ("′", "ord"),
    "degree": ("°", "ord"), "ldots": ("…", "ord"), "dots": ("…", "ord"), "cdots": ("⋯", "ord"), "vdots": ("⋮", "ord"),
    "ddots": ("⋱", "ord"), "top": ("⊤", "ord"), "bot": ("⊥", "ord"), "checkmark": ("✓", "ord"), "dagger": ("†", "ord"),
    "lbrace": ("{", "open"), "rbrace": ("}", "close"), "{": ("{", "open"), "}": ("}", "close"),
    "langle": ("⟨", "open"), "rangle": ("⟩", "close"), "lfloor": ("⌊", "open"), "rfloor": ("⌋", "close"),
    "lceil": ("⌈", "open"), "rceil": ("⌉", "close"), "vert": ("|", "ord"), "Vert": ("‖", "ord"), "|": ("‖", "ord"),
    "colon": (":", "punct"), "%": ("%", "ord"), "$": ("$", "ord"), "#": ("#", "ord"), "&": ("&", "ord"),
    "_": ("_", "ord"), "backslash": ("\\", "ord"),
}
BIG_OPS = {"sum": "∑", "prod": "∏", "coprod": "∐", "int": "∫", "iint": "∬", "iiint": "∭", "oint": "∮",
           "bigcup": "⋃", "bigcap": "⋂", "bigoplus": "⨁", "bigotimes": "⨂", "bigvee": "⋁", "bigwedge": "⋀"}
LIMIT_OPS = {"sum", "prod", "coprod", "bigcup", "bigcap", "bigoplus", "bigotimes", "bigvee", "bigwedge"}
NAMED_OPS = {"lim": True, "max": True, "min": True, "sup": True, "inf": True, "limsup": True, "liminf": True,
             "argmax": True, "argmin": True, "det": True, "Pr": True, "gcd": True,
             "sin": False, "cos": False, "tan": False, "cot": False, "sec": False, "csc": False, "arcsin": False,
             "arccos": False, "arctan": False, "sinh": False, "cosh": False, "tanh": False, "log": False, "ln": False,
             "lg": False, "exp": False, "deg": False, "dim": False, "ker": False, "hom": False, "arg": False,
             "mod": False, "bmod": False}
SPACES = {",": 3, ":": 4, ">": 4, ";": 5, "!": -3, " ": 6, "quad": 18, "qquad": 36, "enspace": 9, "thinspace": 3,
          "medspace": 4, "thickspace": 5, "negthinspace": -3}
ACCENTS = {"hat": "^", "widehat": "^", "bar": "‾", "overline": "‾", "vec": "→", "overrightarrow": "→", "tilde": "~",
           "widetilde": "~", "dot": "˙", "ddot": "¨", "check": "ˇ", "breve": "˘", "acute": "´", "grave": "`"}
STYLES = {"mathrm": "rm", "rm": "rm", "mathbf": "bf", "bf": "bf", "boldsymbol": "bfit", "bm": "bfit",
          "mathit": "it", "mathsf": "rm", "mathtt": "rm", "mathbb": "bb", "mathcal": "cal", "mathscr": "cal",
          "mathfrak": "rm", "operatorname": "op"}
TEXTS = {"text", "textrm", "textbf", "textit", "mbox", "textnormal", "texttt", "textsf"}
BB = {c: b for c, b in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789",
                           "𝔸𝔹ℂ𝔻𝔼𝔽𝔾ℍ𝕀𝕁𝕂𝕃𝕄ℕ𝕆ℙℚℝ𝕊𝕋𝕌𝕍𝕎𝕏𝕐ℤ𝟘𝟙𝟚𝟛𝟜𝟝𝟞𝟟𝟠𝟡")}
CAL = {c: b for c, b in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "𝒜ℬ𝒞𝒟ℰℱ𝒢ℋℐ𝒥𝒦ℒℳ𝒩𝒪𝒫𝒬ℛ𝒮𝒯𝒰𝒱𝒲𝒳𝒴𝒵")}
DELIMS = {"(": "(", ")": ")", "[": "[", "]": "]", "\\{": "{", "\\}": "}", "|": "|", "\\|": "‖", ".": "",
          "\\langle": "⟨", "\\rangle": "⟩", "\\lfloor": "⌊", "\\rfloor": "⌋", "\\lceil": "⌈", "\\rceil": "⌉",
          "\\lbrace": "{", "\\rbrace": "}", "\\vert": "|", "\\Vert": "‖", "/": "/"}


# ===================================================================================== 词法
_TOK = re.compile(r"\\[a-zA-Z]+\*?|\\.|\s+|.", re.S)


def _tokens(tex: str):
    return [t for t in _TOK.findall(tex) if not (t.isspace() and t != "\\ ")]


class _P:
    """递归下降：tokens → 原子列表。原子是 tuple：(kind, ...)。"""

    def __init__(self, tex):
        self.t = _tokens(tex)
        self.i = 0
        self.raw = tex

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else None

    def next(self):
        tok = self.peek()
        self.i += 1
        return tok

    def group_tokens(self):
        """下一个参数的原始文本（{…} 或单个记号），给 \\text 用。"""
        tok = self.next()
        if tok != "{":
            return tok or ""
        depth, out = 1, []
        while self.peek() is not None:
            tok = self.next()
            if tok == "{":
                depth += 1
            elif tok == "}":
                depth -= 1
                if depth == 0:
                    break
            out.append(tok)
        return "".join(out)

    def arg(self):
        tok = self.peek()
        if tok == "{":
            self.next()
            return self.parse_list(stop="}")
        if tok is None:
            return []
        return self.parse_list(single=True)

    def opt(self):
        if self.peek() != "[":
            return None
        self.next()
        return self.parse_list(stop="]")

    def parse_list(self, stop=None, single=False, env=None):
        items = []
        while True:
            tok = self.peek()
            if tok is None:
                break
            if stop is not None and tok == stop:
                self.next()
                break
            if tok == "}" and stop != "}":
                if single:
                    break
                self.next()
                continue
            if env and tok == "\\end":
                break
            if tok in ("\\right",) and stop == "\\right":
                break
            if tok in ("^", "_"):
                self.next()
                base = items.pop() if items else ("ord", "")
                if base[0] != "scripts":
                    base = ("scripts", base, None, None)
                sub, sup = base[2], base[3]
                a = self.arg()
                if tok == "^":
                    sup = a
                else:
                    sub = a
                items.append(("scripts", base[1], sub, sup))
                if single:
                    break
                continue
            if tok == "'":
                self.next()
                base = items.pop() if items else ("ord", "")
                if base[0] != "scripts":
                    base = ("scripts", base, None, None)
                sup = (base[3] or []) + [("ord", "′")]
                items.append(("scripts", base[1], base[2], sup))
                continue
            atom = self.atom()
            if atom is not None:
                items.append(atom)
            if single and items:
                break
        return items

    def atom(self):
        tok = self.next()
        if tok == "{":
            return ("group", self.parse_list(stop="}"))
        if tok in ("&",):
            return ("align",)
        if tok == "\\\\" or tok == "\\cr":
            return ("newline",)
        if tok == "~":
            return ("space", 6)
        if not tok.startswith("\\"):
            if tok.isdigit() or tok == ".":
                return ("num", tok)
            if tok in "+-*":
                return ("bin", {"-": "−", "*": "∗"}.get(tok, tok))
            if tok in "=<>":
                return ("rel", tok)
            if tok in ",;":
                return ("punct", tok)
            if tok in "([":
                return ("open", tok)
            if tok in ")]":
                return ("close", tok)
            if tok.isalpha() and tok.isascii():
                return ("var", tok)
            return ("ord", tok)
        name = tok[1:]
        if name in SPACES:
            return ("space", SPACES[name])
        if name in GREEK:
            return ("var" if name[0].islower() else "ord", GREEK[name])
        if name in SYMBOLS:
            c, k = SYMBOLS[name]
            return (k, c)
        if name in BIG_OPS:
            return ("bigop", BIG_OPS[name], name in LIMIT_OPS)
        if name in NAMED_OPS:
            return ("opname", name, NAMED_OPS[name])
        if name in ("frac", "dfrac", "tfrac", "cfrac"):
            return ("frac", self.arg(), self.arg(), name)
        if name == "binom":
            return ("binom", self.arg(), self.arg())
        if name == "sqrt":
            idx = self.opt()
            return ("sqrt", self.arg(), idx)
        if name in ("underbrace", "overbrace"):
            return ("brace", self.arg(), name == "overbrace")
        if name == "underline":
            return ("underline", self.arg())
        if name in ACCENTS:
            return ("accent", self.arg(), ACCENTS[name], name.startswith(("wide", "over")) or name == "overline")
        if name in STYLES:
            st = STYLES[name]
            if st == "op":
                txt = self.group_tokens().replace("\\", "").replace("*", "")
                return ("opname", txt, False)
            return ("style", st, self.arg())
        if name in TEXTS:
            return ("text", self.group_tokens().replace("\\ ", " ").replace("~", " "),
                    "bf" if name == "textbf" else ("it" if name == "textit" else "rm"))
        if name == "left":
            d = self.next() or "."
            body = self.parse_list(stop="\\right")
            r = self.next() or "."
            return ("leftright", DELIMS.get(d, d), body, DELIMS.get(r, r))
        if name in ("big", "Big", "bigg", "Bigg", "bigl", "bigr", "Bigl", "Bigr", "biggl", "biggr"):
            d = self.next() or ""
            scale = {"big": 1.2, "Big": 1.6, "bigg": 2.0, "Bigg": 2.4}[name.rstrip("lr")]
            return ("bigdelim", DELIMS.get(d, d), scale)
        if name == "begin":
            env = self.group_tokens().strip()
            if env == "array":
                self.group_tokens()                          # 列格式：忽略
            rows, row, cell = [], [], []
            while self.peek() is not None:
                if self.peek() == "\\end":
                    self.next()
                    self.group_tokens()
                    break
                a = self.peek()
                if a == "&":
                    self.next()
                    row.append(cell)
                    cell = []
                elif a in ("\\\\", "\\cr"):
                    self.next()
                    self.opt()
                    row.append(cell)
                    rows.append(row)
                    row, cell = [], []
                else:
                    piece = self._one_in_env()
                    cell.extend(piece)
            if cell or row:
                row.append(cell)
                rows.append(row)
            return ("matrix", env, rows)
        if name in ("displaystyle", "textstyle", "limits", "nolimits", "nonumber", "notag", "tag", "label",
                    "scriptstyle", "middle"):
            if name in ("tag", "label"):
                self.group_tokens()
            return None
        if name == "not":
            nxt = self.atom()
            if nxt and nxt[0] in ("rel", "ord", "var") and nxt[1] == "=":
                return ("rel", "≠")
            return ("rel", (nxt[1] if nxt and isinstance(nxt[1], str) else "") + "\u0338")
        if name in ("mathop",):
            return ("group", self.arg())
        if name in ("phantom", "hphantom", "vphantom"):
            return ("phantom", self.arg())
        if name == "color" or name == "textcolor":
            self.group_tokens()
            return ("group", self.arg()) if name == "textcolor" else None
        if name == "boxed":
            return ("boxed", self.arg())
        if name in ("stackrel", "overset"):
            top = self.arg()
            return ("overset", top, self.arg())
        if name == "underset":
            bot = self.arg()
            return ("underset", bot, self.arg())
        return ("unknown", tok)

    def _one_in_env(self):
        """矩阵单元里的一段：直到 & / \\\\ / \\end。"""
        out = []
        while True:
            tok = self.peek()
            if tok is None or tok in ("&", "\\\\", "\\cr", "\\end"):
                return out
            if tok in ("^", "_", "'"):
                # 交给 parse_list 的上下标逻辑：把已有的最后一个原子带过去
                sub = _P.__new__(_P)
                sub.t, sub.i = self.t, self.i
                lst = sub.parse_list(single=True)
                self.i = sub.i
                if out:
                    base = out.pop()
                    s = lst[0] if lst else None
                    if s and s[0] == "scripts":
                        if base[0] == "scripts":
                            base = ("scripts", base[1], s[2] or base[2], s[3] or base[3])
                        else:
                            base = ("scripts", base, s[2], s[3])
                    out.append(base)
                continue
            a = self.atom()
            if a is not None:
                out.append(a)


# ===================================================================================== 盒子
class Box:
    """w：宽；a：基线以上；d：基线以下。draw(p, x, y_baseline)。"""
    kind = "ord"

    def __init__(self, w=0.0, a=0.0, d=0.0):
        self.w, self.a, self.d = w, a, d

    def draw(self, p, x, y):
        pass


class Glyph(Box):
    def __init__(self, text, font, color, kind="ord"):
        fm = QFontMetricsF(font)
        br = fm.tightBoundingRect(text) if text.strip() else QRectF()
        adv = fm.horizontalAdvance(text)
        # 斜体字母的右侧悬出：取墨迹右缘，避免和后面的字相撞
        over = max(0.0, br.right() - adv) if font.italic() and text.strip() else 0.0
        w = adv + over * 0.35
        super().__init__(w, max(fm.ascent() * 0.72, -br.top() if br.height() else 0), max(0.0, br.bottom()))
        self.text, self.font, self.color, self.kind = text, font, color, kind
        self.italic_corr = over * 0.65

    def draw(self, p, x, y):
        p.setFont(self.font)
        p.setPen(self.color)
        p.drawText(QPointF(x, y), self.text)


class HBox(Box):
    def __init__(self, items, kind="ord"):
        self.items = items
        super().__init__(sum(i.w for i in items), max([i.a for i in items] or [0]), max([i.d for i in items] or [0]))
        self.kind = kind

    def draw(self, p, x, y):
        for i in self.items:
            i.draw(p, x, y)
            x += i.w


class Space(Box):
    kind = "space"


class Shift(Box):
    """把子盒竖直挪动（dy>0 往下）。"""

    def __init__(self, box, dy, dx=0.0):
        super().__init__(box.w + dx, max(0.0, box.a - dy), max(0.0, box.d + dy))
        self.box, self.dy, self.dx = box, dy, dx
        self.kind = box.kind

    def draw(self, p, x, y):
        self.box.draw(p, x + self.dx, y + self.dy)


class VStack(Box):
    """竖直叠放的若干行，各自水平居中；baseline 是第 base 行的基线。"""

    def __init__(self, rows, base, gap, kind="ord", min_w=0.0):
        self.rows, self.gap = rows, gap
        w = max([r.w for r in rows] + [min_w])
        ys, y = [], 0.0
        for i, r in enumerate(rows):
            y += r.a if i == 0 else rows[i - 1].d + gap[i - 1] + r.a
            ys.append(y)
        off = ys[base]
        self.ys = [v - off for v in ys]
        super().__init__(w, rows[0].a - self.ys[0], self.ys[-1] + rows[-1].d)
        self.kind = kind

    def draw(self, p, x, y):
        for r, dy in zip(self.rows, self.ys):
            r.draw(p, x + (self.w - r.w) / 2, y + dy)


class Rule(Box):
    def __init__(self, w, thick, color, raise_by):
        super().__init__(w, raise_by + thick / 2, max(0.0, -raise_by + thick / 2))
        self.t, self.color, self.r = thick, color, raise_by

    def draw(self, p, x, y):
        p.fillRect(QRectF(x, y - self.r - self.t / 2, self.w, self.t), self.color)


class Paint(Box):
    """任意自绘：fn(p, x, y, box)。"""

    def __init__(self, w, a, d, fn, kind="ord"):
        super().__init__(w, a, d)
        self.fn, self.kind = fn, kind

    def draw(self, p, x, y):
        self.fn(p, x, y, self)


# ===================================================================================== 排版
_SP = {  # TeX 原子间距（单位 1/18 em），只在非脚本样式里生效
    ("ord", "op"): 3, ("ord", "bin"): 4, ("ord", "rel"): 5, ("ord", "inner"): 3,
    ("op", "ord"): 3, ("op", "op"): 3, ("op", "rel"): 5, ("op", "inner"): 3,
    ("bin", "ord"): 4, ("bin", "op"): 4, ("bin", "open"): 4, ("bin", "inner"): 4,
    ("rel", "ord"): 5, ("rel", "op"): 5, ("rel", "open"): 5, ("rel", "inner"): 5,
    ("close", "op"): 3, ("close", "bin"): 4, ("close", "rel"): 5, ("close", "inner"): 3,
    ("punct", "ord"): 3, ("punct", "op"): 3, ("punct", "rel"): 3, ("punct", "open"): 3, ("punct", "close"): 3,
    ("punct", "punct"): 3, ("punct", "inner"): 3,
    ("inner", "ord"): 3, ("inner", "op"): 3, ("inner", "bin"): 4, ("inner", "rel"): 5, ("inner", "open"): 3,
    ("inner", "punct"): 3, ("inner", "inner"): 3,
}


class _L:
    def __init__(self, px, color, display):
        self.base_px = px
        self.color = QColor(color)
        self.muted = QColor(color)
        self.muted.setAlpha(150)
        self.display = display

    # ---- 工具
    def axis(self, px):
        return QFontMetricsF(_font(px, "rm")).xHeight() * 0.5 + px * 0.02

    def rule_t(self, px):
        return max(0.8, px * 0.055)

    def glyph(self, text, px, style="it", kind="ord", color=None, text_font=False):
        return Glyph(text, _font(px, style, text_font), color or self.color, kind)

    # ---- 列表
    def hlist(self, atoms, px, style=None, level=0):
        boxes = []
        for at in atoms:
            b = self.atom(at, px, style, level)
            if b is not None:
                boxes.append(b)
        # 二元运算符在开头 / 关系或开括号后面时当普通符号
        out, prev = [], None
        for b in boxes:
            k = b.kind
            if k == "bin" and (prev in (None, "bin", "op", "rel", "open", "punct")):
                k = b.kind = "ord"
            if k == "space":
                out.append(b)
                continue
            if prev is not None and prev != "space" and level == 0:
                sp = _SP.get((prev if prev != "num" else "ord", k if k != "num" else "ord"), 0)
                if sp:
                    out.append(Space(px * sp / 18))
            out.append(b)
            prev = k
        if out and out[-1].kind == "bin":
            out[-1].kind = "ord"
        return HBox(out)

    def atom(self, at, px, style, level):
        k = at[0]
        sty = style or "it"
        if k == "var":
            if style in ("bb", "cal"):
                table = BB if style == "bb" else CAL
                return self.glyph(table.get(at[1], at[1]), px, "rm")
            return self.glyph(at[1], px, {"rm": "rm", "bf": "bf", "bfit": "bfit"}.get(style, "it"))
        if k in ("num", "ord"):
            if style == "bb" and at[1] in BB:
                return self.glyph(BB[at[1]], px, "rm")
            return self.glyph(at[1], px, "bf" if style in ("bf", "bfit") else "rm", "ord")
        if k in ("bin", "rel", "punct", "open", "close"):
            return self.glyph(at[1], px, "rm", k)
        if k == "space":
            return Space(px * at[1] / 18)
        if k == "group":
            b = self.hlist(at[1], px, style, level)
            b.kind = "ord"
            return b
        if k == "style":
            return self.hlist(at[2], px, at[1], level)
        if k == "text":
            b = self.glyph(at[1], px * 0.92, at[2] if at[2] != "rm" else "rm", "ord", text_font=True)
            return b
        if k == "opname":
            b = self.glyph(at[1], px, "rm", "op")
            b.limits = at[2] and level == 0 and self.display
            return b
        if k == "bigop":
            big = px * (1.55 if self.display and level == 0 else 1.15)
            b = self.glyph(at[1], big, "rm", "op")
            ax = self.axis(px)
            mid = (b.a - b.d) / 2
            s = Shift(b, mid - ax)                 # 竖直居中在数学轴上
            s.kind = "op"
            s.limits = at[2] and self.display and level == 0
            return s
        if k == "scripts":
            return self.scripts(at, px, style, level)
        if k in ("frac", "binom"):
            return self.frac(at, px, style, level)
        if k == "sqrt":
            return self.sqrt(at, px, style, level)
        if k == "brace":
            return self.brace(self.hlist(at[1], px, style, level), px, over=at[2])
        if k == "underline":
            body = self.hlist(at[1], px, style, level)
            t = self.rule_t(px)
            return VStack([body, Rule(body.w, t, self.color, 0)], 0, [px * 0.12])
        if k == "accent":
            return self.accent(self.hlist(at[1], px, style, level), at[2], at[3], px)
        if k == "leftright":
            return self.leftright(at, px, style, level)
        if k == "bigdelim":
            return self.delim(at[1], px * at[2] * 0.9, px * at[2] * 0.3, px, "ord")
        if k == "matrix":
            return self.matrix(at, px, style, level)
        if k == "phantom":
            b = self.hlist(at[1], px, style, level)
            return Box(b.w, b.a, b.d)
        if k == "boxed":
            b = self.hlist(at[1], px, style, level)
            pad = px * 0.25

            def fn(p, x, y, me, b=b):
                b.draw(p, x + pad, y)
                p.setPen(QPen(self.color, self.rule_t(px)))
                p.setBrush(Qt.NoBrush)
                p.drawRect(QRectF(x + 1, y - me.a + 1, me.w - 2, me.a + me.d - 2))
            return Paint(b.w + 2 * pad, b.a + pad, b.d + pad, fn)
        if k in ("overset", "underset"):
            small = self.hlist(at[1], px * 0.7, style, level + 1)
            body = self.hlist(at[2], px, style, level)
            if k == "overset":
                v = VStack([small, body], 1, [px * 0.08])
            else:
                v = VStack([body, small], 0, [px * 0.08])
            v.kind = "rel" if any(a[0] == "rel" for a in at[2]) else "ord"
            return v
        if k == "align":
            return None
        if k == "newline":
            return None
        if k == "unknown":
            return self.glyph(at[1], px * 0.9, "rm", "ord", color=self.muted, text_font=True)
        return None

    def scripts(self, at, px, style, level):
        base = self.atom(at[1], px, style, level) if at[1] is not None else Box()
        if base is None:
            base = Box()
        sp = px * 0.72 if level == 0 else px * 0.86
        sp = max(sp, self.base_px * 0.5)
        sub = self.hlist(at[2], sp, style, level + 1) if at[2] is not None else None
        sup = self.hlist(at[3], sp, style, level + 1) if at[3] is not None else None
        if getattr(base, "limits", False):                     # 大算子 / lim 在行间公式里：上下限
            rows, gaps, bi = [], [], 0
            if sup is not None:
                rows.append(sup)
                gaps.append(px * 0.1)
                bi = 1
            rows.append(base)
            if sub is not None:
                gaps.append(px * 0.1)
                rows.append(sub)
            v = VStack(rows, bi, gaps)
            v.kind = "op"
            return v
        if getattr(base, "brace_label", None) is not None:      # \underbrace{…}_{…}
            lab = sub if base.brace_label == "under" else sup
            if lab is not None:
                if base.brace_label == "under":
                    v = VStack([base, lab], 0, [px * 0.08])
                else:
                    v = VStack([lab, base], 1, [px * 0.08])
                return v
        x_h = QFontMetricsF(_font(px, "rm")).xHeight()
        items = [base]
        corr = getattr(base, "italic_corr", 0.0)
        shift_up = max(x_h * 0.95, base.a - sp * 0.38) if sup is not None else 0
        shift_dn = max(px * 0.15, base.d + sp * 0.12) if sub is not None else 0
        if sup is not None and sub is not None:
            gap = (shift_up - sup.d) - (sub.a - shift_dn)
            if gap < px * 0.12:
                shift_dn += px * 0.12 - gap
        scr = []
        if sup is not None:
            scr.append(Shift(sup, -shift_up, corr))
        if sub is not None:
            scr.append(Shift(sub, shift_dn))
        w = max(s.w for s in scr) + px * 0.03

        def fn(p, x, y, me, scr=scr):
            for s in scr:
                s.draw(p, x, y)
        items.append(Paint(w, max(s.a for s in scr), max(s.d for s in scr), fn))
        h = HBox(items)
        h.kind = base.kind if base.kind in ("op", "close", "open", "rel", "bin") else "ord"
        if h.kind == "bin":
            h.kind = "ord"
        return h

    def frac(self, at, px, style, level):
        small = (at[0] == "frac" and level > 0) or at[-1] == "tfrac" or (not self.display and at[0] == "frac"
                                                                         and level == 0 and False)
        fp = px * (0.72 if small or level > 0 else (1.0 if self.display or at[-1] in ("dfrac", "cfrac") else 0.82))
        fp = max(fp, self.base_px * 0.5)
        num = self.hlist(at[1], fp, style, level + 1 if fp < px else level)
        den = self.hlist(at[2], fp, style, level + 1 if fp < px else level)
        t = self.rule_t(px)
        ax = self.axis(px)
        gap = px * 0.14
        pad = px * 0.1
        w = max(num.w, den.w) + 2 * pad
        binom = at[0] == "binom"

        def fn(p, x, y, me):
            num.draw(p, x + (w - num.w) / 2, y - ax - t / 2 - gap - num.d)
            den.draw(p, x + (w - den.w) / 2, y - ax + t / 2 + gap + den.a)
            if not binom:
                p.fillRect(QRectF(x + pad * 0.4, y - ax - t / 2, w - pad * 0.8, t), self.color)
        b = Paint(w, ax + t / 2 + gap + num.d + num.a, max(0.0, -ax + t / 2 + gap + den.a + den.d), fn, "inner")
        if binom:
            return self.wrap_delims("(", b, ")", px)
        return b

    def sqrt(self, at, px, style, level):
        body = self.hlist(at[1], px, style, level)
        idx = self.hlist(at[2], px * 0.55, style, level + 2) if at[2] else None
        t = self.rule_t(px)
        gap = px * 0.12
        a = max(body.a, px * 0.7) + gap + t
        d = max(body.d, px * 0.05)
        hook = px * 0.55
        lead = (max(idx.w - hook * 0.4, 0) if idx else 0)

        def fn(p, x, y, me):
            x0 = x + lead
            top = y - a + t / 2
            path = QPainterPath()
            path.moveTo(x0, y - (a + d) * 0.38)
            path.lineTo(x0 + hook * 0.28, y - (a + d) * 0.45)
            path.lineTo(x0 + hook * 0.55, y + d - t)
            path.lineTo(x0 + hook, top)
            path.lineTo(x0 + hook + body.w + px * 0.08, top)
            p.setPen(QPen(self.color, t, Qt.SolidLine, Qt.FlatCap, Qt.MiterJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
            body.draw(p, x0 + hook + px * 0.04, y)
            if idx:
                idx.draw(p, x, y - (a + d) * 0.42 - idx.d)
        return Paint(lead + hook + body.w + px * 0.12, a + (idx.a if idx else 0) * 0.2, d, fn)

    def brace(self, body, px, over=False):
        h = px * 0.42
        t = self.rule_t(px) * 1.1

        def fn(p, x, y, me):
            w = body.w
            body.draw(p, x, y)
            if over:
                yb = y - body.a - px * 0.08
                ye = yb - h
            else:
                yb = y + body.d + px * 0.08
                ye = yb + h
            ym = (yb + ye) / 2
            r = min(h / 2, w / 6)
            path = QPainterPath()
            path.moveTo(x, yb)
            path.quadTo(x, ym, x + r, ym)
            path.lineTo(x + w / 2 - r, ym)
            path.quadTo(x + w / 2, ym, x + w / 2, ye)
            path.quadTo(x + w / 2, ym, x + w / 2 + r, ym)
            path.lineTo(x + w - r, ym)
            path.quadTo(x + w, ym, x + w, yb)
            p.setPen(QPen(self.color, t, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            p.drawPath(path)
        if over:
            b = Paint(body.w, body.a + px * 0.08 + h, body.d, fn)
        else:
            b = Paint(body.w, body.a, body.d + px * 0.08 + h, fn)
        b.brace_label = "over" if over else "under"
        return b

    def accent(self, body, ch, wide, px):
        t = self.rule_t(px)
        lift = px * 0.1
        w = body.w

        def fn(p, x, y, me):
            body.draw(p, x, y)
            top = y - body.a - lift
            p.setPen(QPen(self.color, t, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            p.setBrush(Qt.NoBrush)
            cx = x + w / 2 + (px * 0.06 if not wide else 0)
            half = (w / 2 if wide else min(w / 2, px * 0.22)) * 0.95
            if ch == "‾":
                p.drawLine(QPointF(cx - half, top), QPointF(cx + half, top))
            elif ch == "^":
                p.drawPolyline([QPointF(cx - half, top), QPointF(cx, top - px * 0.18), QPointF(cx + half, top)])
            elif ch == "~":
                path = QPainterPath(QPointF(cx - half, top))
                path.cubicTo(cx - half / 2, top - px * 0.2, cx + half / 2, top + px * 0.1, cx + half, top - px * 0.1)
                p.drawPath(path)
            elif ch == "→":
                p.drawLine(QPointF(cx - half, top), QPointF(cx + half, top))
                p.drawPolyline([QPointF(cx + half - px * 0.12, top - px * 0.08), QPointF(cx + half, top),
                                QPointF(cx + half - px * 0.12, top + px * 0.08)])
            else:
                p.setFont(_font(px, "rm"))
                fm = QFontMetricsF(p.font())
                p.drawText(QPointF(cx - fm.horizontalAdvance(ch) / 2, top + px * 0.25), ch)
        return Paint(w, body.a + lift + px * 0.22, body.d, fn, body.kind)

    def delim(self, ch, a, d, px, kind):
        """把定界符竖直拉伸到 [基线-a, 基线+d]。"""
        if not ch:
            return Space(px * 0.05)
        f = _font(px, "rm")
        fm = QFontMetricsF(f)
        br = fm.tightBoundingRect(ch)
        need = a + d
        nat = br.height() or px
        if need > nat * 1.25 and ch in ('(', ')', '[', ']', '{', '}', '|', '‖'):
            # Tall delimiters are constructed at their actual height. Scaling a
            # font outline vertically also scales its strokes and looks thin.
            stroke = max(0.9, px * 0.07)
            width = px * (0.48 if ch in ('(', ')', '{', '}') else 0.37)
            if ch == '‖':
                width = px * 0.42

            def vector(p, x, y, me):
                top, bottom = y - a, y + d
                mid = (top + bottom) / 2
                left, right = x + stroke, x + width - stroke
                path = QPainterPath()
                if ch in ('(', ')'):
                    outer, inner = (right, left) if ch == '(' else (left, right)
                    path.moveTo(outer, top)
                    path.cubicTo(inner, top + need * 0.14, inner, mid - need * 0.12, inner, mid)
                    path.cubicTo(inner, mid + need * 0.12, inner, bottom - need * 0.14, outer, bottom)
                elif ch in ('[', ']'):
                    side, tip = (left, right) if ch == '[' else (right, left)
                    path.moveTo(tip, top)
                    path.lineTo(side, top)
                    path.lineTo(side, bottom)
                    path.lineTo(tip, bottom)
                elif ch in ('{', '}'):
                    outer, inner = (right, left) if ch == '{' else (left, right)
                    path.moveTo(outer, top)
                    path.cubicTo(inner, top, inner, mid - need * 0.12, inner, mid - stroke)
                    path.lineTo(outer, mid)
                    path.lineTo(inner, mid + stroke)
                    path.cubicTo(inner, mid + need * 0.12, inner, bottom, outer, bottom)
                else:
                    path.moveTo(left, top)
                    path.lineTo(left, bottom)
                    if ch == '‖':
                        path.moveTo(right, top)
                        path.lineTo(right, bottom)
                p.save()
                p.setPen(QPen(self.color, stroke, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
                p.setBrush(Qt.NoBrush)
                p.drawPath(path)
                p.restore()
            return Paint(width, a, d, vector, kind)
        sy = max(1.0, need / nat)
        sx = min(1.35, 1.0 + (sy - 1) * 0.12)
        w = fm.horizontalAdvance(ch) * sx + px * 0.04

        def fn(p, x, y, me):
            p.save()
            p.translate(x + px * 0.02, y + d)
            p.scale(sx, sy)
            p.setFont(f)
            p.setPen(self.color)
            p.drawText(QPointF(-br.left(), -br.bottom()), ch)
            p.restore()
        return Paint(w, a, d, fn, kind)

    def wrap_delims(self, l, body, r, px):
        ax = self.axis(px)
        half = max(body.a - ax, body.d + ax, px * 0.45) + px * 0.06
        a, d = ax + half, half - ax
        b = HBox([self.delim(l, a, d, px, "open"), body, self.delim(r, a, d, px, "close")])
        b.kind = "inner"
        return b

    def leftright(self, at, px, style, level):
        body = self.hlist(at[2], px, style, level)
        return self.wrap_delims(at[1], body, at[3], px)

    def matrix(self, at, px, style, level):
        env, rows = at[1], at[2]
        rows = [r for r in rows if any(c for c in r)] or [[[]]]
        cells = [[self.hlist(c, px, style, level) for c in r] for r in rows]
        ncol = max(len(r) for r in cells)
        aligned = env.rstrip("*") in ("aligned", "align", "split", "alignat", "eqnarray")
        cases = env in ("cases", "dcases")
        colw = [max((r[j].w for r in cells if j < len(r)), default=0) for j in range(ncol)]
        cg = px * (0.2 if aligned else 1.0)
        rg = px * 0.35
        heights = [(max(c.a for c in r), max(c.d for c in r)) for r in cells]
        total = sum(a + d for a, d in heights) + rg * (len(rows) - 1)
        ax = self.axis(px)
        top = total / 2 + ax
        w = sum(colw) + cg * (ncol - 1)

        def fn(p, x, y, me):
            yy = y - top
            for r, (a, d) in zip(cells, heights):
                yy += a
                xx = x
                for j, c in enumerate(r):
                    if aligned:
                        off = colw[j] - c.w if j % 2 == 0 else 0           # 对齐环境：& 左边右对齐，右边左对齐
                    elif cases:
                        off = 0
                    else:
                        off = (colw[j] - c.w) / 2
                    c.draw(p, xx + off, yy)
                    xx += colw[j] + cg
                yy += d + rg
        body = Paint(w, top, total - top, fn, "inner")
        dl = {"pmatrix": ("(", ")"), "bmatrix": ("[", "]"), "Bmatrix": ("{", "}"), "vmatrix": ("|", "|"),
              "Vmatrix": ("‖", "‖"), "cases": ("{", ""), "dcases": ("{", "")}.get(env)
        if dl:
            return self.wrap_delims(dl[0], body, dl[1], px)
        return body


# ===================================================================================== 渲染
@lru_cache(maxsize=512)
def _render(tex: str, px: float, rgba: int, display: bool, dpr: float):
    color = QColor.fromRgba(rgba)
    from .mathlayout import raster, typeset
    try:
        result = typeset(tex, px, color, display, dpr)
        if result is not None:
            return result
    except Exception:
        # Incomplete TeX is common while an answer streams in. Keep displaying its readable parts.
        pass
    lay = _L(px, color, display)
    try:
        box = lay.hlist(_P(tex).parse_list(), px)
    except Exception:                                    # 解析失败：原样显示 TeX 源码，不让回答整段消失
        box = lay.glyph(tex, px * 0.9, "rm", text_font=True, color=lay.muted)
    pad = max(1.0, px * 0.08)
    w = box.w + 2 * pad
    h = box.a + box.d + 2 * pad
    img = raster(w, h, dpr)
    with QPainter(img) as painter:
        painter.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        box.draw(painter, pad, pad + box.a)
    return img, pad + box.a, w, h


def render(tex: str, px: float, color, display: bool = False, dpr: float = 1.0):
    """(QImage, 基线到图片顶部的距离, 逻辑宽, 逻辑高)。图片的 devicePixelRatio = dpr。"""
    c = QColor(color)
    # STIX Two has a smaller x-height than the UI sans-serif fonts. Like KaTeX (1.21em), set inline math a
    # little larger than the running text so letters, scripts and inline fractions read at the same weight.
    if not display:
        px *= INLINE_SCALE
    return _render(tex, float(px), c.rgba(), bool(display), float(dpr))


INLINE_SCALE = 1.15
DISPLAY_SCALE = 1.22


def _render_display(tex, size, color, dpr, max_w):
    """行间公式比可用宽度宽时，先像排版软件那样在顶层关系符处换行（一行一个 =），仍放不下才整体缩小。"""
    result = render(tex, size, color, True, dpr)
    if max_w and result[2] > max_w:
        from .mathlayout import break_lines, normalize
        body, tag = normalize(tex)
        broken = break_lines(body) if tag is None else None
        if broken:
            alt = render(broken, size, color, True, dpr)
            if alt[2] < result[2]:
                return alt
    return result


# ===================================================================================== 嵌进 markdown
def _pad(img: QImage, dpr: float, bottom: float, top: float = 0.0) -> QImage:
    """在图片下面补 bottom、上面补 top 逻辑像素的透明边。"""
    extra, lift = max(0, int(round(bottom * dpr))), max(0, int(round(top * dpr)))
    if extra + lift <= 0 or img.width() * (img.height() + extra + lift) > 4_000_000:
        return img
    out = QImage(img.width(), img.height() + extra + lift, QImage.Format_ARGB32_Premultiplied)
    out.fill(Qt.transparent)
    out.setDevicePixelRatio(dpr)            # 先设缩放比再画：否则高分屏图会被缩成一半
    p = QPainter(out)
    p.drawImage(QPointF(0, lift / dpr), img)
    p.end()
    return out


def _inline_fit(base: float, h: float, font: QFont):
    """行内公式和文字基线对齐。Qt 的 AlignBaseline 把图片底边放在"基线 + 这个字符格式字体的 descent"处，
    所以：挑一个字号，它的 ascent 不超过公式基线以上的高度（不把行撑高），descent 尽量接近公式基线以下的深度；
    深度还有富余就在图片下面补透明边，深度超出就让公式整体略微上移。
    返回 (字号 px 或 0 表示用默认, 下面补多少)。"""
    fm = QFontMetricsF(font)
    px0 = font.pixelSize() if font.pixelSize() > 0 else fm.height() / 1.2
    ar, dr = fm.ascent() / px0, fm.descent() / px0
    depth = h - base
    px = int(max(px0, min(depth / dr if dr else px0, base / ar if ar else px0)))
    f2 = QFont(font)
    f2.setPixelSize(px)
    desc = QFontMetricsF(f2).descent()
    return (px if px > px0 else 0), max(0.0, desc - depth)


def _style_tables(doc, px, color):
    """表格保留 Qt 的单元格、对齐和选择行为。细分隔线与表头底色取自当前文字色。"""
    border = QColor(color)
    border.setAlpha(54)
    header = QColor(color)
    header.setAlpha(16)
    for table in doc.rootFrame().childFrames():
        if not isinstance(table, QTextTable):
            continue
        fmt = table.format()
        fmt.setWidth(QTextLength(QTextLength.PercentageLength, 100))
        fmt.setCellPadding(max(4, round(px * 0.4)))
        fmt.setCellSpacing(0)
        fmt.setBorderCollapse(True)
        fmt.setBorder(1)
        fmt.setBorderBrush(QBrush(border))
        fmt.setBorderStyle(QTextFrameFormat.BorderStyle_Solid)
        fmt.setTopMargin(px * 0.55)
        fmt.setBottomMargin(px * 0.55)
        table.setFormat(fmt)
        for column in range(table.columns()):
            cell = table.cellAt(0, column)
            cell_format = cell.format()
            cell_format.setBackground(QBrush(header))
            cell.setFormat(cell_format)


@lru_cache(maxsize=512)
def _preview_formula(tex, px, rgba, width, dpr):
    """长回答首次打开时给公式留一个可读的位置。和精排共用图片编号和原文，选区不会漂移。"""
    font = QFont()
    font.setPixelSize(round(px))
    fm = QFontMetricsF(font)
    from .mathlayout import raster
    text = fm.elidedText(tex_to_plain(tex).replace("\n", " "), Qt.ElideRight, max(1, width - 2))
    image = raster(min(width, fm.horizontalAdvance(text) + 2), fm.height(), dpr)
    with QPainter(image) as painter:
        painter.setPen(QColor.fromRgba(rgba))
        painter.setFont(font)
        painter.drawText(QPointF(1, fm.ascent()), text)
    return image


def apply_markdown(doc: QTextDocument, md: str, px: float, color, dpr: float = 1.0, max_w: float = 0,
                   *, spans=None, preview=False, cancel=None, previous_images=None):
    """代替 doc.setMarkdown(md)：公式换成图片资源，行内的和文字基线对齐，行间的单独一段居中。
    调用前先 setDefaultFont（对齐按默认字体算）。max_w>0 时，比它宽的公式按比例缩小到这个宽度。返回公式个数。"""
    if spans is None:
        spans = extract(md or "")
    doc._sdd_formula_sources = {}
    doc._sdd_formula_width = 0.0
    doc._sdd_wide_formulas = {}
    doc._sdd_formula_images = {}
    doc._sdd_pending_math = False
    if not spans:
        doc.setMarkdown(md or "")
        if md and "|" in md:
            _style_tables(doc, px, color)
        return 0
    font = doc.defaultFont()
    parts, last, metas, images = [], 0, {}, {}
    for i, (a, b, tex, disp) in enumerate(spans):
        if cancel and cancel():
            return 0
        parts.append(md[last:a])
        url = f"sddmath:{i}"
        doc._sdd_formula_sources[url] = md[a:b]
        if disp and "|" in md[md.rfind("\n", 0, a) + 1:a]:
            eol = md.find("\n", b)
            if md.find("|", b, eol if eol >= 0 else len(md)) >= 0:
                disp = False   # 表格里的行间标记不能截断 Markdown 的整行
        # Qt 的 markdown 只保留 alt 非空的图片；行间公式前后留空行，自成一段
        parts.append(f"\n\n![m]({url})\n\n" if disp else f"![m]({url})")
        last = b
        # 同一回答继续流式输出时，已经精排的公式保留尺寸、基线和原图。
        # URL 和文档位置仍按这次的 Markdown 生成，避免闭合代码块或表格后选错公式。
        key = (tex, disp)
        cached = doc._sdd_formula_images.get(key)
        if cached is None and previous_images:
            cached = previous_images.get(key)
        if cached is not None:
            images[url], metas[url], natural_width = cached
            doc._sdd_formula_images[key] = cached
            doc._sdd_formula_width = max(doc._sdd_formula_width, natural_width)
            continue
        size = px * DISPLAY_SCALE if disp else px
        if preview:
            doc._sdd_pending_math = True
            img = _preview_formula(tex, size, color.rgba(), max_w or 800, dpr)
            images[url] = img
            logical = img.deviceIndependentSize()
            metas[url] = (logical.width(), logical.height(), disp, 0, None)
            doc._sdd_formula_width = float("inf")
            continue
        img, base, w, h = (_render_display(tex, size, color, dpr, max_w) if disp
                           else render(tex, size, color, disp, dpr))
        natural_width = w
        doc._sdd_formula_width = max(doc._sdd_formula_width, w)
        original = (img, w, h) if max_w and w > max_w * 1.1 else None
        fpx, k = 0, 1.0
        if max_w and w > max_w:                  # 窄节点里放不下：整张按比例缩小（基线跟着缩）
            k = max_w / w
            w, h, base = w * k, h * k, base * k
        if not disp:
            fpx, pad = _inline_fit(base, h, font)
            # 矮的公式（μ、x）上面补到正文字体的 ascent：只有公式的表格格子、列表项与旁边的文字同一条基线，
            # 不会因为行高比文字矮而整体上移。
            f = QFont(font)
            if fpx:
                f.setPixelSize(fpx)
            lift = max(0.0, QFontMetricsF(font).ascent() - (h + pad - QFontMetricsF(f).descent()))
            if pad > 0 or lift > 0:
                # 先按实际显示尺寸缩图，避免透明边随宽公式一同缩小、导致基线偏移。
                if k < 1:
                    img = img.scaled(max(1, round(w * dpr)), max(1, round(h * dpr)),
                                     Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
                    img.setDevicePixelRatio(dpr)
                r = img.devicePixelRatio()
                img = _pad(img, r, pad, lift)
                h += (round(pad * r) + round(lift * r)) / r
        images[url] = img
        metas[url] = (w, h, disp, fpx, original)
        doc._sdd_formula_images[key] = (img, metas[url], natural_width)
    parts.append(md[last:])
    doc.setMarkdown("".join(parts))           # setMarkdown 会清掉资源：图片在它之后再登记
    for url, img in images.items():
        doc.addResource(QTextDocument.ImageResource, QUrl(url), img)
    if metas:
        _fix_images(doc, metas, font)
    if "|" in md:
        _style_tables(doc, px, color)
    return len(spans)


def formula_sources(doc: QTextDocument) -> dict:
    """Original TeX for embedded formulas, used when copying selected text."""
    return getattr(doc, '_sdd_formula_sources', {})


def find_formula(doc: QTextDocument, text: str) -> QTextCursor:
    """原始 TeX 命中时选中渲染后的整条公式。"""
    term = text.casefold()
    matches = {url for url, source in formula_sources(doc).items() if term in source.casefold()}
    if matches:
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                frag = it.fragment()
                fmt = frag.charFormat()
                if fmt.isImageFormat() and fmt.toImageFormat().name() in matches:
                    cursor = QTextCursor(doc)
                    cursor.setPosition(frag.position())
                    cursor.movePosition(QTextCursor.NextCharacter, QTextCursor.KeepAnchor)
                    return cursor
                it += 1
            block = block.next()
    return QTextCursor()


def selection_text(cursor: QTextCursor) -> str:
    """选中的富文本转为可粘贴的纯文本。保留公式原文，表格用换行和制表符分隔。"""
    text = cursor.selectedText()
    if not cursor.hasComplexSelection() and not any(ch in text for ch in "\ufffc\ufdd0\ufdd1"):
        return text.replace("\u2029", "\n").replace("\u2028", "\n")
    sources = formula_sources(cursor.document())
    doc = QTextDocument()
    QTextCursor(doc).insertFragment(cursor.selection())
    parts = []
    previous_row = None
    block = doc.begin()
    while block.isValid():
        table = QTextCursor(block).currentTable()
        row = (table, table.cellAt(block.position()).row()) if table is not None else None
        if parts:
            parts.append("\t" if row is not None and row == previous_row else "\n")
        previous_row = row
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            fmt = frag.charFormat()
            parts.append(sources.get(fmt.toImageFormat().name(), "") if fmt.isImageFormat() else frag.text())
            it += 1
        block = block.next()
    return "".join(parts).replace("\u2028", "\n")


def _fix_images(doc, metas, font):
    """给公式图片写上逻辑尺寸和对齐方式；只有一个行间公式的段落居中。"""
    edits = []
    blk = doc.begin()                       # 注意：QTextBlock 要放在变量里，临时对象被回收会让 layout() 崩
    while blk.isValid():
        it = blk.begin()
        found, only = False, True
        while not it.atEnd():
            frag = it.fragment()
            fmt = frag.charFormat()
            meta = metas.get(fmt.toImageFormat().name()) if fmt.isImageFormat() else None
            if meta is not None:
                found = found or meta[2]  # 仅显式行间公式居中，保留表格单元格和行内公式的对齐方式
                edits.append((frag.position(), frag.length(), fmt.toImageFormat(), meta))
            elif frag.text().strip():
                only = False
            it += 1
        if found and only:
            edits.append((blk.position(), -1, None, None))
        blk = blk.next()
    for pos, ln, im, meta in edits:
        cur = QTextCursor(doc)
        cur.setPosition(pos)
        if ln < 0:
            bf = cur.blockFormat()
            bf.setAlignment(Qt.AlignHCenter)
            bf.setTopMargin(max(bf.topMargin(), 8))
            bf.setBottomMargin(max(bf.bottomMargin(), 8))
            cur.setBlockFormat(bf)
            continue
        w, h, disp, fpx, original = meta
        if original:
            doc._sdd_wide_formulas[pos] = original
        cur.setPosition(pos + ln, QTextCursor.KeepAnchor)
        nf = QTextImageFormat(im)
        nf.setWidth(w)
        nf.setHeight(h)
        nf.setVerticalAlignment(QTextCharFormat.AlignBaseline)
        if fpx:
            f2 = QFont(font)
            f2.setPixelSize(fpx)
            nf.setFont(f2)
        cur.setCharFormat(nf)


# ===================================================================================== 纯文本近似
_PLAIN_CMDS = {**{k: v for k, v in GREEK.items()}, **{k: v[0] for k, v in SYMBOLS.items()},
               **{k: v for k, v in BIG_OPS.items()}, **{k: " " for k in SPACES}}


_SUP = dict(zip("0123456789+-=()ni", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁿⁱ"))
_SUB = dict(zip("0123456789+-=()aeoxijkmnpst", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓᵢⱼₖₘₙₚₛₜ"))


def _script(txt: str, table: dict, mark: str) -> str:
    txt = (txt or '').strip()
    if not txt:
        return ''
    if all(c in table for c in txt):
        return "".join(table[c] for c in txt)
    return mark + (txt if len(txt) <= 1 else f"({txt})" if not txt.isalnum() else txt)


@lru_cache(maxsize=1024)
def tex_to_plain(tex: str) -> str:
    if not any(ch in tex for ch in "\\_^{}"):
        return tex.strip()
    s = re.sub(r'(?<=\d)(?=\\(?:log|ln|exp|sin|cos|tan|lim)(?![a-zA-Z]))', ' ', tex)
    s = re.sub(r"\\begin\{(\w+\*?)\}(?:\{[^{}]*\})?(.*?)\\end\{\1\}",
               lambda m: "(" + re.sub(r"\s*\\\\\s*", "; ", m.group(2)).replace("&", " ").strip() + ")", s, flags=re.S)
    s = re.sub(r"\\(?:text|textrm|mathrm|mathbf|mathit|operatorname\*?|mathbb|mathcal|textbf|textit|mbox|boldsymbol)"
               r"\s*\{([^{}]*)\}", r"\1", s)
    for _ in range(3):
        s = re.sub(r"\\[dtc]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}",
                   lambda m: (m.group(1) if re.fullmatch(r"\w+", m.group(1)) else f"({m.group(1)})") + "/" +
                   (m.group(2) if re.fullmatch(r"\w+", m.group(2)) else f"({m.group(2)})"), s)
        s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", lambda m: "√" + (m.group(1) if len(m.group(1)) == 1
                                                               else f"({m.group(1)})"), s)
        s = re.sub(r"\\(?:underbrace|overbrace)\s*\{([^{}]*)\}\s*[_^]\s*\{[^{}]*\}", r"\1", s)   # 括号的标注不要
        s = re.sub(r"\\(?:underbrace|overbrace|overline|underline|hat|bar|vec|tilde|dot|ddot|widehat|widetilde|"
                   r"boxed|phantom)\s*\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:left|right|big|Big|bigg|Bigg)[lr]?\s*\\?", "", s)
    s = re.sub(r"\\([a-zA-Z]+)\s?", lambda m: _PLAIN_CMDS.get(m.group(1), m.group(1)), s)
    s = re.sub(r"\\(.)", lambda m: _PLAIN_CMDS.get(m.group(1), m.group(1)), s)
    s = re.sub(r"\^\{([^{}]*)\}|\^(\S)", lambda m: _script(m.group(1) or m.group(2), _SUP, "^"), s)
    s = re.sub(r"_\{([^{}]*)\}|_(\S)", lambda m: _script(m.group(1) or m.group(2), _SUB, "_"), s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def to_plain(md: str) -> str:
    """把 md 里的公式换成可读的纯文本近似（T_{\\mathrm{mid}} → T_mid），给卡片摘要 / 预览用。"""
    spans = extract(md or "")
    if not spans:
        return md or ""
    out, last = [], 0
    for a, b, tex, _disp in spans:
        out.append(md[last:a])
        out.append(tex_to_plain(tex))
        last = b
    out.append(md[last:])
    return "".join(out)


def preview_text(md: str) -> str:
    """卡片、悬浮预览和搜索摘要共用。去掉排版标记，保留公式中的运算符。"""
    text = to_plain(md or "")
    text = re.sub(r"(?m)^ {0,3}(?:#{1,6}|>)\s+", "", text)
    text = re.sub(r"!?\[([^\[\]\n]*)\]\([^\n()]*\)", r"\1", text)
    text = re.sub(r"`+|\*\*|(?<!\w)_+|(?<!_)_+(?!\w)", "", text)
    text = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"\1", text)
    return " ".join(text.split())
