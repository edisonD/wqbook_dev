"""题目编辑里直接加图、删图；系统认为有图其实没有；插图左中右对齐。"""
import io
import json

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core import security
from app.db.app_db import open_app_db
from app.main import app

PW = "qfigstest-123"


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


def _png(color=(200, 50, 50)):
    b = io.BytesIO()
    Image.new("RGB", (200, 120), color).save(b, "PNG")
    return b.getvalue()


def _lib():
    from app import config
    from app.db.conn import connect
    return connect(config.MAIN_LIBRARY_DIR / "library.sqlite")


def test_drop_marker():
    from app.services.qfigs import drop_marker
    assert drop_marker("如图\n[图1]\n再看[图2]", ["A. [图3]"], 1, 3) == ("如图\n再看[图1]", ["A. [图2]"])
    assert drop_marker("[图]和[图]", [], 2, 2) == ("[图1]和", [])           # 没写编号的按先后对上
    assert drop_marker("[图1][图2]", [], 1, 1) == ("[图]", [])              # 缺图的标记编号去掉


def test_add_delete_claim(c):
    from app.papers import service as P
    cid = c.post("/api/children", json={"name": "改图娃", "enroll_year": 2022}, headers=h(c)).json()["id"]
    q = c.post("/api/questions/manual", data={"data": json.dumps({"child_id": cid, "stem": "如图，一共有几个？"})},
               headers=h(c)).json()
    qid = q["id"]
    # 系统认为有图（文字里有“如图”），一张图也没有：给一个空图位，打印改用截图
    pv = c.get(f"/api/questions/{qid}/preview").json()
    assert pv["claims_fig"] and pv["base"] == "image" and pv["figs_own"]
    # 删掉它：这题不用图，按文字印
    c.put(f"/api/questions/{qid}", json={"no_fig": True}, headers=h(c))
    pv = c.get(f"/api/questions/{qid}/preview").json()
    assert not pv["claims_fig"] and pv["base"] == "text"
    # 又补上两张图：不再算“不用图”
    for col in ((200, 0, 0), (0, 0, 200)):
        r = c.post(f"/api/questions/{qid}/figures", files={"file": ("a.png", _png(col), "image/png")}, headers=h(c))
        assert r.status_code == 200, r.text
    assert r.json()["n"] == 2 and r.json()["question"]["has_figure"]
    c.put(f"/api/questions/{qid}", json={"stem": "如图\n[图1]\n[图2]", "fig_scale": {"1": 1.5, "a2": "right", "a3": "up"}},
          headers=h(c))
    q = c.get(f"/api/questions/{qid}/preview").json()
    assert q["fig_scale"] == {"1": 1.5, "a2": "right"} and len(q["figures"]) == 2
    # 删图 1：标记一起去掉，图 2 变图 1，大小、对齐跟着挪
    r = c.post(f"/api/questions/{qid}/figures/1/delete",
               json={"stem": "如图\n[图1]\n[图2]", "options": [], "fig_scale": {"1": 1.5, "a2": "right"}}, headers=h(c))
    nq = r.json()["question"]
    assert nq["stem"] == "如图\n[图1]" and nq["fig_scale"] == {"a1": "right"}
    assert c.get(f"/api/questions/{qid}/figure/1.jpg").status_code == 200
    assert c.get(f"/api/questions/{qid}/figure/2.jpg").status_code == 404
    # 打印：靠右
    conn = _lib()
    try:
        row = conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone()
        assert P.fig_aligns(row) == {1: "right"}
    finally:
        conn.close()
    # 最后一张也删了：没图、没标记，这题不用图
    nq = c.post(f"/api/questions/{qid}/figures/1/delete", json={"stem": nq["stem"], "options": [], "fig_scale": {}},
                headers=h(c)).json()["question"]
    assert nq["stem"] == "如图" and not nq["has_figure"]
    assert c.get(f"/api/questions/{qid}/preview").json()["base"] == "text"
    assert c.post(f"/api/questions/{qid}/figures/1/delete", json={}, headers=h(c)).status_code == 400


def test_photo_question_takes_over(c):
    """拍照来的题：第一次在编辑里加图，先把框出的插图存到题名下，以后以这里为准。"""
    from app.papers import service as P
    from app.services import importer, qfigs, recognizer
    from tests.test_joins import _batch
    conn = _lib()
    try:
        bid, pg = _batch(conn, 1, 1)
        pid, box, qid = pg[0][0]
        boxes = recognizer.group_boxes(conn, pid, 0)
        assert P.fig_count(conn, {"id": qid}, boxes) == 0 and not qfigs.owns(conn, qid)
        r = c.post(f"/api/questions/{qid}/figures", files={"file": ("a.png", _png(), "image/png")}, headers=h(c))
        assert r.status_code == 200 and qfigs.owns(conn, qid)
        assert P.fig_count(conn, {"id": qid}, boxes) == 1
        # 之后原照片上再框插图，不影响这道题的插图
        raw = conn.execute("SELECT raw_hash FROM pages WHERE id=?", (pid,)).fetchone()[0]
        conn.execute("INSERT INTO boxes(id, page_id, image_hash, x, y, w, h, role, grp, created_at, updated_at)"
                     " VALUES ('figx', ?, ?, 0.5, 0.15, 0.2, 0.1, 'figure', 0, 'x', 'x')", (pid, raw))
        boxes = recognizer.group_boxes(conn, pid, 0)
        assert len(P.figure_pieces(conn, importer.main_files(), pid, boxes, 10.5, {}, qid)) == 1
    finally:
        conn.close()


def test_render_align():
    from pathlib import Path

    from app.papers import render as R
    it = R.Item(qid="x", no=1, qtype="", stem="看图\n[图1]", options=[], mode="text")
    it.figures.append((Path("f.jpg"), (400, 300), 30.0, 1.0, "left"))
    body = R.item_body(it, 80.0, R.norm_layout({}), 10.5)
    assert '#align(left, image("f.jpg"' in body
