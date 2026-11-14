"""登录相关：密码 hash、会话、失败锁定、初始化码。"""
import base64
import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta

from . import settings
from .timeutil import now_iso

PASSWORD_KEY = "_auth.password_hash"
USERNAME_KEY = "_auth.username"          # 0.10.16 起要用户名；旧版本升级上来的先没有，登录后要求设置

# 失败锁定：同一 IP 15 分钟内失败 5 次锁 15 分钟；所有来源合计 20 次也锁 15 分钟
WINDOW_MIN = 15
IP_LIMIT = 5
GLOBAL_LIMIT = 20

_SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1}


# ---------- 密码 ----------

def hash_password(pw: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(pw.encode("utf-8"), salt=salt, dklen=32, maxmem=64 * 1024 * 1024, **_SCRYPT)
    return "scrypt$%d$%d$%d$%s$%s" % (_SCRYPT["n"], _SCRYPT["r"], _SCRYPT["p"],
                                      base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(pw: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, dk_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        dk = hashlib.scrypt(pw.encode("utf-8"), salt=base64.b64decode(salt_b64), dklen=32,
                            n=int(n), r=int(r), p=int(p), maxmem=64 * 1024 * 1024)
        return hmac.compare_digest(dk, base64.b64decode(dk_b64))
    except Exception:
        return False


def password_problem(pw: str) -> str | None:
    """返回密码不合格的原因，合格返回 None。"""
    if len(pw) < 10:
        return "密码至少 10 位"
    if len(pw) > 128:
        return "密码太长"
    kinds = sum([any(c.isalpha() for c in pw), any(c.isdigit() for c in pw),
                 any(not c.isalnum() for c in pw)])
    if kinds < 2:
        return "密码至少要包含字母、数字、符号中的两种"
    return None


def has_password(conn: sqlite3.Connection) -> bool:
    return bool(settings.get_internal(conn, PASSWORD_KEY))


def check_password(conn: sqlite3.Connection, pw: str) -> bool:
    stored = settings.get_internal(conn, PASSWORD_KEY)
    return bool(stored) and verify_password(pw, stored)


def set_password(conn: sqlite3.Connection, pw: str) -> None:
    settings.set_internal(conn, PASSWORD_KEY, hash_password(pw))


# ---------- 用户名 ----------

def username_problem(name: str) -> str | None:
    name = (name or "").strip()
    if len(name) < 2:
        return "用户名至少 2 个字"
    if len(name) > 32:
        return "用户名最多 32 个字"
    if any(c.isspace() for c in name):
        return "用户名不能有空格"
    return None


def get_username(conn: sqlite3.Connection) -> str:
    return settings.get_internal(conn, USERNAME_KEY) or ""


def set_username(conn: sqlite3.Connection, name: str) -> None:
    settings.set_internal(conn, USERNAME_KEY, name.strip())


def check_username(conn: sqlite3.Connection, name: str | None) -> bool:
    """还没设用户名（旧版本升级上来）时不检查；设了就要一样（不分大小写）。"""
    stored = get_username(conn)
    if not stored:
        return True
    return hmac.compare_digest((name or "").strip().lower().encode(), stored.lower().encode())


# ---------- 会话 ----------

def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def idle_minutes(conn: sqlite3.Connection) -> int:
    return int(settings.get(conn, "security.idle_minutes"))


def max_days(conn: sqlite3.Connection) -> int:
    return int(settings.get(conn, "security.max_days"))


def create_session(conn: sqlite3.Connection, ip: str, ua: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now().replace(microsecond=0)
    conn.execute(
        "INSERT INTO sessions(token_hash, created_at, last_seen, expires_at, ip, user_agent)"
        " VALUES (?,?,?,?,?,?)",
        (_token_hash(token), now.isoformat(), now.isoformat(),
         (now + timedelta(days=max_days(conn))).isoformat(), ip, ua[:200]))
    return token


def check_session(conn: sqlite3.Connection, token: str | None) -> bool:
    """两个时间都按现在的设置算（改了设置马上生效）：
    - 登录满“最长登录多久”就失效；
    - 超过“多久不操作”没来过就失效。来过就记下时间（最多每 5 分钟写一次库）。"""
    if not token:
        return False
    th = _token_hash(token)
    row = conn.execute("SELECT created_at, last_seen FROM sessions WHERE token_hash=?", (th,)).fetchone()
    if row is None:
        return False
    now = datetime.now().replace(microsecond=0)
    created, seen = datetime.fromisoformat(row["created_at"]), datetime.fromisoformat(row["last_seen"])
    if now > created + timedelta(days=max_days(conn)) or now > seen + timedelta(minutes=idle_minutes(conn)):
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (th,))
        return False
    if now - seen > timedelta(minutes=5):
        conn.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (now.isoformat(), th))
    return True


def delete_session(conn: sqlite3.Connection, token: str | None) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))


def delete_all_sessions(conn: sqlite3.Connection, keep_token: str | None = None) -> int:
    if keep_token:
        cur = conn.execute("DELETE FROM sessions WHERE token_hash<>?", (_token_hash(keep_token),))
    else:
        cur = conn.execute("DELETE FROM sessions")
    return cur.rowcount


def purge_expired(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
    idle = (datetime.now() - timedelta(minutes=idle_minutes(conn))).replace(microsecond=0).isoformat()
    conn.execute("DELETE FROM sessions WHERE last_seen < ?", (idle,))
    old = (datetime.now() - timedelta(days=7)).replace(microsecond=0).isoformat()
    conn.execute("DELETE FROM login_attempts WHERE at < ?", (old,))


# ---------- 失败锁定 ----------

def lock_remaining_minutes(conn: sqlite3.Connection, ip: str) -> int:
    """被锁定时返回剩余分钟数，未锁定返回 0。"""
    since = (datetime.now() - timedelta(minutes=WINDOW_MIN)).replace(microsecond=0).isoformat()
    rows = conn.execute(
        "SELECT id, ip, at FROM login_attempts WHERE ok=0 AND at >= ? ORDER BY id", (since,)).fetchall()
    # 同一 IP 只算最近一次成功登录之后的失败
    last_ok = conn.execute("SELECT MAX(id) FROM login_attempts WHERE ok=1 AND ip=?", (ip,)).fetchone()[0]
    ip_rows = [r for r in rows if r["ip"] == ip and (last_ok is None or r["id"] > last_ok)]
    hit = None
    if len(ip_rows) >= IP_LIMIT:
        hit = ip_rows[-IP_LIMIT]["at"]
    elif len(rows) >= GLOBAL_LIMIT:
        hit = rows[-GLOBAL_LIMIT]["at"]
    if hit is None:
        return 0
    unlock = datetime.fromisoformat(hit) + timedelta(minutes=WINDOW_MIN)
    left = (unlock - datetime.now()).total_seconds()
    return max(1, int(left // 60) + 1) if left > 0 else 0


def record_attempt(conn: sqlite3.Connection, ip: str, ok: bool) -> None:
    conn.execute("INSERT INTO login_attempts(ip, ok, at) VALUES (?,?,?)", (ip, 1 if ok else 0, now_iso()))


# ---------- 初始化码 ----------

def new_setup_code() -> str:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    raw = "".join(secrets.choice(alphabet) for _ in range(8))
    return raw[:4] + "-" + raw[4:]


def same_code(a: str, b: str) -> bool:
    norm = lambda s: s.replace("-", "").replace(" ", "").upper()
    return hmac.compare_digest(norm(a), norm(b))
