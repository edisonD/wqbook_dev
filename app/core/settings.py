"""设置：默认值写在代码里，数据库只存用户改过的项。
以后改默认值，没改过这一项的用户自动用上新默认值。"""
import json
import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .timeutil import now_iso


@dataclass
class Setting:
    key: str
    label: str
    group: str
    type: str                  # int / bool / str / choice
    default: Any
    help: str = ""
    min: int | None = None
    max: int | None = None
    choices: list[tuple[str, str]] = field(default_factory=list)   # (值, 显示名)
    danger: bool = False       # 修改时需要输入密码
    unit: str = ""


REGISTRY: dict[str, Setting] = {}


def _reg(s: Setting) -> None:
    REGISTRY[s.key] = s


_reg(Setting("tasks.concurrency", "同时运行的后台任务数", "system", "int", 1,
             help="识别等任务同时跑几个。NAS 上建议 1~2", min=1, max=4))
_reg(Setting("tasks.default_timeout", "单个任务超时", "system", "int", 600,
             help="超过这个时间未完成就终止", min=30, max=7200, unit="秒"))
_reg(Setting("tasks.keep_days", "任务记录保留", "system", "int", 30,
             help="已完成、已失败的任务记录保留多少天", min=1, max=365, unit="天"))
_reg(Setting("trash.keep_days", "回收站清理天数", "system", "int", 7,
             help="回收站里“清理 N 天前删除的”按钮用这个天数。不会自动删除，点按钮才删", min=1, max=365, unit="天"))
_reg(Setting("import.max_file_mb", "单个文件大小上限", "import", "int", 30,
             help="超过这个大小的文件不接收", min=1, max=200, unit="MB"))
_reg(Setting("import.max_pages", "每批最多页数", "import", "int", 50,
             help="一次上传的所有图片和 PDF 页数合计", min=1, max=500, unit="页"))
_reg(Setting("import.use_fixed", "上传时自动矫正", "image", "bool", False,
             help="打开后，上传时就生成自动拉正、去阴影的矫正图，切题、打印默认用它（每页多花零点几秒、多占一份硬盘）。"
                  "关着时只存原图；哪页拍歪了，在上传记录里点开那一页，点“生成矫正图”再“用矫正图”。原图一直保留"))
_reg(Setting("import.confirm_pdf_pages", "PDF 超过多少页先确认", "import", "int", 20,
             help="防止误传一整本书，超过时先暂停，确认后再处理", min=1, max=500, unit="页"))
_reg(Setting("split.baidu", "用百度切题", "split", "bool", False,
             help="外部接口，切得更准。打开后先用百度，额度用完、出错或到了每月上限，自动改用本地切题"))
_reg(Setting("split.baidu_monthly", "百度每月最多调用", "split", "int", 200,
             help="wqbook 自己计数，到了就不再调用，防止超出免费额度。0 表示不限", min=0, max=100000, unit="次"))
_reg(Setting("split.aliyun", "用阿里云切题", "split", "bool", False,
             help="外部接口。注意阿里云超出免费额度后会自动按次扣费"))
_reg(Setting("split.aliyun_monthly", "阿里云每月最多调用", "split", "int", 200,
             help="阿里云每月送 200 次，建议不要调高。0 表示不限", min=0, max=100000, unit="次"))
_reg(Setting("split.auto", "上传后自动切题", "split", "bool", True,
             help="关掉就是“先不切题”：上传后可以点“切题”用切题模型，也可以点“自己框选”直接画框。"
                  "一页二三十道小题（口算等）切题更快，切完再调；题少的页自己框更快"))
_reg(Setting("recog.provider", "识别用的模型", "recog", "choice", "deepseek",
             help="把题目截图发给它，认出题目文字、题型和学科",
             choices=[("deepseek", "DeepSeek"), ("zhipu", "智谱 GLM"), ("qwen", "通义千问（百炼）"),
                      ("ollama", "本地 Ollama"), ("custom", "自定义接口")]))
_reg(Setting("recog.fallback", "备用模型", "recog", "choice", "none",
             help="上面那个失败（额度、密钥、连不上）时改用这个",
             choices=[("none", "不用"), ("deepseek", "DeepSeek"), ("zhipu", "智谱 GLM"), ("qwen", "通义千问（百炼）"),
                      ("ollama", "本地 Ollama"), ("custom", "自定义接口")]))
_reg(Setting("recog.auto", "选完题自动识别", "recog", "bool", True,
             help="在选题页点“完成”后马上开始识别"))
_reg(Setting("recog.monthly", "每月最多识别", "recog", "int", 1000,
             help="所有模型合计，wqbook 自己计数，防止失控。0 表示不限", min=0, max=1000000, unit="次"))
_reg(Setting("tax.stages", "启用的学段", "tax", "str", "小学,初中,高中",
             help="只给这些学段的题挂知识点"))
_reg(Setting("recog.tag_auto", "识别完自动挂知识点", "recog", "bool", True,
             help="用同一个模型，只发文字。没有导入图谱时自动跳过"))
_reg(Setting("tag.no_subject", "学科空着时怎么挂知识点", "recog", "choice", "single",
             choices=[("single", "只有一个学科的图谱时直接用它"), ("ask", "提示先选学科"),
                      ("auto", "让模型判断学科（每题多调用一次）")],
             help="手动录入没选学科的题会用到。自动填上的学科会写在知识点下面，可以改"))
_reg(Setting("recog.tag_monthly", "每月最多挂知识点", "recog", "int", 5000,
             help="只发文字，很便宜；每道题按图谱数调用 1～2 次。0 表示不限", min=0, max=1000000, unit="次"))
_reg(Setting("recog.deepseek.model", "模型名", "recog.deepseek", "str", "deepseek-flash"))
_reg(Setting("recog.zhipu.model", "模型名", "recog.zhipu", "str", "glm-4.6v-flash"))
_reg(Setting("recog.qwen.model", "模型名", "recog.qwen", "str", "qwen3-vl-plus"))
_reg(Setting("recog.ollama.base_url", "接口地址", "recog.ollama", "str", "http://ollama:11434/v1",
             help="Ollama 和 wqbook 在同一个 compose 里时用服务名，否则填 NAS 的局域网地址"))
_reg(Setting("recog.ollama.model", "模型名", "recog.ollama", "str", "qwen3-vl:4b"))
_reg(Setting("recog.custom.base_url", "接口地址", "recog.custom", "str", "",
             help="OpenAI 兼容接口的地址，一般以 /v1 结尾"))
_reg(Setting("recog.custom.model", "模型名", "recog.custom", "str", ""))
_reg(Setting("security.idle_minutes", "多久不操作要重新登录", "security", "choice", "10080",
             help="在这台设备上这么久没打开过错题本，就要重新输入用户名和密码。改了马上对所有已登录的设备生效",
             choices=[("30", "30 分钟"), ("60", "1 小时"), ("120", "2 小时"), ("1440", "1 天"), ("10080", "7 天"),
                      ("43200", "30 天")]))
_reg(Setting("security.max_days", "最长登录多久", "security", "choice", "30",
             help="不管用没用，登录满这么久都要重新输入一次。改了马上对所有已登录的设备生效",
             choices=[("1", "1 天"), ("7", "7 天"), ("30", "30 天"), ("90", "90 天")]))
_reg(Setting("ui.page_size", "列表每次加载条数", "ui", "int", 30, min=10, max=200, unit="条"))


class SettingError(ValueError):
    pass


def validate(key: str, value: Any) -> Any:
    s = REGISTRY.get(key)
    if s is None:
        raise SettingError("没有这个设置项")
    if s.type == "int":
        if isinstance(value, bool):
            raise SettingError("需要填数字")
        try:
            value = int(value)
        except (TypeError, ValueError):
            raise SettingError("需要填整数")
        if s.min is not None and value < s.min:
            raise SettingError(f"不能小于 {s.min}")
        if s.max is not None and value > s.max:
            raise SettingError(f"不能大于 {s.max}")
    elif s.type == "bool":
        if not isinstance(value, bool):
            raise SettingError("需要是开或关")
    elif s.type == "str":
        value = "" if value is None else str(value)
        if len(value) > 2000:
            raise SettingError("内容太长")
    elif s.type == "choice":
        if value not in [c[0] for c in s.choices]:
            raise SettingError("不是可选的值")
    return value


def get(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is not None:
        try:
            return validate(key, json.loads(row["value"]))
        except (SettingError, json.JSONDecodeError):
            pass   # 存的值已不合法（比如范围改了），退回默认值
    return REGISTRY[key].default


def set_value(conn: sqlite3.Connection, key: str, value: Any) -> Any:
    value = validate(key, value)
    if value == REGISTRY[key].default:
        conn.execute("DELETE FROM settings WHERE key=?", (key,))
    else:
        conn.execute(
            "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), now_iso()))
    return value


def reset(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM settings WHERE key=?", (key,))


def describe_all(conn: sqlite3.Connection) -> list[dict]:
    stored = {r["key"] for r in conn.execute("SELECT key FROM settings")}
    out = []
    for s in REGISTRY.values():
        out.append({
            "key": s.key, "label": s.label, "group": s.group, "type": s.type,
            "value": get(conn, s.key), "default": s.default, "changed": s.key in stored,
            "help": s.help, "min": s.min, "max": s.max, "unit": s.unit,
            "choices": [{"value": v, "label": l} for v, l in s.choices], "danger": s.danger,
        })
    return out


# 内部状态（不对外展示的键值，比如密码 hash）也放在 settings 表，用下面两个函数读写
def get_internal(conn: sqlite3.Connection, key: str) -> Any:
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row["value"]) if row else None


def set_internal(conn: sqlite3.Connection, key: str, value: Any) -> None:
    if value is None:
        conn.execute("DELETE FROM settings WHERE key=?", (key,))
        return
    conn.execute(
        "INSERT INTO settings(key, value, updated_at) VALUES (?,?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value), now_iso()))
