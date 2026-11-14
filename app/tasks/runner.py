"""子进程入口：python -m app.tasks.runner <task_id>

以最低优先级运行一个任务，自己负责写进度和结果。
被超时或取消时，主进程会直接结束本进程组。"""
import json
import os
import sys
import traceback
from datetime import datetime, timedelta

from ..db.app_db import open_app_db
from ..core.timeutil import now_iso
from .handlers import HANDLERS, TaskCanceled


class Context:
    def __init__(self, conn, task):
        self.conn = conn
        self.task_id = task["id"]
        self.payload = json.loads(task["payload"] or "{}")
        self.timeout_s = task["timeout_s"]
        self._last_progress = None

    def progress(self, pct: int, message: str = "") -> None:
        pct = max(0, min(int(pct), 100))
        key = (pct, message)
        if key == self._last_progress:
            return
        self._last_progress = key
        self.conn.execute("UPDATE tasks SET progress=?, message=? WHERE id=?",
                          (pct, message[:200], self.task_id))

    def reset_timer(self) -> None:
        """准备工作（如加载模型）做完后调用，从现在开始重新计算超时。"""
        dl = (datetime.now() + timedelta(seconds=self.timeout_s)).replace(microsecond=0).isoformat()
        self.conn.execute("UPDATE tasks SET deadline_at=? WHERE id=?", (dl, self.task_id))

    def check_cancel(self) -> None:
        row = self.conn.execute("SELECT cancel_requested FROM tasks WHERE id=?", (self.task_id,)).fetchone()
        if row and row[0]:
            raise TaskCanceled()


def main(task_id: str) -> int:
    try:
        os.nice(10)          # 比网页服务低（网页不卡），但不是最低档，NAS 上别的程序忙时也不至于饿死
    except OSError:
        pass
    conn = open_app_db()
    task = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if task is None:
        return 2
    fn = HANDLERS.get(task["type"])
    if fn is None:
        conn.execute("UPDATE tasks SET status='failed', error=?, finished_at=? WHERE id=?",
                     (f"未知的任务类型：{task['type']}", now_iso(), task_id))
        return 3
    ctx = Context(conn, task)
    try:
        result = fn(ctx)
    except TaskCanceled:
        conn.execute("UPDATE tasks SET status='canceled', message='已终止', finished_at=? WHERE id=? AND status='running'",
                     (now_iso(), task_id))
        return 0
    except Exception as e:
        tb = traceback.format_exc()
        msg = str(e) or e.__class__.__name__
        conn.execute("UPDATE tasks SET status='failed', error=?, finished_at=?,"
                     " extra=json_set(extra, '$.traceback', ?) WHERE id=? AND status='running'",
                     (msg[:500], now_iso(), tb[-4000:], task_id))
        return 1
    conn.execute("UPDATE tasks SET status='done', progress=100, result=?, finished_at=? WHERE id=? AND status='running'",
                 (json.dumps(result or {}, ensure_ascii=False), now_iso(), task_id))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
