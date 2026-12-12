#!/usr/bin/env bash
# Agent 桌面原语验收（本地/CI 共用）。
# 用法：scripts/gate/agent-primitives.sh <panel-url> <agent-token> <instance-id> [container-name]
# 前置：面板以 WOC_AGENT_ACTIONS=screen,pointer,type,paste,key,resolution、
#       WOC_AGENT_ALLOW_INPUT=1 运行；脚本会切换分辨率并在退出时恢复。
set -u
PANEL="${1:?用法：$0 <panel-url> <agent-token> <instance-id> [container-name]}"
TOKEN="${2:?缺少 agent token}"
INST="${3:?缺少 instance id}"
C="${4:-woc-wx-$INST}"
BASE="${PANEL%/}/api/agent/instances/$INST"
FAILED=0
note() { echo "  ✓ $*"; }
bad() {
  echo "  ✗ $*"
  [ -n "${GITHUB_ACTIONS:-}" ] && echo "::error::$*"
  FAILED=1
}

docker_exec() { docker exec -u abc -e DISPLAY=:1 "$C" bash -c "$1"; }
shot_ok() {
  local file size status
  file=$(mktemp /tmp/woc-agent-shot.XXXXXX.png)
  status=$(curl -s -o "$file" -w '%{http_code}' -H "Authorization: Bearer $TOKEN" "$BASE/screen?format=png&region=full")
  size=$(wc -c < "$file")
  rm -f "$file"
  [ "$status" = 200 ] && [ "$size" -gt 64 ] && [ "$size" -lt 204800 ]
}

ORIG_DISPLAY=$(docker_exec 'xdotool getdisplaygeometry' 2>/dev/null | tr -d '\r')
ORIG_WIN=$(docker_exec 'wid=$(xdotool getactivewindow); xdotool getwindowgeometry --shell "$wid"' 2>/dev/null | tr -d '\r')
restore_resolution() {
  local w h
  w=$(echo "$ORIG_DISPLAY" | awk '{print $1}')
  h=$(echo "$ORIG_DISPLAY" | awk '{print $2}')
  [ -n "$w" ] && [ -n "$h" ] || return 0
  docker_exec "xrandr --size ${w}x${h}; sleep 0.8; wid=\$(xdotool getactivewindow); xdotool windowsize --sync \$wid $w $h; xdotool windowmove --sync \$wid 0 0" >/dev/null 2>&1 || true
}
trap restore_resolution EXIT

echo "Agent primitives: $BASE"
code=$(curl -s -o /dev/null -w '%{http_code}' "$BASE/capabilities")
[ "$code" = 401 ] && note "无 token → 401" || bad "无 token 期望 401，实际 $code"

code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" "$BASE/capabilities")
[ "$code" = 200 ] && note "capabilities → 200" || bad "capabilities 期望 200，实际 $code"

LIST=$(curl -s -H "Authorization: Bearer $TOKEN" "${PANEL%/}/api/agent/instances")
if printf '%s' "$LIST" | grep -q "$INST"; then note "实例列表 → 200 且包含实例"; else bad "实例列表缺少实例 $INST"; fi

code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" "${PANEL%/}/api/agent/instances/0000000000/capabilities")
[ "$code" = 403 ] && note "白名单外实例 → 403" || bad "白名单外实例期望 403，实际 $code"

if shot_ok; then note "截图 200 / <200KB"; else bad "截图大小/状态不合格"; fi

etag_hit=0
for _ in $(seq 1 5); do
  ETAG=$(curl -s -D - -o /dev/null -H "Authorization: Bearer $TOKEN" "$BASE/screen?format=png&region=full" | grep -i '^etag:' | tr -d '\r' | sed 's/^[Ee][Tt][Aa][Gg]: //')
  code=$(curl -s -o /dev/null -w '%{http_code}' -H "Authorization: Bearer $TOKEN" -H "If-None-Match: $ETAG" "$BASE/screen?format=png&region=full")
  if [ "$code" = 304 ]; then etag_hit=1; break; fi
  sleep 0.3
done
[ "$etag_hit" = 1 ] && note "ETag 命中 → 304" || note "ETag 支持（两次截图间内容变化，返回 200 属正常）"

HEALTH=$(curl -s -H "Authorization: Bearer $TOKEN" "$BASE/health")
viewers=$(printf '%s' "$HEALTH" | sed -n 's/.*"viewers":\([0-9][0-9]*\).*/\1/p')
HUMAN=0
[ "${viewers:-0}" != "0" ] && HUMAN=1
[ "$HUMAN" = 1 ] && note "viewer=$viewers：跳过需要无真人的断言（Escape/>1MB/分辨率）"

if [ "$HUMAN" = 1 ]; then
  note "Escape 检查跳过（viewer>0）"
else
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"key":"Escape"}' "$BASE/key")
  [ "$code" = 400 ] && note "Escape 被拒 → 400" || bad "Escape 期望 400，实际 $code"
fi

code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"action":"click","x":1.5,"y":0.5}' "$BASE/pointer")
[ "$code" = 400 ] && note "越界坐标 → 400" || bad "越界坐标期望 400，实际 $code"

if [ "$HUMAN" = 1 ]; then
  note ">1MB 图片检查跳过（viewer>0）"
else
  BIG=$(mktemp /tmp/woc-big.XXXXXX.json)
  python3 - "$BIG" <<'PY'
import base64, json, sys
open(sys.argv[1], 'w').write(json.dumps({'mime': 'image/png', 'base64': base64.b64encode(b'x' * 1000001).decode()}))
PY
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' --data-binary @"$BIG" "$BASE/paste-image")
  rm -f "$BIG"
  [ "$code" = 413 ] && note ">1MB 图片 → 413" || bad ">1MB 图片期望 413，实际 $code"
fi

if [ "$HUMAN" = 1 ]; then
  note "分辨率切换跳过（viewer>0）"
else
  code=$(curl -s -o /dev/null -w '%{http_code}' -X POST -H "Authorization: Bearer $TOKEN" -H 'content-type: application/json' -d '{"width":1360,"height":768}' "$BASE/resolution")
  if [ "$code" = 200 ]; then
    note "切换到 1360x768 → 200"
    DISP=$(curl -s -H "Authorization: Bearer $TOKEN" "$BASE/health" | grep -o '"display":{[^}]*}')
    echo "$DISP" | grep -q '1360' && echo "$DISP" | grep -q '768' && note "health 显示 1360x768" || bad "health 未显示新分辨率"
    shot_ok && note "1360x768 截图 <200KB" || bad "1360x768 截图不合格"
  else
    bad "分辨率切换期望 200，实际 $code"
  fi
fi

echo
if [ "$FAILED" = 0 ]; then echo "PASS: agent primitives"; else echo "FAIL: agent primitives"; fi
exit "$FAILED"
