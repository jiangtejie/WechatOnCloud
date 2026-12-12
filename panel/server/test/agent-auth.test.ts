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
  const b = new TokenBucket(1, 2);
  assert.equal(b.take(0), true);
  assert.equal(b.take(0), true);
  assert.equal(b.take(0), false);
  assert.equal(b.take(1000), true);
});
