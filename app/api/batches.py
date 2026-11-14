"""批次（一次上传）、页面、文件访问。"""
import json
import re
import sqlite3
from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..core import settings
from ..core.grade import GRADE_NAMES, stage_of
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..imaging.load import BadFile
from ..imaging.thumbs import get_thumb
from ..recog.prompt import SUBJECTS
from ..services import bank, importer, joins, recognizer, splitter
from ..tasks import queue
from . import guard
from .deps import app_db, lib_db, require_password

router = APIRouter()

HASH_RE = re.compile(r"^[0-9a-f]{64}$")
STATUS_LABEL = {"uploading": "未完成上传", "queued": "排队中", "processing": "处理中", "confirm": "待确认",
                "ready": "已完成", "partial": "部分失败", "failed": "失败"}


def _grade_label(grade, term) -> str:
    if grade is None:
        return ""
    if grade in GRADE_NAMES:
        return GRADE_NAMES[grade] + (term or "")
    return stage_of(grade)


def _batch_row(conn, b: sqlite3.Row, with_cover=True) -> dict:
    child = conn.execute("SELECT name FROM children WHERE id=?", (b["child_id"],)).fetchone() if b["child_id"] else None
    d = {
        "id": b["id"], "child_id": b["child_id"], "child_name": child["name"] if child else "",
        "purpose": b["purpose"], "purpose_label": importer.PURPOSES.get(b["purpose"], b["purpose"]),
        "origin": b["origin"], "homework_date": b["homework_date"], "grade": b["grade"], "term": b["term"],
        "grade_label": _grade_label(b["grade"], b["term"]),
        "grade_manual": bool(json.loads(b["extra"] or "{}").get("grade_manual")),
        "subject": b["subject"], "deleted": bool(b["deleted_at"]),
        "note": b["note"], "status": b["status"], "status_label": STATUS_LABEL.get(b["status"], b["status"]),
        "page_count": b["page_count"], "task_id": b["task_id"], "error": b["error"],
        "created_at": b["created_at"],
    }
    qc = conn.execute("SELECT COUNT(*) AS n, SUM(status='pending') AS p, SUM(status='failed') AS f FROM questions"
                      " WHERE batch_id=? AND deleted_at IS NULL AND page_id<>'detached'", (b["id"],)).fetchone()
    d["questions"] = qc["n"]
    # 列表上显示的进度：照片处理好以后，再看选题、识别到哪一步了
    if b["status"] != "ready":
        d["progress"], d["progress_cls"] = d["status_label"], ""
    elif not qc["n"]:
        d["progress"], d["progress_cls"] = "待选题", "warn"
    elif qc["p"]:
        d["progress"], d["progress_cls"] = f"{qc['p']} 题待识别", "warn"
    elif qc["f"]:
        d["progress"], d["progress_cls"] = f"{qc['f']} 题识别失败", "danger"
    else:
        d["progress"], d["progress_cls"] = "已完成", "ok"
    if with_cover:
        p = conn.execute("SELECT raw_hash, fixed_hash, use_fixed FROM pages WHERE batch_id=? ORDER BY sort LIMIT 1",
                         (b["id"],)).fetchone()
        d["cover"] = (p["fixed_hash"] if p["use_fixed"] and p["fixed_hash"] else p["raw_hash"]) if p else None
    return d


def _page_row(p: sqlite3.Row, conn=None) -> dict:
    d = {"id": p["id"], "source_id": p["source_id"], "page_no": p["page_no"], "raw_hash": p["raw_hash"],
         "fixed_hash": p["fixed_hash"], "fix_method": p["fix_method"], "use_fixed": bool(p["use_fixed"]),
         "hash": p["fixed_hash"] if p["use_fixed"] and p["fixed_hash"] else p["raw_hash"],
         "width": p["width"], "height": p["height"], "split_status": p["split_status"],
         "split_error": p["split_error"], "split_engine": p["split_engine"]}
    if conn is not None:
        for key, col in (("raw_size", "raw_hash"), ("fixed_size", "fixed_hash")):
            f = conn.execute("SELECT width, height FROM files WHERE hash=?", (p[col],)).fetchone() if p[col] else None
            d[key] = [f["width"], f["height"]] if f else None
        d["boxes"] = splitter.page_boxes(conn, p)
        d["questions"] = len({b["grp"] for b in d["boxes"] if b["role"] == "question"})
        d["selected"] = len({b["grp"] for b in d["boxes"] if b["role"] == "question" and b["selected"]})
    return d


def _get_batch(conn, bid) -> sqlite3.Row:
    b = conn.execute("SELECT * FROM batches WHERE id=? AND purged_at IS NULL", (bid,)).fetchone()
    if b is None:
        raise HTTPException(404, "找不到这个批次（可能已经彻底删除，题还在题库里）")
    return b


def _check_date(d: str | None) -> str | None:
    if not d:
        return None
    try:
        v = date.fromisoformat(d)
    except ValueError:
        raise HTTPException(400, "日期格式不对")
    if v > date.today() or v.year < 2000:
        raise HTTPException(400, "日期不合理")
    return v.isoformat()


# ---------- 批次 ----------

# 处理完了：照片都处理好、有题、题都识别过（没有等识别、识别失败的）
DONE_SQL = ("(status='ready' AND EXISTS (SELECT 1 FROM questions q WHERE q.batch_id=batches.id AND q.deleted_at IS NULL)"
            " AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.batch_id=batches.id AND q.deleted_at IS NULL"
            " AND q.status IN ('pending','failed') AND q.page_id<>'detached'))")


@router.get("/api/batches")
def list_batches(child_id: str | None = None, state: str = "all", offset: int = 0, limit: int = 30,
                 sort: str = "", dir: str = "", range: str = "", conn: sqlite3.Connection = Depends(lib_db)):
    """state：todo 还没处理完 / done 已完成 / all 全部。range：按作业日期筛（和题库一样的写法）。"""
    from ..services.bank import date_range
    limit = max(1, min(limit, 100))
    where, args = ["deleted_at IS NULL"], []
    if child_id:
        where.append("child_id=?")
        args.append(child_id)
    rg = date_range({"range": range})
    if rg:
        where.append("COALESCE(homework_date, substr(created_at, 1, 10)) BETWEEN ? AND ?")
        args += list(rg)
    base = " AND ".join(where)
    counts = {"done": conn.execute(f"SELECT COUNT(*) FROM batches WHERE {base} AND {DONE_SQL}", args).fetchone()[0],
              "all": conn.execute(f"SELECT COUNT(*) FROM batches WHERE {base}", args).fetchone()[0]}
    counts["todo"] = counts["all"] - counts["done"]
    if state == "done":
        base += f" AND {DONE_SQL}"
    elif state == "todo":
        base += f" AND NOT {DONE_SQL}"
    total = counts.get(state, counts["all"])
    d = "ASC" if dir == "asc" else "DESC"
    order = {"homework": f"COALESCE(homework_date, substr(created_at, 1, 10)) {d}, id {d}",
             "updated": f"updated_at {d}, id {d}"}.get(sort, f"id {d}")      # 默认按上传时间
    rows = conn.execute(f"SELECT * FROM batches WHERE {base} ORDER BY {order} LIMIT ? OFFSET ?",
                        args + [limit, max(0, offset)]).fetchall()
    return {"items": [_batch_row(conn, r) for r in rows], "total": total, "counts": counts,
            "has_more": max(0, offset) + len(rows) < total}


class BatchIn(BaseModel):
    child_id: str | None = None
    purpose: str = "wrong"
    homework_date: str | None = None
    note: str = Field(default="", max_length=200)


@router.post("/api/batches")
def create_batch(body: BatchIn, conn: sqlite3.Connection = Depends(lib_db)):
    if body.purpose not in importer.PURPOSES:
        raise HTTPException(400, "用途只能是错题或习题")
    if body.child_id and not conn.execute("SELECT 1 FROM children WHERE id=?", (body.child_id,)).fetchone():
        raise HTTPException(400, "找不到这个孩子")
    hw = _check_date(body.homework_date)
    grade, term = importer.batch_grade(conn, body.child_id, hw)
    bid, now = new_ulid(), now_iso()
    conn.execute("INSERT INTO batches(id, child_id, purpose, origin, homework_date, grade, term, note, status,"
                 " created_at, updated_at) VALUES (?,?,?,'web',?,?,?,?,'uploading',?,?)",
                 (bid, body.child_id, body.purpose, hw, grade, term, body.note.strip(), now, now))
    return _batch_row(conn, _get_batch(conn, bid))


@router.post("/api/batches/{bid}/files")
def upload_file(bid: str, file: UploadFile, conn: sqlite3.Connection = Depends(lib_db),
                aconn: sqlite3.Connection = Depends(app_db)):
    guard.batch(conn, bid)
    # 普通函数：FastAPI 放到线程池里运行，读图片、PDF 时不会卡住其他请求
    b = _get_batch(conn, bid)
    if b["status"] != "uploading":
        raise HTTPException(409, "这一批已经开始处理，不能再加文件")
    max_bytes = settings.get(aconn, "import.max_file_mb") * 1024 * 1024
    chunks, size = [], 0
    while True:
        chunk = file.file.read(1 << 20)
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise HTTPException(413, f"文件超过 {max_bytes // 1024 // 1024}MB 上限")
        chunks.append(chunk)
    if size == 0:
        raise HTTPException(400, "文件是空的")
    data = b"".join(chunks)
    try:
        return importer.add_source(conn, importer.main_files(), bid, data, file.filename or "",
                                   settings.get(aconn, "import.max_pages"))
    except (importer.ImportError_, BadFile) as e:
        raise HTTPException(400, str(e))


class StartIn(BaseModel):
    confirm: bool = False


@router.post("/api/batches/{bid}/start")
def start_batch(bid: str, body: StartIn, conn: sqlite3.Connection = Depends(lib_db),
                aconn: sqlite3.Connection = Depends(app_db)):
    guard.batch(conn, bid)
    b = _get_batch(conn, bid)
    if b["status"] not in ("uploading", "confirm"):
        raise HTTPException(409, "这一批已经在处理或处理过了")
    n = conn.execute("SELECT COUNT(*) FROM sources WHERE batch_id=?", (bid,)).fetchone()[0]
    if n == 0:
        raise HTTPException(400, "还没有上传文件")
    limit = settings.get(aconn, "import.confirm_pdf_pages")
    big = conn.execute("SELECT original_name, page_count FROM sources WHERE batch_id=? AND kind='pdf'"
                       " AND page_count>? ORDER BY page_count DESC", (bid, limit)).fetchall()
    if big and not body.confirm:
        conn.execute("UPDATE batches SET status='confirm', updated_at=? WHERE id=?", (now_iso(), bid))
        return {"status": "confirm", "big_pdfs": [{"name": r["original_name"], "pages": r["page_count"]} for r in big],
                "limit": limit}
    return _enqueue(conn, aconn, bid)


def _enqueue(conn, aconn, bid) -> dict:
    pages = conn.execute("SELECT COALESCE(SUM(page_count), 0) FROM sources WHERE batch_id=? AND status<>'done'",
                         (bid,)).fetchone()[0]
    # 每页：处理约几秒，自动切题再加上接口耗时
    tid = queue.enqueue(aconn, "batch.process", {"batch_id": bid}, timeout_s=180 + 40 * pages)
    conn.execute("UPDATE batches SET status='queued', task_id=?, error=NULL, updated_at=? WHERE id=?",
                 (tid, now_iso(), bid))
    return {"status": "queued", "task_id": tid}


@router.post("/api/batches/{bid}/retry")
def retry_batch(bid: str, conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    guard.batch(conn, bid)
    b = _get_batch(conn, bid)
    if b["status"] not in ("failed", "partial"):
        raise HTTPException(409, "只有失败的批次可以重试")
    conn.execute("UPDATE sources SET status='pending', error=NULL WHERE batch_id=? AND status='failed'", (bid,))
    return _enqueue(conn, aconn, bid)


@router.get("/api/batches/{bid}")
def get_batch(bid: str, conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    b = _get_batch(conn, bid)
    d = _batch_row(conn, b, with_cover=False)
    d["sources"] = [{"id": s["id"], "name": s["original_name"], "kind": s["kind"], "size": s["size"],
                     "page_count": s["page_count"], "taken_at": s["taken_at"], "status": s["status"],
                     "error": s["error"]}
                    for s in conn.execute("SELECT * FROM sources WHERE batch_id=? ORDER BY sort", (bid,))]
    d["pages"] = [_page_row(p, conn) for p in
                  conn.execute("SELECT * FROM pages WHERE batch_id=? ORDER BY sort", (bid,)).fetchall()]
    d["task"] = None
    if b["task_id"]:
        t = aconn.execute("SELECT type, status, progress, message, error FROM tasks WHERE id=?",
                          (b["task_id"],)).fetchone()
        if t:
            d["task"] = dict(t)
    d["counts"] = splitter.batch_counts(conn, bid)
    # 跨页合并：后面几段不单独算题
    d["joins"] = [[{k: x[k] for k in ("box_id", "page_id", "grp")} for x in j] for j in joins.resolve(conn, bid)]
    tails = [(x["page_id"], x["grp"]) for j in d["joins"] for x in j[1:]]
    if tails:
        sel_tails = sum(1 for pid, g in tails if conn.execute(
            "SELECT 1 FROM boxes WHERE page_id=? AND grp=? AND role='question' AND selected=1", (pid, g)).fetchone())
        d["counts"]["questions"] -= len(tails)
        d["counts"]["selected"] -= sel_tails
    try:
        d["split"] = splitter.engine_status(aconn)
    except Exception as e:
        d["split"] = {"ready": False, "message": str(e)}
    d["questions"] = recognizer.batch_questions(conn, bid)
    inb = {r[0] for r in conn.execute("SELECT question_id FROM basket WHERE child_id=?", (b["child_id"] or "",))}
    for q in d["questions"]:
        q["in_basket"] = q["id"] in inb
    d["qcounts"] = recognizer.counts(conn, bid)
    d["recog"] = recognizer.status(aconn)
    d["has_tax"] = conn.execute("SELECT 1 FROM taxonomies WHERE enabled=1 LIMIT 1").fetchone() is not None
    return d


class BatchUpdate(BaseModel):
    child_id: str | None = None
    purpose: str | None = None
    homework_date: str | None = None
    grade: int | None = None
    term: str | None = None
    grade_auto: bool = False        # true：年级学期改回自动推算
    note: str | None = Field(default=None, max_length=200)
    subject: str | None = None      # 空：每题自动判断


@router.put("/api/batches/{bid}")
def update_batch(bid: str, body: BatchUpdate, conn: sqlite3.Connection = Depends(lib_db)):
    guard.batch(conn, bid)
    b = _get_batch(conn, bid)
    fields = body.model_fields_set
    child_id = body.child_id if "child_id" in fields else b["child_id"]
    if child_id and not conn.execute("SELECT 1 FROM children WHERE id=?", (child_id,)).fetchone():
        raise HTTPException(400, "找不到这个孩子")
    purpose = body.purpose if "purpose" in fields and body.purpose else b["purpose"]
    if purpose not in importer.PURPOSES:
        raise HTTPException(400, "用途只能是错题或习题")
    hw = _check_date(body.homework_date) if "homework_date" in fields else b["homework_date"]
    extra = json.loads(b["extra"] or "{}")
    grade, term = b["grade"], b["term"]
    if "grade" in fields or "term" in fields:
        if body.grade is not None and not (1 <= body.grade <= 12):
            raise HTTPException(400, "年级应在一年级到高三之间")
        if body.term not in (None, "", "上", "下"):
            raise HTTPException(400, "学期只能是上或下")
        grade = body.grade if "grade" in fields else grade
        term = (body.term or "") if "term" in fields else term
        extra["grade_manual"] = True
    elif body.grade_auto:
        extra.pop("grade_manual", None)
    if not extra.get("grade_manual"):
        grade, term = importer.batch_grade(conn, child_id, hw)
    note = body.note.strip() if body.note is not None else b["note"]
    subject = b["subject"]
    if "subject" in fields:
        if (body.subject or "") not in SUBJECTS + [""]:
            raise HTTPException(400, "学科不对")
        subject = body.subject or ""
    conn.execute("UPDATE batches SET child_id=?, purpose=?, homework_date=?, grade=?, term=?, note=?, extra=?,"
                 " subject=?, updated_at=? WHERE id=?",
                 (child_id, purpose, hw, grade, term, note, json.dumps(extra, ensure_ascii=False), subject,
                  now_iso(), bid))
    if subject and subject != b["subject"]:
        # 改了这一批的学科：没人改过的题跟着改
        conn.execute("UPDATE questions SET subject=? WHERE batch_id=? AND edited=0", (subject, bid))
    return _batch_row(conn, _get_batch(conn, bid))


class DeleteIn(BaseModel):
    with_questions: bool = False      # 同时把这批的题删掉（默认题留在题库）


def _delete_one(conn, aconn, b, with_questions: bool) -> dict:
    """删除一次上传：进回收站（可找回）。题默认留在题库。还没传进任何文件的空批次直接删掉。"""
    bid = b["id"]
    empty = conn.execute("SELECT COUNT(*) FROM sources WHERE batch_id=?", (bid,)).fetchone()[0] == 0
    if b["task_id"]:
        try:
            queue.request_cancel(aconn, b["task_id"])
        except KeyError:
            pass
    if b["status"] == "uploading" and empty:
        importer.delete_batch(conn, importer.main_files(), bid)
        return {"ok": True, "trash": False}
    n = bank.delete_batch(conn, bid, with_questions)
    return {"ok": True, "trash": True, "questions_deleted": n}


@router.post("/api/batches/{bid}/delete")
def delete_batch(bid: str, body: DeleteIn, request: Request, conn: sqlite3.Connection = Depends(lib_db),
                 aconn: sqlite3.Connection = Depends(app_db)):
    return _delete_one(conn, aconn, _get_batch(conn, bid), body.with_questions)


class DeleteManyIn(BaseModel):
    batch_ids: list[str] = Field(min_length=1, max_length=200)
    with_questions: bool = False


@router.post("/api/batches/delete-many")
def delete_many(body: DeleteManyIn, conn: sqlite3.Connection = Depends(lib_db),
                aconn: sqlite3.Connection = Depends(app_db)):
    """上传列表里多选删除，都进回收站。已经删过或找不到的跳过。"""
    done = trash = 0
    for bid in dict.fromkeys(body.batch_ids):
        b = conn.execute("SELECT * FROM batches WHERE id=? AND deleted_at IS NULL", (bid,)).fetchone()
        if b is None or bid == "detached":
            continue
        trash += _delete_one(conn, aconn, b, body.with_questions)["trash"]
        done += 1
    return {"ok": True, "deleted": done, "trash": trash}


@router.post("/api/batches/{bid}/restore")
def restore_batch(bid: str, conn: sqlite3.Connection = Depends(lib_db)):
    _get_batch(conn, bid)
    bank.restore_batch(conn, bid)
    return {"ok": True}


# ---------- 页面 ----------

class RotateIn(BaseModel):
    deg: int
    resplit: bool = False      # 转完按转正的图重新切题（横着时切出的框基本没用）；false：框跟着转


def _batch_busy(conn, aconn, bid: str) -> bool:
    t = conn.execute("SELECT task_id FROM batches WHERE id=?", (bid,)).fetchone()
    return bool(t and t["task_id"] and aconn.execute(
        "SELECT 1 FROM tasks WHERE id=? AND status IN ('queued','running')", (t["task_id"],)).fetchone())


@router.post("/api/pages/{pid}/rotate")
def rotate_page(pid: str, body: RotateIn, conn: sqlite3.Connection = Depends(lib_db),
                aconn: sqlite3.Connection = Depends(app_db)):
    guard.page(conn, pid)
    p = conn.execute("SELECT batch_id FROM pages WHERE id=?", (pid,)).fetchone()
    if p is None:
        raise HTTPException(404, "找不到这一页")
    resplit = body.resplit and splitter.engine_status(aconn)["ready"]
    if resplit and _batch_busy(conn, aconn, p["batch_id"]):
        raise HTTPException(409, "这一批正在处理或切题，请稍等")
    try:
        importer.rotate_page(conn, importer.main_files(), pid, body.deg % 360)
    except KeyError:
        raise HTTPException(404, "找不到这一页")
    except importer.ImportError_ as e:
        raise HTTPException(400, str(e))
    if resplit:
        conn.execute("DELETE FROM boxes WHERE page_id=?", (pid,))
        _enqueue_split(conn, aconn, p["batch_id"], [pid], autorotate=False)     # 人刚转过：以人为准，不再自动转
    return _page_row(conn.execute("SELECT * FROM pages WHERE id=?", (pid,)).fetchone(), conn)


@router.post("/api/pages/{pid}/clear")
def clear_page(pid: str, conn: sqlite3.Connection = Depends(lib_db)):
    """一次删掉这一页所有的框。已经识别进题库的题，"完成并识别"时会移进回收站（可以找回）。"""
    guard.page(conn, pid)
    if conn.execute("SELECT 1 FROM pages WHERE id=?", (pid,)).fetchone() is None:
        raise HTTPException(404, "找不到这一页")
    conn.execute("DELETE FROM boxes WHERE page_id=?", (pid,))
    return _page_row(conn.execute("SELECT * FROM pages WHERE id=?", (pid,)).fetchone(), conn)


class PageUpdate(BaseModel):
    use_fixed: bool


@router.post("/api/pages/{pid}/fix")
def fix_page(pid: str, conn: sqlite3.Connection = Depends(lib_db)):
    """生成这一页的矫正图（只是看看，不换工作用图、不动框）。"""
    guard.page(conn, pid)
    try:
        ok = importer.make_fixed(conn, importer.main_files(), pid)
    except KeyError:
        raise HTTPException(404, "找不到这一页")
    if not ok:
        raise HTTPException(400, "这一页没法矫正（电子版 PDF 页或处理出错）")
    return _page_row(conn.execute("SELECT * FROM pages WHERE id=?", (pid,)).fetchone(), conn)


@router.put("/api/pages/{pid}")
def update_page(pid: str, body: PageUpdate, conn: sqlite3.Connection = Depends(lib_db),
                aconn: sqlite3.Connection = Depends(app_db)):
    """改用原图或矫正图作为这一页的工作用图。框是按旧图切的，会清掉并按新图重新切题。
    矫正图还没生成的，先生成。"""
    guard.page(conn, pid)
    try:
        if body.use_fixed and not importer.make_fixed(conn, importer.main_files(), pid):
            raise HTTPException(400, "这一页没法矫正（电子版 PDF 页或处理出错），请继续用原图")
        changed = splitter.set_working_image(conn, pid, body.use_fixed)
    except KeyError:
        raise HTTPException(404, "找不到这一页")
    except splitter.BoxError as e:
        raise HTTPException(400, str(e))
    p = conn.execute("SELECT * FROM pages WHERE id=?", (pid,)).fetchone()
    if changed and splitter.engine_status(aconn)["ready"]:
        _enqueue_split(conn, aconn, p["batch_id"], [pid])
        p = conn.execute("SELECT * FROM pages WHERE id=?", (pid,)).fetchone()
    return _page_row(p, conn)


def _enqueue_split(conn, aconn, bid: str, page_ids: list[str] | None, autorotate: bool = True) -> str:
    n = len(page_ids) if page_ids else conn.execute("SELECT COUNT(*) FROM pages WHERE batch_id=?", (bid,)).fetchone()[0]
    tid = queue.enqueue(aconn, "batch.split", {"batch_id": bid, "page_ids": page_ids, "autorotate": autorotate},
                        title="切题", timeout_s=120 + 40 * n)
    conn.execute("UPDATE batches SET task_id=?, updated_at=? WHERE id=?", (tid, now_iso(), bid))
    if page_ids:
        conn.execute("UPDATE pages SET split_status='pending' WHERE id IN (%s)" % ",".join("?" * len(page_ids)),
                     page_ids)
    return tid


class SplitIn(BaseModel):
    page_ids: list[str] | None = None
    all: bool = False          # true：整批全部重新切（包括已经切过的页）


@router.post("/api/batches/{bid}/split")
def split_batch(bid: str, body: SplitIn, conn: sqlite3.Connection = Depends(lib_db),
                aconn: sqlite3.Connection = Depends(app_db)):
    guard.batch(conn, bid)
    b = _get_batch(conn, bid)
    if b["status"] not in ("ready", "partial"):
        raise HTTPException(409, "这一批还没处理完")
    st = splitter.engine_status(aconn)
    if not st["ready"]:
        raise HTTPException(400, st["message"] + "，请到 设置 → 服务 里填写")
    if b["task_id"]:
        t = aconn.execute("SELECT status FROM tasks WHERE id=?", (b["task_id"],)).fetchone()
        if t and t["status"] in ("queued", "running"):
            raise HTTPException(409, "这一批正在处理或切题，请稍等")
    ids = body.page_ids
    if body.all:
        ids = [r["id"] for r in conn.execute("SELECT id FROM pages WHERE batch_id=? ORDER BY sort", (bid,))]
    if ids is not None:
        valid = {r["id"] for r in conn.execute("SELECT id FROM pages WHERE batch_id=?", (bid,))}
        ids = [i for i in ids if i in valid]
        if not ids:
            raise HTTPException(400, "没有可切的页")
    return {"task_id": _enqueue_split(conn, aconn, bid, ids)}


@router.post("/api/pages/{pid}/delete")
def delete_page(pid: str, conn: sqlite3.Connection = Depends(lib_db)):
    guard.page(conn, pid)
    try:
        importer.delete_page(conn, importer.main_files(), pid)
    except KeyError:
        raise HTTPException(404, "找不到这一页")
    return {"ok": True}


# ---------- 文件 ----------

def _file_path(conn, h: str):
    if not HASH_RE.match(h):
        raise HTTPException(404, "没有这个文件")
    row = conn.execute("SELECT ext, mime FROM files WHERE hash=?", (h,)).fetchone()
    if row is None:
        raise HTTPException(404, "没有这个文件")
    p = importer.main_files().path_for(h, row["ext"])
    if not p.exists():
        raise HTTPException(404, "文件丢失")
    return p, row["mime"]


# 文件按内容命名，内容永远不变，浏览器可以长期缓存
IMMUTABLE = {"Cache-Control": "private, max-age=31536000, immutable"}


@router.get("/api/files/{h}")
def get_file(h: str, download: str = "", conn: sqlite3.Connection = Depends(lib_db)):
    """download 给了文件名：作为下载（比如下载原页面照片）。"""
    p, mime = _file_path(conn, h)
    if download:
        from urllib.parse import quote
        name = download.replace("/", "-").replace("\\", "-")[:120]
        return FileResponse(p, media_type=mime, headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}", "Cache-Control": "private, max-age=3600"})
    return FileResponse(p, media_type=mime, headers=IMMUTABLE)


@router.get("/api/files/{h}/thumb")
def get_file_thumb(h: str, w: int = 480, conn: sqlite3.Connection = Depends(lib_db)):
    p, mime = _file_path(conn, h)
    if not mime.startswith("image/"):
        raise HTTPException(400, "不是图片")
    t = get_thumb(p, h, w)
    return FileResponse(t, media_type="image/jpeg", headers=IMMUTABLE)


# ---------- 跨页合并（汇总页上把几段切出来的题拼成一道） ----------

def _pieces(conn, bid: str) -> list[dict]:
    """这一批切好、选中的每一段（按页、按题号），带缩略图地址。合并题后面几段跟着开头那段算选中。"""
    heads, tails = joins.maps(conn, bid)
    head_sel = {}
    out = []
    pages = conn.execute("SELECT id, sort FROM pages WHERE batch_id=? ORDER BY sort", (bid,)).fetchall()
    for i, p in enumerate(pages, start=1):
        rows = conn.execute("SELECT id, grp, selected, x, y, w, h, image_hash FROM boxes WHERE page_id=? AND role='question'"
                            " ORDER BY grp, sort", (p["id"],)).fetchall()
        grps = sorted({r["grp"] for r in rows})
        for n, g in enumerate(grps, start=1):
            rs = [r for r in rows if r["grp"] == g]
            head_sel[(p["id"], g)] = any(r["selected"] for r in rs)
            out.append({"page_id": p["id"], "page_no": i, "grp": g, "no": n, "box_id": rs[0]["id"],
                        "selected": any(r["selected"] for r in rs),
                        "sig": recognizer.box_sig(recognizer._page_boxes(conn, p["id"], g))})
    # 合并题后面几段：选中与否看开头那段
    for x in out:
        h = tails.get((x["page_id"], x["grp"]))
        if h is not None:
            x["selected"] = head_sel.get(h, False)
    for x in out:
        x["img"] = f"/api/pages/{x['page_id']}/groups/{x['grp']}/crop.jpg?v={x['sig']}"
    return [x for x in out if x["selected"]]


@router.get("/api/batches/{bid}/pieces")
def batch_pieces(bid: str, conn: sqlite3.Connection = Depends(lib_db)):
    _get_batch(conn, bid)
    return {"pieces": _pieces(conn, bid),
            "joins": [[x["box_id"] for x in j] for j in joins.resolve(conn, bid)]}


@router.get("/api/pages/{pid}/groups/{grp}/crop.jpg")
def group_crop(pid: str, grp: int, conn: sqlite3.Connection = Depends(lib_db)):
    """一段（这一页的一道题，不含合并进来的别的段）裁下来的缩略图，给汇总页用。"""
    import io as _io

    from PIL import Image

    from .. import config
    boxes = recognizer._page_boxes(conn, pid, grp)
    if not any(b["role"] == "question" for b in boxes):
        raise HTTPException(404, "没有这道题")
    sig = recognizer.box_sig(boxes)
    out = config.CACHE_DIR / "crops" / f"{sig}.jpg"
    if not out.exists():
        try:
            data = recognizer.crop(conn, importer.main_files(), boxes)
        except recognizer.RecogError as e:
            raise HTTPException(404, str(e))
        im = Image.open(_io.BytesIO(data))
        im.thumbnail((640, 900))
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        im.convert("RGB").save(tmp, "JPEG", quality=85)
        tmp.replace(out)
    return FileResponse(out, media_type="image/jpeg", headers=IMMUTABLE)


class JoinsIn(BaseModel):
    joins: list[list[str]] = Field(default_factory=list, max_length=200)
    dry_run: bool = False         # true：只看看会影响题库里哪些题


@router.put("/api/batches/{bid}/joins")
def save_joins(bid: str, body: JoinsIn, conn: sqlite3.Connection = Depends(lib_db),
               aconn: sqlite3.Connection = Depends(app_db)):
    """整体保存这一批的合并清单。每一项按勾选顺序，第一个是题的开头。"""
    _get_batch(conn, bid)
    guard.batch(conn, bid)
    valid = {r[0]: (r[1], r[2]) for r in conn.execute(
        "SELECT x.id, x.page_id, x.grp FROM boxes x JOIN pages p ON p.id=x.page_id WHERE p.batch_id=? AND x.role='question'",
        (bid,))}
    seen, clean = set(), []
    for j in body.joins:
        keys = []
        for box_id in dict.fromkeys(j):
            k = valid.get(box_id)
            if k is None:
                raise HTTPException(400, "有的题已经不在了，请刷新后再合并")
            if k in seen:
                raise HTTPException(400, "同一段不能放进两道合并题")
            seen.add(k)
            keys.append(box_id)
        if len(keys) >= 2:
            clean.append(keys)
    old_heads, _ = joins.maps(conn, bid)
    new_heads = {valid[j[0]]: [valid[x] for x in j[1:]] for j in clean}
    changed = {h for h in set(old_heads) | set(new_heads) if old_heads.get(h) != new_heads.get(h)}
    qs = {(r["page_id"], r["grp"]): r for r in conn.execute(
        "SELECT * FROM questions WHERE batch_id=? AND deleted_at IS NULL AND page_id<>'detached'", (bid,))}
    # 会影响题库里哪些题：后面几段原来单独识别过的（合并后进回收站）、开头那道文字人改过的（不会自动重新识别）
    old_tails = {t for ts in old_heads.values() for t in ts}
    hidden = [qs[t] for ts in new_heads.values() for t in ts if t in qs and t not in old_tails]
    edited_heads = [qs[h] for h in changed if h in qs and qs[h]["edited"]]
    in_papers = sum(1 for q in hidden if conn.execute(
        "SELECT 1 FROM paper_items i JOIN papers p ON p.id=i.paper_id WHERE i.question_id=? AND p.deleted_at IS NULL",
        (q["id"],)).fetchone())
    impact = {"hidden": len(hidden), "hidden_edited": sum(1 for q in hidden if q["edited"]), "in_papers": in_papers,
              "edited_heads": len(edited_heads), "recognized": any(h in qs for h in changed)}
    if body.dry_run:
        return impact
    if _batch_busy(conn, aconn, bid):
        raise HTTPException(409, "这一批正在处理、切题或识别，请稍等")
    with tx(conn):
        joins.save(conn, bid, clean)
        for h in changed:
            q = qs.get(h)
            if q is None:
                continue
            # 插图会重新编号：调过的大小清掉；人改过文字的不会自动重新识别，标出来提醒补全
            conn.execute("UPDATE questions SET fig_scale='{}' WHERE id=?", (q["id"],))
            if q["edited"]:
                msg = ("合并了跨页内容，文字只有原来那段，请补全或重新识别" if h in new_heads
                       else "拆开了跨页合并，文字可能还包含后面几段，请核对或重新识别")
                conn.execute("UPDATE questions SET review=1, problem=? WHERE id=?", (msg, q["id"]))
        # 合并、拆开的那几段：选中状态和开头那段一致
        for h, ts in new_heads.items():
            sel = conn.execute("SELECT MAX(selected) FROM boxes WHERE page_id=? AND grp=? AND role='question'", h).fetchone()[0]
            for t in ts:
                conn.execute("UPDATE boxes SET selected=? WHERE page_id=? AND grp=? AND role IN ('question','figure')",
                             (sel or 0, *t))
        conn.execute("UPDATE batches SET updated_at=? WHERE id=?", (now_iso(), bid))
    return {**impact, "joins": [[x["box_id"] for x in j] for j in joins.resolve(conn, bid)]}
