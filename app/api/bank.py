"""题库、回收站、练习篮。"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..services import bank, importer
from .deps import app_db, lib_db, require_password

router = APIRouter()


def _filters(child_id, subject, qtype, grade, range_, q, kp, flag, with_mastered, purpose="", sort="",
             dir_="", mastery: str | None = "") -> dict:
    return {"child_id": child_id, "subject": subject, "qtype": qtype, "grade": grade, "range": range_,
            "q": (q or "").strip()[:50], "kp": kp, "flag": flag, "with_mastered": with_mastered,
            "purpose": purpose, "sort": sort, "dir": dir_,
            "mastery": mastery if mastery in ("", "todo", "done") else ""}       # 默认显示全部


@router.get("/api/bank")
def list_bank(child_id: str = "", subject: str = "", qtype: str = "", grade: str = "", range: str = "",
              q: str = "", kp: str = "", flag: str = "", with_mastered: bool = False, purpose: str = "",
              sort: str = "", dir: str = "", mastery: str = "", offset: int = 0, limit: int = 30,
              conn: sqlite3.Connection = Depends(lib_db)):
    f = _filters(child_id, subject, qtype, grade, range, q, kp, flag, with_mastered, purpose, sort, dir, mastery)
    res = bank.list_questions(conn, f, max(0, offset), max(1, min(limit, 100)))
    if offset == 0:
        res["facets"] = bank.facets(conn, f)
        res["trash"] = bank.trash_counts(conn)
        res["basket"] = bank.basket_count(conn, child_id)
        res["unassigned"] = bank.unassigned_count(conn)
    return res


@router.get("/api/bank/kp_tree")
def bank_kp_tree(tax_id: str, child_id: str = "", subject: str = "", qtype: str = "", grade: str = "",
                 range: str = "", q: str = "", flag: str = "", with_mastered: bool = False, purpose: str = "",
                 mastery: str = "", conn: sqlite3.Connection = Depends(lib_db)):
    f = _filters(child_id, subject, qtype, grade, range, q, "", flag, with_mastered, purpose, mastery=mastery)
    return {"tree": bank.kp_tree(conn, tax_id, f)}


class OwnerIn(BaseModel):
    question_ids: list[str] = Field(max_length=500)
    child_id: str = ""            # 空：未指定


@router.post("/api/bank/owner")
def set_owner(body: OwnerIn, conn: sqlite3.Connection = Depends(lib_db)):
    """改题目归属哪个孩子（或未指定）。"""
    if body.child_id and not conn.execute("SELECT 1 FROM children WHERE id=?", (body.child_id,)).fetchone():
        raise HTTPException(400, "找不到这个孩子")
    return {"n": bank.set_owner(conn, body.question_ids, body.child_id)}


class PurposeIn(BaseModel):
    question_ids: list[str] = Field(max_length=500)
    purpose: str                  # wrong 错题 / practice 习题


@router.post("/api/bank/purpose")
def set_purpose(body: PurposeIn, conn: sqlite3.Connection = Depends(lib_db)):
    """单独把题改成错题或习题（习题做错了记为错题；误标成错题的改回习题）。"""
    try:
        return {"n": bank.set_purpose(conn, body.question_ids, body.purpose)}
    except ValueError as e:
        raise HTTPException(400, str(e))


class IdsIn(BaseModel):
    question_ids: list[str] = Field(default_factory=list, max_length=500)


class MasterIn(IdsIn):
    mastered: bool = True


@router.post("/api/bank/mastered")
def mastered(body: MasterIn, conn: sqlite3.Connection = Depends(lib_db)):
    return {"n": bank.set_mastered(conn, body.question_ids, body.mastered)}


@router.post("/api/bank/delete")
def delete_questions(body: IdsIn, conn: sqlite3.Connection = Depends(lib_db)):
    return {"n": bank.delete_questions(conn, body.question_ids)}


# ---------- 回收站 ----------

@router.get("/api/trash/counts")
def get_trash_counts(conn: sqlite3.Connection = Depends(lib_db)):
    """回收站里各有多少（上传记录、练习页顶部的入口显示数字用）。"""
    return bank.trash_counts(conn)


@router.get("/api/trash")
def get_trash(section: str = "", offset: int = 0, limit: int = 30,
              conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    """回收站分页。不给 section：三类各返回第一页加总数；给了 section（batches/questions/papers）：只返回那一类的这一页。"""
    from ..core import settings
    from ..papers import service as P
    offset, limit = max(0, offset), max(1, min(limit, 100))
    fetch = {"batches": bank.trash_batches, "questions": bank.trash_questions, "papers": P.trash}
    counts = bank.trash_counts(conn)
    if section:
        if section not in fetch:
            raise HTTPException(400, "没有这一类")
        return {"items": fetch[section](conn, offset, limit), "total": counts[section]}
    days = settings.get(aconn, "trash.keep_days")
    old = bank.older_than(conn, days)
    return {**{k: f(conn, 0, limit) for k, f in fetch.items()}, "counts": counts, "keep_days": days,
            "old_count": sum(len(v) for v in old.values())}


class TrashIn(BaseModel):
    paper_ids: list[str] = Field(default_factory=list, max_length=500)
    batch_ids: list[str] = Field(default_factory=list, max_length=500)
    question_ids: list[str] = Field(default_factory=list, max_length=2000)
    all: bool = False
    older_than_days: int | None = Field(default=None, ge=1, le=3650)   # 只清理删除超过这么多天的
    section: str = ""                 # 清空某一类：batches 上传记录 / questions 题目 / papers 练习卷
    password: str | None = None       # 彻底删除（清理回收站）要输入登录密码


@router.post("/api/trash/restore")
def restore(body: TrashIn, conn: sqlite3.Connection = Depends(lib_db)):
    from ..papers import service as P
    for pid in body.paper_ids:
        P.restore(conn, pid)
    for bid in body.batch_ids:
        bank.restore_batch(conn, bid)
    n = bank.restore_questions(conn, body.question_ids)
    return {"batches": len(body.batch_ids), "questions": n}


@router.post("/api/trash/purge")
def purge(body: TrashIn, request: Request, conn: sqlite3.Connection = Depends(lib_db),
          aconn: sqlite3.Connection = Depends(app_db)):
    """彻底删除回收站里的东西，不能找回。全部清理、清空某一类、清理 N 天前的：一次删很多，要输入登录密码；
    单条或勾选的几条：页面上确认一下就行。"""
    from ..papers import service as P
    if body.all or body.section or body.older_than_days:
        require_password(aconn, request, body.password)
    if body.section:
        q = {"batches": f"SELECT b.id FROM batches b WHERE {bank.TRASH_BATCH}",
             "questions": "SELECT id FROM questions WHERE deleted_at IS NOT NULL",
             "papers": "SELECT id FROM papers WHERE deleted_at IS NOT NULL"}.get(body.section)
        if q is None:
            raise HTTPException(400, "没有这一类")
        ids = [r[0] for r in conn.execute(q)]
        body.batch_ids, body.question_ids, body.paper_ids = [], [], []
        setattr(body, {"batches": "batch_ids", "questions": "question_ids", "papers": "paper_ids"}[body.section], ids)
        body.all = False
        if not ids:
            raise HTTPException(400, "这一类是空的")
    elif body.older_than_days:
        old = bank.older_than(conn, body.older_than_days)
        body.batch_ids, body.question_ids, body.paper_ids = old["batch_ids"], old["question_ids"], old["paper_ids"]
        body.all = False
    elif not (body.all or body.batch_ids or body.question_ids or body.paper_ids):
        raise HTTPException(400, "没有选择要清理的内容")
    # 刚删进回收站、后台任务（处理、切题、识别）还没停下的，先别清理，免得删到一半的照片被任务用到
    bids = [r[0] for r in conn.execute(f"SELECT b.id FROM batches b WHERE {bank.TRASH_BATCH}")] if body.all \
        else body.batch_ids
    import time
    end = time.monotonic() + 10                  # 删除时已经请求停止，一般几秒内就停了，等一下
    for bid in bids:
        t = conn.execute("SELECT task_id FROM batches WHERE id=?", (bid,)).fetchone()
        while t and t["task_id"] and aconn.execute(
                "SELECT 1 FROM tasks WHERE id=? AND status IN ('queued','running')", (t["task_id"],)).fetchone():
            if time.monotonic() > end:
                raise HTTPException(409, "有刚删除的上传还在停止后台任务，请过一会儿再清理")
            time.sleep(0.5)
    pids = [r[0] for r in conn.execute("SELECT id FROM papers WHERE deleted_at IS NOT NULL")] if body.all \
        else body.paper_ids
    np = P.purge(conn, importer.main_files(), pids)
    return {**bank.purge(conn, importer.main_files(), body.batch_ids, body.question_ids, body.all), "papers": np}


# ---------- 练习篮 ----------

@router.get("/api/basket")
def get_basket(child_id: str = "", conn: sqlite3.Connection = Depends(lib_db)):
    return {"items": bank.basket(conn, child_id)}


class BasketIn(IdsIn):
    child_id: str = ""


@router.post("/api/basket/add")
def basket_add(body: BasketIn, conn: sqlite3.Connection = Depends(lib_db)):
    n = bank.basket_add(conn, body.child_id, body.question_ids)
    return {"n": n, "count": bank.basket_count(conn, body.child_id)}


class BasketOrderIn(BaseModel):
    child_id: str = ""
    question_ids: list[str] = Field(max_length=500)


@router.put("/api/basket/order")
def basket_order(body: BasketOrderIn, conn: sqlite3.Connection = Depends(lib_db)):
    bank.basket_order(conn, body.child_id, body.question_ids)
    return {"items": bank.basket(conn, body.child_id)}


@router.post("/api/basket/remove")
def basket_remove(body: BasketIn, conn: sqlite3.Connection = Depends(lib_db)):
    bank.basket_remove(conn, body.child_id, body.question_ids)
    return {"count": bank.basket_count(conn, body.child_id)}


@router.post("/api/basket/clear")
def basket_clear(body: BasketIn, conn: sqlite3.Connection = Depends(lib_db)):
    bank.basket_remove(conn, body.child_id, None)
    return {"count": 0}
