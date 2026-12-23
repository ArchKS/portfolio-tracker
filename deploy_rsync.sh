#!/usr/bin/env bash
# 部署持仓快照到自有服务器（替代旧的 workbuddy_sites_deploy 云端发布）
# 入口: https://rc.ymlog.cn/portfolio/
set -euo pipefail

PROJECT="${PROJECT:-$HOME/.workbuddy/skills/portfolio-snapshot}"
KEY="${KEY:-$HOME/.ssh/id_ed25519}"
HOST="${HOST:-root@47.101.79.104}"
DEST="${DEST:-/var/www/portfolio}"

if [ ! -f "$PROJECT/report.html" ]; then
  echo "ERROR: $PROJECT/report.html 不存在，请先生成报告" >&2
  exit 1
fi

cp "$PROJECT/report.html" "$PROJECT/public/index.html"

# -rltz: 不保留属主/权限位，远端按 umask 生成 644/755，保证 caddy 用户可读
rsync -rltz --delete \
  --exclude '.tmp*' --exclude '.DS_Store' \
  -e "ssh -i $KEY -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new" \
  "$PROJECT/public/" "$HOST:$DEST/"

echo "RSYNC_OK $(date '+%F %T') -> https://rc.ymlog.cn/portfolio/"
