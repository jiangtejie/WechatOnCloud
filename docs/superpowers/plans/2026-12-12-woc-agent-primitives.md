# WOC Agent Primitives Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (recommended) or superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 WOC 发送执行器提供一组受作用域令牌保护的桌面原语（截图、归一化点击、粘贴文本/图片、按键、窗口/健康、固定分辨率），面板不承载任务队列或 OCR。

**Architecture:** 面板仍是唯一持有 docker.sock 的控制面，只暴露 `/api/agent/*` 原语；executor（下一份计划）通过 Bearer agent token 调用。固定分辨率用容器内 `xrandr` + `xdotool` 同步微信窗口；所有坐标归一化并按实时几何换算；Agent 按键白名单排除 Escape。

**Tech Stack:** TypeScript / Fastify 4 / dockerode；容器内 ffmpeg、xdotool、xclip、xrandr；测试用 Node `node:test` + tsx（单元）与 `scripts/gate/`（集成）。

**Spec:** 本对话 2026-12-12 P0.5 修订方案（固定 1360×768；文本 + ≤1MB 剪贴板图片；分区匹配；Escape 危险；viewer=0）。

## Global Constraints

- 面板只做原语，不做任务队列/OCR/回调；executor 在下一份计划。
- Agent token 来自 env，绑定实例白名单 + 动作白名单；输入类动作还需 `WOC_AGENT_ALLOW_INPUT=1`；只允许内网来源。
- 固定分辨率：优先 1360×768（xrandr 实测支持）；每次任务前 pin/校验；执行中变化 → `LAYOUT_MISMATCH` 中止发送。
- 坐标一律 0..1 归一化，服务端按实时显示/窗口几何换算；禁止透传任意 ffmpeg/xdotool 参数。
- Agent 按键白名单：`Enter / Tab / BackSpace / Delete / Up / Down / Left / Right / ctrl+v`；**禁止 Escape、Alt+F4、Ctrl+Q**。
- 只支持文本与 ≤1MB 剪贴板图片；文件选择器不在本计划。
- 截图/输入全部审计；面板不落盘截图；截图含隐私，executor 侧保留期 7 天。
- 任务中途若出现 viewer/真人操作、退出登录确认等模态：停止输入，转人工。
- **不提交、不推送**，除非用户明确要求；每个 Task 结束以测试通过为检查点。

---

### Task 1: Agent 配置、令牌与限流纯函数

**Files:**
- Create: `panel/server/src/agent-auth.ts`
- Create: `panel/server/test/agent-auth.test.ts`
- Modify: `panel/server/package.json`（新增 `"test": "node --import tsx --test test/"`）

**Interfaces:**
- Produces:
  - `parseAgentConfig(env: NodeJS.ProcessEnv): AgentConfig`
  - `tokenMatches(expected: string, provided: string): boolean`
  - `isPrivateAddress(ip: string): boolean`
  - `class TokenBucket { constructor(rate: number, burst: number); take(now?: number): boolean }`
  - `type AgentAction = 'screen' | 'pointer' | 'type' | 'paste' | 'key' | 'resolution'`

- [ ] **Step 1: Write the failing test**

```ts
// panel/server/test/agent-auth.test.ts
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { parseAgentConfig, tokenMatches, isPrivateAddress, TokenBucket } from '../src/agent-auth.js';

test('parseAgentConfig disables without a long token', () => {
  const c = parseAgentConfig({ WOC_AGENT_TOKEN: 'short' });
  assert.equal(c.enabled, false);
});

test('parseAgentConfig keeps only valid instances/actions', () => {
  const c = parseAgentConfig({
    WOC_AGENT_TOKEN: 'x'.repeat(32),
    WOC_AGENT_INSTANCES: '6072695e63,bad,..,0123456789',
    WOC_AGENT_ACTIONS: 'screen,pointer,escape,bad,key',
    WOC_AGENT_ALLOW_INPUT: '1',
  });
  assert.equal(c.enabled, true);
  assert.deepEqual([...c.instances], ['6072695e63', '0123456789']);
  assert.deepEqual([...c.actions], ['screen', 'pointer', 'key']);
  assert.equal(c.allowInput, true);
});

test('tokenMatches compares by sha256 without throwing on length', () => {
  const t = 'a'.repeat(32);
  assert.equal(tokenMatches(t, t), true);
  assert.equal(tokenMatches(t, 'b'.repeat(32)), false);
  assert.equal(tokenMatches(t, ''), false);
});

test('isPrivateAddress accepts loopback/private and rejects public', () => {
  for (const ip of ['127.0.0.1', '::1', '10.1.2.3', '172.19.0.1', '192.168.1.5', '::ffff:10.0.0.1']) {
    assert.equal(isPrivateAddress(ip), true, ip);
  }
  for (const ip of ['8.8.8.8', '1.1.1.1', '2001:db8::1']) {
    assert.equal(isPrivateAddress(ip), false, ip);
  }
});

test('TokenBucket enforces burst then refills', () => {
  const b = new TokenBucket(1, 2); // 1 token/sec, burst 2
  assert.equal(b.take(0), true);
  assert.equal(b.take(0), true);
  assert.equal(b.take(0), false);
  assert.equal(b.take(1000), true);
});
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd panel/server && npm run test`
Expected: FAIL (module not found)

- [ ] **Step 3: Write minimal implementation**

```ts
// panel/server/src/agent-auth.ts
import { createHash, timingSafeEqual } from 'node:crypto';
import { isLoopbackHost, isPrivateIpv4, isPrivateIpv6 } from './host-guard.js';

export const AGENT_ACTIONS = ['screen', 'pointer', 'type', 'paste', 'key', 'resolution'] as const;
export type AgentAction = (typeof AGENT_ACTIONS)[number];

export interface AgentConfig {
  enabled: boolean;
  name: string;
  token: string;
  instances: Set<string>;
  actions: Set<AgentAction>;
  allowInput: boolean;
}

export function parseAgentConfig(env: NodeJS.ProcessEnv): AgentConfig {
  const token = (env.WOC_AGENT_TOKEN || '').trim();
  const actions = new Set<AgentAction>();
  for (const raw of (env.WOC_AGENT_ACTIONS || 'screen').split(',')) {
    const a = raw.trim() as AgentAction;
    if ((AGENT_ACTIONS as readonly string[]).includes(a)) actions.add(a);
  }
  const instances = new Set(
    (env.WOC_AGENT_INSTANCES || '')
      .split(',')
      .map((s) => s.trim())
      .filter((s) => /^[0-9a-f]{10}$/.test(s)),
  );
  return {
    enabled: token.length >= 24,
    name: (env.WOC_AGENT_NAME || 'agent').trim().slice(0, 40) || 'agent',
    token,
    instances,
    actions,
    allowInput: env.WOC_AGENT_ALLOW_INPUT === '1',
  };
}

export function tokenMatches(expected: string, provided: string): boolean {
  if (!expected || !provided) return false;
  const a = createHash('sha256').update(provided).digest();
  const b = createHash('sha256').update(expected).digest();
  return timingSafeEqual(a, b);
}

export function isPrivateAddress(ip: string): boolean {
  const raw = String(ip || '');
  const bare = raw.startsWith('::ffff:') ? raw.slice(7) : raw;
  return isLoopbackHost(bare) || isPrivateIpv4(bare) || isPrivateIpv6(bare);
}

export class TokenBucket {
  private tokens: number;
  private at: number;
  constructor(
    private readonly rate: number,
    private readonly burst: number,
  ) {
    this.tokens = burst;
    this.at = 0;
  }
  take(now = Date.now()): boolean {
    if (this.at === 0) this.at = now;
    this.tokens = Math.min(this.burst, this.tokens + ((now - this.at) / 1000) * this.rate);
    this.at = now;
    if (this.tokens < 1) return false;
    this.tokens -= 1;
    return true;
  }
}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd panel/server && npm run test`
Expected: PASS

- [ ] **Step 5: Checkpoint**

`npx tsc --noEmit` 通过；不提交。

---

### Task 2: Docker 桌面原语与固定分辨率

**Files:**
- Modify: `panel/server/src/docker.ts`
- Create: `scripts/gate/agent-primitives.sh`（集成验收）

**Interfaces:**
- Produces:
  - `execCaptureBufferIn(c, cmd, user, timeoutMs)`
  - `instanceCapabilities(inst): Promise<InstanceCapabilities>`（display/tools/windows/activeWindow/resolutions/viewers 由路由补充）
  - `captureInstanceScreen(inst, { region, format }): Promise<{ buffer, width, height }>`
  - `pointerInInstance(inst, input): Promise<{x,y}>`
  - `pinInstanceResolution(inst, width, height): Promise<{width,height,wid}>`
  - `instanceWindowInfo(inst): Promise<{display,window,viewers?}>`
- Consumes: existing `execCaptureIn`、`X_PRELUDE`、`docker`、`Instance`。

- [ ] **Step 1: Write failing integration assertions**

`scripts/gate/agent-primitives.sh <panel-url> <agent-token> <instance-id>` 断言：
- 无 token → 401；错误实例 → 403
- `GET /screen?format=png` → 200、PNG magic、<200KB、ETag；同 ETag → 304
- `POST /pointer` 越界 → 400；输入关闭 → 403
- `POST /resolution {width:1360,height:768}` → 200；再次 `GET /health` 显示 1360×768；`POST /resolution` 不支持的尺寸 → 400
- 截图在 1360×768 下仍 <200KB

- [ ] **Step 2: Run it to verify it fails**

Run: `scripts/gate/agent-primitives.sh "$PANEL" "$TOKEN" "$INST"`（尚无端点）
Expected: FAIL/404

- [ ] **Step 3: Implement Docker primitives**

在 `docker.ts` 增加（关键实现）：

```ts
const SCREEN_MODES = new Set(['1920x1200','1920x1080','1680x1050','1600x1200','1400x1050','1360x768','1280x1024','1280x960','1280x800','1280x720','1024x768','800x600','640x480']);

export async function pinInstanceResolution(inst: Instance, width: number, height: number) {
  const mode = `${width}x${height}`;
  if (!SCREEN_MODES.has(mode)) throw new Error('不支持的分辨率');
  const script = [
    ...X_PRELUDE,
    'command -v xrandr >/dev/null 2>&1 || { echo "缺少 xrandr" >&2; exit 127; }',
    `xrandr --size ${mode}`,
    'sleep 0.8',
    'wid=$(xdotool getactivewindow)',
    `xdotool windowsize --sync "$wid" ${width} ${height}`,
    'xdotool windowmove --sync "$wid" 0 0',
    'xdotool getdisplaygeometry',
    'xdotool getwindowgeometry --shell "$wid"',
  ].join('\n');
  const out = await execCapture(inst, ['bash', '-c', script]);
  // parse display and WINDOW/WIDTH/HEIGHT; return actual values
}
```

截图/指针复用 P0 已验证的 ffmpeg x11grab + xdotool 实现；所有尺寸实时从 `xdotool getdisplaygeometry` 读取，不写死。
Agent 按键白名单排除 Escape；paste-image 仅接受 ≤1MB 的 `image/png|jpeg`。

- [ ] **Step 4: Run integration script**

Expected: PASS（截图 <200KB、304、越界 400、分辨率切换/恢复成功）。

- [ ] **Step 5: Checkpoint**

`tsc --noEmit` 通过；集成脚本通过；恢复实例原分辨率；不提交。

---

### Task 3: Agent 路由与注册

**Files:**
- Create: `panel/server/src/agent.ts`
- Modify: `panel/server/src/index.ts`（在 `app.ready()` 前注册）
- Modify: `docker-compose.yml`、`.env.example`

**Interfaces:**
- Routes:
  - `GET /api/agent/instances/:id/capabilities`
  - `GET /api/agent/instances/:id/screen?format=png|jpeg&region=full|active_window`
  - `POST /api/agent/instances/:id/pointer` `{action:'click'|'wheel',x,y,button?,deltaY?}`
  - `POST /api/agent/instances/:id/type` `{text}`（≤500）
  - `POST /api/agent/instances/:id/paste-text` `{text}`（≤8000）
  - `POST /api/agent/instances/:id/paste-image` `{base64,mime}`（≤1MB）
  - `POST /api/agent/instances/:id/key`（白名单，无 Escape）
  - `GET /api/agent/instances/:id/window`
  - `GET /api/agent/instances/:id/health`
  - `POST /api/agent/instances/:id/resolution` `{width,height}`（仅白名单模式）
- Consumes: `AgentConfig`、`tokenMatches`、`isPrivateAddress`、`TokenBucket`、Docker primitives、`activeVncViewerCount`/`controlHolders`。

- [ ] **Step 1: Write failing route tests**

用 `scripts/gate/agent-primitives.sh` 覆盖 401/403/400/429/304 与分辨率；再加：
- `POST /key {key:'Escape'}` → 400
- `POST /paste-image` >1MB base64 → 413/400
- 有 viewer 时 `POST /pointer` → 423（若无 viewer 则跳过该断言）

- [ ] **Step 2: Implement routes**

按 `AgentConfig` 校验；动作白名单 + `allowInput`；真人门禁 `activeVncViewerCount>0 || controlHolder 未过期`；输入/点击前二次检查；审计（截图按分钟汇总，输入记长度，不记正文）；ETag/304；错误码：
`401 unauthorized`、`403 whitelist/action/input`、`400 invalid params`、`409 instance not running`、`423 human_active`、`429 rate limited`、`502 exec failure`。

- [ ] **Step 3: Register before `app.ready()`**

`index.ts` 在 `await app.ready()` 之前调用 `registerAgentRoutes(app, { isHumanActive, activeViewerCount })`；在 `app.listen` 之前不得再注册路由。

- [ ] **Step 4: Run gate + typecheck**

Expected: 全部断言通过；`tsc --noEmit` 通过。

- [ ] **Step 5: Checkpoint**

不提交；保留探针证据。

---

### Task 4: 配置与验收脚本收口

**Files:**
- Modify: `.env.example`（Agent 段）
- Modify: `docker-compose.yml`（透传 env）
- Create: `scripts/gate/agent-primitives.sh`（若 Task 2 尚未建）

**Steps:**
- [ ] 写入 `WOC_AGENT_TOKEN/NAME/INSTANCES/ACTIONS/ALLOW_INPUT` 的注释与默认关闭值。
- [ ] 验收：空 token → 404；有效 token + 错误实例 → 403；分辨率切换后截图 <200KB；无 Escape。
- [ ] 记录 P0 验收结果到 `docs/superpowers/plans/` 同目录的执行记录（可选）。
- [ ] Checkpoint：不提交。

---

## 后续计划（不在本计划内）

- Plan 2：`woc-executor`（Python/FastAPI + SQLite + RapidOCR）任务 API、租约、写前日志、分区匹配、模态守卫、文本发送。
- Plan 3：≤1MB 剪贴板图片 + 复核。
- Plan 4：回调/HMAC/DLQ、双账号并行、审计面板。
