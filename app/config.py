"""路径和启动参数。数据目录可用环境变量 WQ_DATA 覆盖（测试用）。"""
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("WQ_DATA", "/srv/data")).resolve()

APP_DB = DATA_DIR / "app.sqlite"
MAIN_LIBRARY_DIR = DATA_DIR / "library"
CACHE_DIR = DATA_DIR / "cache"
TMP_DIR = DATA_DIR / "tmp"
LOG_DIR = DATA_DIR / "logs"

SETUP_CODE_FILE = DATA_DIR / "SETUP_CODE.txt"
RESET_FLAG_FILE = DATA_DIR / "RESET_PASSWORD"

HOST = os.environ.get("WQ_HOST", "0.0.0.0")
PORT = int(os.environ.get("WQ_PORT", "8097"))


def ensure_dirs() -> None:
    for d in (DATA_DIR, MAIN_LIBRARY_DIR, CACHE_DIR, TMP_DIR, LOG_DIR):
        d.mkdir(parents=True, exist_ok=True)
