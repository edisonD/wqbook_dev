"""跨页合并：几段切出来的题拼成一道（按勾选顺序），拆开原样恢复。"""
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core import security
from app.core.ulid import new_ulid
from app.db.app_db import open_app_db
from app.main import app

PW = "joinstest-123"


@pytest.fixture(scope="module")
def c():
    conn = open_app_db()
    security.set_password(conn, PW)
    conn.execute("DELETE FROM login_attempts")
    conn.close()
    with TestClient(app) as client:
        assert client.post("/api/auth/login", json={"password": PW}).status_code == 200
        yield client


def h(c):
    return {"x-csrf-token": c.cookies.get("wq_csrf", "")}


def _lib():
    from app import config
    from app.db.conn import connect
    return connect(config.MAIN_LIBRARY_DIR / "library.sqlite")


def _batch(conn, pages=2, per_page=2):
    """一批 pages 页，每页 per_page 道题（每题一个题目框，已经识别过），返回 (batch_id, [[(页, 框, 题)]])。"""
    from app.services import importer, recognizer
    files = importer.main_files()
    bid = new_ulid()
    day = "2026-10-20"
    conn.execute("INSERT INTO batches(id, status, homework_date, page_count, created_at, updated_at)"
                 " VALUES (?, 'ready', ?, ?, ?, ?)", (bid, day, pages, day, day))
    out = []
    for i in range(pages):
        im = Image.new("RGB", (600, 800), (255, 255 - 10 * i, 255))
        b = io.BytesIO()
        im.save(b, "JPEG")
        raw = files.put(conn, b.getvalue(), "jpg", 600, 800)
        sid, pid = new_ulid(), new_ulid()
        conn.execute("INSERT INTO sources(id, batch_id, file_hash, kind, created_at) VALUES (?,?,?, 'image', ?)",
                     (sid, bid, raw, day))
        conn.execute("INSERT INTO pages(id, batch_id, source_id, raw_hash, width, height, sort, created_at, updated_at)"
                     " VALUES (?,?,?,?,600,800,?,?,?)", (pid, bid, sid, raw, i, day, day))
        row = []
        for g in range(per_page):
            box = new_ulid()
            conn.execute("INSERT INTO boxes(id, page_id, image_hash, x, y, w, h, grp, created_at, updated_at)"
                         " VALUES (?,?,?,0.1,?,0.8,0.2,?,?,?)", (box, pid, raw, 0.1 + 0.4 * g, g, day, day))
            row.append((pid, box, g))
        out.append(row)
    recognizer.apply_plan(conn, files, bid)
    conn.execute("UPDATE questions SET status='done', stem='题' WHERE batch_id=?", (bid,))
    qid = {(r["page_id"], r["grp"]): r["id"] for r in conn.execute("SELECT * FROM questions WHERE batch_id=?", (bid,))}
    return bid, [[(p, b, qid[(p, g)]) for p, b, g in row] for row in out]


def test_merge_and_split(c):
    from app.services import importer, joins, origpages, recognizer, splitter
    conn = _lib()
    try:
        bid, pg = _batch(conn)
        (pa, a1, qa1), (_, a2, qa2) = pg[0]
        (pb, b1, qb1), (_, b2, qb2) = pg[1]
        # 汇总页的段：两页四段
        r = c.get(f"/api/batches/{bid}/pieces").json()
        assert [(x["page_no"], x["no"]) for x in r["pieces"]] == [(1, 1), (1, 2), (2, 1), (2, 2)] and r["joins"] == []
        assert c.get(r["pieces"][0]["img"]).status_code == 200
        # 先看影响：第 2 页第 1 题已经识别过，合并后进回收站
        im = c.put(f"/api/batches/{bid}/joins", json={"joins": [[a2, b1]], "dry_run": True}, headers=h(c)).json()
        assert im["hidden"] == 1 and im["recognized"]
        # 同一段不能放两次
        assert c.put(f"/api/batches/{bid}/joins", json={"joins": [[a2, b1], [b1, b2]]}, headers=h(c)).status_code == 400
        conn.execute("UPDATE questions SET fig_scale='{\"1\": 1.5}' WHERE id=?", (qa2,))
        r = c.put(f"/api/batches/{bid}/joins", json={"joins": [[a2, b1]]}, headers=h(c)).json()
        assert r["joins"] == [[a2, b1]]
        assert conn.execute("SELECT fig_scale FROM questions WHERE id=?", (qa2,)).fetchone()[0] == "{}"
        # 合并后：第 1 页第 2 题带上第 2 页第 1 题的框；第 2 页第 1 题不再单独算题
        g1, g2 = recognizer._groups(conn, pa), recognizer._groups(conn, pb)
        assert [(b["page_id"], joins.piece(b)) for b in g1[1]] == [(pa, 0), (pb, 1)] and 0 not in g2 and 1 in g2
        img = Image.open(io.BytesIO(recognizer.crop(conn, importer.main_files(), g1[1])))
        assert img.height > 250                     # 两段上下拼起来
        pl = recognizer.plan(conn, bid)
        assert [x["id"] for x in pl["redo"]] == [qa2] and pl["remove"] == [qb1]
        recognizer.apply_plan(conn, importer.main_files(), bid)
        assert conn.execute("SELECT deleted_at FROM questions WHERE id=?", (qb1,)).fetchone()[0]
        b = c.get(f"/api/batches/{bid}").json()
        assert b["counts"]["questions"] == 3 and len(b["joins"]) == 1
        # 回收站里标出“已并进跨页题”
        tq = c.get("/api/trash?section=questions&limit=100").json()
        items = tq.get("questions") or tq.get("items") or []
        assert any(x["id"] == qb1 and x.get("merged") for x in items)
        # 原页面：两页都有
        info = origpages.page_info(conn, qa2)
        assert [p["page_id"] for p in info["parts"]] == [pa, pb]
        # 点哪一段都是整道题一起取消选中
        splitter.select_group(conn, pb, 0, False)
        assert not recognizer._groups(conn, pa).get(1)
        splitter.select_group(conn, pa, 1, True)
        # 拆开：后面那段从回收站找回，不用重新识别；开头那道框变回去了要重新识别
        c.put(f"/api/batches/{bid}/joins", json={"joins": []}, headers=h(c))
        pl = recognizer.plan(conn, bid)
        assert pl["restore"] == [qb1] and [x["id"] for x in pl["redo"]] == [qa2]
        # 按勾选顺序：后面的页先勾，就是开头在后面的页
        c.put(f"/api/batches/{bid}/joins", json={"joins": [[b2, a1]]}, headers=h(c))
        g = recognizer._groups(conn, pb)[1]
        assert [b["page_id"] for b in g] == [pb, pa]
        # 框删了：这道合并自动不算了
        conn.execute("DELETE FROM boxes WHERE id=?", (a1,))
        assert joins.resolve(conn, bid) == []
    finally:
        conn.close()


def test_recognize_merged(monkeypatch):
    """合并题分段识别：每段告诉模型第几段；拼起来插图编号顺延；题型学科用开头那段的；有一段失败整题失败。"""
    from app.recog import prompt
    from app.services import importer, joins, recognizer
    conn = _lib()
    try:
        bid, pg = _batch(conn, 2, 1)
        (pa, a1, qa), (pb, b1, qb) = pg[0][0], pg[1][0]
        # 第 2 段上加一张插图
        raw_b = conn.execute("SELECT raw_hash FROM pages WHERE id=?", (pb,)).fetchone()[0]
        conn.execute("INSERT INTO boxes(id, page_id, image_hash, x, y, w, h, role, grp, created_at, updated_at)"
                     " VALUES (?,?,?,0.3,0.12,0.2,0.15,'figure',0,'x','x')", (new_ulid(), pb, raw_b))
        joins.save(conn, bid, [[a1, b1]])
        calls = []

        def fake(app_conn, image, subject_hint="", skip=None, figures=0, part=None):
            calls.append((part, figures, prompt.user_prompt("", figures, part)))
            if part == (1, 2):
                res = {"stem": "一根绳子长 5 米，", "options": [], "subject": "数学", "qtype": "应用题", "stage": "小学",
                       "has_figure": False, "unclear": False}
            else:
                res = {"stem": "剪去 2 米后还剩几米？\n[图1]", "options": ["A. [图2]"], "subject": "", "qtype": "选择题",
                       "stage": "", "has_figure": True, "unclear": False}
            return {"ok": True, "result": res, "raw": "raw", "model": "fake", "error": ""}
        monkeypatch.setattr(recognizer, "recognize_image", fake)
        aconn = open_app_db()
        try:
            assert recognizer.recognize_question(conn, aconn, importer.main_files(), qa, "", set()) == "done"
        finally:
            aconn.close()
        assert [c[0] for c in calls] == [(1, 2), (2, 2)] and "第 2 段（共 2 段）" in calls[1][2]
        q = conn.execute("SELECT * FROM questions WHERE id=?", (qa,)).fetchone()
        assert q["stem"] == "一根绳子长 5 米，\n剪去 2 米后还剩几米？\n[图1]" and q["qtype"] == "应用题" and q["subject"] == "数学"
        assert q["has_figure"] == 1
        # 第 1 段没有图，第 2 段的图从图 1 开始；如果第 1 段有图，第 2 段要顺延
        assert recognizer._shift_figs("[图1] 和 [表2]", 2) == "[图3] 和 [表4]"

        # 有一段失败：整道题失败，写明第几段
        def fail(app_conn, image, subject_hint="", skip=None, figures=0, part=None):
            if part == (2, 2):
                return {"ok": False, "error": "额度用完了", "raw": "", "model": ""}
            return fake(app_conn, image, subject_hint, skip, figures, part)
        monkeypatch.setattr(recognizer, "recognize_image", fail)
        aconn = open_app_db()
        try:
            assert recognizer.recognize_question(conn, aconn, importer.main_files(), qa, "", set()) == "failed"
        finally:
            aconn.close()
        assert conn.execute("SELECT problem FROM questions WHERE id=?", (qa,)).fetchone()[0].startswith("第 2 段：")
        del qb
    finally:
        conn.close()
