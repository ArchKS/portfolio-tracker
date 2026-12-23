#!/usr/bin/env bash
# 部署持仓快照到自有服务器（替代旧的 workbuddy_sites_deploy 云端发布）
# 目标主机/目录/入口统一从同目录 deploy.env 读取；换服务器请跑 migrate_server.sh
set -euo pipefail

PROJECT="${PROJECT:-$HOME/.workbuddy/skills/portfolio-snapshot}"

# ---- 配置源：deploy.env（环境变量可覆盖）----
ENV_FILE="$PROJECT/deploy.env"
if [ -f "$ENV_FILE" ]; then
  # shellcheck disable=SC1090
  source "$ENV_FILE"
fi

KEY="${KEY:-${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}}"
HOST="${HOST:-${DEPLOY_HOST:?缺少 DEPLOY_HOST，请检查 $ENV_FILE}}"
DEST="${DEST:-${DEPLOY_DEST:-/var/www/stock}}"
URL="${PUBLIC_URL:-https://rc.ymlog.cn/stock/}"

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

echo "RSYNC_OK $(date '+%F %T') -> $URL"
