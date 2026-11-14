"""让题脱离原照片：原照片要彻底删除（删页、清理上传记录）时，题留在题库。

做法：
- 题还没有截图的，先按框裁一张存好
- 插图按框裁好，另存在题名下（question_figures）
- 题挂到一个固定的"已脱离原照片"占位页上（数据库要求题必须对应一页），原来的页就可以删了
- 还没识别的题标成"没识别"，以后只能用截图
"""
import io

from PIL import Image

from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..db.conn import tx

DETACHED = "detached"          # 占位用的上传记录、来源、页的 id
FIG_PT = 10.5                   # question_figures.est_mm 按五号字估算


def _placeholder(conn, files: FileStore) -> None:
    """建好占位用的上传记录、来源文件、页（只建一次）。界面上都看不到。"""
    if conn.execute("SELECT 1 FROM pages WHERE id=?", (DETACHED,)).fetchone():
        return
    buf = io.BytesIO()
    Image.new("RGB", (1, 1), "white").save(buf, "PNG")
    h = files.put(conn, buf.getvalue(), "png", 1, 1)
    now = now_iso()
    conn.execute("INSERT OR IGNORE INTO batches(id, child_id, purpose, origin, status, page_count, created_at,"
                 " updated_at, deleted_at, purged_at, extra) VALUES (?,NULL,'wrong','web','ready',0,?,?,?,?,"
                 " '{\"system\":1}')", (DETACHED, now, now, now, now))
    conn.execute("INSERT OR IGNORE INTO sources(id, batch_id, file_hash, original_name, kind, size, page_count,"
                 " sort, created_at) VALUES (?,?,?,'','image',0,1,0,?)", (DETACHED, DETACHED, h, now))
    conn.execute("INSERT OR IGNORE INTO pages(id, batch_id, source_id, page_no, raw_hash, fix_method, use_fixed,"
                 " width, height, split_status, sort, created_at, updated_at) VALUES"
                 " (?,?,?,1,?,'none',0,1,1,'done',0,?,?)", (DETACHED, DETACHED, DETACHED, h, now, now))


def is_detached(q) -> bool:
    return q["page_id"] == DETACHED


def detach(conn, files: FileStore, qids: list[str]) -> int:
    """把这些题从原照片上摘下来。已经摘过的跳过。返回处理了几道。"""
    from ..papers import service as P
    from .recognizer import crop, group_boxes
    if not qids:
        return 0
    n = 0
    with tx(conn):
        _placeholder(conn, files)
        for qid in qids:
            q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
            if q is None or is_detached(q):
                continue
            boxes = group_boxes(conn, q["page_id"], q["grp"])      # 跨页合并的题带上后面几段
            image_hash = q["image_hash"]
            if not image_hash and any(b["role"] == "question" for b in boxes):
                try:
                    image_hash = files.put(conn, crop(conn, files, boxes), "jpg")
                except Exception:
                    image_hash = None
            from .qfigs import owns
            try:      # 在题目编辑里改过图的：插图已经存在题名下，不再按框裁
                pieces = None if owns(conn, qid) else P.figure_pieces(conn, files, q["page_id"], boxes, FIG_PT, {})
            except Exception:
                pieces = []
            if pieces is not None:
                conn.execute("DELETE FROM question_figures WHERE question_id=?", (qid,))
            for k, (im, est) in enumerate(pieces or [], start=1):
                b = io.BytesIO()
                im.convert("RGB").save(b, "JPEG", quality=90)
                fh = files.put(conn, b.getvalue(), "jpg", im.width, im.height)
                conn.execute("INSERT INTO question_figures(question_id, n, hash, est_mm) VALUES (?,?,?,?)",
                             (qid, k, fh, est))
            grp = conn.execute("SELECT COALESCE(MIN(grp), 0) - 1 FROM questions WHERE page_id=?",
                               (DETACHED,)).fetchone()[0]
            status, problem, review = q["status"], q["problem"], q["review"]
            if status == "pending":
                status, problem, review = "failed", "原照片已删除，这道题没识别，只能用截图", 1
            conn.execute("UPDATE boxes SET question_id=NULL WHERE question_id=?", (qid,))
            conn.execute("UPDATE questions SET page_id=?, grp=?, box_sig='', image_hash=?, status=?, problem=?,"
                         " review=?, updated_at=? WHERE id=?",
                         (DETACHED, min(grp, -1), image_hash, status, problem, review, now_iso(), qid))
            n += 1
    return n
