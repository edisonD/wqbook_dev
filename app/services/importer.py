"""导入：批次、来源文件、拆页和矫正。网页接口和后台任务都调用这里。"""
import json
import sqlite3
from datetime import date

from PIL import Image

from .. import config
from ..core.files import FileStore, sha256_bytes
from ..core.grade import grade_at
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..db.library import is_file_referenced
from ..imaging import load
from ..imaging.fix import fix_image, paper_geom
from ..imaging.geom import rotate_geom, rotate_norm_box

PURPOSES = {"wrong": "错题", "practice": "习题"}


def main_files() -> FileStore:
    return FileStore(config.MAIN_LIBRARY_DIR / "files")


class ImportError_(ValueError):
    """给用户看的导入错误。"""


# ---------- 年级 ----------

def batch_grade(conn: sqlite3.Connection, child_id: str | None, d: str | None) -> tuple[int | None, str]:
    if not child_id:
        return None, ""
    row = conn.execute("SELECT enroll_year FROM children WHERE id=?", (child_id,)).fetchone()
    if not row or not row["enroll_year"]:
        return None, ""
    day = date.fromisoformat(d) if d else date.today()
    g = grade_at(row["enroll_year"], day)
    return g["grade"], g["term"]


# ---------- 添加来源文件 ----------

def find_duplicate(conn: sqlite3.Connection, file_hash: str, batch_id: str = "") -> sqlite3.Row | None:
    """同一个孩子（未指定算一组）已经传过这张图，就返回那一批。照片按内容存，只有一份，各批次共用也不怕删。"""
    return conn.execute(
        "SELECT s.batch_id, b.homework_date, b.created_at, b.status FROM sources s JOIN batches b ON b.id=s.batch_id"
        " WHERE s.file_hash=? AND b.deleted_at IS NULL"          # 回收站里的不算
        " AND b.origin NOT IN ('quick','agent')"                 # 快速组卷用过的图片不算
        " AND COALESCE(b.child_id,'')=(SELECT COALESCE(child_id,'') FROM batches WHERE id=?)"   # 只跟同一个孩子比
        # 页面都删掉了的不算（上传中、排队、处理中、页面还没生成的照样算）
        " AND (b.status IN ('uploading','queued','processing') OR EXISTS (SELECT 1 FROM pages p WHERE p.source_id=s.id))"
        " ORDER BY b.id=? DESC LIMIT 1", (file_hash, batch_id, batch_id)).fetchone()


def batch_pages_so_far(conn: sqlite3.Connection, batch_id: str) -> int:
    return conn.execute("SELECT COALESCE(SUM(page_count), 0) FROM sources WHERE batch_id=?",
                        (batch_id,)).fetchone()[0]


def add_source(conn: sqlite3.Connection, files: FileStore, batch_id: str, data: bytes, name: str,
               max_pages: int) -> dict:
    """保存一个上传的文件。返回 {"source": ...} 或 {"skipped": 原因, ...}。"""
    kind_ext = load.sniff(data)
    if kind_ext is None:
        raise ImportError_("只支持 JPG、PNG、WEBP、HEIC 图片和 PDF")
    h = sha256_bytes(data)
    dup = find_duplicate(conn, h, batch_id)
    if dup is not None:
        same = dup["batch_id"] == batch_id
        return {"skipped": "same_batch" if same else "duplicate", "batch_id": dup["batch_id"],
                "batch_unfinished": dup["status"] == "uploading",
                "batch_date": dup["homework_date"] or dup["created_at"][:10]}

    kind = "pdf" if kind_ext == "pdf" else "image"
    taken_at = None
    width = height = None
    if kind == "pdf":
        pages = load.pdf_page_count(data)
        if pages == 0:
            raise ImportError_("PDF 里没有页面")
    else:
        pages = 1
        info = load.image_info(data, kind_ext)
        taken_at, width, height = info["taken_at"], info["width"], info["height"]

    so_far = batch_pages_so_far(conn, batch_id)
    if so_far + pages > max_pages:
        raise ImportError_(f"这一批已有 {so_far} 页，加上这个文件（{pages} 页）会超过 {max_pages} 页上限，"
                           "请分成几批上传")

    with tx(conn):
        files.put(conn, data, kind_ext, width, height)
        sid = new_ulid()
        sort = conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM sources WHERE batch_id=?",
                            (batch_id,)).fetchone()[0]
        conn.execute(
            "INSERT INTO sources(id, batch_id, file_hash, original_name, kind, size, page_count, taken_at,"
            " sort, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (sid, batch_id, h, name[:200], kind, len(data), pages, taken_at, sort, now_iso()))
        conn.execute("UPDATE batches SET page_count=?, updated_at=? WHERE id=?",
                     (so_far + pages, now_iso(), batch_id))
    return {"source": {"id": sid, "kind": kind, "page_count": pages, "taken_at": taken_at, "name": name}}


# ---------- 处理（后台任务里运行） ----------

def _save_page_images(conn: sqlite3.Connection, files: FileStore, img: Image.Image,
                      is_vector: bool, prefer_fixed: bool = False) -> dict:
    """存一页。默认只存原图，矫正图要用时再生成（省时间、省一半硬盘）；只记下纸张边缘，打印时估算纸宽。
    设置里打开了"默认用矫正图"，或者是电子版 PDF 页时，照原来的做法当场处理。"""
    raw = load.normalize(img)
    raw_bytes = load.to_jpeg(raw)
    if not (prefer_fixed or is_vector):
        try:
            geom = paper_geom(raw)
        except Exception:
            geom = {}
        with tx(conn):
            raw_hash = files.put(conn, raw_bytes, "jpg", raw.width, raw.height)
        return {"raw_hash": raw_hash, "fixed_hash": None, "fix_method": "", "use_fixed": 0,
                "width": raw.width, "height": raw.height, "geom": geom}
    try:
        fixed, method, matrix = fix_image(raw, is_vector)
    except Exception:
        fixed, method, matrix = None, "failed", None
    with tx(conn):
        raw_hash = files.put(conn, raw_bytes, "jpg", raw.width, raw.height)
        fixed_hash = None
        if fixed is not None:
            fixed_hash = files.put(conn, load.to_jpeg(fixed), "jpg", fixed.width, fixed.height)
    # 矢量 PDF 页没有原图/矫正图之分
    use = fixed is not None and (prefer_fixed or is_vector)
    cur = fixed if use else raw
    # 原图和矫正图之间的对应关系：查看原图时，把框换算到原图上
    geom = {}
    if fixed is not None and matrix is not None:
        geom = {"raw_size": [raw.width, raw.height], "fixed_size": [fixed.width, fixed.height],
                "raw_to_fixed": matrix}
    return {"raw_hash": raw_hash, "fixed_hash": fixed_hash, "fix_method": method,
            "use_fixed": 1 if fixed is not None and use else 0, "width": cur.width, "height": cur.height,
            "geom": geom}


def make_fixed(conn: sqlite3.Connection, files: FileStore, page_id: str) -> bool:
    """需要时才生成这一页的矫正图（拉正、去阴影）。已经有了就不再生成。返回是否有矫正图。"""
    p = conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if p is None:
        raise KeyError(page_id)
    if p["fixed_hash"]:
        return True
    if p["fix_method"] == "none":            # 电子版 PDF 页：不用矫正
        return False
    raw = Image.open(files.path_for(p["raw_hash"], "jpg")).convert("RGB")
    try:
        fixed, method, matrix = fix_image(raw)
    except Exception:
        conn.execute("UPDATE pages SET fix_method='failed', updated_at=? WHERE id=?", (now_iso(), page_id))
        return False
    geom = {"raw_size": [raw.width, raw.height], "fixed_size": [fixed.width, fixed.height], "raw_to_fixed": matrix}
    with tx(conn):
        h = files.put(conn, load.to_jpeg(fixed), "jpg", fixed.width, fixed.height)
        conn.execute("UPDATE pages SET fixed_hash=?, fix_method=?, geom=?, updated_at=? WHERE id=?",
                     (h, method, json.dumps(geom), now_iso(), page_id))
    return True


def _insert_page(conn, batch_id, source_id, page_no, sort, p: dict) -> str:
    now, pid = now_iso(), new_ulid()
    conn.execute(
        "INSERT INTO pages(id, batch_id, source_id, page_no, raw_hash, fixed_hash, fix_method, use_fixed,"
        " width, height, geom, sort, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (pid, batch_id, source_id, page_no, p["raw_hash"], p["fixed_hash"], p["fix_method"],
         p["use_fixed"], p["width"], p["height"], json.dumps(p["geom"]), sort, now, now))
    return pid


def process_batch(conn: sqlite3.Connection, files: FileStore, batch_id: str, progress=None,
                  check_cancel=None, prefer_fixed: bool = False, on_page=None) -> dict:
    """处理上传的文件，每页存成原图和矫正图。on_page(页编号, 第几页, 共几页)：每页存好后马上调用（用来接着切这一页）。"""
    sources = conn.execute("SELECT * FROM sources WHERE batch_id=? AND status<>'done' ORDER BY sort",
                           (batch_id,)).fetchall()
    total = sum(s["page_count"] for s in sources) or 1
    done_pages = 0
    conn.execute("UPDATE batches SET status='processing', error=NULL, updated_at=? WHERE id=?",
                 (now_iso(), batch_id))
    for s in sources:
        # 上次中途中断留下的半成品先清掉
        with tx(conn):
            conn.execute("DELETE FROM boxes WHERE page_id IN (SELECT id FROM pages WHERE source_id=?)", (s["id"],))
            conn.execute("DELETE FROM pages WHERE source_id=?", (s["id"],))
        base_sort = s["sort"] * 1000
        try:
            ext = conn.execute("SELECT ext FROM files WHERE hash=?", (s["file_hash"],)).fetchone()["ext"]
            data = files.path_for(s["file_hash"], ext).read_bytes()
            if s["kind"] == "pdf":
                for page_no, img, is_vector in load.pdf_pages(data):
                    if check_cancel:
                        check_cancel()
                    p = _save_page_images(conn, files, img, is_vector, prefer_fixed)
                    with tx(conn):
                        pid = _insert_page(conn, batch_id, s["id"], page_no, base_sort + page_no, p)
                    done_pages += 1
                    if progress:
                        progress(done_pages * 100 // total, f"第 {done_pages}/{total} 页")
                    if on_page:
                        on_page(pid, done_pages, total)
            else:
                if check_cancel:
                    check_cancel()
                img = load.open_image(data, ext)
                p = _save_page_images(conn, files, img, False, prefer_fixed)
                with tx(conn):
                    pid = _insert_page(conn, batch_id, s["id"], 1, base_sort + 1, p)
                done_pages += 1
                if progress:
                    progress(done_pages * 100 // total, f"第 {done_pages}/{total} 页")
                if on_page:
                    on_page(pid, done_pages, total)
            conn.execute("UPDATE sources SET status='done', error=NULL WHERE id=?", (s["id"],))
        except Exception as e:
            if e.__class__.__name__ == "TaskCanceled":
                raise
            msg = str(e) if isinstance(e, (load.BadFile, ImportError_)) else f"处理失败：{e.__class__.__name__}"
            conn.execute("UPDATE sources SET status='failed', error=? WHERE id=?", (msg[:300], s["id"]))
    return finish_batch(conn, batch_id)


def finish_batch(conn: sqlite3.Connection, batch_id: str) -> dict:
    counts = {r["status"]: r["n"] for r in conn.execute(
        "SELECT status, COUNT(*) n FROM sources WHERE batch_id=? GROUP BY status", (batch_id,))}
    failed, done = counts.get("failed", 0), counts.get("done", 0)
    status = "ready" if failed == 0 else ("partial" if done else "failed")
    b = conn.execute("SELECT * FROM batches WHERE id=?", (batch_id,)).fetchone()
    # 作业日期没填时，用最早的照片拍摄时间，没有就用上传日期
    hw = b["homework_date"]
    if not hw:
        t = conn.execute("SELECT MIN(taken_at) FROM sources WHERE batch_id=? AND taken_at IS NOT NULL",
                         (batch_id,)).fetchone()[0]
        hw = (t or b["created_at"])[:10]
    extra = json.loads(b["extra"] or "{}")
    grade, term = b["grade"], b["term"]
    if not extra.get("grade_manual"):
        grade, term = batch_grade(conn, b["child_id"], hw)
    pages = conn.execute("SELECT COUNT(*) FROM pages WHERE batch_id=?", (batch_id,)).fetchone()[0]
    err = None
    if failed:
        err = f"{failed} 个文件处理失败"
    conn.execute("UPDATE batches SET status=?, homework_date=?, grade=?, term=?, page_count=?, error=?,"
                 " updated_at=? WHERE id=?", (status, hw, grade, term, pages, err, now_iso(), batch_id))
    return {"status": status, "pages": pages, "failed_files": failed}


# ---------- 页面操作 ----------

def rotate_page(conn: sqlite3.Connection, files: FileStore, page_id: str, deg: int) -> None:
    """顺时针旋转 90/180/270 度。原图和矫正图都转，生成新文件。"""
    if deg % 90 or deg % 360 == 0:
        raise ImportError_("只能按 90 度旋转")
    p = conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if p is None:
        raise KeyError(page_id)
    old = [p["raw_hash"], p["fixed_hash"]]
    new = {}
    for col in ("raw_hash", "fixed_hash"):
        h = p[col]
        if not h:
            new[col] = None
            continue
        img = Image.open(files.path_for(h, "jpg"))
        img = img.rotate(-deg, expand=True)       # PIL 是逆时针，取负数变成顺时针
        new[col] = (img, load.to_jpeg(img))
    with tx(conn):
        hashes = {}
        for col, v in new.items():
            hashes[col] = files.put(conn, v[1], "jpg", v[0].width, v[0].height) if v else None
        cur = new["fixed_hash"] if (p["use_fixed"] and new["fixed_hash"]) else new["raw_hash"]
        geom = rotate_geom(json.loads(p["geom"] or "{}"), deg)
        conn.execute("UPDATE pages SET raw_hash=?, fixed_hash=?, width=?, height=?, geom=?, updated_at=?"
                     " WHERE id=?",
                     (hashes["raw_hash"], hashes["fixed_hash"], cur[0].width, cur[0].height, json.dumps(geom),
                      now_iso(), page_id))
        # 框跟着转：坐标旋转，所属图片换成旋转后的新图
        hash_map = {old[0]: hashes["raw_hash"], old[1]: hashes["fixed_hash"]}
        for b in conn.execute("SELECT id, image_hash, x, y, w, h FROM boxes WHERE page_id=?", (page_id,)).fetchall():
            x, y, w, h = rotate_norm_box(b["x"], b["y"], b["w"], b["h"], deg)
            conn.execute("UPDATE boxes SET x=?, y=?, w=?, h=?, image_hash=?, updated_at=? WHERE id=?",
                         (x, y, w, h, hash_map.get(b["image_hash"]) or b["image_hash"], now_iso(), b["id"]))
        if p["split_hash"] in hash_map:
            conn.execute("UPDATE pages SET split_hash=? WHERE id=?", (hash_map[p["split_hash"]], page_id))
    gc_files(conn, files, [h for h in old if h])


def delete_page(conn: sqlite3.Connection, files: FileStore, page_id: str) -> None:
    """删掉一页照片。这一页上已经有的题留在题库（脱离原照片）。"""
    from .detach import detach
    p = conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if p is None:
        raise KeyError(page_id)
    detach(conn, files, [r[0] for r in conn.execute("SELECT id FROM questions WHERE page_id=?", (page_id,))])
    src = conn.execute("SELECT file_hash FROM sources WHERE id=?", (p["source_id"],)).fetchone()
    with tx(conn):
        conn.execute("DELETE FROM boxes WHERE page_id=?", (page_id,))
        conn.execute("DELETE FROM pages WHERE id=?", (page_id,))
        # 这张照片（或 PDF）的页面都删光了：上传来源也删掉，以后可以重新上传同一个文件
        if not conn.execute("SELECT 1 FROM pages WHERE source_id=?", (p["source_id"],)).fetchone():
            conn.execute("DELETE FROM sources WHERE id=?", (p["source_id"],))
        n = conn.execute("SELECT COUNT(*) FROM pages WHERE batch_id=?", (p["batch_id"],)).fetchone()[0]
        conn.execute("UPDATE batches SET page_count=?, updated_at=? WHERE id=?", (n, now_iso(), p["batch_id"]))
    gc_files(conn, files, [h for h in (p["raw_hash"], p["fixed_hash"], src["file_hash"] if src else None) if h])


def purge_batch(conn: sqlite3.Connection, files: FileStore, batch_id: str) -> None:
    """彻底删除一次上传的照片和处理过程。题留在题库（脱离原照片）；
    有题的话留一条看不见的空记录（题要用它的孩子、日期、年级），没有题就整条删掉。"""
    from .detach import detach
    detach(conn, files, [r[0] for r in conn.execute("SELECT id FROM questions WHERE batch_id=?", (batch_id,))])
    if not conn.execute("SELECT 1 FROM questions WHERE batch_id=? LIMIT 1", (batch_id,)).fetchone():
        delete_batch(conn, files, batch_id)
        return
    hashes = set()
    for r in conn.execute("SELECT raw_hash, fixed_hash FROM pages WHERE batch_id=?", (batch_id,)):
        hashes.update(h for h in (r["raw_hash"], r["fixed_hash"]) if h)
    for r in conn.execute("SELECT file_hash FROM sources WHERE batch_id=?", (batch_id,)):
        hashes.add(r["file_hash"])
    now = now_iso()
    with tx(conn):
        conn.execute("DELETE FROM boxes WHERE page_id IN (SELECT id FROM pages WHERE batch_id=?)", (batch_id,))
        conn.execute("DELETE FROM pages WHERE batch_id=?", (batch_id,))
        conn.execute("DELETE FROM sources WHERE batch_id=?", (batch_id,))
        conn.execute("UPDATE batches SET purged_at=?, deleted_at=COALESCE(deleted_at, ?), page_count=0, task_id=NULL,"
                     " updated_at=? WHERE id=?", (now, now, now, batch_id))
    gc_files(conn, files, list(hashes))


def drop_empty_shells(conn: sqlite3.Connection) -> int:
    """题都彻底删掉后，留下的空记录也删掉。"""
    return conn.execute("DELETE FROM batches WHERE purged_at IS NOT NULL AND id<>'detached'"
                        " AND NOT EXISTS (SELECT 1 FROM questions q WHERE q.batch_id=batches.id)").rowcount


def delete_batch(conn: sqlite3.Connection, files: FileStore, batch_id: str) -> None:
    """整条删除（连同题）。只用于还没有题的上传，或者确实要连题一起删的时候。"""
    hashes = set()
    for r in conn.execute("SELECT raw_hash, fixed_hash FROM pages WHERE batch_id=?", (batch_id,)):
        hashes.update(h for h in (r["raw_hash"], r["fixed_hash"]) if h)
    for r in conn.execute("SELECT file_hash FROM sources WHERE batch_id=?", (batch_id,)):
        hashes.add(r["file_hash"])
    for r in conn.execute("SELECT image_hash FROM questions WHERE batch_id=? AND image_hash IS NOT NULL", (batch_id,)):
        hashes.add(r["image_hash"])
    for r in conn.execute("SELECT f.hash FROM question_figures f JOIN questions q ON q.id=f.question_id"
                          " WHERE q.batch_id=?", (batch_id,)):
        hashes.add(r[0])
    with tx(conn):
        for t in ("question_kps", "paper_items", "basket", "question_figures"):
            conn.execute(f"DELETE FROM {t} WHERE question_id IN (SELECT id FROM questions WHERE batch_id=?)",
                         (batch_id,))
        conn.execute("DELETE FROM questions WHERE batch_id=?", (batch_id,))
        conn.execute("DELETE FROM boxes WHERE page_id IN (SELECT id FROM pages WHERE batch_id=?)", (batch_id,))
        conn.execute("DELETE FROM pages WHERE batch_id=?", (batch_id,))
        conn.execute("DELETE FROM sources WHERE batch_id=?", (batch_id,))
        conn.execute("DELETE FROM batches WHERE id=?", (batch_id,))
    gc_files(conn, files, list(hashes))


def gc_files(conn: sqlite3.Connection, files: FileStore, hashes: list[str]) -> int:
    """删除不再被任何记录引用的文件（连同缓存的缩略图）。"""
    removed = 0
    for h in hashes:
        if is_file_referenced(conn, h):
            continue
        row = conn.execute("SELECT ext FROM files WHERE hash=?", (h,)).fetchone()
        conn.execute("DELETE FROM files WHERE hash=?", (h,))
        if row:
            try:
                files.path_for(h, row["ext"]).unlink()
            except FileNotFoundError:
                pass
        for t in (config.CACHE_DIR / "thumbs" / h[:2]).glob(f"{h}_*.jpg") if (config.CACHE_DIR / "thumbs" / h[:2]).exists() else []:
            t.unlink(missing_ok=True)
        removed += 1
    return removed
