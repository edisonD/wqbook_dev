"""百度「试卷切题与识别（多模态）」，只切题（only_split=true）。

文档：https://cloud.baidu.com/doc/OCR/s/Cmn8k7ihq
- 鉴权：API Key + Secret Key 换 access_token（有效期约 30 天，缓存起来）
- 文档里的字段名前后不一致（qus_id/que_id、qus_words/question_words、Success/success、
  错误码有时是字符串），解析时都兼容
- 文档说只切题是同步返回，但没写清楚结果放在哪一层；如果只拿到 task_id，就按异步方式轮询
"""
import base64
import hashlib
import json
import time
import urllib.parse

from ..core import secrets, settings
from .base import Engine, SplitError, SplitQuestion, http, log_call, norm_rect, parse_json, register

TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
CREATE_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/paper_cut_edu_vlm/create_task"
RESULT_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/paper_cut_edu_vlm/get_result"
TOKEN_KEY = "_baidu.token"

# 百度常见错误码
TOKEN_ERRORS = {110, 111}          # 令牌无效、过期
RETRY_ERRORS = {4, 18, 282000}     # 集群超限、QPS 超限、服务内部错误
QUOTA_ERRORS = {17, 19}            # 每日额度、总额度用完
SETUP_ERRORS = {6, 14, 100}        # 没有接口权限、应用权限不对、参数里令牌无效


def _code(d: dict) -> int:
    try:
        return int(d.get("error_code") or 0)
    except (TypeError, ValueError):
        return -1


def _find(d, key):
    """在嵌套结构里找第一个名为 key 的字段。"""
    if isinstance(d, dict):
        if key in d:
            return d[key]
        for v in d.values():
            r = _find(v, key)
            if r is not None:
                return r
    elif isinstance(d, list):
        for v in d:
            r = _find(v, key)
            if r is not None:
                return r
    return None


def _corners(xs, ys, iw, ih):
    x1, y1 = min(xs), min(ys)
    return norm_rect(x1, y1, max(xs) - x1, max(ys) - y1, iw, ih)


def _rects(items, iw, ih) -> list:
    """支持几种写法：
    {"coordinate": [x1, y1, x2, y2], "score": ..}（实际返回，左上角和右下角）
    {"coordinate": [x1, y1, x2, y2, x3, y3, x4, y4]} 或 {"points": [{x,y}×4]}（四个角）
    {"x"/"left", "y"/"top", "w"/"width", "h"/"height"}（文档示例）
    [x, y, w, h]"""
    out = []
    for it in items or []:
        r = None
        try:
            if isinstance(it, dict):
                c = it.get("coordinate", it.get("coord"))
                pts = it.get("points") or it.get("vertexes_location")
                if isinstance(c, (list, tuple)) and len(c) == 4:
                    r = _corners([c[0], c[2]], [c[1], c[3]], iw, ih)
                elif isinstance(c, (list, tuple)) and len(c) == 8:
                    r = _corners(c[0::2], c[1::2], iw, ih)
                elif isinstance(pts, list) and pts and isinstance(pts[0], dict):
                    r = _corners([p["x"] for p in pts], [p["y"] for p in pts], iw, ih)
                else:
                    r = norm_rect(it.get("x", it.get("left")), it.get("y", it.get("top")),
                                  it.get("w", it.get("width")), it.get("h", it.get("height")), iw, ih)
            elif isinstance(it, (list, tuple)) and len(it) == 4:
                r = norm_rect(*it, iw, ih)
        except (TypeError, ValueError, KeyError):
            r = None
        if r:
            out.append(r)
    return out


def parse_result(data: dict, iw: int, ih: int) -> list[SplitQuestion] | None:
    """从返回内容里取出题目框。没找到 qus_result 时返回 None（说明还要轮询）。"""
    items = _find(data, "qus_result")
    if items is None:
        return None
    out = []
    for i, q in enumerate(items):
        loc = q.get("location") or {}
        label = q.get("qus_id", q.get("que_id", i + 1))
        sq = SplitQuestion(label=str(label), rects=_rects(loc.get("qus_location"), iw, ih),
                           figures=_rects(loc.get("pic_location"), iw, ih),
                           answers=_rects(loc.get("ans_location"), iw, ih))
        if sq.rects:
            out.append(sq)
    return out


@register
class BaiduEngine(Engine):
    name = "baidu"
    label = "百度 试卷切题"
    min_interval = 0.6        # 文档：提交接口 QPS 为 2

    def _keys(self) -> tuple[str, str]:
        return secrets.get("baidu.api_key"), secrets.get("baidu.secret_key")

    def configured(self) -> tuple[bool, str]:
        ak, sk = self._keys()
        if not ak or not sk:
            return False, "还没有填写百度的 API Key 和 Secret Key"
        return True, ""

    # ---- 令牌 ----
    def _token(self, force: bool = False) -> str:
        ak, sk = self._keys()
        key_id = hashlib.sha256((ak + sk).encode()).hexdigest()[:16]
        if self.conn is not None and not force:
            cached = settings.get_internal(self.conn, TOKEN_KEY)
            if cached and cached.get("key_id") == key_id and cached.get("expires_at", 0) > time.time() + 3600:
                return cached["token"]
        q = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": ak, "client_secret": sk})
        t0 = time.monotonic()
        status, body = http("POST", f"{TOKEN_URL}?{q}", b"", {"Content-Type": "application/json"})
        ms = int((time.monotonic() - t0) * 1000)
        d = parse_json(body)
        tok = d.get("access_token")
        log_call("baidu.token", bool(tok), ms, "获取 access_token",
                 json.dumps({k: v for k, v in d.items() if k != "access_token"}, ensure_ascii=False))
        if not tok:
            msg = d.get("error_description") or d.get("error") or f"HTTP {status}"
            raise SplitError(f"百度密钥验证失败：{msg}。请检查 API Key 和 Secret Key", kind="setup")
        if self.conn is not None:
            settings.set_internal(self.conn, TOKEN_KEY, {
                "token": tok, "key_id": key_id, "expires_at": time.time() + int(d.get("expires_in", 2592000))})
        return tok

    def _post(self, url: str, payload: dict, desc: str) -> dict:
        body = json.dumps(payload).encode()
        for attempt in range(4):
            token = self._token(force=attempt > 0 and self._token_bad)
            self._token_bad = False
            self.wait_turn()
            t0 = time.monotonic()
            status, raw = http("POST", f"{url}?access_token={token}", body,
                               {"Content-Type": "application/json", "Accept": "application/json"}, timeout=60)
            ms = int((time.monotonic() - t0) * 1000)
            text = raw.decode("utf-8", "replace")
            d = parse_json(raw)
            code = _code(d)
            log_call("baidu.split", code == 0 and status == 200, ms, desc, text)
            if code == 0 and status == 200:
                return d
            if code in TOKEN_ERRORS:
                self._token_bad = True
                continue
            if code in RETRY_ERRORS:
                time.sleep(1.5 * (attempt + 1))
                continue
            msg = d.get("error_msg") or f"HTTP {status}"
            if code in QUOTA_ERRORS:
                raise SplitError(f"百度切题额度已用完（{msg}）", kind="quota")
            if code in SETUP_ERRORS:
                raise SplitError(f"百度切题没有权限：{msg}（错误码 {code}），请检查应用里是否勾选了试卷切题识别（多模态）",
                                 kind="setup")
            raise SplitError(f"百度切题失败：{msg}（错误码 {code}）")
        raise SplitError("百度切题多次重试仍失败（多半是限流），请稍后再试", retry=True, kind="busy")

    def split(self, image: bytes, width: int, height: int, scan: bool = True) -> list[SplitQuestion]:
        ok, msg = self.configured()
        if not ok:
            raise SplitError(msg, kind="setup")
        self._token_bad = False
        payload = {"image": base64.b64encode(image).decode(), "only_split": True, "scene_type": "paper"}
        desc = f"切题 图片 {width}x{height}，{len(image) // 1024}KB"
        d = self._post(CREATE_URL, payload, desc)
        res = parse_result(d, width, height)
        if res is not None:
            return res
        task_id = _find(d, "task_id")
        if not task_id:
            raise SplitError("百度切题返回里既没有结果也没有任务号")
        # 按异步方式轮询结果
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            time.sleep(2)
            r = self._post(RESULT_URL, {"task_id": task_id}, f"取结果 {task_id}")
            status = str(_find(r, "status") or "").lower()
            if status == "failed":
                raise SplitError(f"百度切题失败：{_find(r, 'error_msg') or '任务失败'}")
            if status == "success":
                res = parse_result(r, width, height)
                return res or []
        raise SplitError("百度切题等待超时", retry=True)
