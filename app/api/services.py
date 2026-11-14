"""设置 → 服务：切题引擎、密钥（只写不读）、测试调用、调用记录。"""
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core import secrets
from ..services import splitter
from ..split import ENGINES, SplitError, get_engine
from .deps import app_db, require_password

router = APIRouter(prefix="/api/services")


@router.get("")
def overview(conn: sqlite3.Connection = Depends(app_db)):
    get_engine("local")   # 确保各引擎已登记
    engines = []
    for name, cls in ENGINES.items():
        ok, msg = cls(conn).configured()
        engines.append({"name": name, "label": cls.label, "ready": ok, "message": msg})
    return {"secrets": secrets.describe(), "engines": engines, "status": splitter.engine_status(conn)}


class SecretIn(BaseModel):
    value: str
    password: str


@router.put("/secrets/{key}")
def set_secret(key: str, body: SecretIn, request: Request, conn: sqlite3.Connection = Depends(app_db)):
    require_password(conn, request, body.password)
    if key not in secrets.KEYS:
        raise HTTPException(404, "没有这个密钥项")
    try:
        secrets.set_value(key, body.value)
    except ValueError as e:
        raise HTTPException(400, str(e))
    # 换了百度密钥，旧令牌作废
    if key.startswith("baidu."):
        conn.execute("DELETE FROM settings WHERE key='_baidu.token'")
    splitter.clear_down(conn, key.split(".")[0])
    from ..services import recognizer
    recognizer.clear_down(conn, key.split(".")[0])
    return {"items": secrets.describe()}


def _sample_page() -> tuple[bytes, int, int]:
    """内置样图：一页带题号的练习题。"""
    w, h = 1240, 1754
    img = np.full((h, w, 3), 255, np.uint8)
    y = 140
    for q in range(1, 6):
        cv2.putText(img, f"{q}. Calculate:", (90, y), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2, cv2.LINE_AA)
        for k in range(3):
            y += 52
            cv2.putText(img, f"   ({k + 1})  {q * 12 + k} x {k + 3} + {q + 5} = ______", (90, y),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2, cv2.LINE_AA)
        y += 120
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])
    return buf.tobytes(), w, h


class TestIn(BaseModel):
    engine: str


@router.post("/test")
def test_engine(body: TestIn, conn: sqlite3.Connection = Depends(app_db)):
    if body.engine not in ENGINES and body.engine not in ("baidu", "aliyun", "local"):
        raise HTTPException(404, "没有这个服务")
    eng = get_engine(body.engine, conn)
    ok, msg = eng.configured()
    if not ok:
        raise HTTPException(400, msg)
    capped = splitter.over_cap(conn, body.engine)
    if capped:
        raise HTTPException(400, capped + "。可以在上面调高每月上限")
    data, w, h = _sample_page()
    t0 = time.monotonic()
    try:
        if body.engine == "local":
            # 本地识别模型占几百 MB 内存，放到临时子进程里跑，跑完就释放
            try:
                r = subprocess.run([sys.executable, "-m", "app.split.local", str(w), str(h)], input=data,
                                   capture_output=True, timeout=180, cwd=str(Path(__file__).resolve().parents[2]))
            except subprocess.TimeoutExpired:
                raise SplitError("本地切题超时")
            if r.returncode != 0:
                tail = r.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or ["未知错误"]
                raise SplitError(f"本地切题出错：{tail[0][:200]}")
            qs = [None] * int(r.stdout.decode().strip() or 0)
        else:
            qs = eng.split(data, w, h)
    except SplitError as e:
        raise HTTPException(400, str(e))
    splitter.add_usage(conn, body.engine)
    if qs:
        splitter.clear_down(conn, body.engine)
    return {"ok": True, "questions": len(qs), "ms": int((time.monotonic() - t0) * 1000)}


@router.get("/logs")
def logs(limit: int = 20, conn: sqlite3.Connection = Depends(app_db)):
    limit = max(1, min(limit, 100))
    rows = conn.execute("SELECT * FROM api_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return {"items": [dict(r) for r in rows]}
