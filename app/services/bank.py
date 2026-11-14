"""题库：查询、已掌握、删除（进回收站）、找回、清理、练习篮。

删除都是"伪删除"：只打标记，进回收站，随时能找回；在回收站里点"清理"才真正删掉（连同截图）。
- 删一道题：同时把选题页上这道题取消选中，两边一致；在选题页重新选上它也会自动找回
- 删一批上传：这一批和它的题都不再显示
"""
from datetime import date, timedelta

from ..core.files import FileStore
from ..core.grade import GRADE_NAMES, stage_of
from ..core.timeutil import now_iso
from ..db.conn import tx
from . import importer
from .recognizer import question_row
from .taxonomy import question_kps

DATE_EXPR = "COALESCE(b.homework_date, substr(b.created_at, 1, 10))"
# 题归哪个孩子、哪个年级：题自己设过归属就用自己的（''=未指定），没设过跟上传记录走
CHILD_EXPR = "(CASE WHEN q.owner IS NULL THEN b.child_id ELSE NULLIF(q.owner, '') END)"
GRADE_EXPR = "(CASE WHEN q.owner IS NULL THEN b.grade ELSE q.owner_grade END)"
TERM_EXPR = "(CASE WHEN q.owner IS NULL THEN b.term ELSE q.owner_term END)"
# 错题还是习题：题自己改过就用自己的，没改过跟上传记录走
PURPOSE_EXPR = "COALESCE(q.purpose, b.purpose)"
# 上传时填的备注（直接录入、导入题目包那些看不见的上传记录，备注是程序写的，不算）
NOTE_EXPR = "(CASE WHEN b.origin IN ('manual','import') THEN '' ELSE b.note END)"
PAPERS_EXPR = ("(SELECT COUNT(DISTINCT i.paper_id) FROM paper_items i JOIN papers pp ON pp.id=i.paper_id"
               " WHERE i.question_id=q.id AND pp.deleted_at IS NULL)")


def term_range(which: str, today: date | None = None) -> tuple[str, str] | None:
    """本学期 / 上学期的日期范围（上学期 9 月～次年 1 月，下学期 2～8 月）。"""
    t = today or date.today()
    if t.month >= 9:
        cur = (date(t.year, 9, 1), date(t.year + 1, 1, 31))
    elif t.month == 1:
        cur = (date(t.year - 1, 9, 1), date(t.year, 1, 31))
    else:
        cur = (date(t.year, 2, 1), date(t.year, 8, 31))
    if which == "this_term":
        r = cur
    elif which == "last_term":
        prev_end = cur[0] - timedelta(days=1)
        # 上一个学期在 1 月 31 日或 8 月 31 日结束
        r = (date(prev_end.year - 1, 9, 1), prev_end) if prev_end.month == 1 else (date(prev_end.year, 2, 1), prev_end)
    else:
        return None
    return r[0].isoformat(), r[1].isoformat()


def _day(v) -> str:
    """YYYY-MM-DD，格式不对返回空。"""
    try:
        return date.fromisoformat(str(v or "")[:10]).isoformat()
    except ValueError:
        return ""


def date_range(f: dict, today: date | None = None) -> tuple[str, str] | None:
    """时间筛选 range：this_term 本学期 / last_term 上学期 / 某一天 2026-10-18 /
    一段日子 2026-10-01~2026-10-18（一头空着就不限那一头）。按作业日期算。"""
    v = str(f.get("range") or "").strip()
    if "~" in v or _day(v):
        a, _, b = v.partition("~") if "~" in v else (v, "", v)
        lo, hi = _day(a), _day(b)
        if not lo and not hi:
            return None
        lo, hi = lo or "0000-01-01", hi or "9999-12-31"
        return (lo, hi) if lo <= hi else (hi, lo)
    return term_range(v, today)


def _descendants(conn, node_id: str) -> list[str]:
    rows = conn.execute("WITH RECURSIVE d(id) AS (SELECT ? UNION ALL SELECT n.id FROM kp_nodes n JOIN d ON n.parent_id=d.id)"
                        " SELECT id FROM d", (node_id,)).fetchall()
    return [r[0] for r in rows]


NOKP = "q.status='done' AND NOT EXISTS (SELECT 1 FROM question_kps k WHERE k.question_id=q.id)"


def _where(conn, f: dict, with_kp: bool = True) -> tuple[str, list]:
    w = ["q.deleted_at IS NULL", "q.status <> 'pending'"]      # 题独立于上传记录：上传删了题照样在
    a: list = []
    if f.get("child_id") == "none":                 # 未指定孩子的题
        w.append(f"{CHILD_EXPR} IS NULL")
    elif f.get("child_id"):
        w.append(f"{CHILD_EXPR}=?")
        a.append(f["child_id"])
    if f.get("purpose") in ("wrong", "practice"):
        w.append(f"{PURPOSE_EXPR}=?")
        a.append(f["purpose"])
    for k in ("subject", "qtype"):
        if f.get(k):
            w.append(f"q.{k}=?")
            a.append(f[k])
    if f.get("grade"):
        try:
            g, t = str(f["grade"]).split("-")
            w.append(f"{GRADE_EXPR}=? AND {TERM_EXPR}=?")
            a += [int(g), t]
        except ValueError:
            pass
    r = date_range(f)
    if r:
        w.append(f"{DATE_EXPR} BETWEEN ? AND ?")
        a += list(r)
    if f.get("q"):
        w.append(f"(q.stem LIKE ? OR q.options LIKE ? OR {NOTE_EXPR} LIKE ?)")      # 上传时填的备注也搜
        a += [f"%{f['q']}%"] * 3
    # 两个互不相关的筛选：
    # 掌握（mastery）：""/None 全部，todo 待巩固，done 已掌握；
    # 要处理（flag）：review 要看一下（识别时程序打的提醒，保存修改或重新识别成功后消失），nokp 没挂知识点
    flag = f.get("flag") or ""
    if flag == "review":
        w.append("q.review=1")
    elif flag == "nokp":
        w.append(NOKP)
    mastery = "done" if flag == "mastered" else f.get("mastery")      # flag=mastered 是旧链接的写法
    if mastery == "done":
        w.append("q.mastered_at IS NOT NULL")
    elif mastery == "todo" or (mastery is None and not f.get("with_mastered")):   # 后者：旧的调用方式
        w.append("q.mastered_at IS NULL")
    if with_kp and f.get("kp"):
        ids = _descendants(conn, f["kp"])
        w.append("EXISTS (SELECT 1 FROM question_kps k WHERE k.question_id=q.id AND k.node_id IN (%s))"
                 % ",".join("?" * len(ids)))
        a += ids
    return " AND ".join(w), a


def _grade_label(grade, term) -> str:
    if grade is None:
        return ""
    return GRADE_NAMES.get(grade, stage_of(grade)) + (term or "")


def list_questions(conn, f: dict, offset: int = 0, limit: int = 30) -> dict:
    where, args = _where(conn, f)
    total = conn.execute(f"SELECT COUNT(*) FROM questions q JOIN batches b ON b.id=q.batch_id WHERE {where}",
                         args).fetchone()[0]
    d = "ASC" if f.get("dir") == "asc" else "DESC"
    order = {"created": f"q.created_at {d}, q.sort", "updated": f"q.updated_at {d}, q.sort",
             "papers": f"paper_n {d}, day DESC, q.sort"}.get(f.get("sort") or "", f"day {d}, b.id {d}, q.sort")
    rows = conn.execute(
        f"SELECT q.*, {DATE_EXPR} AS day, {GRADE_EXPR} AS grade, {TERM_EXPR} AS term, {CHILD_EXPR} AS child_id,"
        f" {PURPOSE_EXPR} AS eff_purpose, {PAPERS_EXPR} AS paper_n, {NOTE_EXPR} AS bnote,"
        " (SELECT COUNT(*) FROM pages p2 WHERE p2.batch_id=q.batch_id AND p2.sort < p.sort) AS page_idx"
        f" FROM questions q JOIN batches b ON b.id=q.batch_id JOIN pages p ON p.id=q.page_id WHERE {where}"
        f" ORDER BY {order} LIMIT ? OFFSET ?", args + [limit, offset]).fetchall()
    basket = {r[0] for r in conn.execute("SELECT question_id FROM basket WHERE child_id=?", (f.get("child_id") or "",))}
    items = []
    for r in rows:
        d = question_row(r)
        d.update(day=r["day"], grade_label=_grade_label(r["grade"], r["term"]), page_idx=r["page_idx"],
                 kps=question_kps(conn, r["id"]), in_basket=r["id"] in basket, purpose=r["eff_purpose"],
                 child_id=r["child_id"] or "", papers=r["paper_n"], note=r["bnote"] or "")
        items.append(d)
    return {"items": items, "total": total, "offset": offset, "has_more": offset + len(items) < total}


def facets(conn, f: dict) -> dict:
    """筛选项里可选的值（只列出现有题目用到的）。"""
    base = dict(f)
    for k in ("subject", "qtype", "grade", "sort", "dir"):
        base.pop(k, None)
    where, args = _where(conn, base)
    q = f"FROM questions q JOIN batches b ON b.id=q.batch_id WHERE {where}"
    subjects = [r[0] for r in conn.execute(f"SELECT DISTINCT q.subject {q} AND q.subject<>'' ORDER BY 1", args)]
    qtypes = [r[0] for r in conn.execute(f"SELECT DISTINCT q.qtype {q} AND q.qtype<>'' ORDER BY 1", args)]
    grades = [{"value": f"{r[0]}-{r[1]}", "label": _grade_label(r[0], r[1])} for r in conn.execute(
        f"SELECT DISTINCT {GRADE_EXPR}, {TERM_EXPR} {q} AND {GRADE_EXPR} IS NOT NULL ORDER BY 1 DESC, 2 DESC",
        args)]
    return {"subjects": subjects, "qtypes": qtypes, "grades": grades, "counts": filter_counts(conn, f)}


def filter_counts(conn, f: dict) -> dict:
    """筛选按钮上的题数：掌握的三项按当前"要处理"筛选算；要处理的两项按当前"掌握"筛选算；其他条件照旧。"""
    def n(extra: dict) -> int:
        g = {k: v for k, v in f.items() if k not in ("sort", "dir", "mastery", "flag", "with_mastered")}
        g.update(extra)
        w, a = _where(conn, g)
        return conn.execute(f"SELECT COUNT(*) FROM questions q JOIN batches b ON b.id=q.batch_id WHERE {w}",
                            a).fetchone()[0]
    flag = f.get("flag") if f.get("flag") in ("review", "nokp") else ""
    mastery = f.get("mastery") or ""
    return {"all": n({"mastery": "", "flag": flag}), "todo": n({"mastery": "todo", "flag": flag}),
            "done": n({"mastery": "done", "flag": flag}),
            "review": n({"mastery": mastery, "flag": "review"}), "nokp": n({"mastery": mastery, "flag": "nokp"})}


def kp_tree(conn, tax_id: str, f: dict) -> list[dict]:
    """图谱树，每个节点带题数（含下级）。只返回有题的分支。"""
    where, args = _where(conn, f, with_kp=False)
    links = conn.execute(f"SELECT k.question_id, k.node_id FROM question_kps k JOIN questions q ON q.id=k.question_id"
                         f" JOIN batches b ON b.id=q.batch_id WHERE k.tax_id=? AND {where}", [tax_id] + args).fetchall()
    rows = conn.execute("SELECT id, parent_id, name, disabled_at FROM kp_nodes WHERE tax_id=? ORDER BY sort", (tax_id,)).fetchall()
    by = {r["id"]: {"id": r["id"], "name": r["name"] + ("（已停用）" if r["disabled_at"] else ""), "count": 0, "children": []}
          for r in rows}
    parent = {r["id"]: r["parent_id"] for r in rows}
    # 每个节点的题数 = 挂在它或它下级上的不同题目数（一道题挂了同一分支的两个点，只算一次）
    seen: dict = {}
    for qid, nid in links:
        cur = nid
        while cur in by:
            key = (cur, qid)
            if key not in seen:
                seen[key] = 1
                by[cur]["count"] += 1
            cur = parent.get(cur)
    roots = []
    for r in rows:
        node = by[r["id"]]
        if not node["count"]:
            continue
        (by[r["parent_id"]]["children"] if r["parent_id"] in by else roots).append(node)
    return roots


# ---------- 已掌握、删除、找回、清理 ----------

def set_mastered(conn, qids: list[str], mastered: bool) -> int:
    now = now_iso()
    n = 0
    for qid in qids:
        n += conn.execute("UPDATE questions SET mastered_at=?, updated_at=? WHERE id=? AND deleted_at IS NULL",
                          (now if mastered else None, now, qid)).rowcount
    if mastered:
        conn.execute("DELETE FROM basket WHERE question_id IN (%s)" % ",".join("?" * len(qids)), qids)
    return n


def delete_questions(conn, qids: list[str]) -> int:
    """进回收站，并在选题页上取消选中。"""
    now = now_iso()
    n = 0
    with tx(conn):
        for qid in qids:
            q = conn.execute("SELECT page_id, grp FROM questions WHERE id=? AND deleted_at IS NULL", (qid,)).fetchone()
            if q is None:
                continue
            conn.execute("UPDATE questions SET deleted_at=?, updated_at=? WHERE id=?", (now, now, qid))
            conn.execute("UPDATE boxes SET selected=0 WHERE page_id=? AND grp=?", (q["page_id"], q["grp"]))
            conn.execute("DELETE FROM basket WHERE question_id=?", (qid,))
            n += 1
    return n


def restore_questions(conn, qids: list[str]) -> int:
    now = now_iso()
    n = 0
    with tx(conn):
        for qid in qids:
            q = conn.execute("SELECT page_id, grp FROM questions WHERE id=? AND deleted_at IS NOT NULL",
                             (qid,)).fetchone()
            if q is None:
                continue
            conn.execute("UPDATE questions SET deleted_at=NULL, updated_at=? WHERE id=?", (now, qid))
            conn.execute("UPDATE boxes SET selected=1 WHERE page_id=? AND grp=? AND role IN ('question','figure')",
                         (q["page_id"], q["grp"]))
            n += 1
    return n


def delete_batch(conn, bid: str, with_questions: bool = False) -> int:
    """上传记录进回收站。题默认留在题库；with_questions 时这批的题一起进回收站（找回上传记录时一起回来）。"""
    now = now_iso()
    n = 0
    with tx(conn):
        conn.execute("UPDATE batches SET deleted_at=?, updated_at=? WHERE id=?", (now, now, bid))
        if with_questions:
            ids = [r[0] for r in conn.execute("SELECT id FROM questions WHERE batch_id=? AND deleted_at IS NULL",
                                              (bid,))]
            for qid in ids:
                conn.execute("UPDATE questions SET deleted_at=?, updated_at=? WHERE id=?", (now, now, qid))
                conn.execute("DELETE FROM basket WHERE question_id=?", (qid,))
            n = len(ids)
    return n


def restore_batch(conn, bid: str) -> None:
    b = conn.execute("SELECT deleted_at FROM batches WHERE id=? AND purged_at IS NULL", (bid,)).fetchone()
    if not b or not b["deleted_at"]:
        return
    now = now_iso()
    with tx(conn):
        # 和上传记录同时删的题（删除时间相同）一起找回
        conn.execute("UPDATE questions SET deleted_at=NULL, updated_at=? WHERE batch_id=? AND deleted_at=?",
                     (now, bid, b["deleted_at"]))
        conn.execute("UPDATE batches SET deleted_at=NULL, updated_at=? WHERE id=?", (now, bid))


TRASH_BATCH = "b.deleted_at IS NOT NULL AND b.purged_at IS NULL"


def trash_batches(conn, offset: int = 0, limit: int = 30) -> list[dict]:
    """回收站里的上传记录（分页，最近删的在前）。"""
    return [{"id": r["id"], "day": r["day"], "child_id": r["child_id"], "page_count": r["page_count"],
             "questions": r["nq"], "with_questions": r["nq_del"], "deleted_at": r["deleted_at"],
             "purpose": r["purpose"]}
            for r in conn.execute(f"SELECT b.*, {DATE_EXPR} AS day,"
                                  " (SELECT COUNT(*) FROM questions q WHERE q.batch_id=b.id AND q.deleted_at IS NULL) AS nq,"
                                  " (SELECT COUNT(*) FROM questions q WHERE q.batch_id=b.id AND q.deleted_at=b.deleted_at) AS nq_del"
                                  f" FROM batches b WHERE {TRASH_BATCH} ORDER BY b.deleted_at DESC, b.id LIMIT ? OFFSET ?",
                                  (limit, offset))]


def trash_questions(conn, offset: int = 0, limit: int = 30) -> list[dict]:
    """回收站里的题（分页，最近删的在前）。"""
    from . import joins
    qs, tails = [], {}
    for r in conn.execute(f"SELECT q.*, {DATE_EXPR} AS day FROM questions q JOIN batches b ON b.id=q.batch_id"
                          " WHERE q.deleted_at IS NOT NULL ORDER BY q.deleted_at DESC, q.id LIMIT ? OFFSET ?",
                          (limit, offset)):
        d = question_row(r)
        if r["batch_id"] not in tails:
            tails[r["batch_id"]] = joins.maps(conn, r["batch_id"])[1]
        # 跨页合并时并进别的题的那一段：拆开时会自动找回
        d.update(day=r["day"], deleted_at=r["deleted_at"], merged=(r["page_id"], r["grp"]) in tails[r["batch_id"]])
        qs.append(d)
    return qs


def older_than(conn, days: int) -> dict:
    """回收站里删除超过 days 天的东西的 id。"""
    from datetime import datetime, timedelta
    cut = (datetime.now() - timedelta(days=days)).replace(microsecond=0).isoformat()
    q = lambda sql: [r[0] for r in conn.execute(sql, (cut,))]
    return {"batch_ids": q(f"SELECT b.id FROM batches b WHERE {TRASH_BATCH} AND b.deleted_at < ?"),
            "question_ids": q("SELECT id FROM questions WHERE deleted_at IS NOT NULL AND deleted_at < ?"),
            "paper_ids": q("SELECT id FROM papers WHERE deleted_at IS NOT NULL AND deleted_at < ?")}


def purge(conn, files: FileStore, batch_ids: list[str] | None = None, question_ids: list[str] | None = None,
          everything: bool = False) -> dict:
    """真正删除回收站里的东西。只删已经在回收站里的。
    题先删（连同截图、插图）；上传记录删照片和处理过程，题库里还在的题保留。"""
    if everything:
        batch_ids = [r[0] for r in conn.execute(f"SELECT b.id FROM batches b WHERE {TRASH_BATCH}")]
        question_ids = [r[0] for r in conn.execute("SELECT id FROM questions WHERE deleted_at IS NOT NULL")]
    nb = nq = 0
    hashes = []
    with tx(conn):
        for qid in question_ids or []:
            q = conn.execute("SELECT image_hash FROM questions WHERE id=? AND deleted_at IS NOT NULL", (qid,)).fetchone()
            if q is None:
                continue
            if q["image_hash"]:
                hashes.append(q["image_hash"])
            hashes += [r[0] for r in conn.execute("SELECT hash FROM question_figures WHERE question_id=?", (qid,))]
            conn.execute("UPDATE boxes SET question_id=NULL WHERE question_id=?", (qid,))
            for t in ("question_kps", "basket", "paper_items", "question_figures"):
                conn.execute(f"DELETE FROM {t} WHERE question_id=?", (qid,))
            conn.execute("DELETE FROM questions WHERE id=?", (qid,))
            nq += 1
    importer.gc_files(conn, files, hashes)
    for bid in batch_ids or []:
        if conn.execute(f"SELECT 1 FROM batches b WHERE b.id=? AND {TRASH_BATCH}", (bid,)).fetchone():
            importer.purge_batch(conn, files, bid)
            nb += 1
    importer.drop_empty_shells(conn)
    return {"batches": nb, "questions": nq}


def unassigned_count(conn) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM questions q JOIN batches b ON b.id=q.batch_id WHERE"
                        f" q.deleted_at IS NULL AND q.status <> 'pending' AND {CHILD_EXPR} IS NULL").fetchone()[0]


def set_owner(conn, qids: list[str], child_id: str) -> int:
    """改归属：和上传记录的孩子一样就恢复"跟上传记录走"；否则记在题上，年级按新孩子和作业日期重新算。"""
    n = 0
    with tx(conn):
        for qid in qids:
            r = conn.execute(f"SELECT q.id, b.child_id, {DATE_EXPR} AS day FROM questions q JOIN batches b"
                             " ON b.id=q.batch_id WHERE q.id=? AND q.deleted_at IS NULL", (qid,)).fetchone()
            if r is None:
                continue
            if child_id and child_id == r["child_id"]:
                conn.execute("UPDATE questions SET owner=NULL, owner_grade=NULL, owner_term='' WHERE id=?", (qid,))
            else:
                g, t = importer.batch_grade(conn, child_id, r["day"]) if child_id else (None, "")
                conn.execute("UPDATE questions SET owner=?, owner_grade=?, owner_term=? WHERE id=?",
                             (child_id, g, t or "", qid))
            conn.execute("DELETE FROM basket WHERE question_id=?", (qid,))
            n += 1
    return n


def set_purpose(conn, qids: list[str], purpose: str) -> int:
    """单独把题改成错题或习题。和上传记录一样就恢复"跟上传记录走"。"""
    if purpose not in ("wrong", "practice"):
        raise ValueError("只能是错题或习题")
    n = 0
    with tx(conn):
        for qid in qids:
            r = conn.execute("SELECT b.purpose FROM questions q JOIN batches b ON b.id=q.batch_id"
                             " WHERE q.id=? AND q.deleted_at IS NULL", (qid,)).fetchone()
            if r is None:
                continue
            conn.execute("UPDATE questions SET purpose=? WHERE id=?", (None if purpose == r["purpose"] else purpose, qid))
            n += 1
    return n


def trash_counts(conn) -> dict:
    return {"papers": conn.execute("SELECT COUNT(*) FROM papers WHERE deleted_at IS NOT NULL").fetchone()[0],
            "batches": conn.execute(f"SELECT COUNT(*) FROM batches b WHERE {TRASH_BATCH}").fetchone()[0],
            "questions": conn.execute("SELECT COUNT(*) FROM questions WHERE deleted_at IS NOT NULL").fetchone()[0]}


# ---------- 练习篮 ----------

def basket(conn, child_id: str) -> list[dict]:
    out = []
    for r in conn.execute(f"SELECT q.*, {DATE_EXPR} AS day FROM basket k JOIN questions q ON q.id=k.question_id"
                          " JOIN batches b ON b.id=q.batch_id WHERE k.child_id=? AND q.deleted_at IS NULL"
                          " ORDER BY k.sort, k.added_at", (child_id or "",)):
        d = question_row(r)
        d.update(day=r["day"], kps=question_kps(conn, r["id"]))
        out.append(d)
    return out


def basket_add(conn, child_id: str, qids: list[str]) -> int:
    """加入练习篮，排在最后。"""
    now = now_iso()
    n = 0
    nxt = conn.execute("SELECT COALESCE(MAX(sort), -1) + 1 FROM basket WHERE child_id=?", (child_id or "",)).fetchone()[0]
    for qid in qids:
        ok = conn.execute("SELECT 1 FROM questions WHERE id=? AND deleted_at IS NULL", (qid,)).fetchone()
        if ok:
            k = conn.execute("INSERT OR IGNORE INTO basket(child_id, question_id, added_at, sort) VALUES (?,?,?,?)",
                             (child_id or "", qid, now, nxt + n)).rowcount
            n += k
    return n


def basket_order(conn, child_id: str, qids: list[str]) -> None:
    """按给的顺序重排练习篮（拖动排序后保存）。没列到的题排在后面，顺序不变。"""
    have = [r[0] for r in conn.execute("SELECT question_id FROM basket WHERE child_id=? ORDER BY sort, added_at",
                                       (child_id or "",))]
    order = [q for q in dict.fromkeys(qids) if q in set(have)] + [q for q in have if q not in set(qids)]
    with tx(conn):
        for i, q in enumerate(order):
            conn.execute("UPDATE basket SET sort=? WHERE child_id=? AND question_id=?", (i, child_id or "", q))


def basket_remove(conn, child_id: str, qids: list[str] | None) -> None:
    if qids is None:
        conn.execute("DELETE FROM basket WHERE child_id=?", (child_id or "",))
    else:
        for qid in qids:
            conn.execute("DELETE FROM basket WHERE child_id=? AND question_id=?", (child_id or "", qid))


def basket_count(conn, child_id: str) -> int:
    return conn.execute("SELECT COUNT(*) FROM basket k JOIN questions q ON q.id=k.question_id"
                        " WHERE k.child_id=? AND q.deleted_at IS NULL",
                        (child_id or "",)).fetchone()[0]
