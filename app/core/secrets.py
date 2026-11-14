"""密钥：存在 data/secrets.yaml，不进数据库，任何备份都不包含它。

- 网页上只能写、不能读：对外只给"是否已配置"和末尾 4 位
- 也可以直接编辑 yaml 文件，格式见 KEYS
- 写文件先写临时文件再改名，权限只给属主读写
"""
import os
import threading
from pathlib import Path

import yaml

from .. import config
from .files import atomic_write

SECRETS_FILE = config.DATA_DIR / "secrets.yaml"

# 允许保存的密钥（键 -> 显示名）。不在这里的键一律拒绝
KEYS = {
    "baidu.api_key": "百度 API Key",
    "baidu.secret_key": "百度 Secret Key",
    "aliyun.access_key_id": "阿里云 AccessKey ID",
    "aliyun.access_key_secret": "阿里云 AccessKey Secret",
    "deepseek.api_key": "DeepSeek API Key",
    "zhipu.api_key": "智谱 API Key",
    "qwen.api_key": "通义千问（百炼）API Key",
    "custom.api_key": "自定义接口 API Key",
}

_lock = threading.Lock()


def _path() -> Path:
    return config.DATA_DIR / "secrets.yaml"


def _load() -> dict:
    p = _path()
    if not p.exists():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    # 文件里是嵌套格式（baidu: {api_key: ...}），内部统一成 "baidu.api_key"
    flat = {}
    for group, items in data.items():
        if isinstance(items, dict):
            for k, v in items.items():
                if v not in (None, ""):
                    flat[f"{group}.{k}"] = str(v).strip()
    return flat


def _save(flat: dict) -> None:
    nested: dict = {}
    for key, v in sorted(flat.items()):
        group, k = key.split(".", 1)
        nested.setdefault(group, {})[k] = v
    text = "# 错题本的密钥文件。不要发给别人，备份时也不会包含它\n" + \
        yaml.safe_dump(nested, allow_unicode=True, sort_keys=True)
    p = _path()
    atomic_write(p, text.encode("utf-8"))
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def get(key: str) -> str:
    return _load().get(key, "")


def set_value(key: str, value: str) -> None:
    if key not in KEYS:
        raise KeyError(key)
    value = (value or "").strip()
    if len(value) > 500 or any(c in value for c in "\r\n"):
        raise ValueError("密钥格式不对")
    with _lock:
        flat = _load()
        if value:
            flat[key] = value
        else:
            flat.pop(key, None)
        _save(flat)


def mask(value: str) -> str:
    if not value:
        return ""
    return "····" + value[-4:] if len(value) > 8 else "····"


def describe() -> list[dict]:
    flat = _load()
    return [{"key": k, "label": label, "configured": bool(flat.get(k)), "hint": mask(flat.get(k, ""))}
            for k, label in KEYS.items()]


def redact(text: str) -> str:
    """把文本里出现的所有密钥替换成 ***，写日志前用。"""
    for v in _load().values():
        if v and len(v) >= 6:
            text = text.replace(v, "***")
    return text
