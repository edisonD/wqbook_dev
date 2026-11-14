"""回收站里的上传只读：凡是会改动上传记录、页、框，或者在它上面切题、识别的接口，都先检查一下。

在回收站里还能改的话：题会在上传记录删掉之后又进题库，找回、清理时对不上；
后台任务和清理撞在一起会留下残缺数据；识别还白白花钱。所以一律拒绝，找回后才能操作。
"""
from fastapi import HTTPException

MSG = "这一批在回收站里，找回后才能操作"


def batch(conn, bid: str) -> None:
    r = conn.execute("SELECT deleted_at FROM batches WHERE id=?", (bid,)).fetchone()
    if r is not None and r["deleted_at"]:
        raise HTTPException(409, MSG)


def page(conn, pid: str) -> None:
    r = conn.execute("SELECT b.deleted_at FROM pages p JOIN batches b ON b.id=p.batch_id WHERE p.id=?",
                     (pid,)).fetchone()
    if r is not None and r["deleted_at"]:
        raise HTTPException(409, MSG)


def box(conn, box_id: str) -> None:
    r = conn.execute("SELECT b.deleted_at FROM boxes x JOIN pages p ON p.id=x.page_id"
                     " JOIN batches b ON b.id=p.batch_id WHERE x.id=?", (box_id,)).fetchone()
    if r is not None and r["deleted_at"]:
        raise HTTPException(409, MSG)


def question(conn, qid: str) -> None:
    """回收站里的题只能看，找回后才能改。"""
    r = conn.execute("SELECT deleted_at FROM questions WHERE id=?", (qid,)).fetchone()
    if r is None:
        raise HTTPException(404, "找不到这道题")
    if r["deleted_at"]:
        raise HTTPException(409, "这道题在回收站里，找回后才能修改")
