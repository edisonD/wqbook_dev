import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ..tasks import queue
from .deps import app_db

router = APIRouter(prefix="/api/tasks")

STATUSES = ("queued", "running", "done", "failed", "canceled")


def _row(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"], "type": r["type"], "title": r["title"], "status": r["status"],
        "progress": r["progress"], "message": r["message"], "error": r["error"],
        "attempts": r["attempts"], "created_at": r["created_at"], "started_at": r["started_at"],
        "finished_at": r["finished_at"], "cancel_requested": bool(r["cancel_requested"]),
        "result": json.loads(r["result"]) if r["result"] else None,
    }


@router.get("")
def list_tasks(status: str | None = None, before: str | None = None, limit: int = 30,
               conn: sqlite3.Connection = Depends(app_db)):
    limit = max(1, min(limit, 200))
    sql, args = "SELECT * FROM tasks WHERE 1=1", []
    if status:
        wanted = [s for s in status.split(",") if s in STATUSES]
        if wanted:
            sql += " AND status IN (%s)" % ",".join("?" * len(wanted))
            args += wanted
    if before:
        sql += " AND id < ?"
        args.append(before)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit + 1)
    rows = conn.execute(sql, args).fetchall()
    counts = {s: 0 for s in STATUSES}
    for r in conn.execute("SELECT status, COUNT(*) n FROM tasks GROUP BY status"):
        counts[r["status"]] = r["n"]
    return {"items": [_row(r) for r in rows[:limit]], "has_more": len(rows) > limit, "counts": counts}


class SelfTestIn(BaseModel):
    seconds: int = Field(default=10, ge=1, le=600)
    fail: bool = False
    timeout_s: int | None = Field(default=None, ge=5, le=3600)


@router.post("/selftest")
def selftest(body: SelfTestIn, conn: sqlite3.Connection = Depends(app_db)):
    tid = queue.enqueue(conn, "system.selftest", {"seconds": body.seconds, "fail": body.fail},
                        title=f"测试任务（{body.seconds} 秒）", timeout_s=body.timeout_s, max_attempts=1)
    return {"id": tid}


@router.post("/{tid}/cancel")
def cancel(tid: str, conn: sqlite3.Connection = Depends(app_db)):
    try:
        st = queue.request_cancel(conn, tid)
    except KeyError:
        raise HTTPException(404, "找不到这个任务")
    return {"status": st}


@router.post("/{tid}/retry")
def retry(tid: str, conn: sqlite3.Connection = Depends(app_db)):
    queue.retry(conn, tid)
    return {"ok": True}
