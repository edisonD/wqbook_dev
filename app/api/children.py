import sqlite3
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..core.grade import grade_at
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from .deps import app_db, lib_db, require_password

router = APIRouter(prefix="/api/children")


def _row(r: sqlite3.Row) -> dict:
    g = grade_at(r["enroll_year"], date.today())
    return {"id": r["id"], "name": r["name"], "enroll_year": r["enroll_year"], "note": r["note"],
            "sort": r["sort"], "grade": g}


def _check_year(y: int | None) -> None:
    if y is None:
        return
    this = date.today().year
    if not (this - 20 <= y <= this + 6):
        raise HTTPException(400, f"入学年份应在 {this - 20} 到 {this + 6} 之间")


def default_child(conn) -> str:
    """默认孩子：设过就用设的；只有一个孩子就是他；否则没有（未指定）。"""
    r = conn.execute("SELECT value FROM meta WHERE key='default_child'").fetchone()
    if r and conn.execute("SELECT 1 FROM children WHERE id=?", (r[0],)).fetchone():
        return r[0]
    rows = conn.execute("SELECT id FROM children").fetchall()
    return rows[0][0] if len(rows) == 1 else ""


@router.post("/{cid}/default")
def set_default(cid: str, conn: sqlite3.Connection = Depends(lib_db)):
    if not conn.execute("SELECT 1 FROM children WHERE id=?", (cid,)).fetchone():
        raise HTTPException(404, "找不到这个孩子")
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('default_child', ?)", (cid,))
    return {"ok": True}


@router.get("")
def list_children(conn: sqlite3.Connection = Depends(lib_db)):
    rows = conn.execute("SELECT * FROM children ORDER BY sort, created_at").fetchall()
    return {"items": [_row(r) for r in rows], "default": default_child(conn)}


class ChildIn(BaseModel):
    name: str = Field(min_length=1, max_length=30)
    enroll_year: int | None = None
    note: str = Field(default="", max_length=200)


@router.post("")
def create_child(body: ChildIn, conn: sqlite3.Connection = Depends(lib_db)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "请填写名字")
    _check_year(body.enroll_year)
    if conn.execute("SELECT 1 FROM children WHERE name=?", (name,)).fetchone():
        raise HTTPException(409, "已经有同名的孩子了")
    cid = new_ulid()
    n = conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM children").fetchone()[0]
    now = now_iso()
    conn.execute("INSERT INTO children(id, name, enroll_year, note, sort, created_at, updated_at)"
                 " VALUES (?,?,?,?,?,?,?)", (cid, name, body.enroll_year, body.note.strip(), n, now, now))
    return _row(conn.execute("SELECT * FROM children WHERE id=?", (cid,)).fetchone())


@router.put("/{cid}")
def update_child(cid: str, body: ChildIn, conn: sqlite3.Connection = Depends(lib_db)):
    name = body.name.strip()
    if not name:
        raise HTTPException(400, "请填写名字")
    _check_year(body.enroll_year)
    if conn.execute("SELECT 1 FROM children WHERE name=? AND id<>?", (name, cid)).fetchone():
        raise HTTPException(409, "已经有同名的孩子了")
    cur = conn.execute("UPDATE children SET name=?, enroll_year=?, note=?, updated_at=? WHERE id=?",
                       (name, body.enroll_year, body.note.strip(), now_iso(), cid))
    if cur.rowcount == 0:
        raise HTTPException(404, "找不到这个孩子")
    return _row(conn.execute("SELECT * FROM children WHERE id=?", (cid,)).fetchone())


class DeleteIn(BaseModel):
    password: str


@router.post("/{cid}/delete")
def delete_child(cid: str, body: DeleteIn, request: Request,
                 conn: sqlite3.Connection = Depends(lib_db),
                 aconn: sqlite3.Connection = Depends(app_db)):
    require_password(aconn, request, body.password)
    # 还有关联数据时不能删（以后有了题目、练习等表，也要加到这里）
    from ..services import importer
    importer.drop_empty_shells(conn)
    from ..services.bank import CHILD_EXPR
    nq = conn.execute(f"SELECT COUNT(*) FROM questions q JOIN batches b ON b.id=q.batch_id WHERE {CHILD_EXPR}=?",
                      (cid,)).fetchone()[0]
    nb = conn.execute("SELECT COUNT(*) FROM batches WHERE child_id=? AND purged_at IS NULL", (cid,)).fetchone()[0]
    if nq or nb:
        parts = ([f"{nq} 道题"] if nq else []) + ([f"{nb} 次上传"] if nb else [])
        raise HTTPException(409, f"这个孩子名下还有{'和'.join(parts)}（包括回收站里的），"
                                 "请先删除并在回收站里彻底清理")
    cur = conn.execute("DELETE FROM children WHERE id=?", (cid,))
    if cur.rowcount == 0:
        raise HTTPException(404, "找不到这个孩子")
    return {"ok": True}
