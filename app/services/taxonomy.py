"""知识点图谱：导入（JSON 树或 TSV）、导出、查询。

一套图谱 = 一棵树。两种用法：
- 课本目录（textbook）：按年级、章节排，节点带年级学期，挂知识点时只看题目年级附近的章节
- 知识点（knowledge）：按知识体系排，不分年级

导入格式（都按 UTF-8）：
1. JSON 树：{"meta": {...}, "tree": [{"name", "id"/"code", "children": [...]}]}，或直接是节点列表
   - 只有一个根节点、名字像"xx树""xx目录"时自动去掉这一层
   - 名字形如"四年级上（人教版）"的节点，它和它下面的节点都记为四年级上
2. TSV：表头按名字识别——学科、学段、年级、一级..五级、一级编码..五级编码、说明；每行一条完整路径
"""
import csv
import io
import json
import re
import sqlite3

from ..core.grade import GRADE_NAMES
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..recog.prompt import SUBJECTS

LEVELS = ["一级", "二级", "三级", "四级", "五级", "六级"]
CN_NUM = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
GRADE_RE = re.compile(r"^\s*(?:([一二三四五六七八九])年级|高([一二三]))\s*([上下])?")
KINDS = {"textbook": "课本目录", "knowledge": "知识点"}
MAX_NODES = 20000


class TaxError(ValueError):
    pass


def parse_grade(name: str) -> tuple[int | None, str]:
    m = GRADE_RE.match(name or "")
    if not m:
        return None, ""
    g = CN_NUM[m.group(1)] if m.group(1) else 9 + CN_NUM[m.group(2)]
    return g, m.group(3) or ""


def clean_name(s: str) -> str:
    s = str(s or "").replace("　", " ").strip()
    s = re.sub(r"^[.\-·☆★\s]+", "", s)
    return re.sub(r"\s+", " ", s).strip()


def split_subject(s: str) -> tuple[str, str]:
    """"小学数学" -> ("数学", "小学")。"""
    s = (s or "").strip()
    stage = ""
    for st in ("小学", "初中", "高中"):
        if s.startswith(st):
            stage, s = st, s[len(st):]
    subject = next((x for x in SUBJECTS if x == s or (s and x in s)), s)
    return subject, stage


# ---------- 解析 ----------

def _flatten(roots: list, warnings: list) -> list[dict]:
    """树 -> 节点列表（父在前）。"""
    out: list[dict] = []
    seen_codes: set = set()
    auto = 0

    def walk(n, parent, depth, grade, term):
        nonlocal auto
        if not isinstance(n, dict):
            return
        name = clean_name(n.get("name") or n.get("title") or n.get("label"))
        if not name:
            warnings.append("有一个节点没有名字，已跳过")
            return
        g, t = parse_grade(name)
        if g:
            grade, term = g, t
        if n.get("grade"):
            g2, t2 = parse_grade(str(n["grade"]))
            if g2:
                grade, term = g2, t2
        code = str(n.get("code") or n.get("id") or "").strip()
        if not code or code in seen_codes:
            if code:
                warnings.append(f"编码重复：{code}（{name}），已自动换一个")
            auto += 1
            code = f"auto-{auto}"
            while code in seen_codes:
                auto += 1
                code = f"auto-{auto}"
        seen_codes.add(code)
        node = {"code": code, "name": name, "parent": parent["code"] if parent else None,
                "path": (parent["path"] + " / " if parent else "") + name, "depth": depth,
                "grade": grade, "term": term, "note": str(n.get("note") or n.get("说明") or "")[:500],
                "is_leaf": 0}
        out.append(node)
        if len(out) > MAX_NODES:
            raise TaxError(f"节点太多（超过 {MAX_NODES} 个）")
        kids = n.get("children") or []
        if not kids:
            node["is_leaf"] = 1
        for c in kids:
            walk(c, node, depth + 1, grade, term)

    for r in roots:
        walk(r, None, 1, None, "")
    return out


def parse_json(data: bytes) -> dict:
    try:
        d = json.loads(data.decode("utf-8-sig"))
    except Exception:
        raise TaxError("文件不是合法的 JSON")
    meta = {}
    if isinstance(d, dict):
        meta = d.get("meta") or {k: d.get(k) for k in ("name", "subject", "stage", "kind", "source", "description")}
        roots = d.get("tree") or d.get("nodes") or d.get("children") or []
    else:
        roots = d
    if not isinstance(roots, list) or not roots:
        raise TaxError("没找到树（tree / nodes）")
    # 只有一个根、名字像"xx树/目录"：去掉这一层
    if len(roots) == 1 and isinstance(roots[0], dict) and roots[0].get("children") and \
            re.search(r"(树|目录|图谱|体系)$", str(roots[0].get("name", ""))):
        roots = roots[0]["children"]
    warnings: list = []
    nodes = _flatten(roots, warnings)
    subject, stage = split_subject(str(meta.get("subject") or ""))
    if meta.get("stage"):
        stage = meta["stage"]
    kind = meta.get("kind") if meta.get("kind") in KINDS else (
        "textbook" if any(n["grade"] for n in nodes) else "knowledge")
    name = str(meta.get("name") or "").strip() or f"{stage}{subject}{KINDS[kind]}"
    return {"name": name, "subject": subject, "stage": stage, "kind": kind,
            "source": str(meta.get("source") or ""), "note": str(meta.get("description") or "")[:500],
            "nodes": nodes, "warnings": warnings}


def parse_tsv(data: bytes) -> dict:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("gb18030")
        except UnicodeDecodeError:
            raise TaxError("文件编码不认识，请存成 UTF-8")
    rows = list(csv.reader(io.StringIO(text), delimiter="\t"))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2:
        raise TaxError("TSV 里没有数据")
    head = [h.strip() for h in rows[0]]
    col = {h: i for i, h in enumerate(head)}
    levels = [lv for lv in LEVELS if lv in col]
    if not levels:
        raise TaxError("表头里至少要有“一级”")
    warnings: list = []
    by_key: dict = {}
    nodes: list = []
    subjects, stages = set(), set()
    auto = 0

    def cell(r, name):
        i = col.get(name)
        return r[i].strip() if i is not None and i < len(r) else ""

    for ln, r in enumerate(rows[1:], start=2):
        if cell(r, "学科"):
            subjects.add(cell(r, "学科"))
        if cell(r, "学段"):
            stages.add(cell(r, "学段"))
        grade, term = parse_grade(cell(r, "年级"))
        parent = None
        path_names = []
        names = [(clean_name(cell(r, lv)), cell(r, lv + "编码")) for lv in levels]
        last = max((i for i, (n, _) in enumerate(names) if n), default=-1)
        if last < 0:
            continue
        for i, (name, code) in enumerate(names[:last + 1]):
            if not name:
                warnings.append(f"第 {ln} 行：{levels[i]}是空的，但后面还有内容")
                break
            path_names.append(name)
            key = code or ("path:" + " / ".join(path_names))
            node = by_key.get(key)
            if node is None:
                if not code:
                    auto += 1
                    code = f"auto-{auto}"
                node = {"code": code, "name": name, "parent": parent["code"] if parent else None,
                        "path": " / ".join(path_names), "depth": i + 1, "grade": grade, "term": term,
                        "note": "", "is_leaf": 1}
                by_key[key] = node
                nodes.append(node)
            elif node["name"] != name:
                warnings.append(f"第 {ln} 行：编码 {code} 之前叫“{node['name']}”，这里叫“{name}”，按第一次的算")
            if parent:
                parent["is_leaf"] = 0
            parent = node
        if parent is not None and cell(r, "说明"):
            parent["note"] = cell(r, "说明")[:500]
    if not nodes:
        raise TaxError("TSV 里没有可用的行")
    subject, stage = split_subject(next(iter(subjects), ""))
    if len(stages) == 1:
        stage = next(iter(stages))
    kind = "textbook" if any(n["grade"] for n in nodes) else "knowledge"
    return {"name": f"{stage}{subject}{KINDS[kind]}", "subject": subject, "stage": stage, "kind": kind,
            "source": "", "note": "", "nodes": nodes, "warnings": warnings}


def parse_file(filename: str, data: bytes) -> dict:
    if len(data) > 20 * 1024 * 1024:
        raise TaxError("文件太大（超过 20MB）")
    if filename.lower().endswith(".json") or data.lstrip()[:1] in (b"{", b"["):
        return parse_json(data)
    return parse_tsv(data)


def summary(p: dict) -> dict:
    grades = sorted({(n["grade"], n["term"]) for n in p["nodes"] if n["grade"]})
    return {"name": p["name"], "subject": p["subject"], "stage": p["stage"], "kind": p["kind"],
            "source": p["source"], "nodes": len(p["nodes"]), "leaves": sum(n["is_leaf"] for n in p["nodes"]),
            "depth": max(n["depth"] for n in p["nodes"]),
            "grades": [GRADE_NAMES.get(g, str(g)) + t for g, t in grades],
            "warnings": p["warnings"][:50], "warning_count": len(p["warnings"]),
            "sample": [n["path"] for n in p["nodes"] if n["is_leaf"]][:8]}


# ---------- 写入 ----------

def _match_old(conn, tid: str, nodes: list[dict]) -> tuple[dict, list[str]]:
    """覆盖导入：新文件里每个点对应原来的哪个点（{文件里的编码: 原来的 id}），以及原来有、新文件里没有的点。
    写了编码的按编码对；没写编码的（auto-N，按行号编的，插一行就会错位）按完整路径对。
    程序里新建的点（app-…）原文件里本来就没有，不算“没有了”。"""
    old = conn.execute("SELECT id, code, path FROM kp_nodes WHERE tax_id=?", (tid,)).fetchall()
    by_code = {r["code"]: r["id"] for r in old if not r["code"].startswith("auto-")}
    by_path = {}
    for r in old:
        by_path.setdefault(r["path"], r["id"])
    used, match = set(), {}
    for nd in nodes:
        auto = nd["code"].startswith("auto-")
        nid = by_path.get(nd["path"]) if auto else by_code.get(nd["code"])
        if nid and nid not in used:
            match[nd["code"]] = nid
            used.add(nid)
    gone = [r["id"] for r in old if r["id"] not in used and not r["code"].startswith("app-")]
    return match, gone


def replace_preview(conn, tid: str, p: dict) -> dict:
    """覆盖导入前看影响：新增几个、原来的几个对上了、几个会停用（其中几个有题挂着）。"""
    match, gone = _match_old(conn, tid, p["nodes"])
    used = 0
    if gone:
        used = conn.execute(f"SELECT COUNT(DISTINCT node_id) FROM question_kps WHERE node_id IN ({','.join('?' * len(gone))})",
                            gone).fetchone()[0]
    return {"kept": len(match), "added": len(p["nodes"]) - len(match), "disabled": len(gone), "disabled_used": used}


def save(conn, p: dict, replace_id: str | None = None) -> str:
    """写入一套图谱。replace_id：覆盖这套（按编码对应，没写编码的按路径对应；新文件里没有的点停用、不删，
    题上挂的知识点不会断；覆盖前自动存一份旧版本）。"""
    from .taxedit import _refresh, snapshot
    now = now_iso()
    with tx(conn):
        gone = []
        if replace_id:
            t = conn.execute("SELECT * FROM taxonomies WHERE id=?", (replace_id,)).fetchone()
            if t is None:
                raise TaxError("找不到要覆盖的图谱")
            tid = replace_id
            snapshot(conn, tid, "覆盖导入前")
            conn.execute("UPDATE taxonomies SET name=?, subject=?, stage=?, kind=?, source=?, note=?, updated_at=?"
                         " WHERE id=?", (p["name"], p["subject"], p["stage"], p["kind"], p["source"], p["note"],
                                         now, tid))
            old, gone = _match_old(conn, tid, p["nodes"])
        else:
            tid = new_ulid()
            n = conn.execute("SELECT COUNT(*) FROM taxonomies").fetchone()[0]
            conn.execute("INSERT INTO taxonomies(id, name, subject, stage, kind, source, note, sort, created_at,"
                         " updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (tid, p["name"], p["subject"], p["stage"], p["kind"], p["source"], p["note"], n, now, now))
            old = {}
        ids: dict = {}
        for i, nd in enumerate(p["nodes"]):
            nid = old.pop(nd["code"], None)
            parent_id = ids.get(nd["parent"]) if nd["parent"] else None
            vals = (parent_id, nd["name"], nd["path"], nd["depth"], nd["is_leaf"], nd["grade"], nd["term"],
                    nd["note"], i)
            if nid:                      # 原来的点：按文件改，停用过的重新启用（以文件为准）
                conn.execute("UPDATE kp_nodes SET parent_id=?, name=?, path=?, depth=?, is_leaf=?, grade=?, term=?,"
                             " note=?, sort=?, disabled_at=NULL WHERE id=?", (*vals, nid))
            else:
                nid = new_ulid()
                code = nd["code"]
                if code.startswith("auto-") or conn.execute("SELECT 1 FROM kp_nodes WHERE tax_id=? AND code=?",
                                                            (tid, code)).fetchone():
                    code = "auto-" + nid         # 没写编码的：给个不会和停用的旧点重复的编码
                conn.execute("INSERT INTO kp_nodes(id, tax_id, code, parent_id, name, path, depth, is_leaf, grade,"
                             " term, note, sort) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", (nid, tid, code, *vals))
            ids[nd["code"]] = nid
        for nid in gone:                 # 新文件里没有的点：停用，不删（题上挂的照旧）
            conn.execute("UPDATE kp_nodes SET disabled_at=COALESCE(disabled_at, ?) WHERE id=?", (now, nid))
        if replace_id:
            # 程序里新建的点排到最后，上级被停用了的也跟着停用
            n = len(p["nodes"])
            for r in conn.execute("SELECT id, parent_id FROM kp_nodes WHERE tax_id=? AND code LIKE 'app-%' ORDER BY sort",
                                  (tid,)).fetchall():
                conn.execute("UPDATE kp_nodes SET sort=? WHERE id=?", (n, r["id"]))
                n += 1
            while conn.execute("UPDATE kp_nodes SET disabled_at=? WHERE tax_id=? AND disabled_at IS NULL AND parent_id IN"
                               " (SELECT id FROM kp_nodes WHERE disabled_at IS NOT NULL)", (now, tid)).rowcount:
                pass
            _refresh(conn, tid)
    return tid


def delete(conn, tid: str) -> None:
    with tx(conn):
        conn.execute("DELETE FROM question_kps WHERE tax_id=?", (tid,))
        conn.execute("DELETE FROM kp_nodes WHERE tax_id=?", (tid,))
        conn.execute("DELETE FROM kp_versions WHERE tax_id=?", (tid,))
        conn.execute("DELETE FROM taxonomies WHERE id=?", (tid,))


def export_tsv(conn, tid: str) -> str:
    t = conn.execute("SELECT * FROM taxonomies WHERE id=?", (tid,)).fetchone()
    if t is None:
        raise TaxError("找不到这套图谱")
    nodes = {r["id"]: r for r in conn.execute("SELECT * FROM kp_nodes WHERE tax_id=? ORDER BY sort", (tid,))}
    depth = max([r["depth"] for r in nodes.values()] or [1])
    depth = min(depth, len(LEVELS))
    head = ["学科", "学段", "年级"]
    for lv in LEVELS[:depth]:
        head += [lv, lv + "编码"]
    head.append("说明")
    buf = io.StringIO()
    w = csv.writer(buf, delimiter="\t", lineterminator="\n")
    w.writerow(head)
    for r in nodes.values():
        if not r["is_leaf"] or r["disabled_at"]:         # 停用的不导出（再导入时会被停用，不会丢）
            continue
        chain = []
        cur = r
        while cur is not None:
            chain.append(cur)
            cur = nodes.get(cur["parent_id"]) if cur["parent_id"] else None
        chain.reverse()
        row = [t["subject"], t["stage"], (GRADE_NAMES.get(r["grade"], "") + r["term"]) if r["grade"] else ""]
        for i in range(depth):
            if i < len(chain):
                c = chain[i]
                row += [c["name"], "" if c["code"].startswith("auto-") else c["code"]]
            else:
                row += ["", ""]
        row.append(r["note"])
        w.writerow(row)
    return buf.getvalue()


# ---------- 查询 ----------

def tax_row(conn, t: sqlite3.Row) -> dict:
    n = conn.execute("SELECT COUNT(*) n, SUM(is_leaf) leaves FROM kp_nodes WHERE tax_id=? AND disabled_at IS NULL",
                     (t["id"],)).fetchone()
    used = conn.execute("SELECT COUNT(DISTINCT question_id) FROM question_kps WHERE tax_id=?", (t["id"],)).fetchone()[0]
    return {"id": t["id"], "name": t["name"], "subject": t["subject"], "stage": t["stage"], "kind": t["kind"],
            "kind_label": KINDS.get(t["kind"], t["kind"]), "source": t["source"], "note": t["note"],
            "enabled": bool(t["enabled"]), "nodes": n["n"], "leaves": int(n["leaves"] or 0), "questions": used,
            "updated_at": t["updated_at"]}


def list_all(conn) -> list[dict]:
    return [tax_row(conn, t) for t in conn.execute("SELECT * FROM taxonomies ORDER BY sort, created_at")]


def tree(conn, tid: str, all_nodes: bool = False) -> list[dict]:
    """整棵树。all_nodes：连停用的也给（编辑页用），否则只给启用的。"""
    rows = conn.execute("SELECT id, parent_id, code, name, depth, is_leaf, grade, term, note, disabled_at FROM kp_nodes"
                        " WHERE tax_id=? ORDER BY sort", (tid,)).fetchall()
    out, by = [], {}
    for r in rows:
        if r["disabled_at"] and not all_nodes:
            continue
        by[r["id"]] = {"id": r["id"], "code": r["code"], "name": r["name"], "leaf": bool(r["is_leaf"]), "note": r["note"],
                       "disabled": bool(r["disabled_at"]), "children": []}
    if all_nodes:                      # 编辑页：每个点挂了几道题
        for nid, n in conn.execute("SELECT node_id, COUNT(*) FROM question_kps WHERE tax_id=? GROUP BY node_id", (tid,)):
            if nid in by:
                by[nid]["questions"] = n
    for r in rows:                     # 先建好所有点再挂上下级，不依赖顺序
        if r["id"] in by:
            (by[r["parent_id"]]["children"] if r["parent_id"] in by else out).append(by[r["id"]])
    return out


def search(conn, q: str, subject: str = "", limit: int = 30) -> list[dict]:
    q = (q or "").strip()
    if not q:
        return []
    args = [f"%{q}%", f"%{q}%"]
    sql = ("SELECT n.id, n.code, n.name, n.path, n.is_leaf, t.name tname, t.id tid FROM kp_nodes n"
           " JOIN taxonomies t ON t.id=n.tax_id WHERE (n.name LIKE ? OR n.code LIKE ?) AND n.disabled_at IS NULL")
    if subject:
        sql += " AND (t.subject=? OR t.subject='')"
        args.append(subject)
    sql += " ORDER BY n.is_leaf DESC, length(n.name) LIMIT ?"
    args.append(limit)
    return [{"id": r["id"], "code": r["code"], "name": r["name"], "path": r["path"], "leaf": bool(r["is_leaf"]),
             "tax_id": r["tid"], "tax_name": r["tname"]} for r in conn.execute(sql, args)]


def question_kps(conn, qid: str) -> list[dict]:
    return [{"id": r["id"], "code": r["code"], "name": r["name"], "path": r["path"], "tax_id": r["tax_id"],
             "tax_name": r["tname"], "kind": r["kind"], "source": r["source"], "disabled": bool(r["disabled_at"])}
            for r in conn.execute(
                "SELECT n.id, n.code, n.name, n.path, n.disabled_at, k.tax_id, k.source, t.name tname, t.kind FROM question_kps k"
                " JOIN kp_nodes n ON n.id=k.node_id JOIN taxonomies t ON t.id=k.tax_id"
                " WHERE k.question_id=? ORDER BY t.sort, n.sort", (qid,))]


def set_question_kps(conn, qid: str, node_ids: list[str]) -> list[dict]:
    """手动设置一道题的知识点（全部替换）。"""
    if conn.execute("SELECT 1 FROM questions WHERE id=?", (qid,)).fetchone() is None:
        raise KeyError(qid)
    now = now_iso()
    with tx(conn):
        conn.execute("DELETE FROM question_kps WHERE question_id=?", (qid,))
        for nid in dict.fromkeys(node_ids):
            r = conn.execute("SELECT tax_id FROM kp_nodes WHERE id=?", (nid,)).fetchone()
            if r is None:
                raise TaxError("知识点不存在")
            conn.execute("INSERT INTO question_kps(question_id, node_id, tax_id, source, created_at)"
                         " VALUES (?,?,?,'manual',?)", (qid, nid, r["tax_id"], now))
        conn.execute("UPDATE questions SET kp_edited=1, kp_status='done', updated_at=? WHERE id=?", (now, qid))
    return question_kps(conn, qid)
