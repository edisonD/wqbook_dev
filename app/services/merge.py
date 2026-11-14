"""合并导入备份（全部备份或时间段备份都行，可以多个文件按任意顺序导入）。

规则：同一条记录（同一个编号）保留"最后修改时间"更新的那份；一样新的跳过。
- 孩子：编号不同但名字一样的，当成同一个孩子
- 知识点：编号不同但同一套图谱里编码一样的，当成同一个知识点
- 题、卷子换成新的那份时，它的知识点、插图、卷子里的题也整体换成新的
- 照片、截图等文件按内容去重，已经有的不重复存
注意：彻底删除（回收站清理）过的东西，导入较早的备份会回来。
"""
import json
import shutil
import sqlite3
import tempfile
import zipfile
from pathlib import Path

from .. import config
from ..core.files import FileStore
from ..core.timeutil import now_iso
from ..db.conn import connect, migrate, tx
from ..db.library import MIGRATIONS
from . import backup


def _cols(conn, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


class _Merger:
    def __init__(self, dst, src, files: FileStore, z: zipfile.ZipFile):
        self.dst, self.src, self.files, self.z = dst, src, files, z
        self.child_map: dict = {}
        self.node_map: dict = {}
        self.stats = {"added": 0, "updated": 0, "same_or_older": 0, "conflicts": 0, "files": 0}
        self.cols = {}

    def cols_of(self, t):
        if t not in self.cols:
            have = set(_cols(self.src, t))
            self.cols[t] = [c for c in _cols(self.dst, t) if c in have]
        return self.cols[t]

    def write(self, t, row: dict, pk: str = "id") -> bool:
        cols = [c for c in self.cols_of(t) if c in row]
        ph = ",".join("?" * len(cols))
        upd = ",".join(f"{c}=excluded.{c}" for c in cols if c != pk)
        try:
            self.dst.execute(f"INSERT INTO {t}({','.join(cols)}) VALUES ({ph}) ON CONFLICT({pk}) DO UPDATE SET {upd}",
                             [row[c] for c in cols])
            return True
        except sqlite3.IntegrityError:
            self.stats["conflicts"] += 1
            return False

    def newer(self, t, row) -> str:
        """'add' 本地没有 / 'update' 备份里的更新 / '' 本地的一样新或更新。"""
        loc = self.dst.execute(f"SELECT updated_at FROM {t} WHERE id=?", (row["id"],)).fetchone()
        if loc is None:
            return "add"
        if (row["updated_at"] or "") > (loc[0] or ""):
            return "update"
        self.stats["same_or_older"] += 1
        return ""

    def rows(self, t, where: str = "", args=()):
        return [dict(r) for r in self.src.execute(f"SELECT * FROM {t} {where}", args)]

    def count(self, how):
        self.stats["added" if how == "add" else "updated"] += 1

    # ---------- 文件 ----------
    def copy_files(self, progress=None):
        rows = self.rows("files")
        names = set(self.z.namelist())
        for i, f in enumerate(rows):
            h, ext = f["hash"], f["ext"]
            p = self.files.path_for(h, ext)
            have = self.dst.execute("SELECT 1 FROM files WHERE hash=?", (h,)).fetchone()
            if have and p.exists():
                continue
            member = f"library/files/{h[:2]}/{h}.{ext}"
            if member not in names:
                continue
            data = self.z.read(member)
            got = self.files.put(self.dst, data, ext, f["width"], f["height"])
            if got != h:          # 文件内容和编号对不上：不用它
                continue
            self.stats["files"] += 1
            if progress and i % 20 == 0:
                progress(10 + int(50 * i / max(1, len(rows))), f"复制文件 {i}/{len(rows)}")

    # ---------- 各类记录 ----------
    def children(self):
        for r in self.rows("children"):
            if not self.dst.execute("SELECT 1 FROM children WHERE id=?", (r["id"],)).fetchone():
                same = self.dst.execute("SELECT id FROM children WHERE name=?", (r["name"],)).fetchone()
                if same:
                    self.child_map[r["id"]] = same["id"]
                    continue
            how = self.newer("children", r)
            if how and self.write("children", r):
                self.count(how)

    def taxonomies(self):
        for r in self.rows("taxonomies"):
            how = self.newer("taxonomies", r)
            if how and self.write("taxonomies", r):
                self.count(how)
            for n in self.rows("kp_nodes", "WHERE tax_id=?", (r["id"],)):
                if self.dst.execute("SELECT 1 FROM kp_nodes WHERE id=?", (n["id"],)).fetchone():
                    if how:
                        self.write("kp_nodes", n)
                    continue
                same = self.dst.execute("SELECT id FROM kp_nodes WHERE tax_id=? AND code=?",
                                        (n["tax_id"], n["code"])).fetchone()
                if same:
                    self.node_map[n["id"]] = same["id"]
                elif self.dst.execute("SELECT 1 FROM taxonomies WHERE id=?", (n["tax_id"],)).fetchone():
                    self.write("kp_nodes", n)

    def simple(self, t, fix=None):
        """有修改时间的表：新的覆盖旧的。"""
        done = []
        for r in self.rows(t):
            if fix:
                fix(r)
            how = self.newer(t, r)
            if how and self.write(t, r):
                self.count(how)
                done.append(r)
        return done

    def batches(self):
        def fix(r):
            r["child_id"] = self.child_map.get(r["child_id"], r["child_id"])
        self.simple("batches", fix)

    def sources(self):
        for r in self.rows("sources"):
            if not self.dst.execute("SELECT 1 FROM sources WHERE id=?", (r["id"],)).fetchone():
                self.write("sources", r)

    def questions(self):
        for r in self.rows("questions"):
            how = self.newer("questions", r)
            if not how:
                continue
            # 同一页同一组已经被另一道题占了：已脱离原照片的题换一个组号；其它的算冲突跳过
            other = self.dst.execute("SELECT id FROM questions WHERE page_id=? AND grp=? AND id<>?",
                                     (r["page_id"], r["grp"], r["id"])).fetchone()
            if other:
                if r["page_id"] != "detached":
                    self.stats["conflicts"] += 1
                    continue
                r["grp"] = self.dst.execute("SELECT COALESCE(MIN(grp), 0) - 1 FROM questions WHERE page_id=?",
                                            ("detached",)).fetchone()[0]
            if not self.write("questions", r):
                continue
            self.count(how)
            qid = r["id"]
            self.dst.execute("DELETE FROM question_kps WHERE question_id=?", (qid,))
            for k in self.rows("question_kps", "WHERE question_id=?", (qid,)):
                k["node_id"] = self.node_map.get(k["node_id"], k["node_id"])
                if self.dst.execute("SELECT 1 FROM kp_nodes WHERE id=?", (k["node_id"],)).fetchone():
                    self.dst.execute("INSERT OR IGNORE INTO question_kps(question_id, node_id, tax_id, source,"
                                     " created_at) VALUES (?,?,?,?,?)",
                                     (qid, k["node_id"], k["tax_id"], k["source"], k["created_at"]))
            self.dst.execute("DELETE FROM question_figures WHERE question_id=?", (qid,))
            for f in self.rows("question_figures", "WHERE question_id=?", (qid,)):
                self.write("question_figures", f, pk="question_id, n")
            # 上面改知识点、插图时数据库会自动更新修改时间，这里改回备份里的时间
            self.dst.execute("UPDATE questions SET updated_at=? WHERE id=?", (r["updated_at"], qid))

    def papers(self):
        for r in self.rows("papers"):
            r["child_id"] = self.child_map.get(r["child_id"], r["child_id"])
            how = self.newer("papers", r)
            if not how:
                continue
            other = self.dst.execute("SELECT 1 FROM papers WHERE code=? AND id<>?", (r["code"], r["id"])).fetchone()
            if other:          # 练习码撞了（极少见）：换一个
                from ..papers.render import make_code
                r["code"] = make_code(lambda c: self.dst.execute("SELECT 1 FROM papers WHERE code=?",
                                                                 (c,)).fetchone() is not None)
            if not self.write("papers", r):
                continue
            self.count(how)
            pid = r["id"]
            self.dst.execute("DELETE FROM paper_items WHERE paper_id=?", (pid,))
            for it in self.rows("paper_items", "WHERE paper_id=?", (pid,)):
                if self.dst.execute("SELECT 1 FROM questions WHERE id=?", (it["question_id"],)).fetchone():
                    self.write("paper_items", it, pk="paper_id, question_id")
            for v in self.rows("paper_versions", "WHERE paper_id=?", (pid,)):
                self.write("paper_versions", v, pk="paper_id, version")
            self.dst.execute("UPDATE papers SET updated_at=? WHERE id=?", (r["updated_at"], pid))


def merge(conn, app_conn, files: FileStore, zip_path: Path, progress=None) -> dict:
    m = backup.read_manifest(zip_path)
    work = Path(tempfile.mkdtemp(dir=config.TMP_DIR, prefix="merge-"))
    try:
        with zipfile.ZipFile(zip_path) as z:
            db = work / "library.sqlite"
            with z.open("library/library.sqlite") as fi, open(db, "wb") as fo:
                shutil.copyfileobj(fi, fo)
            settings = json.loads(z.read("settings.json")) if "settings.json" in z.namelist() else {}
            src = connect(db)
            try:
                migrate(src, db, MIGRATIONS)         # 旧版本的备份先升级到现在的格式
                src.row_factory = sqlite3.Row
                mg = _Merger(conn, src, files, z)
                if progress:
                    progress(5, "复制照片和截图")
                mg.copy_files(progress)
                if progress:
                    progress(65, "合并记录")
                with tx(conn):
                    mg.children()
                    mg.taxonomies()
                    mg.batches()
                    mg.sources()
                    mg.simple("pages")
                    mg.simple("boxes")
                    mg.questions()
                    mg.papers()
            finally:
                src.close()
        # 设置：备份里改得更晚的才用（旧格式没有修改时间，只补本地没有的）
        n_set = 0
        with tx(app_conn):
            for k, v, at in backup.settings_items(settings):
                if k.startswith("_auth"):
                    continue
                loc = app_conn.execute("SELECT updated_at FROM settings WHERE key=?", (k,)).fetchone()
                if loc is None or (at and at > loc["updated_at"]):
                    app_conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key)"
                                     " DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                                     (k, json.dumps(v), at or now_iso()))
                    n_set += 1
        return {**mg.stats, "settings": n_set, "backup_created_at": m.get("created_at"),
                "partial": bool(m.get("partial")), "range": m.get("range")}
    finally:
        shutil.rmtree(work, ignore_errors=True)
