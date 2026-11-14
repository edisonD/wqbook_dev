"""统计。"""
import sqlite3

from fastapi import APIRouter, Depends

from ..services import stats
from .deps import lib_db

router = APIRouter()


@router.get("/api/stats/summary")
def summary(child_id: str = "", conn: sqlite3.Connection = Depends(lib_db)):
    return stats.summary(conn, child_id)


@router.get("/api/stats")
def full(child_id: str = "", subject: str = "", range: str = "", tax_id: str = "", purpose: str = "wrong",
         kp_depth: int = 0, kp_count: str = "todo", conn: sqlite3.Connection = Depends(lib_db)):
    taxes = [{"id": r["id"], "name": r["name"], "kind": r["kind"]} for r in conn.execute(
        "SELECT * FROM taxonomies WHERE enabled=1 ORDER BY sort, created_at")]
    return {**stats.full(conn, child_id, subject, range, tax_id, purpose=purpose if purpose in ("wrong", "practice")
                         else "", kp_depth=max(0, min(kp_depth, 20)),
                         kp_count="all" if kp_count == "all" else "todo"), "taxonomies": taxes}
