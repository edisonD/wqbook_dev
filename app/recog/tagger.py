"""给题目挂知识点：把题目文字和候选知识点发给模型（只发文字），让它挑最贴切的几个。

- 只用和题目同学科、学段相符、并且打开了的图谱；课本目录只取题目年级前后各一个学期的章节
- 候选列表按层级缩进写：上级只当标题写一次，不编号；能选的才编号，模型只回编号
- 列表放在提示词前面、题目放后面：同一套图谱每道题前面都一样，模型平台能缓存，更便宜
- 候选太长（超过 LIST_BUDGET 字）时分两步：
  1. 先挑大类（最多 5 个），顺便让模型写一句“这题考什么”；大类按“谁大拆谁”切，各大类大小差不多，不要求同一层
  2. 在挑中的大类里挑具体知识点；再按文字相似度从全部候选里补几个，防止大类挑漏
- 没有层次可用（只有一层的几百个标签，或者某一层特别宽）、或者第 2 步还是太长：分块各挑几个入围，最后再挑一次
"""
import json
import math
import re
from collections import Counter

LIST_BUDGET = 6000     # 一次列表最多多少字（中文大约一字一个 token）
GROUP_TARGET = 60      # 大类切到大约这么多个
MAX_GROUPS = 80
MAX_PICK = 3
MAX_GROUP_PICK = 5
LEX_EXTRA = 10         # 按文字相似度补进第 2 步的候选个数

SYSTEM = "你是经验丰富的中小学教研员，负责给题目标注知识点。你只输出 JSON，不输出其他内容。"

USER = """下面先给一份{what}列表，后面是一道{subject}题。请从列表里挑出和这道题最相关的 {n} 个以内（最相关的排前面）。
列表按层级缩进，【】里是上级分类，只帮你理解位置，不能选；只能选带编号的，用编号回答。
如果列表里没有合适的（比如题目超出了这个学段或年级，或者根本不是这个学科），picks 给空列表，并在 reason 里用一句话说明原因。

{what}列表：
{items}

题目（{qtype}）：
{stem}{extra}

只输出 JSON：{fmt}"""

FMT = '{{"picks": [编号, ...], "reason": ""}}'
FMT_GROUP = '{{"picks": [编号, ...], "focus": "用一句话说这道题考什么", "reason": ""}}'

RETRY = "\n\n上一次的回复格式不对。只输出一行 JSON，例如 {\"picks\": [3, 7], \"reason\": \"\"}，不要解释。"

SUBJECT_ASK = """下面这道题是哪个学科的？只能从这些里选一个：{subjects}。看不出来就回答空字符串。

题目：
{stem}

只输出 JSON：{{"subject": ""}}"""


def term_index(grade: int, term: str) -> int:
    return grade * 2 + (1 if term == "下" else 0)


def candidates(conn, tax: dict, grade: int | None, term: str) -> list:
    """这套图谱里可选的最细一级节点。课本目录按年级筛。"""
    rows = conn.execute("SELECT id, name, path, grade, term, note, parent_id, depth FROM kp_nodes"
                        " WHERE tax_id=? AND is_leaf=1 AND disabled_at IS NULL ORDER BY sort", (tax["id"],)).fetchall()
    if tax["kind"] == "textbook" and grade:
        me = term_index(grade, term or "上")
        near = [r for r in rows if r["grade"] and abs(term_index(r["grade"], r["term"] or "上") - me) <= 1]
        if near:
            rows = near
    return rows


class Tree:
    """一套图谱的全部节点，用来找上级、按层分组、写缩进列表。"""

    def __init__(self, conn, tax_id: str):
        rows = conn.execute("SELECT id, parent_id, name, note, depth, sort FROM kp_nodes WHERE tax_id=? ORDER BY sort",
                            (tax_id,)).fetchall()
        self.nodes = {r["id"]: r for r in rows}
        self.order = {r["id"]: i for i, r in enumerate(rows)}
        roots = [r for r in rows if r["parent_id"] not in self.nodes]
        # 只有一个总根（比如“小学数学目录知识点树”）时，它不写进列表
        self.skip = {roots[0]["id"]} if len(roots) == 1 else set()

    def chain(self, nid: str) -> list[str]:
        """从顶上到 nid 的节点编号（含 nid，不含总根）。"""
        out, cur, seen = [], self.nodes.get(nid), set()
        while cur is not None and cur["id"] not in seen:
            seen.add(cur["id"])
            if cur["id"] not in self.skip:
                out.append(cur["id"])
            cur = self.nodes.get(cur["parent_id"])
        return out[::-1]

    def text(self, nid: str) -> str:
        r = self.nodes[nid]
        return r["name"] + (f"（{r['note'][:30]}）" if r["note"] else "")

    def outline(self, ids: list[str]) -> str:
        """缩进列表：ids 编号 1、2、3……，它们的上级只当标题写一次。ids 要按图谱顺序。"""
        lines, prev = [], []
        for n, nid in enumerate(ids, start=1):
            ch = self.chain(nid)
            heads = ch[:-1]
            k = 0
            while k < len(heads) and k < len(prev) and heads[k] == prev[k]:
                k += 1
            for lvl in range(k, len(heads)):
                lines.append("  " * lvl + f"【{self.nodes[heads[lvl]]['name']}】")
            lines.append("  " * len(heads) + f"{n}. {self.text(nid)}")
            prev = heads
        return "\n".join(lines)

    def sort(self, ids) -> list[str]:
        return sorted(set(ids), key=lambda x: self.order.get(x, 0))

    def groups(self, leaves: list[str]) -> list[tuple[str, list[str]]] | None:
        """把候选切成大类：从顶层开始，每次把最大的那类拆成下一级，切到 GROUP_TARGET 个左右。
        各类可以在不同层。顶层就已经超过 MAX_GROUPS（比如只有一层的标签）返回 None。"""
        def under(gid, leaf):          # leaf 在 gid 下面的那个直接下级
            ch = self.chain(leaf)
            i = ch.index(gid) if gid in ch else -1
            return ch[i + 1] if 0 <= i < len(ch) - 1 else leaf

        top: dict[str, list[str]] = {}
        for leaf in leaves:
            ch = self.chain(leaf)
            top.setdefault(ch[0] if ch else leaf, []).append(leaf)
        if len(top) > MAX_GROUPS:
            return None
        groups = list(top.items())
        stuck: set[str] = set()
        while len(groups) < GROUP_TARGET:
            big = [(len(m), i) for i, (g, m) in enumerate(groups) if len(m) > 1 and g not in stuck]
            if not big:
                break
            _, i = max(big)
            gid, members = groups[i]
            sub: dict[str, list[str]] = {}
            for leaf in members:
                sub.setdefault(under(gid, leaf), []).append(leaf)
            if len(sub) <= 1 or len(groups) - 1 + len(sub) > MAX_GROUPS:
                stuck.add(gid)
                continue
            groups[i:i + 1] = list(sub.items())
        return groups


def chunks(tree: Tree, ids: list[str], budget: int = LIST_BUDGET) -> list[list[str]]:
    """按图谱顺序切块，每块的缩进列表不超过 budget 字。"""
    out, cur, size = [], [], 0
    for nid in ids:
        n = len(tree.text(nid)) + 8
        if cur and size + n > budget:
            out.append(cur)
            cur, size = [], 0
        cur.append(nid)
        size += n
    if cur:
        out.append(cur)
    return out


def fits(tree: Tree, ids: list[str]) -> bool:
    return len(tree.outline(ids)) <= LIST_BUDGET


# ---------- 文字相似度（本地算，不调接口）：用来给第 2 步补漏 ----------

def _grams(s: str) -> set[str]:
    s = re.sub(r"\$[^$]*\$", " ", s or "")
    out = set()
    for run in re.findall(r"[一-鿿]+", s):
        out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


def similar(tree: Tree, ids: list[str], text: str, k: int = LEX_EXTRA) -> list[str]:
    """ids 里和 text 字面最像的 k 个（两个字一组比对，少见的词分量重）。一个都不像就不给。"""
    q = _grams(text)
    if not q or not ids:
        return []
    g = {nid: _grams(tree.text(nid)) for nid in ids}
    df = Counter(x for s in g.values() for x in s)
    n = len(ids)
    score = {nid: sum(math.log(1 + n / df[x]) for x in s & q) / math.sqrt(1 + len(s)) for nid, s in g.items()}
    best = sorted((v, nid) for nid, v in score.items() if v > 0)[::-1]
    top = best[0][0] if best else 0
    return [nid for v, nid in best[:k] if v >= top * 0.4]      # 比最像的差太多的不要


# ---------- 提示词和回复 ----------

def question_text(q) -> tuple[str, str]:
    """(题干, 选项那几行)。"""
    try:
        opts = json.loads(q["options"] or "[]")
    except Exception:
        opts = []
    o = "；".join(str(x) for x in opts if str(x).strip())[:300]
    return (q["stem"] or "").strip()[:1500], (f"\n选项：{o}" if o else "")


def build_prompt(subject: str, qtype: str, stem: str, items: str, what: str, n: int = MAX_PICK,
                 extra: str = "", group: bool = False) -> str:
    return USER.format(subject=subject or "", qtype=qtype or "题目", stem=stem, what=what, items=items, n=n,
                       extra=extra, fmt=(FMT_GROUP if group else FMT).format())


def field(text: str, key: str) -> str:
    for m in re.finditer(r"\{[^{}]*\}", text or "", re.S):
        try:
            d = json.loads(m.group(0))
        except Exception:
            continue
        if isinstance(d, dict) and d.get(key):
            return str(d[key]).strip()[:100]
    return ""


def parse_reply(text: str, count: int, limit: int = MAX_PICK) -> tuple[list[int], str] | None:
    """返回 (0 开始的下标列表, 没挑的原因)；完全解析不了返回 None。"""
    t = (text or "").strip()
    reason = ""
    for m in re.finditer(r"\{[^{}]*\}", t, re.S):
        try:
            d = json.loads(m.group(0))
        except Exception:
            continue
        if isinstance(d, dict):
            v = d.get("picks", d.get("codes", d.get("ids")))
            reason = str(d.get("reason") or d.get("note") or "").strip()[:200]
            if isinstance(v, list):
                return _norm(v, count, limit), reason
            if v in (None, "") and reason:
                return [], reason
    picks = parse_picks(t, count, limit)
    return None if picks is None else (picks, "")


def _norm(nums, count, limit=MAX_PICK) -> list[int]:
    out = []
    for x in nums:
        m = re.match(r"\s*(\d+)", str(x))       # 也接受 "12. 某某知识点" 这种写法
        if not m:
            continue
        i = int(m.group(1)) - 1
        if 0 <= i < count and i not in out:
            out.append(i)
    return out[:limit]


def parse_picks(text: str, count: int, limit: int = MAX_PICK) -> list[int] | None:
    """宽松解析，只要编号。返回 0 开始的下标列表；完全解析不了返回 None。"""
    t = (text or "").strip()
    m = re.search(r"\{.*\}", t, re.S)
    nums = None
    if m:
        try:
            d = json.loads(m.group(0))
            v = d.get("picks", d.get("codes", d.get("ids")))
            if isinstance(v, list):
                nums = v
        except Exception:
            nums = None
    if nums is None:
        m = re.search(r"\[([\d\s,，、]*)\]", t)
        if m:
            nums = re.findall(r"\d+", m.group(1))
        elif re.fullmatch(r"[\d\s,，、。.]+", t) and t:     # 只回了几个数字
            nums = re.findall(r"\d+", t)
        else:
            return None
    return _norm(nums, count, limit)
