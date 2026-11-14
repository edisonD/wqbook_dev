import platform
import shutil
import sqlite3

from fastapi import APIRouter, Depends

from .. import VERSION, config, state
from ..db.library import SCHEMA_VERSION as LIB_SCHEMA
from ..db.app_db import MIGRATIONS as APP_MIGRATIONS
from .deps import app_db, lib_db

router = APIRouter(prefix="/api/system")


@router.get("/info")
def info(aconn: sqlite3.Connection = Depends(app_db), lconn: sqlite3.Connection = Depends(lib_db)):
    du = shutil.disk_usage(config.DATA_DIR)
    files = lconn.execute("SELECT COUNT(*) n, COALESCE(SUM(size), 0) s FROM files").fetchone()
    children = lconn.execute("SELECT COUNT(*) FROM children").fetchone()[0]
    running = aconn.execute("SELECT COUNT(*) FROM tasks WHERE status IN ('queued','running')").fetchone()[0]
    return {
        "version": VERSION,
        "python": platform.python_version(),
        "started_at": state.started_at,
        "library": {"id": state.main_library_id, "name": state.main_library_name,
                    "schema_version": LIB_SCHEMA, "files": files["n"], "files_bytes": files["s"]},
        "app_schema_version": len(APP_MIGRATIONS),
        "disk": {"total": du.total, "free": du.free},
        "children": children,
        "tasks_active": running,
    }
