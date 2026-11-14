"""每个请求用自己的数据库连接，用完关闭。"""
import sqlite3
from typing import Iterator

from fastapi import HTTPException, Request

from .. import config
from ..core import security
from ..db.conn import connect
from ..db.app_db import open_app_db


def app_db() -> Iterator[sqlite3.Connection]:
    conn = open_app_db()
    try:
        yield conn
    finally:
        conn.close()


def lib_db() -> Iterator[sqlite3.Connection]:
    """主资料库连接（启动时已完成升级，这里只连接）。"""
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        yield conn
    finally:
        conn.close()


def client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


def require_password(conn: sqlite3.Connection, request: Request, password: str | None) -> None:
    """危险操作前再验证一次密码。连续输错同样计入失败锁定。"""
    ip = client_ip(request)
    left = security.lock_remaining_minutes(conn, ip)
    if left:
        raise HTTPException(429, f"密码错误次数过多，请 {left} 分钟后再试")
    if not password or not security.check_password(conn, password):
        security.record_attempt(conn, ip, False)
        raise HTTPException(403, "密码不对")
