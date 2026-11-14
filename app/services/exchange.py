"""导出题目（题目包 zip、Excel 清单）和导入题目包。

题目包：给另一台错题本用（比如分享给同学家长）。里面有题的文字、截图、插图、知识点、日期年级，
不含原照片。导入后题挂在"已脱离原照片"的占位页上，和清理过原照片的题一样用。
"""
import io
import json
import zipfile
from pathlib import Path

from PIL import Image

from .. import VERSION
from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from .bank import CHILD_EXPR, DATE_EXPR, GRADE_EXPR, PURPOSE_EXPR, TERM_EXPR, _grade_label, _where

KIND = "wqbook-questions"
FORMAT = 1            # 题目包格式版本；questions.json 的结构变了就加 1，导入时按版本兼容旧包（0.10.3 及以前的包没有这个字段，算 1）
MAX_EXPORT = 3000


class ExchangeError(ValueError):
    pass


def select(conn, f: dict | None = None, ids: list[str] | None = None) -> list:
    """要导出的题：给了 ids 就按 ids（按题库顺序），否则按题库的筛选条件（含已掌握）。"""
    base = (f"SELECT q.*, {DATE_EXPR} AS day, {CHILD_EXPR} AS child_id, {PURPOSE_EXPR} AS eff_purpose, {GRADE_EXPR} AS grade,"
            f" {TERM_EXPR} AS term FROM questions q"
            " JOIN batches b ON b.id=q.batch_id")
    if ids:
        ids = list(dict.fromkeys(ids))[:MAX_EXPORT]
        rows = conn.execute(base + " WHERE q.deleted_at IS NULL AND q.id IN (%s)" % ",".join("?" * len(ids)),
                            ids).fetchall()
    else:
        f = dict(f or {})
        f.setdefault("with_mastered", True)
        w, a = _where(conn, f)
        rows = conn.execute(base + f" WHERE {w} ORDER BY day DESC, b.id DESC, q.sort LIMIT ?",
                            a + [MAX_EXPORT]).fetchall()
    return rows


def _kps(conn, qid: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT t.id AS tax_id, t.name AS tax_name, n.code, n.name, n.path FROM question_kps k"
        " JOIN kp_nodes n ON n.id=k.node_id JOIN taxonomies t ON t.id=n.tax_id WHERE k.question_id=?"
        " ORDER BY t.sort, n.sort", (qid,))]


def _child_name(conn, cid) -> str:
    r = conn.execute("SELECT name FROM children WHERE id=?", (cid,)).fetchone() if cid else None
    return r["name"] if r else ""


# ---------- 题目包 ----------

def export_package(conn, files: FileStore, rows: list, out: Path) -> int:
    from ..papers import service as P
    from .recognizer import group_boxes
    items = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
        written = set()

        def put_hash(h: str) -> str:
            f = conn.execute("SELECT ext FROM files WHERE hash=?", (h,)).fetchone()
            if f is None:
                return ""
            name = f"files/{h}.{f['ext']}"
            if name not in written:
                p = files.path_for(h, f["ext"])
                if not p.exists():
                    return ""
                z.write(p, name, compress_type=zipfile.ZIP_STORED)
                written.add(name)
            return name

        for q in rows:
            extra = json.loads(q["extra"] or "{}")
            boxes = group_boxes(conn, q["page_id"], q["grp"])
            figs = []
            try:
                pieces = P.figure_pieces(conn, files, q["page_id"], boxes, 10.5, {}, q["id"])
            except Exception:
                pieces = []
            for k, (im, est) in enumerate(pieces, start=1):
                b = io.BytesIO()
                im.convert("RGB").save(b, "JPEG", quality=90)
                name = f"figures/{q['id']}-{k}.jpg"
                z.writestr(name, b.getvalue(), compress_type=zipfile.ZIP_STORED)
                figs.append({"n": k, "file": name, "est_mm": round(est, 1)})
            image = put_hash(q["image_hash"]) if q["image_hash"] else ""
            if not image and any(b["role"] == "question" for b in boxes):    # 还没识别过：按框裁一张
                from .recognizer import crop
                try:
                    image = f"files/crop-{q['id']}.jpg"
                    z.writestr(image, crop(conn, files, boxes), compress_type=zipfile.ZIP_STORED)
                except Exception:
                    image = ""
            items.append({
                "id": q["id"], "date": q["day"], "child": _child_name(conn, q["child_id"]),
                "purpose": q["eff_purpose"], "grade": q["grade"], "term": q["term"],
                "subject": q["subject"], "qtype": q["qtype"], "stem": q["stem"],
                "options": json.loads(q["options"] or "[]"), "has_figure": bool(q["has_figure"]),
                "status": q["status"], "review": bool(q["review"]), "problem": q["problem"],
                "edited": bool(q["edited"]), "model": q["model"], "mastered_at": q["mastered_at"],
                "created_at": q["created_at"], "stage": extra.get("stage", ""),
                "image": image, "figures": figs, "fig_scale": P.clean_figset(q["fig_scale"]),   # 插图调过的大小（0.10.14 起，旧版本导入时忽略）
                "kps": _kps(conn, q["id"]),
            })
        z.writestr("manifest.json", json.dumps({"kind": KIND, "format": FORMAT, "app_version": VERSION, "created_at": now_iso(),
                                                "count": len(items)}, ensure_ascii=False, indent=1))
        z.writestr("questions.json", json.dumps(items, ensure_ascii=False, indent=1))
    return len(items)


def _clean_scales(v) -> dict:
    from ..papers.service import clean_figset
    return clean_figset(v)


def _read(z: zipfile.ZipFile, name: str) -> bytes:
    if not name or name.startswith("/") or ".." in name:
        raise ExchangeError("题目包里有不安全的路径")
    return z.read(name)


def import_package(conn, files: FileStore, zip_path: Path, child_id: str) -> dict:
    """导入题目包到指定孩子。已经有的题（同一个编号）跳过；知识点按图谱编号对上的才挂。"""
    from .detach import DETACHED, _placeholder
    if not conn.execute("SELECT 1 FROM children WHERE id=?", (child_id,)).fetchone():
        raise ExchangeError("请先选择导入给哪个孩子")
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise ExchangeError("不是有效的题目包（zip 打不开，可能没传完整）")
    with z:
        try:
            m = json.loads(z.read("manifest.json"))
        except KeyError:
            raise ExchangeError("不是错题本导出的题目包")
        if m.get("kind") != KIND:
            raise ExchangeError("这是整体备份文件，请到“恢复备份”里用" if m.get("kind") == "wqbook-backup"
                                else "不是错题本导出的题目包")
        if int(m.get("format") or 1) > FORMAT:
            raise ExchangeError(f"题目包来自更新版本的程序（{m.get('app_version')}），请先升级程序再导入")
        items = json.loads(z.read("questions.json"))
        added = skipped = kp_ok = kp_miss = 0
        now = now_iso()
        shells: dict = {}
        with tx(conn):
            _placeholder(conn, files)
            for it in items:
                qid = str(it.get("id") or "")
                if not qid or conn.execute("SELECT 1 FROM questions WHERE id=?", (qid,)).fetchone():
                    skipped += 1
                    continue
                # 一天一类一个看不见的空记录，带孩子、日期、年级（和清理过原照片的题一样）
                key = (it.get("date"), it.get("purpose") or "wrong", it.get("grade"), it.get("term") or "")
                if key not in shells:
                    bid = new_ulid()
                    conn.execute("INSERT INTO batches(id, child_id, purpose, origin, homework_date, grade, term, note,"
                                 " status, page_count, created_at, updated_at, deleted_at, purged_at, extra)"
                                 " VALUES (?,?,?,'import',?,?,?,'导入的题目包','ready',0,?,?,?,?,?)",
                                 (bid, child_id, key[1], key[0], key[2], key[3], now, now, now, now,
                                  json.dumps({"imported": True})))
                    shells[key] = bid
                image_hash = None
                if it.get("image"):
                    data = _read(z, it["image"])
                    ext = it["image"].rsplit(".", 1)[-1].lower()
                    try:
                        w, h = Image.open(io.BytesIO(data)).size
                    except Exception:
                        w = h = None
                    image_hash = files.put(conn, data, ext, w, h)
                grp = conn.execute("SELECT COALESCE(MIN(grp), 0) - 1 FROM questions WHERE page_id=?",
                                   (DETACHED,)).fetchone()[0]
                status = it.get("status") if it.get("status") in ("done", "failed") else "failed"
                conn.execute(
                    "INSERT INTO questions(id, batch_id, page_id, grp, image_hash, status, subject, qtype, stem, options,"
                    " has_figure, review, problem, edited, model, sort, created_at, updated_at, extra, mastered_at,"
                    " kp_status, kp_edited) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (qid, shells[key], DETACHED, min(grp, -1), image_hash, status, it.get("subject") or "",
                     it.get("qtype") or "", it.get("stem") or "", json.dumps(it.get("options") or [], ensure_ascii=False),
                     1 if it.get("has_figure") else 0, 1 if it.get("review") else 0, it.get("problem") or "",
                     1 if it.get("edited") else 0, it.get("model") or "", added, it.get("created_at") or now, now,
                     json.dumps({"stage": it.get("stage", ""), "imported": True}, ensure_ascii=False),
                     it.get("mastered_at"), "", 0))
                sc = {str(k): v for k, v in _clean_scales(it.get("fig_scale")).items()}
                if sc:
                    conn.execute("UPDATE questions SET fig_scale=? WHERE id=?", (json.dumps(sc), qid))
                for f in it.get("figures") or []:
                    data = _read(z, f["file"])
                    im = Image.open(io.BytesIO(data))
                    fh = files.put(conn, data, "jpg", im.width, im.height)
                    conn.execute("INSERT OR IGNORE INTO question_figures(question_id, n, hash, est_mm) VALUES (?,?,?,?)",
                                 (qid, int(f["n"]), fh, float(f.get("est_mm") or 0)))
                linked = 0
                for k in it.get("kps") or []:
                    node = conn.execute(
                        "SELECT n.id, n.tax_id FROM kp_nodes n JOIN taxonomies t ON t.id=n.tax_id"
                        " WHERE n.code=? AND (t.id=? OR t.name=?) ORDER BY t.id=? DESC LIMIT 1",
                        (k.get("code"), k.get("tax_id"), k.get("tax_name"), k.get("tax_id"))).fetchone()
                    if node is None:
                        kp_miss += 1
                        continue
                    conn.execute("INSERT OR IGNORE INTO question_kps(question_id, node_id, tax_id, source, created_at)"
                                 " VALUES (?,?,?,'manual',?)", (qid, node["id"], node["tax_id"], now))
                    linked += 1
                    kp_ok += 1
                if linked:
                    conn.execute("UPDATE questions SET kp_status='done' WHERE id=?", (qid,))
                added += 1
    return {"added": added, "skipped": skipped, "kps_linked": kp_ok, "kps_missing": kp_miss}


# ---------- Excel 清单 ----------

def export_excel(conn, rows: list, out: Path) -> int:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "题目"
    head = ["日期", "孩子", "用途", "年级", "学科", "题型", "题干", "选项", "知识点", "状态", "要看一下", "练过几次", "题目编号"]
    widths = [11, 8, 6, 9, 7, 8, 60, 30, 40, 8, 9, 8, 28]
    ws.append(head)
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = w
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="E8EEFC")
    ws.freeze_panes = "A2"
    names: dict = {}
    for q in rows:
        if q["child_id"] not in names:
            names[q["child_id"]] = _child_name(conn, q["child_id"])
        kps = "；".join(k["path"] or k["name"] for k in _kps(conn, q["id"]))
        times = conn.execute("SELECT COUNT(DISTINCT i.paper_id) FROM paper_items i JOIN papers p ON p.id=i.paper_id"
                             " WHERE i.question_id=? AND p.deleted_at IS NULL", (q["id"],)).fetchone()[0]
        ws.append([q["day"], names[q["child_id"]], "习题" if q["eff_purpose"] == "practice" else "错题",
                   _grade_label(q["grade"], q["term"]), q["subject"], q["qtype"], q["stem"],
                   "\n".join(json.loads(q["options"] or "[]")), kps, "已掌握" if q["mastered_at"] else "待巩固",
                   "是" if q["review"] else "", times, q["id"]])
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(vertical="top", wrap_text=c.column in (7, 8, 9))
    ws.auto_filter.ref = ws.dimensions
    wb.save(out)
    return len(rows)
