#!/bin/bash
# 定时自动同步脚本 — 建议通过 crontab 调用
# 用法: */30 * * * * cd /path/to/site && bash scripts/scheduler.sh
# 每天 8:00-22:00 自动同步比赛数据

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SITE_DIR="$(dirname "$SCRIPT_DIR")"
PORT="${PORT:-5055}"

# 检查 Flask 是否在运行
if ! pgrep -f "python.*app.py" > /dev/null 2>&1; then
    exit 0
fi

# 同步比赛数据（通过 API 触发）
HTTP_CODE=$(curl -s -o /dev/null -w "%{http_code}" \
    -X POST "http://127.0.0.1:${PORT}/api/sync" \
    -H "Content-Type: application/json" \
    -d '{"days": 7}' \
    --max-time 20 2>/dev/null || echo "000")

if [ "$HTTP_CODE" != "200" ]; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] sync failed, HTTP ${HTTP_CODE}" >> "${SITE_DIR}/data/sync.log"
fi
