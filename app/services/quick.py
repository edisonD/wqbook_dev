"""快速组卷：几张"一张图就是一道题"的图片，直接组成一张练习卷。

- 不切题：每张图整张当一道题，按给的顺序排
- 图片整理：去阴影、底色提白、裁掉多余的边，打印更清楚
- 题目存进题库，记为"习题"（不算错题）
- 默认识别文字后按文字重排；不识别就直接用图片排版
网页和 Hermes 接口共用这里。
"""
import json
from datetime import date

import cv2
import numpy as np
from PIL import Image

from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..imaging import load
from . import importer

MAX_IMAGES = 30
MAX_EDGE = 2000


class QuickError(ValueError):
    pass


def clean_image(img: Image.Image) -> Image.Image:
    """去阴影、底色提白、裁掉四周空白。"""
    a = cv2.cvtColor(np.asarray(img.convert("RGB")), cv2.COLOR_RGB2BGR)
    h, w = a.shape[:2]
    k = max(7, (min(h, w) // 60) | 1)
    out = []
    for ch in cv2.split(a):
        bg = cv2.medianBlur(cv2.dilate(ch, np.ones((7, 7), np.uint8)), k if k % 2 else k + 1)
        diff = 255 - cv2.absdiff(ch, bg)
        out.append(cv2.normalize(diff, None, 0, 255, cv2.NORM_MINMAX))
    flat = cv2.merge(out)
    # 浅灰的底再压白一点
    flat = cv2.convertScaleAbs(flat, alpha=1.15, beta=-20)
    flat = np.where(flat > 225, 255, flat).astype(np.uint8)
    # 裁边：找有笔迹的范围（去掉零星噪点），四周留一点
    gray = cv2.cvtColor(flat, cv2.COLOR_BGR2GRAY)
    ink = gray < 170
    rows = np.where(ink.sum(axis=1) >= max(2, w * 0.002))[0]
    cols = np.where(ink.sum(axis=0) >= max(2, h * 0.002))[0]
    if len(rows) and len(cols):
        m = max(8, int(min(h, w) * 0.02))
        y0, y1 = max(0, rows[0] - m), min(h, rows[-1] + m + 1)
        x0, x1 = max(0, cols[0] - m), min(w, cols[-1] + m + 1)
        if (y1 - y0) > h * 0.05 and (x1 - x0) > w * 0.05:
            flat = flat[y0:y1, x0:x1]
    res = Image.fromarray(cv2.cvtColor(flat, cv2.COLOR_BGR2RGB))
    if max(res.size) > MAX_EDGE:
        res.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
    return res


def create(conn, app_conn, files: FileStore, child_id: str, images: list[tuple[str, bytes]], title: str = "",
           recognize: bool = True, layout: dict | None = None, origin: str = "quick") -> dict:
    """建一批"习题"、每张图一道题，再建一张卷子。返回 {batch_id, paper_id, question_ids, recognize}。
    识别和排版放在后台任务里做（调用方负责排队）。"""
    from ..papers import service as P
    from .recognizer import apply_plan
    if not images:
        raise QuickError("请至少选一张图片")
    if len(images) > MAX_IMAGES:
        raise QuickError(f"一次最多 {MAX_IMAGES} 张")
    if child_id and not conn.execute("SELECT 1 FROM children WHERE id=?", (child_id,)).fetchone():
        raise QuickError("找不到这个孩子")
    child_id = child_id or None          # 未指定：以后在题库里改归属
    prepared = []
    for name, data in images:
        kind = load.sniff(data)
        if kind is None or kind == "pdf":
            raise QuickError(f"「{name}」不是图片（支持 JPG、PNG、WEBP、HEIC）")
        try:
            img = load.normalize(load.open_image(data, kind))
        except load.BadFile as e:
            raise QuickError(f"「{name}」{e}")
        prepared.append((name, data, kind, clean_image(img)))

    today = date.today().isoformat()
    grade, term = importer.batch_grade(conn, child_id, today)
    bid, now = new_ulid(), now_iso()
    with tx(conn):
        conn.execute("INSERT INTO batches(id, child_id, purpose, origin, homework_date, grade, term, note, status,"
                     " page_count, created_at, updated_at) VALUES (?,?,'practice',?,?,?,?,?,'ready',?,?,?)",
                     (bid, child_id, origin, today, grade, term, (title or "快速组卷")[:60], len(prepared), now, now))
        for i, (name, data, kind, img) in enumerate(prepared, start=1):
            src_hash = files.put(conn, data, kind)
            sid = new_ulid()
            conn.execute("INSERT INTO sources(id, batch_id, file_hash, original_name, kind, size, page_count, status,"
                         " sort, created_at) VALUES (?,?,?,?,'image',?,1,'done',?,?)",
                         (sid, bid, src_hash, name[:200], len(data), i, now))
            jpg = load.to_jpeg(img)
            h = files.put(conn, jpg, "jpg", img.width, img.height)
            pid = new_ulid()
            conn.execute("INSERT INTO pages(id, batch_id, source_id, page_no, raw_hash, fixed_hash, fix_method, use_fixed,"
                         " width, height, geom, split_engine, split_status, split_hash, sort, created_at, updated_at)"
                         " VALUES (?,?,?,1,?,NULL,'none',0,?,?,'{}','quick','done',?,?,?,?)",
                         (pid, bid, sid, h, img.width, img.height, h, i, now, now))
            # 整张图就是一道题
            conn.execute("INSERT INTO boxes(id, page_id, image_hash, x, y, w, h, role, grp, label, origin, selected,"
                         " sort, created_at, updated_at) VALUES (?,?,?,0,0,1,1,'question',1,?,'manual',1,1,?,?)",
                         (new_ulid(), pid, h, str(i), now, now))
    apply_plan(conn, files, bid)
    qids = [r["id"] for r in conn.execute("SELECT q.id FROM questions q JOIN pages p ON p.id=q.page_id"
                                          " WHERE q.batch_id=? ORDER BY p.sort", (bid,))]
    with tx(conn):
        for qid in qids:
            q = conn.execute("SELECT page_id FROM questions WHERE id=?", (qid,)).fetchone()
            ph = conn.execute("SELECT raw_hash FROM pages WHERE id=?", (q["page_id"],)).fetchone()["raw_hash"]
            # 截图就是整理好的整张图；不识别的题直接算"有图没文字"，能进题库、能组卷
            conn.execute("UPDATE questions SET image_hash=?, status=? WHERE id=?",
                         (ph, "pending" if recognize else "done", qid))
    lay = dict(layout or P.last_layout(app_conn))
    lay["mode"] = "text" if recognize else "image"
    paper_id = P.create(conn, app_conn, child_id, qids, title, "", grade, term, lay)
    if not title:
        conn.execute("UPDATE papers SET title=?, extra=json_set(extra, '$.auto_title', 1) WHERE id=?",
                     (f"练习 {date.today().month}月{date.today().day}日", paper_id))
    return {"batch_id": bid, "paper_id": paper_id, "question_ids": qids, "recognize": recognize}


def run(conn, app_conn, files: FileStore, batch_id: str, paper_id: str, recognize: bool,
        progress=None, check_cancel=None) -> dict:
    """后台任务：识别（可选）→ 起标题 → 排版。"""
    from ..papers import service as P
    from .recognizer import recognize_batch
    res = {}
    if recognize:
        res["recognize"] = recognize_batch(conn, app_conn, files, batch_id, progress=progress, check_cancel=check_cancel)
    p = conn.execute("SELECT extra FROM papers WHERE id=?", (paper_id,)).fetchone()
    if p and json.loads(p["extra"] or "{}").get("auto_title"):
        subs = [r[0] for r in conn.execute("SELECT subject FROM questions WHERE batch_id=? AND subject<>''",
                                           (batch_id,))]
        if subs:
            sub = max(set(subs), key=subs.count)
            d = date.today()
            conn.execute("UPDATE papers SET title=?, subject=? WHERE id=?", (f"{sub}练习 {d.month}月{d.day}日", sub,
                                                                           paper_id))
    if progress:
        progress(95, "排版中")
    res["render"] = P.render(conn, app_conn, files, paper_id)
    return res
