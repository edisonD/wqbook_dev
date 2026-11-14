"""练习卷：从练习篮生成、修改题目和版面、生成 PDF、预览、删除（进回收站）。"""
import json
import re
import sqlite3
from datetime import date
from pathlib import Path

from PIL import Image

from .. import config
from ..core.files import FileStore
from ..core.grade import GRADE_NAMES, stage_of
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..imaging.geom import fixed_box_to_raw, reading_order
from ..recog.prompt import FIG_RE as FIG_ANY
from ..services.importer import gc_files
from ..services.recognizer import group_boxes, question_row
from ..services.recognizer import crop as crop_boxes
from . import render as R

FIG_WORDS = re.compile(r"如图|下图|上图|图中|左图|右图|如下图|见图|表中|下表|如表")
LAYOUT_KEY = "_paper.layout"     # 上次用的版面选项（存在 app 设置里）


class PaperError(ValueError):
    pass


def last_layout(app_conn) -> dict:
    from ..core import settings
    return R.norm_layout(settings.get_internal(app_conn, LAYOUT_KEY))


def remember_layout(app_conn, layout: dict) -> None:
    from ..core import settings
    settings.set_internal(app_conn, LAYOUT_KEY, R.norm_layout(layout))


def grade_label(grade, term) -> str:
    if not grade:
        return ""
    return GRADE_NAMES.get(grade, stage_of(grade)) + (term or "")


def default_title(subject: str, today: date | None = None) -> str:
    t = today or date.today()
    return f"{subject}错题练习 {t.month}月{t.day}日"


def create(conn, app_conn, child_id: str, question_ids: list[str], title: str = "", subject: str = "",
           grade: int | None = None, term: str = "", layout: dict | None = None) -> str:
    qs = []
    for qid in dict.fromkeys(question_ids):
        from ..services.bank import GRADE_EXPR, TERM_EXPR
        r = conn.execute(f"SELECT q.id, q.subject, {GRADE_EXPR} AS grade, {TERM_EXPR} AS term FROM questions q"
                         " JOIN batches b ON b.id=q.batch_id"
                         " WHERE q.id=? AND q.deleted_at IS NULL", (qid,)).fetchone()
        if r:
            qs.append(r)
    if not qs:
        raise PaperError("没有可以组卷的题")
    if len(qs) > 200:
        raise PaperError("一张卷子最多 200 题")
    # 学科、年级默认取题目里最多的
    if not subject:
        subs = [r["subject"] for r in qs if r["subject"]]
        subject = max(set(subs), key=subs.count) if subs else ""
    if grade is None:
        gs = [(r["grade"], r["term"]) for r in qs if r["grade"]]
        if gs:
            grade, term = max(gs)
    layout = R.norm_layout(layout or last_layout(app_conn))
    pid = new_ulid()
    now = now_iso()
    code = R.make_code(lambda c: conn.execute("SELECT 1 FROM papers WHERE code=?", (c,)).fetchone() is not None)
    with tx(conn):
        conn.execute("INSERT INTO papers(id, child_id, code, title, subject, grade, term, layout, created_at, updated_at)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (pid, child_id or "", code, (title or default_title(subject)).strip()[:60], subject, grade,
                      term or "", json.dumps(layout), now, now))
        for i, r in enumerate(qs):
            conn.execute("INSERT INTO paper_items(paper_id, question_id, sort) VALUES (?,?,?)", (pid, r["id"], i))
        conn.execute("DELETE FROM basket WHERE child_id=? AND question_id IN (%s)" % ",".join("?" * len(qs)),
                     [child_id or ""] + [r["id"] for r in qs])
    remember_layout(app_conn, layout)
    return pid


def update(conn, pid: str, fields: dict) -> None:
    p = get_row(conn, pid)
    sets, args = [], []
    if "title" in fields and fields["title"]:
        sets.append("title=?")
        args.append(str(fields["title"]).strip()[:60])
    if "subject" in fields:
        sets.append("subject=?")
        args.append(fields["subject"] or "")
    if "grade" in fields:
        g = fields["grade"]
        if g is not None and not (1 <= int(g) <= 12):
            raise PaperError("年级不对")
        sets += ["grade=?", "term=?"]
        args += [g, fields.get("term") or ""]
    if "layout" in fields:
        sets.append("layout=?")
        args.append(json.dumps(R.norm_layout({**json.loads(p["layout"]), **(fields["layout"] or {})})))
    if sets:
        sets.append("updated_at=?")
        args += [now_iso(), pid]
        conn.execute(f"UPDATE papers SET {', '.join(sets)} WHERE id=?", args)
        _touch(conn, pid)


def set_items(conn, pid: str, items: list[dict]) -> None:
    """整体替换题目顺序、去掉的题、每题的显示方式。"""
    get_row(conn, pid)
    keep = []
    for it in items:
        qid = it.get("question_id")
        if not qid or qid in [k[0] for k in keep]:
            continue
        if conn.execute("SELECT 1 FROM questions WHERE id=?", (qid,)).fetchone() is None:
            continue
        mode = it.get("mode") if it.get("mode") in ("", "text", "image") else ""
        keep.append((qid, mode))
    if not keep:
        raise PaperError("卷子里至少要留一道题")
    with tx(conn):
        conn.execute("DELETE FROM paper_items WHERE paper_id=?", (pid,))
        for i, (qid, mode) in enumerate(keep):
            conn.execute("INSERT INTO paper_items(paper_id, question_id, sort, mode) VALUES (?,?,?,?)",
                         (pid, qid, i, mode))
        _touch(conn, pid)


def add_questions(conn, pid: str, qids: list[str]) -> int:
    get_row(conn, pid)
    n0 = conn.execute("SELECT COALESCE(MAX(sort), -1) FROM paper_items WHERE paper_id=?", (pid,)).fetchone()[0]
    n = 0
    for qid in qids:
        if conn.execute("SELECT 1 FROM questions WHERE id=? AND deleted_at IS NULL", (qid,)).fetchone():
            n += conn.execute("INSERT OR IGNORE INTO paper_items(paper_id, question_id, sort) VALUES (?,?,?)",
                              (pid, qid, n0 + 1 + n)).rowcount
    if n:
        _touch(conn, pid)
    return n


def overrides(conn, pid: str) -> dict:
    """只在这张卷子上改过的题：{题目编号: {stem, options}}。存在卷子的附加信息里，不改题库里的题。"""
    r = conn.execute("SELECT extra FROM papers WHERE id=?", (pid,)).fetchone()
    try:
        v = json.loads(r["extra"] or "{}").get("overrides") if r else None
    except ValueError:
        v = None
    return v if isinstance(v, dict) else {}


def set_override(conn, pid: str, qid: str, stem: str | None, options: list | None) -> None:
    """改这张卷子上某道题的文字（只影响这张卷子）；stem 为 None 时恢复用题库里的。"""
    get_row(conn, pid)
    if not conn.execute("SELECT 1 FROM paper_items WHERE paper_id=? AND question_id=?", (pid, qid)).fetchone():
        raise PaperError("这张卷子里没有这道题")
    ovs = overrides(conn, pid)
    if stem is None:
        ovs.pop(qid, None)
    else:
        ovs[qid] = {"stem": str(stem)[:5000], "options": [str(o).strip() for o in (options or []) if str(o).strip()][:12]}
    conn.execute("UPDATE papers SET extra=json_set(COALESCE(NULLIF(extra, ''), '{}'), '$.overrides', json(?)) WHERE id=?",
                 (json.dumps(ovs, ensure_ascii=False), pid))
    _touch(conn, pid)


def _touch(conn, pid: str) -> None:
    """改过题目或版面：记下来，提示要重新生成。"""
    conn.execute("UPDATE papers SET updated_at=?, extra=json_set(extra, '$.dirty', 1) WHERE id=?", (now_iso(), pid))


def get_row(conn, pid: str) -> sqlite3.Row:
    p = conn.execute("SELECT * FROM papers WHERE id=?", (pid,)).fetchone()
    if p is None:
        raise KeyError(pid)
    return p


# ---------- 生成 ----------

def _paper_width(conn, page_id: str, image_hash: str) -> float:
    """这张图上纸张占的宽度比例：矫正图就是 1；没矫正的原图，用矫正时找到的纸张边缘估算。"""
    p = conn.execute("SELECT raw_hash, fixed_hash, geom FROM pages WHERE id=?", (page_id,)).fetchone()
    if p is None or image_hash != p["raw_hash"] or not json.loads(p["geom"] or "{}"):
        return 1.0
    box = fixed_box_to_raw(json.loads(p["geom"] or "{}"), (0, 0, 1, 1))
    return box[2] if box and box[2] > 0.2 else 1.0


def _open(conn, files: FileStore, h: str, cache: dict) -> Image.Image:
    if h not in cache:
        f = conn.execute("SELECT ext FROM files WHERE hash=?", (h,)).fetchone()
        if f is None:
            raise PaperError("找不到图片文件")
        cache[h] = Image.open(files.path_for(h, f["ext"])).convert("RGB")
    return cache[h]


def show_mode(q, mode: str, n_figs: int, check_marks: bool = True) -> tuple[str, str]:
    """实际用哪种显示，以及改用截图的原因。文字靠不住（没识别好、标了要看一下、没文字）、
    题干要的插图比框出的多、或者题里有图却没框出插图，就用截图。"""
    if mode != "text":
        return mode, ""
    stem = q["stem"] or ""
    try:
        opts = q["options"]
    except (KeyError, IndexError):
        opts = []
    opts = opts if isinstance(opts, list) else json.loads(opts or "[]")
    marks = len(FIG_ANY.findall(stem)) + sum(len(FIG_ANY.findall(o)) for o in opts)   # 题干和选项里的图、表都算
    if q["status"] != "done":
        return "image", "还没识别好"
    if q["review"]:
        return "image", "标了“要看一下”"
    if not stem.strip():
        return "image", "没有识别出文字"
    if check_marks and marks > n_figs:
        return "image", f"文字里有 {marks} 处图或表的标记，只框出了 {n_figs} 张插图"
    if n_figs == 0 and (q["has_figure"] or FIG_WORDS.search(stem)) and not _no_fig(q):
        return "image", "题里有图，但没框出插图"     # 免得丢图
    return "text", ""


def _no_fig(q) -> bool:
    """人在题目编辑里删掉了“系统认为有的图”：这题不用图。"""
    try:
        return bool(json.loads(q["extra"] or "{}").get("no_fig"))
    except (KeyError, IndexError, ValueError):
        return False


def claims_fig(q, n_figs: int) -> bool:
    """系统认为这题有图（识别时说有，或文字里有“如图”），但一张图也没有、文字里也没有图标记。"""
    stem = q["stem"] or ""
    return (n_figs == 0 and not FIG_ANY.search(stem) and not _no_fig(q)
            and bool(q["has_figure"] or FIG_WORDS.search(stem)))


def effective_mode(q, mode: str, n_figs: int) -> str:
    return show_mode(q, mode, n_figs)[0]


FIG_SCALE_MIN, FIG_SCALE_MAX = 0.5, 3.0


def clean_scales(v) -> dict:
    """插图放大缩小：{第几张图: 倍数}，倍数限制在 0.5～3，1 倍的不存。"""
    out = {}
    if isinstance(v, str):
        try:
            v = json.loads(v or "{}")
        except ValueError:
            v = {}
    if not isinstance(v, dict):
        return out
    for k, x in v.items():
        try:
            n, x = int(k), round(float(x), 2)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= 50 and abs(x - 1) > 0.001:
            out[n] = min(FIG_SCALE_MAX, max(FIG_SCALE_MIN, x))
    return out


ALIGNS = ("left", "right")      # 居中是默认，不存


def clean_figset(v) -> dict:
    """插图设置（存在 fig_scale 列里）：{"2": 1.5（第 2 张图放大到 150%）, "a2": "left"（第 2 张图靠左）}。"""
    if isinstance(v, str):
        try:
            v = json.loads(v or "{}")
        except ValueError:
            v = {}
    v = v if isinstance(v, dict) else {}
    out = {str(k): x for k, x in clean_scales(v).items()}
    for k, x in v.items():
        if isinstance(k, str) and k[:1] == "a" and k[1:].isdigit() and 1 <= int(k[1:]) <= 50 and x in ALIGNS:
            out[k] = x
    return out


def fig_aligns(q) -> dict:
    """{第几张图: left/right}，没写的居中。"""
    try:
        v = clean_figset(q["fig_scale"])
    except (KeyError, IndexError):
        return {}
    return {int(k[1:]): x for k, x in v.items() if k[:1] == "a"}


def fig_scales(q) -> dict:
    try:
        return clean_scales(q["fig_scale"])
    except (KeyError, IndexError):
        return {}


def stored_figures(conn, qid: str) -> list:
    """原照片删除后另存在题名下的插图。"""
    return conn.execute("SELECT * FROM question_figures WHERE question_id=? ORDER BY n", (qid,)).fetchall()


def fig_count(conn, q, boxes) -> int:
    from ..services.qfigs import owns
    if owns(conn, q["id"]):
        return len(stored_figures(conn, q["id"]))
    n = sum(1 for b in boxes if b["role"] == "figure")
    return n or len(stored_figures(conn, q["id"]))


def figure_pieces(conn, files: FileStore, page_id: str, boxes, size_pt: float, imgs: dict, qid: str = "") -> list:
    """一道题的插图：[(裁好的图, 估算打印宽度毫米)]，按从上到下、从左到右排。
    先量题目文字的字高，插图按同样比例缩放。原照片已删除的，用另存的插图。"""
    from ..services.qfigs import owns
    qboxes = [b for b in boxes if b["role"] == "question"]
    figs = reading_order([b for b in boxes if b["role"] == "figure"])
    if qid and owns(conn, qid):         # 在题目编辑里加过、删过图：以存在题名下的为准
        figs = []
    if not figs:
        if not qid:
            return []
        from ..services.detach import FIG_PT
        return [(_open(conn, files, f["hash"], imgs), f["est_mm"] * size_pt / FIG_PT) for f in stored_figures(conn, qid)]

    def cut(b):
        im = _open(conn, files, b["image_hash"], imgs)
        W, H = im.size
        return im.crop((int(b["x"] * W), int(b["y"] * H), max(int(b["x"] * W) + 1, int((b["x"] + b["w"]) * W)),
                        max(int(b["y"] * H) + 1, int((b["y"] + b["h"]) * H))))

    glyph = R.glyph_px(cut(qboxes[0])) if qboxes else 0.0
    out = []
    for b in figs:
        piece = cut(b)
        rel = b["w"] / _paper_width(conn, page_id, b["image_hash"])
        g = glyph if qboxes and b["image_hash"] == qboxes[0]["image_hash"] else 0.0
        out.append((piece, R.est_width(piece.width, g, size_pt, rel)))
    return out


def build_items(conn, files: FileStore, pid: str, layout: dict, workdir: Path) -> list[R.Item]:
    rows = conn.execute("SELECT i.mode AS item_mode, q.* FROM paper_items i JOIN questions q ON q.id=i.question_id"
                        " WHERE i.paper_id=? AND q.deleted_at IS NULL ORDER BY i.sort", (pid,)).fetchall()   # 删掉的题跳过
    imgs: dict = {}
    out = []
    ovs = overrides(conn, pid)
    for no, q in enumerate(rows, start=1):
        boxes = group_boxes(conn, q["page_id"], q["grp"])
        qboxes = [b for b in boxes if b["role"] == "question"]
        figs = reading_order([b for b in boxes if b["role"] == "figure"])
        stem = q["stem"] or ""
        options = json.loads(q["options"] or "[]")
        ov = ovs.get(q["id"])
        if ov:            # 只在这张卷子上改过：用改过的文字，按文字排（除非这道题指定了用截图）
            stem, options = ov["stem"], ov["options"]
            mode = "image" if q["item_mode"] == "image" else "text"
        else:
            mode = effective_mode(q, q["item_mode"] or layout["mode"], fig_count(conn, q, boxes))
        if mode == "image" and not q["image_hash"] and not boxes:
            mode = "text"
        it = R.Item(qid=q["id"], no=no, qtype=q["qtype"], stem=stem, options=options, mode=mode)
        size_pt = R.FONT_SIZES[layout["font"]]
        if mode == "image":
            if q["image_hash"]:
                crop = _open(conn, files, q["image_hash"], imgs)
            else:                              # 还没识别过：现场按框裁
                import io
                crop = Image.open(io.BytesIO(crop_boxes(conn, files, boxes))).convert("RGB")
            it.crop = workdir / f"c-{q['id']}.jpg"
            rel = 0.0
            if qboxes:
                pw = _paper_width(conn, q["page_id"], qboxes[0]["image_hash"])
                x0 = min(b["x"] for b in qboxes + figs)
                x1 = max(b["x"] + b["w"] for b in qboxes + figs)
                rel = (x1 - x0) / pw
            it.crop_w = R.est_width(crop.width, R.glyph_px(crop), size_pt, rel)
            it.crop_size = R.save_image(crop, it.crop)
        else:
            scales, aligns = fig_scales(q), fig_aligns(q)
            for k, (piece, est) in enumerate(figure_pieces(conn, files, q["page_id"], boxes, size_pt, imgs, q["id"]),
                                         start=1):
                path = workdir / f"f-{q['id']}-{k}.jpg"
                size = R.save_image(piece, path)
                it.figures.append((path, size, est, scales.get(k, 1.0), aligns.get(k, "center")))
        out.append(it)
    return out


def render(conn, app_conn, files: FileStore, pid: str) -> dict:
    p = get_row(conn, pid)
    layout = R.norm_layout(json.loads(p["layout"]))
    conn.execute("UPDATE papers SET status='rendering', error='' WHERE id=?", (pid,))
    child = conn.execute("SELECT name FROM children WHERE id=?", (p["child_id"],)).fetchone() if p["child_id"] else None
    try:
        with R.new_workdir() as wd:
            items = build_items(conn, files, pid, layout, Path(wd))
            if not items:
                raise PaperError("卷子里没有题")
            version = p["version"] + 1
            sub = " · ".join(x for x in (grade_label(p["grade"], p["term"]), f"{len(items)} 题",
                                         child["name"] if child else "") if x)
            pdf, pages, positions = R.compile_pdf(p["title"], sub, p["code"], version, items, layout, Path(wd))
    except Exception as e:
        msg = str(e) if isinstance(e, PaperError) else f"排版出错：{str(e)[:300]}"
        conn.execute("UPDATE papers SET status='failed', error=? WHERE id=?", (msg, pid))
        return {"error": msg}
    now = now_iso()
    with tx(conn):
        h = files.put(conn, pdf, "pdf")
        conn.execute("INSERT INTO paper_versions(paper_id, version, pdf_hash, pages, positions, layout, created_at)"
                     " VALUES (?,?,?,?,?,?,?)", (pid, version, h, pages, json.dumps(positions), json.dumps(layout), now))
        # 有题排版出错、按原文排了的：卷子照常生成，提示一下是哪几题
        warn = "；".join(it.warn for it in items if it.warn)
        conn.execute("UPDATE papers SET version=?, status='ready', error=?, updated_at=? WHERE id=?",
                     (version, warn, now, pid))
        conn.execute("UPDATE papers SET extra=json_set(extra, '$.rendered_at', ?, '$.dirty', 0) WHERE id=?",
                     (now, pid))
    return {"version": version, "pages": pages, "questions": len(items)}


# ---------- 读取 ----------

def paper_row(conn, p: sqlite3.Row) -> dict:
    v = conn.execute("SELECT * FROM paper_versions WHERE paper_id=? AND version=?", (p["id"], p["version"])).fetchone()
    n = conn.execute("SELECT COUNT(*) FROM paper_items i JOIN questions q ON q.id=i.question_id"
                     " WHERE i.paper_id=? AND q.deleted_at IS NULL", (p["id"],)).fetchone()[0]
    gone = conn.execute("SELECT COUNT(*) FROM paper_items i JOIN questions q ON q.id=i.question_id"
                        " WHERE i.paper_id=? AND q.deleted_at IS NOT NULL", (p["id"],)).fetchone()[0]
    extra = json.loads(p["extra"] or "{}")
    return {"id": p["id"], "child_id": p["child_id"], "code": p["code"], "title": p["title"], "subject": p["subject"],
            "grade": p["grade"], "term": p["term"], "grade_label": grade_label(p["grade"], p["term"]),
            "layout": R.norm_layout(json.loads(p["layout"])), "version": p["version"], "status": p["status"],
            "error": p["error"], "task_id": p["task_id"], "questions": n, "pages": v["pages"] if v else 0,
            "deleted_questions": gone,          # 卷子里已删除的题：重新生成时跳过
            "created_at": p["created_at"], "updated_at": p["updated_at"], "deleted": bool(p["deleted_at"]),
            # 生成之后又改过题目或版面：需要重新生成
            "dirty": p["status"] != "rendering" and (not v or bool(extra.get("dirty"))),
            }


def list_papers(conn, child_id: str = "", offset: int = 0, limit: int = 30, sort: str = "", dir_: str = "",
                range_: str = "") -> dict:
    from ..services.bank import date_range
    sql, args = "FROM papers WHERE deleted_at IS NULL", []
    if child_id:
        sql += " AND (child_id=? OR child_id='')"          # 没指定孩子的卷子谁都能看到
        args.append(child_id)
    rg = date_range({"range": range_})
    if rg:
        sql += " AND substr(created_at, 1, 10) BETWEEN ? AND ?"
        args += list(rg)
    d = "ASC" if dir_ == "asc" else "DESC"
    col = "updated_at" if sort == "updated" else "created_at"
    total = conn.execute("SELECT COUNT(*) " + sql, args).fetchone()[0]
    rows = conn.execute("SELECT * " + sql + f" ORDER BY {col} {d}, id {d} LIMIT ? OFFSET ?",
                        args + [limit, max(0, offset)]).fetchall()
    return {"items": [paper_row(conn, p) for p in rows], "total": total}


def detail(conn, pid: str) -> dict:
    from ..services.taxonomy import question_kps
    p = get_row(conn, pid)
    d = paper_row(conn, p)
    items = []
    ovs = overrides(conn, pid)
    for r in conn.execute("SELECT i.mode AS item_mode, q.* FROM paper_items i JOIN questions q ON q.id=i.question_id"
                          " WHERE i.paper_id=? ORDER BY i.sort", (pid,)):
        q = question_row(r)
        q["item_mode"] = r["item_mode"]
        nf = fig_count(conn, r, group_boxes(conn, r["page_id"], r["grp"]))
        q["shown_as"], q["shown_why"] = show_mode(r, r["item_mode"] or d["layout"]["mode"], nf)
        q["override"] = ovs.get(r["id"])          # 只在这张卷子上改过的文字
        if q["override"] and r["item_mode"] != "image":
            q["shown_as"], q["shown_why"] = "text", ""
        q["kps"] = question_kps(conn, r["id"])
        items.append(q)
    d["items"] = items
    d["versions"] = [{"version": v["version"], "pages": v["pages"], "created_at": v["created_at"]}
                     for v in conn.execute("SELECT * FROM paper_versions WHERE paper_id=? ORDER BY version DESC",
                                           (pid,))]
    return d


def pdf_path(conn, files: FileStore, pid: str, version: int | None = None) -> tuple[Path, sqlite3.Row]:
    p = get_row(conn, pid)
    v = conn.execute("SELECT * FROM paper_versions WHERE paper_id=? AND version=?",
                     (pid, version or p["version"])).fetchone()
    if v is None or not v["pdf_hash"]:
        raise KeyError(pid)
    return files.path_for(v["pdf_hash"], "pdf"), v


def page_png(conn, files: FileStore, pid: str, page: int, version: int | None = None) -> Path:
    path, v = pdf_path(conn, files, pid, version)
    out = config.CACHE_DIR / "papers" / f"{v['pdf_hash']}-{page}.png"
    if not out.exists():
        import pymupdf
        doc = pymupdf.open(path)
        if not 1 <= page <= doc.page_count:
            raise KeyError(page)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_suffix(".tmp")
        doc[page - 1].get_pixmap(dpi=110).save(str(tmp), output="png")
        tmp.replace(out)
    return out


# ---------- 删除（回收站） ----------

def delete(conn, pid: str) -> None:
    conn.execute("UPDATE papers SET deleted_at=? WHERE id=?", (now_iso(), pid))


def restore(conn, pid: str) -> None:
    conn.execute("UPDATE papers SET deleted_at=NULL WHERE id=?", (pid,))


def purge(conn, files: FileStore, pids: list[str]) -> int:
    n = 0
    for pid in pids:
        if not conn.execute("SELECT 1 FROM papers WHERE id=? AND deleted_at IS NOT NULL", (pid,)).fetchone():
            continue
        hashes = [r[0] for r in conn.execute("SELECT pdf_hash FROM paper_versions WHERE paper_id=?", (pid,)) if r[0]]
        with tx(conn):
            conn.execute("DELETE FROM paper_versions WHERE paper_id=?", (pid,))
            conn.execute("DELETE FROM paper_items WHERE paper_id=?", (pid,))
            conn.execute("DELETE FROM papers WHERE id=?", (pid,))
        gc_files(conn, files, hashes)
        n += 1
    return n


def trash(conn, offset: int = 0, limit: int = 30) -> list[dict]:
    """回收站里的卷子（分页，最近删的在前）。"""
    return [paper_row(conn, p) for p in conn.execute("SELECT * FROM papers WHERE deleted_at IS NOT NULL"
                                                       " ORDER BY deleted_at DESC, id LIMIT ? OFFSET ?", (limit, offset))]
