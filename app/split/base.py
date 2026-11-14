"""切题引擎公共部分：结果格式、HTTP 请求、调用记录。"""
import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from ..core import secrets
from ..core.timeutil import now_iso
from ..db.app_db import open_app_db

Rect = tuple[float, float, float, float]   # x, y, w, h，相对坐标 0~1

KEEP_LOGS = 200


class SplitError(Exception):
    """给用户看的切题错误。retry=True 表示稍后重试可能成功。
    kind：setup 没配置好/密钥或权限不对；quota 额度用完或欠费；busy 一直限流；network 连不上；other 其他；
    rotate 图是横着或倒着的，要先顺时针转 deg 度再切。"""

    def __init__(self, msg: str, retry: bool = False, kind: str = "other", deg: int = 0):
        super().__init__(msg)
        self.retry = retry
        self.kind = kind
        self.deg = deg


@dataclass
class SplitQuestion:
    label: str = ""
    rects: list[Rect] = field(default_factory=list)      # 题目区域（可能多块，如跨栏）
    figures: list[Rect] = field(default_factory=list)    # 题内插图
    answers: list[Rect] = field(default_factory=list)    # 题内手写区域


def norm_rect(x, y, w, h, iw, ih) -> Rect | None:
    """像素矩形 -> 相对坐标，裁到图片范围内；太小的丢掉。"""
    try:
        x, y, w, h = float(x), float(y), float(w), float(h)
    except (TypeError, ValueError):
        return None
    x0, y0 = max(0.0, x / iw), max(0.0, y / ih)
    x1, y1 = min(1.0, (x + w) / iw), min(1.0, (y + h) / ih)
    if x1 - x0 < 0.005 or y1 - y0 < 0.003:
        return None
    return (x0, y0, x1 - x0, y1 - y0)


def log_call(service: str, ok: bool, ms: int, request: str, response: str) -> None:
    """记下接口原始返回，排查用。只留最近 KEEP_LOGS 条，内容里的密钥打码。"""
    try:
        conn = open_app_db()
        try:
            conn.execute("INSERT INTO api_logs(at, service, ok, ms, request, response) VALUES (?,?,?,?,?,?)",
                         (now_iso(), service, 1 if ok else 0, ms, secrets.redact(request)[:2000],
                          secrets.redact(response)[:20000]))
            conn.execute("DELETE FROM api_logs WHERE id <= (SELECT MAX(id) FROM api_logs) - ?", (KEEP_LOGS,))
        finally:
            conn.close()
    except Exception:
        pass   # 记录失败不影响正事


def http(method: str, url: str, body: bytes | None = None, headers: dict | None = None,
         timeout: float = 30) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        raise SplitError(f"连不上接口服务器：{getattr(e, 'reason', e)}", retry=True, kind="network")


def parse_json(data: bytes) -> dict:
    try:
        return json.loads(data.decode("utf-8"))
    except Exception:
        raise SplitError("接口返回的内容看不懂（不是 JSON）")


class Engine:
    name = ""
    label = ""
    min_interval = 0.0          # 两次调用的最小间隔（秒），用于限速

    def __init__(self, conn=None):
        self.conn = conn        # app.sqlite 连接（缓存令牌用），可为空
        self._last = 0.0

    def configured(self) -> tuple[bool, str]:
        return True, ""

    def wait_turn(self) -> None:
        gap = time.monotonic() - self._last
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last = time.monotonic()

    def split(self, image: bytes, width: int, height: int, scan: bool = True) -> list[SplitQuestion]:
        raise NotImplementedError


ENGINES: dict[str, type[Engine]] = {}


def register(cls):
    ENGINES[cls.name] = cls
    return cls


def get_engine(name: str, conn=None) -> Engine:
    from . import aliyun, baidu, local  # noqa: F401  注册各引擎
    cls = ENGINES.get(name)
    if cls is None:
        raise SplitError(f"未知的切题引擎：{name}")
    return cls(conn)
