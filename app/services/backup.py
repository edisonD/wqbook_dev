"""整体备份和恢复（手动）。

备份包（zip）里有：
- manifest.json  备份说明（程序版本、数据格式版本、题数……）
- settings.json  设置（不含登录密码；密钥本来就不在数据库里，也不会进备份）
- library/       资料库：library.json、library.sqlite（一致快照）、files/（照片、截图、卷子）

恢复分三步：上传并检查（解压到 data/restore/staged）→ 确认 → 程序重启时替换。
替换前，当前的资料库和设置整体挪到 data/before-restore/时间/，恢复错了可以找回；确认没问题后可在设置页删掉。
"""
import json
import shutil
import sqlite3
import zipfile
from datetime import datetime
from pathlib import Path

from .. import VERSION, config
from ..core.timeutil import now_iso
from ..db.conn import backup_to, tx
from ..db.library import FORMAT_NAME, SCHEMA_VERSION

KIND = "wqbook-backup"
OUT_DIR = config.TMP_DIR / "backups"            # 生成的备份包（只留最新一个）
RESTORE_DIR = config.DATA_DIR / "restore"        # 上传的备份解压在这里，等重启时替换
STAGED = RESTORE_DIR / "staged"
PENDING = RESTORE_DIR / "PENDING.json"
OLD_DIR = config.DATA_DIR / "before-restore"     # 恢复前的数据
STORED_EXT = {"jpg", "jpeg", "png", "webp", "heic", "pdf"}   # 已经压缩过的，不再压缩


class BackupError(ValueError):
    pass


def _settings_rows(app_conn) -> dict:
    """要备份的设置：普通设置，加上组卷版面；登录密码、调用次数等内部状态不备份。
    格式：{键: {"value": 值, "updated_at": 修改时间}}（合并导入时比较修改时间）。"""
    out = {}
    for r in app_conn.execute("SELECT key, value, updated_at FROM settings"):
        k = r["key"]
        if not k.startswith("_") or k == "_paper.layout":
            out[k] = {"value": json.loads(r["value"]), "updated_at": r["updated_at"]}
    return out


def settings_items(d: dict) -> list[tuple[str, object, str]]:
    """读备份里的设置，兼容 0.9.0 的旧格式（只有值，没有修改时间）。"""
    out = []
    for k, v in d.items():
        if isinstance(v, dict) and "value" in v and "updated_at" in v:
            out.append((k, v["value"], v["updated_at"]))
        else:
            out.append((k, v, ""))
    return out


def latest() -> dict | None:
    if not OUT_DIR.exists():
        return None
    zs = sorted(OUT_DIR.glob("*.zip"))
    if not zs:
        return None
    p = zs[-1]
    return {"name": p.name, "size": p.stat().st_size,
            "created_at": datetime.fromtimestamp(p.stat().st_mtime).replace(microsecond=0).isoformat()}


def file_path(name: str) -> Path:
    p = (OUT_DIR / name).resolve()
    if p.parent != OUT_DIR.resolve() or not p.name.endswith(".zip") or not p.exists():
        raise KeyError(name)
    return p


def delete_latest() -> None:
    if OUT_DIR.exists():
        for p in OUT_DIR.iterdir():
            p.unlink(missing_ok=True)


def _keep_ids(s, table: str, ids: set) -> None:
    s.execute(f"CREATE TEMP TABLE IF NOT EXISTS keep_{table}(id TEXT PRIMARY KEY)")
    s.executemany(f"INSERT OR IGNORE INTO keep_{table}(id) VALUES (?)", [(i,) for i in ids])


def _prune(snap: Path, date_from: str, date_to: str) -> None:
    """时间段备份：只留"最后修改时间"在这段时间里的记录，加上它们要用到的上级记录（上传、页面、照片）。
    孩子全部保留（很小）。"""
    from datetime import date, timedelta
    lo = date_from or "0000"
    hi = (date.fromisoformat(date_to) + timedelta(days=1)).isoformat() if date_to else "9999"
    s = sqlite3.connect(str(snap))
    s.row_factory = sqlite3.Row
    s.execute("PRAGMA foreign_keys=OFF")
    try:
        rng = "updated_at >= ? AND updated_at < ?"
        q = lambda sql, a=(): {r[0] for r in s.execute(sql, a)}
        papers = q(f"SELECT id FROM papers WHERE {rng}", (lo, hi))
        qs = q(f"SELECT id FROM questions WHERE {rng}", (lo, hi))
        if papers:
            qs |= q("SELECT question_id FROM paper_items WHERE paper_id IN (%s)" % ",".join("?" * len(papers)),
                    tuple(papers))
        _keep_ids(s, "questions", qs)
        _keep_ids(s, "papers", papers)
        batches = q(f"SELECT id FROM batches WHERE {rng}", (lo, hi)) | q(
            "SELECT batch_id FROM questions WHERE id IN (SELECT id FROM keep_questions)")
        pages = q("SELECT page_id FROM questions WHERE id IN (SELECT id FROM keep_questions)")
        batches |= q("SELECT batch_id FROM pages WHERE id IN (%s)" % ",".join("?" * len(pages)), tuple(pages)) \
            if pages else set()
        _keep_ids(s, "batches", batches)
        taxes = q(f"SELECT id FROM taxonomies WHERE {rng}", (lo, hi)) | q(
            "SELECT DISTINCT tax_id FROM question_kps WHERE question_id IN (SELECT id FROM keep_questions)")
        _keep_ids(s, "taxonomies", taxes)
        s.execute("DELETE FROM basket")
        for t in ("question_kps", "question_figures"):
            s.execute(f"DELETE FROM {t} WHERE question_id NOT IN (SELECT id FROM keep_questions)")
        s.execute("DELETE FROM paper_items WHERE paper_id NOT IN (SELECT id FROM keep_papers)"
                  " OR question_id NOT IN (SELECT id FROM keep_questions)")
        s.execute("DELETE FROM paper_versions WHERE paper_id NOT IN (SELECT id FROM keep_papers)")
        s.execute("DELETE FROM papers WHERE id NOT IN (SELECT id FROM keep_papers)")
        s.execute("DELETE FROM questions WHERE id NOT IN (SELECT id FROM keep_questions)")
        s.execute("DELETE FROM boxes WHERE page_id NOT IN (SELECT id FROM pages WHERE batch_id IN"
                  " (SELECT id FROM keep_batches))")
        s.execute("DELETE FROM pages WHERE batch_id NOT IN (SELECT id FROM keep_batches)")
        s.execute("DELETE FROM sources WHERE batch_id NOT IN (SELECT id FROM keep_batches)")
        s.execute("DELETE FROM batches WHERE id NOT IN (SELECT id FROM keep_batches)")
        s.execute("DELETE FROM kp_nodes WHERE tax_id NOT IN (SELECT id FROM keep_taxonomies)")
        s.execute("DELETE FROM taxonomies WHERE id NOT IN (SELECT id FROM keep_taxonomies)")
        from ..db.library import FILE_REFS
        refs = " UNION ".join(f"SELECT {c} FROM {t} WHERE {c} IS NOT NULL" for t, c in FILE_REFS)
        s.execute(f"DELETE FROM files WHERE hash NOT IN ({refs})")
        s.commit()
        s.execute("VACUUM")
    finally:
        s.close()


def create(lib_conn, app_conn, progress=None, check_cancel=None, date_from: str = "", date_to: str = "") -> dict:
    """生成备份包。给了 date_from / date_to（YYYY-MM-DD，可只给一个）就是时间段备份。
    新的生成成功后再删旧的（只留最新一个，省空间；生成失败时旧的还在）。"""
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for p in OUT_DIR.glob("*.part"):
        p.unlink(missing_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    partial = bool(date_from or date_to)
    rng = f"-part-{(date_from or 'begin').replace('-', '')}-{(date_to or 'now').replace('-', '')}" if partial else ""
    out = OUT_DIR / f"wqbook-backup-{stamp}{rng}.zip"
    part = out.with_suffix(".part")
    snap = OUT_DIR / "snapshot.sqlite"
    if progress:
        progress(1, "准备数据库快照")
    backup_to(lib_conn, snap)
    try:
        if partial:
            _prune(snap, date_from, date_to)
        s = sqlite3.connect(str(snap))
        s.row_factory = sqlite3.Row
        files = [(r["hash"], r["ext"]) for r in s.execute("SELECT hash, ext FROM files")]
        counts = {"questions": s.execute("SELECT COUNT(*) FROM questions WHERE deleted_at IS NULL").fetchone()[0],
                  "children": s.execute("SELECT COUNT(*) FROM children").fetchone()[0],
                  "papers": s.execute("SELECT COUNT(*) FROM papers WHERE deleted_at IS NULL").fetchone()[0],
                  "files": len(files)}
        schema = s.execute("PRAGMA user_version").fetchone()[0]
        s.close()
        manifest = {"kind": KIND, "app_version": VERSION, "schema_version": schema, "created_at": now_iso(),
                    "counts": counts, "partial": partial, "range": {"from": date_from, "to": date_to}}
        lib_json = json.loads((config.MAIN_LIBRARY_DIR / "library.json").read_text(encoding="utf-8"))
        manifest["library"] = {"id": lib_json.get("id"), "name": lib_json.get("name")}
        root = config.MAIN_LIBRARY_DIR
        total = 0
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            z.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1))
            z.writestr("settings.json", json.dumps(_settings_rows(app_conn), ensure_ascii=False, indent=1))
            z.writestr("library/library.json", json.dumps(lib_json, ensure_ascii=False, indent=1))
            z.write(snap, "library/library.sqlite")
            for i, (h, ext) in enumerate(files):
                if check_cancel and i % 50 == 0:
                    check_cancel()
                p = root / "files" / h[:2] / f"{h}.{ext}"
                if not p.exists():
                    continue
                z.write(p, f"library/files/{h[:2]}/{h}.{ext}",
                        compress_type=zipfile.ZIP_STORED if ext in STORED_EXT else zipfile.ZIP_DEFLATED)
                total += p.stat().st_size
                if progress and (i % 20 == 0 or i == len(files) - 1):
                    progress(5 + int(90 * (i + 1) / max(1, len(files))), f"打包文件 {i + 1}/{len(files)}")
        part.replace(out)
        for p in OUT_DIR.glob("*.zip"):
            if p != out:
                p.unlink(missing_ok=True)
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    finally:
        snap.unlink(missing_ok=True)
    return {"name": out.name, "size": out.stat().st_size, "counts": counts}


# ---------- 恢复 ----------

def _safe_names(z: zipfile.ZipFile) -> None:
    for n in z.namelist():
        p = Path(n)
        if p.is_absolute() or ".." in p.parts or n.startswith("/") or "\\" in n:
            raise BackupError("备份文件里有不安全的路径，不能恢复")
        if not (n in ("manifest.json", "settings.json") or n.startswith("library/")):
            raise BackupError(f"备份文件里有不认识的内容：{n[:60]}")


def read_manifest(zip_path: Path) -> dict:
    try:
        z = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile:
        raise BackupError("不是有效的备份文件（zip 打不开，可能没传完整）")
    with z:
        names = set(z.namelist())
        if "manifest.json" not in names:
            raise BackupError("不是错题本的备份文件（缺少 manifest.json）")
        m = json.loads(z.read("manifest.json"))
        if m.get("kind") != KIND:
            raise BackupError("这不是整体备份文件（题目包请用“导入题目包”）" if m.get("kind") == "wqbook-questions"
                              else "不是错题本的备份文件")
        for need in ("library/library.json", "library/library.sqlite"):
            if need not in names:
                raise BackupError("备份文件不完整，缺少 " + need)
        if int(m.get("schema_version", 0)) > SCHEMA_VERSION:
            raise BackupError(f"备份来自更新版本的程序（{m.get('app_version')}），请先升级程序再恢复")
        _safe_names(z)
        m["unpacked_size"] = sum(i.file_size for i in z.infolist())
    return m


def stage(zip_path: Path) -> dict:
    """检查并解压到待恢复目录。还不替换。"""
    m = read_manifest(zip_path)
    if m.get("partial"):
        raise BackupError("这是时间段备份，只含一部分数据，不能整体替换，请用“合并导入”")
    free = shutil.disk_usage(config.DATA_DIR).free
    if free < m["unpacked_size"] * 1.1 + (200 << 20):
        raise BackupError(f"硬盘空间不够：解压需要约 {m['unpacked_size'] >> 20} MB")
    cancel_restore()
    STAGED.mkdir(parents=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(STAGED)
    lib = STAGED / "library"
    lj = json.loads((lib / "library.json").read_text(encoding="utf-8"))
    if lj.get("format") != FORMAT_NAME:
        cancel_restore()
        raise BackupError("备份里的资料库格式不对")
    c = sqlite3.connect(str(lib / "library.sqlite"))
    try:
        ok = c.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        c.close()
    if ok != "ok":
        cancel_restore()
        raise BackupError("备份里的数据库已损坏，不能恢复")
    (RESTORE_DIR / "manifest.json").write_text(json.dumps(m, ensure_ascii=False), encoding="utf-8")
    return m


def staged_manifest() -> dict | None:
    p = RESTORE_DIR / "manifest.json"
    if not p.exists() or not (STAGED / "library").exists():
        return None
    m = json.loads(p.read_text(encoding="utf-8"))
    m["pending"] = PENDING.exists()
    return m


def confirm() -> None:
    if not staged_manifest():
        raise BackupError("没有待恢复的备份，请重新上传")
    PENDING.write_text(json.dumps({"at": now_iso()}), encoding="utf-8")


def cancel_restore() -> None:
    shutil.rmtree(RESTORE_DIR, ignore_errors=True)


def apply_pending(app_conn) -> str | None:
    """程序启动时调用（打开资料库之前）：有确认过的恢复就替换。返回旧数据存放的目录名。"""
    if not PENDING.exists():
        return None
    lib = STAGED / "library"
    if not (lib / "library.sqlite").exists():
        cancel_restore()
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    old = OLD_DIR / stamp
    old.mkdir(parents=True, exist_ok=True)
    # 当前设置另存一份
    cur = {r["key"]: json.loads(r["value"]) for r in app_conn.execute("SELECT key, value FROM settings")
           if not r["key"].startswith("_auth")}
    (old / "settings.json").write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
    moved = False
    try:
        if config.MAIN_LIBRARY_DIR.exists():
            shutil.move(str(config.MAIN_LIBRARY_DIR), str(old / "library"))
            moved = True
        shutil.move(str(lib), str(config.MAIN_LIBRARY_DIR))
    except BaseException:
        # 替换没完成：把原来的数据放回去，这次恢复作废
        if moved and not (config.MAIN_LIBRARY_DIR / "library.sqlite").exists():
            shutil.rmtree(config.MAIN_LIBRARY_DIR, ignore_errors=True)
            shutil.move(str(old / "library"), str(config.MAIN_LIBRARY_DIR))
        cancel_restore()
        raise
    sp = STAGED / "settings.json"
    restored = json.loads(sp.read_text(encoding="utf-8")) if sp.exists() else {}
    with tx(app_conn):
        for k, v, _ in settings_items(restored):
            if k.startswith("_auth"):
                continue
            app_conn.execute("INSERT INTO settings(key, value, updated_at) VALUES (?,?,?) ON CONFLICT(key)"
                             " DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                             (k, json.dumps(v), now_iso()))
        # 旧数据的后台任务不再继续
        app_conn.execute("UPDATE tasks SET status='canceled', finished_at=? WHERE status IN ('queued','running')",
                         (now_iso(),))
        app_conn.execute("DELETE FROM libraries WHERE is_main=1")
    cancel_restore()
    shutil.rmtree(config.CACHE_DIR / "papers", ignore_errors=True)
    return stamp


def _size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def old_copies() -> list[dict]:
    if not OLD_DIR.exists():
        return []
    return [{"name": d.name, "size": _size(d)} for d in sorted(OLD_DIR.iterdir(), reverse=True) if d.is_dir()]


def delete_old(name: str) -> None:
    d = (OLD_DIR / name).resolve()
    if d.parent != OLD_DIR.resolve() or not d.is_dir():
        raise KeyError(name)
    shutil.rmtree(d)
