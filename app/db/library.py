"""资料库：一个自包含的文件夹。

    <资料库>/
      library.json     说明：库 ID、名称、格式版本、创建时间
      library.sqlite   全部记录
      files/           图片等文件，按内容 hash 命名

格式版本 = library.sqlite 的 user_version，library.json 里同步一份，方便不打开数据库就能看。
"""
import json
import sqlite3
from pathlib import Path

from ..core.files import FileStore, atomic_write
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from .conn import SchemaTooNew, connect, get_version, migrate

FORMAT_NAME = "wqbook-library"

NOW_SQL = "strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')"


def _touch_triggers(conn: sqlite3.Connection) -> None:
    for t in ("children", "batches", "pages", "boxes", "questions", "taxonomies", "papers"):
        conn.execute(f"CREATE TRIGGER touch_{t} AFTER UPDATE ON {t} WHEN NEW.updated_at IS OLD.updated_at"
                     f" BEGIN UPDATE {t} SET updated_at={NOW_SQL} WHERE id=NEW.id; END")
    for t, parent, col in (("question_kps", "questions", "question_id"), ("question_figures", "questions", "question_id"),
                           ("paper_items", "papers", "paper_id"), ("kp_nodes", "taxonomies", "tax_id")):
        for ev, ref in (("INSERT", "NEW"), ("DELETE", "OLD")):
            conn.execute(f"CREATE TRIGGER touch_{t}_{ev.lower()} AFTER {ev} ON {t}"
                         f" BEGIN UPDATE {parent} SET updated_at={NOW_SQL} WHERE id={ref}.{col}; END")


def _v10(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE questions ADD COLUMN owner TEXT")
    conn.execute("ALTER TABLE questions ADD COLUMN owner_grade INTEGER")
    conn.execute("ALTER TABLE questions ADD COLUMN owner_term TEXT NOT NULL DEFAULT ''")
    conn.execute("CREATE TRIGGER paper_stale AFTER UPDATE OF stem, options, image_hash ON questions"
                 " WHEN NEW.stem IS NOT OLD.stem OR NEW.options IS NOT OLD.options OR NEW.image_hash IS NOT OLD.image_hash"
                 " BEGIN UPDATE papers SET extra=json_set(extra, '$.dirty', 1) WHERE version > 0 AND id IN"
                 " (SELECT paper_id FROM paper_items WHERE question_id=NEW.id); END")


def _v11(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE basket ADD COLUMN sort INTEGER NOT NULL DEFAULT 0")
    # 已有的题按加入的先后排好
    rows = conn.execute("SELECT child_id, question_id FROM basket ORDER BY child_id, added_at").fetchall()
    last, i = None, 0
    for r in rows:
        i = i + 1 if r[0] == last else 0
        last = r[0]
        conn.execute("UPDATE basket SET sort=? WHERE child_id=? AND question_id=?", (i, r[0], r[1]))


def _v12(conn: sqlite3.Connection) -> None:
    conn.execute("ALTER TABLE questions ADD COLUMN purpose TEXT")                          # 空：跟上传记录走
    conn.execute("ALTER TABLE questions ADD COLUMN fig_scale TEXT NOT NULL DEFAULT '{}'")  # {"1": 1.2}：第 1 张图放大到 120%
    # 插图大小改了，卷子也要重新生成
    conn.execute("DROP TRIGGER IF EXISTS paper_stale")
    conn.execute("CREATE TRIGGER paper_stale AFTER UPDATE OF stem, options, image_hash, fig_scale ON questions"
                 " WHEN NEW.stem IS NOT OLD.stem OR NEW.options IS NOT OLD.options OR NEW.image_hash IS NOT OLD.image_hash"
                 " OR NEW.fig_scale IS NOT OLD.fig_scale"
                 " BEGIN UPDATE papers SET extra=json_set(extra, '$.dirty', 1) WHERE version > 0 AND id IN"
                 " (SELECT paper_id FROM paper_items WHERE question_id=NEW.id); END")



def _v13(conn: sqlite3.Connection) -> None:
    # 知识点停用（不删）：题上挂着的照旧显示，自动挂、搜索、点选都不再出现
    conn.execute("ALTER TABLE kp_nodes ADD COLUMN disabled_at TEXT")
    # 图谱旧版本：覆盖导入前、每天第一次编辑前自动存一份（只存节点；节点不删，题上挂的知识点不会断）
    conn.execute("""CREATE TABLE kp_versions (
        id TEXT PRIMARY KEY,
        tax_id TEXT NOT NULL,
        reason TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        data TEXT NOT NULL                          -- JSON：[{id, parent_id, code, name, note, depth, is_leaf, grade, term, sort, disabled_at}]
    )""")
    conn.execute("CREATE INDEX idx_kpv_tax ON kp_versions(tax_id, created_at)")


MIGRATIONS = [
    # v1：基础表
    """
    CREATE TABLE meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    );
    CREATE TABLE children (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        enroll_year INTEGER,          -- 上小学一年级那年
        note TEXT NOT NULL DEFAULT '',
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE files (
        hash TEXT PRIMARY KEY,        -- sha256
        ext TEXT NOT NULL,
        mime TEXT NOT NULL,
        size INTEGER NOT NULL,
        width INTEGER,
        height INTEGER,
        created_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}'
    )
    """,
    # v2：导入（批次、来源文件、页面）
    """
    CREATE TABLE batches (
        id TEXT PRIMARY KEY,
        child_id TEXT REFERENCES children(id),
        purpose TEXT NOT NULL DEFAULT 'wrong',      -- wrong 错题 / practice 习题
        origin TEXT NOT NULL DEFAULT 'web',         -- web / agent / folder
        homework_date TEXT,                         -- YYYY-MM-DD，空表示用照片时间
        grade INTEGER,                              -- 按孩子入学年份和作业日期推算，可改
        term TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'uploading',   -- uploading/queued/processing/confirm/ready/partial/failed
        page_count INTEGER NOT NULL DEFAULT 0,
        task_id TEXT,
        error TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_batches_child ON batches(child_id, created_at);
    CREATE TABLE sources (
        id TEXT PRIMARY KEY,
        batch_id TEXT NOT NULL REFERENCES batches(id),
        file_hash TEXT NOT NULL REFERENCES files(hash),
        original_name TEXT NOT NULL DEFAULT '',
        kind TEXT NOT NULL,                         -- image / pdf
        size INTEGER NOT NULL DEFAULT 0,
        page_count INTEGER NOT NULL DEFAULT 0,
        taken_at TEXT,                              -- 照片拍摄时间（EXIF）
        src_path TEXT,                              -- 扫描文件夹时的路径（网页上传为空）
        src_size INTEGER,
        src_mtime REAL,
        status TEXT NOT NULL DEFAULT 'pending',     -- pending / done / failed
        error TEXT,
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_sources_batch ON sources(batch_id, sort);
    CREATE INDEX idx_sources_hash ON sources(file_hash);
    CREATE TABLE pages (
        id TEXT PRIMARY KEY,
        batch_id TEXT NOT NULL REFERENCES batches(id),
        source_id TEXT NOT NULL REFERENCES sources(id),
        page_no INTEGER NOT NULL DEFAULT 1,         -- 在来源文件里的页码
        raw_hash TEXT NOT NULL REFERENCES files(hash),   -- 转正后的原图
        fixed_hash TEXT REFERENCES files(hash),          -- 矫正图（失败时为空）
        fix_method TEXT NOT NULL DEFAULT 'none',   -- perspective 拉正 / flat 平整只增强 / none 未处理 / failed 失败
        use_fixed INTEGER NOT NULL DEFAULT 1,       -- 后续用矫正图还是原图
        width INTEGER, height INTEGER,              -- 当前使用的图的尺寸
        split_engine TEXT,
        split_status TEXT NOT NULL DEFAULT 'none',
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_pages_batch ON pages(batch_id, sort);
    """,
    # v3：切题（框）
    """
    ALTER TABLE pages ADD COLUMN geom TEXT NOT NULL DEFAULT '{}';
    ALTER TABLE pages ADD COLUMN split_error TEXT;
    ALTER TABLE pages ADD COLUMN split_hash TEXT;
    CREATE TABLE boxes (
        id TEXT PRIMARY KEY,
        page_id TEXT NOT NULL REFERENCES pages(id),
        image_hash TEXT NOT NULL,                   -- 框是在哪张图上画的
        x REAL NOT NULL, y REAL NOT NULL,           -- 左上角，相对坐标 0~1
        w REAL NOT NULL, h REAL NOT NULL,
        role TEXT NOT NULL DEFAULT 'question',      -- question 题目 / figure 插图 / answer 手写区域
        grp INTEGER NOT NULL DEFAULT 0,             -- 本页第几道题；同一道题的多个框 grp 相同
        label TEXT NOT NULL DEFAULT '',             -- 题号（切题接口给的）
        origin TEXT NOT NULL DEFAULT 'auto',        -- auto 自动 / manual 手动
        selected INTEGER NOT NULL DEFAULT 1,
        question_id TEXT,                           -- 识别后关联到题目（第 3 步）
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_boxes_page ON boxes(page_id, grp, sort);
    """,
    # v4：识别（题目）
    """
    ALTER TABLE batches ADD COLUMN subject TEXT NOT NULL DEFAULT '';   -- 空表示每题自动判断
    CREATE TABLE questions (
        id TEXT PRIMARY KEY,
        batch_id TEXT NOT NULL REFERENCES batches(id),
        page_id TEXT NOT NULL REFERENCES pages(id),
        grp INTEGER NOT NULL,                       -- 对应页面上第几组框
        box_sig TEXT NOT NULL DEFAULT '',           -- 裁图时框的指纹；框改了就和这里对不上
        image_hash TEXT REFERENCES files(hash),     -- 裁下来的题目图
        status TEXT NOT NULL DEFAULT 'pending',     -- pending 等识别 / done 完成 / failed 失败
        subject TEXT NOT NULL DEFAULT '',
        qtype TEXT NOT NULL DEFAULT '',
        stem TEXT NOT NULL DEFAULT '',              -- 题干，公式用 LaTeX（$...$）
        options TEXT NOT NULL DEFAULT '[]',         -- 选项列表（JSON）
        has_figure INTEGER NOT NULL DEFAULT 0,
        review INTEGER NOT NULL DEFAULT 0,          -- 1：识别有问题，需要看一下
        problem TEXT NOT NULL DEFAULT '',           -- 出错原因或需要注意的地方
        edited INTEGER NOT NULL DEFAULT 0,          -- 1：人改过文字，自动重新识别时不覆盖
        model TEXT NOT NULL DEFAULT '',             -- 用哪个模型识别的
        raw TEXT NOT NULL DEFAULT '',               -- 模型原始回复（排查用）
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}',
        UNIQUE (page_id, grp)
    );
    CREATE INDEX idx_questions_batch ON questions(batch_id, sort);
    CREATE INDEX idx_questions_status ON questions(status);
    """,
    # v5：知识点图谱
    """
    CREATE TABLE taxonomies (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        subject TEXT NOT NULL DEFAULT '',          -- 数学、语文……
        stage TEXT NOT NULL DEFAULT '',            -- 小学/初中/高中，空表示不限
        kind TEXT NOT NULL DEFAULT 'knowledge',    -- textbook 课本目录 / knowledge 知识点
        source TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        enabled INTEGER NOT NULL DEFAULT 1,        -- 1：自动挂知识点时使用
        sort INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE TABLE kp_nodes (
        id TEXT PRIMARY KEY,
        tax_id TEXT NOT NULL REFERENCES taxonomies(id),
        parent_id TEXT,
        code TEXT NOT NULL,                        -- 图谱里的编码；没有时自动生成
        name TEXT NOT NULL,
        path TEXT NOT NULL DEFAULT '',             -- 从顶层到自己的名称，用 / 连接
        depth INTEGER NOT NULL DEFAULT 1,
        is_leaf INTEGER NOT NULL DEFAULT 0,
        grade INTEGER,                             -- 课本目录才有：1~12
        term TEXT NOT NULL DEFAULT '',             -- 上/下
        note TEXT NOT NULL DEFAULT '',
        sort INTEGER NOT NULL DEFAULT 0,
        UNIQUE (tax_id, code)
    );
    CREATE INDEX idx_kp_tax ON kp_nodes(tax_id, sort);
    CREATE TABLE question_kps (
        question_id TEXT NOT NULL REFERENCES questions(id),
        node_id TEXT NOT NULL REFERENCES kp_nodes(id),
        tax_id TEXT NOT NULL,
        source TEXT NOT NULL DEFAULT 'auto',       -- auto 自动 / manual 手动
        created_at TEXT NOT NULL,
        PRIMARY KEY (question_id, node_id)
    );
    CREATE INDEX idx_qkp_node ON question_kps(node_id);
    ALTER TABLE questions ADD COLUMN kp_status TEXT NOT NULL DEFAULT '';   -- ''/done/failed/none
    ALTER TABLE questions ADD COLUMN kp_edited INTEGER NOT NULL DEFAULT 0;
    """,
    # v6：题库（删除可找回、已掌握、练习篮）
    """
    ALTER TABLE questions ADD COLUMN deleted_at TEXT;      -- 不为空：已删除（在回收站里，可找回）
    ALTER TABLE questions ADD COLUMN mastered_at TEXT;     -- 不为空：已掌握，题库默认不显示、组卷跳过
    ALTER TABLE batches ADD COLUMN deleted_at TEXT;
    CREATE INDEX idx_questions_deleted ON questions(deleted_at);
    CREATE TABLE basket (
        child_id TEXT NOT NULL DEFAULT '',
        question_id TEXT NOT NULL REFERENCES questions(id),
        added_at TEXT NOT NULL,
        PRIMARY KEY (child_id, question_id)
    );
    """,
    # v7：练习卷（组卷、PDF）
    """
    CREATE TABLE papers (
        id TEXT PRIMARY KEY,
        child_id TEXT NOT NULL DEFAULT '',
        code TEXT NOT NULL UNIQUE,                 -- 练习码，6 位，印在二维码里
        title TEXT NOT NULL,
        subject TEXT NOT NULL DEFAULT '',
        grade INTEGER,
        term TEXT NOT NULL DEFAULT '',
        layout TEXT NOT NULL DEFAULT '{}',         -- 版面选项
        version INTEGER NOT NULL DEFAULT 0,        -- 生成一次加 1
        status TEXT NOT NULL DEFAULT 'draft',      -- draft 未生成 / rendering 生成中 / ready / failed
        error TEXT NOT NULL DEFAULT '',
        task_id TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        deleted_at TEXT,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_papers_child ON papers(child_id, created_at);
    CREATE TABLE paper_items (
        paper_id TEXT NOT NULL REFERENCES papers(id),
        question_id TEXT NOT NULL REFERENCES questions(id),
        sort INTEGER NOT NULL DEFAULT 0,
        mode TEXT NOT NULL DEFAULT '',             -- 空：跟版面选项 / text 文字重排 / image 原题截图
        PRIMARY KEY (paper_id, question_id)
    );
    CREATE TABLE paper_versions (
        paper_id TEXT NOT NULL REFERENCES papers(id),
        version INTEGER NOT NULL,
        pdf_hash TEXT REFERENCES files(hash),
        pages INTEGER NOT NULL DEFAULT 0,
        positions TEXT NOT NULL DEFAULT '[]',      -- 每道题印在第几页、什么位置（毫米），以后拍照交回时对照
        layout TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        PRIMARY KEY (paper_id, version)
    );
    """,
    # v8：题独立于上传记录。上传记录彻底删除后只留一条"空壳"（题还要用它的孩子、日期、年级），
    # 题挂到一个"已脱离原照片"的占位页上，插图另存一份在题名下
    """
    ALTER TABLE batches ADD COLUMN purged_at TEXT;        -- 不为空：照片已彻底删除，只留记录给题用，界面上不显示
    CREATE TABLE question_figures (
        question_id TEXT NOT NULL REFERENCES questions(id),
        n INTEGER NOT NULL,                        -- 第几张图（对应题干里的 [图n]）
        hash TEXT NOT NULL REFERENCES files(hash),
        est_mm REAL NOT NULL DEFAULT 0,            -- 按五号字估算的打印宽度（毫米）
        PRIMARY KEY (question_id, n)
    );
    """,
    # v9：按"最后修改时间"做时间段备份。任何改动都自动更新修改时间（不用每处代码都记得改）；
    # 挂知识点、换插图、卷子换题也算上级记录（题、卷子、图谱）改过
    lambda conn: _touch_triggers(conn),
    # v10：题目单独的孩子归属（空：跟上传记录走；''：未指定；孩子编号：归这个孩子），和对应的年级；
    # 卷子里的题改过文字或截图后，卷子标记"要重新生成"
    lambda conn: _v10(conn),
    # v11：练习篮里的题可以拖动排顺序（组卷按这个顺序）
    lambda conn: _v11(conn),
    # v12：题目单独标错题/习题（空：跟上传记录走）；每张插图打印时的放大缩小
    lambda conn: _v12(conn),
    # v13：知识点可以停用；图谱自动留旧版本
    lambda conn: _v13(conn),
]

SCHEMA_VERSION = len(MIGRATIONS)

# 所有引用 files.hash 的字段。回收无用文件时据此判断，新增引用要加到这里
FILE_REFS = [
    ("sources", "file_hash"),
    ("pages", "raw_hash"),
    ("pages", "fixed_hash"),
    ("questions", "image_hash"),
    ("paper_versions", "pdf_hash"),
    ("question_figures", "hash"),
]


def is_file_referenced(conn: sqlite3.Connection, h: str) -> bool:
    for table, col in FILE_REFS:
        if conn.execute(f"SELECT 1 FROM {table} WHERE {col}=? LIMIT 1", (h,)).fetchone():
            return True
    return False


class Library:
    def __init__(self, root: Path, conn: sqlite3.Connection, manifest: dict):
        self.root = root
        self.conn = conn
        self.manifest = manifest
        self.files = FileStore(root / "files")

    @property
    def id(self) -> str:
        return self.manifest["id"]

    @property
    def name(self) -> str:
        return self.manifest.get("name", "")


def _read_manifest(root: Path) -> dict | None:
    p = root / "library.json"
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def _write_manifest(root: Path, manifest: dict) -> None:
    atomic_write(root / "library.json",
                 json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))


def open_library(root: Path, create_name: str | None = None) -> Library:
    """打开（必要时升级）一个可写资料库。create_name 不为空且目录里没有库时新建。"""
    root.mkdir(parents=True, exist_ok=True)
    manifest = _read_manifest(root)
    db_path = root / "library.sqlite"

    if manifest is None:
        if db_path.exists():
            raise RuntimeError(f"{root} 里有数据库但缺少 library.json，请检查是否放错了文件")
        if create_name is None:
            raise FileNotFoundError(f"{root} 不是资料库")
        manifest = {
            "format": FORMAT_NAME,
            "id": new_ulid(),
            "name": create_name,
            "schema_version": 0,
            "created_at": now_iso(),
        }

    if manifest.get("format") != FORMAT_NAME:
        raise RuntimeError(f"{root}/library.json 不是本程序的资料库格式")
    if int(manifest.get("schema_version", 0)) > SCHEMA_VERSION:
        raise SchemaTooNew(f"资料库「{manifest.get('name')}」格式版本较新，请先升级程序")

    conn = connect(db_path)
    migrate(conn, db_path, MIGRATIONS)
    version = get_version(conn)

    # meta 表里也存一份库 ID 和名称，防止 library.json 丢失后无法识别
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('library_id', ?)", (manifest["id"],))
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('name', ?)", (manifest["name"],))

    if manifest.get("schema_version") != version:
        manifest["schema_version"] = version
        manifest["updated_at"] = now_iso()
        _write_manifest(root, manifest)
    (root / "files").mkdir(exist_ok=True)
    return Library(root, conn, manifest)
