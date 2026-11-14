"""题目里的表格：认表格的规则、模型异常写法的整理、打印排版、单题出错不拖垮整张卷子。"""
from pathlib import Path

from app.core.mdtable import blocks, tidy


def test_blocks():
    t = ("看表填空。\n| 3吨=____千克 | 6000千克=____吨 |\n|:---|:-:|\n| 1千克=____克 | 8千米=____米 | 多余 |\n"
         "\n不是表格：a|b\n| x | $|y|$ |\n| p | q \\| r |\n| 只有一行 |")
    b = blocks(t)
    assert [k for k, _ in b] == ["text", "table", "text", "table"]
    t1 = b[1][1]
    assert t1["rows"] == [["3吨=____千克", "6000千克=____吨"], ["1千克=____克", "8千米=____米 | 多余"]]
    assert t1["aligns"] == ["left", "center"]
    assert b[2][1] == "\n不是表格：a|b"
    # 漏了分隔行、行首行尾都有竖线的也当表格；公式里的竖线、\| 不分列；最后一行列数不够补空格
    assert b[3][1]["rows"] == [["x", "$|y|$"], ["p", "q | r"], ["只有一行", ""]]
    # 表头全空的不要
    assert blocks("| | |\n|---|---|\n| a | b |")[0][1]["rows"] == [["a", "b"]]
    # 单独一行带竖线不是表格
    assert blocks("| a | b |") == [("text", "| a | b |")]


def test_tidy():
    assert tidy("```markdown\n｜a｜b｜\n｜c｜d｜\n```") == "|a|b|\n|c|d|"
    assert tidy("见<br>下") == "见\n下"
    assert tidy("| **甲** | 乙<br>丙 |") == "| 甲 | 乙<br>丙 |"
    assert tidy("<table><tr><th>物品</th><th>单价</th></tr><tr><td>铅<b>笔</b></td><td>2|3</td></tr></table>") == \
        "| 物品 | 单价 |\n|---|---|\n| 铅笔 | 2\\|3 |"
    assert tidy("\\begin{aligned} x&=1 \\end{aligned}") == "$$\\begin{aligned} x&=1 \\end{aligned}$$"
    assert tidy("$$\\begin{aligned} x&=1 \\end{aligned}$$") == "$$\\begin{aligned} x&=1 \\end{aligned}$$"


def test_parse_reply_tidies():
    from app.recog import prompt
    r = prompt.parse_reply('{"stem": "```\\n｜a｜b｜\\n｜c｜d｜\\n```", "options": [], "subject": "数学", "qtype": "填空题"}')
    assert r["stem"] == "|a|b|\n|c|d|"


def test_print_table_and_fallback(tmp_path):
    from app.papers import render as R
    good = R.Item(qid="a", no=1, qtype="填空题", stem="换算。\n| 3吨=____千克 | 6000千克=____吨 |\n|---|---|\n| 1千克=____克 | $x^2$ |",
                  options=[], mode="text")
    assert "#table(columns: (1fr, 1fr, )" in R.item_body(good, 80.0, R.norm_layout({}), 10.5)
    bad = R.Item(qid="b", no=2, qtype="计算题", stem="算一算 $}}$", options=["A. $\\left( x$"], mode="text")
    pdf, pages, _ = R.compile_pdf("测试", "", "T1", 1, [good, bad], R.norm_layout({}), Path(tmp_path))
    assert pdf[:4] == b"%PDF" and pages >= 1
    assert bad.safe and "第 2 题" in bad.warn and not good.safe


def test_table_lines_option():
    from app.papers import render as R
    it = R.Item(qid="a", no=1, qtype="", stem="| a | b |\n|---|---|\n| c | d |", options=[], mode="text")
    assert "stroke: none" in R.item_body(it, 80.0, R.norm_layout({"lines": "off"}), 10.5)
    assert "stroke: 0.5pt" in R.item_body(it, 80.0, R.norm_layout({}), 10.5)
    assert R.norm_layout({"lines": "x"})["lines"] == "on"
