"""程序数据库 app.sqlite：设置、登录、任务队列、已知资料库。不随资料库导出。"""
import sqlite3

from .. import config
from .conn import connect, migrate

MIGRATIONS = [
    # v1
    """
    CREATE TABLE settings (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL,          -- JSON
        updated_at TEXT NOT NULL
    );
    CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        ip TEXT NOT NULL DEFAULT '',
        user_agent TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE login_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ip TEXT NOT NULL,
        ok INTEGER NOT NULL,
        at TEXT NOT NULL
    );
    CREATE INDEX idx_login_attempts_at ON login_attempts(at);
    CREATE TABLE tasks (
        id TEXT PRIMARY KEY,
        type TEXT NOT NULL,
        title TEXT NOT NULL DEFAULT '',
        payload TEXT NOT NULL DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'queued',   -- queued/running/done/failed/canceled
        priority INTEGER NOT NULL DEFAULT 0,
        attempts INTEGER NOT NULL DEFAULT 0,
        max_attempts INTEGER NOT NULL DEFAULT 2,
        timeout_s INTEGER NOT NULL DEFAULT 600,
        deadline_at TEXT,
        progress INTEGER NOT NULL DEFAULT 0,
        message TEXT NOT NULL DEFAULT '',
        result TEXT,
        error TEXT,
        pid INTEGER,
        cancel_requested INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        started_at TEXT,
        finished_at TEXT,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX idx_tasks_status ON tasks(status, priority, created_at);
    CREATE TABLE libraries (
        id TEXT PRIMARY KEY,           -- 资料库 ID（来自 library.json）
        path TEXT NOT NULL UNIQUE,
        name TEXT NOT NULL,
        is_main INTEGER NOT NULL DEFAULT 0,
        mounted INTEGER NOT NULL DEFAULT 1,
        browse INTEGER NOT NULL DEFAULT 1,
        readonly INTEGER NOT NULL DEFAULT 0,
        cache_path TEXT,
        schema_version INTEGER,
        last_check TEXT,
        extra TEXT NOT NULL DEFAULT '{}'
    )
    """,
    # v2：外部接口调用记录（排查用，只留最近一部分）
    """
    CREATE TABLE api_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        service TEXT NOT NULL,          -- baidu.split / aliyun.split / ...
        ok INTEGER NOT NULL,
        ms INTEGER NOT NULL DEFAULT 0,
        request TEXT NOT NULL DEFAULT '',
        response TEXT NOT NULL DEFAULT ''
    )
    """,
]


def open_app_db() -> sqlite3.Connection:
    conn = connect(config.APP_DB)
    migrate(conn, config.APP_DB, MIGRATIONS)
    return conn
