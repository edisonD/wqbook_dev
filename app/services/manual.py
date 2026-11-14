"""直接新建题目：已经有文字（可以带 LaTeX 公式）和图片的题，不用拍照、切题、识别，直接存进题库。

和"导入题目包""原照片已删除"的题一样存：题挂在看不见的占位页上；孩子、日期、年级、错题/习题记在一条
看不见的上传记录上（同一个孩子、同一天、同一种的题共用一条）；插图另存在题名下（question_figures）。
所以不加表、不改结构，备份、合并导入、导出、组卷都照常。题算“人录入的”，以后不会被自动识别覆盖。
"""
import io
import json
from datetime import date

from PIL import ImageOps

from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..recog.prompt import QTYPES, SUBJECTS
from . import importer
from .detach import DETACHED, _placeholder

MAX_FIGURES = 12
MAX_EDGE = 2000


class ManualError(ValueError):
    pass


def _jpeg(data: bytes) -> tuple[bytes, int, int]:
    """图片统一转成 JPEG（手机照片按拍摄方向转正，太大的缩小）。"""
    from ..imaging.load import BadFile, open_image
    kind = "heic" if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypmsf1") else "img"
    try:
        im = open_image(data, kind)
    except BadFile as e:
        raise ManualError(str(e))
    im = ImageOps.exif_transpose(im).convert("RGB")
    im.thumbnail((MAX_EDGE, MAX_EDGE))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    return b.getvalue(), im.width, im.height


def _shell(conn, child_id: str, day: str, purpose: str) -> str:
    """看不见的上传记录：带孩子、日期、年级、错题/习题。同一个孩子、同一天、同一种的手动录入题共用一条。"""
    r = conn.execute("SELECT id FROM batches WHERE origin='manual' AND COALESCE(child_id,'')=? AND homework_date=?"
                     " AND purpose=? AND purged_at IS NOT NULL", (child_id or "", day, purpose)).fetchone()
    if r:
        return r["id"]
    bid, now = new_ulid(), now_iso()
    grade, term = importer.batch_grade(conn, child_id or None, day)
    conn.execute("INSERT INTO batches(id, child_id, purpose, origin, homework_date, grade, term, note, status,"
                 " page_count, created_at, updated_at, deleted_at, purged_at, extra)"
                 " VALUES (?,?,?,'manual',?,?,?,'','ready',0,?,?,?,?,?)",
                 (bid, child_id or None, purpose, day, grade, term or "", now, now, now, now,
                  json.dumps({"manual": True})))
    return bid


def create(conn, files: FileStore, data: dict, figures: list[bytes], crop: bytes | None = None) -> str:
    """data：child_id、purpose（wrong/practice）、date（YYYY-MM-DD，空=今天）、subject、qtype、stem、options、
    node_ids（手动挂的知识点）。figures：插图（按顺序对应 [图1]、[图2]……）。crop：整题截图（可选）。"""
    stem = str(data.get("stem") or "").strip()[:5000]
    options = [str(o).strip() for o in (data.get("options") or []) if str(o).strip()][:12]
    if not stem and not crop:
        raise ManualError("题干和整题截图至少要有一个")
    child_id = str(data.get("child_id") or "")
    if child_id and not conn.execute("SELECT 1 FROM children WHERE id=?", (child_id,)).fetchone():
        raise ManualError("找不到这个孩子")
    purpose = data.get("purpose") if data.get("purpose") in ("wrong", "practice") else "wrong"
    try:
        day = date.fromisoformat(str(data.get("date") or "")[:10]).isoformat() if data.get("date") else date.today().isoformat()
    except ValueError:
        raise ManualError("日期不对")
    subject = data.get("subject") if data.get("subject") in SUBJECTS else ""
    qtype = data.get("qtype") if data.get("qtype") in QTYPES else ""
    if len(figures) > MAX_FIGURES:
        raise ManualError(f"插图最多 {MAX_FIGURES} 张")
    figs = [_jpeg(f) for f in figures]
    crop_img = _jpeg(crop) if crop else None
    now = now_iso()
    qid = new_ulid()
    with tx(conn):
        _placeholder(conn, files)
        bid = _shell(conn, child_id, day, purpose)
        image_hash = files.put(conn, crop_img[0], "jpg", crop_img[1], crop_img[2]) if crop_img else None
        grp = conn.execute("SELECT COALESCE(MIN(grp), 0) - 1 FROM questions WHERE page_id=?", (DETACHED,)).fetchone()[0]
        conn.execute(
            "INSERT INTO questions(id, batch_id, page_id, grp, image_hash, status, subject, qtype, stem, options,"
            " has_figure, review, problem, edited, model, sort, created_at, updated_at, extra)"
            " VALUES (?,?,?,?,?, 'done', ?,?,?,?,?, 0, '', 1, '手动录入', 0, ?, ?, ?)",
            (qid, bid, DETACHED, min(grp, -1), image_hash, subject, qtype, stem, json.dumps(options, ensure_ascii=False),
             1 if figs else 0, now, now, json.dumps({"manual": True})))
        for n, (b, w, h) in enumerate(figs, start=1):
            fh = files.put(conn, b, "jpg", w, h)
            # 打印宽度先按 150dpi 估一个（最宽 60 毫米），不合适在题目编辑里用 −/+ 调
            conn.execute("INSERT INTO question_figures(question_id, n, hash, est_mm) VALUES (?,?,?,?)",
                         (qid, n, fh, round(min(60.0, w * 25.4 / 150), 1)))
    node_ids = [str(x) for x in (data.get("node_ids") or [])][:10]
    if node_ids:
        from .taxonomy import set_question_kps
        set_question_kps(conn, qid, node_ids)
    return qid

