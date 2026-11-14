"""任务队列：主进程里一个后台线程负责调度，每个任务在独立子进程里运行。

- 子进程以较低的 CPU 优先级（nice 10）、较低的磁盘优先级（ionice best-effort 7，有的话）运行
- 超时或取消时结束整个进程组
- 程序重启时，上次没跑完的任务自动重新排队（超过重试次数则标记失败）
"""
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta

from .. import config
from ..core import settings
from ..core.timeutil import now_iso
from ..core.ulid import new_ulid
from ..db.app_db import open_app_db
from .handlers import HANDLERS, TITLES

log = logging.getLogger("wqbook.tasks")

KILL_GRACE_S = 5


def enqueue(conn, task_type: str, payload: dict | None = None, title: str = "",
            priority: int = 0, timeout_s: int | None = None, max_attempts: int = 2) -> str:
    if task_type not in HANDLERS:
        raise ValueError(f"未知的任务类型：{task_type}")
    if timeout_s is None:
        timeout_s = settings.get(conn, "tasks.default_timeout")
    tid = new_ulid()
    conn.execute(
        "INSERT INTO tasks(id, type, title, payload, priority, timeout_s, max_attempts, created_at)"
        " VALUES (?,?,?,?,?,?,?,?)",
        (tid, task_type, title or TITLES.get(task_type, task_type),
         json.dumps(payload or {}, ensure_ascii=False), priority, timeout_s, max_attempts, now_iso()))
    return tid


def request_cancel(conn, task_id: str) -> str:
    """返回取消后的状态。排队中的直接取消；运行中的标记后由调度线程结束。"""
    row = conn.execute("SELECT status FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise KeyError(task_id)
    if row["status"] == "queued":
        conn.execute("UPDATE tasks SET status='canceled', message='已取消', finished_at=? "
                     "WHERE id=? AND status='queued'", (now_iso(), task_id))
        return "canceled"
    if row["status"] == "running":
        conn.execute("UPDATE tasks SET cancel_requested=1 WHERE id=?", (task_id,))
        return "canceling"
    return row["status"]


def retry(conn, task_id: str) -> None:
    conn.execute(
        "UPDATE tasks SET status='queued', progress=0, message='', error=NULL, result=NULL,"
        " cancel_requested=0, pid=NULL, started_at=NULL, finished_at=NULL, deadline_at=NULL,"
        " attempts=0 WHERE id=? AND status IN ('failed','canceled')", (task_id,))


class Supervisor:
    def __init__(self):
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._procs: dict[str, subprocess.Popen] = {}
        self._kill_sent: dict[str, float] = {}
        self._last_purge = 0.0
        self._ionice = self._probe_ionice()

    @staticmethod
    def _probe_ionice() -> str | None:
        """容器里 ionice 不一定能用，先试一次，能用才用。"""
        path = shutil.which("ionice")
        if not path:
            return None
        try:
            ok = subprocess.run([path, "-c", "2", "-n", "7", "true"], timeout=5,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
        except Exception:
            ok = False
        return path if ok else None

    # ---- 生命周期 ----
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        conn = open_app_db()
        try:
            self._recover(conn)
        finally:
            conn.close()
        self._thread = threading.Thread(target=self._loop, name="task-supervisor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for tid, p in list(self._procs.items()):
            self._kill(p)
        if self._thread:
            self._thread.join(timeout=10)

    # ---- 内部 ----
    def _recover(self, conn) -> None:
        rows = conn.execute("SELECT id, attempts, max_attempts FROM tasks WHERE status='running'").fetchall()
        for r in rows:
            if r["attempts"] < r["max_attempts"]:
                conn.execute("UPDATE tasks SET status='queued', pid=NULL, message='程序重启，重新排队'"
                             " WHERE id=?", (r["id"],))
            else:
                conn.execute("UPDATE tasks SET status='failed', pid=NULL, error='程序重启时中断，已达重试上限',"
                             " finished_at=? WHERE id=?", (now_iso(), r["id"]))
        if rows:
            log.info("恢复了 %d 个中断的任务", len(rows))

    def _loop(self) -> None:
        conn = open_app_db()
        while not self._stop.is_set():
            try:
                self._tick(conn)
            except Exception:
                log.exception("任务调度出错")
            self._stop.wait(1.0)
        conn.close()

    def _tick(self, conn) -> None:
        now = datetime.now()
        # 1. 收尾已结束的子进程
        for tid, p in list(self._procs.items()):
            code = p.poll()
            if code is None:
                continue
            del self._procs[tid]
            self._kill_sent.pop(tid, None)
            conn.execute("UPDATE tasks SET status='failed', error=?, finished_at=? "
                         "WHERE id=? AND status='running'",
                         (f"任务进程异常退出（代码 {code}）", now_iso(), tid))
            conn.execute("UPDATE tasks SET pid=NULL WHERE id=?", (tid,))

        # 2. 超时、取消
        for tid, p in list(self._procs.items()):
            row = conn.execute("SELECT status, deadline_at, cancel_requested FROM tasks WHERE id=?",
                               (tid,)).fetchone()
            if row is None:
                self._kill(p)
                continue
            if tid in self._kill_sent:
                if time.monotonic() - self._kill_sent[tid] > KILL_GRACE_S:
                    self._kill(p, hard=True)
                continue
            if row["cancel_requested"]:
                conn.execute("UPDATE tasks SET status='canceled', message='已终止', finished_at=? "
                             "WHERE id=? AND status='running'", (now_iso(), tid))
                self._kill(p)
                self._kill_sent[tid] = time.monotonic()
            elif row["deadline_at"] and datetime.fromisoformat(row["deadline_at"]) < now:
                conn.execute("UPDATE tasks SET status='failed', error='超时，已终止', finished_at=? "
                             "WHERE id=? AND status='running'", (now_iso(), tid))
                self._kill(p)
                self._kill_sent[tid] = time.monotonic()

        # 3. 启动新任务
        limit = settings.get(conn, "tasks.concurrency")
        while len(self._procs) < limit and not self._stop.is_set():
            row = conn.execute("SELECT id, timeout_s FROM tasks WHERE status='queued' "
                               "ORDER BY priority DESC, created_at LIMIT 1").fetchone()
            if row is None:
                break
            self._launch(conn, row["id"], row["timeout_s"])

        # 4. 每小时清理一次旧记录
        if time.monotonic() - self._last_purge > 3600:
            self._last_purge = time.monotonic()
            days = settings.get(conn, "tasks.keep_days")
            before = (now - timedelta(days=days)).replace(microsecond=0).isoformat()
            conn.execute("DELETE FROM tasks WHERE status IN ('done','failed','canceled') "
                         "AND finished_at < ?", (before,))

    def _launch(self, conn, tid: str, timeout_s: int) -> None:
        deadline = (datetime.now() + timedelta(seconds=timeout_s)).replace(microsecond=0).isoformat()
        cur = conn.execute("UPDATE tasks SET status='running', attempts=attempts+1, started_at=?, "
                           "deadline_at=?, progress=0, message='启动中' WHERE id=? AND status='queued'",
                           (now_iso(), deadline, tid))
        if cur.rowcount != 1:
            return
        cmd = [sys.executable, "-m", "app.tasks.runner", tid]
        if self._ionice:
            cmd = [self._ionice, "-c", "2", "-n", "7"] + cmd     # 正常排队里的最低一档（idle 档在 NAS 硬盘忙时几乎排不上）
        env = dict(os.environ)
        try:
            p = subprocess.Popen(cmd, cwd=str(config.APP_DIR.parent), env=env,
                                 start_new_session=True)
        except Exception as e:
            conn.execute("UPDATE tasks SET status='failed', error=?, finished_at=? WHERE id=?",
                         (f"无法启动任务进程：{e}", now_iso(), tid))
            return
        self._procs[tid] = p
        conn.execute("UPDATE tasks SET pid=? WHERE id=?", (p.pid, tid))

    @staticmethod
    def _kill(p: subprocess.Popen, hard: bool = False) -> None:
        try:
            os.killpg(p.pid, signal.SIGKILL if hard else signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


supervisor = Supervisor()
