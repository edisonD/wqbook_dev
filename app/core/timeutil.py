"""时间统一用本地时间（容器 TZ=CST-8）的 ISO 字符串，精确到秒。"""
from datetime import datetime


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)
