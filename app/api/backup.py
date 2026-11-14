"""备份（下载）、恢复（上传）、导出题目、导入题目包。"""
import os
import secrets
import signal
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import config, state
from ..services import backup, exchange, importer
from ..tasks import queue
from .deps import app_db, lib_db, require_password

router = APIRouter()

EXPORT_DIR = config.TMP_DIR / "exports"
UPLOAD_DIR = config.TMP_DIR / "uploads"
_tokens: dict[str, float] = {}          # 恢复用的一次性凭证（输对密码后 30 分钟内有效）


async def _save_stream(request: Request, dest: Path) -> int:
    """把请求体（整个文件）边收边写到磁盘，不进内存。"""
    dest.parent.mkdir(parents=True, exist_ok=True)
    size = int(request.headers.get("content-length") or 0)
    if size and shutil_free() < size * 2.2 + (200 << 20):
        raise HTTPException(507, f"硬盘空间不够：这个文件 {size >> 20} MB，解压还要差不多一样大的空间")
    n = 0
    with open(dest, "wb") as f:
        async for chunk in request.stream():
            f.write(chunk)
            n += len(chunk)
    if n == 0:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, "没有收到文件")
    return n


def shutil_free() -> int:
    import shutil
    return shutil.disk_usage(config.DATA_DIR).free


def _ascii_name(name: str) -> str:
    import re
    stem, dot, ext = name.rpartition(".")
    a = re.sub(r"[^A-Za-z0-9._-]+", "", stem).strip("-_.") or "wqbook"
    a = a if a.startswith("wqbook") else "wqbook-" + a
    return f"{a}.{ext}" if dot else a


def _download(path: Path, name: str, mime: str) -> FileResponse:
    return FileResponse(path, media_type=mime,
                        # 先给一个纯英文的名字，再给中文名（大多数浏览器用后面那个）
                        headers={"Content-Disposition": f"attachment; filename=\"{_ascii_name(name)}\"; filename*=UTF-8''{quote(name)}",
                                 "Cache-Control": "no-store"})


# ---------- 备份 ----------

def _backup_task(aconn):
    return aconn.execute("SELECT id, status, progress, message, error, result FROM tasks WHERE type='backup.create'"
                         " ORDER BY created_at DESC LIMIT 1").fetchone()


@router.get("/api/backup")
def info(aconn: sqlite3.Connection = Depends(app_db)):
    t = _backup_task(aconn)
    return {"latest": backup.latest(), "task": dict(t) if t else None, "staged": backup.staged_manifest(),
            "old": backup.old_copies(), "free": shutil_free()}


class CreateIn(BaseModel):
    date_from: str = ""        # 时间段备份：按最后修改时间，YYYY-MM-DD；空表示从最早 / 到现在
    date_to: str = ""


def _date(d: str) -> str:
    if not d:
        return ""
    try:
        return datetime.strptime(d, "%Y-%m-%d").date().isoformat()
    except ValueError:
        raise HTTPException(400, "日期格式不对")


@router.post("/api/backup/create")
def create(body: CreateIn | None = None, aconn: sqlite3.Connection = Depends(app_db)):
    body = body or CreateIn()
    a, b = _date(body.date_from), _date(body.date_to)
    if a and b and a > b:
        raise HTTPException(400, "开始日期不能晚于结束日期")
    t = _backup_task(aconn)
    if t and t["status"] in ("queued", "running"):
        raise HTTPException(409, "正在生成备份，请稍等")
    tid = queue.enqueue(aconn, "backup.create", {"date_from": a, "date_to": b}, timeout_s=6 * 3600, max_attempts=1)
    return {"task_id": tid}


@router.get("/api/backup/file/{name}")
def download(name: str):
    try:
        p = backup.file_path(name)
    except KeyError:
        raise HTTPException(404, "备份文件不在了，请重新生成")
    return _download(p, name, "application/zip")


@router.post("/api/backup/delete")
def delete_latest():
    backup.delete_latest()
    return {"ok": True}


class PasswordIn(BaseModel):
    password: str | None = None


class TokenIn(BaseModel):
    token: str


def _check_token(token: str) -> None:
    now = time.time()
    for k, exp in list(_tokens.items()):
        if exp < now:
            _tokens.pop(k, None)
    if token not in _tokens:
        raise HTTPException(403, "确认已过期，请重新输入密码")


@router.post("/api/backup/restore/auth")
def restore_auth(body: PasswordIn, request: Request, aconn: sqlite3.Connection = Depends(app_db)):
    require_password(aconn, request, body.password)
    tok = secrets.token_urlsafe(24)
    _tokens[tok] = time.time() + 1800
    return {"token": tok}


@router.put("/api/backup/restore/upload")
async def restore_upload(token: str, request: Request):
    _check_token(token)
    dest = UPLOAD_DIR / "restore.zip"
    await _save_stream(request, dest)
    try:
        m = backup.stage(dest)
    except backup.BackupError as e:
        raise HTTPException(400, str(e))
    finally:
        dest.unlink(missing_ok=True)
    return {"staged": m}


def _restart_later() -> None:
    """恢复要重启程序：正常退出后，容器会自动重新启动（restart: unless-stopped）。"""
    if not state.allow_restart:
        return
    threading.Timer(1.5, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()


@router.post("/api/backup/restore/confirm")
def restore_confirm(body: TokenIn):
    _check_token(body.token)
    try:
        backup.confirm()
    except backup.BackupError as e:
        raise HTTPException(400, str(e))
    _tokens.pop(body.token, None)
    _restart_later()
    return {"ok": True, "restarting": state.allow_restart}


@router.put("/api/backup/merge/upload")
async def merge_upload(token: str, request: Request, aconn: sqlite3.Connection = Depends(app_db)):
    """合并导入：上传一个备份文件，检查后放进后台任务合并。多个文件就一个一个传。"""
    _check_token(token)
    _tokens[token] = time.time() + 1800          # 连续导入多个文件时延长有效期
    dest = UPLOAD_DIR / f"merge-{secrets.token_hex(6)}.zip"
    await _save_stream(request, dest)
    try:
        m = backup.read_manifest(dest)
    except backup.BackupError as e:
        dest.unlink(missing_ok=True)
        raise HTTPException(400, str(e))
    tid = queue.enqueue(aconn, "backup.merge", {"path": str(dest)}, title="合并导入备份",
                        timeout_s=6 * 3600, max_attempts=1)
    return {"task_id": tid, "manifest": m}


@router.get("/api/backup/task/{tid}")
def task_status(tid: str, aconn: sqlite3.Connection = Depends(app_db)):
    import json as _json
    t = aconn.execute("SELECT id, type, status, progress, message, error, result FROM tasks WHERE id=?"
                      " AND type IN ('backup.create','backup.merge')", (tid,)).fetchone()
    if t is None:
        raise HTTPException(404, "找不到这个任务")
    d = dict(t)
    d["result"] = _json.loads(d["result"]) if d["result"] else None
    return d


@router.post("/api/backup/restore/cancel")
def restore_cancel():
    backup.cancel_restore()
    return {"ok": True}


class OldIn(BaseModel):
    name: str
    password: str | None = None


@router.post("/api/backup/old/delete")
def delete_old(body: OldIn, request: Request, aconn: sqlite3.Connection = Depends(app_db)):
    require_password(aconn, request, body.password)
    try:
        backup.delete_old(body.name)
    except KeyError:
        raise HTTPException(404, "找不到")
    return {"ok": True}


# ---------- 导出、导入题目 ----------

class ExportIn(BaseModel):
    format: str = "excel"                        # excel / package / pages（原页面）
    pages_as: str = "pdf"                        # 原页面：pdf / zip
    mark: bool = False                           # 原页面：用红框标出选中的题
    question_ids: list[str] | None = Field(default=None, max_length=exchange.MAX_EXPORT)
    filters: dict = Field(default_factory=dict)  # 和题库的筛选一样：child_id、subject、range……


@router.post("/api/export")
def export(body: ExportIn, conn: sqlite3.Connection = Depends(lib_db)):
    if body.format not in ("excel", "package", "pages"):
        raise HTTPException(400, "格式不对")
    f = {k: v for k, v in body.filters.items() if k in ("child_id", "subject", "qtype", "grade", "range", "flag",
                                                         "q", "kp", "purpose", "mastery")
         and isinstance(v, str)}
    rows = exchange.select(conn, f, body.question_ids)
    if not rows:
        raise HTTPException(400, "没有可以导出的题")
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    for p in EXPORT_DIR.iterdir():                # 旧的导出文件超过一天就删
        if time.time() - p.stat().st_mtime > 86400:
            p.unlink(missing_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    if body.format == "pages":
        from ..services import origpages
        name = f"原页面-{stamp}." + ("zip" if body.pages_as == "zip" else "pdf")
        try:
            r = origpages.export(conn, importer.main_files(), rows, EXPORT_DIR / name,
                                 "zip" if body.pages_as == "zip" else "pdf", body.mark)
        except ValueError as e:
            raise HTTPException(400, str(e))
        return {"name": name, "count": len(rows) - r["skipped"], "pages": r["pages"], "skipped": r["skipped"]}
    if body.format == "excel":
        name = f"错题清单-{stamp}.xlsx"
        n = exchange.export_excel(conn, rows, EXPORT_DIR / name)
    else:
        name = f"题目包-{stamp}.zip"
        n = exchange.export_package(conn, importer.main_files(), rows, EXPORT_DIR / name)
    return {"name": name, "count": n}


@router.get("/api/export/file/{name}")
def export_file(name: str):
    p = (EXPORT_DIR / name).resolve()
    if p.parent != EXPORT_DIR.resolve() or not p.exists():
        raise HTTPException(404, "文件不在了，请重新导出")
    mime = ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" if name.endswith(".xlsx")
            else "application/pdf" if name.endswith(".pdf") else "application/zip")
    return _download(p, name, mime)


@router.put("/api/import/package")
async def import_package(child_id: str, request: Request):
    dest = UPLOAD_DIR / f"import-{secrets.token_hex(6)}.zip"
    await _save_stream(request, dest)
    from ..db.conn import connect
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        return exchange.import_package(conn, importer.main_files(), dest, child_id)
    except exchange.ExchangeError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()
        dest.unlink(missing_ok=True)
