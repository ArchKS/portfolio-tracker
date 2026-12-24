#!/usr/bin/env bash
# 一键重新生成报告并发布到 rc.ymlog.cn/stock/
# 用法：
#   ./publish.sh            生成报告 -> rsync 发布 -> 校验线上 HTTP 状态
#   ./publish.sh --no-build 跳过生成，直接发布当前 report.html
#   ./publish.sh --dry-run  仅演练 rsync 文件差异，不实际上传
#   ./publish.sh --help     查看用法
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT="${PROJECT:-$SCRIPT_DIR}"
ENV_FILE="$PROJECT/deploy.env"
DO_BUILD=1
DRY_RUN=0

for arg in "$@"; do
  case "$arg" in
    --no-build) DO_BUILD=0 ;;
    --dry-run)  DRY_RUN=1 ;;
    -h|--help)
      sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *)
      echo "未知参数: $arg（可用 --no-build / --dry-run / --help）" >&2
      exit 1
      ;;
  esac
done

if [ ! -f "$ENV_FILE" ]; then
  echo "ERROR: 缺少配置文件 $ENV_FILE" >&2
  exit 1
fi

# shellcheck disable=SC1090
source "$ENV_FILE"

KEY="${KEY:-${DEPLOY_KEY:-$HOME/.ssh/id_ed25519}}"
HOST="${HOST:-${DEPLOY_HOST:?缺少 DEPLOY_HOST，请检查 $ENV_FILE}}"
DEST="${DEST:-${DEPLOY_DEST:-/var/www/stock}}"
DOMAIN="${DEPLOY_DOMAIN:-rc.ymlog.cn}"
URL="${PUBLIC_URL:-https://${DOMAIN}/stock/}"
REMOTE_IP="${HOST#*@}"

ACTIVE_THEME="$(python3 -c "import json,sys; print(json.load(open(sys.argv[1], encoding='utf-8')).get('theme','(未设置)'))" "$PROJECT/config.json" 2>/dev/null || echo "(读取失败)")"
echo "[1/3] 当前主题: ${ACTIVE_THEME}"

if [ "$DO_BUILD" -eq 1 ]; then
  echo "      正在生成报告..."
  (cd "$PROJECT" && python3 generate_report.py)
else
  echo "      已跳过生成（--no-build）"
fi

if [ ! -f "$PROJECT/report.html" ]; then
  echo "ERROR: $PROJECT/report.html 不存在，请先生成报告" >&2
  exit 1
fi

if [ "$DRY_RUN" -eq 1 ]; then
  echo "[2/3] 演练上传（--dry-run，不会改动线上文件）..."
  cp "$PROJECT/report.html" "$PROJECT/public/index.html"
  rsync -rltzn --delete --itemize-changes \
    --exclude '.tmp*' --exclude '.DS_Store' \
    -e "ssh -i $KEY -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new" \
    "$PROJECT/public/" "$HOST:$DEST/"
  echo "[3/3] 演练完成，未实际发布到 $URL"
  exit 0
fi

echo "[2/3] 正在发布到 $URL ..."
PROJECT="$PROJECT" bash "$PROJECT/deploy_rsync.sh"

echo "[3/3] 正在检查线上状态..."
HTTP_CODE="$(curl -sS -o /dev/null -w '%{http_code}' -m 15 "$URL" 2>/dev/null || true)"
if [ "$HTTP_CODE" != "200" ] && [[ "$REMOTE_IP" =~ ^[0-9.]+$ ]]; then
  HTTP_CODE="$(curl -sS -o /dev/null -w '%{http_code}' -m 15 --resolve "${DOMAIN}:443:${REMOTE_IP}" "$URL" 2>/dev/null || true)"
fi

if [ "$HTTP_CODE" = "200" ]; then
  echo "[OK] 发布完成，线上返回 HTTP 200: $URL"
else
  echo "[WARN] rsync 已完成，但线上校验返回 HTTP ${HTTP_CODE:-失败}，请手动确认: $URL" >&2
fi
