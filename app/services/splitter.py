"""切题流程：调用切题引擎，把结果存成框；框的增删改、合并、选择。"""
import json
import sqlite3
import time

from ..core import settings
from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx
from ..imaging.geom import clamp_box, fixed_box_to_raw, raw_box_to_fixed
from ..split import SplitError, get_engine

MIN_SIZE = 0.01        # 框的最小边长（相对）
ROLES = ("question", "figure", "answer")


class BoxError(ValueError):
    """给用户看的错误。"""


def working_hash(p: sqlite3.Row) -> str:
    return p["fixed_hash"] if p["use_fixed"] and p["fixed_hash"] else p["raw_hash"]


DOWN_KEY = "_split.down"          # 暂时不可用的引擎：{name: {"until": 时间戳, "reason": 原因}}
DOWN_SECONDS = {"setup": 600, "quota": 6 * 3600}   # 密钥或权限问题 10 分钟后再试；额度用完 6 小时后再试


CLOUD = ("baidu", "aliyun")        # 外部接口，按顺序优先于本地切题
USAGE_KEY = "_split.usage"         # 每月成功调用次数：{"2026-10": {"baidu": 12}}


def engine_chain(app_conn: sqlite3.Connection) -> list:
    """按顺序：打开了的外部接口（百度、阿里云），最后是本地切题。"""
    names = [n for n in CLOUD if settings.get(app_conn, f"split.{n}")] + ["local"]
    return [get_engine(n, app_conn) for n in names]


def _month() -> str:
    return time.strftime("%Y-%m")


def usage(app_conn, name: str) -> tuple[int, int]:
    """(本月已用次数, 上限；0 表示不限)。本地切题不计数。"""
    if name not in CLOUD:
        return 0, 0
    d = settings.get_internal(app_conn, USAGE_KEY) or {}
    return int((d.get(_month()) or {}).get(name, 0)), int(settings.get(app_conn, f"split.{name}_monthly"))


def add_usage(app_conn, name: str) -> None:
    if name not in CLOUD:
        return
    d = settings.get_internal(app_conn, USAGE_KEY) or {}
    m = _month()
    d = {k: v for k, v in d.items() if k >= m[:4]}       # 只留今年的
    cur = d.setdefault(m, {})
    cur[name] = int(cur.get(name, 0)) + 1
    settings.set_internal(app_conn, USAGE_KEY, d)


def over_cap(app_conn, name: str) -> str | None:
    used, cap = usage(app_conn, name)
    if cap and used >= cap:
        return f"本月已调用 {used} 次，到了设置的上限"
    return None


def _down_map(app_conn) -> dict:
    d = settings.get_internal(app_conn, DOWN_KEY) or {}
    now = time.time()
    return {k: v for k, v in d.items() if isinstance(v, dict) and v.get("until", 0) > now}


def mark_down(app_conn, name: str, kind: str, reason: str) -> None:
    secs = DOWN_SECONDS.get(kind)
    if not secs or name not in CLOUD:
        return
    d = _down_map(app_conn)
    d[name] = {"until": time.time() + secs, "reason": reason[:200], "kind": kind}
    settings.set_internal(app_conn, DOWN_KEY, d)


def clear_down(app_conn, name: str | None = None) -> None:
    """换了密钥或测试成功后，不再跳过这个引擎。"""
    d = _down_map(app_conn)
    if name is None:
        d = {}
    else:
        d.pop(name, None)
    settings.set_internal(app_conn, DOWN_KEY, d)


def engine_status(app_conn: sqlite3.Connection) -> dict:
    chain = engine_chain(app_conn)
    down = _down_map(app_conn)
    items = []
    for e in chain:
        ok, msg = e.configured()
        if ok and e.name in down:
            ok, msg = False, down[e.name]["reason"] + "（暂时跳过）"
        if ok and over_cap(app_conn, e.name):
            ok, msg = False, over_cap(app_conn, e.name)
        used, cap = usage(app_conn, e.name)
        items.append({"name": e.name, "label": e.label, "ready": ok, "message": msg,
                      "cloud": e.name in CLOUD, "used": used, "cap": cap})
    first = items[0]
    usable = [i for i in items if i["ready"]]
    return {"name": first["name"], "label": first["label"], "ready": bool(usable),
            "primary_ready": first["ready"], "message": first["message"] if not first["ready"] else "",
            "using": usable[0]["label"] if usable else "", "chain": items,
            "auto": settings.get(app_conn, "split.auto")}


# ---------- 切题 ----------

def _store_result(conn, page: sqlite3.Row, image_hash: str, questions, engine_name: str) -> int:
    now = now_iso()
    with tx(conn):
        conn.execute("DELETE FROM boxes WHERE page_id=?", (page["id"],))
        sort = 0
        for i, q in enumerate(questions, start=1):
            for role, rects, sel in (("question", q.rects, 1), ("figure", q.figures, 1), ("answer", q.answers, 0)):
                for r in rects:
                    sort += 1
                    conn.execute(
                        "INSERT INTO boxes(id, page_id, image_hash, x, y, w, h, role, grp, label, origin, selected,"
                        " sort, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,'auto',?,?,?,?)",
                        (new_ulid(), page["id"], image_hash, *r, role, i, q.label, sel, sort, now, now))
        conn.execute("UPDATE pages SET split_status='done', split_engine=?, split_hash=?, split_error=NULL,"
                     " updated_at=? WHERE id=?", (engine_name, image_hash, now, page["id"]))
    return len(questions)


def _fail(conn, page_id: str, msg: str) -> None:
    conn.execute("UPDATE pages SET split_status='failed', split_error=?, updated_at=? WHERE id=?",
                 (msg[:300], now_iso(), page_id))


def split_page(conn, app_conn, files: FileStore, page_id: str, engines=None, skip: set | None = None,
               autorotate: bool = True) -> int:
    """切一页，返回切出的题数。按顺序换引擎；都不行时抛 SplitError（页面状态已记为失败）。
    skip：这一批里已经确认用不了的引擎，直接跳过（会被更新）。
    autorotate：发现页面横着或倒着时自动转正（人刚手动转过的页不再自动转，以人为准）。"""
    engines = engines if engines is not None else engine_chain(app_conn)
    skip = skip if skip is not None else set()
    rotated = not autorotate
    while True:
        p, h, f, data = _page_image(conn, files, page_id)
        try:
            return _split_once(conn, app_conn, p, h, f, data, engines, skip, check_rotation=not rotated)
        except SplitError as e:
            if e.kind != "rotate" or rotated:
                raise
            # 本地切题发现这一页是横着或倒着的：把这一页转正（原图、矫正图一起转），再切一次
            from .importer import rotate_page
            rotate_page(conn, files, page_id, e.deg)
            rotated = True


def _page_image(conn, files: FileStore, page_id: str):
    p = conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if p is None:
        raise SplitError("找不到这一页")
    h = working_hash(p)
    f = conn.execute("SELECT ext, width, height FROM files WHERE hash=?", (h,)).fetchone()
    try:
        data = files.path_for(h, f["ext"]).read_bytes()
    except Exception as e:
        _fail(conn, page_id, f"读不到这一页的图片：{e.__class__.__name__}")
        raise SplitError("读不到这一页的图片")
    return p, h, f, data


def _split_once(conn, app_conn, p, h, f, data, engines, skip: set, check_rotation: bool) -> int:
    page_id = p["id"]
    down = _down_map(app_conn)
    errors = []
    for eng in engines:
        if eng.name in skip:
            continue
        if eng.name in down:
            skip.add(eng.name)
            errors.append(f"{eng.label}：{down[eng.name]['reason']}")
            continue
        ok, msg = eng.configured()
        if ok:
            msg = over_cap(app_conn, eng.name)
            ok = msg is None
        if not ok:
            skip.add(eng.name)
            errors.append(f"{eng.label}：{msg}")
            continue
        try:
            kw = {"check_rotation": True} if check_rotation and eng.name == "local" else {}
            qs = eng.split(data, f["width"], f["height"], scan=bool(p["use_fixed"]), **kw)
        except SplitError as e:
            if e.kind == "rotate":
                raise
            errors.append(f"{eng.label}：{e}")
            if e.kind in ("setup", "quota", "busy", "network"):
                skip.add(eng.name)          # 这一批剩下的页不再用它
                mark_down(app_conn, eng.name, e.kind, str(e))
            continue
        except Exception as e:
            errors.append(f"{eng.label}：切题出错 {e.__class__.__name__}")
            continue
        add_usage(app_conn, eng.name)
        return _store_result(conn, p, h, qs, eng.name)
    msg = "；".join(errors) if errors else "没有可用的切题服务，请到 设置 → 服务 里配置"
    _fail(conn, page_id, msg)
    raise SplitError(msg)


def split_batch(conn, app_conn, files: FileStore, batch_id: str, page_ids: list[str] | None = None,
                progress=None, check_cancel=None, base_pct: int = 0, autorotate: bool = True) -> dict:
    """切一批里还没切或切失败的页（或指定的页）。某个服务用不了时，剩下的页自动换下一个。"""
    if page_ids:
        rows = conn.execute("SELECT id FROM pages WHERE batch_id=? AND id IN (%s) ORDER BY sort"
                            % ",".join("?" * len(page_ids)), (batch_id, *page_ids)).fetchall()
    else:
        rows = conn.execute("SELECT id FROM pages WHERE batch_id=? AND split_status IN ('none','failed','pending')"
                            " ORDER BY sort", (batch_id,)).fetchall()
    ids = [r["id"] for r in rows]
    if not ids:
        return {"pages": 0, "questions": 0, "failed": 0}
    engines = engine_chain(app_conn)
    conn.execute("UPDATE pages SET split_status='pending' WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)
    total_q, failed, last_err, skip = 0, 0, None, set()
    for i, pid in enumerate(ids):
        if check_cancel:
            check_cancel()
        if progress:
            progress(base_pct + (100 - base_pct) * i // len(ids), f"切题 第 {i + 1}/{len(ids)} 页")
        try:
            total_q += split_page(conn, app_conn, files, pid, engines, skip, autorotate=autorotate)
        except SplitError as e:
            failed += 1
            last_err = str(e)
    return {"pages": len(ids), "questions": total_q, "failed": failed, "error": last_err if failed else None}


# ---------- 读取 ----------

def page_boxes(conn, p: sqlite3.Row) -> list[dict]:
    """返回页面上的框；同时给出换算到另一张图（原图/矫正图）上的位置，查看对照用。"""
    geom = json.loads(p["geom"] or "{}")
    wh = working_hash(p)
    on_fixed = bool(p["use_fixed"] and p["fixed_hash"])
    out = []
    for b in conn.execute("SELECT * FROM boxes WHERE page_id=? ORDER BY grp, sort", (p["id"],)):
        box = (b["x"], b["y"], b["w"], b["h"])
        alt = None
        if geom and p["fixed_hash"]:
            alt = fixed_box_to_raw(geom, box) if on_fixed else raw_box_to_fixed(geom, box)
        out.append({"id": b["id"], "x": b["x"], "y": b["y"], "w": b["w"], "h": b["h"], "role": b["role"],
                    "grp": b["grp"], "label": b["label"], "origin": b["origin"], "selected": bool(b["selected"]),
                    "stale": b["image_hash"] != wh, "alt": list(alt) if alt else None})
    return out


def batch_counts(conn, batch_id: str) -> dict:
    r = conn.execute(
        "SELECT COUNT(DISTINCT b.page_id || ':' || b.grp) total,"
        " COUNT(DISTINCT CASE WHEN b.selected=1 THEN b.page_id || ':' || b.grp END) sel"
        " FROM boxes b JOIN pages p ON p.id=b.page_id WHERE p.batch_id=? AND b.role='question'",
        (batch_id,)).fetchone()
    return {"questions": r["total"], "selected": r["sel"]}


# ---------- 修改 ----------

def _page(conn, page_id) -> sqlite3.Row:
    p = conn.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
    if p is None:
        raise KeyError(page_id)
    return p


def _box(conn, box_id) -> sqlite3.Row:
    b = conn.execute("SELECT * FROM boxes WHERE id=?", (box_id,)).fetchone()
    if b is None:
        raise KeyError(box_id)
    return b


def _check(x, y, w, h) -> tuple[float, float, float, float]:
    x, y, w, h = clamp_box(float(x), float(y), float(w), float(h))
    if w < MIN_SIZE or h < MIN_SIZE:
        raise BoxError("框太小了")
    return x, y, w, h


def add_box(conn, page_id: str, x, y, w, h, role: str = "question") -> str:
    p = _page(conn, page_id)
    if role not in ("question", "figure"):
        raise BoxError("框的类型不对")
    x, y, w, h = _check(x, y, w, h)
    grp = conn.execute("SELECT COALESCE(MAX(grp), 0) + 1 FROM boxes WHERE page_id=?", (page_id,)).fetchone()[0]
    sort = conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM boxes WHERE page_id=?", (page_id,)).fetchone()[0]
    bid, now = new_ulid(), now_iso()
    conn.execute("INSERT INTO boxes(id, page_id, image_hash, x, y, w, h, role, grp, origin, selected, sort,"
                 " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,'manual',1,?,?,?)",
                 (bid, page_id, working_hash(p), x, y, w, h, role, grp, sort, now, now))
    if p["split_status"] != "done":
        conn.execute("UPDATE pages SET split_status='done', split_hash=? WHERE id=?", (working_hash(p), page_id))
    return bid


def update_box(conn, box_id: str, fields: dict) -> None:
    b = _box(conn, box_id)
    x, y, w, h = (fields.get(k, b[k]) for k in ("x", "y", "w", "h"))
    x, y, w, h = _check(x, y, w, h)
    role = fields.get("role", b["role"])
    if role not in ("question", "figure"):
        raise BoxError("框的类型不对")
    grp = b["grp"]
    if role == "figure" and b["role"] != "figure":
        host = _host_group(conn, b, (x, y, w, h))
        grp = host if host is not None else grp
    if fields.get("grp") is not None and int(fields["grp"]) != grp:     # 改归属：插图归到指定的那道题
        if role != "figure":
            raise BoxError("只有插图可以改归属")
        if not conn.execute("SELECT 1 FROM boxes WHERE page_id=? AND grp=? AND role='question'",
                            (b["page_id"], int(fields["grp"]))).fetchone():
            raise BoxError("找不到要归到的那道题")
        grp = int(fields["grp"])
    conn.execute("UPDATE boxes SET x=?, y=?, w=?, h=?, role=?, grp=?, updated_at=? WHERE id=?",
                 (x, y, w, h, role, grp, now_iso(), box_id))
    if grp != b["grp"]:                       # 并进别的题：跟着那道题的选中状态
        sel = conn.execute("SELECT MAX(selected) FROM boxes WHERE page_id=? AND grp=? AND role='question'",
                           (b["page_id"], grp)).fetchone()[0]
        conn.execute("UPDATE boxes SET selected=? WHERE id=?", (sel or 0, box_id))


def _host_group(conn, b, rect) -> int | None:
    """设为插图时：找它属于哪道题（同一张图上）。
    1. 和某道题的框重叠三成以上：归那道题；
    2. 否则在同一栏（左右有交叠）里找：题目开头在图上方、离图最近的那道（题号一般在图的上面）；
       上方没有题（图在一栏最上面）就找下方最近的；
    3. 同一栏里一道题都没有：找离得最近的那道。"""
    x, y, w, h = rect
    qs = conn.execute("SELECT grp, x, y, w, h FROM boxes WHERE page_id=? AND role='question' AND id<>? AND image_hash=?",
                      (b["page_id"], b["id"], b["image_hash"])).fetchall()
    if not qs:
        return None
    best, best_a = None, 0.0
    for q in qs:
        ix = max(0.0, min(x + w, q["x"] + q["w"]) - max(x, q["x"]))
        iy = max(0.0, min(y + h, q["y"] + q["h"]) - max(y, q["y"]))
        if ix * iy > best_a:
            best, best_a = q["grp"], ix * iy
    if best is not None and best_a >= 0.3 * w * h:
        return best
    cy = y + h / 2
    col = [q for q in qs if min(x + w, q["x"] + q["w"]) - max(x, q["x"]) > 0]
    if col:
        above = [q for q in col if q["y"] <= cy]
        if above:
            return max(above, key=lambda q: q["y"])["grp"]
        return min(col, key=lambda q: q["y"])["grp"]
    cx = x + w / 2
    return min(qs, key=lambda q: (q["x"] + q["w"] / 2 - cx) ** 2 + (q["y"] + q["h"] / 2 - cy) ** 2)["grp"]


def delete_box(conn, box_id: str) -> None:
    _box(conn, box_id)
    conn.execute("DELETE FROM boxes WHERE id=?", (box_id,))


def select_group(conn, page_id: str, grp: int, selected: bool) -> None:
    """选中/取消一道题。跨页合并的题：点哪一段都是整道题一起选中或取消。"""
    from . import joins
    p = _page(conn, page_id)
    keys = [(page_id, grp)]
    for j in joins.resolve(conn, p["batch_id"]):
        if any((x["page_id"], x["grp"]) == (page_id, grp) for x in j):
            keys = [(x["page_id"], x["grp"]) for x in j]
    for pid, g in keys:
        conn.execute("UPDATE boxes SET selected=?, updated_at=? WHERE page_id=? AND grp=? AND role IN ('question','figure')",
                     (1 if selected else 0, now_iso(), pid, g))


def select_page(conn, page_id: str, selected: bool) -> None:
    _page(conn, page_id)
    conn.execute("UPDATE boxes SET selected=?, updated_at=? WHERE page_id=? AND role IN ('question','figure')",
                 (1 if selected else 0, now_iso(), page_id))


def merge(conn, page_id: str, box_ids: list[str]) -> int:
    """把几个框所在的题合成一道题。返回合并后的题号。"""
    _page(conn, page_id)
    rows = [_box(conn, b) for b in box_ids]
    if any(r["page_id"] != page_id for r in rows):
        raise BoxError("只能合并同一页上的框")
    grps = sorted({r["grp"] for r in rows})
    if len(grps) < 2:
        raise BoxError("至少选两道题才能合并")
    target = grps[0]
    with tx(conn):
        conn.execute("UPDATE boxes SET grp=?, selected=1, updated_at=? WHERE page_id=? AND grp IN (%s)"
                     % ",".join("?" * len(grps)), (target, now_iso(), page_id, *grps))
    return target


def ungroup(conn, page_id: str, grp: int) -> None:
    """把一道题拆开：每个题目框单独成题，插图框留在第一个里。"""
    _page(conn, page_id)
    qs = conn.execute("SELECT id FROM boxes WHERE page_id=? AND grp=? AND role='question' ORDER BY sort",
                      (page_id, grp)).fetchall()
    if len(qs) < 2:
        raise BoxError("这道题只有一个框，不用拆")
    nxt = conn.execute("SELECT COALESCE(MAX(grp), 0) + 1 FROM boxes WHERE page_id=?", (page_id,)).fetchone()[0]
    with tx(conn):
        for i, r in enumerate(qs[1:]):
            conn.execute("UPDATE boxes SET grp=?, updated_at=? WHERE id=?", (nxt + i, now_iso(), r["id"]))


def set_working_image(conn, page_id: str, use_fixed: bool) -> bool:
    """改用原图或矫正图切题。框是按旧图切的，清掉并标记为待切。返回是否有变化。"""
    p = _page(conn, page_id)
    if use_fixed and not p["fixed_hash"]:
        raise BoxError("这一页没有矫正图")
    if bool(p["use_fixed"]) == use_fixed:
        return False
    h = p["fixed_hash"] if use_fixed else p["raw_hash"]
    f = conn.execute("SELECT width, height FROM files WHERE hash=?", (h,)).fetchone()
    with tx(conn):
        conn.execute("DELETE FROM boxes WHERE page_id=?", (page_id,))
        conn.execute("UPDATE pages SET use_fixed=?, width=?, height=?, split_status='none', split_hash=NULL,"
                     " split_error=NULL, updated_at=? WHERE id=?",
                     (1 if use_fixed else 0, f["width"], f["height"], now_iso(), page_id))
    return True
