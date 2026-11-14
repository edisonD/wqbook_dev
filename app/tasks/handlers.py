"""后台任务处理函数登记处。每个处理函数在独立子进程里运行。"""
import time
from typing import Callable

HANDLERS: dict[str, Callable] = {}
TITLES: dict[str, str] = {}


def handler(task_type: str, title: str):
    def deco(fn):
        HANDLERS[task_type] = fn
        TITLES[task_type] = title
        return fn
    return deco


class TaskCanceled(Exception):
    pass


def _batch_guard(ctx, conn, bid: str):
    """每处理一页、一题前检查：任务被取消了，或者这一批被删进了回收站，就停下（回收站里的上传只读）。"""
    def check():
        ctx.check_cancel()
        r = conn.execute("SELECT deleted_at FROM batches WHERE id=?", (bid,)).fetchone()
        if r is None or r["deleted_at"]:
            raise TaskCanceled()
    return check


def _gone(conn, bid: str) -> bool:
    r = conn.execute("SELECT deleted_at FROM batches WHERE id=?", (bid,)).fetchone()
    return r is None or bool(r["deleted_at"])


@handler("batch.process", "处理上传的作业")
def batch_process(ctx) -> dict:
    from .. import config
    from ..db.conn import connect
    from ..services import importer
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        bid = ctx.payload["batch_id"]
        if _gone(conn, bid):
            return {"skipped": "批次已删除或在回收站里"}
        ctx.progress(0, "准备中")
        from ..core import settings
        from ..services import splitter
        files = importer.main_files()
        on_page = None
        if settings.get(ctx.conn, "split.auto"):
            # 存好一页就接着切这一页：第一页几秒钟就能开始选题，不用等整批
            engines, skip = splitter.engine_chain(ctx.conn), set()

            def on_page(pid, i, n):
                ctx.progress(i * 100 // n, f"切题 第 {i}/{n} 页")
                try:
                    splitter.split_page(conn, ctx.conn, files, pid, engines, skip)
                except Exception:           # 这一页记为切题失败（或还没切），可以在页面上重试，不影响整批
                    pass
        try:
            result = importer.process_batch(conn, files, bid, progress=ctx.progress, check_cancel=_batch_guard(ctx, conn, bid),
                                            prefer_fixed=bool(settings.get(ctx.conn, "import.use_fixed")),
                                            on_page=on_page)
        except TaskCanceled:
            importer.finish_batch(conn, bid)
            raise
        except Exception:
            conn.execute("UPDATE batches SET status='failed', error='处理出错，可以重试' WHERE id=?", (bid,))
            raise
        return result
    finally:
        conn.close()


@handler("batch.split", "切题")
def batch_split(ctx) -> dict:
    from .. import config
    from ..db.conn import connect
    from ..services import importer, splitter
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        bid = ctx.payload["batch_id"]
        if _gone(conn, bid):
            return {"skipped": "批次已删除或在回收站里"}
        ctx.progress(0, "准备切题")
        return splitter.split_batch(conn, ctx.conn, importer.main_files(), bid, ctx.payload.get("page_ids"),
                                    progress=ctx.progress, check_cancel=_batch_guard(ctx, conn, bid),
                                    autorotate=ctx.payload.get("autorotate", True))
    finally:
        conn.close()


@handler("batch.recognize", "识别题目")
def batch_recognize(ctx) -> dict:
    from .. import config
    from ..db.conn import connect
    from ..services import importer, recognizer
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        bid = ctx.payload["batch_id"]
        if _gone(conn, bid):
            return {"skipped": "批次已删除或在回收站里"}
        ctx.progress(0, "准备识别")
        return recognizer.recognize_batch(conn, ctx.conn, importer.main_files(), bid,
                                          ctx.payload.get("question_ids"),
                                          progress=ctx.progress, check_cancel=_batch_guard(ctx, conn, bid))
    finally:
        conn.close()


@handler("batch.tag", "挂知识点")
def batch_tag(ctx) -> dict:
    from .. import config
    from ..db.conn import connect
    from ..services import tagging
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        bid = ctx.payload["batch_id"]
        if _gone(conn, bid):
            return {"skipped": "批次已删除或在回收站里"}
        ctx.progress(0, "准备挂知识点")
        return tagging.tag_batch(conn, ctx.conn, bid, force=bool(ctx.payload.get("force")),
                                 progress=ctx.progress, check_cancel=_batch_guard(ctx, conn, bid))
    finally:
        conn.close()


@handler("paper.render", "生成练习卷")
def paper_render(ctx) -> dict:
    from .. import config
    from ..db.conn import connect
    from ..papers import service
    from ..services import importer
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        pid = ctx.payload["paper_id"]
        if conn.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone() is None:
            return {"skipped": "卷子已删除"}
        ctx.progress(10, "排版中")
        return service.render(conn, ctx.conn, importer.main_files(), pid)
    finally:
        conn.close()


@handler("backup.create", "生成备份")
def backup_create(ctx) -> dict:
    from .. import config
    from ..db.conn import connect
    from ..services import backup
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        return backup.create(conn, ctx.conn, progress=ctx.progress, check_cancel=ctx.check_cancel,
                             date_from=ctx.payload.get("date_from") or "", date_to=ctx.payload.get("date_to") or "")
    finally:
        conn.close()


@handler("backup.merge", "合并导入备份")
def backup_merge(ctx) -> dict:
    from pathlib import Path

    from .. import config
    from ..db.conn import connect
    from ..services import importer, merge
    path = Path(ctx.payload["path"])
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        return merge.merge(conn, ctx.conn, importer.main_files(), path, progress=ctx.progress)
    finally:
        conn.close()
        path.unlink(missing_ok=True)


@handler("quick.paper", "快速组卷")
def quick_paper(ctx) -> dict:
    from .. import config
    from ..db.conn import connect
    from ..services import importer, quick
    conn = connect(config.MAIN_LIBRARY_DIR / "library.sqlite")
    try:
        p = ctx.payload
        if conn.execute("SELECT 1 FROM papers WHERE id=?", (p["paper_id"],)).fetchone() is None:
            return {"skipped": "卷子已删除"}
        try:
            return quick.run(conn, ctx.conn, importer.main_files(), p["batch_id"], p["paper_id"], bool(p["recognize"]),
                             progress=ctx.progress, check_cancel=ctx.check_cancel)
        except Exception as e:
            conn.execute("UPDATE papers SET status='failed', error=? WHERE id=?", (f"快速组卷出错：{str(e)[:200]}",
                                                                                p["paper_id"]))
            raise
    finally:
        conn.close()


@handler("system.selftest", "测试任务")
def selftest(ctx) -> dict:
    """用来在 NAS 上验证子进程、进度、超时、终止是否正常。"""
    seconds = max(1, min(int(ctx.payload.get("seconds", 10)), 3600))
    fail = bool(ctx.payload.get("fail", False))
    for i in range(seconds):
        ctx.check_cancel()
        ctx.progress(int(i * 100 / seconds), f"第 {i + 1}/{seconds} 秒")
        time.sleep(1)
    if fail:
        raise RuntimeError("按要求模拟失败")
    import os
    return {"seconds": seconds, "nice": os.nice(0)}
