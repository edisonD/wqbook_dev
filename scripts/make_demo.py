"""生成一套演示数据（模拟孩子、模拟作业、几道题），用来截图检查页面。不含任何真实数据。

用法：WQ_DATA=/某个空目录 .venv/bin/python scripts/make_demo.py
然后：WQ_DATA=同一个目录 .venv/bin/python -m app.main，浏览器打开 http://localhost:8097 ，用户名 demo，密码 demo-pass-123
"""
import io
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
assert os.environ.get("WQ_DATA"), "先设好 WQ_DATA（一个空目录），不要指向真实数据"

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.core import security  # noqa: E402
from app.core.ulid import new_ulid  # noqa: E402
from app.db.app_db import open_app_db  # noqa: E402
from app.main import app  # noqa: E402

USER, PW = "demo", "demo-pass-123"
FONT = Path(__file__).resolve().parent.parent / "app" / "vendor" / "fonts" / "NotoSerifSC-Regular.otf"


def page_image(lines: list[str]) -> bytes:
    """一张模拟作业页：白底黑字，一行一题，右边画个小插图。"""
    im = Image.new("RGB", (1200, 1600), "white")
    d = ImageDraw.Draw(im)
    f = ImageFont.truetype(str(FONT), 40)
    y = 80
    for ln in lines:
        d.text((80, y), ln, fill="black", font=f)
        y += 150
    d.rectangle((850, 260, 1100, 460), outline="black", width=4)
    d.ellipse((900, 300, 1050, 430), outline="black", width=4)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    return b.getvalue()


def add_batch(conn, files, child_id, lines, boxes):
    """一批一页；boxes：[(x, y, w, h, 角色, 题号)]（相对坐标）。boxes 为空就是“还没切题”的页。"""
    from app.services import recognizer
    bid, sid, pid = new_ulid(), new_ulid(), new_ulid()
    day = "2026-11-10"
    raw = files.put(conn, page_image(lines), "jpg", 1200, 1600)
    conn.execute("INSERT INTO batches(id, child_id, purpose, status, homework_date, page_count, note, created_at, updated_at)"
                 " VALUES (?,?, 'wrong', 'ready', ?, 1, '演示', ?, ?)", (bid, child_id, day, day, day))
    conn.execute("INSERT INTO sources(id, batch_id, file_hash, kind, created_at) VALUES (?,?,?, 'image', ?)", (sid, bid, raw, day))
    conn.execute("INSERT INTO pages(id, batch_id, source_id, raw_hash, width, height, sort, created_at, updated_at)"
                 " VALUES (?,?,?,?,1200,1600,0,?,?)", (pid, bid, sid, raw, day, day))
    for x, y, w, h, role, grp in boxes:
        conn.execute("INSERT INTO boxes(id, page_id, image_hash, x, y, w, h, role, grp, created_at, updated_at)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (new_ulid(), pid, raw, x, y, w, h, role, grp, day, day))
    if boxes:
        conn.execute("UPDATE pages SET split_status='done', split_engine='local' WHERE id=?", (pid,))
        recognizer.apply_plan(conn, files, bid)
        conn.execute("UPDATE questions SET status='done', stem='演示题：' || grp WHERE batch_id=?", (bid,))
    return bid


def main():
    conn = open_app_db()
    security.set_password(conn, PW)
    security.set_username(conn, USER)
    conn.close()
    with TestClient(app) as c:
        assert c.post("/api/auth/login", json={"username": USER, "password": PW}).status_code == 200
        h = {"x-csrf-token": c.cookies.get("wq_csrf", "")}
        kid = c.post("/api/children", json={"name": "小演", "enroll_year": 2023}, headers=h).json()["id"]
        c.post("/api/children", json={"name": "小示", "enroll_year": 2021}, headers=h)
        table = ("单位换算。\n| 3吨=______千克 | 6000千克=______吨 |\n|---|---|\n| 1千克=______克 | 8千米=______米 |\n"
                 "| 1吨-200千克=______千克 | 2300千克-300千克=______吨 |\n| 70分+50分=______时 | 4时15分+70分=____时____分 |")
        for stem in [table, "看表回答。\n| 物品 | 单价 | 数量 |\n|---|:-:|--:|\n| 铅笔 | $2$元 | ____ |\n| 本子 | 5元 | 3 |",
                     "解方程。\n$$\\begin{aligned} 3x+5 &= 20 \\\\ x &= 5 \\end{aligned}$$",
                     "计算 $\\frac{3}{4}+\\frac{1}{4}$ 的值。"]:
            c.post("/api/questions/manual", data={"data": json.dumps({"child_id": kid, "subject": "数学", "stem": stem})}, headers=h)
        from app import config
        from app.db.conn import connect
        from app.services import importer
        lib = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
        files = importer.main_files()
        # 切过题的一页：三道题，第二道带一张插图（插图框叠放次序很高，用来检查弹窗会不会被盖住）
        add_batch(lib, files, kid, ["1. 3+5=（　）", "2. 如图，圆在方框里面吗？", "3. 7-2=（　）"],
                  [(0.05, 0.03, 0.6, 0.08, "question", 0), (0.05, 0.12, 0.9, 0.18, "question", 1),
                   (0.69, 0.15, 0.24, 0.14, "figure", 1), (0.05, 0.32, 0.6, 0.08, "question", 2)])
        # 还没切题的一页（上传时选了“先不切题”）
        add_batch(lib, files, kid, ["1. 9-4=（　）", "2. 6+3=（　）"], [])
        lib.close()
    print("演示数据好了：用户名", USER, "密码", PW)


if __name__ == "__main__":
    main()
