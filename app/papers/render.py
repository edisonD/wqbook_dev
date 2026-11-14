"""练习卷排版：把题目写成 Typst 源文件，编译成 PDF，并记下每道题印在哪一页、什么位置。

- 文字重排：题干按识别结果排版，公式用 mitex（LaTeX 转 Typst），插图用手动框出的插图截图
- 原题截图：直接放题目截图
- 自动兜底：识别失败、标了"要看一下"、题干里的插图标记比框出的插图多（没图可放）时，用截图

图片大小按原卷估算：先量原图上一行印刷字有多高，按"原图字高 : 卷子字高"同比例缩放截图和插图，
这样截图里的字、插图和正文大小协调；量不出字高时，按插图占原纸宽的比例估算。
最后限制在栏宽和最大高度之内、不小于最小尺寸，避免过大过小。
"""
import io
import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import qrcode
from PIL import Image

from .. import config

VENDOR = config.APP_DIR / "vendor"
FONTS = VENDOR / "fonts"
PACKAGES = VENDOR / "typst-packages"

PAGE_W, MARGIN_X, GUTTER = 210.0, 16.0, 8.0
ORIG_PRINT_W = 190.0          # 原卷上一整行文字大约的宽度（毫米），用来把"占纸宽的比例"换算成实际大小
FONT_SIZES = {"small": 9.0, "medium": 10.5, "large": 12.0}       # 小五 / 五号 / 小四
SPACE_BASE = {"选择题": 0, "填空题": 0, "判断题": 0, "连线题": 8, "计算题": 28, "解答题": 45, "应用题": 45,
              "阅读理解": 30, "作文": 80, "其他": 20, "": 20}
SPACE_MUL = {"none": 0, "small": 0.6, "auto": 1.0, "medium": 1.0, "large": 1.6}
QR_PAGES = 40
CODE_CHARS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

DEFAULT_LAYOUT = {"mode": "text", "columns": 1, "space": "auto", "font": "medium", "lines": "on"}   # lines：表格线


def norm_layout(d: dict | None) -> dict:
    d = dict(d or {})
    out = dict(DEFAULT_LAYOUT)
    if d.get("mode") in ("text", "image"):
        out["mode"] = d["mode"]
    if d.get("columns") in (1, 2, "1", "2"):
        out["columns"] = int(d["columns"])
    if d.get("space") in SPACE_MUL:
        out["space"] = d["space"]
    if d.get("font") in FONT_SIZES:
        out["font"] = d["font"]
    if d.get("lines") in ("on", "off"):
        out["lines"] = d["lines"]
    return out


@dataclass
class Item:
    qid: str
    no: int
    qtype: str
    stem: str
    options: list
    mode: str                         # text / image
    crop: Path | None = None          # 整题截图
    crop_size: tuple = (0, 0)
    crop_w: float = 0.0               # 整题截图估算的打印宽度（毫米）
    figures: list = field(default_factory=list)   # [(路径, (宽, 高), 估算宽度毫米[, 人调的倍数])]
    safe: bool = False                # 这道题排版出错：只按原文排（公式、表格都不排版），不拖累整张卷子
    warn: str = ""                    # 出错时给人看的说明


# ---------- 文字转 Typst ----------

def _str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


MATH_RE = re.compile(r"\$\$([\s\S]+?)\$\$|\$([^$\n]+?)\$|\\\(([\s\S]+?)\\\)")
FIG_RE = re.compile(r"^\s*\[(图|表)(\d+)\]\s*$")
FIG_ANY_RE = re.compile(r"\[(图|表)\s*\d*\]")          # 行内任意位置的图、表标记（选项里用）


EMPTY_PAREN_RE = re.compile(r"[（(][\s\u3000]*[)）]")
UNDERLINE_RE = re.compile(r"_{2,}")


def widen_blanks(s: str) -> str:
    """卷子上留出写答案的地方：空括号放宽到 4 个字，横线至少 8 格（题库里存的文字不变）。"""
    s = EMPTY_PAREN_RE.sub("（\u3000\u3000\u3000\u3000）", s)
    return UNDERLINE_RE.sub(lambda m: "_" * max(8, len(m.group(0))), s)


def inline(text: str) -> str:
    """一行文字 -> Typst 内容（普通文字用字符串，公式用 mitex）。"""
    out, last = [], 0
    for m in MATH_RE.finditer(text):
        if m.start() > last:
            out.append("#" + _str(widen_blanks(text[last:m.start()])))
        tex = m.group(1) or m.group(2) or m.group(3)
        out.append(("#mitex(" if m.group(1) else "#mi(") + _str(tex.strip()) + ")")
        last = m.end()
    if last < len(text):
        out.append("#" + _str(widen_blanks(text[last:])))
    return "".join(out)


def mm(x: float) -> str:
    return f"{x:.1f}mm"


def glyph_px(img: Image.Image) -> float:
    """量原图上一行印刷字有多高（像素）。按行找出黑色笔画连成的一条条横带，
    只看"密"的横带（正文行的墨迹密；插图线条、图上的字母标注、单独的标点都稀），取中间值。
    量不出来返回 0。"""
    import numpy as np
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    if a.shape[0] < 8 or a.shape[1] < 8:
        return 0.0
    mx, mn = a.max(axis=2), a.min(axis=2)
    ink = (mx < 120) & (mx - mn < 50)          # 黑色、不带颜色（红笔批改不算）
    per_row = ink.sum(axis=1)
    rows = per_row >= max(2, a.shape[1] * 0.004)
    runs, start = [], None
    for i, r in enumerate(list(rows) + [False]):
        if r and start is None:
            start = i
        elif not r and start is not None:
            if i - start >= 5:
                runs.append((i - start, float(per_row[start:i].mean())))
            start = None
    if not runs:
        return 0.0
    top = max(d for _, d in runs)
    hs = sorted(h for h, d in runs if d >= top * 0.35)
    return float(hs[len(hs) // 2])


def est_width(px_w: int, glyph: float, size_pt: float, rel_w: float) -> float:
    """按"原图上字多高"换算：让截图里的字和卷子正文差不多大。量不出字高时，按占原纸宽的比例估算。"""
    if glyph > 0:
        return px_w * (size_pt * 0.3528 * 0.88) / glyph
    return rel_w * ORIG_PRINT_W if rel_w > 0 else 0.0


def fit(w_mm: float, size: tuple, col_w: float, max_w_frac: float, max_h: float, min_w: float) -> float:
    """最终图片宽度（毫米）：不超过栏宽、最大高度，不小于最小宽度。"""
    w_px, h_px = size
    aspect = (h_px / w_px) if w_px else 1.0
    w = w_mm if w_mm > 0 else col_w * 0.5
    w = min(w, col_w * max_w_frac)
    w = max(w, min(min_w, col_w))
    if w * aspect > max_h:
        w = max_h / aspect
    return max(w, 8.0)


def scaled(fig: tuple, w: float, limit: float) -> float:
    """人在编辑页上调过这张图的大小：在自动算好的宽度上放大缩小，不超过 limit（栏宽或格子宽）。"""
    k = fig[3] if len(fig) > 3 else 1.0
    return max(8.0, min(w * k, limit)) if k != 1.0 else w


def options_block(opts: list, col_w: float, size_pt: float, figures: list | None = None, order=None,
                  layout: dict | None = None, safe: bool = False) -> str:
    """选项排版：都很短就一行四个，较短一行两个，否则一行一个。
    选项里有图（看图选择）：排成"字母 + 小图"，一行 2～4 个。order：依次给出每个图标记对应第几张插图（None 没有图）。"""
    inline_ = (lambda x: "#" + _str(x)) if safe else inline      # 出错的题：只按原文排
    figures = figures or []
    order = iter(order or [])
    has_fig = any(FIG_ANY_RE.search(o) for o in opts)
    if not has_fig:
        char_mm = size_pt * 0.3528        # 一个汉字大约多宽
        longest = max(len(re.sub(MATH_RE, "xx", o)) for o in opts) * char_mm * 0.9 + 6
        per = 4 if longest * 4 <= col_w and len(opts) >= 3 else (2 if longest * 2 <= col_w else 1)
        cells = ", ".join("[" + inline_(o) + "]" for o in opts)
        return f"#grid(columns: {per}, column-gutter: 4mm, row-gutter: 2.2mm, {cells})"
    n = len(opts)
    per = 4 if n >= 4 and col_w / 4 >= 32 else (3 if n == 3 and col_w / 3 >= 30 else min(n, 2))
    cell_w = (col_w - 5 * (per - 1)) / per
    cells = []
    for o in opts:
        pieces, last = [], 0
        for m in FIG_ANY_RE.finditer(o):
            txt = o[last:m.start()].strip()
            if txt:
                pieces.append(inline_(txt))
            idx = next(order, None)
            if idx is not None and idx < len(figures):
                path, size, est = figures[idx][:3]
                w = fit(est, size, cell_w - 6, 1.0, 32.0 if (layout or {}).get("columns", 1) == 1 else 26.0, 12.0)
                w = scaled(figures[idx], w, cell_w - 6)
                pieces.append(f"#box(baseline: 40%, image({_str(path.name)}, width: {mm(w)}))")
            last = m.end()
        rest = o[last:].strip()
        if rest:
            pieces.append(inline_(rest))
        cells.append("[" + " ".join(pieces) + "]")
    return f"#grid(columns: {per}, column-gutter: 5mm, row-gutter: 3mm, align: horizon, {', '.join(cells)})"


def item_body(it: Item, col_w: float, layout: dict, size_pt: float) -> str:
    if it.mode == "image":
        w = fit(it.crop_w, it.crop_size, col_w, 1.0, 120.0, min(40.0, col_w))
        return f'#image({_str(it.crop.name)}, width: {mm(w)})'
    from ..core.mdtable import blocks
    from ..recog.prompt import marker_numbers, resolve_markers
    parts = []
    buf = []
    # [图n]、[表n] 对应框出的第 n 张插图（插图按阅读顺序编号）；没编号、重复或超出的依次取还没用的
    order = iter(resolve_markers(marker_numbers([it.stem] + list(it.options or [])), len(it.figures)))
    text_of = (lambda x: "#" + _str(x)) if it.safe else inline      # 出错的题：只按原文排

    def flush():
        if buf:
            parts.append(" \\\n".join(text_of(x) for x in buf))
            buf.clear()

    def cell(c: str) -> str:
        """表格里的一格：照常有公式、填空；<br> 换行；图标记放一张小图。"""
        out = []
        for seg in re.split(r"<br\s*/?>", c, flags=re.I):
            pieces, last = [], 0
            for m in FIG_ANY_RE.finditer(seg):
                if seg[last:m.start()].strip():
                    pieces.append(text_of(seg[last:m.start()]))
                idx = next(order, None)
                if idx is not None and idx < len(it.figures):
                    pieces.append(f'#box(image({_str(it.figures[idx][0].name)}, width: 15mm))')
                last = m.end()
            if seg[last:].strip():
                pieces.append(text_of(seg[last:]))
            out.append("".join(pieces))
        return "[" + " \\ ".join(out) + "]"

    lines = []
    for kind, v in ([("text", it.stem)] if it.safe else blocks(it.stem)):
        if kind == "table":
            lines.append(v)
        else:
            lines += v.split("\n")
    for ln in lines:
        if isinstance(ln, dict):          # 表格：细线，各列一样宽，表头和其他行一样
            flush()
            n = ln["cols"]
            cells = ", ".join(cell(c) for r in ln["rows"] for c in r)
            stroke = "none" if layout.get("lines") == "off" else "0.5pt + luma(140)"     # 版式里可以选不显示表格线
            parts.append(f'#table(columns: ({"1fr, " * n}), stroke: {stroke}, inset: (x: 4pt, y: 3pt),'
                         f' align: ({", ".join(ln["aligns"])},), {cells})')
            continue
        marks = list(FIG_ANY_RE.finditer(ln))
        if marks:
            rest = FIG_ANY_RE.sub("", ln)
            if rest.strip():
                buf.append(rest.rstrip())
            flush()
            for _ in marks:
                idx = next(order, None)
                if idx is not None and idx < len(it.figures):
                    path, size, est = it.figures[idx][:3]
                    mh = 55.0 if layout["columns"] == 1 else 45.0
                    w = scaled(it.figures[idx], fit(est, size, col_w, 0.75, mh, 22.0), col_w)
                    al = it.figures[idx][4] if len(it.figures[idx]) > 4 else "center"
                    parts.append(f'#align({al}, image({_str(path.name)}, width: {mm(w)}))')
            continue
        if ln.strip():
            buf.append(ln)
    flush()
    if it.options:
        parts.append(options_block(it.options, col_w, size_pt, it.figures, order, layout, it.safe))
    return "\n\n".join(parts) if parts else "#" + _str("（没有文字）")


def build_source(title: str, subtitle: str, code: str, version: int, items: list[Item], layout: dict) -> str:
    cols = layout["columns"]
    size_pt = FONT_SIZES[layout["font"]]
    col_w = PAGE_W - 2 * MARGIN_X if cols == 1 else (PAGE_W - 2 * MARGIN_X - GUTTER) / 2
    mul = SPACE_MUL[layout["space"]]
    head = f'''#import "@preview/mitex:0.2.7": mi, mitex
#set page(paper: "a4", margin: (top: 15mm, bottom: 22mm, x: {MARGIN_X}mm), columns: {cols},
  footer: context {{
    set text(8.5pt, fill: luma(80))
    let n = counter(page).get().first()
    grid(columns: (1fr, auto, 1fr), align: (left + horizon, center + horizon, right + horizon),
      [练习码 {code} · 第 {version} 版],
      [第 #n 页 / 共 #counter(page).final().first() 页],
      image("qr/" + str(n) + ".png", width: 13mm))
  }})
#set columns(gutter: {GUTTER}mm)
#set text(font: "Noto Serif SC", size: {size_pt}pt, lang: "zh", region: "cn")
#set par(leading: 0.85em, spacing: 0.9em)
#place(top + center, scope: "parent", float: true, clearance: 5mm)[
  #align(center, text(15pt, weight: "bold")[#{_str(title)}])
  #v(-1mm)
  #align(center, text(9.5pt, fill: luma(60))[#{_str(subtitle)}])
  #v(1mm)
  #align(center, text(10pt)[姓名：#box(width: 28mm, stroke: (bottom: 0.5pt))[]#h(8mm)日期：#box(width: 24mm, stroke: (bottom: 0.5pt))[]#h(8mm)用时：#box(width: 18mm, stroke: (bottom: 0.5pt))[]])
  #v(1mm)
  #line(length: 100%, stroke: 0.6pt)
]
'''
    body = []
    for it in items:
        space = SPACE_BASE.get(it.qtype, 20) * mul
        body.append(f'''#block(width: 100%, breakable: false, below: 4.5mm)[
#context [#metadata((qid: {_str(it.qid)}, k: "s", pos: here().position())) <wqpos>]
#grid(columns: (auto, 1fr), column-gutter: 1.6mm, text(weight: "bold")[{it.no}.], [
{item_body(it, col_w - 6, layout, size_pt)}
])
#v({mm(space)})
#context [#metadata((qid: {_str(it.qid)}, k: "e", pos: here().position())) <wqpos>]
]''')
    return head + "\n".join(body) + "\n"


# ---------- 准备素材、编译 ----------

def make_code(exists) -> str:
    import secrets
    for _ in range(100):
        c = "".join(secrets.choice(CODE_CHARS) for _ in range(6))
        if not exists(c):
            return c
    raise RuntimeError("练习码生成失败")


def qr_png(text: str) -> bytes:
    q = qrcode.QRCode(border=1, box_size=4, error_correction=qrcode.constants.ERROR_CORRECT_M)
    q.add_data(text)
    q.make(fit=True)
    buf = io.BytesIO()
    q.make_image(fill_color="black", back_color="white").save(buf, "PNG")
    return buf.getvalue()


def compile_pdf(title: str, subtitle: str, code: str, version: int, items: list[Item], layout: dict,
                workdir: Path) -> tuple[bytes, int, list]:
    """返回 (PDF, 页数, 每道题的位置)。workdir 里已经放好图片。"""
    import typst
    (workdir / "qr").mkdir(exist_ok=True)
    for n in range(1, QR_PAGES + 1):
        (workdir / "qr" / f"{n}.png").write_bytes(qr_png(f"WQ1:{code}:{version}:{n}"))
    def compiler(name: str, its: list) -> "typst.Compiler":
        (workdir / name).write_text(build_source(title, subtitle, code, version, its, layout), encoding="utf-8")
        return typst.Compiler(str(workdir / name), root=str(workdir), font_paths=[str(FONTS)],
                              ignore_system_fonts=True, package_path=str(PACKAGES))

    comp = compiler("main.typ", items)
    try:
        pdf = comp.compile()
    except Exception:
        # 整张卷子排不出来：一道道试，找出出错的题，只按原文排（公式、表格不排版），其他题照常
        bad = 0
        for it in items:
            if it.mode != "text":
                continue
            try:
                compiler("one.typ", [it]).compile()
            except Exception:
                it.safe, bad = True, bad + 1
                it.warn = f"第 {it.no} 题的公式或表格格式有误，已按原文排"
        if not bad:
            raise
        comp = compiler("main.typ", items)
        pdf = comp.compile()
    raw = comp.query("<wqpos>", field="value")
    marks = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    pos: dict = {}
    pages = 0
    for m in marks:
        p = m["pos"]
        pg = int(p["page"])
        pages = max(pages, pg)
        d = pos.setdefault(m["qid"], {"qid": m["qid"]})
        x, y = _pt_mm(p["x"]), _pt_mm(p["y"])
        if m["k"] == "s":
            d.update(page=pg, x=x, y=y)
        else:
            d.update(end_page=pg, end_y=y)
    try:
        import pymupdf
        pages = pymupdf.open(stream=pdf, filetype="pdf").page_count
    except Exception:
        pass
    order = [it.qid for it in items]
    return pdf, pages, [pos[q] for q in order if q in pos]


def _pt_mm(v) -> float:
    s = str(v)
    if s.endswith("pt"):
        return round(float(s[:-2]) * 0.352778, 1)
    try:
        return round(float(s) * 0.352778, 1)
    except ValueError:
        return 0.0


def save_image(img: Image.Image, path: Path, max_px: int = 1600) -> tuple[int, int]:
    s = max_px / max(img.size)
    if s < 1:
        img = img.resize((max(1, int(img.width * s)), max(1, int(img.height * s))), Image.LANCZOS)
    img.convert("RGB").save(path, "JPEG", quality=88)
    return img.size


def new_workdir() -> tempfile.TemporaryDirectory:
    base = config.DATA_DIR / "tmp"
    base.mkdir(parents=True, exist_ok=True)
    return tempfile.TemporaryDirectory(dir=base, prefix="paper-")
