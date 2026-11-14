"""本地切题：在 NAS 上识别文字行（RapidOCR，百度飞桨 PP-OCR 模型），按行首题号把行分成一道道题。

目标是"大概框出来"，再由人调整：
- 题号：行首的 1. 2、 3． 这类；（1）这类小题不另起一题；"一、" 这类大题标题作为分界，本身不算题。
- 双栏：找页面中间一条没有文字的竖缝，左右分开处理。
- 插图：去掉文字后剩下的大块笔迹（比文字高得多的），并入它所在位置的那道题。
- 找不到题号时，按较大的空行分段。
不联网、不花钱。
"""
import os
import re
import threading

import cv2
import numpy as np

from .base import Engine, SplitError, SplitQuestion, register

MAX_EDGE = 1600          # 识别前把长边缩到这么大，够看清题号，速度快
def _cpu_limit() -> int:
    """能用的 CPU 核数：整机核数，和容器的 CPU 限制（compose 里的 cpus）取小的。"""
    n = os.cpu_count() or 2
    try:
        quota, period = open("/sys/fs/cgroup/cpu.max").read().split()[:2]
        if quota != "max":
            n = min(n, max(1, -(-int(quota) // int(period))))      # 向上取整
    except (OSError, ValueError):
        pass
    return n


THREADS = int(os.environ.get("WQ_OCR_THREADS", "0")) or max(1, min(4, _cpu_limit()))   # 默认按能用的核数，最多 4

NUM_RE = re.compile(r"^\s*(\d{1,3})\s*[.．、,，:：](?!\d)")
SUB_RE = re.compile(r"^\s*[（(]\s*\d{1,2}\s*[)）]")
SECTION_RE = re.compile(r"^\s*[一二三四五六七八九十]{1,3}\s*[、.．]")

_ocr = None
_lock = threading.Lock()


def _get_ocr():
    global _ocr
    with _lock:
        if _ocr is None:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError as e:
                raise SplitError(f"本地文字识别组件没装好：{e}", kind="setup")
            kw = {"use_cls": False}
            for p in ("det", "cls", "rec"):
                kw[f"{p}_intra_op_num_threads"] = THREADS
                kw[f"{p}_inter_op_num_threads"] = 1
            _ocr = RapidOCR(**kw)
        return _ocr


class Line:
    __slots__ = ("x0", "y0", "x1", "y1", "text")

    def __init__(self, box, text):
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        self.x0, self.x1, self.y0, self.y1 = min(xs), max(xs), min(ys), max(ys)
        self.text = text

    @property
    def h(self):
        return self.y1 - self.y0

    @property
    def cy(self):
        return (self.y0 + self.y1) / 2

    @property
    def cx(self):
        return (self.x0 + self.x1) / 2


def ocr_lines(img: np.ndarray) -> list[Line]:
    return _lines(_get_ocr()(img)[0])


def _lines(res) -> list[Line]:
    return [Line(box, txt) for box, txt, score in (res or []) if float(score) >= 0.5 and str(txt).strip()]


def page_rotation(img: np.ndarray, res) -> int:
    """看文字方向判断这页是不是横着或倒着的，返回要顺时针转多少度才正（0 表示是正的）。
    - 大多数文字行是竖的：横着拍的。识别组件会把竖的行先转成横的再看，方向判断说"正"的是往右倒的（要逆时针转回来），
      说"倒"的是往左倒的（要顺时针转回来）；
    - 文字行是横的，方向判断大多说"倒"：倒着的，转 180 度。
    拿不准时返回 0，照常切。"""
    boxes = [np.array(b, dtype=np.float32) for b, _, _ in (res or [])]
    if len(boxes) < 5:
        return 0
    size = [(float(b[:, 1].max() - b[:, 1].min()), float(b[:, 0].max() - b[:, 0].min())) for b in boxes]
    vert = sum(1 for h, w in size if h > w * 1.5)
    horiz = sum(1 for h, w in size if w > h * 1.5)
    ocr = _get_ocr()
    # 挑最长的几行判断方向（长行最准）
    longest = sorted(range(len(boxes)), key=lambda i: -max(size[i]))[:8]
    try:
        crops = ocr.get_crop_img_list(img, [boxes[i] for i in longest])
        _, cls, _ = ocr.text_cls(crops)
    except Exception:
        return 0
    flipped = sum(1 for label, score in cls if str(label) == "180" and float(score) > 0.8)
    upright = sum(1 for label, score in cls if str(label) == "0" and float(score) > 0.8)
    if vert >= 5 and vert >= len(boxes) * 0.6 and vert > horiz * 2:
        if upright >= len(cls) * 0.75:
            return 270
        if flipped >= len(cls) * 0.75:
            return 90
        return 0
    if horiz >= 5 and flipped >= max(5, len(cls) * 0.75):
        return 180
    return 0


def find_gutter(lines: list[Line], width: int) -> float | None:
    """双栏的中缝位置（像素 x）；单栏返回 None。"""
    if len(lines) < 8:
        return None
    left = min(l.x0 for l in lines)
    right = max(l.x1 for l in lines)
    span = right - left
    if span < width * 0.4:
        return None
    cover = np.zeros(int(right) + 2, np.int32)
    for l in lines:
        if l.x1 - l.x0 < span * 0.6:            # 太宽的（标题）不参与
            cover[int(l.x0):int(l.x1) + 1] += 1
    lo, hi = int(left + span * 0.3), int(left + span * 0.7)
    allow = max(1, int(len(lines) * 0.06))     # 允许少数几行（居中的标题等）横跨中缝
    best, run, best_end = 0, 0, 0
    for x in range(lo, hi):
        if cover[x] <= allow:
            run += 1
            if run > best:
                best, best_end = run, x
        else:
            run = 0
    if best < width * 0.015:
        return None
    gx = best_end - best / 2
    # 两边都要有足够多"像样的"文字行；只有行尾括号、短答案的不算一栏
    hmed = float(np.median([l.h for l in lines]))
    wide = [l for l in lines if l.x1 - l.x0 > hmed * 4]
    n_left = sum(1 for l in wide if l.x1 <= gx)
    n_right = sum(1 for l in wide if l.x0 >= gx)
    return gx if n_left >= 3 and n_right >= 3 else None


def _figures(img: np.ndarray, lines: list[Line], hmed: float) -> list[tuple]:
    """去掉文字后，比文字明显大的笔迹块（插图、表格、图形）。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    colored = None
    if img.ndim == 3:                     # 红笔、蓝笔等彩色笔迹（批改、手写）不算插图
        hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
        colored = ((hsv[:, :, 1] > 60) & (hsv[:, :, 2] < 235)).astype(np.uint8)
        colored = cv2.dilate(colored, np.ones((5, 5), np.uint8))   # 连笔画边缘一起去掉
        bw[colored > 0] = 0
    pad = int(hmed * 0.3)
    for l in lines:
        bw[max(0, int(l.y0) - pad):int(l.y1) + pad, max(0, int(l.x0) - pad):int(l.x1) + pad] = 0
    k = max(3, int(hmed * 0.6))
    bw = cv2.dilate(bw, np.ones((k, k), np.uint8))
    n, _, stats, _ = cv2.connectedComponentsWithStats(bw, connectivity=8)
    out = []
    H, W = gray.shape[:2]
    for i in range(1, n):
        x, y, w, h, area = stats[i]
        if h > hmed * 2.5 and w > hmed * 2.5 and w < W * 0.9 and h < H * 0.6:
            out.append([x + k / 2, y + k / 2, x + w - k / 2, y + h - k / 2])
    # 图上的字母、数字标注（A、B、C、3cm 这类短字）算进插图
    m = hmed * 1.2
    for f in out:
        for l in lines:
            if len(l.text.strip()) <= 4 and f[0] - m <= l.cx <= f[2] + m and f[1] - m <= l.cy <= f[3] + m:
                y0 = l.y0
                for t in lines:          # 标注框碰到上面的正文行时，往下收一点
                    if len(t.text.strip()) > 4 and t.x0 <= l.x1 and l.x0 <= t.x1 and t.y0 < l.y0 < t.y1:
                        y0 = t.y1 + 1
                f[0], f[1], f[2], f[3] = min(f[0], l.x0), min(f[1], y0), max(f[2], l.x1), max(f[3], l.y1)
    # 没被识别出来的标注（单个字母、数字）：图旁边的小块黑色笔迹，不和正文行重叠的，也算进插图
    dark = (cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15) > 0)
    if img.ndim == 3:
        dark &= colored == 0
    long_lines = [l for l in lines if len(l.text.strip()) > 4]
    n2, _, st2, _ = cv2.connectedComponentsWithStats(dark.astype(np.uint8), connectivity=8)
    for f in out:
        for i in range(1, n2):
            x, y, w, h, area = st2[i]
            if h > hmed * 1.5 or w > hmed * 2 or area < 4:
                continue
            if x > f[2] + m or x + w < f[0] - m or y > f[3] + m or y + h < f[1] - m:
                continue
            if any(l.x0 - 2 <= x + w and x <= l.x1 + 2 and l.y0 - 2 <= y + h and y <= l.y1 + 2 for l in long_lines):
                continue
            f[0], f[1], f[2], f[3] = min(f[0], x - 2), min(f[1], y - 2), max(f[2], x + w + 2), max(f[3], y + h + 2)
    return [tuple(f) for f in out]


def _extend_right(img, qs, gx, width, hmed):
    """文字识别常漏掉行尾的填空横线、括号，顺着同一行的笔迹把框往右延伸（不过中缝）。"""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
    ink = bw > 0
    out = []
    gap = int(hmed * 2.5)
    for label, (x0, y0, x1, y1), figs in qs:
        limit = int(gx) if gx is not None and x1 <= gx else width
        cols = ink[int(y0):int(y1), :limit].any(axis=0)
        x = int(x1)
        last = x
        while x < limit:
            if cols[x]:
                last = x
            elif x - last > gap:
                break
            x += 1
        out.append((label, (x0, y0, min(limit, max(x1, last + hmed * 0.3)), y1), figs))
    return out


def group_questions(lines: list[Line], width: int, height: int, figures=None) -> list[tuple[str, tuple, list]]:
    """把文字行分成题，返回 [(题号, (x0, y0, x1, y1), [插图框…])]，像素坐标。题目框包住插图。"""
    if not lines:
        return []
    hmed = float(np.median([l.h for l in lines]))
    gx = find_gutter(lines, width)
    if gx is None:
        cols = [sorted(lines, key=lambda l: l.cy)]
    else:
        cols = [sorted([l for l in lines if l.x1 <= gx], key=lambda l: l.cy),
                sorted([l for l in lines if l.x0 >= gx], key=lambda l: l.cy)]
    any_num = any(NUM_RE.match(l.text) for c in cols for l in c)
    out = []
    for ci, col in enumerate(cols):
        if not col:
            continue
        cleft = min(l.x0 for l in col)
        groups = []          # [label, [lines]]
        cur = None
        prev = None
        for l in col:
            m = NUM_RE.match(l.text)
            near_left = l.x0 <= cleft + hmed * 2.5
            if SECTION_RE.match(l.text) and near_left:
                cur = None                              # 大题标题：分界，本身不算题
            elif any_num and m and near_left and not SUB_RE.match(l.text):
                cur = [m.group(1), [l]]
                groups.append(cur)
            elif not any_num and (cur is None or (prev is not None and l.y0 - prev.y1 > hmed * 1.6)):
                cur = [str(len(groups) + 1), [l]]
                groups.append(cur)
            elif cur is not None:
                cur[1].append(l)
            prev = l
        boxes = []
        for label, ls in groups:
            boxes.append([label, [min(l.x0 for l in ls), min(l.y0 for l in ls),
                                  max(l.x1 for l in ls), max(l.y1 for l in ls)], []])
        # 插图归到所在位置的题：图的中心落在这题开始到下一题开始之间。
        # 图紧挨着题目文字（不超过两行字的距离）：题目框把图包进去；离得远（中间可能有别的内容）：
        # 题目框只框文字，插图单独一个框记在这道题下（识别时拼在一起）
        text = [list(b) for _, b, _ in boxes]
        for fx0, fy0, fx1, fy1 in figures or []:
            fcx, fcy = (fx0 + fx1) / 2, (fy0 + fy1) / 2
            if gx is not None and ((ci == 0) != (fcx < gx)):
                continue
            for i, (_, b, figs) in enumerate(boxes):
                nxt = boxes[i + 1][1][1] if i + 1 < len(boxes) else height
                if b[1] <= fcy < nxt:
                    t = text[i]
                    gap = max(fx0 - t[2], t[0] - fx1, fy0 - t[3], t[1] - fy1, 0)
                    if gap <= hmed * 2:
                        b[0], b[1], b[2], b[3] = min(b[0], fx0), min(b[1], fy0), max(b[2], fx1), max(b[3], fy1)
                    figs.append((fx0, fy0, fx1, fy1))
                    break
        # 四周留一点边，不压到下一题
        pad = hmed * 0.5
        for i, (label, b, figs) in enumerate(boxes):
            nxt = boxes[i + 1][1][1] - 2 if i + 1 < len(boxes) else height
            b[0], b[1] = max(0, b[0] - pad), max(0, b[1] - pad)
            b[2], b[3] = min(width, b[2] + pad), min(nxt, b[3] + pad)
            out.append((label, tuple(b), figs))
    return out


@register
class LocalEngine(Engine):
    name = "local"
    label = "本地切题"
    min_interval = 0

    def configured(self) -> tuple[bool, str]:
        try:
            import rapidocr_onnxruntime  # noqa: F401
        except ImportError:
            return False, "本地文字识别组件没装好（rapidocr-onnxruntime）"
        return True, ""

    def split(self, image: bytes, width: int, height: int, scan: bool = True,
              check_rotation: bool = False) -> list[SplitQuestion]:
        img = cv2.imdecode(np.frombuffer(image, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            raise SplitError("图片打不开")
        h0, w0 = img.shape[:2]
        s = min(1.0, MAX_EDGE / max(h0, w0))
        if s < 1:
            img = cv2.resize(img, (round(w0 * s), round(h0 * s)), interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]
        res = _get_ocr()(img)[0]
        if check_rotation:
            deg = page_rotation(img, res)
            if deg:
                raise SplitError("这一页是横着或倒着的", kind="rotate", deg=deg)
        lines = _lines(res)
        if not lines:
            return []
        hmed = float(np.median([l.h for l in lines]))
        qs = group_questions(lines, w, h, _figures(img, lines, hmed))
        qs = _extend_right(img, qs, find_gutter(lines, w), w, hmed)
        out = []
        for label, (x0, y0, x1, y1), figs in qs:
            r = (x0 / w, y0 / h, (x1 - x0) / w, (y1 - y0) / h)
            if r[2] > 0.01 and r[3] > 0.005:
                fr = [(fx0 / w, fy0 / h, (fx1 - fx0) / w, (fy1 - fy0) / h) for fx0, fy0, fx1, fy1 in figs]
                out.append(SplitQuestion(label=label, rects=[r], figures=[f for f in fr if f[2] > 0.01 and f[3] > 0.005]))
        return out


if __name__ == "__main__":
    # 设置页"测试本地切题"用：从标准输入读图片，输出切出的题数
    import sys
    data = sys.stdin.buffer.read()
    print(len(LocalEngine().split(data, int(sys.argv[1]), int(sys.argv[2]))))
