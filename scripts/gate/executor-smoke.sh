#!/usr/bin/env bash
# 执行器容器冒烟：不依赖面板/微信，只验证镜像能起、任务 API/DB 可用。
# 用法：scripts/gate/executor-smoke.sh <executor-image> [port] [token]
set -u
IMG="${1:?用法：$0 <executor-image> [port] [token]}"
PORT="${2:-8099}"
TOKEN="${3:-smoke-token}"
NAME=woc-executor-smoke
VOL=woc-executor-smoke-data
BASE="http://127.0.0.1:$PORT"
AUTH="Authorization: Bearer $TOKEN"
FAILED=0

note() { echo "  ✓ $*"; }
bad() {
  echo "  ✗ $*"
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::error::$*"
  FAILED=1
}
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker volume rm "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT
cleanup

echo "Executor smoke: $IMG"
docker volume create "$VOL" >/dev/null
docker run -d --name "$NAME" -p "$PORT:8090" \
  -e WOC_EXECUTOR_TOKEN="$TOKEN" \
  -e WOC_EXECUTOR_DB=/data/executor/tasks.db \
  -e WOC_WORKER_ENABLED=0 \
  -v "$VOL:/data" "$IMG" >/dev/null || { docker logs "$NAME" 2>&1 | tail -30; exit 1; }

ok=0
for _ in $(seq 1 60); do
  if curl -sf "$BASE/health" >/dev/null 2>&1; then ok=1; break; fi
  sleep 1
done
if [ "$ok" = 1 ]; then note "health"; else
  bad "health 未就绪"
  docker logs "$NAME" 2>&1 | tail -40
  exit 1
fi

code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/tasks")
[ "$code" = 401 ] && note "无令牌 → 401" || bad "无令牌期望 401，实际 $code"

BODY='{"account":"6072695e63","contact":"农夫三拳","kind":"text","payload":{"text":"你好"},"idempotencyKey":"smoke-1"}'
TMP=$(mktemp)
code=$(curl -s -o "$TMP" -w '%{http_code}' -X POST -H "$AUTH" -H 'content-type: application/json' -d "$BODY" "$BASE/tasks")
TASK_ID=$(sed -n 's/.*"taskId":"\([^"]*\)".*/\1/p' "$TMP")
[ "$code" = 202 ] && [ -n "$TASK_ID" ] && note "创建任务 → 202" || bad "创建任务期望 202，实际 $code"

code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "$AUTH" -H 'content-type: application/json' -d "$BODY" "$BASE/tasks")
[ "$code" = 409 ] && note "幂等重复 → 409" || bad "幂等重复期望 409，实际 $code"

code=$(curl -s -o /dev/null -w '%{http_code}' -H "$AUTH" "$BASE/tasks/$TASK_ID")
[ "$code" = 200 ] && note "查询任务 → 200" || bad "查询任务期望 200，实际 $code"

code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "$AUTH" "$BASE/tasks/$TASK_ID/cancel")
[ "$code" = 200 ] && note "取消 pending → 200" || bad "取消期望 200，实际 $code"

code=$(curl -s -o /dev/null -w '%{http_code}' -H "$AUTH" "$BASE/callbacks?state=dead")
[ "$code" = 200 ] && note "DLQ 查询 → 200" || bad "DLQ 查询期望 200，实际 $code"

rm -f "$TMP"
echo
if [ "$FAILED" = 0 ]; then echo "PASS: executor smoke"; else echo "FAIL: executor smoke"; fi
exit "$FAILED"
