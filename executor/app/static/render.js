(() => {
  const WOC = window.WOC;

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
    statePill.textContent = WOC.stateLabel[task.state] || task.state;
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
    if (sub) sub.textContent = hasToken ? `共 ${state.tasks.length} 条` : '连接后查看任务';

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

  function metaItem(label, value, cls) {
    const item = document.createElement('div');
    item.className = 'meta-item';
    const l = document.createElement('span');
    l.className = 'meta-label';
    l.textContent = label;
    const v = document.createElement('span');
    v.className = 'meta-value' + (cls ? ' ' + cls : '');
    v.textContent = value == null || value === '' ? '—' : String(value);
    item.append(l, v);
    return item;
  }

  function sectionTitle(text) {
    const title = document.createElement('div');
    title.className = 'section-title';
    title.textContent = text;
    return title;
  }

  WOC.renderDetail = (task, events = []) => {
    const empty = WOC.el('detailEmpty');
    const content = WOC.el('detailContent');
    const sub = WOC.el('detailSub');
    if (!empty || !content) return;
    empty.hidden = true;
    content.hidden = false;
    if (sub) sub.textContent = `${task.contact} · ${WOC.stateLabel[task.state] || task.state}`;
    content.replaceChildren();

    const top = document.createElement('div');
    top.className = 'detail-top';
    const titleWrap = document.createElement('div');
    titleWrap.className = 'detail-title';
    const h3 = document.createElement('h3');
    h3.textContent = task.contact || '（未命名）';
    const subline = document.createElement('div');
    subline.className = 'detail-subline';
    const pill = document.createElement('span');
    pill.className = 'state-pill ' + WOC.stateClass(task.state);
    pill.textContent = WOC.stateLabel[task.state] || task.state;
    const typeTag = document.createElement('span');
    typeTag.className = 'type-tag';
    typeTag.textContent = WOC.kindLabel(task.kind);
    subline.append(pill, typeTag);
    if (task.dryRun) {
      const dry = document.createElement('span');
      dry.className = 'type-tag';
      dry.textContent = 'dryRun';
      subline.appendChild(dry);
    }
    titleWrap.append(h3, subline);
    top.appendChild(titleWrap);
    content.appendChild(top);

    const line = document.createElement('div');
    line.className = 'task-line';
    const idLabel = document.createElement('span');
    idLabel.textContent = 'ID';
    const idCode = document.createElement('code');
    idCode.textContent = task.taskId;
    const copy = document.createElement('button');
    copy.type = 'button';
    copy.className = 'icon-btn';
    copy.title = '复制任务 ID';
    copy.setAttribute('aria-label', '复制任务 ID');
    copy.appendChild(WOC.icon('copy'));
    copy.addEventListener('click', () => WOC.copyText(task.taskId));
    line.append(idLabel, idCode, copy);
    content.appendChild(line);

    const grid = document.createElement('div');
    grid.className = 'meta-grid';
    grid.append(
      metaItem('步骤', task.lastStep),
      metaItem('尝试', task.attempts),
      metaItem('发送占位', task.sendAttempted ? '已写前日志' : '未发送', task.sendAttempted ? 'bad' : 'good'),
      metaItem('状态', WOC.stateLabel[task.state] || task.state),
      metaItem('创建', WOC.fmtTime(task.createdAt)),
      metaItem('更新', WOC.fmtTime(task.updatedAt))
    );
    content.appendChild(grid);

    content.appendChild(sectionTitle('正文'));
    if (task.kind === 'image') {
      const b64 = (task.payload && task.payload.base64) || '';
      const summary = document.createElement('div');
      summary.className = 'image-summary';
      summary.appendChild(WOC.icon('doc'));
      const text = document.createElement('span');
      text.textContent = `${(task.payload && task.payload.mime) || '图片'} · 约 ${Math.round((b64.length * 0.75) / 1024)} KB（不在页面渲染原图）`;
      summary.appendChild(text);
      content.appendChild(summary);
    } else {
      const pre = document.createElement('pre');
      pre.className = 'code-block';
      pre.textContent = (task.payload && task.payload.text) || '';
      content.appendChild(pre);
    }

    if (task.state === 'verified' && task.dryRun) {
      const note = document.createElement('div');
      note.className = 'dry-note';
      note.textContent = 'dry-run 结果：已完成搜索、打开会话与标题校验；未输入正文、未按回车、未发送。';
      content.appendChild(note);
    }

    if (task.failReason) {
      content.appendChild(sectionTitle('失败原因'));
      const pre = document.createElement('pre');
      pre.className = 'code-block';
      pre.textContent = task.failReason;
      content.appendChild(pre);
    }

    content.appendChild(sectionTitle('事件'));
    if (!events.length) {
      const no = document.createElement('div');
      no.className = 'muted';
      no.style.fontSize = '11.5px';
      no.textContent = '暂无事件';
      content.appendChild(no);
    } else {
      const list = document.createElement('ul');
      list.className = 'timeline';
      for (const event of events) {
        const li = document.createElement('li');
        li.className = 'event' + (event.level === 'warn' ? ' warn' : event.level === 'error' ? ' error' : '');
        const head = document.createElement('div');
        head.className = 'event-head';
        const step = document.createElement('span');
        step.className = 'event-step';
        step.textContent = event.step;
        const time = document.createElement('span');
        time.className = 'event-time';
        time.textContent = WOC.fmtTime(event.created_at);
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
      content.appendChild(list);
    }

    if (task.state === 'manual') {
      const box = document.createElement('div');
      box.className = 'manual-box';
      const h4 = document.createElement('h4');
      h4.textContent = '需要人工确认';
      const p = document.createElement('p');
      p.textContent = '请在微信里核对这次发送结果，再选择下面的处理方式。页面不会自动重发。';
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
      content.appendChild(box);
    }
  };
})();
