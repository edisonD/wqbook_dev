"""跨页题合并：同一次上传里，几段切出来的题拼成一道题（比如题目从第 1 页末尾接到第 2 页开头）。

只记一个清单，放在上传记录的附加信息里（batches.extra 的 joins）：
    [[框编号, 框编号, ...], ...]   每一项是一道合并题，按勾选的先后排，第一个是题的开头
框编号是这一段的一个题目框。用框编号不用"第几题"：题号会因为编辑页的合并、拆开而变，框编号不变。

合并不改动任何框和照片，拆开就是从清单里删掉这一项，每段原样变回单独的题。
清单在用的时候才核对：框删了、页面重新切题了（框编号找不到），这一项就自动不算了，不会拼错。
合并题算在开头那段名下（题的编号、识别、组卷都认开头那段）；后面几段不再单独算题，
选中与否也跟着开头那段。
"""
import json

KEY = "joins"


def raw(conn, batch_id: str) -> list[list[str]]:
    r = conn.execute("SELECT extra FROM batches WHERE id=?", (batch_id,)).fetchone()
    if r is None:
        return []
    try:
        v = json.loads(r["extra"] or "{}").get(KEY) or []
    except ValueError:
        return []
    return [[str(x) for x in j] for j in v if isinstance(j, list)]


def resolve(conn, batch_id: str) -> list[list[dict]]:
    """核对后的合并清单：每一项是按顺序的几段 [{box_id, page_id, grp, page_sort}]，至少两段。
    框找不到、不是题目框、不在这一批、同一段出现两次的，都去掉。"""
    out, used = [], set()
    for j in raw(conn, batch_id):
        pieces = []
        for bid in j:
            b = conn.execute("SELECT x.id, x.page_id, x.grp, p.sort FROM boxes x JOIN pages p ON p.id=x.page_id"
                             " WHERE x.id=? AND x.role='question' AND p.batch_id=?", (bid, batch_id)).fetchone()
            if b is None:
                continue
            key = (b["page_id"], b["grp"])
            if key in used:
                continue
            used.add(key)
            pieces.append({"box_id": b["id"], "page_id": b["page_id"], "grp": b["grp"], "page_sort": b["sort"]})
        if len(pieces) >= 2:
            out.append(pieces)
        else:
            for p in pieces:
                used.discard((p["page_id"], p["grp"]))
    return out


def maps(conn, batch_id: str) -> tuple[dict, dict]:
    """(开头 -> 后面几段, 后面某段 -> 开头)，键都是 (page_id, grp)。"""
    heads, tails = {}, {}
    for j in resolve(conn, batch_id):
        h = (j[0]["page_id"], j[0]["grp"])
        heads[h] = [(p["page_id"], p["grp"]) for p in j[1:]]
        for p in j[1:]:
            tails[(p["page_id"], p["grp"])] = h
    return heads, tails


def batch_of_page(conn, page_id: str) -> str:
    r = conn.execute("SELECT batch_id FROM pages WHERE id=?", (page_id,)).fetchone()
    return r["batch_id"] if r else ""


def save(conn, batch_id: str, joins: list[list[str]]) -> None:
    """整体替换清单（只改 joins 这一项，附加信息里的别的内容不动）。"""
    clean = [[str(x) for x in dict.fromkeys(j)] for j in joins if isinstance(j, list) and len(set(j)) >= 2]
    conn.execute("UPDATE batches SET extra=json_set(COALESCE(NULLIF(extra, ''), '{}'), '$.joins', json(?)) WHERE id=?",
                 (json.dumps(clean), batch_id))


def piece(b) -> int:
    """框属于合并题的第几段（0 是开头；没合并的框也是 0）。"""
    try:
        return int(b["_piece"] or 0)
    except (KeyError, IndexError, TypeError):
        return 0
