"""SQLite 连接和通用迁移机制。

迁移规则（保证老数据、老导出包以后还能用）：
- 版本号存在 PRAGMA user_version
- 每个版本一个迁移步骤，只能新增表、新增字段（带默认值），不删除、不改字段含义
- 迁移前自动用 SQLite 备份接口另存一份 .bak
"""
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, Sequence

Migration = str | Callable[[sqlite3.Connection], None]


class SchemaTooNew(Exception):
    """数据文件的版本比程序新：需要先升级程序。"""


def connect(path: Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False,
                               timeout=10)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
    # 自动提交模式：事务一律用 tx() 显式管理，避免隐式事务带来的锁问题
    conn.isolation_level = None
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    return conn


@contextmanager
def tx(conn: sqlite3.Connection, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """显式事务。immediate=True 时一开始就拿写锁，避免并发写时中途失败。"""
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def get_version(conn: sqlite3.Connection) -> int:
    return conn.execute("PRAGMA user_version").fetchone()[0]


def backup_to(conn: sqlite3.Connection, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    out = sqlite3.connect(str(tmp))
    try:
        conn.backup(out)
    finally:
        out.close()
    tmp.replace(dest)


def migrate(conn: sqlite3.Connection, path: Path, migrations: Sequence[Migration]) -> int:
    """把数据库升级到最新版本，返回升级前的版本号。"""
    target = len(migrations)
    current = get_version(conn)
    if current > target:
        raise SchemaTooNew(f"{path.name} 的数据格式版本为 {current}，本程序只支持到 {target}，请先升级程序")
    if current == target:
        return current
    if current > 0:
        backup_to(conn, path.with_name(f"{path.name}.bak-v{current}"))
    for v in range(current, target):
        step = migrations[v]
        with tx(conn):
            if callable(step):
                step(conn)
            else:
                for stmt in _split_sql(step):
                    conn.execute(stmt)
            conn.execute(f"PRAGMA user_version={v + 1}")
    return current


def _split_sql(script: str) -> list[str]:
    """按分号拆分迁移脚本（迁移脚本里不写触发器，所以简单拆分就够）。"""
    return [s.strip() for s in script.split(";") if s.strip()]
