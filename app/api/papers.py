"""练习卷：生成、修改、预览、下载、删除。"""
import sqlite3
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..core.timeutil import now_iso
from ..papers import service as P
from ..papers.render import norm_layout
from ..recog.prompt import SUBJECTS
from ..services import importer
from ..tasks import queue
from .deps import app_db, lib_db

router = APIRouter()


def _enqueue(conn, aconn, pid: str) -> None:
    p = P.get_row(conn, pid)
    if p["task_id"]:
        t = aconn.execute("SELECT status FROM tasks WHERE id=?", (p["task_id"],)).fetchone()
        if t and t["status"] in ("queued", "running"):
            raise HTTPException(409, "正在生成，请稍等")
    n = conn.execute("SELECT COUNT(*) FROM paper_items WHERE paper_id=?", (pid,)).fetchone()[0]
    tid = queue.enqueue(aconn, "paper.render", {"paper_id": pid}, title="生成练习卷", timeout_s=120 + 3 * n)
    conn.execute("UPDATE papers SET task_id=?, status='rendering', error='' WHERE id=?", (tid, pid))


def _get(conn, pid):
    try:
        return P.get_row(conn, pid)
    except KeyError:
        raise HTTPException(404, "找不到这张卷子")


@router.get("/api/papers")
def list_papers(child_id: str = "", offset: int = 0, limit: int = 30, sort: str = "", dir: str = "", range: str = "",
                conn: sqlite3.Connection = Depends(lib_db)):
    """range：按生成日期筛（和题库一样的写法：本学期、某一天、一段日子）。"""
    return P.list_papers(conn, child_id, offset, max(1, min(limit, 100)), sort, dir, range)


@router.get("/api/papers/defaults")
def defaults(aconn: sqlite3.Connection = Depends(app_db)):
    return {"layout": P.last_layout(aconn), "subjects": SUBJECTS}


class CreateIn(BaseModel):
    child_id: str = ""
    question_ids: list[str] | None = Field(default=None, max_length=200)   # 不给就用练习篮
    title: str = Field(default="", max_length=60)
    subject: str = ""
    grade: int | None = None
    term: str = ""
    layout: dict | None = None


@router.post("/api/papers")
def create(body: CreateIn, conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    qids = body.question_ids
    if qids is None:
        qids = [r[0] for r in conn.execute("SELECT question_id FROM basket WHERE child_id=? ORDER BY sort, added_at",
                                           (body.child_id or "",))]
    if body.subject and body.subject not in SUBJECTS:
        raise HTTPException(400, "学科不对")
    try:
        pid = P.create(conn, aconn, body.child_id, qids, body.title, body.subject, body.grade, body.term, body.layout)
    except P.PaperError as e:
        raise HTTPException(400, str(e))
    _enqueue(conn, aconn, pid)
    return {"id": pid}


@router.get("/api/papers/{pid}")
def get_paper(pid: str, conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    _get(conn, pid)
    d = P.detail(conn, pid)
    d["task"] = None
    if d["task_id"]:
        t = aconn.execute("SELECT status, progress, message, error FROM tasks WHERE id=?", (d["task_id"],)).fetchone()
        if t:
            d["task"] = dict(t)
            if t["status"] in ("failed", "canceled") and d["status"] == "rendering":
                conn.execute("UPDATE papers SET status='failed', error=? WHERE id=?",
                             (t["error"] or "生成失败", pid))
                d["status"], d["error"] = "failed", t["error"] or "生成失败"
    return d


class UpdateIn(BaseModel):
    title: str | None = Field(default=None, max_length=60)
    subject: str | None = None
    grade: int | None = None
    term: str | None = None
    layout: dict | None = None


@router.put("/api/papers/{pid}")
def update(pid: str, body: UpdateIn, conn: sqlite3.Connection = Depends(lib_db),
           aconn: sqlite3.Connection = Depends(app_db)):
    _get(conn, pid)
    f = {k: getattr(body, k) for k in body.model_fields_set}
    if "subject" in f and f["subject"] not in SUBJECTS + [""]:
        raise HTTPException(400, "学科不对")
    if "term" in f and f["term"] not in ("", "上", "下", None):
        raise HTTPException(400, "学期不对")
    try:
        P.update(conn, pid, f)
    except P.PaperError as e:
        raise HTTPException(400, str(e))
    if "layout" in f:
        P.remember_layout(aconn, norm_layout(f["layout"]))
    return P.detail(conn, pid)


class ItemIn(BaseModel):
    question_id: str
    mode: str = ""


class ItemsIn(BaseModel):
    items: list[ItemIn] = Field(max_length=200)


@router.put("/api/papers/{pid}/items")
def set_items(pid: str, body: ItemsIn, conn: sqlite3.Connection = Depends(lib_db)):
    _get(conn, pid)
    try:
        P.set_items(conn, pid, [i.model_dump() for i in body.items])
    except P.PaperError as e:
        raise HTTPException(400, str(e))
    return P.detail(conn, pid)


class AddIn(BaseModel):
    question_ids: list[str] = Field(max_length=200)


@router.post("/api/papers/{pid}/add")
def add(pid: str, body: AddIn, conn: sqlite3.Connection = Depends(lib_db)):
    _get(conn, pid)
    return {"n": P.add_questions(conn, pid, body.question_ids)}


@router.post("/api/papers/{pid}/render")
def render(pid: str, conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    _get(conn, pid)
    _enqueue(conn, aconn, pid)
    return {"started": True}


@router.get("/api/papers/{pid}/pdf")
def pdf(pid: str, v: int | None = None, download: bool = False, conn: sqlite3.Connection = Depends(lib_db)):
    p = _get(conn, pid)
    try:
        path, ver = P.pdf_path(conn, importer.main_files(), pid, v)
    except KeyError:
        raise HTTPException(404, "还没有生成 PDF")
    name = f"{p['title']}-{p['code']}-v{ver['version']}.pdf"
    disp = "attachment" if download else "inline"
    return FileResponse(path, media_type="application/pdf",
                        headers={"Content-Disposition": f"{disp}; filename*=UTF-8''{quote(name)}",
                                 "Cache-Control": "private, max-age=31536000, immutable"})


@router.get("/api/papers/{pid}/page/{n}.png")
def page_png(pid: str, n: int, v: int | None = None, conn: sqlite3.Connection = Depends(lib_db)):
    _get(conn, pid)
    try:
        path = P.page_png(conn, importer.main_files(), pid, n, v)
    except KeyError:
        raise HTTPException(404, "没有这一页")
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=31536000, immutable"})


@router.post("/api/papers/{pid}/delete")
def delete(pid: str, conn: sqlite3.Connection = Depends(lib_db)):
    _get(conn, pid)
    P.delete(conn, pid)
    return {"ok": True}


@router.post("/api/papers/{pid}/restore")
def restore(pid: str, conn: sqlite3.Connection = Depends(lib_db)):
    _get(conn, pid)
    P.restore(conn, pid)
    return {"ok": True}


class OverrideIn(BaseModel):
    stem: str | None = Field(default=None, max_length=5000)   # 空（null）：恢复用题库里的文字
    options: list[str] | None = None


@router.put("/api/papers/{pid}/items/{qid}/override")
def set_override(pid: str, qid: str, body: OverrideIn, conn: sqlite3.Connection = Depends(lib_db)):
    """只在这张卷子上改某道题的文字（删减一些信息），不改题库里的题。改完要重新生成。"""
    _get(conn, pid)
    try:
        P.set_override(conn, pid, qid, body.stem, body.options)
    except P.PaperError as e:
        raise HTTPException(400, str(e))
    return P.detail(conn, pid)
