"""调用 OpenAI 兼容的识图大模型接口（chat/completions，图片用 base64 内嵌）。"""
import base64
import json
import socket
import time
import urllib.error
import urllib.request

from ..core import secrets, settings
from ..split.base import log_call

# 关掉"深度思考"：识别和挂知识点不需要，开着又慢又贵，还会把回复长度用光导致内容为空
NO_THINKING = {
    "deepseek": {"thinking": {"type": "disabled"}},
    "zhipu": {"thinking": {"type": "disabled"}},
    "qwen": {"enable_thinking": False},
}

# 预设：地址、密钥项、说明。模型名在设置里（recog.<name>.model），可改
PRESETS = {
    "deepseek": {"label": "DeepSeek", "base_url": "https://api.deepseek.com", "key": "deepseek.api_key",
                 "hint": "DeepSeek 开放平台 → API keys 创建。识图用 deepseek-flash（V4.1 Flash）"},
    "zhipu": {"label": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/paas/v4", "key": "zhipu.api_key",
              "hint": "智谱开放平台（bigmodel.cn）→ API Keys 创建。GLM-4.6V-Flash 标称免费"},
    "qwen": {"label": "通义千问（百炼）", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
             "key": "qwen.api_key", "hint": "阿里云百炼 → API-KEY 创建。建议在百炼里打开“免费额度用完即停”"},
    "ollama": {"label": "本地 Ollama", "base_url": None, "key": None,
               "hint": "NAS 上自己跑的模型，不联网、不花钱，但比较慢"},
    "custom": {"label": "自定义接口", "base_url": None, "key": "custom.api_key",
               "hint": "其他 OpenAI 兼容、支持图片的接口"},
}


class LLMError(Exception):
    """给用户看的错误。kind：setup 没配好/密钥不对；quota 额度或欠费；busy 限流；network 连不上；other。"""

    def __init__(self, msg: str, kind: str = "other"):
        super().__init__(msg)
        self.kind = kind


def config_of(conn, name: str) -> dict:
    p = PRESETS.get(name)
    if p is None:
        raise LLMError(f"未知的模型：{name}", "setup")
    base = p["base_url"] or settings.get(conn, f"recog.{name}.base_url")
    model = settings.get(conn, f"recog.{name}.model")
    key = secrets.get(p["key"]) if p["key"] else ""
    return {"name": name, "label": p["label"], "base_url": (base or "").rstrip("/"), "model": model or "",
            "key": key, "need_key": bool(p["key"]) and name != "custom"}


def configured(conn, name: str) -> tuple[bool, str]:
    c = config_of(conn, name)
    if not c["base_url"]:
        return False, f"{c['label']}还没填接口地址"
    if not c["model"]:
        return False, f"{c['label']}还没填模型名"
    if c["need_key"] and not c["key"]:
        return False, f"还没有填写{c['label']}的 API Key"
    return True, ""


def _post(url: str, body: bytes, headers: dict, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
        raise LLMError(f"连不上模型接口：{getattr(e, 'reason', e)}", "network")


def chat_image(conn, name: str, system: str, user: str, image: bytes, max_tokens: int = 2000,
               timeout: float = 120) -> tuple[str, str]:
    """发一张图和一段文字，返回 (回复文字, 模型名)。"""
    data_url = "data:image/jpeg;base64," + base64.b64encode(image).decode()
    content = [{"type": "image_url", "image_url": {"url": data_url}}, {"type": "text", "text": user}]
    return _chat(conn, name, system, content, max_tokens, timeout, f"识别 图片 {len(image) // 1024}KB")


def chat_text(conn, name: str, system: str, user: str, max_tokens: int = 1500,
              timeout: float = 90, desc: str = "文字") -> tuple[str, str]:
    """只发文字（挂知识点用），返回 (回复文字, 模型名)。"""
    return _chat(conn, name, system, user, max_tokens, timeout, f"{desc} {len(user)} 字")


def _chat(conn, name, system, content, max_tokens, timeout, desc) -> tuple[str, str]:
    ok, msg = configured(conn, name)
    if not ok:
        raise LLMError(msg, "setup")
    c = config_of(conn, name)
    payload = {
        "model": c["model"],
        "temperature": 0,
        "max_tokens": max_tokens,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
        **NO_THINKING.get(name, {}),
    }
    body = json.dumps(payload, ensure_ascii=False).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if c["key"]:
        headers["Authorization"] = f"Bearer {c['key']}"
    url = c["base_url"] + "/chat/completions"
    desc = f"{desc} · {c['model']}"
    for attempt in range(3):
        t0 = time.monotonic()
        status, raw = _post(url, body, headers, timeout)
        ms = int((time.monotonic() - t0) * 1000)
        text = raw.decode("utf-8", "replace")
        try:
            d = json.loads(text)
        except Exception:
            d = {}
        content = None
        try:
            content = d["choices"][0]["message"]["content"]
            if isinstance(content, list):          # 个别接口返回分段内容
                content = "".join(x.get("text", "") for x in content if isinstance(x, dict))
        except (KeyError, IndexError, TypeError):
            content = None
        ok = status == 200 and isinstance(content, str) and content.strip() != ""
        log_call(f"llm.{name}", ok, ms, desc, text)
        if status == 200 and isinstance(content, str) and not content.strip():
            reason = (d.get("choices") or [{}])[0].get("finish_reason")
            raise LLMError(f"{c['label']}回复是空的" + ("（长度用完了，可能开着深度思考）" if reason == "length" else ""),
                           "other")
        if ok:
            return content, d.get("model") or c["model"]
        err = d.get("error") if isinstance(d.get("error"), dict) else {}
        emsg = err.get("message") or d.get("message") or f"HTTP {status}"
        if status in (429, 500, 502, 503, 504) and attempt < 2:
            time.sleep(2 * (attempt + 1))
            continue
        if status in (401, 403):
            raise LLMError(f"{c['label']}密钥或权限有问题：{emsg}", "setup")
        if status == 402 or "balance" in emsg.lower() or "quota" in emsg.lower() or "余额" in emsg or "额度" in emsg:
            raise LLMError(f"{c['label']}余额或额度不足：{emsg}", "quota")
        if status == 429:
            raise LLMError(f"{c['label']}一直限流：{emsg}", "busy")
        if status == 404:
            raise LLMError(f"{c['label']}找不到模型或接口：{emsg}（模型名 {c['model']}）", "setup")
        raise LLMError(f"{c['label']}调用失败：{emsg}", "other")
    raise LLMError(f"{c['label']}多次重试仍失败", "busy")
