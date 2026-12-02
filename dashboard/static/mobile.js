// CodeImpact mobile companion (/m): a read-mostly view of the work done on the website -
// impact analyses, repository questions, Watchdog activity and alerts.
// Everything rendered from the server goes through textContent (never innerHTML).
(() => {
  'use strict';
  const API = '/api/mobile/v1';
  const TITLES = { home: 'Home', analyses: 'Analyses', questions: 'Questions', alerts: 'Alerts', more: 'More' };
  const state = {
    csrf: '', user: null, perms: new Set(), tab: 'home', loaded: {},
    analysisFilter: { risk: '', trigger: '', repository: '' }, analysisLimit: 30, installPrompt: null
  };
  const can = permission => state.perms.has(permission);
  const $ = selector => document.querySelector(selector);

  // ---------- small DOM helpers ----------
  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }
  function append(parent, ...children) { children.filter(Boolean).forEach(child => parent.append(child)); return parent; }
  function pill(text, kind) {
    if (!text) return null;
    return el('span', `m-pill ${String(kind || text).toLowerCase().replace(/[^a-z_]/g, '')}`, text);
  }
  function button(label, onClick, className = '') {
    const node = el('button', `m-btn ${className}`.trim(), label);
    node.type = 'button';
    node.addEventListener('click', onClick);
    return node;
  }
  function section(title, ...children) {
    const wrap = el('section', 'm-section');
    if (title) wrap.append(el('h3', 'm-section-title', title));
    return append(wrap, ...children);
  }
  function empty(text) { return el('div', 'm-empty', text); }
  function loading() { return el('div', 'm-empty', 'Loading…'); }
  function failure(message, retry) {
    const box = el('div', 'm-empty m-failed', message);
    if (retry) box.append(button('Try again', retry, 'small'));
    return box;
  }
  function ago(value) {
    const time = new Date(value);
    if (!value || Number.isNaN(time.valueOf())) return '';
    const seconds = Math.round((Date.now() - time) / 1000);
    if (seconds < 60) return 'just now';
    if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)} h ago`;
    if (seconds < 172800) return 'yesterday';
    const sameYear = time.getFullYear() === new Date().getFullYear();
    return time.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: sameYear ? undefined : 'numeric' });
  }
  function card({ title, meta, body, status, statusKind, onClick }) {
    const node = el(onClick ? 'button' : 'div', 'm-card');
    if (onClick) { node.type = 'button'; node.addEventListener('click', onClick); }
    const top = el('div', 'm-card-top');
    append(top, el('strong', 'm-card-title', title), pill(status, statusKind));
    append(node, top, meta ? el('div', 'm-card-meta', meta) : null, body ? el('p', 'm-card-body', body) : null);
    return node;
  }
  let toastTimer;
  function toast(message, kind = '') {
    const node = $('#mToast');
    node.textContent = message;
    node.className = `m-toast show ${kind}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { node.className = 'm-toast'; }, 4000);
  }

  // ---------- API with CSRF and session handling ----------
  async function api(path, options = {}, retried = false) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = new Headers(options.headers || {});
    if (options.body) headers.set('Content-Type', 'application/json');
    if (method !== 'GET' && state.csrf) headers.set('X-CSRF-Token', state.csrf);
    const response = await fetch(`${API}${path}`, { ...options, method, headers, credentials: 'same-origin' });
    if (response.status === 204) return null;
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      // Another tab or the installed app rotated the session's CSRF token: refresh and retry once.
      if (response.status === 403 && body.error?.code === 'csrf_failed' && !retried) {
        const status = await api('/auth/status', {}, true).catch(() => null);
        if (status?.authenticated) { state.csrf = status.csrf_token; return api(path, options, true); }
      }
      if (response.status === 401 && !path.startsWith('/auth/')) signedOut();
      const error = new Error(body.error?.message || `Request failed (${response.status})`);
      error.status = response.status;
      throw error;
    }
    return body.data;
  }

  // ---------- sign in ----------
  function openSignIn(initialized = true) {
    $('#mSignInHelp').textContent = initialized
      ? 'Use the account you use on the CodeImpact website.'
      : 'No account exists yet. Create the first administrator on the computer running CodeImpact (setup.bat), then sign in here.';
    const dialog = $('#mSignIn');
    if (!dialog.open) dialog.showModal();
  }
  function signedOut() {
    state.user = null; state.csrf = ''; state.perms = new Set(); state.loaded = {};
    $('#mWho').textContent = 'Not signed in';
    updateBadge(0);
    openSignIn(true);
  }
  async function establish() {
    try {
      const status = await api('/auth/status');
      if (!status.authenticated) { openSignIn(status.initialized); return false; }
      state.user = status.user;
      state.csrf = status.csrf_token;
      state.perms = new Set(status.permissions || []);
      $('#mWho').textContent = `${status.user.username} · ${status.user.role.replace('_', ' ')}`;
      if ($('#mSignIn').open) $('#mSignIn').close();
      return true;
    } catch (error) {
      render(state.tab, failure('CodeImpact is not reachable right now.', () => start()));
      return false;
    }
  }
  async function signIn(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    $('#mSignInError').textContent = '';
    try {
      await api('/auth/login', { method: 'POST', body: JSON.stringify({ username: data.get('username'), password: data.get('password') }) });
      form.reset();
      await start();
    } catch (error) {
      $('#mSignInError').textContent = error.message;
    }
  }

  // ---------- navigation ----------
  function screen(name) { return document.querySelector(`[data-screen="${name}"]`); }
  function render(name, ...children) { screen(name).replaceChildren(...children.filter(Boolean)); }
  function showTab(name, { reload = false } = {}) {
    state.tab = name;
    document.querySelectorAll('.m-screen').forEach(node => { node.hidden = node.dataset.screen !== name; });
    document.querySelectorAll('.m-tabbar button').forEach(node => {
      if (node.dataset.tab === name) node.setAttribute('aria-current', 'page'); else node.removeAttribute('aria-current');
    });
    $('#mTitle').textContent = TITLES[name];
    window.scrollTo(0, 0);
    if (state.user && (reload || !state.loaded[name])) LOADERS[name]();
  }
  function openDetail(title, builder) {
    $('#mDetailTitle').textContent = title;
    const body = $('#mDetailBody');
    body.replaceChildren(loading());
    $('#mDetail').hidden = false;
    document.body.classList.add('m-detail-open');
    // A history entry lets the phone's Back button close the detail view.
    if (!history.state?.detail) history.pushState({ detail: true }, '');
    body.scrollTop = 0;
    builder(body);
  }
  function closeDetail() {
    $('#mDetail').hidden = true;
    document.body.classList.remove('m-detail-open');
  }

  // ---------- Home ----------
  async function loadHome() {
    state.loaded.home = true;
    render('home', loading());
    try {
      const [overview, repos, activity, services] = await Promise.all([
        api('/overview'), api('/repositories'), api('/activity?limit=8'), api('/services').catch(() => null)]);
      const week = overview.activity_7d || {};
      const stats = el('div', 'm-stats');
      const stat = (value, label, onClick, warn) => {
        const node = el('button', `m-stat${warn ? ' warn' : ''}`);
        node.type = 'button';
        append(node, el('strong', '', value), el('span', '', label));
        node.addEventListener('click', onClick);
        return node;
      };
      append(stats,
        stat(week.analyses ?? 0, 'Analyses this week', () => {
          state.analysisFilter = { risk: '', trigger: '', repository: '' }; showTab('analyses', { reload: true });
        }),
        stat(week.high_risk ?? 0, 'High-risk changes', () => {
          state.analysisFilter = { risk: 'High', trigger: '', repository: '' }; showTab('analyses', { reload: true });
        }, week.high_risk > 0),
        stat(week.questions ?? 0, 'Questions this week', () => showTab('questions')),
        stat(overview.alerts.active, 'Active alerts', () => showTab('alerts'), overview.alerts.active > 0));

      const worker = services?.items?.find(item => item.id === 'watchdog_worker');
      const monitoring = overview.monitoring;
      const watchdog = card({
        title: 'Watchdog',
        meta: `${monitoring.enabled} monitored repositor${monitoring.enabled === 1 ? 'y' : 'ies'} · ${monitoring.pending_jobs} pending · ${monitoring.failed_jobs} failed`,
        status: worker ? (worker.state === 'running' ? 'running' : 'stopped') : null,
        onClick: () => showTab('more')
      });

      const repoList = el('div', 'm-list');
      repos.items.slice(0, 6).forEach(repo => repoList.append(card({
        title: repo.name,
        meta: `${repo.analyses} analys${repo.analyses === 1 ? 'is' : 'es'} · ${repo.questions} question${repo.questions === 1 ? '' : 's'}${repo.monitored ? ' · monitored' : ''} · ${ago(repo.last_activity)}`,
        status: repo.last_risk,
        onClick: () => { state.analysisFilter = { risk: '', trigger: '', repository: repo.name }; showTab('analyses', { reload: true }); }
      })));
      if (!repos.items.length) repoList.append(empty('No repositories yet. Run an impact analysis or ask a question on the website.'));

      const feed = el('div', 'm-list');
      activity.items.forEach(item => feed.append(activityCard(item)));
      if (!activity.items.length) feed.append(empty('Nothing has happened yet.'));

      render('home', stats, section('Watchdog', watchdog), section('Repositories', repoList), section('Recent activity', feed));
      updateBadge(overview.alerts.active);
    } catch (error) {
      if (error.status !== 401) render('home', failure(error.message, loadHome));
    }
  }
  function activityCard(item) {
    const labels = { analysis: 'Analysis', question: 'Question', watchdog: 'Watchdog', alert: 'Alert', backup: 'Backup' };
    const open = {
      analysis: () => openAnalysis(item.id),
      question: () => openQuestion(item.id),
      alert: () => showTab('alerts'),
      watchdog: () => showTab('alerts'),
      backup: () => showTab('more'),
    }[item.type];
    return card({ title: item.title, meta: `${labels[item.type]} · ${ago(item.time)}`, body: item.detail, status: item.status, onClick: open });
  }

  // ---------- Analyses ----------
  async function loadAnalyses() {
    state.loaded.analyses = true;
    const filter = state.analysisFilter;
    const chips = el('div', 'm-chips');
    const chip = (label, active, apply) => {
      const node = el('button', `m-chip${active ? ' active' : ''}`, label);
      node.type = 'button';
      node.addEventListener('click', () => { apply(); state.analysisLimit = 30; loadAnalyses(); });
      return node;
    };
    append(chips,
      chip('All', !filter.risk && !filter.trigger, () => { filter.risk = ''; filter.trigger = ''; }),
      chip('High', filter.risk === 'High', () => { filter.risk = 'High'; filter.trigger = ''; }),
      chip('Medium', filter.risk === 'Medium', () => { filter.risk = 'Medium'; filter.trigger = ''; }),
      chip('Low', filter.risk === 'Low', () => { filter.risk = 'Low'; filter.trigger = ''; }),
      chip('Watchdog', filter.trigger === 'watchdog', () => { filter.trigger = 'watchdog'; filter.risk = ''; }));
    if (filter.repository) chips.append(chip(`${filter.repository}  ✕`, true, () => { filter.repository = ''; }));
    const list = el('div', 'm-list');
    render('analyses', chips, list);
    list.append(loading());
    try {
      const params = new URLSearchParams({ limit: String(state.analysisLimit) });
      Object.entries(filter).forEach(([key, value]) => { if (value) params.set(key, value); });
      const data = await api(`/analyses?${params}`);
      list.replaceChildren();
      data.items.forEach(item => list.append(card({
        title: analysisTitle(item),
        meta: `${item.repository} · ${item.trigger === 'watchdog' ? `Watchdog${item.commit ? ` ${item.commit.slice(0, 7)}` : ''}` : 'Website'} · ${ago(item.created_at)}`,
        body: `${item.changed_count} changed · ${item.affected_count} affected · ${item.tests_count} test${item.tests_count === 1 ? '' : 's'} to run`,
        status: item.risk,
        onClick: () => openAnalysis(item.id)
      })));
      if (!data.items.length) list.append(empty(data.total ? 'No analyses match this filter.' : 'No impact analyses yet. Run one on the website.'));
      if (data.matching > data.items.length) {
        list.append(button(`Show more (${data.matching - data.items.length})`, () => { state.analysisLimit += 30; loadAnalyses(); }, 'block'));
      }
    } catch (error) {
      if (error.status !== 401) list.replaceChildren(failure(error.message, loadAnalyses));
    }
  }
  function analysisTitle(item) {
    // What the developer typed, otherwise what changed - never the generic engine summary.
    if (item.description) return item.description;
    const files = (item.changed_files || []).map(file => file.split(/[\\/]/).pop());
    if (!files.length) return item.summary;
    const extra = item.changed_count - Math.min(files.length, 2);
    return `${files.slice(0, 2).join(', ')}${extra > 0 ? ` +${extra} more` : ''}`;
  }
  function fileList(files) {
    const list = el('ul', 'm-files');
    files.forEach(file => list.append(el('li', '', file)));
    return list;
  }
  function openAnalysis(id) {
    openDetail('Impact analysis', async body => {
      try {
        const a = await api(`/analyses/${encodeURIComponent(id)}`);
        const source = a.trigger === 'watchdog' ? `Watchdog${a.commit ? ` · commit ${a.commit.slice(0, 10)}` : ''}` : 'Run on the website';
        const head = append(el('div', 'm-detail-hero'), pill(a.risk), el('h2', '', analysisTitle(a)),
          el('div', 'm-card-meta', `${a.repository} · ${source} · ${new Date(a.created_at).toLocaleString()}`));
        const parts = [head, section('Summary', el('p', 'm-text', a.explanation || a.summary))];
        parts.push(section(`Changed files (${a.changed_count})`, fileList(a.changed_files)));
        if (a.impacts.length) {
          const list = el('div', 'm-list');
          a.impacts.forEach(i => list.append(card({ title: i.file, status: i.risk, body: i.what_could_break || i.why })));
          parts.push(section(`What could break (${a.impacts.length})`, list));
        }
        if (a.tests.length) {
          const list = el('div', 'm-list');
          a.tests.forEach(t => {
            const node = card({ title: t.file, body: t.why_run || t.what_it_checks });
            if (t.command) node.append(el('code', 'm-command', t.command));
            list.append(node);
          });
          parts.push(section(`Tests to run (${a.tests.length})`, list));
        }
        if (a.fixes.length) {
          const list = el('div', 'm-list');
          a.fixes.forEach(f => {
            const node = card({ title: f.file });
            const steps = el('ol', 'm-steps');
            f.steps.forEach(step => steps.append(el('li', '', step)));
            node.append(steps);
            list.append(node);
          });
          parts.push(section('How to make it safe', list));
        }
        const ai = el('div', 'm-list');
        ai.append(card({ title: a.ai.model ? `${a.ai.provider || ''} ${a.ai.model}`.trim() : 'AI review', status: a.ai.status, body: a.ai.error }));
        a.ai.findings.forEach(f => ai.append(card({ title: f.file, status: f.risk, body: [f.reasoning, f.suggestion].filter(Boolean).join(' — ') })));
        parts.push(section('AI review', ai));
        if (a.warnings.length) parts.push(section('Notes', fileList(a.warnings)));
        body.replaceChildren(...parts);
      } catch (error) {
        body.replaceChildren(failure(error.message, () => openAnalysis(id)));
      }
    });
  }

  // ---------- Questions ----------
  async function loadQuestions() {
    state.loaded.questions = true;
    render('questions', loading());
    try {
      const data = await api('/questions?limit=50');
      const list = el('div', 'm-list');
      data.items.forEach(q => list.append(card({
        title: q.question,
        meta: `${repoLabel(q.repository)} · ${q.models.join(', ') || 'no model'} · ${ago(q.created_at)}`,
        body: q.preview, status: q.status, onClick: () => openQuestion(q.id)
      })));
      if (!data.items.length) list.append(empty('No questions yet. Ask one about a repository on the website and it appears here.'));
      render('questions', list);
    } catch (error) {
      if (error.status !== 401) render('questions', failure(error.message, loadQuestions));
    }
  }
  function repoLabel(path) {
    const text = String(path || '').trim();
    if (!text || text === '.' || text === './') return 'This project';
    const last = text.split(/[\\/]/).filter(Boolean).pop() || text;
    const pieces = last.split('__');
    return pieces.length === 3 ? `${pieces[1]}/${pieces[2]}` : last;
  }
  function answerText(text) {
    // Plain text with fenced code blocks shown as code; nothing is interpreted as HTML.
    const wrap = el('div', 'm-answer');
    String(text || '').split(/```[a-zA-Z0-9_-]*\n?/).forEach((chunk, index) => {
      if (!chunk.trim()) return;
      wrap.append(index % 2 ? el('pre', 'm-code', chunk.replace(/\n$/, '')) : el('p', 'm-text', chunk.trim()));
    });
    return wrap;
  }
  function openQuestion(id) {
    openDetail('Question', async body => {
      try {
        const q = await api(`/questions/${encodeURIComponent(id)}`);
        const head = append(el('div', 'm-detail-hero'), pill(q.status), el('h2', '', q.question),
          el('div', 'm-card-meta', `${repoLabel(q.repository)} · ${new Date(q.created_at).toLocaleString()}${q.asked_by ? ` · ${q.asked_by}` : ''}`));
        const parts = [head];
        q.answers.forEach(answer => {
          const node = el('div', 'm-card');
          append(node, append(el('div', 'm-card-top'), el('strong', 'm-card-title', answer.model || 'Model'), pill(answer.status)),
            answer.latency_seconds != null ? el('div', 'm-card-meta', [answer.provider, `${answer.latency_seconds}s`].filter(Boolean).join(' · ')) : null,
            answerText(answer.response));
          parts.push(node);
        });
        if (q.sources.length) parts.push(section('Sources', fileList(q.sources)));
        body.replaceChildren(...parts);
      } catch (error) {
        body.replaceChildren(failure(error.message, () => openQuestion(id)));
      }
    });
  }

  // ---------- Alerts ----------
  async function loadAlerts() {
    state.loaded.alerts = true;
    render('alerts', loading());
    try {
      const [alerts, notifications, jobs] = await Promise.all([api('/alerts?limit=50'), api('/notifications'), api('/monitoring/jobs?limit=20')]);
      const active = alerts.items.filter(a => !a.resolved_at);
      const resolved = alerts.items.filter(a => a.resolved_at).slice(0, 10);
      const activeList = el('div', 'm-list');
      active.forEach(a => {
        const node = card({ title: a.title, meta: `${a.category} · ${ago(a.created_at)}${a.acknowledged_at ? ' · acknowledged' : ''}`, body: a.message, status: a.severity });
        if (can('alerts.write')) {
          const actions = el('div', 'm-actions');
          if (!a.acknowledged_at) actions.append(button('Acknowledge', () => alertAction(a.id, 'acknowledge'), 'small'));
          actions.append(button('Resolve', () => alertAction(a.id, 'resolve'), 'small primary'));
          node.append(actions);
        }
        activeList.append(node);
      });
      if (!active.length) activeList.append(empty('No active alerts. All clear.'));
      const jobList = el('div', 'm-list');
      jobs.items.filter(j => j.status !== 'succeeded').slice(0, 10).forEach(j => jobList.append(card({
        title: `Commit ${j.commit_sha.slice(0, 10)}`, meta: `${j.attempts}/${j.max_attempts} attempts · ${ago(j.updated_at || j.created_at)}`,
        body: j.error || `${j.changed_files.length} changed file(s)`, status: j.status })));
      const parts = [];
      if (notifications.unread) {
        parts.push(append(el('div', 'm-note'), el('span', '', `${notifications.unread} unread notification${notifications.unread === 1 ? '' : 's'}`),
          button('Mark all read', () => markAllRead(notifications.items), 'small')));
      }
      parts.push(section(`Needs attention (${active.length})`, activeList));
      if (jobList.childElementCount) parts.push(section('Watchdog problems', jobList));
      if (resolved.length) {
        const list = el('div', 'm-list');
        resolved.forEach(a => list.append(card({ title: a.title, meta: `resolved ${ago(a.resolved_at)}`, status: 'resolved' })));
        parts.push(section('Recently resolved', list));
      }
      render('alerts', ...parts);
      updateBadge(active.length);
    } catch (error) {
      if (error.status !== 401) render('alerts', failure(error.message, loadAlerts));
    }
  }
  async function alertAction(id, action) {
    try {
      await api(`/alerts/${id}/${action}`, { method: 'POST' });
      toast(action === 'resolve' ? 'Alert resolved.' : 'Alert acknowledged.');
    } catch (error) { toast(error.message, 'error'); }
    state.loaded.home = false;
    loadAlerts();
  }
  async function markAllRead(items) {
    try {
      for (const item of items.filter(n => !n.read_at)) await api(`/notifications/${item.id}/read`, { method: 'POST' });
      toast('Notifications marked as read.');
    } catch (error) { toast(error.message, 'error'); }
    loadAlerts();
  }
  function updateBadge(count) {
    const tab = document.querySelector('.m-tabbar [data-tab="alerts"]');
    if (count) tab.dataset.badge = count > 9 ? '9+' : String(count); else delete tab.dataset.badge;
  }

  // ---------- More ----------
  async function loadMore() {
    state.loaded.more = true;
    render('more', loading());
    try {
      const [targets, services, backups] = await Promise.all([
        api('/monitoring/targets'), api('/services').catch(() => null), can('backup.read') ? api('/backups').catch(() => null) : null]);
      const account = card({ title: state.user.username, meta: `${state.user.role.replace('_', ' ')} account` });
      const accountActions = el('div', 'm-actions');
      if (state.installPrompt) accountActions.append(button('Install app', installApp, 'small'));
      accountActions.append(button('Sign out', signOut, 'small danger'));
      account.append(accountActions);

      const watch = el('div', 'm-list');
      targets.items.forEach(t => {
        const node = card({
          title: t.name,
          meta: `${repoLabel(t.repository)} · last scan ${ago(t.last_scan_at) || 'never'}${t.last_commit ? ` · ${t.last_commit.slice(0, 7)}` : ''}`,
          body: t.latest_error, status: t.enabled ? 'monitoring' : 'paused', statusKind: t.enabled ? 'running' : 'stopped'
        });
        if (can('monitoring.write')) {
          node.append(append(el('div', 'm-actions'), button(t.enabled ? 'Pause' : 'Resume', () => toggleTarget(t), 'small')));
        }
        watch.append(node);
      });
      if (!targets.items.length) watch.append(empty('No repositories are monitored. Add one from the command centre on the website.'));

      const health = el('div', 'm-list');
      (services?.items || []).forEach(s => health.append(card({ title: s.name, status: s.health, body: s.latest_error })));
      if (backups) {
        const latest = backups.items.find(b => b.status === 'completed');
        health.append(card({
          title: 'Latest backup', status: latest ? 'completed' : 'none',
          meta: latest ? `${ago(latest.completed_at || latest.created_at)} · ${latest.restore_tested_at ? 'restore tested' : 'restore not tested'}` : 'No backup yet'
        }));
      }

      const full = el('a', 'm-btn block', 'Open the full website');
      full.href = '/?full=1';
      full.addEventListener('click', rememberFullSite);
      render('more', section('Account', account), section('Watchdog', watch), section('System health', health), section('Website', full));
    } catch (error) {
      if (error.status !== 401) render('more', failure(error.message, loadMore));
    }
  }
  async function toggleTarget(target) {
    try {
      await api(`/monitoring/targets/${encodeURIComponent(target.id)}`, { method: 'PATCH', body: JSON.stringify({ enabled: !target.enabled }) });
      toast(target.enabled ? 'Monitoring paused.' : 'Monitoring resumed.');
    } catch (error) { toast(error.message, 'error'); }
    state.loaded.home = false;
    loadMore();
  }
  async function signOut() {
    try { await api('/auth/logout', { method: 'POST' }); } catch (_) { /* already signed out */ }
    document.querySelectorAll('.m-screen').forEach(node => node.replaceChildren());
    signedOut();
  }
  async function installApp() {
    if (!state.installPrompt) return;
    await state.installPrompt.prompt();
    state.installPrompt = null;
    loadMore();
  }
  function rememberFullSite() {
    try { localStorage.setItem('ci-ui', 'full'); } catch (_) { /* storage unavailable */ }
  }

  const LOADERS = { home: loadHome, analyses: loadAnalyses, questions: loadQuestions, alerts: loadAlerts, more: loadMore };

  // ---------- app shell ----------
  async function start() {
    if (await establish()) {
      state.loaded = {};
      showTab(state.tab, { reload: true });
    }
  }
  function setOnline() { $('#mOffline').hidden = navigator.onLine; }
  function serviceWorker() {
    if (!('serviceWorker' in navigator)) return;
    let reloading = false;
    navigator.serviceWorker.addEventListener('controllerchange', () => { if (!reloading) { reloading = true; location.reload(); } });
    const offer = worker => { $('#mUpdate').hidden = false; $('#mUpdateApply').onclick = () => worker.postMessage({ type: 'SKIP_WAITING' }); };
    navigator.serviceWorker.register('/service-worker.js').then(registration => {
      if (registration.waiting && navigator.serviceWorker.controller) offer(registration.waiting);
      registration.addEventListener('updatefound', () => {
        const incoming = registration.installing;
        incoming?.addEventListener('statechange', () => { if (incoming.state === 'installed' && navigator.serviceWorker.controller) offer(incoming); });
      });
      registration.update();
    }).catch(() => {});
  }

  document.addEventListener('DOMContentLoaded', () => {
    try { localStorage.setItem('ci-ui', 'mobile'); } catch (_) { /* storage unavailable */ }
    document.querySelectorAll('[data-full-site]').forEach(link => link.addEventListener('click', rememberFullSite));
    document.querySelectorAll('.m-tabbar button').forEach(node => node.addEventListener('click', () => {
      if (!$('#mDetail').hidden) { closeDetail(); if (history.state?.detail) history.back(); }
      showTab(node.dataset.tab, { reload: node.dataset.tab === state.tab });
    }));
    $('#mRefresh').addEventListener('click', () => { if (state.user) showTab(state.tab, { reload: true }); else start(); });
    $('#mBack').addEventListener('click', () => history.back());
    window.addEventListener('popstate', () => { if (!$('#mDetail').hidden) closeDetail(); });
    $('#mSignInForm').addEventListener('submit', signIn);
    $('#mSignIn').addEventListener('cancel', event => event.preventDefault());
    window.addEventListener('online', () => { setOnline(); if (state.user) showTab(state.tab, { reload: true }); });
    window.addEventListener('offline', setOnline);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && state.user && ['home', 'alerts'].includes(state.tab)) LOADERS[state.tab]();
    });
    window.addEventListener('beforeinstallprompt', event => { event.preventDefault(); state.installPrompt = event; });
    setOnline();
    serviceWorker();
    start();
  });
})();
