// CHROME_PATH may point to Chrome or chrome-headless-shell. No executor needed.
const test = require('node:test');
const assert = require('node:assert/strict');
const { createServer } = require('node:http');
const { once } = require('node:events');
const { spawn } = require('node:child_process');
const { readFileSync, mkdtempSync, rmSync } = require('node:fs');
const { join } = require('node:path');
const { tmpdir } = require('node:os');

async function checkPage() {
  const $ = selector => document.querySelector(selector);
  const check = (ok, message) => { if (!ok) throw Error(message); };
  async function until(predicate) {
    const end = performance.now() + 3000;
    while (!predicate()) {
      check(performance.now() < end, `Timeout: ${predicate}`);
      await new Promise(resolve => setTimeout(resolve, 20));
    }
  }
  await until(() => $('#taskBody tr'));
  check($('#taskBody tr').innerText.includes('等待中'), '列表未标明等待中');
  $('#taskBody tr').click();
  await until(() => $('#detailContent .fact'));
  const overview = () => $('#detailContent').innerText;
  check(/等待原因：窗口忙/.test(overview()), overview());
  check(/等待次数\s*3/.test(overview()) && /下次尝试.*12:34:56/.test(overview()), overview());
  check(/等待截止.*12:35:56/.test(overview()) && overview().includes('probe'), overview());
  const cancel = $('#detailContent .btn-danger');
  check(cancel?.innerText === '取消任务', '等待时缺少取消按钮');
  window.confirm = () => false;
  cancel.click();
  window.confirm = () => true;
  cancel.click();
  cancel.click();
  await until(() => $('#detailSub').innerText.includes('已取消'));
  check(!overview().includes('等待次数') && !$('#detailContent .btn-danger'), overview());
  check(/处理结果\s*用户取消/.test(overview()), overview());
  $('#taskBody [data-id="closed"]').click();
  await until(() => overview().includes('核对完成'));
  check(/原始原因\s*标题不符/.test(overview()) && /处理结果\s*核对完成/.test(overview()), overview());
  check(/失败阶段\s*verify/.test(overview()) && /步骤\s*resolved/.test(overview()), overview());
  $('[data-detail-tab="events"]').click();
  const rows = [...document.querySelectorAll('.event')].map(row => row.innerText);
  check(rows[1].includes('+2.5秒') && rows[2].includes('+0秒'), rows.join('\n'));
  check([0, 3, 4, 5].every(i => !rows[i].includes('+')), rows.join('\n'));
  $('#taskBody [data-id="edge"]').click();
  await until(() => overview().includes('下次尝试 —'));
  check(!overview().includes('等待截止'), overview());
  $('#detailContent .btn-danger').click();
  await until(() => $('#toast').innerText.includes('状态冲突'));
  check(overview().includes('取消任务'), overview());
  $('#taskBody [data-id="plain"]').click();
  await until(() => overview().includes('plain'));
  check(!/等待次数|取消任务/.test(overview()), overview());
}

test('任务详情 P2（隔离 Chromium + mock API）', { timeout: 15000 }, async t => {
  const staticDir = join(__dirname, '../app/static');
  const nextAttemptAt = new Date(2025, 0, 2, 12, 34, 56).getTime() / 1000;
  const task = { taskId: 'test 1', state: 'pending', lastStep: 'probe', failReason: '窗口忙',
    waitCount: 3, nextAttemptAt, waitDeadline: nextAttemptAt + 60 };
  const result = Promise.withResolvers();
  const server = createServer(async (req, res) => {
    const path = req.url.split('?')[0];
    res.setHeader('Content-Security-Policy', "default-src 'self' 'unsafe-inline' data:; connect-src 'self'");
    if (path === '/') {
      const html = readFileSync(join(staticDir, 'index.html'), 'utf8');
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      return res.end(html.replace('</head>', `<script>
        sessionStorage.setItem('woc_executor_token', 'mock');
        const report = body => fetch('/result', {method:'POST', body});
        addEventListener('error', e => report(e.message));
        addEventListener('load', () => (${checkPage})().then(() => report('ok'), e => report(e.stack)));
      </script></head>`));
    }
    if (/^\/static\/[\w.-]+\.(js|css)$/.test(path)) {
      res.setHeader('Content-Type', path.endsWith('.js') ? 'text/javascript' : 'text/css');
      return res.end(readFileSync(join(staticDir, path.slice(8))));
    }
    let body = '';
    for await (const chunk of req) body += chunk;
    if (path === '/result') result.resolve(body);
    else if (path === '/tasks/test%201/cancel' && req.method === 'POST' && !body && task.state === 'pending') {
      Object.assign(task, { state: 'cancelled', lastStep: 'CANCELLED', failReason: null, nextAttemptAt: null, waitDeadline: null });
      return res.writeHead(200, { 'Content-Type': 'application/json' }).end(JSON.stringify(task));
    } else if (path === '/tasks/edge/cancel' && req.method === 'POST' && !body) {
      return res.writeHead(409).end(JSON.stringify({ detail: '状态冲突' }));
    } else if (req.method !== 'GET') result.reject(Error(`Unexpected ${req.method} ${path}`));
    const closed = { taskId: 'closed', state: 'sent', originalFailure: '标题不符', failureStep: 'verify',
      lastStep: 'resolved', failReason: '核对完成' };
    const edge = { taskId: 'edge', state: 'pending', waitCount: 1, nextAttemptAt: null, waitDeadline: null };
    const plain = { taskId: 'plain', state: 'pending', waitCount: 0, nextAttemptAt: null };
    const api = { '/health': {}, '/config': { instances: [] }, '/tasks': { tasks: [task, closed, edge, plain] },
      '/tasks/edge': edge, '/tasks/plain': plain,
      '/tasks/closed': closed, '/tasks/closed/events': { events: [100, 102.5, 102.5, 99, null, 106]
        .map((created_at, i) => ({ step: `step${i}`, created_at })) },
      '/tasks/test%201': task, '/tasks/test%201/events': { events: [] } };
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(api[path] || {}));
  });
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  t.after(() => { server.close(); server.closeAllConnections(); });
  const profile = mkdtempSync(join(tmpdir(), 'executor-ui-'));
  const chrome = process.env.CHROME_PATH || (process.platform === 'win32'
    ? 'C:/Program Files/Google/Chrome/Application/chrome.exe' : 'chromium');
  const browser = spawn(chrome, ['--headless', '--disable-background-networking', `--user-data-dir=${profile}`,
    `http://127.0.0.1:${server.address().port}/`], { stdio: 'ignore' });
  browser.on('error', result.reject);
  browser.on('exit', code => result.reject(Error(`Browser exited: ${code}`)));
  t.after(async () => {
    if (browser.kill()) await once(browser, 'exit');
    rmSync(profile, { recursive: true, force: true, maxRetries: 5 });
  });
  assert.equal(await result.promise, 'ok');
});
