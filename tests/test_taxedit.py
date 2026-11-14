"""图谱编辑：新建、改名改说明、停用/恢复、移动；覆盖导入停用不删、没编码按路径对；旧版本恢复。"""
import pytest
from fastapi.testclient import TestClient

from app.core import security
from app.db.app_db import open_app_db
from app.main import app
from app.services import taxonomy as T

PW = "taxedit-test-1"

TSV = ("学科\t学段\t年级\t一级\t一级编码\t二级\t二级编码\t三级\t三级编码\t说明\n"
       "数学\t小学\t\t数与代数\tA\t运算律\tA1\t乘法分配律\tA11\t\n"
       "数学\t小学\t\t数与代数\tA\t运算律\tA1\t加法结合律\tA12\t\n"
       "数学\t小学\t\t图形\tB\t三角形\tB1\t\t\t\n")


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


def _import(c, text, name, replace_id=None):
    pv = c.post("/api/taxonomies/preview" + (f"?replace_id={replace_id}" if replace_id else ""),
                files={"file": ("t.tsv", text.encode(), "text/plain")}, headers=h(c)).json()
    r = c.post("/api/taxonomies/import", json={"token": pv["token"], "name": name, "subject": "", "stage": "",
                                               "kind": "knowledge", "replace_id": replace_id}, headers=h(c)).json()
    return r["id"], pv


def _node(conn, tid, name):
    return conn.execute("SELECT * FROM kp_nodes WHERE tax_id=? AND name=?", (tid, name)).fetchone()


def test_edit_flow(c):
    from app.recog import tagger
    from app.services import taxedit as E
    tid, _ = _import(c, TSV, "编辑测试")
    c.put(f"/api/taxonomies/{tid}", json={"enabled": False}, headers=h(c))      # 不影响别的测试的自动挂
    conn = _lib()
    try:
        yl, fp = _node(conn, tid, "运算律"), _node(conn, tid, "乘法分配律")
        # 新建下级：给最下一级“乘法分配律”加下级，它就成了上级
        r = c.post(f"/api/taxonomies/{tid}/nodes", json={"parent_id": fp["id"], "name": "  分配律逆用 ", "note": "a×b+a×c"},
                   headers=h(c))
        assert r.status_code == 200, r.text
        new = r.json()
        assert new["name"] == "分配律逆用" and new["path"] == "数与代数 / 运算律 / 乘法分配律 / 分配律逆用" and new["app"]
        assert not _node(conn, tid, "乘法分配律")["is_leaf"] and _node(conn, tid, "分配律逆用")["is_leaf"]
        # 同一上级下不能重名、名称不能空
        assert c.post(f"/api/taxonomies/{tid}/nodes", json={"parent_id": fp["id"], "name": "分配律逆用"}, headers=h(c)).status_code == 400
        assert c.post(f"/api/taxonomies/{tid}/nodes", json={"parent_id": fp["id"], "name": " "}, headers=h(c)).status_code == 400
        # 改名：下级的路径跟着变，id 不变
        c.put(f"/api/kp/nodes/{yl['id']}", json={"name": "运算定律"}, headers=h(c))
        assert _node(conn, tid, "分配律逆用")["path"] == "数与代数 / 运算定律 / 乘法分配律 / 分配律逆用"
        # 停用：有启用中的下级不行；停下级后可以；下级都停了上级变回最下一级
        assert c.post(f"/api/kp/nodes/{fp['id']}/disable", headers=h(c)).status_code == 400
        assert c.post(f"/api/kp/nodes/{new['id']}/disable", headers=h(c)).json()["disabled"]
        assert _node(conn, tid, "乘法分配律")["is_leaf"]
        # 停用的：不搜、不进候选、不导出，树里默认不给
        assert not [x for x in T.search(conn, "分配律逆用") if x["id"] == new["id"]]
        ids = [r["id"] for r in tagger.candidates(conn, {"id": tid, "kind": "knowledge"}, None, "")]
        assert new["id"] not in ids and fp["id"] in ids
        assert "分配律逆用" not in c.get(f"/api/taxonomies/{tid}/export").text
        assert "分配律逆用" not in str(c.get(f"/api/taxonomies/{tid}/tree").json())
        assert "分配律逆用" in str(c.get(f"/api/taxonomies/{tid}/tree?all=1").json())
        # 恢复：上级停用着不行
        c.post(f"/api/kp/nodes/{new['id']}/enable", headers=h(c))
        # 移动：“运算定律”整枝移到“图形”下面，从第 2 级变第 2 级的另一支；不能移到自己下级里
        tx = _node(conn, tid, "图形")
        assert c.post(f"/api/kp/nodes/{yl['id']}/move", json={"parent_id": new["id"]}, headers=h(c)).status_code == 400
        assert c.post(f"/api/kp/nodes/{yl['id']}/move", json={"parent_id": tx["id"]}, headers=h(c)).status_code == 200
        n = _node(conn, tid, "分配律逆用")
        assert n["path"] == "图形 / 运算定律 / 乘法分配律 / 分配律逆用" and n["depth"] == 4
        tree = c.get(f"/api/taxonomies/{tid}/tree").json()["tree"]
        g = next(x for x in tree if x["name"] == "图形")
        assert [x["name"] for x in g["children"]] == ["三角形", "运算定律"]       # 排在新上级最后
        # 移到最顶层
        c.post(f"/api/kp/nodes/{yl['id']}/move", json={"parent_id": None}, headers=h(c))
        assert _node(conn, tid, "运算定律")["depth"] == 1 and _node(conn, tid, "数与代数")["is_leaf"]
        # 每天第一次编辑前留了一份旧版本
        vs = c.get(f"/api/taxonomies/{tid}/versions").json()["items"]
        assert len(vs) == 1 and vs[0]["reason"].startswith("编辑前")
        # 恢复到那一版：名字、位置都回去；之后新建的点停用
        c.post(f"/api/taxonomies/{tid}/versions/{vs[0]['id']}/restore", headers=h(c))
        assert _node(conn, tid, "运算律")["path"] == "数与代数 / 运算律"
        assert _node(conn, tid, "分配律逆用")["disabled_at"]
        vs = c.get(f"/api/taxonomies/{tid}/versions").json()["items"]
        assert [v["reason"] for v in vs][:1] == ["恢复前"]
        del E
    finally:
        conn.close()
        c.post(f"/api/taxonomies/{tid}/delete", json={"password": PW}, headers=h(c))


def test_replace_import_keeps(c):
    """覆盖导入：新文件里没有的停用、不删，题上挂的照旧；没写编码的按路径对（插了一行也不错位）。"""
    nocode = ("学科\t学段\t年级\t一级\t一级编码\t二级\t二级编码\t说明\n"
              "数学\t小学\t\t数与代数\t\t运算律\t\t\n"
              "数学\t小学\t\t图形\t\t三角形\t\t\n")
    tid, _ = _import(c, nocode, "覆盖测试")
    c.put(f"/api/taxonomies/{tid}", json={"enabled": False}, headers=h(c))
    conn = _lib()
    try:
        tri = _node(conn, tid, "三角形")["id"]
        import json
        qid = c.post("/api/questions/manual", data={"data": json.dumps({"stem": "三角形内角和是多少度？"})}, headers=h(c)).json()["id"]
        T.set_question_kps(conn, qid, [tri])
        app_n = c.post(f"/api/taxonomies/{tid}/nodes", json={"parent_id": _node(conn, tid, "图形")["id"], "name": "圆"},
                       headers=h(c)).json()
        # 新文件：前面插了一行，去掉了“三角形”
        new = ("学科\t学段\t年级\t一级\t一级编码\t二级\t二级编码\t说明\n"
               "数学\t小学\t\t统计\t\t条形图\t\t\n"
               "数学\t小学\t\t数与代数\t\t运算律\t\t改了说明\n"
               "数学\t小学\t\t图形\t\t长方形\t\t\n")
        tid2, pv = _import(c, new, "覆盖测试", replace_id=tid)
        assert tid2 == tid and pv["replace"]["disabled"] == 1 and pv["replace"]["disabled_used"] == 1
        assert _node(conn, tid, "运算律")["note"] == "改了说明"                # 按路径对上了
        assert _node(conn, tid, "三角形")["disabled_at"]                        # 停用，不删
        assert [k["id"] for k in T.question_kps(conn, qid)] == [tri]           # 题上挂的还在
        assert not _node(conn, tid, "圆")["disabled_at"] and app_n["id"] == _node(conn, tid, "圆")["id"]   # 程序里新建的不动
        assert c.get(f"/api/taxonomies/{tid}/versions").json()["items"][0]["reason"] == "覆盖导入前"
    finally:
        conn.close()
        c.post(f"/api/taxonomies/{tid}/delete", json={"password": PW}, headers=h(c))
