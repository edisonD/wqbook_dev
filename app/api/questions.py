"""识别：发起识别、修改题目、测试模型。"""
import sqlite3
import time

import cv2
import numpy as np
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field

from ..core import settings
from ..core.timeutil import now_iso
from ..recog import prompt
from ..recog.llm import PRESETS, LLMError, chat_image, configured
from ..services import importer, qfigs, recognizer
from ..tasks import queue
from . import guard
from .deps import app_db, lib_db

router = APIRouter()


def _busy(conn, aconn, bid) -> bool:
    b = conn.execute("SELECT task_id FROM batches WHERE id=?", (bid,)).fetchone()
    if b and b["task_id"]:
        t = aconn.execute("SELECT status FROM tasks WHERE id=?", (b["task_id"],)).fetchone()
        return bool(t and t["status"] in ("queued", "running"))
    return False


def _enqueue(conn, aconn, bid: str, question_ids: list[str] | None = None) -> str:
    n = len(question_ids) if question_ids else conn.execute(
        "SELECT COUNT(*) FROM questions WHERE batch_id=? AND status='pending'", (bid,)).fetchone()[0]
    tid = queue.enqueue(aconn, "batch.recognize", {"batch_id": bid, "question_ids": question_ids},
                        title="识别题目", timeout_s=120 + 150 * max(1, n))
    conn.execute("UPDATE batches SET task_id=?, updated_at=? WHERE id=?", (tid, now_iso(), bid))
    if question_ids:
        conn.execute("UPDATE questions SET status='pending' WHERE batch_id=? AND id IN (%s)"
                     % ",".join("?" * len(question_ids)), (bid, *question_ids))
    return tid


class RecognizeIn(BaseModel):
    dry_run: bool = False                    # true：只看看会新增、移出多少题
    question_ids: list[str] | None = None    # 只重新识别这几题
    force: bool = False                      # true：不管“选完题自动识别”开没开，都开始识别


@router.post("/api/batches/{bid}/recognize")
def recognize(bid: str, body: RecognizeIn, conn: sqlite3.Connection = Depends(lib_db),
              aconn: sqlite3.Connection = Depends(app_db)):
    if conn.execute("SELECT 1 FROM batches WHERE id=?", (bid,)).fetchone() is None:
        raise HTTPException(404, "找不到这一批")
    if body.question_ids and not conn.execute(
            "SELECT 1 FROM questions WHERE batch_id=? AND page_id<>'detached' AND id IN (%s) LIMIT 1"
            % ",".join("?" * len(body.question_ids)), (bid, *body.question_ids)).fetchone():
        raise HTTPException(400, "原照片已经删除，不能重新识别")
    guard.batch(conn, bid)
    if body.dry_run:
        pl = recognizer.plan(conn, bid)
        return {k: (len(v) if isinstance(v, list) else v) for k, v in pl.items()}
    if _busy(conn, aconn, bid):
        raise HTTPException(409, "这一批正在处理、切题或识别，请稍等")
    st = recognizer.status(aconn)
    if body.question_ids:
        valid = {r["id"] for r in conn.execute("SELECT id FROM questions WHERE batch_id=? AND page_id<>'detached'",
                                               (bid,))}
        ids = [i for i in body.question_ids if i in valid]
        if not ids:
            raise HTTPException(400, "原照片已经删除，不能重新识别" if body.question_ids else "没有可识别的题")
        if not st["ready"]:
            raise HTTPException(400, st["message"] + "，请到 设置 → 识别 里配置")
        _enqueue(conn, aconn, bid, ids)
        return {"started": True, "questions": len(ids)}
    res = recognizer.apply_plan(conn, importer.main_files(), bid)
    pending = conn.execute("SELECT COUNT(*) FROM questions WHERE batch_id=? AND status='pending'",
                           (bid,)).fetchone()[0]
    started = False
    if pending and st["ready"] and (body.force or settings.get(aconn, "recog.auto")):
        _enqueue(conn, aconn, bid)
        started = True
    return {**res, "pending": pending, "started": started, "message": "" if st["ready"] else st["message"]}


class QuestionUpdate(BaseModel):
    stem: str | None = Field(default=None, max_length=5000)
    options: list[str] | None = None
    subject: str | None = None
    qtype: str | None = None
    fig_scale: dict | None = None             # {"2": 1.5, "a2": "left"}：第 2 张图放大到 150%、靠左
    no_fig: bool | None = None                # 系统认为有图，其实没有：人删掉它


class FigDelete(BaseModel):
    """删图时编辑页上现在的文字和插图设置（对应的图标记要一起去掉，所以一起保存）。"""
    stem: str = Field(default="", max_length=5000)
    options: list[str] = []
    fig_scale: dict = {}


@router.post("/api/questions/{qid}/reviewed")
def mark_reviewed(qid: str, conn: sqlite3.Connection = Depends(lib_db)):
    """“要看一下”的题，人看过觉得没问题：清掉提醒（不改文字）。"""
    n = conn.execute("UPDATE questions SET review=0, problem='', updated_at=? WHERE id=? AND review=1",
                     (now_iso(), qid)).rowcount
    if not n and conn.execute("SELECT 1 FROM questions WHERE id=?", (qid,)).fetchone() is None:
        raise HTTPException(404, "找不到这道题")
    return {"ok": True}


@router.put("/api/questions/{qid}")
def update_question(qid: str, body: QuestionUpdate, conn: sqlite3.Connection = Depends(lib_db)):
    fields = {k: getattr(body, k) for k in body.model_fields_set}
    guard.question(conn, qid)
    if fields.pop("no_fig", None):
        qfigs.no_fig(conn, qid)
    try:
        return recognizer.update_question(conn, qid, fields)
    except KeyError:
        raise HTTPException(404, "找不到这道题")
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.get("/api/questions/{qid}/raw")
def question_raw(qid: str, conn: sqlite3.Connection = Depends(lib_db)):
    q = conn.execute("SELECT raw, model FROM questions WHERE id=?", (qid,)).fetchone()
    if q is None:
        raise HTTPException(404, "找不到这道题")
    return {"raw": q["raw"], "model": q["model"]}


# ---------- 题目预览：卷子上会印成的样子 ----------

def _qboxes(conn, qid):
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if q is None:
        raise HTTPException(404, "找不到这道题")
    boxes = recognizer.group_boxes(conn, q["page_id"], q["grp"])
    return q, boxes


@router.get("/api/questions/{qid}/preview")
def question_preview(qid: str, conn: sqlite3.Connection = Depends(lib_db)):
    """文字重排时插图放多大（占一栏宽度的百分比），以及会不会改用截图。"""
    from ..papers import render as R
    from ..papers import service as P
    q, boxes = _qboxes(conn, qid)
    col = R.PAGE_W - 2 * R.MARGIN_X - 6
    figs = []
    for piece, est in P.figure_pieces(conn, importer.main_files(), q["page_id"], boxes,
                                      R.FONT_SIZES["medium"], {}, q["id"]):
        w = R.fit(est, piece.size, col, 0.75, 55.0, 22.0)
        figs.append({"width_pct": round(w / col * 100, 1)})
    mode, why = P.show_mode(q, "text", len(figs))
    # 不看图的标记数目时会不会改用截图（编辑页上人改标记时，标记数目由页面自己实时检查）
    base, base_why = P.show_mode(q, "text", len(figs), check_marks=False)
    b = conn.execute("SELECT purpose FROM batches WHERE id=?", (q["batch_id"],)).fetchone()
    batch_purpose = b["purpose"] if b else "wrong"
    return {"shown_as": mode, "why": why, "base": base, "base_why": base_why, "figures": figs,
            # 错题还是习题：purpose 实际的，batch_purpose 上传时选的（题自己没改过时两个一样）
            "purpose": q["purpose"] or batch_purpose, "batch_purpose": batch_purpose,
            "fig_scale": P.clean_figset(q["fig_scale"]),
            "claims_fig": P.claims_fig(q, len(figs)),      # 系统认为有图，但一张也没有
            "figs_own": qfigs.owns(conn, qid)}


@router.get("/api/questions/{qid}/page")
def question_page(qid: str, conn: sqlite3.Connection = Depends(lib_db)):
    """这道题所在的整页原照片和这道题的框（看作答痕迹用）。原照片已删除时 404。"""
    from ..services import origpages
    info = origpages.page_info(conn, qid)
    if info is None:
        raise HTTPException(404, "原照片已经删除，没有原页面")
    pages, _ = origpages.collect(conn, [{"id": qid}])
    names = {pg["page_id"]: origpages.file_name(pg, "jpg") for pg in pages}
    for part in info["parts"]:
        part["file_name"] = names.get(part["page_id"], "原页面.jpg")
    info["file_name"] = info["parts"][0]["file_name"]
    return info


@router.get("/api/questions/{qid}/figure/{n}.jpg")
def question_figure(qid: str, n: int, conn: sqlite3.Connection = Depends(lib_db)):
    import io

    from fastapi.responses import Response

    from ..papers import render as R
    from ..papers import service as P
    q, boxes = _qboxes(conn, qid)
    pieces = P.figure_pieces(conn, importer.main_files(), q["page_id"], boxes, R.FONT_SIZES["medium"], {}, q["id"])
    if not 1 <= n <= len(pieces):
        raise HTTPException(404, "没有这张插图")
    im = pieces[n - 1][0]
    im.thumbnail((1200, 1200))
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=88)
    return Response(buf.getvalue(), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=30"})


# ---------- 设置页：识别模型 ----------

@router.get("/api/recog")
def recog_overview(aconn: sqlite3.Connection = Depends(app_db)):
    presets = []
    for name, p in PRESETS.items():
        ok, msg = configured(aconn, name)
        presets.append({"name": name, "label": p["label"], "hint": p["hint"], "key": p["key"],
                        "ready": ok, "message": msg})
    return {"status": recognizer.status(aconn), "presets": presets}


def _sample() -> bytes:
    """内置样题图：一道带分数的计算题（英文字体，NAS 上不一定有中文字体）。"""
    img = np.full((260, 900, 3), 255, np.uint8)
    cv2.putText(img, "3. Calculate:", (30, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (20, 20, 20), 2, cv2.LINE_AA)
    cv2.putText(img, "(1)  125 x 8 + 36 = ______", (60, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2,
                cv2.LINE_AA)
    cv2.putText(img, "(2)  3/4 + 1/8 = ______", (60, 200), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (20, 20, 20), 2,
                cv2.LINE_AA)
    cv2.putText(img, "1036", (520, 125), cv2.FONT_HERSHEY_SCRIPT_SIMPLEX, 1.4, (200, 60, 30), 2, cv2.LINE_AA)
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return buf.tobytes()


class TestIn(BaseModel):
    provider: str


@router.post("/api/recog/test")
def recog_test(body: TestIn, aconn: sqlite3.Connection = Depends(app_db)):
    if body.provider not in PRESETS:
        raise HTTPException(404, "没有这个模型")
    used, cap = recognizer.usage(aconn)
    if cap and used >= cap:
        raise HTTPException(400, f"本月已识别 {used} 次，到了设置的上限")
    t0 = time.monotonic()
    try:
        text, model = chat_image(aconn, body.provider, prompt.SYSTEM, prompt.user_prompt(), _sample())
    except LLMError as e:
        raise HTTPException(400, str(e))
    recognizer.add_usage(aconn)
    recognizer.clear_down(aconn, body.provider)
    res = prompt.parse_reply(text)
    return {"ok": res is not None, "result": res, "raw": text[:2000], "model": model,
            "ms": int((time.monotonic() - t0) * 1000)}


# ---------- 直接新建题目（已有文字和图片，不用拍照识别） ----------

@router.post("/api/questions/manual")
def create_manual(data: str = Form(...), figures: list[UploadFile] = File(default=[]),
                  crop: UploadFile | None = File(default=None), conn: sqlite3.Connection = Depends(lib_db)):
    """data：JSON（child_id、purpose、date、subject、qtype、stem、options、node_ids）；figures：插图，按顺序是图1、图2……；
    crop：整题截图（可选）。"""
    import json as _json

    from ..services import manual
    try:
        d = _json.loads(data)
        if not isinstance(d, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "内容格式不对")
    limit = 20 * 1024 * 1024

    def read(f: UploadFile) -> bytes:
        b = f.file.read(limit + 1)
        if len(b) > limit:
            raise HTTPException(413, f"「{f.filename}」超过 20MB")
        return b
    try:
        qid = manual.create(conn, importer.main_files(), d, [read(f) for f in figures if f.filename],
                            read(crop) if crop is not None and crop.filename else None)
    except manual.ManualError as e:
        raise HTTPException(400, str(e))
    r = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    return recognizer.question_row(r)


# ---------- 题目编辑里直接加图、删图 ----------

@router.post("/api/questions/{qid}/figures")
def add_figure(qid: str, file: UploadFile = File(...), conn: sqlite3.Connection = Depends(lib_db)):
    """加一张插图，接在最后（文字里缺图的标记会自动对上它）。"""
    guard.question(conn, qid)
    data = file.file.read(20 * 1024 * 1024 + 1)
    if len(data) > 20 * 1024 * 1024:
        raise HTTPException(413, "图片超过 20MB")
    try:
        n = qfigs.add(conn, importer.main_files(), qid, data)
    except qfigs.FigError as e:
        raise HTTPException(400, str(e))
    return {"n": n, "question": recognizer.question_row(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())}


@router.post("/api/questions/{qid}/figures/{n}/delete")
def delete_figure(qid: str, n: int, body: FigDelete, conn: sqlite3.Connection = Depends(lib_db)):
    """删第 n 张插图，文字里对应的标记一起去掉，后面的编号往前挪。"""
    guard.question(conn, qid)
    try:
        qfigs.delete(conn, importer.main_files(), qid, n, body.stem, body.options, body.fig_scale)
    except qfigs.FigError as e:
        raise HTTPException(400, str(e))
    return {"question": recognizer.question_row(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())}
