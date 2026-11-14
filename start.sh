#!/usr/bin/env bash
# 启动脚本：首次启动或依赖清单变化时，把依赖装到 data/venv，然后启动程序
set -u

SRV="${WQ_SRV:-/srv}"
DATA="$SRV/data"
VENV="$DATA/venv"
REQ="$SRV/requirements.txt"
REQ2="$SRV/requirements-nodeps.txt"   # 只装包本身、不拉它声明的依赖（避免装进带图形界面的 opencv）
PIP_INDEX="${WQ_PIP_INDEX:-https://mirrors.aliyun.com/pypi/simple/}"

mkdir -p "$DATA"

PY_VER=$(python -c 'import sys;print("%d.%d"%sys.version_info[:2])')
REQ_HASH="$(cat "$REQ" "$REQ2" 2>/dev/null | sha256sum | cut -c1-16)-py$PY_VER"

need_install=0
if [ ! -x "$VENV/bin/python" ]; then
  need_install=1
elif [ "$(cat "$VENV/.req_hash" 2>/dev/null)" != "$REQ_HASH" ]; then
  need_install=1
fi

if [ "$need_install" = "1" ]; then
  echo "[start] 安装依赖到 $VENV ..."
  # Python 版本变了就重建 venv
  if [ -x "$VENV/bin/python" ]; then
    OLD_VER=$("$VENV/bin/python" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || echo none)
    if [ "$OLD_VER" != "$PY_VER" ]; then
      echo "[start] Python 版本变化（$OLD_VER -> $PY_VER），重建 venv"
      rm -rf "$VENV"
    fi
  fi
  [ -x "$VENV/bin/python" ] || python -m venv "$VENV"
  if "$VENV/bin/pip" install --no-cache-dir --disable-pip-version-check \
       -i "$PIP_INDEX" -r "$REQ" \
     && { [ ! -f "$REQ2" ] || "$VENV/bin/pip" install --no-cache-dir --disable-pip-version-check \
       --no-deps -i "$PIP_INDEX" -r "$REQ2"; }; then
    echo "$REQ_HASH" > "$VENV/.req_hash"
    echo "[start] 依赖安装完成"
  else
    echo "[start] 依赖安装失败，60 秒后退出（容器会自动重启重试）"
    sleep 60
    exit 1
  fi
fi

cd "$SRV"
export WQ_DATA="$DATA"
exec "$VENV/bin/python" -m app.main
