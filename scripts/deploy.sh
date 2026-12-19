#!/usr/bin/env bash
# ===================================
# daily_stock_analysis 部署脚本
# 用途: 本机直接部署（非 Docker）
# ===================================
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
ENV_ROOT="$APP_DIR/.deploy-envs"
LOG_DIR="$APP_DIR/logs"
DATA_DIR="$APP_DIR/data"
REPORTS_DIR="$APP_DIR/reports"
FRONTEND_DIR="$APP_DIR/apps/dsa-web"

cd "$APP_DIR"

echo "[1/6] 检查必要目录..."
mkdir -p "$LOG_DIR" "$DATA_DIR" "$REPORTS_DIR"

mkdir -p "$ENV_ROOT"
VENV_DIR=$(mktemp -d "$ENV_ROOT/release.XXXXXXXX")
echo "[2/6] 创建独立候选环境 $VENV_DIR"
python3 -m venv "$VENV_DIR"
PYTHON="$VENV_DIR/bin/python"
"$PYTHON" -m pip install -r requirements.txt -q
"$PYTHON" -m pip check
echo "[3/6] 检查依赖与 API、Scheduler 模型路由..."
"$PYTHON" scripts/check_tool_deps.py --routes
# Resolve the same .env as main.py before stopping the current process.
listen=$("$PYTHON" - <<'PYTHON'
import os
import socket
from src.config import setup_env

setup_env()
host = os.getenv("WEBUI_HOST") or "0.0.0.0"
port = int(os.getenv("API_PORT") or os.getenv("WEBUI_PORT") or 8000)
if not 1 <= port <= 65535:
    raise ValueError("Invalid API port")
socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
print(host, port)
PYTHON
)
read -r WEBUI_HOST WEBUI_PORT <<< "$listen"
export WEBUI_HOST WEBUI_PORT
HOST="$WEBUI_HOST"
PORT="$WEBUI_PORT"
case "$HOST" in
    0.0.0.0) probe_host=127.0.0.1 ;;
    ::) probe_host='[::1]' ;;
    *:*) probe_host="[$HOST]" ;;
    *) probe_host="$HOST" ;;
esac

echo "[4/6] 构建前端静态资源..."
if [ -f "$FRONTEND_DIR/package.json" ]; then
    if command -v npm &>/dev/null; then
        echo "  安装前端依赖..."
        npm --prefix "$FRONTEND_DIR" ci
        echo "  构建前端..."
        npm --prefix "$FRONTEND_DIR" run build
    else
        echo "  WARNING: npm 未安装，跳过前端构建"
    fi
else
    echo "  WARNING: 未找到前端项目，跳过构建"
fi

echo "[5/6] 检查当前服务..."
previous="$APP_DIR/venv"
if [[ -L "$ENV_ROOT/current" ]]; then
    previous=$(readlink "$ENV_ROOT/current")
fi
# Only replace a service launched from this project's previous interpreter.
old_pid=$(ps -eo pid=,command= | awk -v cmd="$previous/bin/python main.py --serve-only " '
    { pid=$1; sub(/^[[:space:]]*[0-9]+[[:space:]]+/, "") }
    index($0,cmd)==1 { print pid }')
if [[ -n "$old_pid" ]]; then
    [[ "$old_pid" =~ ^[0-9]+$ ]] || { echo "发现多个旧服务，停止部署"; exit 1; }
    kill -TERM "$old_pid"
    for i in {1..60}; do
        kill -0 "$old_pid" 2>/dev/null || break
        sleep 1
    done
    if kill -0 "$old_pid" 2>/dev/null; then
        echo "旧服务尚未退出，停止部署"
        exit 1
    fi
fi

# An unrelated listener must not satisfy our health check while Python imports.
"$PYTHON" - <<'PYTHON'
import os
import socket

host = os.environ["WEBUI_HOST"]
with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET) as probe:
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    probe.bind((host, int(os.environ["WEBUI_PORT"])))
PYTHON
echo "[6/6] 启动并验证候选服务..."
nohup "$PYTHON" main.py --serve-only --host "$HOST" --port "$PORT" \
    > "$LOG_DIR/deploy_stdout.log" 2>&1 &
NEW_PID=$!
for i in {1..60}; do
    sleep 1
    kill -0 "$NEW_PID" 2>/dev/null || break
    if curl --noproxy '*' --max-time 2 -fs "http://$probe_host:$PORT/health" >/dev/null &&
       kill -0 "$NEW_PID" 2>/dev/null; then
        if [[ -x "$previous/bin/python" ]]; then
            ln -sfn "$previous" "$ENV_ROOT/previous"
        fi
        ln -sfn "$VENV_DIR" "$ENV_ROOT/current"
        echo "部署完成 PID=${NEW_PID}，端口=${PORT}，环境=$VENV_DIR"
        exit 0
    fi
done
kill -TERM "$NEW_PID" 2>/dev/null || true
echo "候选服务启动失败。请恢复上一版代码并使用 $previous/bin/python 重启，保留现有数据。" >&2
exit 1
