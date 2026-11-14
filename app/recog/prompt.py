"""识别题目用的提示词和回复解析。

提示词写得尽量朴素、规则明确，换不同的模型也能照着输出同一种 JSON。
解析时宽松：去掉代码块标记，取第一个完整的 {...}；字段不合规范就纠正或留空。
"""
import json
import re

SUBJECTS = ["语文", "数学", "英语", "物理", "化学", "生物", "历史", "地理", "道德与法治", "科学", "其他"]
QTYPES = ["选择题", "填空题", "判断题", "计算题", "解答题", "应用题", "连线题", "阅读理解", "作文", "其他"]

SYSTEM = "你是一个严谨的试题录入员，负责把作业和试卷照片里的题目准确地抄成文字。你只输出 JSON，不输出任何其他内容。"

USER = """图片是从孩子的作业或试卷上截下来的一道题（有时带插图，可能有孩子的手写和老师的批改）。
请把这道题抄成文字，按下面的要求输出 JSON。

规则：
1. 抄不抄，只看是印刷的还是手写的，不看它是题目还是答案：
   - 印刷的内容全部照抄，包括作答用的格式：括号、横线、方框、圆圈、格子，以及它们之间印好的符号、文字和单位
     （> < = + − × ÷ 、“答：”“例：”、首字母提示、“厘米”这类）。作答格式也是题目的一部分。
   - 手写的内容一律不抄：孩子写的答案、草稿，老师的红笔批改、对勾叉号、分数。
   - 作答的地方去掉手写、留下空的格式。括号写成（　），横线写成 ____，方框写成 □，圆圈写成 ○。
   - 不要改格式：括号还是括号，横线还是横线，方框还是方框；个数、顺序、位置和原题一样，不合并、不省略。
   - 印刷的每一行都要抄，单独成行；哪怕这一行只有作答格式、几乎全是手写，也要把印刷的部分抄下来。
   - 分辨方法：印刷体字形整齐、笔画粗细一致、和题目是同一种字体；手写体歪斜、粗细不匀、大小不一。
   例子（左边是原图，右边是该抄成的样子）：
   - 括号里手写了答案的排序题“(2米)>(26分米)>(60厘米)>(5分米)” → “（　）>（　）>（　）>（　）”
   - “6 □ 8”，□里手写了“<” → “6 □ 8”；“（ 12 ）厘米” → “（　）厘米”
   - 组词“清（清水）（清风）” → “清（　）（　）”；英语“b_ _k”，空上手写了“oo” → “b_ _k”
   - 应用题最后一行“答：小明有 15 本书。”，“答：”是印刷的 → “答：____”
2. 去掉开头的题号（如“3.”“（2）”“第5题”），小题的序号（1）（2）要保留。
3. 数学、物理、化学的公式和符号用 LaTeX，行内写在 $...$ 里，例如 $\\frac{{3}}{{4}}$、$x^2$、$\\angle A$。
   作答格式（（　）、____、□、○）不要放进 $...$ 里。
4. 选择题的选项单独放进 options，每个选项一项，保留字母，例如 "A. 21"；不是选择题 options 为空列表。
   选项本身是图（看图选择，A、B、C 各是一个小图）时，图标记写在选项里，例如 ["A. [图2]", "B. [图3]", "C. [图4]"]；
   选项是“文字加图”时也写在一起，例如 "A. 从上面看 [图2]"。
5. 题中的插图不要描述内容，用 [图1]、[图2]……标出，并把 has_figure 设为 true。
   编号按整道题从上到下、从左到右的顺序：先是题干里的图，再接着是选项里的图。
   题干里的标记单独占一行，放在它在原题版面中的位置：一般在引用它的那段文字（如“如图”所在的整段）之后、选项或小题之前；
   图在文字右侧时，放在那段文字之后。绝不能插在一句话中间。{figure_hint}
   表格，以及排成几列的小题（口算、单位换算等）：用 Markdown 表格抄出来（第一行、分隔行、其余各行），
   作答格式照常写在格子里；不要用空格对齐，不要用 LaTeX 表格。例如：
   | 3吨=____千克 | 6000千克=____吨 |
   |---|---|
   | 1千克=____克 | 8千米=____米 |
   要上下对齐的算式（递等式、解方程的几步）用 $$\\begin{{aligned}} … \\end{{aligned}}$$，例如
   $$\\begin{{aligned}} 3x+5 &= 20 \\\\ x &= 5 \\end{{aligned}}$$
6. 看不清的字写 [?]，不要猜。整道题都看不清时 stem 为空字符串，unclear 设为 true。
7. 学科只能从这些里选：{subjects}。{subject_hint}
8. 题型只能从这些里选：{qtypes}。
9. 学段（stage）按题目内容判断：小学、初中、高中，拿不准就填最可能的那个。

只输出下面格式的 JSON：
{{"subject": "数学", "qtype": "选择题", "stage": "小学", "stem": "题干文字", "options": ["A. ...", "B. ..."], "has_figure": false, "unclear": false}}"""

RETRY = "上一次的回复不是合法的 JSON。请只输出一个 JSON 对象，不要解释，不要代码块标记。"


def user_prompt(subject: str = "", figures: int = 0, part: tuple[int, int] | None = None) -> str:
    hint = f"这批作业的学科是{subject}，subject 直接填“{subject}”。" if subject in SUBJECTS else ""
    if figures:
        fig = (f"\n   这张图里有 {figures} 张插图，按从上到下、从左到右的顺序编号。" if part else
               f"\n   这道题有 {figures} 张插图，按从上到下、从左到右的顺序编号。")
    else:
        fig = ""
    text = USER.format(subjects="、".join(SUBJECTS), qtypes="、".join(QTYPES), subject_hint=hint, figure_hint=fig)
    if part:
        # 跨页合并的题分段识别：告诉模型这只是一部分，免得它补全开头结尾，或者把半句话当成看不清
        k, n = part
        text += (f"\n\n注意：这张图只是一道题的第 {k} 段（共 {n} 段），这道题被拍在了几张照片上。"
                 "开头或结尾可能是半句话，照图上原样抄写，不要补全、不要猜前后的内容；半句话不算看不清。"
                 "题型、学科按能看到的判断，看不出来就留空。")
    return text


FIG_RE = re.compile(r"\[(图|表)\s*(\d*)\]")
OPT_LETTER = re.compile(r"^\s*([A-HＡ-Ｈ])(?:\s*[.．、:：]\s*|\s+|$)")       # 选项开头的字母


def _counter(counters: dict):
    def num(m):
        counters["n"] = counters.get("n", 0) + 1
        return f"[{m.group(1)}{counters['n']}]"
    return num


def number_option_figures(options: list[str], counters: dict) -> list[str]:
    """选项里的图标记接着题干的编号往下编；字母和图之间统一成 "A. [图2]"。"""
    out = []
    for o in options:
        o = FIG_RE.sub(_counter(counters), o)
        m = OPT_LETTER.match(o)
        if m and FIG_RE.search(o):
            o = f"{m.group(1)}. " + o[m.end():].strip()
        out.append(o)
    return out


def count_marks(stem: str, options: list[str]) -> int:
    """题干和选项里一共有几处图、表标记。"""
    return len(FIG_RE.findall(stem or "")) + sum(len(FIG_RE.findall(o or "")) for o in options or [])


def renumber(stem: str, options: list[str]) -> tuple[str, list[str]]:
    """按出现的先后（先题干、再选项）重新编号：[图1]、[图2]、[表3]……编号就是框出的第几张插图。"""
    counters = {"n": 0}
    return FIG_RE.sub(_counter(counters), stem or ""), [FIG_RE.sub(_counter(counters), o) for o in options or []]


def marker_numbers(texts: list[str]) -> list[int | None]:
    """依次列出这些文字里每个图、表标记写的编号（没写编号的是 None）。"""
    return [int(m.group(2)) if m.group(2) else None for t in texts for m in FIG_RE.finditer(t or "")]


def resolve_markers(numbers: list[int | None], n_figs: int) -> list[int | None]:
    """每个标记对应第几张插图（从 0 数）。[图n] 对应框出的第 n 张（框按阅读顺序编号，以人框的为准）；
    没写编号、编号重复或超出的，依次取下一张还没用过的图；图不够了是 None（这个标记没有图）。"""
    used, out = set(), [None] * len(numbers)
    # 先给编号写对的（在范围内、第一次出现）各自对上它的图，写错的标记不会挤掉别人的图
    for k, num in enumerate(numbers):
        if num and 1 <= num <= n_figs and (num - 1) not in used:
            out[k] = num - 1
            used.add(num - 1)
    # 再给剩下的依次分还没用过的图
    for k, num in enumerate(numbers):
        if out[k] is None:
            idx = next((i for i in range(n_figs) if i not in used), None)
            if idx is not None:
                used.add(idx)
            out[k] = idx
    return out


def place_figures(stem: str, counters: dict | None = None) -> str:
    """插图标记统一编号（按出现的先后，图和表共用一个序号），并保证单独占一行：
    夹在句子中间的，挪到这一行（这一段）的末尾之后。counters：接着之前的编号往下编（题干编完接着编选项里的）。"""
    counters = counters if counters is not None else {"n": 0}
    num = _counter(counters)

    out = []
    for line in stem.split("\n"):
        marks = [num(m) for m in FIG_RE.finditer(line)]
        rest = FIG_RE.sub("", line).rstrip()
        if marks and rest.strip():
            out.append(rest)
            out.extend(marks)
        elif marks:
            out.extend(marks)
        else:
            out.append(line)
    return "\n".join(out)


def ensure_option_figures(stem: str, options: list[str], figures: list) -> list[str]:
    """兜底：看图选择题，模型没在选项里标图、选项只剩字母（"A."、"B"）时，
    把排在最后的几张插图按顺序补给这些空选项。返回新的选项列表。"""
    have = count_marks(stem, options)
    empty = [i for i, o in enumerate(options) if not OPT_LETTER.sub("", o).strip() and OPT_LETTER.match(o)]
    if not empty or len(figures) - have < len(empty):
        return options
    first = len(figures) - len(empty) + 1          # 选项图在最后（阅读顺序：题干的图在前）
    out = list(options)
    for k, i in enumerate(empty):
        out[i] = f"{OPT_LETTER.match(options[i]).group(1)}. [图{first + k}]"
    return out


def ensure_figures(stem: str, figures: list[tuple[float, float]], options: list[str] | None = None) -> str:
    """兜底：模型漏标插图时，按插图在题目里的上下位置补上 [图n]。

    figures：每张插图中心在整道题里的相对位置 (x, y)，0~1，已按从上到下、从左到右排好。
    规则：插图放在"高度位置对应的那一行"之后——图在第 30% 高度，就放在约 30% 处那一行的后面；
    图在文字右侧（x > 0.55）时放在与它同高的那段文字之后；不会放进选项中间（遇到选项行就放在选项前）。
    """
    opt_marks = sum(len(FIG_RE.findall(o or "")) for o in options or [])
    have = len(FIG_RE.findall(stem)) + opt_marks
    if have >= len(figures):
        return stem
    figures = figures[:len(figures) - opt_marks]          # 选项里已经标了的那几张在最后，不往题干里补
    have = len(FIG_RE.findall(stem))
    lines = stem.split("\n") if stem else []
    opt = re.compile(r"^\s*[A-HＡ-Ｈ][.．、:：]")
    inserts: list[tuple[int, str]] = []
    for i, (x, y) in enumerate(figures[have:], start=have + 1):
        n = len(lines)
        k = min(n, max(1, round(y * n + (0.5 if x > 0.55 else 0)))) if n else 0
        # 落在选项中间：挪到第一个选项前
        first_opt = next((j for j, ln in enumerate(lines) if opt.match(ln)), None)
        if first_opt is not None and k > first_opt:
            k = first_opt
        inserts.append((k, f"[图{i}]"))
    for k, mark in sorted(inserts, key=lambda t: t[0], reverse=True):
        lines.insert(k, mark)
    return place_figures("\n".join(lines))


def _extract_json(text: str) -> dict | None:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*", "", t)
    t = re.sub(r"\s*```$", "", t)
    # 有些模型先输出思考过程，取最后一个能解析的完整对象
    starts = [m.start() for m in re.finditer(r"\{", t)]
    for s in starts:
        depth, in_str, esc = 0, False, False
        for i in range(s, len(t)):
            ch = t[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    chunk = t[s:i + 1]
                    for candidate in (_fix_backslashes(chunk), chunk):
                        try:
                            d = json.loads(candidate)
                        except Exception:
                            continue
                        if isinstance(d, dict) and ("stem" in d or "subject" in d):
                            return d
                    break
    return None


def _fix_backslashes(s: str) -> str:
    """模型常在 JSON 里把 LaTeX 的反斜杠只写一个（\\frac 写成 \frac）。
    \f、\t、\n 这些恰好是合法的转义，不处理就会悄悄变成换页符、制表符。
    规则：单个反斜杠后面跟两个以上英文字母（LaTeX 命令），或跟着不合法的转义字符，就补成两个。"""
    s = re.sub(r'(?<!\\)\\(?=[a-zA-Z]{2,})(?!u[0-9a-fA-F]{4})', r"\\\\", s)
    return re.sub(r'(?<!\\)\\(?![a-zA-Z"\\/])', r"\\\\", s)


def parse_reply(text: str, subject_hint: str = "") -> dict | None:
    """解析模型回复。返回规范化后的结果；完全解析不了返回 None。"""
    d = _extract_json(text or "")
    if d is None:
        return None
    subject = str(d.get("subject") or "").strip()
    if subject_hint in SUBJECTS:
        subject = subject_hint
    elif subject not in SUBJECTS:
        subject = next((s for s in SUBJECTS if s in subject), "")
    qtype = str(d.get("qtype") or d.get("type") or "").strip()
    if qtype not in QTYPES:
        qtype = next((q for q in QTYPES if q[:2] in qtype), "其他" if qtype else "")
    counters = {"n": 0}
    stem = d.get("stem")
    from ..core.mdtable import tidy           # 模型常见的异常写法（代码块标记、HTML 表格、全角竖线……）整理成标准写法
    stem = place_figures(tidy(stem).strip(), counters) if isinstance(stem, str) else ""
    opts = d.get("options")
    if isinstance(opts, str):
        opts = [o for o in re.split(r"\s*\n\s*", opts) if o]
    if not isinstance(opts, list):
        opts = []
    opts = number_option_figures([str(o).strip() for o in opts if str(o).strip()][:12], counters)
    return {
        "subject": subject,
        "qtype": qtype,
        "stem": stem[:5000],
        "options": opts,
        "has_figure": bool(d.get("has_figure")) or count_marks(stem, opts) > 0,
        "unclear": bool(d.get("unclear")) or not stem,
        "stage": next((s for s in ("小学", "初中", "高中") if s in str(d.get("stage") or "")), ""),
    }
