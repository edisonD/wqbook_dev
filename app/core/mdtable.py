"""题目文字里的表格：用标准的 Markdown 表格（GFM），对模型常见的写法宽容处理；认不出就当普通文字。

认表格的规则（网页上 core.js 的 WQ.mdBlocks 和这里一样，改一边要改另一边）：
- 一行带竖线、下一行是分隔行（|---|---|，可以带 : 表示对齐）：这是带表头的表格，后面连着的带竖线的行都算表格
- 模型漏了分隔行：连续 2 行以上、每行都以竖线开头和结尾，也当表格（没有表头）
- 只在公式 $…$ 外面按竖线分列；\\| 是普通竖线
- 各行列数不一样：少的补空格子，多的并进最后一格
- 表头全空的不要；表头和其他行一样显示（口算这类第一行就是题）
- 空行结束一个表格；不符合上面任何一条的，原样当普通文字

入库前整理（tidy）：去掉包在外面的 ``` 代码块标记；表格行里的全角竖线换成半角；简单的 HTML 表格转成 Markdown 表格；
表格行里的 **加粗** 去掉；表格外的 <br> 换成换行；\\begin{aligned}…\\end{aligned} 外面漏了 $$ 的补上。
"""
import re

SEP_RE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
MATH_RE = re.compile(r"\$\$[\s\S]+?\$\$|\$[^$\n]+?\$|\\\([\s\S]+?\\\)")


def _split(line: str) -> list[str] | None:
    """按公式外面的竖线分格；没有这样的竖线返回 None。行首行尾的竖线不算一格。"""
    cells, cur, i, n, cut = [], [], 0, len(line), False
    while i < n:
        m = MATH_RE.match(line, i) if line[i] in "$\\" else None
        if m and not line.startswith("\\|", i):
            cur.append(m.group(0))
            i = m.end()
            continue
        if line.startswith("\\|", i):
            cur.append("|")
            i += 2
            continue
        if line[i] == "|":
            cells.append("".join(cur))
            cur, cut = [], True
            i += 1
            continue
        cur.append(line[i])
        i += 1
    if not cut:
        return None
    cells.append("".join(cur))
    s = line.strip()
    if s.startswith("|"):
        cells = cells[1:]
    if s.endswith("|") and not s.endswith("\\|"):
        cells = cells[:-1]
    return [c.strip() for c in cells]


def _is_sep(line: str) -> bool:
    return "|" in line and "-" in line and bool(SEP_RE.match(line))


def _bounded(line: str) -> bool:
    s = line.strip()
    return len(s) > 1 and s.startswith("|") and s.endswith("|") and _split(line) is not None


def _aligns(sep: str) -> list[str]:
    out = []
    for c in sep.strip().strip("|").split("|"):
        c = c.strip()
        out.append("center" if c.startswith(":") and c.endswith(":") else "right" if c.endswith(":") else "left")
    return out


def _table(rows: list[list[str]], aligns: list[str], header: bool) -> dict:
    n = len(rows[0]) if header else max(len(r) for r in rows)
    fixed = []
    for r in rows:
        if len(r) > n:                      # 多出来的并进最后一格
            r = r[:n - 1] + [" | ".join(r[n - 1:])]
        fixed.append(r + [""] * (n - len(r)))
    if header and not any(fixed[0]):        # 表头全空的不要
        fixed = fixed[1:]
    aligns = (aligns + ["left"] * n)[:n]
    return {"rows": fixed, "aligns": aligns, "cols": n}


def blocks(text: str) -> list[tuple[str, object]]:
    """拆成 [("text", 一段文字), ("table", {rows, aligns, cols})]，按原来的先后。"""
    lines = (text or "").split("\n")
    out, buf, i, n = [], [], 0, len(lines)

    def flush():
        if buf:
            out.append(("text", "\n".join(buf)))
            buf.clear()

    while i < n:
        ln = lines[i]
        if i + 1 < n and _split(ln) is not None and not _is_sep(ln) and _is_sep(lines[i + 1]):
            rows, aligns, j = [_split(ln)], _aligns(lines[i + 1]), i + 2
            while j < n and lines[j].strip() and not _is_sep(lines[j]) and _split(lines[j]) is not None:
                rows.append(_split(lines[j]))
                j += 1
            t = _table(rows, aligns, True)
            flush()
            if t["rows"]:
                out.append(("table", t))
            i = j
            continue
        if _bounded(ln) and i + 1 < n and _bounded(lines[i + 1]):
            rows, j = [], i
            while j < n and _bounded(lines[j]):
                if not _is_sep(lines[j]):
                    rows.append(_split(lines[j]))
                j += 1
            flush()
            out.append(("table", _table(rows, [], False)))
            i = j
            continue
        buf.append(ln)
        i += 1
    flush()
    return out


# ---------- 入库前整理：模型常见的异常写法整理成标准写法 ----------

_FENCE_RE = re.compile(r"^\s*```[\w-]*\s*$")
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<t([dh])[^>]*>(.*?)</t[dh]>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_ALIGNED_RE = re.compile(r"\\begin\{aligned\}[\s\S]*?\\end\{aligned\}")


def _html_table(m: re.Match) -> str:
    rows = []
    for r in _ROW_RE.findall(m.group(0)):
        cells = [_TAG_RE.sub("", re.sub(r"<br\s*/?>", "<br>", c, flags=re.I).replace("<br>", "\u0000"))
                 .replace("\u0000", "<br>").replace("|", "\\|").strip() for _, c in _CELL_RE.findall(r)]
        if cells:
            rows.append("| " + " | ".join(cells) + " |")
    if not rows:
        return _TAG_RE.sub("", m.group(0))
    cols = max(r.count(" | ") + 1 for r in rows)
    return "\n".join([rows[0], "|" + "---|" * cols] + rows[1:])


def _in_math(text: str, a: int, b: int) -> bool:
    return any(m.start() <= a and b <= m.end() for m in MATH_RE.finditer(text))


def tidy(text: str) -> str:
    """模型给的文字：整理成程序认得的标准写法。整理不了的原样留着。"""
    if not text:
        return text
    s = re.sub(r"<table[^>]*>.*?</table>", _html_table, text, flags=re.S | re.I)
    lines = []
    for ln in s.split("\n"):
        if _FENCE_RE.match(ln):              # ``` 代码块标记
            continue
        st = ln.strip()
        if st.count("｜") >= 2 or st.startswith("｜"):     # 表格行里的全角竖线
            ln = ln.replace("｜", "|")
        if _split(ln) is not None:           # 表格行：去掉加粗记号，<br> 留着（格子里换行）
            ln = re.sub(r"\*\*(.+?)\*\*", r"\1", ln)
        else:
            ln = re.sub(r"<br\s*/?>", "\n", ln, flags=re.I)
        lines.append(ln)
    s = "\n".join(lines)
    # \begin{aligned}…\end{aligned} 外面漏了 $$ 的补上
    for m in reversed(list(_ALIGNED_RE.finditer(s))):
        if not _in_math(s, m.start(), m.end()):
            s = s[:m.start()] + "$$" + m.group(0) + "$$" + s[m.end():]
    return s
