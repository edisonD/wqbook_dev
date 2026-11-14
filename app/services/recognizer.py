"""识别流程：按选中的框裁出题目图，交给识图大模型，存成题目。

选题页是"哪些题进题库"的唯一依据：
- 新选中的题 → 新建题目，等识别
- 框改过的题 → 没人改过文字就自动重新识别；人改过文字的不覆盖，标"框改过"提醒
- 取消选择或已不存在的题 → 从题库移出（点"完成"时先提示数量）
"""
import hashlib
import io
import json
import sqlite3
import time

from PIL import Image

from ..core import settings
from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..imaging.geom import reading_order
from ..recog import prompt
from ..recog.llm import PRESETS, LLMError, chat_image, configured
from .importer import gc_files

MAX_EDGE = 1600
USAGE_KEY = "_recog.usage"        # {"2026-10": 123}
DOWN_KEY = "_recog.down"          # 暂时跳过的模型 {name: {"until", "reason"}}
DOWN_SECONDS = {"setup": 600, "quota": 6 * 3600}


class RecogError(Exception):
    pass


# ---------- 模型链、用量 ----------

def chain(app_conn) -> list[str]:
    names = [settings.get(app_conn, "recog.provider")]
    fb = settings.get(app_conn, "recog.fallback")
    if fb and fb != "none" and fb not in names:
        names.append(fb)
    return names


def _month() -> str:
    return time.strftime("%Y-%m")


def usage(app_conn) -> tuple[int, int]:
    d = settings.get_internal(app_conn, USAGE_KEY) or {}
    return int(d.get(_month(), 0)), int(settings.get(app_conn, "recog.monthly"))


def add_usage(app_conn) -> None:
    d = settings.get_internal(app_conn, USAGE_KEY) or {}
    m = _month()
    d = {k: v for k, v in d.items() if k >= m[:4]}
    d[m] = int(d.get(m, 0)) + 1
    settings.set_internal(app_conn, USAGE_KEY, d)


def _down(app_conn) -> dict:
    d = settings.get_internal(app_conn, DOWN_KEY) or {}
    now = time.time()
    return {k: v for k, v in d.items() if isinstance(v, dict) and v.get("until", 0) > now}


def mark_down(app_conn, name, kind, reason):
    secs = DOWN_SECONDS.get(kind)
    if not secs:
        return
    d = _down(app_conn)
    d[name] = {"until": time.time() + secs, "reason": reason[:200]}
    settings.set_internal(app_conn, DOWN_KEY, d)


def clear_down(app_conn, name: str | None = None):
    d = _down(app_conn)
    if name is None:
        d = {}
    else:
        d.pop(name, None)
    settings.set_internal(app_conn, DOWN_KEY, d)


def status(app_conn) -> dict:
    down = _down(app_conn)
    used, cap = usage(app_conn)
    items = []
    for n in chain(app_conn):
        ok, msg = configured(app_conn, n)
        if ok and n in down:
            ok, msg = False, down[n]["reason"] + "（暂时跳过）"
        items.append({"name": n, "label": PRESETS[n]["label"], "ready": ok, "message": msg})
    over = bool(cap and used >= cap)
    ready = any(i["ready"] for i in items) and not over
    msg = "本月识别次数到了上限" if over else next((i["message"] for i in items if not i["ready"]), "")
    return {"ready": ready, "message": "" if ready else (msg or "识别模型还没配置好"), "chain": items,
            "used": used, "cap": cap, "auto": settings.get(app_conn, "recog.auto")}


# ---------- 框 → 题 ----------

def _page_boxes(conn, page_id: str, grp: int | None = None) -> list[dict]:
    sql = "SELECT * FROM boxes WHERE page_id=? AND role IN ('question','figure')"
    args: list = [page_id]
    if grp is not None:
        sql += " AND grp=?"
        args.append(grp)
    return [dict(r) for r in conn.execute(sql + " ORDER BY grp, sort", args)]


def _with_tails(conn, boxes: list[dict], tails: list) -> list[dict]:
    """开头那段的框后面接上合并进来的几段（每个框标上 _piece：第几段，0 是开头）。"""
    out = [{**b, "_piece": 0} for b in boxes]
    for k, (pid, g) in enumerate(tails, start=1):
        out += [{**b, "_piece": k} for b in _page_boxes(conn, pid, g)]
    return out


def _groups(conn, page_id: str) -> dict[int, list]:
    """本页选中的题：grp -> 框（题目框和插图框，不含手写区域）。
    跨页合并的题：开头那段带上后面几段的框；后面几段不单独算题（选中与否看开头那段）。"""
    from . import joins
    heads, tails = joins.maps(conn, joins.batch_of_page(conn, page_id))
    out: dict[int, list] = {}
    rows = _page_boxes(conn, page_id)
    sel = {r["grp"] for r in rows if r["role"] == "question" and r["selected"]}
    for r in rows:
        if r["grp"] in sel and (page_id, r["grp"]) not in tails:
            out.setdefault(r["grp"], []).append(r)
    out = {g: bs for g, bs in out.items() if any(b["role"] == "question" for b in bs)}
    return {g: (_with_tails(conn, bs, heads[(page_id, g)]) if (page_id, g) in heads else bs) for g, bs in out.items()}


def group_boxes(conn, page_id: str, grp: int) -> list:
    """一道题的全部框（不管选没选中；合并题带上后面几段）。题已经删了、取消选中了也要用（导出、摘下原照片）。"""
    from . import joins
    heads, _ = joins.maps(conn, joins.batch_of_page(conn, page_id))
    boxes = _page_boxes(conn, page_id, grp)
    return _with_tails(conn, boxes, heads[(page_id, grp)]) if (page_id, grp) in heads else boxes


def box_sig(boxes) -> str:
    items = sorted((b["role"], b["image_hash"], round(b["x"], 4), round(b["y"], 4), round(b["w"], 4),
                    round(b["h"], 4)) for b in boxes)
    return hashlib.sha1(json.dumps(items).encode()).hexdigest()[:16]


def plan(conn, batch_id: str) -> dict:
    """看看点"完成"后会发生什么：新增、重新识别、移出、人改过但框也改了的。"""
    add, redo, remove, changed_edited, restore = [], [], [], [], []
    keep = 0
    existing = {(q["page_id"], q["grp"]): q for q in       # 已脱离原照片的题不参与
                conn.execute("SELECT * FROM questions WHERE batch_id=? AND page_id<>'detached'", (batch_id,))}
    seen = set()
    for p in conn.execute("SELECT id, sort FROM pages WHERE batch_id=? ORDER BY sort", (batch_id,)):
        for grp, boxes in _groups(conn, p["id"]).items():
            key = (p["id"], grp)
            seen.add(key)
            sig = box_sig(boxes)
            q = existing.get(key)
            if q is None:
                add.append({"page_id": p["id"], "grp": grp, "sig": sig, "sort": p["sort"] * 1000 + grp})
                continue
            if q["deleted_at"]:                      # 在回收站里，又选上了：找回
                restore.append(q["id"])
            if q["box_sig"] != sig:
                (changed_edited if q["edited"] else redo).append({"id": q["id"], "sig": sig})
            elif q["status"] == "failed":
                redo.append({"id": q["id"], "sig": sig})
            elif not q["deleted_at"]:
                keep += 1
    remove = [q["id"] for k, q in existing.items() if k not in seen and not q["deleted_at"]]
    return {"add": add, "redo": redo, "remove": remove, "changed_edited": changed_edited, "keep": keep,
            "restore": restore}


def apply_plan(conn, files: FileStore, batch_id: str) -> dict:
    pl = plan(conn, batch_id)
    now = now_iso()
    with tx(conn):
        # 没选上的：放进回收站（可找回），真正删除要到回收站里清理
        for qid in pl["remove"]:
            conn.execute("UPDATE questions SET deleted_at=?, updated_at=? WHERE id=?", (now, now, qid))
        for qid in pl["restore"]:
            conn.execute("UPDATE questions SET deleted_at=NULL, updated_at=? WHERE id=?", (now, qid))
        for a in pl["add"]:
            qid = new_ulid()
            conn.execute("INSERT INTO questions(id, batch_id, page_id, grp, box_sig, status, sort, created_at,"
                         " updated_at) VALUES (?,?,?,?,?,'pending',?,?,?)",
                         (qid, batch_id, a["page_id"], a["grp"], a["sig"], a["sort"], now, now))
            conn.execute("UPDATE boxes SET question_id=? WHERE page_id=? AND grp=?", (qid, a["page_id"], a["grp"]))
        for r in pl["redo"]:
            conn.execute("UPDATE questions SET status='pending', box_sig=?, updated_at=? WHERE id=?",
                         (r["sig"], now, r["id"]))
        for r in pl["changed_edited"]:
            conn.execute("UPDATE questions SET review=1, problem='框改过，文字可能和截图对不上，可以点“重新识别”',"
                         " updated_at=? WHERE id=?", (now, r["id"]))
    return {k: (len(v) if isinstance(v, list) else v) for k, v in pl.items()}


def figure_positions(boxes) -> list[tuple[float, float]]:
    """手动标成插图的框：中心点在整道题范围里的相对位置，按从上到下、从左到右排。"""
    from .joins import piece
    # 合并题：几段从上往下摞起来算位置（第 k 段整体往下挪 k 个页高）
    boxes = [{"role": b["role"], "x": b["x"], "y": b["y"] + piece(b), "w": b["w"], "h": b["h"]} for b in boxes]
    qs = [b for b in boxes if b["role"] == "question"]
    figs = reading_order([b for b in boxes if b["role"] == "figure"])
    if not qs or not figs:
        return []
    x0 = min(b["x"] for b in qs + figs)
    y0 = min(b["y"] for b in qs + figs)
    x1 = max(b["x"] + b["w"] for b in qs + figs)
    y1 = max(b["y"] + b["h"] for b in qs + figs)
    w, h = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
    return [((b["x"] + b["w"] / 2 - x0) / w, (b["y"] + b["h"] / 2 - y0) / h) for b in figs]


def crop(conn, files: FileStore, boxes) -> bytes:
    """按框裁图。一道题有多个框（跨栏、插图）时上下拼起来；被别的框完全包住的框不重复裁。"""
    imgs: dict[str, Image.Image] = {}
    from .joins import piece
    rects = []
    for b in boxes:
        h = b["image_hash"]
        if h not in imgs:
            f = conn.execute("SELECT ext FROM files WHERE hash=?", (h,)).fetchone()
            if f is None:
                raise RecogError("找不到框所在的图片，可能页面已经变了，请重新切题")
            imgs[h] = Image.open(files.path_for(h, f["ext"])).convert("RGB")
        rects.append((h, b["x"], b["y"], b["x"] + b["w"], b["y"] + b["h"], piece(b)))

    def inside(a, c):
        return a[0] == c[0] and a[1] >= c[1] - 1e-4 and a[2] >= c[2] - 1e-4 and a[3] <= c[3] + 1e-4 \
            and a[4] <= c[4] + 1e-4 and a[:5] != c[:5]

    rects = [r for r in rects if not any(inside(r, o) for o in rects)]
    # 合并题按段的顺序；每段里左栏在前，再按上下
    rects.sort(key=lambda r: (r[5], round(r[1], 1) if r[1] > 0.45 else 0, r[2]))
    def stack(parts, gap=16, line=False):
        w = max(p.width for p in parts)
        h = sum(p.height for p in parts) + gap * (len(parts) - 1)
        out = Image.new("RGB", (w, h), (255, 255, 255))
        y = 0
        for i, p in enumerate(parts):
            if line and i:         # 跨页合并的段和段之间画一条浅灰虚线
                from PIL import ImageDraw
                d = ImageDraw.Draw(out)
                for x in range(0, w, 16):
                    d.line((x, y - gap // 2, min(w, x + 8), y - gap // 2), fill=(170, 170, 170), width=2)
            out.paste(p, (0, y))
            y += p.height + gap
        return out

    segs: dict[int, list] = {}
    for h, x0, y0, x1, y1, k in rects:
        im = imgs[h]
        W, H = im.size
        segs.setdefault(k, []).append(im.crop((int(x0 * W), int(y0 * H), max(int(x0 * W) + 1, int(x1 * W)),
                                               max(int(y0 * H) + 1, int(y1 * H)))))
    parts = [stack(segs[k]) for k in sorted(segs)]
    limit = MAX_EDGE
    if len(parts) == 1:
        out = parts[0]
    else:
        # 跨页合并：几段来自不同照片，大小不一，先缩放到一样宽再上下排（只给人看和打印截图用，识别是分段送的）
        tw = max(p.width for p in parts)
        parts = [p if p.width == tw else p.resize((tw, max(1, round(p.height * tw / p.width))), Image.LANCZOS)
                 for p in parts]
        out = stack(parts, gap=28, line=True)
        limit = MAX_EDGE * 3 // 2
    s = limit / max(out.size)
    if s < 1:
        out = out.resize((max(1, int(out.width * s)), max(1, int(out.height * s))), Image.LANCZOS)
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=90)
    return buf.getvalue()


# ---------- 识别 ----------

def recognize_image(app_conn, image: bytes, subject_hint: str = "", skip: set | None = None,
                    figures: int = 0, part: tuple[int, int] | None = None) -> dict:
    """按模型链识别一张题目图。返回 {ok, result|None, raw, model, error}。"""
    skip = skip if skip is not None else set()
    used, cap = usage(app_conn)
    if cap and used >= cap:
        return {"ok": False, "error": f"本月已识别 {used} 次，到了设置的上限", "raw": "", "model": ""}
    down = _down(app_conn)
    user = prompt.user_prompt(subject_hint, figures, part)
    errors = []
    for name in chain(app_conn):
        if name in skip:
            continue
        if name in down:
            skip.add(name)
            errors.append(f"{PRESETS[name]['label']}：{down[name]['reason']}")
            continue
        try:
            text, model = chat_image(app_conn, name, prompt.SYSTEM, user, image)
            add_usage(app_conn)
            res = prompt.parse_reply(text, subject_hint)
            if res is None:     # 格式不对，提醒一次再试
                text2, model = chat_image(app_conn, name, prompt.SYSTEM, user + "\n\n" + prompt.RETRY, image)
                add_usage(app_conn)
                res = prompt.parse_reply(text2, subject_hint)
                text = text2 if res is not None else text + "\n----\n" + text2
            return {"ok": True, "result": res, "raw": text, "model": model, "error": ""}
        except LLMError as e:
            errors.append(f"{PRESETS[name]['label']}：{e}")
            if e.kind in ("setup", "quota", "busy", "network"):
                skip.add(name)
                mark_down(app_conn, name, e.kind, str(e))
    return {"ok": False, "error": "；".join(errors) or "没有可用的识别模型，请到 设置 → 识别 里配置",
            "raw": "", "model": ""}


def _plain(text: str) -> str:
    """解析失败时把原文存成题干：去掉代码块标记和明显的 JSON 外壳。"""
    t = text.strip().strip("`")
    return t[:3000]


def _read_piece(conn, app_conn, files: FileStore, boxes, subject_hint: str, skip: set,
                part: tuple[int, int] | None = None) -> dict:
    """识别一段（一张图）：{ok, error, res(None 表示回复格式不对), raw, model, nfig 框出的插图数, problem}。"""
    try:
        img = crop(conn, files, boxes)
    except RecogError as e:
        return {"ok": False, "error": str(e)}
    fig_pos = figure_positions(boxes)
    r = recognize_image(app_conn, img, subject_hint, skip, len(fig_pos), part)
    if not r["ok"]:
        return {"ok": False, "error": r["error"]}
    res = r["result"]
    out = {"ok": True, "res": res, "raw": r["raw"], "model": r["model"], "nfig": len(fig_pos), "problem": ""}
    if res is None:
        out["problem"] = "模型回复的格式不对，下面是原文，请整理"
        return out
    if fig_pos:
        res["options"] = prompt.ensure_option_figures(res["stem"], res["options"], fig_pos)
        res["stem"] = prompt.ensure_figures(res["stem"], fig_pos, res["options"])
        res["stem"], res["options"] = prompt.renumber(res["stem"], res["options"])
        res["has_figure"] = True
    marks = prompt.count_marks(res["stem"], res["options"])
    if res["unclear"] and not res["stem"]:
        out["problem"] = "看不清，没认出来，请对照截图手动填写"
    elif "[?]" in res["stem"]:
        out["problem"] = "有看不清的字（[?]），请对照截图检查"
    elif marks > len(fig_pos):           # 模型标的图比人框出的多：以人框的为准，请人核对
        out["problem"] = f"文字里标了 {marks} 处图，只框出了 {len(fig_pos)} 张插图，请核对图的标记，或回选题页补框插图"
    return out


def _shift_figs(text: str, offset: int) -> str:
    """插图编号整体往后挪（合并题：第 2 段的 [图1] 接在第 1 段的图后面）。"""
    if not offset:
        return text
    return prompt.FIG_RE.sub(lambda m: f"[{m.group(1)}{int(m.group(2)) + offset}]" if m.group(2) else m.group(0), text)


def _merge_pieces(outs: list[dict], subject_hint: str) -> dict:
    """分段识别的结果按顺序拼成一道题。题型、学科、学段用开头那段的（没有就往后找）；插图编号顺延。"""
    stems, opts, problems, raws = [], [], [], []
    offset, has_fig = 0, False
    first = lambda key: next((o["res"][key] for o in outs if o["res"] and o["res"].get(key)), "")
    for k, o in enumerate(outs, start=1):
        res = o["res"]
        stem = res["stem"] if res else _plain(o["raw"])
        stems.append(_shift_figs(stem, offset))
        if res:
            opts += [_shift_figs(x, offset) for x in res["options"]]
            has_fig = has_fig or bool(res["has_figure"])
        if o["problem"]:
            problems.append(f"第 {k} 段：{o['problem']}")
        raws.append(f"----- 第 {k} 段 -----\n{o['raw']}")
        offset += o["nfig"]
    return {"stem": "\n".join(x for x in stems if x.strip()), "options": opts, "has_figure": has_fig or offset > 0,
            "subject": first("subject") or subject_hint, "qtype": first("qtype"), "stage": first("stage"),
            "problem": "；".join(problems), "raw": "\n".join(raws), "model": next((o["model"] for o in outs if o["model"]), "")}


def recognize_question(conn, app_conn, files: FileStore, qid: str, subject_hint: str, skip: set) -> str:
    """识别一道题，返回状态 done/failed。
    跨页合并的题：几段分别识别（每段告诉模型它是第几段），再由程序按顺序拼起来；截图是几段上下排的一张，只给人看。"""
    from .joins import piece
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if q is None:
        return "gone"
    boxes = _groups(conn, q["page_id"]).get(q["grp"])
    now = now_iso()
    if not boxes:
        conn.execute("UPDATE questions SET status='failed', problem='这道题的框不见了', updated_at=? WHERE id=?",
                     (now, qid))
        return "failed"
    try:
        img = crop(conn, files, boxes)
    except RecogError as e:
        conn.execute("UPDATE questions SET status='failed', problem=?, updated_at=? WHERE id=?", (str(e), now, qid))
        return "failed"
    with tx(conn):
        w, h = Image.open(io.BytesIO(img)).size
        ih = files.put(conn, img, "jpg", w, h)
        conn.execute("UPDATE questions SET image_hash=?, box_sig=?, updated_at=? WHERE id=?",
                     (ih, box_sig(boxes), now, qid))
    if q["image_hash"] and q["image_hash"] != ih:
        gc_files(conn, files, [q["image_hash"]])
    from .qfigs import owns
    if owns(conn, qid):       # 插图在题目编辑里改过：以那里为准，不按原照片上的插图框插标记
        boxes = [b for b in boxes if b["role"] != "figure"]
    ks = sorted({piece(b) for b in boxes})
    if len(ks) == 1:
        outs = [_read_piece(conn, app_conn, files, boxes, subject_hint, skip)]
    else:
        outs = []
        for i, k in enumerate(ks, start=1):
            o = _read_piece(conn, app_conn, files, [b for b in boxes if piece(b) == k], subject_hint, skip, (i, len(ks)))
            if not o["ok"]:
                o["error"] = f"第 {i} 段：{o['error']}"
                outs = [o]
                break
            outs.append(o)
    now = now_iso()
    bad = next((o for o in outs if not o["ok"]), None)
    if bad:
        conn.execute("UPDATE questions SET status='failed', problem=?, updated_at=? WHERE id=?",
                     (bad["error"][:500], now, qid))
        return "failed"
    if len(outs) == 1 and outs[0]["res"] is None:
        o = outs[0]
        conn.execute("UPDATE questions SET status='done', stem=?, review=1, problem=?, model=?, raw=?, edited=0,"
                     " updated_at=? WHERE id=?", (_plain(o["raw"]), o["problem"], o["model"], o["raw"][:20000], now, qid))
        return "done"
    if len(outs) == 1:
        o, res = outs[0], outs[0]["res"]
        m = {"stem": res["stem"], "options": res["options"], "has_figure": res["has_figure"],
             "subject": res["subject"] or subject_hint, "qtype": res["qtype"], "stage": res.get("stage") or "",
             "problem": o["problem"], "raw": o["raw"], "model": o["model"]}
    else:
        m = _merge_pieces(outs, subject_hint)
    extra = json.loads(q["extra"] or "{}")
    if m["stage"]:
        extra["stage"] = m["stage"]
    conn.execute("UPDATE questions SET status='done', subject=?, qtype=?, stem=?, options=?, has_figure=?,"
                 " review=?, problem=?, model=?, raw=?, edited=0, extra=?, updated_at=? WHERE id=?",
                 (m["subject"], m["qtype"], m["stem"], json.dumps(m["options"], ensure_ascii=False),
                  1 if m["has_figure"] else 0, 1 if m["problem"] else 0, m["problem"], m["model"], m["raw"][:20000],
                  json.dumps(extra, ensure_ascii=False), now, qid))
    return "done"


def recognize_batch(conn, app_conn, files: FileStore, batch_id: str, question_ids: list[str] | None = None,
                    progress=None, check_cancel=None) -> dict:
    b = conn.execute("SELECT subject FROM batches WHERE id=?", (batch_id,)).fetchone()
    if b is None:
        return {"skipped": "批次已删除"}
    if question_ids:
        conn.execute("UPDATE questions SET status='pending' WHERE batch_id=? AND page_id<>'detached' AND id IN (%s)"
                     % ",".join("?" * len(question_ids)), (batch_id, *question_ids))
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM questions WHERE batch_id=? AND status='pending' AND deleted_at IS NULL"
        " AND page_id<>'detached' ORDER BY sort",
        (batch_id,))]
    from . import tagging
    done = failed = tagged = 0
    skip: set = set()
    tag_skip: set = set()
    tag_auto = settings.get(app_conn, "recog.tag_auto")
    for i, qid in enumerate(ids):
        if check_cancel:
            check_cancel()
        if progress:
            progress(100 * i // max(1, len(ids)), f"识别 第 {i + 1}/{len(ids)} 题")
        st = recognize_question(conn, app_conn, files, qid, b["subject"], skip)
        if st == "done":
            done += 1
            if tag_auto:
                conn.execute("UPDATE questions SET kp_status='' WHERE id=? AND kp_edited=0", (qid,))
                if tagging.tag_question(conn, app_conn, qid, tag_skip) == "done":
                    tagged += 1
        elif st == "failed":
            failed += 1
    return {"questions": len(ids), "done": done, "failed": failed, "tagged": tagged}


# ---------- 读取、修改 ----------

def question_row(q: sqlite3.Row) -> dict:
    return {"id": q["id"], "batch_id": q["batch_id"], "page_id": q["page_id"], "grp": q["grp"],
            "image_hash": q["image_hash"], "deleted": bool(q["deleted_at"]), "mastered": bool(q["mastered_at"]),
            "status": q["status"], "subject": q["subject"], "qtype": q["qtype"], "stem": q["stem"],
            "options": json.loads(q["options"] or "[]"), "has_figure": bool(q["has_figure"]),
            "review": bool(q["review"]), "problem": q["problem"], "edited": bool(q["edited"]),
            "model": q["model"], "updated_at": q["updated_at"], "kp_status": q["kp_status"],
            "kp_edited": bool(q["kp_edited"]), "stage": json.loads(q["extra"] or "{}").get("stage", ""),
            "kp_note": json.loads(q["extra"] or "{}").get("kp_note", ""),
            "detached": q["page_id"] == "detached",
            "own_purpose": _col(q, "purpose") or "",    # 题自己改过的错题/习题（空：跟上传记录走）
            "fig_scale": {str(k): v for k, v in _scales(q).items()}}


def _col(q, name):
    try:
        return q[name]
    except (KeyError, IndexError):
        return None


def _scales(q) -> dict:
    from ..papers.service import clean_figset
    return clean_figset(_col(q, "fig_scale") or "{}")   # 原照片已删除：没有原页面，不能重新识别、调框


def batch_questions(conn, batch_id: str) -> list[dict]:
    from .taxonomy import question_kps
    out = []
    for q in conn.execute("SELECT * FROM questions WHERE batch_id=? AND deleted_at IS NULL ORDER BY sort", (batch_id,)):
        d = question_row(q)
        d["kps"] = question_kps(conn, q["id"])
        out.append(d)
    return out


def update_question(conn, qid: str, fields: dict) -> dict:
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    if q is None:
        raise KeyError(qid)
    sets, args = [], []
    if "stem" in fields:
        sets.append("stem=?")
        args.append(str(fields["stem"] or "")[:5000])
    if "options" in fields:
        opts = [str(o).strip() for o in (fields["options"] or []) if str(o).strip()][:12]
        sets.append("options=?")
        args.append(json.dumps(opts, ensure_ascii=False))
    if "subject" in fields:
        if fields["subject"] not in prompt.SUBJECTS + [""]:
            raise ValueError("学科不对")
        sets.append("subject=?")
        args.append(fields["subject"])
    if "qtype" in fields:
        if fields["qtype"] not in prompt.QTYPES + [""]:
            raise ValueError("题型不对")
        sets.append("qtype=?")
        args.append(fields["qtype"])
    if "fig_scale" in fields:             # 插图大小不算改文字：不影响“人改过、重新识别不覆盖”
        from ..papers.service import clean_figset
        sc = clean_figset(fields["fig_scale"])
        conn.execute("UPDATE questions SET fig_scale=? WHERE id=?", (json.dumps(sc), qid))
    if not sets:
        return question_row(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    sets += ["edited=1", "review=0", "problem=''", "updated_at=?"]
    if q["status"] == "failed" and fields.get("stem"):
        sets.append("status='done'")
    args += [now_iso(), qid]
    conn.execute(f"UPDATE questions SET {', '.join(sets)} WHERE id=?", args)
    return question_row(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())


def counts(conn, batch_id: str) -> dict:
    r = conn.execute("SELECT COUNT(*) n, SUM(status='done') done, SUM(status='failed') failed,"
                     " SUM(status='pending') pending, SUM(review=1) review FROM questions"
                     " WHERE batch_id=? AND deleted_at IS NULL",
                     (batch_id,)).fetchone()
    return {k: int(r[k] or 0) for k in ("n", "done", "failed", "pending", "review")}
