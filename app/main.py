"""程序入口：python -m app.main"""
import hmac
import logging
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from . import VERSION, config, state
from .api import (agent, auth, backup, bank, batches, papers, boxes, children, questions, services, settings_api, stats,
                  system, tasks_api, taxonomies)
from .api.auth import CSRF_COOKIE, SESSION_COOKIE
from .core import security
from .core.timeutil import now_iso
from .db.app_db import open_app_db
from .db.conn import tx
from .db.library import open_library
from .tasks.queue import supervisor

log = logging.getLogger("wqbook")

PUBLIC_API = {"/api/auth/state", "/api/auth/login", "/api/auth/setup"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

CSP = ("default-src 'self'; "
       # Vue 免构建版本在浏览器里编译模板，需要 unsafe-eval；脚本仍只允许本站
       "script-src 'self' 'unsafe-eval'; "
       "style-src 'self' 'unsafe-inline'; "
       "img-src 'self' data: blob:; "
       "connect-src 'self'; "
       "font-src 'self'; "
       "frame-ancestors 'none'; base-uri 'self'; form-action 'self'")


def _clean_tmp() -> None:
    """清理一天前留下的临时文件（程序中断时没来得及删的）。备份包另外管理，不在这里删。"""
    import shutil
    import time
    cut = time.time() - 86400
    for p in config.TMP_DIR.iterdir():
        if p.name == "backups":
            continue
        try:
            if p.stat().st_mtime < cut:
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        except OSError:
            pass


def startup() -> None:
    config.ensure_dirs()
    _clean_tmp()
    state.started_at = now_iso()
    conn = open_app_db()
    try:
        # 忘记密码：在 data 里放一个名为 RESET_PASSWORD 的空文件，重启后清除密码
        if config.RESET_FLAG_FILE.exists():
            with tx(conn):
                conn.execute("DELETE FROM settings WHERE key IN (?, ?)", (security.PASSWORD_KEY, security.USERNAME_KEY))
                security.delete_all_sessions(conn)
            config.RESET_FLAG_FILE.unlink()
            log.warning("检测到 RESET_PASSWORD，已清除用户名和密码，请重新初始化")
        security.purge_expired(conn)

        if not security.has_password(conn):
            state.setup_code = security.new_setup_code()
            config.SETUP_CODE_FILE.write_text(
                f"初始化码：{state.setup_code}\n（设置好密码后此文件会自动删除）\n", encoding="utf-8")
            log.warning("====================================================")
            log.warning("  尚未设置密码。初始化码：%s", state.setup_code)
            log.warning("  打开网页后输入初始化码和新密码")
            log.warning("====================================================")

        # 设置页上确认过的"恢复备份"：在打开资料库之前替换
        from .services import backup as backup_svc
        try:
            restored = backup_svc.apply_pending(conn)
            if restored:
                log.warning("已从备份恢复数据，原来的数据挪到 data/before-restore/%s", restored)
        except Exception:
            log.exception("恢复备份失败，继续用原来的数据")
        lib = open_library(config.MAIN_LIBRARY_DIR, create_name="主库")
        state.main_library_id = lib.id
        state.main_library_name = lib.name
        conn.execute(
            "INSERT INTO libraries(id, path, name, is_main, mounted, browse, readonly, schema_version, last_check)"
            " VALUES (?,?,?,1,1,1,0,?,?) ON CONFLICT(id) DO UPDATE SET path=excluded.path,"
            " name=excluded.name, schema_version=excluded.schema_version, last_check=excluded.last_check",
            (lib.id, str(config.MAIN_LIBRARY_DIR), lib.name, lib.manifest["schema_version"], now_iso()))
        lib.conn.close()
    finally:
        conn.close()
    supervisor.start()
    log.info("错题本 %s 已启动，数据目录 %s", VERSION, config.DATA_DIR)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    startup()
    yield
    supervisor.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


def _origin_ok(request: Request) -> bool:
    """判断写请求是不是从本站页面发出的。

    经过极空间外网访问等反向代理时，Host 会被改成内网地址，而 Origin 仍是外网域名，
    两者对不上。所以优先看浏览器给出的 Sec-Fetch-Site（由浏览器按页面实际地址判断，
    不受代理影响）；老浏览器没有这个头时，再比对 Origin 和 Host / X-Forwarded-Host。
    """
    sfs = request.headers.get("sec-fetch-site")
    if sfs:
        return sfs in ("same-origin", "none")
    origin = request.headers.get("origin")
    if not origin:
        return True   # 同源的普通请求浏览器可能不带 Origin，靠 CSRF 令牌兜底
    o = urlsplit(origin).netloc
    hosts = {request.headers.get("host", "")}
    fwd = request.headers.get("x-forwarded-host", "")
    if fwd:
        hosts.add(fwd.split(",")[0].strip())
    return o in hosts


@app.middleware("http")
async def guard(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/agent/"):
        # 智能体接口：只认接口密钥，不用登录和 CSRF
        from .api.agent import check_agent
        bad = check_agent(request)
        if bad is not None:
            return bad
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    if path.startswith("/api/"):
        if request.method not in SAFE_METHODS:
            if not _origin_ok(request):
                log.warning("拒绝跨站请求 %s %s：origin=%s host=%s x-forwarded-host=%s sec-fetch-site=%s",
                            request.method, path, request.headers.get("origin"),
                            request.headers.get("host"), request.headers.get("x-forwarded-host"),
                            request.headers.get("sec-fetch-site"))
                return JSONResponse({"detail": "请求来源不对"}, status_code=403)
            if path not in PUBLIC_API:
                c = request.cookies.get(CSRF_COOKIE, "")
                h = request.headers.get("x-csrf-token", "")
                if not c or not hmac.compare_digest(c, h):
                    return JSONResponse({"detail": "页面已过期，请刷新后重试"}, status_code=403)
        if path not in PUBLIC_API:
            conn = open_app_db()
            try:
                ok = security.check_session(conn, request.cookies.get(SESSION_COOKIE))
            finally:
                conn.close()
            if not ok:
                return JSONResponse({"detail": "请先登录"}, status_code=401)
    response: Response = await call_next(request)
    h = response.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["X-Frame-Options"] = "DENY"
    h["Referrer-Policy"] = "same-origin"
    h["Content-Security-Policy"] = CSP
    if path.startswith("/api/") and "cache-control" not in h:
        h["Cache-Control"] = "no-store"
    return response


for r in (auth.router, settings_api.router, children.router, tasks_api.router, system.router,
          batches.router, boxes.router, services.router, questions.router, taxonomies.router,
          bank.router, papers.router, stats.router, backup.router, agent.router):
    app.include_router(r)

STATIC_DIR = config.APP_DIR / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

_index_cache: dict[str, str] = {}


@app.get("/", include_in_schema=False)
def index():
    # 静态文件地址加上版本号，更新程序后浏览器会自动取新文件
    if "html" not in _index_cache:
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        _index_cache["html"] = html.replace("{{VERSION}}", VERSION)
    return Response(_index_cache["html"], media_type="text/html; charset=utf-8",
                    headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC_DIR / "icon.svg", media_type="image/svg+xml")


def main() -> None:
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    uvicorn.run(app, host=config.HOST, port=config.PORT, proxy_headers=False,
                server_header=False, access_log=False, log_level="info")


if __name__ == "__main__":
    main()
