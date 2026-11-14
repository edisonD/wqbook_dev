"""框的几何换算：旋转、原图与矫正图之间的对应。

坐标约定：像素坐标按连续区间 [0, 宽] x [0, 高]；框用相对坐标 (x, y, w, h)，都在 0~1 之间。
"""
import numpy as np


def rot_matrix(deg: int, w: float, h: float) -> np.ndarray:
    """顺时针旋转 deg 度后，旧坐标 -> 新坐标 的矩阵。图片尺寸为 (w, h)。"""
    deg %= 360
    if deg == 90:
        return np.array([[0, -1, h], [1, 0, 0], [0, 0, 1]], dtype=np.float64)
    if deg == 180:
        return np.array([[-1, 0, w], [0, -1, h], [0, 0, 1]], dtype=np.float64)
    if deg == 270:
        return np.array([[0, 1, 0], [-1, 0, w], [0, 0, 1]], dtype=np.float64)
    return np.eye(3)


def rotate_norm_box(x: float, y: float, w: float, h: float, deg: int) -> tuple[float, float, float, float]:
    deg %= 360
    if deg == 90:
        return 1 - y - h, x, h, w
    if deg == 180:
        return 1 - x - w, 1 - y - h, w, h
    if deg == 270:
        return y, 1 - x - w, h, w
    return x, y, w, h


def map_rect(m: np.ndarray, x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    """把像素矩形的四个角用矩阵变换，返回外接矩形。"""
    pts = np.array([[x, y, 1], [x + w, y, 1], [x + w, y + h, 1], [x, y + h, 1]], dtype=np.float64).T
    q = m @ pts
    q = q[:2] / q[2]
    x0, y0 = q[0].min(), q[1].min()
    return float(x0), float(y0), float(q[0].max() - x0), float(q[1].max() - y0)


def clamp_box(x: float, y: float, w: float, h: float) -> tuple[float, float, float, float]:
    x0, y0 = max(0.0, min(1.0, x)), max(0.0, min(1.0, y))
    x1, y1 = max(0.0, min(1.0, x + w)), max(0.0, min(1.0, y + h))
    return x0, y0, x1 - x0, y1 - y0


def fixed_box_to_raw(geom: dict, box: tuple[float, float, float, float]) -> tuple[float, float, float, float] | None:
    """矫正图上的相对坐标框 -> 原图上的相对坐标框（外接矩形）。没有对应关系时返回 None。"""
    try:
        fw, fh = geom["fixed_size"]
        rw, rh = geom["raw_size"]
        inv = np.linalg.inv(np.array(geom["raw_to_fixed"], dtype=np.float64))
    except (KeyError, TypeError, ValueError, np.linalg.LinAlgError):
        return None
    x, y, w, h = box
    rx, ry, rw_, rh_ = map_rect(inv, x * fw, y * fh, w * fw, h * fh)
    return clamp_box(rx / rw, ry / rh, rw_ / rw, rh_ / rh)


def raw_box_to_fixed(geom: dict, box: tuple[float, float, float, float]) -> tuple[float, float, float, float] | None:
    """原图上的相对坐标框 -> 矫正图上的相对坐标框（外接矩形）。"""
    try:
        fw, fh = geom["fixed_size"]
        rw, rh = geom["raw_size"]
        m = np.array(geom["raw_to_fixed"], dtype=np.float64)
    except (KeyError, TypeError, ValueError):
        return None
    x, y, w, h = box
    fx, fy, fw_, fh_ = map_rect(m, x * rw, y * rh, w * rw, h * rh)
    return clamp_box(fx / fw, fy / fh, fw_ / fw, fh_ / fh)


def rotate_geom(geom: dict, deg: int) -> dict:
    """原图和矫正图都顺时针转 deg 度后，更新它们之间的对应关系。"""
    if not geom or "raw_to_fixed" not in geom:
        return geom
    rw, rh = geom["raw_size"]
    fw, fh = geom["fixed_size"]
    m = np.array(geom["raw_to_fixed"], dtype=np.float64)
    r_raw, r_fix = rot_matrix(deg, rw, rh), rot_matrix(deg, fw, fh)
    m2 = r_fix @ m @ np.linalg.inv(r_raw)
    swap = deg % 180 == 90
    return {
        "raw_size": [rh, rw] if swap else [rw, rh],
        "fixed_size": [fh, fw] if swap else [fw, fh],
        "raw_to_fixed": m2.tolist(),
    }


def reading_order(boxes: list) -> list:
    """框按阅读顺序排：先分行，行内从左到右，行从上到下。
    分行看框的上边：上边相差不到（两个框里较矮那个）一半高度的算同一行。这样同一行的几个选项图
    （A、B、C）上边高低不齐也不会排乱；题干旁边那张高高的图上边更靠上，单独一行排在选项图前面。
    boxes 里每个都有 x、y、w、h。跨页合并的题（框带 _piece）：先按段，段里再按上面的规则。"""
    from ..services.joins import piece
    ks = sorted({piece(b) for b in boxes})
    if len(ks) > 1:
        return [b for k in ks for b in reading_order([x for x in boxes if piece(x) == k])]
    rows: list[list] = []
    for b in sorted(boxes, key=lambda b: b["y"]):
        for row in rows:
            if abs(b["y"] - row[0]["y"]) <= 0.5 * min(b["h"], min(r["h"] for r in row)):
                row.append(b)
                break
        else:
            rows.append([b])
    return [b for row in rows for b in sorted(row, key=lambda r: r["x"])]
