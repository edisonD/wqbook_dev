"""读取上传的文件：判断类型、按 EXIF 转正、读拍摄时间、PDF 拆页。"""
import io
from datetime import datetime

from PIL import Image, ImageOps

MAX_EDGE = 3000            # 统一限制长边，够切题和打印用
JPEG_QUALITY = 90
PDF_DPI = 200

# 防止超大图片把内存吃光（约 1 亿像素，足够 1 亿像素级手机照片）
Image.MAX_IMAGE_PIXELS = 110_000_000

_heif_ready = False


def _ensure_heif() -> None:
    global _heif_ready
    if not _heif_ready:
        import pillow_heif
        pillow_heif.register_heif_opener()
        _heif_ready = True


class BadFile(ValueError):
    pass


def sniff(data: bytes) -> str | None:
    """按文件内容判断类型，不看扩展名。返回 jpg/png/webp/heic/pdf 或 None。"""
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:5] == b"%PDF-":
        return "pdf"
    if data[4:8] == b"ftyp" and data[8:12] in (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis"):
        return "heic"
    return None


def _exif_time(img: Image.Image) -> str | None:
    try:
        exif = img.getexif()
        raw = None
        sub = exif.get_ifd(0x8769)   # Exif 子目录
        raw = sub.get(36867) or sub.get(36868) or exif.get(306)   # 拍摄时间 / 数字化时间 / 修改时间
        if not raw:
            return None
        dt = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
        if dt.year < 2000 or dt > datetime.now():
            return None
        return dt.isoformat()
    except Exception:
        return None


def open_image(data: bytes, kind: str) -> Image.Image:
    if kind == "heic":
        _ensure_heif()
    try:
        img = Image.open(io.BytesIO(data))
        if kind == "jpg":
            # JPEG 可以在解码时直接缩小，省内存、速度快
            img.draft("RGB", (MAX_EDGE, MAX_EDGE))
        img.load()
    except Image.DecompressionBombError:
        raise BadFile("图片像素太多，无法处理")
    except Exception as e:
        raise BadFile(f"图片无法打开：{e.__class__.__name__}")
    return img


def image_info(data: bytes, kind: str) -> dict:
    """上传时快速读取：尺寸、拍摄时间。只读文件头，不解码像素，省内存。"""
    if kind == "heic":
        _ensure_heif()
    try:
        img = Image.open(io.BytesIO(data))
    except Exception as e:
        raise BadFile(f"图片无法打开：{e.__class__.__name__}")
    if img.width * img.height > Image.MAX_IMAGE_PIXELS:
        raise BadFile("图片像素太多，无法处理")
    return {"width": img.width, "height": img.height, "taken_at": _exif_time(img)}


def normalize(img: Image.Image) -> Image.Image:
    """按 EXIF 方向转正、转成 RGB、限制长边。"""
    try:
        img = ImageOps.exif_transpose(img)
    except Exception:
        pass
    if img.mode in ("RGBA", "LA", "P"):
        img = img.convert("RGBA")
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")
    if max(img.size) > MAX_EDGE:
        img.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
    return img


def to_jpeg(img: Image.Image, quality: int = JPEG_QUALITY) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=quality, optimize=True)
    return buf.getvalue()


# ---------- PDF ----------

def pdf_page_count(data: bytes) -> int:
    import pymupdf
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception:
        raise BadFile("PDF 文件损坏，无法打开")
    try:
        if doc.needs_pass:
            raise BadFile("PDF 有密码保护，请先去掉密码")
        return doc.page_count
    finally:
        doc.close()


def pdf_pages(data: bytes):
    """逐页产出 (页码, 图片, 是否电子版页面)。电子版 = 有可提取的文字，基本不是扫描图。"""
    import pymupdf
    doc = pymupdf.open(stream=data, filetype="pdf")
    try:
        for i in range(doc.page_count):
            page = doc.load_page(i)
            text = page.get_text("text").strip()
            # 扫描件通常只有一张铺满整页的大图、没有文字
            area = abs(page.rect.width * page.rect.height) or 1
            img_area = 0.0
            for info in page.get_image_info():
                x0, y0, x1, y1 = info["bbox"]
                img_area += abs((x1 - x0) * (y1 - y0))
            is_vector = len(text) >= 20 and img_area / area < 0.6
            # 限制渲染后的长边
            longest = max(page.rect.width, page.rect.height) / 72 * PDF_DPI
            dpi = PDF_DPI if longest <= MAX_EDGE else int(PDF_DPI * MAX_EDGE / longest)
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            yield i + 1, img, is_vector
    finally:
        doc.close()
