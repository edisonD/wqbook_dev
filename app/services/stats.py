"""统计：错题趋势、薄弱知识点、题型分布、掌握进度、练习记录。

口径：
- 题数按题库里的题算（没删除、已经识别过的），按作业日期归到哪天
- "错题""习题"按上传时选的用途分
- 已掌握的题算进总数；薄弱知识点只看还没掌握的
"""
from datetime import date, timedelta

from .bank import DATE_EXPR, PURPOSE_EXPR, _where

TREND_WEEKS = 12


def _base(conn, child_id: str, subject: str, range_: str, purpose: str = "") -> tuple[str, list]:
    return _where(conn, {"child_id": child_id, "subject": subject, "range": range_, "with_mastered": True,
                         "purpose": purpose}, with_kp=False)


def _count(conn, where: str, args: list, extra: str = "") -> int:
    return conn.execute(f"SELECT COUNT(*) FROM questions q JOIN batches b ON b.id=q.batch_id WHERE {where}{extra}",
                        args).fetchone()[0]


def summary(conn, child_id: str, today: date | None = None) -> dict:
    """首页的几个数字（不受筛选影响）。"""
    t = today or date.today()
    w, a = _base(conn, child_id, "", "")
    month = t.replace(day=1).isoformat()
    papers = conn.execute("SELECT COUNT(*) FROM papers WHERE deleted_at IS NULL" +
                          (" AND child_id=?" if child_id else ""), [child_id] if child_id else []).fetchone()[0]
    from .bank import unassigned_count
    return {"wrong": _count(conn, w, a, f" AND {PURPOSE_EXPR}='wrong'"),
            "practice": _count(conn, w, a, f" AND {PURPOSE_EXPR}='practice'"),
            "mastered": _count(conn, w, a, f" AND {PURPOSE_EXPR}='wrong' AND q.mastered_at IS NOT NULL"),
            "month_new": _count(conn, w, a + [month], f" AND {PURPOSE_EXPR}='wrong' AND {DATE_EXPR} >= ?"),
            "papers": papers,
            # 首页"待处理"
            "failed": _count(conn, w, a, " AND q.status='failed' AND q.page_id<>'detached'"),
            "review": _count(conn, w, a, " AND q.review=1 AND q.status='done'"),
            "unassigned": unassigned_count(conn)}


def default_tax(conn, subject: str = "") -> str:
    """默认看哪套图谱：有题挂上的、"知识点"类的优先，其次课本目录。"""
    rows = conn.execute(
        "SELECT t.id, t.kind, t.subject, (SELECT COUNT(*) FROM question_kps k WHERE k.tax_id=t.id) AS n"
        " FROM taxonomies t WHERE t.enabled=1 ORDER BY t.sort, t.created_at").fetchall()
    rows = [r for r in rows if not subject or not r["subject"] or r["subject"] == subject] or rows
    rows.sort(key=lambda r: (r["n"] == 0, r["kind"] != "knowledge"))
    return rows[0]["id"] if rows else ""


def weak_kps(conn, tax_id: str, w: str, a: list, depth: int = 0, count: str = "todo",
             limit: int = 10) -> tuple[list, int]:
    """题最多的知识点。
    depth：0 挂在哪个点就算哪个点（默认，一般就是最细的一级）；n 汇总到第 n 级——更细的点算到它第 n 级的上级里，
    分支本来就没有 n 级的，算到它自己最细的那一级。同一道题挂了同一个点下的几个小点，只算一次。
    count：todo 只算还没掌握的（默认）/ all 全部（含已掌握）。
    返回 (前 limit 个, 这套图谱最深几级)。"""
    nodes = {r["id"]: r for r in conn.execute("SELECT id, parent_id, name, path, depth, sort FROM kp_nodes WHERE tax_id=?",
                                              (tax_id,))}
    max_depth = max((r["depth"] for r in nodes.values()), default=0)
    links = conn.execute(f"SELECT k.node_id, q.id, q.mastered_at IS NULL AS todo FROM question_kps k"
                         f" JOIN questions q ON q.id=k.question_id JOIN batches b ON b.id=q.batch_id"
                         f" WHERE k.tax_id=? AND {w}" + (" AND q.mastered_at IS NULL" if count != "all" else ""),
                         [tax_id] + a).fetchall()
    up: dict = {}

    def bucket(nid):
        if nid not in up:
            cur = nid
            while depth and cur in nodes and nodes[cur]["depth"] > depth and nodes[cur]["parent_id"] in nodes:
                cur = nodes[cur]["parent_id"]
            up[nid] = cur
        return up[nid]

    qs: dict = {}
    todo: dict = {}
    for nid, qid, t in links:
        if nid not in nodes:
            continue
        b = bucket(nid)
        qs.setdefault(b, set()).add(qid)
        if t:
            todo.setdefault(b, set()).add(qid)
    top = sorted(qs, key=lambda b: (-len(qs[b]), nodes[b]["sort"]))[:limit]
    return ([{"id": b, "name": nodes[b]["name"], "path": nodes[b]["path"], "depth": nodes[b]["depth"],
              "n": len(qs[b]), "todo": len(todo.get(b, ())),
              "question_ids": sorted(todo.get(b, ()))[:100]}           # 加入练习篮只加还没掌握的
             for b in top], max_depth)


def full(conn, child_id: str, subject: str = "", range_: str = "", tax_id: str = "",
         today: date | None = None, purpose: str = "wrong", kp_depth: int = 0, kp_count: str = "todo") -> dict:
    """purpose：wrong 只看错题（默认）/ practice 只看习题 / 空 全部。"""
    t = today or date.today()
    w, a = _base(conn, child_id, subject, range_, purpose)
    total = _count(conn, w, a)
    mastered = _count(conn, w, a, " AND q.mastered_at IS NOT NULL")

    # 每周新增（最近 12 周；按作业日期，周一开始）
    start = t - timedelta(days=t.weekday()) - timedelta(weeks=TREND_WEEKS - 1)
    weeks = [{"start": (start + timedelta(weeks=i)).isoformat(), "n": 0} for i in range(TREND_WEEKS)]
    for r in conn.execute(f"SELECT {DATE_EXPR} AS day FROM questions q JOIN batches b ON b.id=q.batch_id"
                          f" WHERE {w} AND {DATE_EXPR} >= ?", a + [start.isoformat()]):
        try:
            i = (date.fromisoformat(r["day"]) - start).days // 7
        except (TypeError, ValueError):
            continue
        if 0 <= i < TREND_WEEKS:
            weeks[i]["n"] += 1

    def groups(col: str) -> list:
        return [{"name": r["k"] or "未定", "n": r["n"], "mastered": r["m"]} for r in conn.execute(
            f"SELECT q.{col} AS k, COUNT(*) AS n, SUM(q.mastered_at IS NOT NULL) AS m FROM questions q"
            f" JOIN batches b ON b.id=q.batch_id WHERE {w} GROUP BY q.{col} ORDER BY n DESC", a)]

    # 薄弱知识点
    tax_id = tax_id or default_tax(conn, subject)
    weak, max_depth = (weak_kps(conn, tax_id, w, a, kp_depth, kp_count) if tax_id else ([], 0))
    nokp = None                    # 没挂上这套图谱知识点的题（只算没掌握的时候，也只算没掌握的）
    if tax_id:
        nokp = conn.execute(f"SELECT COUNT(*) FROM questions q JOIN batches b ON b.id=q.batch_id WHERE {w}"
                            + ("" if kp_count == "all" else " AND q.mastered_at IS NULL") +
                            " AND NOT EXISTS (SELECT 1 FROM question_kps k"
                            " WHERE k.question_id=q.id AND k.tax_id=?)", a + [tax_id]).fetchone()[0]

    # 练习记录：卷子数、出现在多张卷子里的题
    pw, pa = "p.deleted_at IS NULL", []
    if child_id:
        pw += " AND p.child_id=?"
        pa.append(child_id)
    papers = conn.execute(f"SELECT COUNT(*) AS n, COALESCE(SUM(p.version), 0) AS v FROM papers p WHERE {pw}",
                          pa).fetchone()
    repeat = [{"id": r["id"], "stem": r["stem"], "image_hash": r["image_hash"], "times": r["c"],
               "mastered": bool(r["mastered_at"])}
              for r in conn.execute(
                  f"SELECT q.id, q.stem, q.image_hash, q.mastered_at, COUNT(DISTINCT i.paper_id) AS c"
                  f" FROM paper_items i JOIN papers p ON p.id=i.paper_id JOIN questions q ON q.id=i.question_id"
                  f" JOIN batches b ON b.id=q.batch_id WHERE {pw} AND {w} GROUP BY q.id HAVING c >= 2"
                  f" ORDER BY c DESC LIMIT 10", pa + a)]
    practiced = conn.execute(
        f"SELECT COUNT(DISTINCT q.id) FROM paper_items i JOIN papers p ON p.id=i.paper_id"
        f" JOIN questions q ON q.id=i.question_id JOIN batches b ON b.id=q.batch_id WHERE {pw} AND {w}",
        pa + a).fetchone()[0]

    return {"total": total, "mastered": mastered, "weeks": weeks,
            "qtypes": groups("qtype"), "subjects": groups("subject"),
            "tax_id": tax_id, "weak": weak, "nokp": nokp, "kp_max_depth": max_depth,
            "papers": {"count": papers["n"], "renders": papers["v"], "practiced": practiced, "repeat": repeat}}
