(() => {
  const WOC = window.WOC = window.WOC || {};

  WOC.el = (id) => document.getElementById(id);

  WOC.icon = (name, cls = '') => {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', ('i ' + cls).trim());
    const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#i-' + name);
    svg.appendChild(use);
    return svg;
  };

  WOC.shortId = (id) => String(id || '').slice(0, 8);
  WOC.fmtTime = (sec) => {
    if (!sec) return '—';
    const d = new Date(sec * 1000);
    const now = new Date();
    const sameDay = d.toDateString() === now.toDateString();
    return sameDay
      ? d.toLocaleTimeString('zh-CN', { hour12: false, hour: '2-digit', minute: '2-digit' })
      : d.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
  };

  WOC.stateLabel = {
    pending: '待处理', running: '执行中', verified: '已校验',
    sent: '已发送', manual: '待人工', failed: '失败', cancelled: '已取消',
  };
  WOC.stateClass = (state) => 's-' + String(state || 'pending');
  WOC.kindLabel = (kind) => (kind === 'image' ? '图片' : '文本');

  WOC.toast = (() => {
    let timer = null;
    return (message, type = 'ok') => {
      const el = WOC.el('toast');
      if (!el) return;
      el.textContent = message;
      el.className = 'toast ' + type;
      el.hidden = false;
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => { el.hidden = true; }, 3200);
    };
  })();

  WOC.copyText = async (text) => {
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
      } else {
        const area = document.createElement('textarea');
        area.value = text;
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.appendChild(area);
        area.select();
        document.execCommand('copy');
        area.remove();
      }
      WOC.toast('已复制');
    } catch (e) {
      WOC.toast('复制失败', 'err');
    }
  };

  WOC.theme = (() => {
    const KEY = 'woc_executor_theme';
    function icon(theme) {
      const use = WOC.el('themeIcon') && WOC.el('themeIcon').querySelector('use');
      if (use) use.setAttribute('href', theme === 'dark' ? '#i-sun' : '#i-moon');
      const btn = WOC.el('themeBtn');
      if (btn) btn.title = theme === 'dark' ? '切换到浅色' : '切换到深色';
    }
    function apply(theme) {
      document.documentElement.dataset.theme = theme;
      try { localStorage.setItem(KEY, theme); } catch (e) {}
      icon(theme);
    }
    function current() {
      return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light';
    }
    function toggle() {
      apply(current() === 'dark' ? 'light' : 'dark');
    }
    function init() {
      icon(current());
      const btn = WOC.el('themeBtn');
      if (btn) btn.addEventListener('click', toggle);
    }
    return { apply, toggle, init, current };
  })();

  // Custom listbox: the menu is fixed to <body>, so it is never clipped by cards/drawers.
  const menu = () => WOC.el('selectMenu');
  let openSelect = null;

  function closeSelect() {
    if (!openSelect) return;
    const s = openSelect;
    openSelect = null;
    s.root.classList.remove('open');
    s.trigger.setAttribute('aria-expanded', 'false');
    const el = menu();
    if (el) { el.hidden = true; el.replaceChildren(); }
  }

  function positionMenu(s) {
    const el = menu();
    if (!el) return;
    const rect = s.trigger.getBoundingClientRect();
    const width = Math.max(rect.width, 190);
    const height = el.offsetHeight || 240;
    const left = Math.min(Math.max(8, rect.left), window.innerWidth - width - 8);
    const below = window.innerHeight - rect.bottom;
    const top = below < height + 12 && rect.top > height + 12
      ? rect.top - height - 6
      : rect.bottom + 6;
    el.style.width = width + 'px';
    el.style.left = left + 'px';
    el.style.top = top + 'px';
  }

  function openMenu(s) {
    if (s.disabled || !s.options.length) return;
    if (openSelect === s) { closeSelect(); return; }
    closeSelect();
    const el = menu();
    if (!el) return;
    openSelect = s;
    s.active = Math.max(0, s.options.findIndex((o) => o.value === s.value));
    el.replaceChildren();
    s.options.forEach((option, index) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'select-option';
      btn.setAttribute('role', 'option');
      btn.textContent = option.label;
      if (option.value === s.value) btn.classList.add('selected');
      if (option.disabled) btn.disabled = true;
      if (index === s.active) btn.classList.add('active');
      btn.addEventListener('click', () => {
        s.value = option.value;
        paint(s);
        closeSelect();
        s.onChange(option.value);
        s.trigger.focus();
      });
      el.appendChild(btn);
    });
    if (!s.options.length) {
      const empty = document.createElement('div');
      empty.className = 'select-empty';
      empty.textContent = '无可选项';
      el.appendChild(empty);
    }
    el.hidden = false;
    s.root.classList.add('open');
    s.trigger.setAttribute('aria-expanded', 'true');
    positionMenu(s);
  }

  function moveActive(s, delta) {
    if (!openSelect) return;
    const enabled = s.options.map((o, i) => ({ o, i })).filter((x) => !x.o.disabled);
    if (!enabled.length) return;
    const pos = enabled.findIndex((x) => x.i === s.active);
    const next = Math.max(0, Math.min(enabled.length - 1, (pos === -1 ? 0 : pos) + delta));
    s.active = enabled[next].i;
    const el = menu();
    if (el) {
      Array.from(el.children).forEach((child, i) => child.classList.toggle('active', i === s.active));
      const active = el.children[s.active];
      if (active && active.scrollIntoView) active.scrollIntoView({ block: 'nearest' });
    }
  }

  function paint(s) {
    const option = s.options.find((o) => o.value === s.value);
    s.valueEl.textContent = option ? option.label : s.placeholder;
    s.valueEl.classList.toggle('placeholder', !option);
    s.trigger.disabled = s.disabled;
    s.root.classList.toggle('disabled', s.disabled);
  }

  WOC.createSelect = (root, opts = {}) => {
    const s = {
      root,
      options: opts.options || [],
      value: opts.value != null ? opts.value : '',
      placeholder: opts.placeholder || '请选择',
      disabled: !!opts.disabled || !(opts.options || []).length,
      onChange: opts.onChange || (() => {}),
      active: 0,
    };
    root.classList.add('select');
    root.replaceChildren();
    const trigger = document.createElement('button');
    trigger.type = 'button';
    trigger.className = 'select-trigger';
    trigger.setAttribute('aria-haspopup', 'listbox');
    trigger.setAttribute('aria-expanded', 'false');
    const value = document.createElement('span');
    value.className = 'select-value';
    const chevron = WOC.icon('chevron', 'select-chevron');
    trigger.append(value, chevron);
    root.appendChild(trigger);
    s.trigger = trigger;
    s.valueEl = value;

    trigger.addEventListener('click', () => openMenu(s));
    trigger.addEventListener('keydown', (event) => {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        if (!openSelect) openMenu(s);
        else moveActive(s, event.key === 'ArrowDown' ? 1 : -1);
      } else if (event.key === 'Enter' || event.key === ' ') {
        event.preventDefault();
        if (!openSelect) openMenu(s);
        else {
          const option = s.options[s.active];
          if (option && !option.disabled) {
            s.value = option.value;
            paint(s);
            closeSelect();
            s.onChange(option.value);
          }
        }
      } else if (event.key === 'Escape' && openSelect) {
        event.preventDefault();
        closeSelect();
      }
    });

    const api = {
      get value() { return s.value; },
      get disabled() { return s.disabled; },
      setOptions(options, value) {
        s.options = options || [];
        if (value != null) s.value = value;
        if (!s.options.some((o) => o.value === s.value)) s.value = s.options[0] ? s.options[0].value : '';
        s.disabled = !!s.disabledForce || !s.options.length;
        paint(s);
      },
      setValue(value) {
        s.value = value;
        paint(s);
      },
      setDisabled(disabled) {
        s.disabledForce = disabled;
        s.disabled = !!disabled || !s.options.length;
        paint(s);
        if (s.disabled) closeSelect();
      },
      setPlaceholder(placeholder) {
        s.placeholder = placeholder;
        paint(s);
      },
      close: closeSelect,
    };
    paint(s);
    return api;
  };

  document.addEventListener('pointerdown', (event) => {
    if (!openSelect) return;
    const el = menu();
    if (openSelect.root.contains(event.target) || (el && el.contains(event.target))) return;
    closeSelect();
  }, true);
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && openSelect) {
      event.stopPropagation();
      closeSelect();
    }
  }, true);
  window.addEventListener('resize', closeSelect, { passive: true });
  window.addEventListener('scroll', (event) => {
    const el = menu();
    if (el && el.contains(event.target)) return;
    closeSelect();
  }, true);
})();
