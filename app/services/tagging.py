"""给题目挂知识点（自动），以及批量补挂。"""
import json
import re
import time

from ..core import settings
from ..core.grade import stage_of
from ..core.timeutil import now_iso
from ..db.conn import tx
from ..recog import tagger
from ..recog.llm import PRESETS, LLMError, chat_text
from . import recognizer

USAGE_KEY = "_tag.usage"


def usage(app_conn) -> tuple[int, int]:
    d = settings.get_internal(app_conn, USAGE_KEY) or {}
    return int(d.get(time.strftime("%Y-%m"), 0)), int(settings.get(app_conn, "recog.tag_monthly"))


def _add_usage(app_conn):
    d = settings.get_internal(app_conn, USAGE_KEY) or {}
    m = time.strftime("%Y-%m")
    d = {k: v for k, v in d.items() if k >= m[:4]}
    d[m] = int(d.get(m, 0)) + 1
    settings.set_internal(app_conn, USAGE_KEY, d)


class TagError(Exception):
    pass


def _call(app_conn, user: str, skip: set) -> str:
    used, cap = usage(app_conn)
    if cap and used >= cap:
        raise TagError(f"本月挂知识点已调用 {used} 次，到了设置的上限")
    errors = []
    for name in recognizer.chain(app_conn):
        if name in skip:
            continue
        try:
            text, _ = chat_text(app_conn, name, tagger.SYSTEM, user, desc="挂知识点")
            _add_usage(app_conn)
            return text
        except LLMError as e:
            errors.append(f"{PRESETS[name]['label']}：{e}")
            if e.kind in ("setup", "quota", "busy", "network"):
                skip.add(name)
    raise TagError("；".join(errors) or "没有可用的模型")


STAGES = ("小学", "初中", "高中")


def active_stages(app_conn) -> list[str]:
    v = settings.get(app_conn, "tax.stages") or ""
    return [x for x in STAGES if x in v]


def taxonomies_for(conn, subject: str, stage: str) -> list[dict]:
    out = []
    for t in conn.execute("SELECT * FROM taxonomies WHERE enabled=1 ORDER BY sort, created_at"):
        if t["subject"] and t["subject"] != subject:
            continue
        if t["stage"] and stage and t["stage"] != stage:
            continue
        out.append(dict(t))
    return out


def _guess_subject(conn, app_conn, q, stage: str, skip: set) -> tuple[str, str]:
    """题目没填学科：按设置决定用哪个学科的图谱。返回 (学科, 用不了时的说明)。"""
    subjects = sorted({t["subject"] for t in conn.execute("SELECT subject, stage FROM taxonomies WHERE enabled=1")
                       if t["subject"] and not (t["stage"] and stage and t["stage"] != stage)})
    if not subjects:
        return "", f"没有{stage}的已启用图谱"
    mode = settings.get(app_conn, "tag.no_subject")
    if mode == "ask":
        return "", "学科空着：先选学科再挂知识点"
    if len(subjects) == 1:
        return subjects[0], ""
    if mode != "auto":
        return "", f"学科空着，有{'、'.join(subjects)}几个学科的图谱：先选学科再挂知识点"
    stem, opts = tagger.question_text(q)
    try:
        text = _call(app_conn, tagger.SUBJECT_ASK.format(subjects="、".join(subjects), stem=stem + opts), skip)
    except TagError as e:
        return "", f"学科空着，判断学科失败：{e}"
    guess = tagger.field(text, "subject")
    if guess not in subjects:
        return "", "学科空着，模型也看不出是哪个学科：先选学科再挂知识点"
    return guess, ""


def _ask(app_conn, q, tree, ids: list[str], what: str, skip: set, n: int = tagger.MAX_PICK,
         group: bool = False, focus: str = "") -> tuple[list[str], str, str]:
    """问一次模型；格式不对就提醒一次再问。返回 (挑中的节点, 没挑的原因, 模型写的“考什么”)。"""
    stem, opts = tagger.question_text(q)
    extra = opts + (f"\n（初步判断：{focus}）" if focus else "")
    user = tagger.build_prompt(q["subject"], q["qtype"], stem, tree.outline(ids), what, n, extra, group)
    text = _call(app_conn, user, skip)
    r = tagger.parse_reply(text, len(ids), n)
    if r is None:
        text = _call(app_conn, user + tagger.RETRY, skip)
        r = tagger.parse_reply(text, len(ids), n)
        if r is None:
            snippet = re.sub(r"\s+", " ", text or "")[:60]
            raise TagError(f"模型回复的格式不对（{snippet or '空回复'}）")
    return [ids[i] for i in r[0]], r[1], (tagger.field(text, "focus") if group else "")


def _ask_list(app_conn, q, tree, ids, what, skip, focus="") -> tuple[list[str], str]:
    """列表不长就问一次；太长就分块各挑几个入围，最后在入围的里面再挑一次。"""
    if tagger.fits(tree, ids):
        picks, reason, _ = _ask(app_conn, q, tree, ids, what, skip, focus=focus)
        return picks, reason
    short, reasons = [], []
    for part in tagger.chunks(tree, ids):
        p, r, _ = _ask(app_conn, q, tree, part, what, skip, focus=focus)
        short += p
        if not p and r:
            reasons.append(r)
    if len(short) <= tagger.MAX_PICK:
        return short, (reasons[0] if reasons and not short else "")
    picks, reason, _ = _ask(app_conn, q, tree, tree.sort(short), what, skip, focus=focus)
    return picks, reason


def _pick(conn, app_conn, q, tax, cands, skip) -> tuple[list, str]:
    what = "课本章节" if tax["kind"] == "textbook" else "知识点"
    tree = tagger.Tree(conn, tax["id"])
    by_id = {r["id"]: r for r in cands}
    ids = [r["id"] for r in cands]
    groups = None if tagger.fits(tree, ids) else tree.groups(ids)
    if not groups:          # 不长一次问完；没有层次可用就分块
        picks, reason = _ask_list(app_conn, q, tree, ids, what, skip)
        return [by_id[i] for i in picks], reason
    # 先挑大类（顺便写一句考什么），再在大类里挑；按文字相似度从全部候选里补几个
    members = dict(groups)
    gp, reason, focus = _ask(app_conn, q, tree, [g for g, _ in groups], what + "大类", skip,
                             n=tagger.MAX_GROUP_PICK, group=True)
    if not gp:
        return [], reason
    sub = [x for g in gp for x in members[g]]
    stem, opts = tagger.question_text(q)
    rest = [x for x in ids if x not in set(sub)]
    sub = tree.sort(sub + tagger.similar(tree, rest, " ".join((focus, stem, opts))))
    picks, reason = _ask_list(app_conn, q, tree, sub, what, skip, focus)
    return [by_id[i] for i in picks], reason


def _note(conn, qid: str, note: str) -> None:
    q = conn.execute("SELECT extra FROM questions WHERE id=?", (qid,)).fetchone()
    extra = json.loads(q["extra"] or "{}")
    if note:
        extra["kp_note"] = note[:300]
    else:
        extra.pop("kp_note", None)
    conn.execute("UPDATE questions SET extra=? WHERE id=?", (json.dumps(extra, ensure_ascii=False), qid))


def question_stage(q) -> str:
    """题目的学段：识别时模型判断的优先，其次按这一批的年级算。"""
    extra = json.loads(q["extra"] or "{}")
    if extra.get("stage") in STAGES:
        return extra["stage"]
    return stage_of(q["grade"]) if q["grade"] else ""


def tag_question(conn, app_conn, qid: str, skip: set | None = None, force: bool = False,
                 replace_manual: bool = False) -> str:
    """返回 done/none/failed/skipped。人改过知识点的题不动（force 也不动）；
    replace_manual：人在这道题上点了“重新挂知识点”并确认替换手动改的，挂成功才替换，失败保留原来的。"""
    skip = skip if skip is not None else set()
    from .bank import GRADE_EXPR, TERM_EXPR
    q = conn.execute(f"SELECT q.*, {GRADE_EXPR} AS grade, {TERM_EXPR} AS term FROM questions q JOIN batches b ON b.id=q.batch_id"
                     " WHERE q.id=?", (qid,)).fetchone()
    if q is None or q["status"] != "done" or not q["stem"]:
        return "skipped"
    if q["kp_edited"] and not replace_manual:
        return "skipped"
    if q["kp_status"] == "done" and not force:
        return "skipped"
    if q["problem"].startswith("挂知识点失败"):        # 旧版本把失败原因写在这里，清掉
        conn.execute("UPDATE questions SET problem='', review=0 WHERE id=?", (qid,))
    stage = question_stage(q)
    if stage and stage not in active_stages(app_conn):
        conn.execute("UPDATE questions SET kp_status='none' WHERE id=?", (qid,))
        _note(conn, qid, f"{stage}没有启用，不挂知识点（设置 → 图谱 里可以打开）")
        return "none"
    filled = ""
    if not q["subject"] and not taxonomies_for(conn, "", stage):     # 不分学科的图谱照常用，不用猜
        subject, msg = _guess_subject(conn, app_conn, q, stage, skip)
        if not subject:
            conn.execute("UPDATE questions SET kp_status='none' WHERE id=?", (qid,))
            _note(conn, qid, msg)
            return "none"
        conn.execute("UPDATE questions SET subject=? WHERE id=? AND subject=''", (subject, qid))
        q = dict(q, subject=subject)
        filled = f"学科空着，按“{subject}”挂的，学科已自动填上（不对可以改）"
    taxes = taxonomies_for(conn, q["subject"], stage)
    if not taxes:
        conn.execute("UPDATE questions SET kp_status='none' WHERE id=?", (qid,))
        _note(conn, qid, f"没有{stage}{q['subject'] or ''}的已启用图谱")
        return "none"
    chosen, notes, errors = [], [], []
    for tax in taxes:
        cands = tagger.candidates(conn, tax, q["grade"], q["term"])
        if not cands:
            continue
        try:
            picked, reason = _pick(conn, app_conn, q, tax, cands, skip)
        except TagError as e:
            errors.append(f"{tax['name']}：{e}")
            continue
        chosen += [(tax["id"], r["id"]) for r in picked]
        if not picked:
            notes.append(f"{tax['name']}里没有合适的" + (f"：{reason}" if reason else ""))
    now = now_iso()
    if replace_manual and not chosen:        # 没挂上新的：手动挂的留着，状态不动
        _note(conn, qid, ("挂知识点失败：" if errors and not notes else "") + "；".join([filled] * bool(filled) + notes + errors))
        return "failed" if errors and not notes else "none"
    if errors and not chosen and not notes:
        conn.execute("UPDATE questions SET kp_status='failed' WHERE id=?", (qid,))
        _note(conn, qid, "挂知识点失败：" + "；".join(errors))
        return "failed"
    with tx(conn):
        conn.execute("DELETE FROM question_kps WHERE question_id=?" + ("" if replace_manual else " AND source='auto'"),
                     (qid,))
        if replace_manual:
            conn.execute("UPDATE questions SET kp_edited=0 WHERE id=?", (qid,))
        for tid, nid in chosen:
            conn.execute("INSERT OR IGNORE INTO question_kps(question_id, node_id, tax_id, source, created_at)"
                         " VALUES (?,?,?,'auto',?)", (qid, nid, tid, now))
        conn.execute("UPDATE questions SET kp_status=? WHERE id=?", ("done" if chosen else "none", qid))
        _note(conn, qid, "；".join([filled] * bool(filled) + notes + errors))
    return "done" if chosen else "none"


def tag_batch(conn, app_conn, batch_id: str, force: bool = False, progress=None, check_cancel=None) -> dict:
    ids = [r["id"] for r in conn.execute(
        "SELECT id FROM questions WHERE batch_id=? AND status='done' AND kp_edited=0 AND deleted_at IS NULL"
        + ("" if force else " AND kp_status IN ('', 'failed', 'none')") + " ORDER BY sort", (batch_id,))]
    res = {"questions": len(ids), "done": 0, "failed": 0, "none": 0}
    skip: set = set()
    for i, qid in enumerate(ids):
        if check_cancel:
            check_cancel()
        if progress:
            progress(100 * i // max(1, len(ids)), f"挂知识点 第 {i + 1}/{len(ids)} 题")
        st = tag_question(conn, app_conn, qid, skip, force=True)
        if st in res:
            res[st] += 1
    return res
