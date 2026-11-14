"""缩略图：按需生成，放在 SSD 的缓存目录里（资料库以后挪到机械盘，浏览时也不用读机械盘）。"""
from pathlib import Path

from PIL import Image, ImageOps

from .. import config
from ..core.files import atomic_write
from .load import _ensure_heif, to_jpeg

ALLOWED_WIDTHS = (240, 480, 960, 1600)


def pick_width(w: int) -> int:
    for a in ALLOWED_WIDTHS:
        if w <= a:
            return a
    return ALLOWED_WIDTHS[-1]


def thumb_path(h: str, w: int) -> Path:
    return config.CACHE_DIR / "thumbs" / h[:2] / f"{h}_{w}.jpg"


def get_thumb(src: Path, h: str, w: int) -> Path:
    w = pick_width(w)
    p = thumb_path(h, w)
    if p.exists():
        return p
    if src.suffix.lower() == ".heic":
        _ensure_heif()
    img = Image.open(src)
    img = ImageOps.exif_transpose(img).convert("RGB")
    if img.width > w:
        img.thumbnail((w, w * 4), Image.LANCZOS)
    atomic_write(p, to_jpeg(img, quality=82))
    return p
