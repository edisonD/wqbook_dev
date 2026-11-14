import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from ..core import settings
from .deps import app_db, require_password

router = APIRouter(prefix="/api/settings")


@router.get("")
def list_settings(conn: sqlite3.Connection = Depends(app_db)):
    return {"items": settings.describe_all(conn)}


class SetIn(BaseModel):
    value: Any
    password: str | None = None


@router.put("/{key}")
def set_setting(key: str, body: SetIn, request: Request, conn: sqlite3.Connection = Depends(app_db)):
    s = settings.REGISTRY.get(key)
    if s is None:
        raise HTTPException(404, "没有这个设置项")
    if s.danger:
        require_password(conn, request, body.password)
    try:
        value = settings.set_value(conn, key, body.value)
    except settings.SettingError as e:
        raise HTTPException(400, f"{s.label}：{e}")
    return {"key": key, "value": value, "changed": value != s.default}


class ResetIn(BaseModel):
    password: str | None = None


@router.post("/{key}/reset")
def reset_setting(key: str, body: ResetIn, request: Request,
                  conn: sqlite3.Connection = Depends(app_db)):
    s = settings.REGISTRY.get(key)
    if s is None:
        raise HTTPException(404, "没有这个设置项")
    if s.danger:
        require_password(conn, request, body.password)
    settings.reset(conn, key)
    return {"key": key, "value": s.default, "changed": False}
