"""知识点图谱：导入、导出、启用、删除；题目上的知识点。"""
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field

from ..core.timeutil import now_iso
from ..recog.prompt import SUBJECTS
from ..services import taxedit as E
from ..services import taxonomy as T
from ..services import recognizer
from ..tasks import queue
from . import guard
from .deps import app_db, lib_db, require_password

router = APIRouter()

_pending: dict = {}      # 预览过、等确认的导入：token -> 解析结果（只在内存里，重启就没了）


@router.get("/api/taxonomies")
def list_taxonomies(conn: sqlite3.Connection = Depends(lib_db)):
    return {"items": T.list_all(conn), "subjects": SUBJECTS, "kinds": T.KINDS}


@router.post("/api/taxonomies/preview")
async def preview(file: UploadFile, replace_id: str = "", conn: sqlite3.Connection = Depends(lib_db)):
    """replace_id：覆盖导入时顺便算出影响（新增几个、对上几个、停用几个）。"""
    data = await file.read()
    try:
        p = T.parse_file(file.filename or "", data)
    except T.TaxError as e:
        raise HTTPException(400, str(e))
    import secrets as _s
    token = _s.token_hex(8)
    if len(_pending) > 10:
        _pending.clear()
    _pending[token] = p
    out = {"token": token, **T.summary(p)}
    if replace_id and conn.execute("SELECT 1 FROM taxonomies WHERE id=?", (replace_id,)).fetchone():
        out["replace"] = T.replace_preview(conn, replace_id, p)
    return out


class ImportIn(BaseModel):
    token: str
    name: str = Field(min_length=1, max_length=60)
    subject: str = ""
    stage: str = ""
    kind: str = "knowledge"
    replace_id: str | None = None


@router.post("/api/taxonomies/import")
def do_import(body: ImportIn, conn: sqlite3.Connection = Depends(lib_db)):
    p = _pending.pop(body.token, None)
    if p is None:
        raise HTTPException(400, "预览已过期，请重新选择文件")
    if body.subject not in SUBJECTS + [""]:
        raise HTTPException(400, "学科不对")
    if body.stage not in ("", "小学", "初中", "高中"):
        raise HTTPException(400, "学段不对")
    if body.kind not in T.KINDS:
        raise HTTPException(400, "类型不对")
    p.update(name=body.name.strip(), subject=body.subject, stage=body.stage, kind=body.kind)
    try:
        tid = T.save(conn, p, body.replace_id)
    except T.TaxError as e:
        raise HTTPException(400, str(e))
    return {"id": tid, "items": T.list_all(conn)}


class TaxUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=60)
    enabled: bool | None = None
    subject: str | None = None
    stage: str | None = None


@router.put("/api/taxonomies/{tid}")
def update_taxonomy(tid: str, body: TaxUpdate, conn: sqlite3.Connection = Depends(lib_db)):
    if conn.execute("SELECT 1 FROM taxonomies WHERE id=?", (tid,)).fetchone() is None:
        raise HTTPException(404, "找不到这套图谱")
    f = body.model_fields_set
    if "subject" in f and body.subject not in SUBJECTS + [""]:
        raise HTTPException(400, "学科不对")
    if "stage" in f and body.stage not in ("", "小学", "初中", "高中"):
        raise HTTPException(400, "学段不对")
    for k in ("name", "subject", "stage"):
        if k in f and getattr(body, k) is not None:
            conn.execute(f"UPDATE taxonomies SET {k}=?, updated_at=? WHERE id=?", (getattr(body, k), now_iso(), tid))
    if "enabled" in f and body.enabled is not None:
        conn.execute("UPDATE taxonomies SET enabled=?, updated_at=? WHERE id=?", (1 if body.enabled else 0,
                                                                                   now_iso(), tid))
    return {"items": T.list_all(conn)}


class PasswordIn(BaseModel):
    password: str | None = None


@router.post("/api/taxonomies/{tid}/delete")
def delete_taxonomy(tid: str, body: PasswordIn, request: Request, conn: sqlite3.Connection = Depends(lib_db),
                    aconn: sqlite3.Connection = Depends(app_db)):
    require_password(aconn, request, body.password)
    T.delete(conn, tid)
    return {"items": T.list_all(conn)}


@router.get("/api/taxonomies/{tid}/export")
def export_taxonomy(tid: str, conn: sqlite3.Connection = Depends(lib_db)):
    try:
        text = T.export_tsv(conn, tid)
    except T.TaxError as e:
        raise HTTPException(404, str(e))
    name = conn.execute("SELECT name FROM taxonomies WHERE id=?", (tid,)).fetchone()["name"]
    from urllib.parse import quote
    return Response("﻿" + text, media_type="text/tab-separated-values; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}.tsv"})


@router.get("/api/taxonomies/{tid}/tree")
def taxonomy_tree(tid: str, all: bool = False, conn: sqlite3.Connection = Depends(lib_db)):
    """all：连停用的也给（编辑页用）。"""
    return {"tree": T.tree(conn, tid, all)}


# ---------- 图谱编辑：新建、改名改说明、停用/恢复、移动；旧版本 ----------

class NodeIn(BaseModel):
    parent_id: str | None = None
    name: str = ""
    note: str = ""


class NodeUpdate(BaseModel):
    name: str | None = None
    note: str | None = None


class MoveIn(BaseModel):
    parent_id: str | None = None


def _edit(fn, *a):
    try:
        return fn(*a)
    except E.EditError as e:
        raise HTTPException(400, str(e))


@router.post("/api/taxonomies/{tid}/nodes")
def create_node(tid: str, body: NodeIn, conn: sqlite3.Connection = Depends(lib_db)):
    nid = _edit(E.create, conn, tid, body.parent_id, body.name, body.note)
    return E.node_info(conn, nid)


@router.put("/api/kp/nodes/{nid}")
def update_node(nid: str, body: NodeUpdate, conn: sqlite3.Connection = Depends(lib_db)):
    _edit(E.update, conn, nid, body.name, body.note)
    return E.node_info(conn, nid)


@router.post("/api/kp/nodes/{nid}/disable")
def disable_node(nid: str, conn: sqlite3.Connection = Depends(lib_db)):
    _edit(E.set_disabled, conn, nid, True)
    return E.node_info(conn, nid)


@router.post("/api/kp/nodes/{nid}/enable")
def enable_node(nid: str, conn: sqlite3.Connection = Depends(lib_db)):
    _edit(E.set_disabled, conn, nid, False)
    return E.node_info(conn, nid)


@router.post("/api/kp/nodes/{nid}/move")
def move_node(nid: str, body: MoveIn, conn: sqlite3.Connection = Depends(lib_db)):
    _edit(E.move, conn, nid, body.parent_id)
    return E.node_info(conn, nid)


@router.get("/api/kp/nodes/{nid}")
def get_node(nid: str, conn: sqlite3.Connection = Depends(lib_db)):
    return _edit(E.node_info, conn, nid)


@router.get("/api/taxonomies/{tid}/versions")
def tax_versions(tid: str, conn: sqlite3.Connection = Depends(lib_db)):
    return {"items": E.versions(conn, tid)}


@router.post("/api/taxonomies/{tid}/versions/{vid}/restore")
def tax_restore(tid: str, vid: str, conn: sqlite3.Connection = Depends(lib_db)):
    _edit(E.restore, conn, tid, vid)
    return {"items": E.versions(conn, tid)}


@router.get("/api/kp/search")
def kp_search(q: str = "", subject: str = "", conn: sqlite3.Connection = Depends(lib_db)):
    return {"items": T.search(conn, q[:40], subject)}


class KpsIn(BaseModel):
    node_ids: list[str]


@router.put("/api/questions/{qid}/kps")
def set_kps(qid: str, body: KpsIn, conn: sqlite3.Connection = Depends(lib_db)):
    try:
        return {"kps": T.set_question_kps(conn, qid, body.node_ids[:10])}
    except KeyError:
        raise HTTPException(404, "找不到这道题")
    except T.TaxError as e:
        raise HTTPException(400, str(e))


class TagOneIn(BaseModel):
    replace_manual: bool = False    # true：手动改过的知识点也替换（挂成功才替换）


@router.post("/api/questions/{qid}/tag")
def tag_one(qid: str, body: TagOneIn, conn: sqlite3.Connection = Depends(lib_db),
            aconn: sqlite3.Connection = Depends(app_db)):
    """单独给这道题重新挂知识点（只发文字，等几秒到几十秒）。"""
    from ..services import tagging
    guard.question(conn, qid)
    q = conn.execute("SELECT status, stem, kp_edited FROM questions WHERE id=?", (qid,)).fetchone()
    if q["status"] != "done" or not (q["stem"] or "").strip():
        raise HTTPException(400, "这道题还没有识别出文字，先识别或手动填好题干")
    if q["kp_edited"] and not body.replace_manual:
        raise HTTPException(409, "这道题的知识点你改过，确认要替换才能重新挂")
    if not conn.execute("SELECT 1 FROM taxonomies WHERE enabled=1").fetchone():
        raise HTTPException(400, "还没有导入知识点图谱，请到 设置 → 图谱 里导入")
    st = recognizer.status(aconn)
    if not any(c["ready"] for c in st["chain"]):
        raise HTTPException(400, "识别模型还没配置好，请到 设置 → 识别 里配置")
    res = tagging.tag_question(conn, aconn, qid, force=True, replace_manual=body.replace_manual)
    r = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    row = recognizer.question_row(r)
    return {"result": res, "kps": T.question_kps(conn, qid), "kp_note": row["kp_note"], "kp_status": row["kp_status"],
            "subject": r["subject"]}


class TagIn(BaseModel):
    force: bool = False         # true：没人改过的题全部重新挂


@router.post("/api/batches/{bid}/tag")
def tag_batch(bid: str, body: TagIn, conn: sqlite3.Connection = Depends(lib_db),
              aconn: sqlite3.Connection = Depends(app_db)):
    guard.batch(conn, bid)
    b = conn.execute("SELECT task_id FROM batches WHERE id=?", (bid,)).fetchone()
    if b is None:
        raise HTTPException(404, "找不到这一批")
    if b["task_id"]:
        t = aconn.execute("SELECT status FROM tasks WHERE id=?", (b["task_id"],)).fetchone()
        if t and t["status"] in ("queued", "running"):
            raise HTTPException(409, "这一批正在处理、切题或识别，请稍等")
    if not conn.execute("SELECT 1 FROM taxonomies WHERE enabled=1").fetchone():
        raise HTTPException(400, "还没有导入知识点图谱，请到 设置 → 图谱 里导入")
    st = recognizer.status(aconn)
    if not any(c["ready"] for c in st["chain"]):
        raise HTTPException(400, "识别模型还没配置好，请到 设置 → 识别 里配置")
    n = conn.execute("SELECT COUNT(*) FROM questions WHERE batch_id=? AND status='done'", (bid,)).fetchone()[0]
    tid = queue.enqueue(aconn, "batch.tag", {"batch_id": bid, "force": body.force}, title="挂知识点",
                        timeout_s=120 + 60 * max(1, n))
    conn.execute("UPDATE batches SET task_id=?, updated_at=? WHERE id=?", (tid, now_iso(), bid))
    return {"started": True}
