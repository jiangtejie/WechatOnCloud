import type { FastifyInstance, FastifyReply, FastifyRequest } from 'fastify';
import { createHash } from 'node:crypto';
import { findInstance, type Instance } from './store.js';
import {
  instanceRuntime,
  instanceCapabilities,
  instanceWindowInfo,
  captureInstanceScreen,
  pointerInInstance,
  pinInstanceResolution,
  typeInInstance,
  pasteTextInInstance,
  pasteImageInInstance,
  keyInInstance,
  type ScreenRegion,
  type ScreenFormat,
  type PointerButton,
} from './docker.js';
import { appendPanelLog } from './logs.js';
import { parseAgentConfig, tokenMatches, isPrivateAddress, TokenBucket, type AgentAction } from './agent-auth.js';

const CFG = parseAgentConfig(process.env);

const LIMITS: Record<AgentAction, { rate: number; burst: number }> = {
  screen: { rate: 5, burst: 10 },
  pointer: { rate: 3, burst: 6 },
  type: { rate: 2, burst: 4 },
  paste: { rate: 1, burst: 2 },
  key: { rate: 5, burst: 10 },
  resolution: { rate: 0.2, burst: 1 },
};
const buckets = new Map<AgentAction, TokenBucket>();
const authFails = new Map<string, { count: number; at: number }>();

function allow(action: AgentAction): boolean {
  let b = buckets.get(action);
  if (!b) {
    const lim = LIMITS[action];
    b = new TokenBucket(lim.rate, lim.burst);
    buckets.set(action, b);
  }
  return b.take();
}

function authLimiterBlocked(ip: string): boolean {
  const rec = authFails.get(ip);
  return !!rec && Date.now() - rec.at <= 60_000 && rec.count >= 20;
}

function noteAuthFail(ip: string): void {
  const now = Date.now();
  const rec = authFails.get(ip);
  if (!rec || now - rec.at > 60_000) authFails.set(ip, { count: 1, at: now });
  else rec.count += 1;
}

function audit(action: string, instId: string, req: FastifyRequest, detail: string): void {
  appendPanelLog('INFO', `[agent:${CFG.name}] ${action} instance=${instId} ip=${req.ip} ${detail}`);
}

function auditError(action: string, instId: string, req: FastifyRequest, e: any): void {
  appendPanelLog('ERROR', `[agent:${CFG.name}] ${action} instance=${instId} ip=${req.ip} 失败：${String(e?.message || e).slice(0, 300)}`);
}

function authAgent(req: FastifyRequest, reply: FastifyReply): boolean {
  if (!CFG.enabled) {
    reply.code(404).send({ error: 'Not Found' });
    return false;
  }
  if (!isPrivateAddress(req.ip)) {
    reply.code(403).send({ error: 'Agent API 只允许内网来源' });
    return false;
  }
  if (authLimiterBlocked(req.ip)) {
    reply.header('Retry-After', '60').code(429).send({ error: '认证失败次数过多，稍后再试' });
    return false;
  }
  const raw = req.headers.authorization;
  const provided = typeof raw === 'string' && raw.startsWith('Bearer ') ? raw.slice(7).trim() : '';
  if (!provided || !tokenMatches(CFG.token, provided)) {
    noteAuthFail(req.ip);
    reply.code(401).send({ error: 'unauthorized' });
    return false;
  }
  return true;
}

function checkInstance(req: FastifyRequest, reply: FastifyReply): Instance | null {
  const id = String((req.params as any).id || '');
  if (!CFG.instances.has(id)) {
    reply.code(403).send({ error: '该实例不在 agent 白名单内' });
    return null;
  }
  const inst = findInstance(id);
  if (!inst) {
    reply.code(404).send({ error: '实例不存在' });
    return null;
  }
  return inst;
}

async function requireRunning(inst: Instance, reply: FastifyReply): Promise<boolean> {
  const runtime = await instanceRuntime(inst);
  if (runtime !== 'running') {
    reply.code(409).send({ error: '实例未运行', runtime });
    return false;
  }
  return true;
}

function requireAction(action: AgentAction, reply: FastifyReply): boolean {
  if (!CFG.actions.has(action)) {
    reply.code(403).send({ error: `agent 未被授权动作 ${action}` });
    return false;
  }
  if ((action === 'pointer' || action === 'type' || action === 'paste' || action === 'key') && !CFG.allowInput) {
    reply.code(403).send({ error: 'agent 输入未开启（WOC_AGENT_ALLOW_INPUT=1 才允许）' });
    return false;
  }
  return true;
}

const screenAudit = new Map<string, { at: number; count: number }>();
function auditScreen(instId: string, req: FastifyRequest, detail: string): void {
  const now = Date.now();
  const rec = screenAudit.get(instId);
  if (rec && now - rec.at < 60_000) {
    rec.count += 1;
    return;
  }
  const count = (rec?.count || 0) + 1;
  screenAudit.set(instId, { at: now, count: 0 });
  audit('screen', instId, req, `${detail} requests≈${count}/min`);
}

function humanBusy(ctx: { isHumanActive: (id: string) => boolean }, inst: Instance, reply: FastifyReply): boolean {
  if (!ctx.isHumanActive(inst.id)) return false;
  reply.code(423).send({ error: '有人正在操作桌面，agent 已暂停', code: 'human_active' });
  return true;
}

export function registerAgentRoutes(
  app: FastifyInstance,
  ctx: { isHumanActive: (instId: string) => boolean; activeViewerCount: (instId: string) => number },
): void {
  if (CFG.enabled) {
    appendPanelLog(
      'INFO',
      `[agent] API 已启用：name=${CFG.name} instances=${[...CFG.instances].join(',') || '(none)'} actions=${[...CFG.actions].join(',') || '(none)'} input=${CFG.allowInput ? 'on' : 'off'}`,
    );
    if (!CFG.instances.size) appendPanelLog('WARN', '[agent] WOC_AGENT_INSTANCES 为空：所有实例都会被拒绝（fail closed）');
  } else if (CFG.token) {
    appendPanelLog('WARN', '[agent] WOC_AGENT_TOKEN 长度不足 24，Agent API 已禁用');
  }

  app.get('/api/agent/instances', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('screen')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const instances = [...CFG.instances].map((id) => {
      const inst = findInstance(id);
      return { id, name: inst?.name ?? id, appType: inst?.appType ?? 'wechat' };
    });
    return { instances };
  });

  app.get('/api/agent/instances/:id/capabilities', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('screen')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('screen', reply)) return;
    if (!(await requireRunning(inst, reply))) return;
    try {
      const cap = await instanceCapabilities(inst);
      audit('capabilities', inst.id, req, `display=${cap.display.width}x${cap.display.height} windows=${cap.windows.length}`);
      return {
        agent: CFG.name,
        instance: { id: inst.id, appType: inst.appType ?? 'wechat', runtime: 'running' },
        display: cap.display,
        tools: cap.tools,
        windows: cap.windows,
        activeWindow: cap.activeWindow,
        resolutions: cap.resolutions,
        viewers: ctx.activeViewerCount(inst.id),
        inputEnabled: CFG.allowInput,
      };
    } catch (e: any) {
      auditError('capabilities', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '能力探测失败' });
    }
  });

  app.get('/api/agent/instances/:id/screen', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('screen')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('screen', reply)) return;
    const q = (req.query as any) || {};
    const format: ScreenFormat = q.format === 'jpeg' ? 'jpeg' : q.format === undefined || q.format === 'png' ? 'png' : ('' as any);
    const region: ScreenRegion = q.region === 'active_window' ? 'active_window' : q.region === undefined || q.region === 'full' ? 'full' : ('' as any);
    if (!format || !region) return reply.code(400).send({ error: 'format 只支持 png/jpeg，region 只支持 full/active_window' });
    if (!(await requireRunning(inst, reply))) return;
    const started = Date.now();
    try {
      const shot = await captureInstanceScreen(inst, { region, format });
      const etag = `"sha256:${createHash('sha256').update(shot.buffer).digest('hex')}"`;
      reply.header('ETag', etag);
      reply.header('Cache-Control', 'no-store');
      reply.header('X-WOC-Display', `${shot.width}x${shot.height}`);
      if (req.headers['if-none-match'] === etag) return reply.code(304).send();
      auditScreen(inst.id, req, `region=${region} format=${format} bytes=${shot.buffer.length} display=${shot.width}x${shot.height} ms=${Date.now() - started}`);
      return reply.type(format === 'jpeg' ? 'image/jpeg' : 'image/png').send(shot.buffer);
    } catch (e: any) {
      auditError('screen', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '截图失败' });
    }
  });

  app.get('/api/agent/instances/:id/window', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('screen')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('screen', reply)) return;
    if (!(await requireRunning(inst, reply))) return;
    try {
      const info = await instanceWindowInfo(inst);
      audit('window', inst.id, req, `display=${info.display.width}x${info.display.height}`);
      return { ...info, viewers: ctx.activeViewerCount(inst.id) };
    } catch (e: any) {
      auditError('window', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '窗口探测失败' });
    }
  });

  app.get('/api/agent/instances/:id/health', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('screen')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('screen', reply)) return;
    if (!(await requireRunning(inst, reply))) return;
    try {
      const cap = await instanceCapabilities(inst);
      return {
        agent: CFG.name,
        instance: { id: inst.id, appType: inst.appType ?? 'wechat', runtime: 'running' },
        display: cap.display,
        tools: cap.tools,
        activeWindow: cap.activeWindow,
        resolutions: cap.resolutions,
        viewers: ctx.activeViewerCount(inst.id),
        inputEnabled: CFG.allowInput,
      };
    } catch (e: any) {
      auditError('health', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '健康探测失败' });
    }
  });

  app.post('/api/agent/instances/:id/pointer', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('pointer')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('pointer', reply)) return;
    const body = (req.body as any) || {};
    const action = body.action;
    if (action !== 'click' && action !== 'wheel') return reply.code(400).send({ error: 'action 只支持 click/wheel' });
    const x = Number(body.x);
    const y = Number(body.y);
    if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || x > 1 || y < 0 || y > 1) {
      return reply.code(400).send({ error: 'x/y 必须是 0..1 的归一化坐标' });
    }
    if (action === 'click') {
      const button: PointerButton = body.button === undefined ? 'left' : body.button;
      if (!['left', 'middle', 'right'].includes(button)) return reply.code(400).send({ error: 'button 只支持 left/middle/right' });
      if (humanBusy(ctx, inst, reply)) return;
      if (!(await requireRunning(inst, reply))) return;
      if (humanBusy(ctx, inst, reply)) return;
      try {
        const at = await pointerInInstance(inst, { action: 'click', x, y, button });
        audit('pointer', inst.id, req, `click button=${button} at=${at.x},${at.y}`);
        return { ok: true, action: 'click', button, x: at.x, y: at.y };
      } catch (e: any) {
        auditError('pointer', inst.id, req, e);
        return reply.code(502).send({ error: e?.message || '点击失败' });
      }
    }
    const deltaY = Number(body.deltaY);
    if (!Number.isInteger(deltaY) || deltaY === 0 || Math.abs(deltaY) > 10) {
      return reply.code(400).send({ error: 'deltaY 必须是 -10..10 的非零整数' });
    }
    if (humanBusy(ctx, inst, reply)) return;
    if (!(await requireRunning(inst, reply))) return;
    if (humanBusy(ctx, inst, reply)) return;
    try {
      const at = await pointerInInstance(inst, { action: 'wheel', x, y, deltaY });
      audit('pointer', inst.id, req, `wheel deltaY=${deltaY} at=${at.x},${at.y}`);
      return { ok: true, action: 'wheel', deltaY, x: at.x, y: at.y };
    } catch (e: any) {
      auditError('pointer', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '滚轮失败' });
    }
  });

  app.post('/api/agent/instances/:id/type', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('type')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('type', reply)) return;
    if (humanBusy(ctx, inst, reply)) return;
    const { text } = (req.body as any) ?? {};
    if (!text || typeof text !== 'string' || text.length > 500) return reply.code(400).send({ error: '文字为空或过长' });
    if (!(await requireRunning(inst, reply))) return;
    try {
      await typeInInstance(inst, text);
      audit('type', inst.id, req, `chars=${text.length}`);
      return { ok: true };
    } catch (e: any) {
      auditError('type', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '输入失败' });
    }
  });

  app.post('/api/agent/instances/:id/paste-text', { bodyLimit: 64 * 1024 }, async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('paste')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('paste', reply)) return;
    if (humanBusy(ctx, inst, reply)) return;
    const { text } = (req.body as any) ?? {};
    if (!text || typeof text !== 'string' || text.length > 8000) return reply.code(400).send({ error: '文字为空或过长' });
    if (!(await requireRunning(inst, reply))) return;
    try {
      await pasteTextInInstance(inst, text);
      audit('paste', inst.id, req, `chars=${text.length}`);
      return { ok: true };
    } catch (e: any) {
      auditError('paste', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '粘贴失败' });
    }
  });

  app.post('/api/agent/instances/:id/paste-image', { bodyLimit: 2 * 1024 * 1024 }, async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('paste')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('paste', reply)) return;
    if (humanBusy(ctx, inst, reply)) return;
    const { base64, mime } = (req.body as any) ?? {};
    if (typeof base64 !== 'string' || !base64) return reply.code(400).send({ error: 'base64 为空' });
    if (mime !== 'image/png' && mime !== 'image/jpeg') return reply.code(400).send({ error: '仅支持 image/png 与 image/jpeg' });
    const content = Buffer.from(base64, 'base64');
    if (!content.length || content.length > 1_000_000) return reply.code(413).send({ error: '图片必须 ≤1MB' });
    if (!(await requireRunning(inst, reply))) return;
    try {
      await pasteImageInInstance(inst, mime, content, false);
      audit('paste-image', inst.id, req, `mime=${mime} bytes=${content.length}`);
      return { ok: true };
    } catch (e: any) {
      auditError('paste-image', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '图片粘贴失败' });
    }
  });

  const AGENT_KEYS = new Set(['Enter', 'Tab', 'BackSpace', 'Delete', 'Up', 'Down', 'Left', 'Right', 'ctrl+f', 'ctrl+a']);
  app.post('/api/agent/instances/:id/key', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('key')) return reply.header('Retry-After', '1').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('key', reply)) return;
    if (humanBusy(ctx, inst, reply)) return;
    const { key } = (req.body as any) ?? {};
    if (typeof key !== 'string' || !AGENT_KEYS.has(key)) return reply.code(400).send({ error: 'agent 允许的按键受限（不含 Escape）' });
    if (!(await requireRunning(inst, reply))) return;
    try {
      await keyInInstance(inst, key);
      audit('key', inst.id, req, `key=${key}`);
      return { ok: true };
    } catch (e: any) {
      auditError('key', inst.id, req, e);
      return reply.code(502).send({ error: e?.message || '按键失败' });
    }
  });

  app.post('/api/agent/instances/:id/resolution', async (req, reply) => {
    if (!authAgent(req, reply)) return;
    if (!allow('resolution')) return reply.header('Retry-After', '5').code(429).send({ error: 'rate limited' });
    const inst = checkInstance(req, reply);
    if (!inst) return;
    if (!requireAction('resolution', reply)) return;
    const { width, height } = (req.body as any) ?? {};
    if (!Number.isInteger(width) || !Number.isInteger(height)) return reply.code(400).send({ error: 'width/height 必须是整数' });
    if (humanBusy(ctx, inst, reply)) return;
    if (!(await requireRunning(inst, reply))) return;
    try {
      const at = await pinInstanceResolution(inst, width, height);
      audit('resolution', inst.id, req, `${at.width}x${at.height} window=${at.windowId}`);
      return { ok: true, ...at };
    } catch (e: any) {
      auditError('resolution', inst.id, req, e);
      const msg = String(e?.message || '分辨率设置失败');
      return reply.code(/不支持的分辨率/.test(msg) ? 400 : 502).send({ error: msg });
    }
  });
}
