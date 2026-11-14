"""按内容寻址的文件存储：文件名就是 sha256，放在 files/前两位/ 下。
写入先写临时文件再改名，保证不会留下半个文件。"""
import hashlib
import os
import sqlite3
import tempfile
from pathlib import Path

from .timeutil import now_iso

_EXT_MIME = {
    "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
    "webp": "image/webp", "pdf": "application/pdf", "heic": "image/heic",
}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


class FileStore:
    def __init__(self, root: Path):
        self.root = root

    def path_for(self, h: str, ext: str) -> Path:
        return self.root / h[:2] / f"{h}.{ext}"

    def put(self, conn: sqlite3.Connection, data: bytes, ext: str,
            width: int | None = None, height: int | None = None) -> str:
        """保存文件并登记到 files 表，返回 hash。已存在则直接返回。"""
        ext = ext.lower().lstrip(".")
        h = sha256_bytes(data)
        p = self.path_for(h, ext)
        if not p.exists() or p.stat().st_size != len(data):
            atomic_write(p, data)
        conn.execute(
            "INSERT OR IGNORE INTO files(hash, ext, mime, size, width, height, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            (h, ext, _EXT_MIME.get(ext, "application/octet-stream"), len(data),
             width, height, now_iso()),
        )
        return h

    def verify(self, h: str, ext: str) -> bool:
        p = self.path_for(h, ext)
        return p.exists() and sha256_file(p) == h
