"""在题目编辑里直接加图、删图（不用回选题页改框）。

- 拍照来的题：第一次在这里加图或删图时，先把按框裁好的插图另存在题名下（question_figures），
  记上 extra.figs_own；以后这道题的插图就以这里为准，原照片上的插图框不再用（人说了算）。
- 手动录入、导入、原照片已删除的题：插图本来就存在题名下。
- 删第 k 张图：文字里对应的 [图k] 标记一起去掉，后面的编号往前挪，大小、对齐设置也跟着挪。
- 系统认为有图（识别时说有图，或文字里有“如图”），其实没有：人删掉它，记上 extra.no_fig，打印不再因此改用截图。
"""
import io
import json


from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..db.conn import tx
from ..recog import prompt
from .detach import DETACHED, FIG_PT

MAX_FIGS = 12


class FigError(ValueError):
    pass


def _extra(q) -> dict:
    try:
        return json.loads(q["extra"] or "{}")
    except (KeyError, IndexError, ValueError):
        return {}


def owns(conn, qid: str) -> bool:
    """这道题的插图是不是存在题名下（而不是按原照片上的框现裁）。"""
    q = conn.execute("SELECT page_id, extra FROM questions WHERE id=?", (qid,)).fetchone()
    return q is not None and (q["page_id"] == DETACHED or bool(_extra(q).get("figs_own")))


def dirty_papers(conn, qid: str) -> None:
    """插图变了，用到这道题的卷子要重新生成（和改文字时的触发器一样）。"""
    conn.execute("UPDATE papers SET extra=json_set(extra, '$.dirty', 1) WHERE version > 0 AND id IN"
                 " (SELECT paper_id FROM paper_items WHERE question_id=?)", (qid,))


def _set_extra(conn, qid: str, **kv) -> None:
    q = conn.execute("SELECT extra FROM questions WHERE id=?", (qid,)).fetchone()
    e = _extra(q)
    for k, v in kv.items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    conn.execute("UPDATE questions SET extra=? WHERE id=?", (json.dumps(e, ensure_ascii=False), qid))


def take_over(conn, files: FileStore, qid: str) -> None:
    """拍照来的题：把现在按框裁出的插图另存在题名下，以后以这里为准。已经是的不动。"""
    from ..papers import service as P
    from .recognizer import group_boxes
    if owns(conn, qid):
        return
    q = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
    pieces = P.figure_pieces(conn, files, q["page_id"], group_boxes(conn, q["page_id"], q["grp"]), FIG_PT, {})
    conn.execute("DELETE FROM question_figures WHERE question_id=?", (qid,))
    for k, (im, est) in enumerate(pieces, start=1):
        b = io.BytesIO()
        im.convert("RGB").save(b, "JPEG", quality=90)
        conn.execute("INSERT INTO question_figures(question_id, n, hash, est_mm) VALUES (?,?,?,?)",
                     (qid, k, files.put(conn, b.getvalue(), "jpg", im.width, im.height), est))
    _set_extra(conn, qid, figs_own=1)


def add(conn, files: FileStore, qid: str, data: bytes) -> int:
    """加一张图，接在最后。返回它是第几张。"""
    from .manual import ManualError, _jpeg
    try:
        b, w, h = _jpeg(data)
    except ManualError as e:
        raise FigError(str(e))
    with tx(conn):
        take_over(conn, files, qid)
        n = conn.execute("SELECT COUNT(*) FROM question_figures WHERE question_id=?", (qid,)).fetchone()[0]
        if n >= MAX_FIGS:
            raise FigError(f"插图最多 {MAX_FIGS} 张")
        conn.execute("INSERT INTO question_figures(question_id, n, hash, est_mm) VALUES (?,?,?,?)",
                     (qid, n + 1, files.put(conn, b, "jpg", w, h), round(min(60.0, w * 25.4 / 150), 1)))
        conn.execute("UPDATE questions SET has_figure=1, updated_at=? WHERE id=?", (now_iso(), qid))
        _set_extra(conn, qid, no_fig=None)
        dirty_papers(conn, qid)
    return n + 1


def drop_marker(stem: str, options: list[str], k: int, n_figs: int) -> tuple[str, list[str]]:
    """去掉对应第 k 张图（从 1 数）的标记，后面的编号往前挪。没对上图的标记（缺图）编号去掉，按先后补。"""
    texts = [stem] + list(options)
    idx = iter(prompt.resolve_markers(prompt.marker_numbers(texts), n_figs))

    def sub(m):
        i = next(idx, None)
        if i is None:
            return f"[{m.group(1)}]"
        if i == k - 1:
            return ""
        return f"[{m.group(1)}{i if i > k - 1 else i + 1}]"

    out = []
    for t in texts:
        lines = []
        for ln in (t or "").split("\n"):
            new = prompt.FIG_RE.sub(sub, ln)
            if new.strip() or new == ln:          # 只是因为去掉标记才空了的行不要
                lines.append(new.rstrip())
        out.append("\n".join(lines))
    return out[0].strip("\n"), [o.strip() for o in out[1:]]


def _shift(fs: dict, k: int) -> dict:
    """大小、对齐设置：第 k 张删掉，后面的往前挪。"""
    out = {}
    for key, v in (fs or {}).items():
        a = key.startswith("a")
        try:
            n = int(key[1:] if a else key)
        except ValueError:
            continue
        if n == k:
            continue
        n = n - 1 if n > k else n
        out[("a" if a else "") + str(n)] = v
    return out


def delete(conn, files: FileStore, qid: str, k: int, stem: str, options: list[str], fig_scale: dict) -> None:
    """删第 k 张图。stem/options/fig_scale：编辑页上现在的内容（一起保存）。"""
    from ..papers.service import clean_figset
    with tx(conn):
        take_over(conn, files, qid)
        rows = conn.execute("SELECT * FROM question_figures WHERE question_id=? ORDER BY n", (qid,)).fetchall()
        if not 1 <= k <= len(rows):
            raise FigError("没有这张图")
        stem, options = drop_marker(stem, options, k, len(rows))
        conn.execute("DELETE FROM question_figures WHERE question_id=?", (qid,))
        for i, r in enumerate([r for j, r in enumerate(rows, start=1) if j != k], start=1):
            conn.execute("INSERT INTO question_figures(question_id, n, hash, est_mm) VALUES (?,?,?,?)",
                         (qid, i, r["hash"], r["est_mm"]))
        left = len(rows) - 1
        sc = clean_figset(_shift(fig_scale, k))
        conn.execute("UPDATE questions SET stem=?, options=?, fig_scale=?, has_figure=?, edited=1, updated_at=?"
                     " WHERE id=?", (stem[:5000], json.dumps(options, ensure_ascii=False), json.dumps(sc),
                                     1 if left else 0, now_iso(), qid))
        if not left and not prompt.count_marks(stem, options):
            _set_extra(conn, qid, no_fig=1)      # 图都删了：这题不用图
        dirty_papers(conn, qid)


def no_fig(conn, qid: str) -> None:
    """系统认为有图、其实没有：人删掉它。"""
    conn.execute("UPDATE questions SET has_figure=0, updated_at=? WHERE id=?", (now_iso(), qid))
    _set_extra(conn, qid, no_fig=1)
    dirty_papers(conn, qid)
