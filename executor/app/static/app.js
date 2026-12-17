(() => {
  const WOC = window.WOC;
  const TOKEN_KEY = 'woc_executor_token';
  const AUTO_KEY = 'woc_executor_auto';
  const POLL_MS = 5000;
  const PAGE_SIZE = 10;
  const MAX_IMAGE_BYTES = 1_000_000;

  const state = WOC.state = {
    token: '',
    config: null,
    instances: [],
    instanceId: '',
    queue: null,
    healthOk: null,
    workerId: '',
    allTasks: [],
    filtered: [],
    tasks: [],
    filter: '',
    page: 1,
    pageSize: PAGE_SIZE,
    selected: null,
    detailTask: null,
    detailTab: 'overview',
    resolveNote: '',
    resolving: false,
    submitting: false,
    image: null,
    imageLoading: false,
    kind: 'text',
    createKey: '',
    auto: false,
    timer: null,
    authNotified: false,
    emptyMode: 'create',
  };

  function detailMessage(data, status) {
    if (data) {
      if (typeof data.detail === 'string') return data.detail;
      if (Array.isArray(data.detail)) {
        return data.detail.map((item) => item && item.msg ? item.msg : JSON.stringify(item)).join('；');
      }
      if (typeof data.error === 'string') {
        return data.error === 'DUPLICATE_IDEMPOTENCY_KEY' ? '重复的任务（幂等键已存在）' : data.error;
      }
      if (typeof data.message === 'string') return data.message;
    }
    return `请求失败（HTTP ${status}）`;
  }

  class ApiError extends Error {
    constructor(status, data) {
      super(detailMessage(data, status));
      this.name = 'ApiError';
      this.status = status;
      this.data = data;
    }
  }

  async function api(path, opts = {}) {
    const { method = 'GET', body, token, authFail = true } = opts;
    const headers = { Accept: 'application/json' };
    const bearer = token != null ? token : state.token;
    if (bearer) headers.Authorization = 'Bearer ' + bearer;
    if (body !== undefined) headers['Content-Type'] = 'application/json';
    let response;
    try {
      response = await fetch(path, {
        method,
        headers,
        cache: 'no-store',
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (err) {
      throw new ApiError(0, { error: '无法连接执行器（网络错误）' });
    }
    const text = await response.text();
    let data = null;
    if (text) {
      try { data = JSON.parse(text); } catch (err) { data = null; }
    }
    if (!response.ok) {
      if (response.status === 401 && authFail && token == null && state.token) handleAuthFail();
      throw new ApiError(response.status, data);
    }
    return data;
  }

  function readSession(key) {
    try { return sessionStorage.getItem(key) || ''; } catch (err) { return ''; }
  }
  function writeSession(key, value) {
    try { if (value) sessionStorage.setItem(key, value); else sessionStorage.removeItem(key); } catch (err) {}
  }
  function readLocal(key) {
    try { return localStorage.getItem(key) || ''; } catch (err) { return ''; }
  }
  function writeLocal(key, value) {
    try { localStorage.setItem(key, value); } catch (err) {}
  }

  function makeKey() {
    if (window.crypto && typeof window.crypto.randomUUID === 'function') {
      return 'ui-' + window.crypto.randomUUID();
    }
    return 'ui-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }

  function instanceLabel() {
    const found = state.instances.find((item) => item.id === state.instanceId);
    return found ? found.label : state.instanceId;
  }

  function updateConnection(status) {
    const dot = WOC.el('connDot');
    const title = WOC.el('connTitle');
    const sub = WOC.el('connSub');
    if (!dot || !title || !sub) return;
    dot.classList.toggle('on', status === 'ok');
    if (status === 'ok') {
      title.textContent = '已连接';
      sub.textContent = instanceLabel() || '任务队列';
    } else if (status === 'error') {
      title.textContent = '连接异常';
      sub.textContent = '检查执行器与令牌';
    } else if (status === 'pending') {
      title.textContent = '连接中';
      sub.textContent = '验证令牌…';
    } else {
      title.textContent = '未连接';
      sub.textContent = '设置任务令牌';
    }
  }

  function updateWorker() {
    const pill = WOC.el('workerPill');
    const text = WOC.el('workerText');
    if (!pill || !text) return;
    pill.classList.remove('on', 'off');
    if (state.healthOk === false) {
      pill.classList.add('off');
      text.textContent = 'worker 不可达';
      return;
    }
    if (!state.config) {
      text.textContent = state.workerId || 'worker --';
      return;
    }
    if (state.config.workerEnabled) {
      pill.classList.add('on');
      text.textContent = `${state.workerId || 'worker'} 运行中`;
    } else {
      pill.classList.add('off');
      text.textContent = `${state.workerId || 'worker'} 已停用`;
    }
  }

  function showBanner(title, text) {
    const banner = WOC.el('connBanner');
    if (!banner) return;
    banner.hidden = false;
    const strong = banner.querySelector('.banner-text > strong');
    const span = banner.querySelector('.banner-text > span');
    if (strong) strong.textContent = title;
    if (span) span.textContent = text;
  }

  function hideBanner() {
    const banner = WOC.el('connBanner');
    if (banner) banner.hidden = true;
  }

  function countsFromTasks() {
    const counts = {};
    for (const task of state.allTasks) counts[task.state] = (counts[task.state] || 0) + 1;
    return counts;
  }

  function refreshCounts() {
    WOC.renderCounts(state.queue || countsFromTasks());
  }

  function sortTasks(list) {
    return list.slice().sort((a, b) => {
      const left = b.updatedAt || b.createdAt || 0;
      const right = a.updatedAt || a.createdAt || 0;
      if (left !== right) return left - right;
      return String(b.taskId).localeCompare(String(a.taskId));
    });
  }

  function pageCount() {
    return Math.max(1, Math.ceil(state.filtered.length / state.pageSize));
  }

  function renderPager() {
    const foot = WOC.el('tableFoot');
    if (!foot) return;
    const total = state.filtered.length;
    foot.hidden = !state.token || total === 0;
    if (foot.hidden) return;
    const pages = pageCount();
    const start = (state.page - 1) * state.pageSize + 1;
    const end = Math.min(total, state.page * state.pageSize);
    const range = WOC.el('pageRange');
    const now = WOC.el('pageNow');
    const prev = WOC.el('prevPage');
    const next = WOC.el('nextPage');
    if (range) range.textContent = start === end ? `第 ${start} 条` : `第 ${start}–${end} 条`;
    if (now) now.textContent = `${state.page} / ${pages}`;
    if (prev) prev.disabled = state.page <= 1;
    if (next) next.disabled = state.page >= pages;
  }

  function slicePage() {
    state.page = Math.min(Math.max(1, state.page), pageCount());
    const start = (state.page - 1) * state.pageSize;
    state.tasks = state.filtered.slice(start, start + state.pageSize);
    WOC.renderTasks();
    renderPager();
  }

  function applyFilter(resetPage = false) {
    if (resetPage) state.page = 1;
    const source = state.filter
      ? state.allTasks.filter((task) => task.state === state.filter)
      : state.allTasks;
    state.filtered = sortTasks(source);
    slicePage();
  }

  function setPage(page) {
    const target = Math.min(Math.max(1, page), pageCount());
    if (target === state.page) return;
    state.page = target;
    slicePage();
    const wrap = document.querySelector('.table-wrap');
    if (wrap) wrap.scrollTop = 0;
  }

  function clearTaskList() {
    state.allTasks = [];
    state.filtered = [];
    state.tasks = [];
    state.page = 1;
    WOC.renderTasks();
    renderPager();
  }

  function setFilter(filter) {
    state.filter = filter || '';
    document.querySelectorAll('#stateTabs .tab').forEach((tab) => {
      tab.classList.toggle('active', (tab.dataset.state || '') === state.filter);
    });
    applyFilter(true);
  }

  function resetDetail() {
    state.selected = null;
    state.detailTask = null;
    state.detailTab = 'overview';
    state.resolveNote = '';
    const panel = WOC.el('detailPanel');
    const title = WOC.el('detailTitle');
    const tabs = WOC.el('detailTabs');
    const count = WOC.el('detailEventCount');
    const empty = WOC.el('detailEmpty');
    const content = WOC.el('detailContent');
    const sub = WOC.el('detailSub');
    if (panel) panel.classList.remove('has-task');
    if (title) title.textContent = '任务详情';
    if (tabs) tabs.hidden = true;
    if (count) count.textContent = '0';
    if (empty) empty.hidden = false;
    if (content) {
      content.hidden = true;
      content.replaceChildren();
    }
    if (sub) sub.textContent = '选择一条任务';
    WOC.renderTasks();
  }

  function handleAuthFail() {
    if (!state.token) return;
    state.token = '';
    writeSession(TOKEN_KEY, '');
    state.config = null;
    state.instances = [];
    state.instanceId = '';
    clearTaskList();
    instanceSelect.setDisabled(false);
    instanceSelect.setOptions([], '');
    updateConnection('off');
    updateWorker();
    showBanner('令牌无效或已过期', '请重新输入 .env 里的 WOC_EXECUTOR_TOKEN。');
    resetDetail();
    refreshCounts();
    if (!state.authNotified) {
      state.authNotified = true;
      WOC.toast('令牌无效，请重新连接', 'err');
    }
  }

  async function loadHealth() {
    try {
      const response = await fetch('/health', { cache: 'no-store', headers: { Accept: 'application/json' } });
      if (!response.ok) throw new Error('health ' + response.status);
      const data = await response.json();
      state.healthOk = true;
      state.workerId = data.workerId || '';
      state.queue = data.queue || null;
      updateWorker();
      refreshCounts();
      return true;
    } catch (err) {
      state.healthOk = false;
      state.queue = null;
      updateWorker();
      return false;
    }
  }

  function applyConfig(cfg) {
    state.config = cfg;
    const list = Array.isArray(cfg.instances) ? cfg.instances : [];
    state.instances = list.map((item) => ({ id: item.id, label: item.label || item.id }));
    let value = state.instanceId;
    if (!state.instances.some((item) => item.id === value)) {
      value = state.instances[0] ? state.instances[0].id : '';
    }
    state.instanceId = value;
    instanceSelect.setDisabled(false);
    instanceSelect.setOptions(state.instances.map((item) => ({ value: item.id, label: item.label })), value);
    state.instanceId = instanceSelect.value;

    const hint = WOC.el('drawerHint');
    if (hint) {
      hint.textContent = cfg.workerEnabled
        ? '真实发送要求 worker 开启，且实例桌面没有真人 viewer。'
        : 'worker 未开启：任务会排队等待，直到 WOC_WORKER_ENABLED=1。';
    }
  }

  async function loadConfig(silent) {
    try {
      const cfg = await api('/config');
      applyConfig(cfg);
      updateConnection('ok');
      hideBanner();
      return true;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return false;
      updateConnection('error');
      showBanner('执行器不可达', '确认 8090 端口的 executor 已启动，且已加载最新配置。');
      if (!silent) WOC.toast(err.message || '读取执行器配置失败', 'err');
      return false;
    }
  }

  function maybeReloadDetail() {
    if (!state.selected) return;
    const task = state.allTasks.find((item) => item.taskId === state.selected);
    if (!task) return;
    const prev = state.detailTask;
    const changed = !prev
      || prev.taskId !== task.taskId
      || prev.state !== task.state
      || prev.updatedAt !== task.updatedAt
      || prev.lastStep !== task.lastStep
      || prev.failReason !== task.failReason
      || prev.waitCount !== task.waitCount
      || prev.nextAttemptAt !== task.nextAttemptAt
      || prev.waitDeadline !== task.waitDeadline
      || prev.originalFailure !== task.originalFailure
      || prev.failureStep !== task.failureStep;
    if (changed) loadDetail(task.taskId);
  }

  async function loadTasks(silent) {
    if (!state.token) {
      clearTaskList();
      refreshCounts();
      return;
    }
    try {
      const data = await api('/tasks?limit=200&order=desc');
      state.allTasks = Array.isArray(data.tasks) ? data.tasks : [];
      applyFilter(false);
      refreshCounts();
      maybeReloadDetail();
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return;
      if (!silent) WOC.toast(err.message || '读取任务失败', 'err');
    }
  }

  async function loadDetail(taskId) {
    const sub = WOC.el('detailSub');
    if (sub) sub.textContent = '加载中…';
    const encoded = encodeURIComponent(taskId);
    try {
      const [task, events] = await Promise.all([
        api('/tasks/' + encoded),
        api('/tasks/' + encoded + '/events'),
      ]);
      if (state.selected !== taskId) return;
      state.detailTask = task;
      WOC.renderDetail(task, (events && events.events) || []);
    } catch (err) {
      if (state.selected !== taskId) return;
      if (!(err instanceof ApiError && err.status === 401)) {
        WOC.toast(err.message || '读取任务详情失败', 'err');
      }
    }
  }

  function selectTask(taskId) {
    if (!taskId) return;
    if (state.selected !== taskId) {
      state.resolveNote = '';
      state.detailTab = 'overview';
    }
    state.selected = taskId;
    state.detailTask = null;
    const index = state.filtered.findIndex((task) => task.taskId === taskId);
    if (index >= 0) state.page = Math.floor(index / state.pageSize) + 1;
    slicePage();
    const row = Array.from(document.querySelectorAll('#taskBody tr')).find((tr) => tr.dataset.id === taskId);
    if (row) row.scrollIntoView({ block: 'nearest' });
    loadDetail(taskId);
  }

  async function resolveTask(resolution, task = state.detailTask) {
    if (state.resolving || !task || state.detailTask !== task || task.taskId !== state.selected) return;
    const taskId = task.taskId;
    const cancelPending = task.state === 'pending' && resolution === 'cancelled';
    if (!cancelPending && task.state !== 'manual') return;
    if (resolution === 'cancelled' && !window.confirm('确定取消这条任务？')) return;
    const noteEl = WOC.el('resolveNote');
    const note = noteEl ? noteEl.value.trim() : '';
    state.resolving = true;
    try {
      const path = '/tasks/' + encodeURIComponent(taskId);
      if (cancelPending) {
        await api(path + '/cancel', { method: 'POST' });
      } else {
        await api(path + '/resolve', { method: 'POST', body: { resolution, note: note || null } });
      }
      if (state.selected === taskId) state.resolveNote = '';
      WOC.toast(resolution === 'sent' ? '已确认发送' : resolution === 'not_sent' ? '已确认未发送' : '任务已取消');
      await refreshAll({ silent: true });
      if (state.selected === taskId) loadDetail(taskId);
    } catch (err) {
      WOC.toast(err.message || '处理失败', 'err');
    } finally {
      state.resolving = false;
    }
  }

  async function refreshAll(opts = {}) {
    const silent = !!opts.silent;
    await loadHealth();
    if (!state.token) {
      clearTaskList();
      refreshCounts();
      if (!state.config) updateConnection('off');
      return;
    }
    const ok = await loadConfig(silent);
    updateWorker();
    if (!ok) return;
    await loadTasks(silent);
  }

  function startAuto() {
    stopAuto();
    if (!state.auto) return;
    state.timer = setInterval(() => {
      if (document.hidden || !state.token) return;
      refreshAll({ silent: true });
    }, POLL_MS);
  }

  function stopAuto() {
    if (state.timer) clearInterval(state.timer);
    state.timer = null;
  }

  function syncScrollLock() {
    const locked = !WOC.el('tokenModal').hidden || !WOC.el('createDrawer').hidden;
    document.body.classList.toggle('no-scroll', locked);
  }

  function openTokenModal() {
    const modal = WOC.el('tokenModal');
    const input = WOC.el('tokenInput');
    const status = WOC.el('tokenStatus');
    modal.hidden = false;
    input.type = 'password';
    WOC.el('tokenToggle').textContent = '显示';
    input.value = state.token;
    status.textContent = state.token ? '当前令牌取自本标签页；保存后会重新验证。' : '输入后点「保存并连接」。';
    status.classList.remove('err');
    syncScrollLock();
    setTimeout(() => input.focus(), 30);
  }

  function closeTokenModal() {
    WOC.el('tokenModal').hidden = true;
    syncScrollLock();
  }

  async function saveToken() {
    const input = WOC.el('tokenInput');
    const status = WOC.el('tokenStatus');
    const button = WOC.el('tokenSave');
    const candidate = input.value.trim();
    if (!candidate) {
      status.textContent = '请输入任务令牌';
      status.classList.add('err');
      input.focus();
      return;
    }
    button.disabled = true;
    status.textContent = '验证中…';
    status.classList.remove('err');
    try {
      const cfg = await api('/config', { token: candidate, authFail: false });
      state.token = candidate;
      writeSession(TOKEN_KEY, candidate);
      state.authNotified = false;
      applyConfig(cfg);
      updateConnection('ok');
      hideBanner();
      closeTokenModal();
      WOC.toast('已连接执行器');
      await refreshAll({ silent: true });
    } catch (err) {
      status.textContent = err.status === 401
        ? '令牌无效，请检查 .env 里的 WOC_EXECUTOR_TOKEN'
        : (err.message || '连接失败');
      status.classList.add('err');
    } finally {
      button.disabled = false;
    }
  }

  function clearToken() {
    state.token = '';
    writeSession(TOKEN_KEY, '');
    state.config = null;
    state.instances = [];
    state.instanceId = '';
    state.queue = null;
    clearTaskList();
    instanceSelect.setDisabled(false);
    instanceSelect.setOptions([], '');
    updateConnection('off');
    updateWorker();
    showBanner('尚未连接执行器', '输入 .env 里的 WOC_EXECUTOR_TOKEN 后即可查看与创建任务。');
    closeTokenModal();
    resetDetail();
    refreshCounts();
    WOC.toast('已清除令牌');
  }

  function setKind(kind) {
    state.kind = kind === 'image' ? 'image' : 'text';
    document.querySelectorAll('#kindSeg .seg').forEach((button) => {
      button.classList.toggle('active', button.dataset.kind === state.kind);
    });
    const textField = WOC.el('textField');
    const imageField = WOC.el('imageField');
    if (textField) textField.hidden = state.kind !== 'text';
    if (imageField) imageField.hidden = state.kind !== 'image';
  }

  function clearImage() {
    state.image = null;
    state.imageLoading = false;
    const input = WOC.el('imageInput');
    const thumb = WOC.el('imageThumb');
    const empty = WOC.el('uploadEmpty');
    const preview = WOC.el('uploadPreview');
    const status = WOC.el('createStatus');
    if (input) input.value = '';
    if (thumb) thumb.removeAttribute('src');
    if (empty) empty.hidden = false;
    if (preview) preview.hidden = true;
    if (status) { status.textContent = ''; status.classList.remove('err'); }
  }

  function setImage(file) {
    if (!file) return;
    const status = WOC.el('createStatus');
    const fail = (message) => {
      if (status) { status.textContent = message; status.classList.add('err'); }
    };
    let mime = file.type || '';
    if (!mime) {
      const ext = (file.name.split('.').pop() || '').toLowerCase();
      if (ext === 'png') mime = 'image/png';
      else if (ext === 'jpg' || ext === 'jpeg') mime = 'image/jpeg';
    }
    if (mime !== 'image/png' && mime !== 'image/jpeg') {
      fail('只支持 png / jpeg 图片');
      return;
    }
    if (file.size > MAX_IMAGE_BYTES) {
      fail('图片必须 ≤1MB');
      return;
    }
    state.imageLoading = true;
    if (status) { status.textContent = '正在读取图片…'; status.classList.remove('err'); }
    const reader = new FileReader();
    reader.onload = () => {
      const result = String(reader.result || '');
      const comma = result.indexOf(',');
      if (comma < 0) {
        state.imageLoading = false;
        fail('读取图片失败');
        return;
      }
      state.image = { mime, base64: result.slice(comma + 1), name: file.name || 'image', size: file.size };
      state.imageLoading = false;
      const thumb = WOC.el('imageThumb');
      if (thumb) thumb.src = result;
      const name = WOC.el('imageName');
      if (name) name.textContent = file.name || 'image';
      const meta = WOC.el('imageMeta');
      const size = file.size < 1024 ? '<1 KB' : `${Math.round(file.size / 1024)} KB`;
      if (meta) meta.textContent = `${mime} · ${size} · ≤1MB`;
      if (WOC.el('uploadEmpty')) WOC.el('uploadEmpty').hidden = true;
      if (WOC.el('uploadPreview')) WOC.el('uploadPreview').hidden = false;
      if (status) { status.textContent = ''; status.classList.remove('err'); }
    };
    reader.onerror = () => {
      state.imageLoading = false;
      fail('读取图片失败');
    };
    reader.readAsDataURL(file);
  }

  function renderRecentContacts() {
    const box = WOC.el('recentContacts');
    if (!box) return;
    const seen = new Set();
    const contacts = [];
    const tasks = state.allTasks.slice().sort((a, b) => (b.updatedAt || 0) - (a.updatedAt || 0));
    for (const task of tasks) {
      if (state.instanceId && task.account && task.account !== state.instanceId) continue;
      const name = (task.contact || '').trim();
      if (!name) continue;
      const key = task.contactNorm || name;
      if (seen.has(key)) continue;
      seen.add(key);
      contacts.push(name);
      if (contacts.length >= 6) break;
    }
    box.replaceChildren();
    if (!contacts.length) {
      box.hidden = true;
      return;
    }
    const label = document.createElement('span');
    label.className = 'recent-label';
    label.textContent = '最近';
    box.appendChild(label);
    for (const name of contacts) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'contact-chip';
      button.textContent = name;
      button.title = `填入 ${name}`;
      button.addEventListener('click', () => {
        const input = WOC.el('contactInput');
        input.value = name;
        input.focus();
        const status = WOC.el('createStatus');
        if (status && status.textContent === '请填写联系人') {
          status.textContent = '';
          status.classList.remove('err');
        }
      });
      box.appendChild(button);
    }
    box.hidden = false;
  }

  function resetCreateForm() {
    setKind('text');
    WOC.el('contactInput').value = '';
    WOC.el('textInput').value = '';
    WOC.el('drySwitch').checked = false;
    clearImage();
    instanceSelect.setValue(state.instanceId);
    renderRecentContacts();
    const status = WOC.el('createStatus');
    if (status) { status.textContent = ''; status.classList.remove('err'); }
  }

  function openCreate() {
    if (!state.token) {
      openTokenModal();
      return;
    }
    if (!state.config) {
      WOC.toast('执行器配置未加载，请先刷新', 'err');
      return;
    }
    if (state.instances.length === 0) {
      WOC.toast('执行器未配置实例（WOC_EXECUTOR_INSTANCES）', 'err');
      return;
    }
    resetCreateForm();
    state.createKey = makeKey();
    WOC.el('createDrawer').hidden = false;
    WOC.el('drawerOverlay').hidden = false;
    syncScrollLock();
    setTimeout(() => WOC.el('contactInput').focus(), 30);
  }

  function closeCreate() {
    WOC.el('createDrawer').hidden = true;
    WOC.el('drawerOverlay').hidden = true;
    instanceSelect.close();
    syncScrollLock();
  }

  async function submitCreate(event) {
    if (event) event.preventDefault();
    if (state.submitting) return;
    const status = WOC.el('createStatus');
    const fail = (message) => {
      if (status) { status.textContent = message; status.classList.add('err'); }
    };
    const ok = (message) => {
      if (status) { status.textContent = message; status.classList.remove('err'); }
    };
    const account = state.instanceId;
    if (!account) {
      fail('请选择实例');
      return;
    }
    const contact = WOC.el('contactInput').value.trim();
    if (!contact) {
      fail('请填写联系人');
      return;
    }
    let payload;
    if (state.kind === 'image') {
      if (state.imageLoading) { fail('图片仍在读取，请稍候'); return; }
      if (!state.image) { fail('请选择一张 ≤1MB 的 png / jpeg 图片'); return; }
      payload = { mime: state.image.mime, base64: state.image.base64 };
    } else {
      const text = WOC.el('textInput').value;
      if (!text.trim()) { fail('请填写正文'); return; }
      if (text.length > 8000) { fail('正文最多 8000 字'); return; }
      payload = { text };
    }
    const body = {
      account,
      contact,
      kind: state.kind,
      payload,
      idempotencyKey: state.createKey || makeKey(),
      dryRun: WOC.el('drySwitch').checked,
    };
    const button = WOC.el('createSubmit');
    const label = button.textContent;
    state.submitting = true;
    button.disabled = true;
    button.textContent = '创建中…';
    ok('正在创建任务…');
    try {
      const result = await api('/tasks', { method: 'POST', body });
      state.createKey = '';
      closeCreate();
      WOC.toast(result && result.state === 'pending' ? '任务已创建，等待执行' : '任务已创建');
      setFilter('');
      await refreshAll({ silent: true });
      if (result && result.taskId) selectTask(result.taskId);
    } catch (err) {
      if (err instanceof ApiError && err.status === 409 && err.data && err.data.taskId) {
        state.createKey = '';
        closeCreate();
        WOC.toast('幂等命中：该任务已存在');
        await refreshAll({ silent: true });
        selectTask(err.data.taskId);
      } else {
        fail(err.message || '创建任务失败');
      }
    } finally {
      state.submitting = false;
      button.disabled = false;
      button.textContent = label;
    }
  }

  const instanceSelect = WOC.createSelect(WOC.el('instanceSelect'), {
    options: [],
    placeholder: '选择实例',
    onChange: (value) => {
      state.instanceId = value;
      if (state.config) updateConnection('ok');
      if (!WOC.el('createDrawer').hidden) renderRecentContacts();
    },
  });

  WOC.actions = { select: selectTask, resolve: resolveTask };

  function bindEvents() {
    WOC.el('brandHome').addEventListener('click', (event) => {
      event.preventDefault();
      setFilter('');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    });
    WOC.el('navQueue').addEventListener('click', () => {
      setFilter('');
      window.scrollTo({ top: 0, behavior: 'smooth' });
    });
    WOC.el('navCreate').addEventListener('click', openCreate);
    WOC.el('newTaskBtn').addEventListener('click', openCreate);
    WOC.el('emptyAction').addEventListener('click', () => {
      if (state.emptyMode === 'connect') openTokenModal();
      else if (state.emptyMode === 'all') setFilter('');
      else openCreate();
    });
    WOC.el('navConnect').addEventListener('click', openTokenModal);
    WOC.el('connCard').addEventListener('click', openTokenModal);
    WOC.el('bannerConnect').addEventListener('click', openTokenModal);

    WOC.el('refreshBtn').addEventListener('click', async () => {
      const button = WOC.el('refreshBtn');
      button.disabled = true;
      try { await refreshAll({ silent: false }); }
      finally { button.disabled = false; }
    });

    WOC.el('autoSwitch').addEventListener('change', (event) => {
      state.auto = event.target.checked;
      writeLocal(AUTO_KEY, state.auto ? '1' : '0');
      if (state.auto) {
        startAuto();
        refreshAll({ silent: true });
      } else {
        stopAuto();
      }
    });

    WOC.el('stateTabs').addEventListener('click', (event) => {
      const tab = event.target.closest('.tab');
      if (tab) setFilter(tab.dataset.state || '');
    });

    WOC.el('detailTabs').addEventListener('click', (event) => {
      const tab = event.target.closest('.detail-tab');
      if (tab) WOC.setDetailTab(tab.dataset.detailTab);
    });

    WOC.el('prevPage').addEventListener('click', () => setPage(state.page - 1));
    WOC.el('nextPage').addEventListener('click', () => setPage(state.page + 1));

    WOC.el('closeDrawer').addEventListener('click', closeCreate);
    WOC.el('cancelCreate').addEventListener('click', closeCreate);
    WOC.el('drawerOverlay').addEventListener('click', closeCreate);
    WOC.el('createForm').addEventListener('submit', submitCreate);

    WOC.el('kindSeg').addEventListener('click', (event) => {
      const button = event.target.closest('.seg');
      if (button) setKind(button.dataset.kind);
    });

    const drop = WOC.el('imageDrop');
    const fileInput = WOC.el('imageInput');
    drop.addEventListener('click', (event) => {
      if (event.target.closest('#imageClear')) return;
      fileInput.click();
    });
    drop.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        fileInput.click();
      }
    });
    WOC.el('imageClear').addEventListener('click', (event) => {
      event.stopPropagation();
      clearImage();
    });
    fileInput.addEventListener('change', (event) => {
      const file = event.target.files && event.target.files[0];
      if (file) setImage(file);
      event.target.value = '';
    });
    ['dragenter', 'dragover'].forEach((name) => {
      drop.addEventListener(name, (event) => {
        event.preventDefault();
        drop.classList.add('drag');
      });
    });
    ['dragleave', 'drop'].forEach((name) => {
      drop.addEventListener(name, (event) => {
        event.preventDefault();
        drop.classList.remove('drag');
      });
    });
    drop.addEventListener('drop', (event) => {
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) setImage(file);
    });

    WOC.el('closeToken').addEventListener('click', closeTokenModal);
    WOC.el('tokenSave').addEventListener('click', saveToken);
    WOC.el('tokenClear').addEventListener('click', clearToken);
    WOC.el('tokenToggle').addEventListener('click', () => {
      const input = WOC.el('tokenInput');
      const button = WOC.el('tokenToggle');
      const show = input.type === 'password';
      input.type = show ? 'text' : 'password';
      button.textContent = show ? '隐藏' : '显示';
    });
    WOC.el('tokenInput').addEventListener('keydown', (event) => {
      if (event.key === 'Enter') {
        event.preventDefault();
        saveToken();
      }
    });
    document.querySelector('[data-close-token]').addEventListener('click', closeTokenModal);

    document.addEventListener('keydown', (event) => {
      if (event.key !== 'Escape') return;
      if (!WOC.el('tokenModal').hidden) { closeTokenModal(); return; }
      if (!WOC.el('createDrawer').hidden) closeCreate();
    });
  }

  async function boot() {
    WOC.theme.init();
    bindEvents();
    state.token = readSession(TOKEN_KEY);
    state.auto = readLocal(AUTO_KEY) === '1';
    WOC.el('autoSwitch').checked = state.auto;
    setKind('text');
    applyFilter(true);
    if (!state.token) {
      updateConnection('off');
      showBanner('尚未连接执行器', '输入 .env 里的 WOC_EXECUTOR_TOKEN 后即可查看与创建任务。');
    } else {
      updateConnection('pending');
      hideBanner();
    }
    await refreshAll({ silent: false });
    if (state.auto) startAuto();
  }

  boot();
})();
