"""原页面：题目所在的整页原照片（看作答痕迹、下载、批量导出）。

一律用原照片（转正后的原图），不用矫正图；框是画在矫正图上的，换算到原图上再标。
原照片已彻底删除的题（挂在占位页上）没有原页面。
"""
import io
import json
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

from ..core.files import FileStore
from ..imaging.geom import fixed_box_to_raw

MAX_PAGES = 200          # 一次最多导出多少页（同步生成，太多会等很久）


def _raw_box(page, b) -> tuple | None:
    """框换算到原图上的相对坐标。"""
    box = (b["x"], b["y"], b["w"], b["h"])
    if b["image_hash"] == page["raw_hash"]:
        return box
    if page["fixed_hash"] and b["image_hash"] == page["fixed_hash"]:
        return fixed_box_to_raw(json.loads(page["geom"] or "{}"), box)
    return None


def _one(conn, page_id: str, boxes) -> dict | None:
    p = conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if p is None or not p["raw_hash"]:
        return None
    f = conn.execute("SELECT width, height FROM files WHERE hash=?", (p["raw_hash"],)).fetchone()
    if f is None:
        return None
    out = []
    for bx in boxes:
        r = _raw_box(p, bx)
        if r:
            out.append({"x": r[0], "y": r[1], "w": r[2], "h": r[3], "role": bx["role"]})
    idx = conn.execute("SELECT COUNT(*) FROM pages WHERE batch_id=? AND sort < ?", (p["batch_id"], p["sort"])).fetchone()[0]
    total = conn.execute("SELECT COUNT(*) FROM pages WHERE batch_id=?", (p["batch_id"],)).fetchone()[0]
    return {"page_id": p["id"], "batch_id": p["batch_id"], "hash": p["raw_hash"], "width": f["width"],
            "height": f["height"], "boxes": out, "page_no": idx + 1, "pages": total}


def page_info(conn, qid: str) -> dict | None:
    """一道题的原页面：原图、这道题的框（原图上的相对坐标）、第几页。没有原页面返回 None。
    跨页合并的题在几页上：parts 按段的顺序列出每一页（第一项就是开头那页，和外层一样）。"""
    from .recognizer import group_boxes
    q = conn.execute("SELECT page_id, grp FROM questions WHERE id=?", (qid,)).fetchone()
    if q is None or q["page_id"] == "detached":
        return None
    boxes = group_boxes(conn, q["page_id"], q["grp"])
    order: list = []
    for bx in boxes:
        if bx["page_id"] not in order:
            order.append(bx["page_id"])
    parts = []
    for pid in order or [q["page_id"]]:
        one = _one(conn, pid, [bx for bx in boxes if bx["page_id"] == pid])
        if one:
            parts.append(one)
    if not parts:
        return None
    return {**parts[0], "parts": parts}


def _open(conn, files: FileStore, h: str) -> Image.Image:
    f = conn.execute("SELECT ext FROM files WHERE hash=?", (h,)).fetchone()
    im = Image.open(files.path_for(h, f["ext"]))
    im.load()
    return im.convert("RGB")


def _mark(im: Image.Image, boxes: list) -> Image.Image:
    d = ImageDraw.Draw(im)
    lw = max(3, round(min(im.size) / 300))
    for x, y, w, h in boxes:
        d.rectangle((x * im.width, y * im.height, (x + w) * im.width, (y + h) * im.height),
                    outline=(220, 40, 40), width=lw)
    return im


def collect(conn, rows) -> tuple[list[dict], int]:
    """按题的顺序列出要导出的原页面（同一页只出一次）。返回 (页列表, 没有原页面跳过的题数)。"""
    from .bank import DATE_EXPR
    pages: dict = {}
    skipped = 0
    for q in rows:
        info = page_info(conn, q["id"])
        if info is None:
            skipped += 1
            continue
        for part in info["parts"]:
            pg = pages.get(part["page_id"])
            if pg is None:
                b = conn.execute(f"SELECT b.purpose, {DATE_EXPR} AS day, c.name FROM batches b"
                                 " LEFT JOIN children c ON c.id=b.child_id WHERE b.id=?", (part["batch_id"],)).fetchone()
                pg = pages[part["page_id"]] = {**part, "day": b["day"] if b else "", "child": (b["name"] if b else "") or "",
                                               "marks": []}
            pg["marks"] += [(x["x"], x["y"], x["w"], x["h"]) for x in part["boxes"] if x["role"] == "question"]
    return list(pages.values()), skipped


def file_name(pg: dict, ext: str) -> str:
    parts = [pg["day"] or "", pg["child"], f"第{pg['page_no']}页"]
    return "_".join(x for x in parts if x).replace("/", "-") + "." + ext


def export(conn, files: FileStore, rows, out: Path, fmt: str = "pdf", mark: bool = False) -> dict:
    """fmt：pdf（一页照片一张 A4，方便打印）/ zip（原图打包，方便存档）。mark：用红框标出选中的题。"""
    pages, skipped = collect(conn, rows)
    if not pages:
        raise ValueError("这些题都没有原照片（原照片已彻底删除）" if skipped else "没有可以导出的原页面")
    if len(pages) > MAX_PAGES:
        raise ValueError(f"一次最多导出 {MAX_PAGES} 页，现在有 {len(pages)} 页，请缩小范围（比如按日期筛选）")
    if fmt == "zip":
        used: set = set()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:
            for pg in pages:
                name = file_name(pg, "jpg")
                k = 2
                while name in used:
                    name = file_name(pg, "jpg").replace(".jpg", f"-{k}.jpg")
                    k += 1
                used.add(name)
                im = _open(conn, files, pg["hash"])
                if mark:
                    im = _mark(im, pg["marks"])
                b = io.BytesIO()
                im.save(b, "JPEG", quality=90)
                z.writestr(name, b.getvalue())
    else:
        import pymupdf
        doc = pymupdf.open()
        a4 = pymupdf.paper_rect("a4")
        margin = 18
        for pg in pages:
            im = _open(conn, files, pg["hash"])
            if mark:
                im = _mark(im, pg["marks"])
            im.thumbnail((2400, 2400))
            b = io.BytesIO()
            im.save(b, "JPEG", quality=85)
            land = im.width > im.height
            rect = pymupdf.Rect(0, 0, a4.height, a4.width) if land else a4
            page = doc.new_page(width=rect.width, height=rect.height)
            page.insert_image(pymupdf.Rect(margin, margin + 10, rect.width - margin, rect.height - margin),
                              stream=b.getvalue(), keep_proportion=True)
            page.insert_text((margin, margin + 2), file_name(pg, "").rstrip("."), fontsize=8, fontname="china-s",
                             color=(0.45, 0.45, 0.45))
        doc.save(str(out), deflate=True)
        doc.close()
    return {"pages": len(pages), "skipped": skipped}
