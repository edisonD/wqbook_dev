"""阿里云「试卷切题识别」RecognizeEduPaperCut。

文档：https://help.aliyun.com/zh/ocr/developer-reference/api-ocr-api-2021-07-07-recognizeedupapercut
- 签名用阿里云 V3（ACS3-HMAC-SHA256），自己实现，不引入阿里云整套 SDK
- 图片放在请求体里（二进制），不支持 PDF
- 返回的 Data 文档里写成字符串，示例里又是对象，两种都兼容
- 题目坐标：subject_list[].content_list_info[].pos 为四个点；没有时用 prism_wordsInfo 的文字块合并
"""
import hashlib
import hmac
import json
import time
import urllib.parse
import uuid
from datetime import datetime, timezone

from ..core import secrets
from .base import Engine, SplitError, SplitQuestion, http, log_call, norm_rect, parse_json, register

HOST = "ocr-api.cn-hangzhou.aliyuncs.com"
ACTION = "RecognizeEduPaperCut"
VERSION = "2021-07-07"
RETRY_CODES = ("Throttling", "ServiceUnavailable", "InternalError")


def _pct(s: str) -> str:
    return urllib.parse.quote(s, safe="-_.~")


def sign_request(ak: str, sk: str, method: str, host: str, query: dict, body: bytes, headers: dict) -> dict:
    """按阿里云 V3 规则签名，返回要附加的请求头（含 Authorization）。"""
    payload_hash = hashlib.sha256(body).hexdigest()
    h = {k.lower(): str(v).strip() for k, v in headers.items()}
    h["host"] = host
    h["x-acs-content-sha256"] = payload_hash
    signed = sorted(k for k in h if k == "host" or k == "content-type" or k.startswith("x-acs-"))
    canonical_headers = "".join(f"{k}:{h[k]}\n" for k in signed)
    signed_headers = ";".join(signed)
    canonical_query = "&".join(f"{_pct(k)}={_pct(str(v))}" for k, v in sorted(query.items()))
    canonical_request = "\n".join([method, "/", canonical_query, canonical_headers, signed_headers, payload_hash])
    string_to_sign = "ACS3-HMAC-SHA256\n" + hashlib.sha256(canonical_request.encode()).hexdigest()
    signature = hmac.new(sk.encode(), string_to_sign.encode(), hashlib.sha256).hexdigest()
    h["authorization"] = (f"ACS3-HMAC-SHA256 Credential={ak},SignedHeaders={signed_headers},"
                          f"Signature={signature}")
    return h


def _bbox(points) -> tuple[float, float, float, float] | None:
    try:
        xs = [float(p["x"]) for p in points]
        ys = [float(p["y"]) for p in points]
    except (TypeError, KeyError, ValueError):
        return None
    if not xs:
        return None
    return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)


def parse_result(d: dict, iw: int, ih: int) -> list[SplitQuestion]:
    data = d.get("Data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except json.JSONDecodeError:
            raise SplitError("阿里云返回的结果格式不对")
    if not isinstance(data, dict):
        return []
    pages = data.get("page_list") or [data]
    out = []
    n = 0
    for page in pages:
        # 返回的坐标基于哪张图：有原图尺寸并且和我们发的图一致，就按我们的尺寸换算
        pw = page.get("orgWidth") or page.get("width") or iw
        ph = page.get("orgHeight") or page.get("height") or ih
        for subj in page.get("subject_list") or []:
            n += 1
            rects = []
            for blk in subj.get("content_list_info") or []:
                b = _bbox(blk.get("pos"))
                if b:
                    r = norm_rect(*b, pw, ph)
                    if r:
                        rects.append(r)
            if not rects:
                boxes = [_bbox(w.get("pos")) for w in subj.get("prism_wordsInfo") or []]
                boxes = [b for b in boxes if b]
                if boxes:
                    x0 = min(b[0] for b in boxes)
                    y0 = min(b[1] for b in boxes)
                    x1 = max(b[0] + b[2] for b in boxes)
                    y1 = max(b[1] + b[3] for b in boxes)
                    r = norm_rect(x0, y0, x1 - x0, y1 - y0, pw, ph)
                    if r:
                        rects.append(r)
            if rects:
                ids = subj.get("ids")
                out.append(SplitQuestion(label=str(ids[0] if isinstance(ids, list) and ids else n), rects=rects))
    return out


@register
class AliyunEngine(Engine):
    name = "aliyun"
    label = "阿里云 试卷切题"
    min_interval = 0.5

    def _keys(self) -> tuple[str, str]:
        return secrets.get("aliyun.access_key_id"), secrets.get("aliyun.access_key_secret")

    def configured(self) -> tuple[bool, str]:
        ak, sk = self._keys()
        if not ak or not sk:
            return False, "还没有填写阿里云的 AccessKey ID 和 Secret"
        return True, ""

    def split(self, image: bytes, width: int, height: int, scan: bool = True) -> list[SplitQuestion]:
        ok, msg = self.configured()
        if not ok:
            raise SplitError(msg, kind="setup")
        ak, sk = self._keys()
        query = {"CutType": "question", "ImageType": "scan" if scan else "photo",
                 "Subject": "default", "OutputOricoord": "true"}
        for attempt in range(3):
            headers = {
                "content-type": "application/octet-stream",
                "x-acs-action": ACTION,
                "x-acs-version": VERSION,
                "x-acs-date": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "x-acs-signature-nonce": uuid.uuid4().hex,
            }
            signed = sign_request(ak, sk, "POST", HOST, query, image, headers)
            url = f"https://{HOST}/?" + "&".join(f"{_pct(k)}={_pct(v)}" for k, v in sorted(query.items()))
            self.wait_turn()
            t0 = time.monotonic()
            status, raw = http("POST", url, image, signed, timeout=60)
            ms = int((time.monotonic() - t0) * 1000)
            d = parse_json(raw)
            code = str(d.get("Code") or "")
            ok = status == 200 and not code
            log_call("aliyun.split", ok, ms, f"切题 图片 {width}x{height}，{len(image) // 1024}KB",
                     raw.decode("utf-8", "replace"))
            if ok:
                return parse_result(d, width, height)
            if any(code.startswith(c) for c in RETRY_CODES):
                time.sleep(1.5 * (attempt + 1))
                continue
            msg = d.get("Message") or f"HTTP {status}"
            low = code.lower()
            if any(k in low for k in ("arrear", "overdue", "quota", "exceeded.free", "notopen", "notpurchase",
                                      "notactivated", "noservice")):
                raise SplitError(f"阿里云切题额度用完或服务没开通：{msg}（{code}）", kind="quota")
            if any(k in low for k in ("accesskey", "signature", "forbidden", "nopermission", "unauthorized")):
                raise SplitError(f"阿里云密钥或权限有问题：{msg}（{code}）", kind="setup")
            raise SplitError(f"阿里云切题失败：{msg}（{code or status}）")
        raise SplitError("阿里云切题多次重试仍失败（多半是限流），请稍后再试", retry=True, kind="busy")
