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
    const action = raw.trim() as AgentAction;
    if ((AGENT_ACTIONS as readonly string[]).includes(action)) actions.add(action);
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
  private at: number | null = null;
  constructor(
    private readonly rate: number,
    private readonly burst: number,
  ) {
    this.tokens = burst;
  }
  take(now = Date.now()): boolean {
    if (this.at === null) this.at = now;
    this.tokens = Math.min(this.burst, this.tokens + ((now - this.at) / 1000) * this.rate);
    this.at = now;
    if (this.tokens < 1) return false;
    this.tokens -= 1;
    return true;
  }
}
