"""快速组卷（网页）和智能体接口（Hermes）。

智能体接口在 /api/agent/ 下，用"接口密钥"访问（请求头 Authorization: Bearer 密钥），不用登录、不用 CSRF。
只开放：看孩子列表、快速组卷、查卷子状态、下载卷子 PDF。删除、恢复、改设置之类的都不开放。
密钥在设置页生成，只显示一次；数据库里只存它的 hash。
"""
import hashlib
import hmac
import json
import secrets
import sqlite3
import time
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel

from .. import config
from ..core import security, settings
from ..core.timeutil import now_iso
from ..db.app_db import open_app_db
from ..db.conn import connect
from ..services import importer, quick, recognizer
from ..tasks import queue
from .deps import app_db, client_ip, lib_db, require_password

router = APIRouter()
KEY = "_agent.key"


def _hash(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


def check_agent(request: Request) -> JSONResponse | None:
    """中间件调用：/api/agent/ 下的请求检查密钥。通过返回 None。"""
    auth = request.headers.get("authorization", "")
    tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    ip = "agent:" + client_ip(request)          # 和网页登录分开计数，Hermes 填错密钥不会锁住网页登录
    conn = open_app_db()
    try:
        left = security.lock_remaining_minutes(conn, ip)
        if left:
            return JSONResponse({"detail": f"密钥错误次数过多，请 {left} 分钟后再试"}, status_code=429)
        k = settings.get_internal(conn, KEY)
        if not k:
            return JSONResponse({"detail": "还没有生成接口密钥（网页：设置 → 安全 → 接口密钥）"}, status_code=401)
        if not tok or not hmac.compare_digest(_hash(tok), k["hash"]):
            security.record_attempt(conn, ip, False)
            return JSONResponse({"detail": "接口密钥不对"}, status_code=401)
        k["last_used"] = now_iso()
        settings.set_internal(conn, KEY, k)
    finally:
        conn.close()
    return None


def _log(aconn, what: str, ok: bool, ms: int, req: dict, resp: dict) -> None:
    aconn.execute("DELETE FROM api_logs WHERE service LIKE 'agent.%' AND id NOT IN (SELECT id FROM api_logs"
                  " WHERE service LIKE 'agent.%' ORDER BY id DESC LIMIT 499)")
    aconn.execute("INSERT INTO api_logs(at, service, ok, ms, request, response) VALUES (?,?,?,?,?,?)",
                  (now_iso(), what, 1 if ok else 0, ms, json.dumps(req, ensure_ascii=False)[:2000],
                   json.dumps(resp, ensure_ascii=False)[:2000]))


# ---------- 密钥管理（网页，要登录和密码） ----------

@router.get("/api/agent-key")
def key_info(aconn: sqlite3.Connection = Depends(app_db)):
    k = settings.get_internal(aconn, KEY)
    logs = [dict(r) for r in aconn.execute("SELECT at, service, ok, ms FROM api_logs WHERE service LIKE 'agent.%'"
                                           " ORDER BY id DESC LIMIT 10")]
    return {"exists": bool(k), "last4": k["last4"] if k else "", "created_at": k["created_at"] if k else "",
            "last_used": k.get("last_used", "") if k else "", "logs": logs}


class PwIn(BaseModel):
    password: str | None = None


@router.post("/api/agent-key")
def key_create(body: PwIn, request: Request, aconn: sqlite3.Connection = Depends(app_db)):
    """生成新密钥（旧的立即作废）。明文只在这里返回一次。"""
    require_password(aconn, request, body.password)
    tok = "wq_" + secrets.token_urlsafe(32)
    settings.set_internal(aconn, KEY, {"hash": _hash(tok), "last4": tok[-4:], "created_at": now_iso()})
    return {"key": tok}


@router.post("/api/agent-key/delete")
def key_delete(body: PwIn, request: Request, aconn: sqlite3.Connection = Depends(app_db)):
    require_password(aconn, request, body.password)
    settings.set_internal(aconn, KEY, None)
    return {"ok": True}


# ---------- 快速组卷（网页和接口共用） ----------

TOTAL_MB = 150         # 一次快速组卷所有图片加起来的上限（全部要读进内存处理）


def _read_images(files: list[UploadFile], max_mb: int) -> list[tuple[str, bytes]]:
    out, total = [], 0
    if len(files) > quick.MAX_IMAGES:
        raise HTTPException(400, f"一次最多 {quick.MAX_IMAGES} 张")
    for f in files:
        data = f.file.read(max_mb * 1024 * 1024 + 1)
        if len(data) > max_mb * 1024 * 1024:
            raise HTTPException(413, f"「{f.filename}」超过 {max_mb}MB")
        total += len(data)
        if total > TOTAL_MB * 1024 * 1024:
            raise HTTPException(413, f"图片加起来超过 {TOTAL_MB}MB，请分几次组卷")
        if data:
            out.append((f.filename or "图片", data))
    return out


def _start(conn, aconn, child_id: str, images, title: str, recognize: bool, columns: int | None,
           origin: str) -> dict:
    note = ""
    if recognize and not recognizer.status(aconn)["ready"]:
        recognize, note = False, "识别模型现在用不了，已直接用图片排版"
    layout = None
    if columns in (1, 2):
        from ..papers import service as P
        layout = {**P.last_layout(aconn), "columns": columns}
    try:
        r = quick.create(conn, aconn, importer.main_files(), child_id, images, title.strip()[:60], recognize, layout,
                         origin)
    except quick.QuickError as e:
        raise HTTPException(400, str(e))
    n = len(r["question_ids"])
    tid = queue.enqueue(aconn, "quick.paper", {"batch_id": r["batch_id"], "paper_id": r["paper_id"],
                                                "recognize": r["recognize"]},
                        title="快速组卷", timeout_s=180 + (90 if recognize else 5) * n, max_attempts=1,
                        priority=10)        # 排在备份、大批识别前面
    conn.execute("UPDATE papers SET task_id=?, status='rendering', error='' WHERE id=?", (tid, r["paper_id"]))
    return {"paper_id": r["paper_id"], "questions": n, "recognize": r["recognize"], "note": note}


@router.post("/api/quick-paper")
def quick_paper_web(child_id: str = Form(""), title: str = Form(""), recognize: bool = Form(True),
                          columns: int | None = Form(None), files: list[UploadFile] = File(...)):
    aconn = open_app_db()
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        images = _read_images(files, settings.get(aconn, "import.max_file_mb"))
        return _start(conn, aconn, child_id, images, title, recognize, columns, "quick")
    finally:
        conn.close()
        aconn.close()


# ---------- 智能体接口（Hermes） ----------

@router.get("/api/agent/children")
def agent_children(conn: sqlite3.Connection = Depends(lib_db)):
    return {"items": [{"id": r["id"], "name": r["name"]} for r in
                      conn.execute("SELECT id, name FROM children ORDER BY sort, created_at")]}


def _find_child(conn, child: str) -> str:
    """不说给谁：用默认孩子；没有默认孩子就记为"未指定"（以后在题库里改归属）。"""
    from .children import default_child
    if not child:
        return default_child(conn)
    rows = conn.execute("SELECT id, name FROM children ORDER BY sort, created_at").fetchall()
    for r in rows:
        if child in (r["id"], r["name"]):
            return r["id"]
    raise HTTPException(400, f"找不到孩子「{child}」，现有：" + ("、".join(r["name"] for r in rows) or "（还没有）"))


def _paper_state(conn, aconn, pid: str) -> dict:
    p = conn.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
    if p is None:
        raise HTTPException(404, "找不到这张卷子")
    t = aconn.execute("SELECT status, progress, message, error FROM tasks WHERE id=?", (p["task_id"],)).fetchone() \
        if p["task_id"] else None
    status = p["status"]
    if t and t["status"] in ("failed", "canceled") and status == "rendering":
        status = "failed"
    v = conn.execute("SELECT pages FROM paper_versions WHERE paper_id=? AND version=?", (pid, p["version"])).fetchone()
    return {"paper_id": pid, "status": status, "title": p["title"], "code": p["code"],
            "pages": v["pages"] if v else 0, "progress": t["progress"] if t else 100,
            "message": (t["message"] if t else "") or "", "error": p["error"] or (t["error"] if t else "") or "",
            "pdf_url": f"/api/agent/papers/{pid}/pdf"}


def _pdf_response(conn, pid: str) -> Response:
    from ..papers import service as P
    path, v = P.pdf_path(conn, importer.main_files(), pid)
    p = P.get_row(conn, pid)
    name = f"{p['title']}-{p['code']}.pdf"
    return Response(path.read_bytes(), media_type="application/pdf",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
                             "X-Paper-Id": pid, "X-Paper-Code": p["code"], "X-Paper-Pages": str(v["pages"])})


@router.post("/api/agent/quick-paper")
def agent_quick_paper(child: str = Form(""), title: str = Form(""), recognize: bool = Form(True),
                            columns: int | None = Form(None), wait: int = Form(240),
                            files: list[UploadFile] = File(...)):
    """上传几张单题图片，组成一张练习卷。wait 秒内做好就直接返回 PDF，否则返回卷子编号，之后再取。"""
    t0 = time.time()
    aconn = open_app_db()
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    req = {"child": child, "title": title, "recognize": recognize, "columns": columns, "files": len(files)}
    try:
        try:
            cid = _find_child(conn, child.strip())
            images = _read_images(files, settings.get(aconn, "import.max_file_mb"))
            r = _start(conn, aconn, cid, images, title, recognize, columns, "agent")
        except HTTPException as e:
            _log(aconn, "agent.quick-paper", False, int((time.time() - t0) * 1000), req, {"error": e.detail})
            raise
        pid = r["paper_id"]
        end = time.time() + max(0, min(wait, 600))
        st = _paper_state(conn, aconn, pid)
        while st["status"] == "rendering" and time.time() < end:
            time.sleep(1)
            st = _paper_state(conn, aconn, pid)
        _log(aconn, "agent.quick-paper", st["status"] != "failed", int((time.time() - t0) * 1000), req,
             {**st, "note": r["note"]})
        if st["status"] == "ready":
            resp = _pdf_response(conn, pid)
            if r["note"]:
                resp.headers["X-Note"] = quote(r["note"])
            return resp
        if st["status"] == "failed":
            raise HTTPException(500, st["error"] or "生成失败")
        return JSONResponse({**st, "note": r["note"], "detail": "还在生成，请稍后用 pdf_url 取"}, status_code=202)
    finally:
        conn.close()
        aconn.close()


@router.get("/api/agent/papers/{pid}")
def agent_paper(pid: str, conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    return _paper_state(conn, aconn, pid)


@router.get("/api/agent/papers/{pid}/pdf")
def agent_paper_pdf(pid: str, conn: sqlite3.Connection = Depends(lib_db), aconn: sqlite3.Connection = Depends(app_db)):
    st = _paper_state(conn, aconn, pid)
    if st["status"] == "rendering":
        return JSONResponse({**st, "detail": "还在生成"}, status_code=202)
    if st["status"] != "ready":
        raise HTTPException(500, st["error"] or "生成失败")
    return _pdf_response(conn, pid)
