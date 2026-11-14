"""图谱编辑：新建下级、改名称和说明、停用/恢复、移动；自动留旧版本，可以恢复。

原则：
- 节点 id 永远不变，题目只认 id，所以改名、移动都不影响已挂的知识点
- 保存过的节点不删，只停用：题上挂着的照旧显示，自动挂、搜索、点选都不再出现；随时能恢复
- “最下一级”按“有没有启用中的下级”算：给最下一级加了下级，它就成了上级；下级全停用，它又变回最下一级
- 覆盖导入前、每天第一次编辑前，自动存一份旧版本（只存节点），每套留最近 KEEP 份
"""
import json
import time

from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.conn import tx

KEEP = 3
NAME_MAX = 60
NOTE_MAX = 300
COLS = ("id", "parent_id", "code", "name", "note", "depth", "is_leaf", "grade", "term", "sort", "disabled_at")


class EditError(ValueError):
    pass


# ---------- 旧版本 ----------

def snapshot(conn, tid: str, reason: str, daily: bool = False) -> None:
    """存一份当前的节点。daily：今天已经因为编辑存过就不再存（每改一下就存，“上一版”很快就没用了）。"""
    if daily:
        today = time.strftime("%Y-%m-%d")
        if conn.execute("SELECT 1 FROM kp_versions WHERE tax_id=? AND reason LIKE '编辑前%' AND created_at>=?",
                        (tid, today)).fetchone():
            return
    rows = [dict(zip(COLS, r)) for r in conn.execute(f"SELECT {', '.join(COLS)} FROM kp_nodes WHERE tax_id=? ORDER BY sort",
                                                    (tid,))]
    if not rows:
        return
    conn.execute("INSERT INTO kp_versions(id, tax_id, reason, created_at, data) VALUES (?,?,?,?,?)",
                 (new_ulid(), tid, reason, now_iso(), json.dumps(rows, ensure_ascii=False)))
    old = [r[0] for r in conn.execute("SELECT id FROM kp_versions WHERE tax_id=? ORDER BY created_at DESC, id DESC",
                                      (tid,))][KEEP:]
    for vid in old:
        conn.execute("DELETE FROM kp_versions WHERE id=?", (vid,))


def versions(conn, tid: str) -> list[dict]:
    return [{"id": r["id"], "reason": r["reason"], "created_at": r["created_at"],
             "nodes": len(json.loads(r["data"]))}
            for r in conn.execute("SELECT * FROM kp_versions WHERE tax_id=? ORDER BY created_at DESC, id DESC", (tid,))]


def restore(conn, tid: str, vid: str) -> None:
    """恢复到某个旧版本：按 id 把名称、说明、位置、停用状态改回去；那之后新建的点停用（不删）。
    恢复前先把现在的存一份，恢复错了还能再恢复回来。"""
    v = conn.execute("SELECT * FROM kp_versions WHERE id=? AND tax_id=?", (vid, tid)).fetchone()
    if v is None:
        raise EditError("找不到这个旧版本")
    data = json.loads(v["data"])
    with tx(conn):
        snapshot(conn, tid, "恢复前")
        now = now_iso()
        keep = {d["id"] for d in data}
        for d in data:
            if conn.execute("SELECT 1 FROM kp_nodes WHERE id=?", (d["id"],)).fetchone():
                conn.execute("UPDATE kp_nodes SET parent_id=?, code=?, name=?, note=?, depth=?, is_leaf=?, grade=?, term=?,"
                             " sort=?, disabled_at=? WHERE id=?",
                             (*(d[c] for c in COLS[1:]), d["id"]))
            else:
                conn.execute(f"INSERT INTO kp_nodes(tax_id, {', '.join(COLS)}) VALUES (?{', ?' * len(COLS)})",
                             (tid, *(d[c] for c in COLS)))
        conn.execute(f"UPDATE kp_nodes SET disabled_at=? WHERE tax_id=? AND disabled_at IS NULL"
                     f" AND id NOT IN ({','.join('?' * len(keep))})", (now, tid, *keep))
        _refresh(conn, tid)


# ---------- 编辑 ----------

def _node(conn, nid: str):
    n = conn.execute("SELECT * FROM kp_nodes WHERE id=?", (nid,)).fetchone()
    if n is None:
        raise EditError("找不到这个知识点")
    return n


def _clean_name(name) -> str:
    name = " ".join(str(name or "").split())
    if not name:
        raise EditError("名称不能空")
    if len(name) > NAME_MAX:
        raise EditError(f"名称最多 {NAME_MAX} 个字")
    if "/" in name:
        raise EditError("名称里不能有 /")
    return name


def _clean_note(note) -> str:
    note = str(note or "").strip()
    if len(note) > NOTE_MAX:
        raise EditError(f"说明最多 {NOTE_MAX} 个字")
    return note


def _check_unique(conn, tid: str, parent_id, name: str, skip: str = "") -> None:
    """同一个上级下面，启用中的点不能重名。"""
    sql = "SELECT 1 FROM kp_nodes WHERE tax_id=? AND name=? AND disabled_at IS NULL AND id<>? AND "
    args = [tid, name, skip]
    if parent_id:
        sql += "parent_id=?"
        args.append(parent_id)
    else:
        sql += "(parent_id IS NULL OR parent_id NOT IN (SELECT id FROM kp_nodes WHERE tax_id=?))"
        args.append(tid)
    if conn.execute(sql, args).fetchone():
        raise EditError(f"同一个上级下面已经有“{name}”了")


def _subtree(conn, nid: str) -> list[str]:
    """nid 和它下面所有点，按先上级后下级、同级按原来顺序（先序）。"""
    out = [nid]
    for (cid,) in conn.execute("SELECT id FROM kp_nodes WHERE parent_id=? ORDER BY sort", (nid,)).fetchall():
        out += _subtree(conn, cid)
    return out


def _repath(conn, nid: str) -> None:
    """nid 和它下面所有点的完整路径、层数，按现在的上级重算。"""
    n = _node(conn, nid)
    p = conn.execute("SELECT path, depth FROM kp_nodes WHERE id=?", (n["parent_id"],)).fetchone() if n["parent_id"] else None
    path = (p["path"] + " / " if p else "") + n["name"]
    depth = (p["depth"] if p else 0) + 1
    conn.execute("UPDATE kp_nodes SET path=?, depth=? WHERE id=?", (path, depth, nid))
    for (cid,) in conn.execute("SELECT id FROM kp_nodes WHERE parent_id=?", (nid,)).fetchall():
        _repath(conn, cid)


def _refresh(conn, tid: str) -> None:
    """重算“最下一级”（没有启用中的下级），路径、层数；图谱算改过。"""
    conn.execute("UPDATE kp_nodes SET is_leaf = NOT EXISTS (SELECT 1 FROM kp_nodes c WHERE c.parent_id=kp_nodes.id"
                 " AND c.disabled_at IS NULL) WHERE tax_id=?", (tid,))
    for (nid,) in conn.execute("SELECT id FROM kp_nodes WHERE tax_id=? AND (parent_id IS NULL OR parent_id NOT IN"
                               " (SELECT id FROM kp_nodes WHERE tax_id=?))", (tid, tid)).fetchall():
        _repath(conn, nid)
    conn.execute("UPDATE taxonomies SET updated_at=? WHERE id=?", (now_iso(), tid))


def create(conn, tid: str, parent_id: str | None, name: str, note: str = "") -> str:
    """新建一个点：parent_id 空就是一级节点。排在同级最后；课本目录的年级、学期跟上级。"""
    if not conn.execute("SELECT 1 FROM taxonomies WHERE id=?", (tid,)).fetchone():
        raise EditError("找不到这套图谱")
    name, note = _clean_name(name), _clean_note(note)
    grade, term = None, ""
    if parent_id:
        p = _node(conn, parent_id)
        if p["tax_id"] != tid:
            raise EditError("上级不在这套图谱里")
        if p["disabled_at"]:
            raise EditError("上级已停用，先恢复它")
        grade, term = p["grade"], p["term"]
    _check_unique(conn, tid, parent_id, name)
    nid = new_ulid()
    with tx(conn):
        snapshot(conn, tid, "编辑前", daily=True)
        sort = conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM kp_nodes WHERE tax_id=?", (tid,)).fetchone()[0]
        conn.execute("INSERT INTO kp_nodes(id, tax_id, code, parent_id, name, path, depth, is_leaf, grade, term, note, sort)"
                     " VALUES (?,?,?,?,?,'',1,1,?,?,?,?)",
                     (nid, tid, "app-" + nid, parent_id, name, grade, term or "", note, sort))
        _refresh(conn, tid)
    return nid


def update(conn, nid: str, name: str | None = None, note: str | None = None) -> None:
    n = _node(conn, nid)
    sets, args = [], []
    if name is not None:
        name = _clean_name(name)
        if name != n["name"]:
            _check_unique(conn, n["tax_id"], n["parent_id"], name, nid)
            sets.append("name=?")
            args.append(name)
    if note is not None:
        sets.append("note=?")
        args.append(_clean_note(note))
    if not sets:
        return
    with tx(conn):
        snapshot(conn, n["tax_id"], "编辑前", daily=True)
        conn.execute(f"UPDATE kp_nodes SET {', '.join(sets)} WHERE id=?", (*args, nid))
        _refresh(conn, n["tax_id"])


def set_disabled(conn, nid: str, disabled: bool) -> None:
    """停用：有启用中的下级不行（先停下级）。恢复：上级停用着不行（先恢复上级）。"""
    n = _node(conn, nid)
    if disabled:
        if conn.execute("SELECT 1 FROM kp_nodes WHERE parent_id=? AND disabled_at IS NULL", (nid,)).fetchone():
            raise EditError("它下面还有启用中的知识点，先停用下级")
    else:
        if n["parent_id"]:
            p = conn.execute("SELECT disabled_at FROM kp_nodes WHERE id=?", (n["parent_id"],)).fetchone()
            if p and p["disabled_at"]:
                raise EditError("它的上级停用着，先恢复上级")
        _check_unique(conn, n["tax_id"], n["parent_id"], n["name"], nid)
    with tx(conn):
        snapshot(conn, n["tax_id"], "编辑前", daily=True)
        conn.execute("UPDATE kp_nodes SET disabled_at=? WHERE id=?", (now_iso() if disabled else None, nid))
        _refresh(conn, n["tax_id"])


def move(conn, nid: str, parent_id: str | None) -> None:
    """换上级（parent_id 空：移到最顶层）。id 不变，题挂的知识点不变；排到新上级最后。"""
    n = _node(conn, nid)
    tid = n["tax_id"]
    if (parent_id or None) == (n["parent_id"] or None):
        raise EditError("已经在这个上级下面了")
    grade, term = n["grade"], n["term"]
    if parent_id:
        p = _node(conn, parent_id)
        if p["tax_id"] != tid:
            raise EditError("不能移到别的图谱")
        if parent_id in _subtree(conn, nid):
            raise EditError("不能移到它自己或它的下级里")
        if p["disabled_at"]:
            raise EditError("不能移到已停用的点下面")
        if p["grade"]:                      # 课本目录：年级、学期跟新上级
            grade, term = p["grade"], p["term"]
    if not n["disabled_at"]:
        _check_unique(conn, tid, parent_id, n["name"], nid)
    with tx(conn):
        snapshot(conn, tid, "编辑前", daily=True)
        sort = conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM kp_nodes WHERE tax_id=?", (tid,)).fetchone()[0]
        conn.execute("UPDATE kp_nodes SET parent_id=? WHERE id=?", (parent_id or None, nid))
        # 整枝排到最后，上级在前、下级在后（按顺序读出来时上级总在下级前面）
        for k, x in enumerate(_subtree(conn, nid)):
            conn.execute("UPDATE kp_nodes SET sort=? WHERE id=?", (sort + k, x))
            if grade != n["grade"] or term != n["term"]:
                conn.execute("UPDATE kp_nodes SET grade=?, term=? WHERE id=?", (grade, term or "", x))
        _refresh(conn, tid)


def node_info(conn, nid: str) -> dict:
    n = _node(conn, nid)
    q = conn.execute("SELECT COUNT(*) FROM question_kps WHERE node_id=?", (nid,)).fetchone()[0]
    return {"id": n["id"], "name": n["name"], "note": n["note"], "path": n["path"], "parent_id": n["parent_id"],
            "disabled": bool(n["disabled_at"]), "questions": q, "app": n["code"].startswith("app-")}
