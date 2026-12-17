(() => {
  const WOC = window.WOC;

  function waiting(task) {
    return task.state === 'pending' && (task.waitCount > 0 || task.nextAttemptAt != null || task.waitDeadline != null || !!task.failReason);
  }

  function waitTime(seconds) {
    const date = new Date(seconds * 1000);
    if (!Number.isFinite(seconds) || !Number.isFinite(date.getTime())) return '—';
    return date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit',
      hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false });
  }

  function makeRow(task) {
    const tr = document.createElement('tr');
    tr.dataset.id = task.taskId;
    if (WOC.state && WOC.state.selected === task.taskId) tr.classList.add('selected');
    tr.tabIndex = 0;

    const id = document.createElement('td');
    const code = document.createElement('code');
    code.className = 'task-id';
    code.textContent = WOC.shortId(task.taskId);
    code.title = task.taskId;
    id.appendChild(code);

    const contact = document.createElement('td');
    contact.className = 'contact';
    contact.textContent = task.contact || '—';

    const kind = document.createElement('td');
    const kindTag = document.createElement('span');
    kindTag.className = 'type-tag';
    kindTag.textContent = WOC.kindLabel(task.kind);
    kind.appendChild(kindTag);

    const state = document.createElement('td');
    const statePill = document.createElement('span');
    statePill.className = 'state-pill ' + WOC.stateClass(task.state);
    statePill.textContent = waiting(task) ? '等待中' : WOC.stateLabel[task.state] || task.state;
    if (waiting(task)) {
      statePill.title = `${task.failReason || '等待中'} · 下次尝试 ${waitTime(task.nextAttemptAt)} · 等待次数 ${task.waitCount ?? 0}`;
    }
    state.appendChild(statePill);

    const step = document.createElement('td');
    step.className = 'step';
    step.textContent = task.lastStep || '—';

    const attempts = document.createElement('td');
    attempts.textContent = String(task.attempts == null ? '—' : task.attempts);

    const updated = document.createElement('td');
    updated.className = 'time';
    updated.textContent = WOC.fmtTime(task.updatedAt);

    tr.append(id, contact, kind, state, step, attempts, updated);
    tr.addEventListener('click', () => WOC.actions.select(task.taskId));
    tr.addEventListener('keydown', (event) => {
      if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        WOC.actions.select(task.taskId);
      }
    });
    return tr;
  }

  WOC.renderCounts = (queue = {}) => {
    const counts = {
      pending: queue.pending || 0,
      running: queue.running || 0,
      manual: queue.manual || 0,
      sent: queue.sent || 0,
      verified: queue.verified || 0,
      failed: queue.failed || 0,
      cancelled: queue.cancelled || 0,
    };
    counts.all = Object.values(counts).reduce((a, b) => a + b, 0);
    const set = (id, value) => { const el = WOC.el(id); if (el) el.textContent = value; };
    set('statPending', counts.pending);
    set('statRunning', counts.running);
    set('statManual', counts.manual);
    set('statSent', counts.sent);
    const navPending = WOC.el('navPending');
    if (navPending) {
      navPending.textContent = counts.pending;
      navPending.hidden = counts.pending === 0;
    }
    const tabs = WOC.el('stateTabs');
    if (tabs) {
      tabs.querySelectorAll('[data-count]').forEach((el) => {
        const key = el.dataset.count;
        if (key in counts) el.textContent = counts[key];
      });
    }
  };

  WOC.renderTasks = () => {
    const state = WOC.state;
    const body = WOC.el('taskBody');
    const empty = WOC.el('listEmpty');
    const sub = WOC.el('listSub');
    if (!body || !empty) return;
    body.replaceChildren(...state.tasks.map(makeRow));
    const hasToken = !!state.token;
    const noTasks = state.tasks.length === 0;
    empty.hidden = !noTasks;
    const total = Array.isArray(state.filtered) ? state.filtered.length : state.tasks.length;
    if (sub) sub.textContent = hasToken ? `共 ${total} 条` : '连接后查看任务';

    if (!noTasks) return;
    const title = WOC.el('emptyTitle');
    const text = WOC.el('emptyText');
    const action = WOC.el('emptyAction');
    if (!hasToken) {
      state.emptyMode = 'connect';
      title.textContent = '尚未连接执行器';
      text.textContent = '输入 .env 里的 WOC_EXECUTOR_TOKEN 后，任务会显示在这里。';
      action.textContent = '连接设置';
    } else if (state.filter) {
      state.emptyMode = 'all';
      title.textContent = '当前筛选下暂无任务';
      text.textContent = '切换回「全部」查看其它状态的任务。';
      action.textContent = '查看全部';
    } else {
      state.emptyMode = 'create';
      title.textContent = '暂无任务';
      text.textContent = '手动创建一条发送任务，执行器会按队列串行处理。';
      action.textContent = '新建任务';
    }
  };

  function sectionTitle(text) {
    const title = document.createElement('div');
    title.className = 'section-title';
    title.textContent = text;
    return title;
  }

  function fact(label, value, cls) {
    const item = document.createElement('span');
    item.className = 'fact';
    const l = document.createElement('b');
    l.textContent = label;
    const v = document.createElement('em');
    if (cls) v.classList.add(cls);
    v.textContent = value == null || value === '' ? '—' : String(value);
    item.append(l, v);
    return item;
  }

  function idLine(task) {
    const line = document.createElement('div');
    line.className = 'task-line';
    const label = document.createElement('span');
    label.textContent = 'ID';
    const code = document.createElement('code');
    code.textContent = WOC.shortId(task.taskId);
    code.title = task.taskId;
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'icon-btn';
    copy.title = '复制完整任务 ID';
    copy.setAttribute('aria-label', '复制完整任务 ID');
    copy.appendChild(WOC.icon('copy'));
    copy.addEventListener('click', () => WOC.copyText(task.taskId));
    line.append(label, code, copy);
    return line;
  }

  function manualBox() {
    const box = document.createElement('div');
    box.className = 'manual-box';
    const h4 = document.createElement('h4');
    h4.textContent = '需要人工确认';
    const p = document.createElement('p');
    p.textContent = '核对微信里的实际结果后处理；页面不会自动重发。';
    const note = document.createElement('input');
    note.id = 'resolveNote';
    note.className = 'note-input';
    note.placeholder = '备注（可选）';
    note.maxLength = 500;
    note.value = WOC.state.resolveNote || '';
    note.addEventListener('input', () => { WOC.state.resolveNote = note.value; });
    const actions = document.createElement('div');
    actions.className = 'manual-actions';
    const mk = (label, resolution, cls) => {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn btn-sm' + (cls ? ' ' + cls : '');
      button.textContent = label;
      button.addEventListener('click', () => WOC.actions.resolve(resolution));
      return button;
    };
    actions.append(
      mk('确认已发', 'sent', 'btn-primary'),
      mk('确认未发', 'not_sent'),
      mk('取消任务', 'cancelled', 'btn-danger')
    );
    box.append(h4, p, note, actions);
    return box;
  }

  function payloadBlock(task) {
    if (task.kind === 'image') {
      const b64 = (task.payload && task.payload.base64) || '';
      const summary = document.createElement('div');
      summary.className = 'image-summary';
      summary.appendChild(WOC.icon('doc'));
      const text = document.createElement('span');
      text.textContent = `${(task.payload && task.payload.mime) || '图片'} · 约 ${Math.round((b64.length * 0.75) / 1024)} KB（不在页面渲染原图）`;
      summary.appendChild(text);
      return summary;
    }
    const pre = document.createElement('pre');
    pre.className = 'code-block body-block';
    pre.textContent = (task.payload && task.payload.text) || '';
    return pre;
  }

  function eventList(events) {
    if (!events.length) {
      const no = document.createElement('div');
      no.className = 'muted';
      no.style.fontSize = '11.5px';
      no.textContent = '暂无事件';
      return no;
    }
    const list = document.createElement('ul');
    list.className = 'timeline';
    for (const [index, event] of events.entries()) {
      const li = document.createElement('li');
      li.className = 'event' + (event.level === 'warn' ? ' warn' : event.level === 'error' ? ' error' : '');
      const head = document.createElement('div');
      head.className = 'event-head';
      const step = document.createElement('span');
      step.className = 'event-step';
      step.textContent = event.step;
      const time = document.createElement('span');
      time.className = 'event-time';
      const previous = events[index - 1]?.created_at;
      const current = event.created_at;
      time.textContent = Number.isFinite(current) ? WOC.fmtTime(current) : '—';
      if (Number.isFinite(previous) && Number.isFinite(current) && current >= previous) {
        time.textContent += ` · +${Number((current - previous).toFixed(3))}秒`;
        time.title = '距上一事件的耗时';
      }
      head.append(step, time);
      li.appendChild(head);
      if (event.detail) {
        const detail = document.createElement('div');
        detail.className = 'event-detail';
        detail.textContent = event.detail;
        li.appendChild(detail);
      }
      list.appendChild(li);
    }
    return list;
  }

  WOC.setDetailTab = (tab) => {
    const next = tab === 'events' ? 'events' : 'overview';
    WOC.state.detailTab = next;
    const tabs = WOC.el('detailTabs');
    if (tabs) {
      tabs.querySelectorAll('.detail-tab').forEach((button) => {
        const active = button.dataset.detailTab === next;
        button.classList.toggle('active', active);
        button.setAttribute('aria-selected', active ? 'true' : 'false');
      });
    }
    const content = WOC.el('detailContent');
    if (content) {
      content.querySelectorAll('.detail-pane').forEach((pane) => {
        pane.hidden = pane.dataset.pane !== next;
      });
    }
  };

  WOC.renderDetail = (task, events = []) => {
    const empty = WOC.el('detailEmpty');
    const content = WOC.el('detailContent');
    const sub = WOC.el('detailSub');
    const title = WOC.el('detailTitle');
    const panel = WOC.el('detailPanel');
    const tabs = WOC.el('detailTabs');
    if (!empty || !content) return;
    empty.hidden = true;
    content.hidden = false;
    if (panel) panel.classList.add('has-task');
    if (title) title.textContent = task.contact || '（未命名）';
    if (sub) {
      sub.replaceChildren();
      const pill = document.createElement('span');
      pill.className = 'state-pill ' + WOC.stateClass(task.state);
      pill.textContent = WOC.stateLabel[task.state] || task.state;
      const typeTag = document.createElement('span');
      typeTag.className = 'type-tag';
      typeTag.textContent = WOC.kindLabel(task.kind);
      sub.append(pill, typeTag);
      if (task.dryRun) {
        const dry = document.createElement('span');
        dry.className = 'type-tag';
        dry.textContent = 'dryRun';
        sub.appendChild(dry);
      }
      const updated = document.createElement('span');
      updated.className = 'detail-updated';
      updated.textContent = `更新 ${WOC.fmtTime(task.updatedAt)}`;
      sub.appendChild(updated);
    }
    if (tabs) tabs.hidden = false;
    const count = WOC.el('detailEventCount');
    if (count) count.textContent = String(events.length);
    content.replaceChildren();

    const overview = document.createElement('div');
    overview.className = 'detail-pane';
    overview.dataset.pane = 'overview';
    overview.appendChild(idLine(task));
    if (task.state === 'manual') overview.appendChild(manualBox());

    const facts = document.createElement('div');
    facts.className = 'detail-facts';
    facts.append(
      fact('步骤', task.lastStep),
      fact('尝试', task.attempts),
      fact('发送占位', task.sendAttempted ? '已写前日志' : '未发送', task.sendAttempted ? 'bad' : 'good')
    );
    const times = document.createElement('div');
    times.className = 'detail-times';
    times.textContent = `创建 ${WOC.fmtTime(task.createdAt)} · 更新 ${WOC.fmtTime(task.updatedAt)}`;
    overview.append(facts, times);

    if (waiting(task)) {
      const box = document.createElement('div');
      box.className = 'manual-box';
      const title = document.createElement('h4');
      title.textContent = `等待原因：${task.failReason || '—'}`;
      const schedule = document.createElement('p');
      schedule.textContent = `等待次数 ${task.waitCount ?? 0} · 下次尝试 ${waitTime(task.nextAttemptAt)}`;
      if (task.waitDeadline != null) schedule.textContent += ` · 等待截止 ${waitTime(task.waitDeadline)}`;
      const cancel = document.createElement('button');
      cancel.type = 'button';
      cancel.className = 'btn btn-sm btn-danger';
      cancel.textContent = '取消任务';
      cancel.addEventListener('click', () => WOC.actions.resolve('cancelled', task));
      box.append(title, schedule, cancel);
      overview.appendChild(box);
    }

    overview.appendChild(sectionTitle('正文'));
    overview.appendChild(payloadBlock(task));

    if (task.state === 'verified' && task.dryRun) {
      const note = document.createElement('div');
      note.className = 'dry-note';
      note.textContent = 'dry-run：已搜索并校验标题，未输入、未发送。';
      overview.appendChild(note);
    }

    if (task.failureStep) facts.appendChild(fact('失败阶段', task.failureStep));
    const addReason = (label, text, failure) => {
      if (!text) return;
      const pre = document.createElement('pre');
      pre.className = failure ? 'code-block fail-block' : 'code-block';
      pre.textContent = text;
      overview.append(sectionTitle(label), pre);
    };
    if (task.state === 'manual') {
      addReason('原始原因', task.originalFailure || task.failReason, true);
    } else {
      addReason('原始原因', task.originalFailure, true);
      if (['sent', 'cancelled', 'verified', 'failed'].includes(task.state)) {
        const resolution = {
          CANCELLED: '用户取消', MANUAL_NOT_SENT: '人工确认未发送',
          MANUAL_CANCELLED: '人工取消', MANUAL_RESOLVED_SENT: '人工确认已发送',
        }[task.lastStep];
        addReason('处理结果', resolution || task.failReason, false);
        if (resolution && task.failReason !== task.lastStep) addReason('处理备注', task.failReason, false);
      } else if (task.state !== 'pending') {
        addReason('失败原因', task.failReason, true);
      }
    }

    const eventsPane = document.createElement('div');
    eventsPane.className = 'detail-pane';
    eventsPane.dataset.pane = 'events';
    eventsPane.hidden = true;
    eventsPane.appendChild(eventList(events));

    content.append(overview, eventsPane);
    WOC.setDetailTab(WOC.state.detailTab);
  };
})();
