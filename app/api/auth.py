"""登录、初始化、退出、改密码。"""
import secrets
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from .. import config, state
from ..core import security
from ..db.conn import tx
from .deps import app_db, client_ip, require_password

router = APIRouter(prefix="/api/auth")

SESSION_COOKIE = "wq_session"
CSRF_COOKIE = "wq_csrf"


def is_https(request: Request) -> bool:
    return (request.url.scheme == "https"
            or request.headers.get("x-forwarded-proto", "").lower() == "https")


def set_login_cookies(resp: Response, request: Request, token: str, days: int) -> None:
    secure = is_https(request)
    resp.set_cookie(SESSION_COOKIE, token, max_age=days * 86400, httponly=True,
                    samesite="lax", secure=secure, path="/")
    resp.set_cookie(CSRF_COOKIE, secrets.token_urlsafe(24), max_age=days * 86400, httponly=False,
                    samesite="strict", secure=secure, path="/")


def clear_login_cookies(resp: Response) -> None:
    resp.delete_cookie(SESSION_COOKIE, path="/")
    resp.delete_cookie(CSRF_COOKIE, path="/")


@router.get("/state")
def auth_state(request: Request, conn: sqlite3.Connection = Depends(app_db)):
    setup_required = not security.has_password(conn)
    logged_in = (not setup_required) and security.check_session(conn, request.cookies.get(SESSION_COOKIE))
    has_name = bool(security.get_username(conn))
    # has_username：登录页要不要显示用户名框；need_username：旧版本升级上来，登录后要先设用户名
    return {"setup_required": setup_required, "logged_in": logged_in, "has_username": has_name,
            "need_username": logged_in and not has_name,
            "username": security.get_username(conn) if logged_in else ""}


class SetupIn(BaseModel):
    code: str
    username: str = ""
    password: str


@router.post("/setup")
def setup(body: SetupIn, request: Request, response: Response,
          conn: sqlite3.Connection = Depends(app_db)):
    if security.has_password(conn):
        raise HTTPException(409, "已经设置过密码")
    ip = client_ip(request)
    left = security.lock_remaining_minutes(conn, ip)
    if left:
        raise HTTPException(429, f"尝试次数过多，请 {left} 分钟后再试")
    if not state.setup_code or not security.same_code(body.code, state.setup_code):
        security.record_attempt(conn, ip, False)
        raise HTTPException(403, "初始化码不对。初始化码在 data/SETUP_CODE.txt 里，也会打印在容器日志中")
    problem = security.username_problem(body.username) or security.password_problem(body.password)
    if problem:
        raise HTTPException(400, problem)
    with tx(conn):
        security.set_username(conn, body.username)
        security.set_password(conn, body.password)
        security.record_attempt(conn, ip, True)
        token = security.create_session(conn, ip, request.headers.get("user-agent", ""))
    state.setup_code = None
    try:
        config.SETUP_CODE_FILE.unlink()
    except FileNotFoundError:
        pass
    set_login_cookies(response, request, token, security.max_days(conn))
    return {"ok": True}


class LoginIn(BaseModel):
    username: str = ""
    password: str


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response,
          conn: sqlite3.Connection = Depends(app_db)):
    if not security.has_password(conn):
        raise HTTPException(409, "还没有设置密码")
    ip = client_ip(request)
    left = security.lock_remaining_minutes(conn, ip)
    if left:
        raise HTTPException(429, f"输错次数过多，请 {left} 分钟后再试")
    # 用户名和密码都要对；不说是哪一个错了
    ok = security.check_password(conn, body.password)
    if not security.check_username(conn, body.username) or not ok:
        security.record_attempt(conn, ip, False)
        raise HTTPException(403, "用户名或密码不对" if security.get_username(conn) else "密码不对")
    security.record_attempt(conn, ip, True)
    token = security.create_session(conn, ip, request.headers.get("user-agent", ""))
    set_login_cookies(response, request, token, security.max_days(conn))
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response, conn: sqlite3.Connection = Depends(app_db)):
    security.delete_session(conn, request.cookies.get(SESSION_COOKIE))
    clear_login_cookies(response)
    return {"ok": True}


class ChangePasswordIn(BaseModel):
    old_password: str
    new_password: str


@router.post("/password")
def change_password(body: ChangePasswordIn, request: Request,
                    conn: sqlite3.Connection = Depends(app_db)):
    require_password(conn, request, body.old_password)
    problem = security.password_problem(body.new_password)
    if problem:
        raise HTTPException(400, problem)
    with tx(conn):
        security.set_password(conn, body.new_password)
        n = security.delete_all_sessions(conn, keep_token=request.cookies.get(SESSION_COOKIE))
    return {"ok": True, "other_sessions_removed": n}


class UsernameIn(BaseModel):
    username: str
    password: str


@router.post("/username")
def change_username(body: UsernameIn, request: Request, conn: sqlite3.Connection = Depends(app_db)):
    """设置或修改用户名（要输当前密码）。"""
    require_password(conn, request, body.password)
    problem = security.username_problem(body.username)
    if problem:
        raise HTTPException(400, problem)
    security.set_username(conn, body.username)
    return {"ok": True, "username": security.get_username(conn)}


class PasswordIn(BaseModel):
    password: str


@router.post("/logout-others")
def logout_others(body: PasswordIn, request: Request, conn: sqlite3.Connection = Depends(app_db)):
    require_password(conn, request, body.password)
    n = security.delete_all_sessions(conn, keep_token=request.cookies.get(SESSION_COOKIE))
    return {"ok": True, "removed": n}
