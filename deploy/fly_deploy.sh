#!/usr/bin/env bash
# LifeOS Fly.io 一键部署脚本
#
# 前置：
#   1. 已安装 flyctl（https://fly.io/docs/flyctl/install/）
#   2. 已登录：fly auth login（或 export FLY_API_TOKEN=...）
#   3. 根目录 .env 里已有 DB_PASSWORD / DB_ROOT_PASSWORD / AUTH_SECRET / LLM_API_KEY
#
# 用法：
#   ./deploy/fly_deploy.sh            # 全流程（db → api → web）
#   ./deploy/fly_deploy.sh db         # 只部署某一层
#   REGION=sin ./deploy/fly_deploy.sh # 换区域（默认 nrt 东京）
#
# 幂等：app 已存在会跳过创建，volume 已存在会跳过创建。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

REGION="${REGION:-nrt}"
ORG="${ORG:-personal}"

APP_DB="zhouxuright-lifeos-db"
APP_API="zhouxuright-lifeos-api"
APP_WEB="zhouxuright-lifeos-web"

# ---------- 定位 flyctl ----------
if command -v flyctl >/dev/null 2>&1; then
  FLY=flyctl
elif [ -x "$HOME/.fly/bin/flyctl.exe" ]; then
  FLY="$HOME/.fly/bin/flyctl.exe"
elif [ -x "$HOME/.fly/bin/flyctl" ]; then
  FLY="$HOME/.fly/bin/flyctl"
else
  echo "找不到 flyctl。安装：https://fly.io/docs/flyctl/install/" >&2
  exit 1
fi

# ---------- 读 .env ----------
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

: "${DB_PASSWORD:?根目录 .env 里缺少 DB_PASSWORD}"
: "${DB_ROOT_PASSWORD:?根目录 .env 里缺少 DB_ROOT_PASSWORD}"
: "${AUTH_SECRET:?根目录 .env 里缺少 AUTH_SECRET}"
: "${LLM_API_KEY:-}"

ensure_app() {
  local name="$1"
  if $FLY apps list --json 2>/dev/null | grep -q "\"Name\":\"$name\""; then
    echo "[skip] app $name 已存在"
  else
    echo "[create] app $name"
    $FLY apps create "$name" --org "$ORG"
  fi
}

deploy_db() {
  echo "=== 部署 db ($APP_DB) ==="
  ensure_app "$APP_DB"

  if $FLY volumes list -a "$APP_DB" 2>/dev/null | grep -q "mysql_data"; then
    echo "[skip] volume mysql_data 已存在"
  else
    echo "[create] volume mysql_data (1GB, $REGION)"
    $FLY volumes create mysql_data -a "$APP_DB" --region "$REGION" --size 1 --yes
  fi

  $FLY secrets set -a "$APP_DB" --stage \
    MYSQL_ROOT_PASSWORD="$DB_ROOT_PASSWORD" \
    MYSQL_PASSWORD="$DB_PASSWORD"

  (cd db && $FLY deploy -c fly.toml --ha=false)
}

deploy_api() {
  echo "=== 部署 api ($APP_API) ==="
  ensure_app "$APP_API"

  $FLY secrets set -a "$APP_API" --stage \
    DB_PASSWORD="$DB_PASSWORD" \
    AUTH_SECRET="$AUTH_SECRET" \
    LLM_API_KEY="${LLM_API_KEY:-}"

  (cd backend && $FLY deploy -c fly.toml --ha=false)
}

deploy_web() {
  echo "=== 部署 web ($APP_WEB) ==="
  ensure_app "$APP_WEB"

  (cd frontend && $FLY deploy -c fly.toml --ha=false)

  # 公网 IPv4（$2/月）。已分配过会报错，忽略即可。
  $FLY ips allocate-v4 -a "$APP_WEB" 2>&1 | grep -v "already" || true
}

case "${1:-all}" in
  db)  deploy_db ;;
  api) deploy_api ;;
  web) deploy_web ;;
  all)
    deploy_db
    echo "--- 等 db 就绪 ---"
    sleep 30
    deploy_api
    deploy_web
    ;;
  *) echo "用法: $0 [db|api|web|all]" >&2; exit 1 ;;
esac

echo ""
echo "部署完成。访问：https://$APP_WEB.fly.dev"
