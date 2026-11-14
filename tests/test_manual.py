"""直接新建题目、搜备注、只改这张卷子。"""
import io
import json
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core import security
from app.db.app_db import open_app_db
from app.main import app

PW = "manualtest-12"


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


def _png(color=(200, 50, 50), size=(300, 200)):
    b = io.BytesIO()
    Image.new("RGB", size, color).save(b, "PNG")
    return b.getvalue()


def _lib():
    from app import config
    from app.db.conn import connect
    return connect(config.MAIN_LIBRARY_DIR / "library.sqlite")


def test_manual_question(c):
    cid = c.post("/api/children", json={"name": "录入娃", "enroll_year": 2022}, headers=h(c)).json()["id"]
    data = {"child_id": cid, "purpose": "practice", "date": "2026-10-20", "subject": "数学", "qtype": "选择题",
            "stem": "如图，求 $x$ 的值。\n[图1]", "options": ["A. 1", "B. [图2]"]}
    r = c.post("/api/questions/manual", data={"data": json.dumps(data)},
               files=[("figures", ("a.png", _png(), "image/png")), ("figures", ("b.png", _png((0, 0, 200)), "image/png")),
                      ("crop", ("c.png", _png((90, 90, 90), (600, 400)), "image/png"))], headers=h(c))
    assert r.status_code == 200, r.text
    q = r.json()
    assert q["status"] == "done" and q["edited"] and q["detached"] and q["image_hash"] and q["options"] == ["A. 1", "B. [图2]"]
    # 题库里能看到：习题、年级按日期算出来；同一天同一种的共用一条看不见的上传记录
    items = c.get(f"/api/bank?child_id={cid}&purpose=practice").json()["items"]
    assert [x["id"] for x in items] == [q["id"]] and items[0]["grade_label"]
    pv = c.get(f"/api/questions/{q['id']}/preview").json()
    assert len(pv["figures"]) == 2 and pv["shown_as"] == "text"
    assert c.get(f"/api/questions/{q['id']}/figure/2.jpg").status_code == 200
    r2 = c.post("/api/questions/manual", data={"data": json.dumps({**data, "stem": "第二道"})}, headers=h(c)).json()
    conn = _lib()
    try:
        b1 = conn.execute("SELECT batch_id FROM questions WHERE id=?", (q["id"],)).fetchone()[0]
        b2 = conn.execute("SELECT batch_id FROM questions WHERE id=?", (r2["id"],)).fetchone()[0]
        assert b1 == b2
        assert conn.execute("SELECT deleted_at IS NOT NULL FROM batches WHERE id=?", (b1,)).fetchone()[0]
    finally:
        conn.close()
    assert not any(b["id"] == b1 for b in c.get("/api/batches?state=all&limit=100").json()["items"])   # 上传记录里看不到
    # 没题干也没截图：不行
    bad = c.post("/api/questions/manual", data={"data": json.dumps({**data, "stem": ""})}, headers=h(c))
    assert bad.status_code == 400
    # 搜备注
    conn = _lib()
    try:
        assert conn.execute("SELECT note FROM batches WHERE id=?", (b1,)).fetchone()[0] == ""     # 看不见的记录不写备注
        conn.execute("UPDATE batches SET note='期中试卷' WHERE id=?", (b1,))
    finally:
        conn.close()
    assert c.get(f"/api/bank?child_id={cid}&q=期中").json()["total"] == 0      # 程序建的记录，备注不算
    conn = _lib()
    try:
        conn.execute("UPDATE batches SET origin='web' WHERE id=?", (b1,))
    finally:
        conn.close()
    r = c.get(f"/api/bank?child_id={cid}&q=期中").json()
    assert r["total"] == 2 and r["items"][0]["note"] == "期中试卷"


def test_paper_override(c):
    from app.papers import service as P
    cid = c.post("/api/children", json={"name": "改卷娃", "enroll_year": 2022}, headers=h(c)).json()["id"]
    q = c.post("/api/questions/manual", data={"data": json.dumps({"child_id": cid, "stem": "原来的题干（提示：用乘法）",
                                                                     "options": ["A. 1"]})}, headers=h(c)).json()
    c.post("/api/basket/add", json={"child_id": cid, "question_ids": [q["id"]]}, headers=h(c))
    pid = c.post("/api/papers", json={"child_id": cid, "title": "改卷测试"}, headers=h(c)).json()["id"]
    d = c.put(f"/api/papers/{pid}/items/{q['id']}/override", json={"stem": "原来的题干", "options": []}, headers=h(c)).json()
    assert d["items"][0]["override"] == {"stem": "原来的题干", "options": []}
    conn = _lib()
    try:
        items = P.build_items(conn, __import__("app.services.importer", fromlist=["x"]).main_files(), pid,
                              P.R.norm_layout({}), Path(tempfile.mkdtemp()))
        assert items[0].stem == "原来的题干" and items[0].options == [] and items[0].mode == "text"
        assert conn.execute("SELECT stem FROM questions WHERE id=?", (q["id"],)).fetchone()[0] == "原来的题干（提示：用乘法）"
    finally:
        conn.close()
    d = c.put(f"/api/papers/{pid}/items/{q['id']}/override", json={"stem": None}, headers=h(c)).json()
    assert d["items"][0]["override"] is None
    assert c.put(f"/api/papers/{pid}/items/nope/override", json={"stem": "x"}, headers=h(c)).status_code == 400
