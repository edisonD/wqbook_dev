"""矫正：找纸张四个角并拉正，去阴影、背景变白。

返回 (矫正后的图, 方法)。方法：
- perspective  找到了纸张边缘，已裁掉背景并拉正
- flat         纸张占满画面，或没找到纸张边缘，只做去阴影、变白
- none         电子版 PDF 页面，不处理（矫正图为空，直接用原图）
处理出错时由调用方记为 failed，继续用原图。
"""
import cv2
import numpy as np
from PIL import Image

DETECT_EDGE = 1000          # 找边缘时先缩到这个尺寸，速度快
MIN_AREA_RATIO = 0.20       # 纸张至少占画面的 20%，否则认为没找到
FULL_AREA_RATIO = 0.985     # 纸张边缘几乎就是画面边缘，没有背景可裁


def _order(pts: np.ndarray) -> np.ndarray:
    """按 左上、右上、右下、左下 排序。"""
    pts = pts.reshape(4, 2).astype(np.float32)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    return np.array([pts[np.argmin(s)], pts[np.argmin(d)], pts[np.argmax(s)], pts[np.argmax(d)]],
                    dtype=np.float32)


def detect_quad(bgr: np.ndarray) -> np.ndarray | None:
    """在原图坐标系下返回纸张四个角，找不到返回 None。"""
    h, w = bgr.shape[:2]
    scale = DETECT_EDGE / max(h, w)
    small = cv2.resize(bgr, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else bgr
    if scale >= 1:
        scale = 1.0
    sh, sw = small.shape[:2]
    img_area = sh * sw
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    blur = cv2.GaussianBlur(gray, (5, 5), 0)

    binaries = []
    edges = cv2.Canny(blur, 40, 120)
    binaries.append(cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2))
    _, otsu = cv2.threshold(blur, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    binaries.append(cv2.morphologyEx(otsu, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8)))

    best = None
    for b in binaries:
        contours, _ = cv2.findContours(b, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for c in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
            area = cv2.contourArea(c)
            if area < MIN_AREA_RATIO * img_area:
                break
            peri = cv2.arcLength(c, True)
            for eps in (0.02, 0.03, 0.05):
                approx = cv2.approxPolyDP(c, eps * peri, True)
                if len(approx) == 4 and cv2.isContourConvex(approx):
                    a = cv2.contourArea(approx)
                    if best is None or a > best[0]:
                        best = (a, approx)
                    break
    if best is None:
        return None
    return _order(best[1]) / scale


def _quad_is_full(quad: np.ndarray, w: int, h: int) -> bool:
    return cv2.contourArea(quad.astype(np.float32)) >= FULL_AREA_RATIO * w * h


def _outside_is_background(bgr: np.ndarray, quad: np.ndarray) -> bool:
    """四边形外面是不是明显比纸面暗（桌面等背景）。

    扫描件上印着的边框也会被当成"纸张边缘"，这时外面同样是白纸，不能裁，否则会把框外的标题等内容裁掉。
    """
    h, w = bgr.shape[:2]
    scale = 400 / max(h, w)
    small = cv2.resize(bgr, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    mask = np.zeros(gray.shape, np.uint8)
    cv2.fillConvexPoly(mask, (quad * scale).astype(np.int32), 255)
    inside, outside = gray[mask > 0], gray[mask == 0]
    if outside.size < 0.01 * gray.size:
        return True     # 外面几乎没有东西，裁不裁都一样
    return float(np.median(outside)) < float(np.median(inside)) - 30


def _warp_params(quad: np.ndarray):
    """拉正用的参数：(原图 -> 拉正图 的矩阵, 拉正图宽高, 向内裁的边距)。形状不像纸时返回 None。"""
    tl, tr, br, bl = quad
    width = int(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl)))
    height = int(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr)))
    if width < 100 or height < 100:
        return None
    ratio = width / height
    if ratio < 0.25 or ratio > 4:
        return None
    dst = np.array([[0, 0], [width - 1, 0], [width - 1, height - 1], [0, height - 1]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    # 边缘常带一丝桌面颜色，向内裁掉一点
    mx, my = max(2, int(width * 0.006)), max(2, int(height * 0.006))
    return m, (width, height), (mx, my)


def warp(bgr: np.ndarray, quad: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """拉正并向内裁一点。返回 (结果图, 原图坐标 -> 结果图坐标 的 3x3 矩阵)。"""
    pr = _warp_params(quad)
    if pr is None:
        return None
    m, (width, height), (mx, my) = pr
    out = cv2.warpPerspective(bgr, m, (width, height), flags=cv2.INTER_CUBIC,
                              borderMode=cv2.BORDER_REPLICATE)
    shift = np.array([[1, 0, -mx], [0, 1, -my], [0, 0, 1]], dtype=np.float64)
    return out[my:height - my, mx:width - mx], shift @ m.astype(np.float64)


def _paper_quad(bgr: np.ndarray) -> np.ndarray | None:
    """要裁掉背景、拉正的纸张四角；纸张占满画面（扫描件）、外面不是背景、形状不像纸时返回 None。"""
    h, w = bgr.shape[:2]
    quad = detect_quad(bgr)
    if quad is None or _quad_is_full(quad, w, h) or not _outside_is_background(bgr, quad):
        return None
    return quad if _warp_params(quad) is not None else None


def paper_geom(img: Image.Image) -> dict:
    """只找纸张边缘、不生成矫正图（很快）。返回以后生成矫正图时会用的对应关系：
    {"raw_size", "fixed_size", "raw_to_fixed"}；没有要拉正的纸张边缘时返回 {}。
    打印原图截图时用它估算纸张宽度。"""
    bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    quad = _paper_quad(bgr)
    if quad is None:
        return {}
    m, (width, height), (mx, my) = _warp_params(quad)
    shift = np.array([[1, 0, -mx], [0, 1, -my], [0, 0, 1]], dtype=np.float64)
    return {"raw_size": [img.width, img.height], "fixed_size": [width - 2 * mx, height - 2 * my],
            "raw_to_fixed": (shift @ m.astype(np.float64)).tolist()}


def whiten(bgr: np.ndarray) -> np.ndarray:
    """去阴影、背景变白，保留彩色（红笔批改等）。"""
    h, w = bgr.shape[:2]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    # 估计背景亮度：先缩小算，速度快
    f = 0.25
    sg = cv2.resize(gray, (max(1, int(w * f)), max(1, int(h * f))), interpolation=cv2.INTER_AREA)
    bg = cv2.dilate(sg, np.ones((7, 7), np.uint8))
    bg = cv2.medianBlur(bg, 21)
    bg = cv2.resize(bg, (w, h), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    bg = np.maximum(bg, 1.0)
    out = bgr.astype(np.float32) * (255.0 / bg)[:, :, None]
    out = np.clip(out, 0, 255)
    # 接近白色的直接变白，纸面更干净
    out[out > 235] = 255
    return out.astype(np.uint8)


def fix_image(img: Image.Image, is_vector_pdf: bool = False) -> tuple[Image.Image | None, str, list | None]:
    """返回 (矫正图, 方法, 原图坐标 -> 矫正图坐标 的 3x3 矩阵)。

    矩阵用来把矫正图上的框换算到原图上（查看原图时对照）。没有矫正图时矩阵为空。
    """
    if is_vector_pdf:
        return None, "none", None
    bgr = cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)
    quad = _paper_quad(bgr)
    method = "flat"
    matrix = np.eye(3)
    # 找到纸张边缘就裁掉背景、拉正；纸张占满整个画面（扫描件）时不用处理
    if quad is not None:
        res = warp(bgr, quad)
        if res is not None:
            bgr, matrix = res
            method = "perspective"
    out = whiten(bgr)
    return Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB)), method, matrix.tolist()
