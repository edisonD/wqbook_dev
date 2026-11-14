"""框：新建、调整、删除、合并、拆开、选择。"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..services import splitter
from .batches import _page_row
from . import guard
from .deps import lib_db

router = APIRouter()


def _page_out(conn, pid: str) -> dict:
    p = conn.execute("SELECT * FROM pages WHERE id=?", (pid,)).fetchone()
    if p is None:
        raise HTTPException(404, "找不到这一页")
    return _page_row(p, conn)


def _call(fn, *args):
    try:
        return fn(*args)
    except KeyError:
        raise HTTPException(404, "找不到这个框或这一页")
    except splitter.BoxError as e:
        raise HTTPException(400, str(e))


class BoxIn(BaseModel):
    x: float
    y: float
    w: float
    h: float
    role: str = "question"


@router.post("/api/pages/{pid}/boxes")
def add_box(pid: str, body: BoxIn, conn: sqlite3.Connection = Depends(lib_db)):
    guard.page(conn, pid)
    _call(splitter.add_box, conn, pid, body.x, body.y, body.w, body.h, body.role)
    return _page_out(conn, pid)


class BoxUpdate(BaseModel):
    x: float | None = None
    y: float | None = None
    w: float | None = None
    h: float | None = None
    role: str | None = None
    grp: int | None = None        # 改归属：插图归到这一页的第几组（那道题）


@router.put("/api/boxes/{box_id}")
def update_box(box_id: str, body: BoxUpdate, conn: sqlite3.Connection = Depends(lib_db)):
    guard.box(conn, box_id)
    b = conn.execute("SELECT page_id FROM boxes WHERE id=?", (box_id,)).fetchone()
    if b is None:
        raise HTTPException(404, "找不到这个框")
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    _call(splitter.update_box, conn, box_id, fields)
    return _page_out(conn, b["page_id"])


@router.post("/api/boxes/{box_id}/delete")
def delete_box(box_id: str, conn: sqlite3.Connection = Depends(lib_db)):
    guard.box(conn, box_id)
    b = conn.execute("SELECT page_id FROM boxes WHERE id=?", (box_id,)).fetchone()
    if b is None:
        raise HTTPException(404, "找不到这个框")
    _call(splitter.delete_box, conn, box_id)
    return _page_out(conn, b["page_id"])


class SelectIn(BaseModel):
    selected: bool
    grp: int | None = None      # 不填表示整页


@router.post("/api/pages/{pid}/select")
def select(pid: str, body: SelectIn, conn: sqlite3.Connection = Depends(lib_db)):
    guard.page(conn, pid)
    if body.grp is None:
        _call(splitter.select_page, conn, pid, body.selected)
    else:
        _call(splitter.select_group, conn, pid, body.grp, body.selected)
    return _page_out(conn, pid)


class MergeIn(BaseModel):
    box_ids: list[str] = Field(min_length=2, max_length=50)


@router.post("/api/pages/{pid}/merge")
def merge(pid: str, body: MergeIn, conn: sqlite3.Connection = Depends(lib_db)):
    guard.page(conn, pid)
    _call(splitter.merge, conn, pid, body.box_ids)
    return _page_out(conn, pid)


class UngroupIn(BaseModel):
    grp: int


@router.post("/api/pages/{pid}/ungroup")
def ungroup(pid: str, body: UngroupIn, conn: sqlite3.Connection = Depends(lib_db)):
    guard.page(conn, pid)
    _call(splitter.ungroup, conn, pid, body.grp)
    return _page_out(conn, pid)
