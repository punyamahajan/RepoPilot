(() => {
  'use strict';
  const API = '/api/mobile/v1';
  const state = { csrf: '', user: null, initialized: true, installPrompt: null, permissions: new Set() };
  const can = permission => state.permissions.has(permission);

  // The original dashboard calls /api/* with plain fetch(). When it is used through a
  // proxy or VPN those routes need the operations session: attach its CSRF token to
  // same-origin writes, open sign-in on 401, and recover once from a rotated token.
  const nativeFetch = window.fetch.bind(window);
  const SAFE = ['GET', 'HEAD', 'OPTIONS'];
  window.fetch = async (input, init = {}) => {
    const request = input instanceof Request ? input : null;
    const url = new URL(request ? request.url : String(input), window.location.href);
    const method = String(init.method || (request ? request.method : 'GET')).toUpperCase();
    const sameOrigin = url.origin === window.location.origin;
    const withToken = () => {
      if (!sameOrigin || SAFE.includes(method) || !state.csrf) return init;
      const headers = new Headers(init.headers || (request ? request.headers : undefined));
      headers.set('X-CSRF-Token', state.csrf);
      return { ...init, headers };
    };
    let response = await nativeFetch(input, withToken());
    const legacyApi = sameOrigin && url.pathname.startsWith('/api/') && !url.pathname.startsWith(API);
    if (!legacyApi) return response;
    if (response.status === 403 && state.user && !SAFE.includes(method)) {
      const body = await response.clone().json().catch(() => ({}));
      if (body.code === 'csrf_failed') {
        const status = await api('/auth/status').catch(() => null);
        if (status && status.authenticated) { state.csrf = status.csrf_token; response = await nativeFetch(input, withToken()); }
      }
    }
    if (response.status === 401) showAuth();
    return response;
  };
  const $ = selector => document.querySelector(selector);
  const $$ = selector => [...document.querySelectorAll(selector)];

  function element(tag, className, text) {
    const value = document.createElement(tag);
    if (className) value.className = className;
    if (text !== undefined && text !== null) value.textContent = String(text);
    return value;
  }
  function replace(container, ...children) {
    container.replaceChildren(...children.filter(Boolean));
  }
  function formatTime(value) {
    if (!value) return 'Not yet';
    const date = new Date(value);
    return Number.isNaN(date.valueOf()) ? 'Unavailable' : date.toLocaleString();
  }
  function pill(value) {
    return element('span', `cc-pill ${String(value || '').toLowerCase()}`, value || 'unknown');
  }
  function button(label, action, className = '') {
    const value = element('button', `cc-btn ${className}`.trim(), label);
    value.type = 'button';
    value.addEventListener('click', action);
    return value;
  }
  function row(title, meta, status, actions = []) {
    const wrapper = element('div', 'cc-row');
    const main = element('div', 'cc-row-main');
    main.append(element('strong', '', title), element('small', '', meta));
    const controls = element('div', 'cc-row-actions');
    if (status) controls.append(pill(status));
    actions.forEach(action => controls.append(action));
    wrapper.append(main, controls);
    return wrapper;
  }
  let toastTimer = null;
  function notify(message, kind = 'info') {
    const toast = $('#ccToast');
    if (!toast) return;
    toast.textContent = message;
    toast.className = `cc-toast visible ${kind}`;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.className = 'cc-toast'; }, 6000);
  }
  function empty(message) { return element('div', 'cc-empty', message); }
  function errorView(message) { return element('div', 'cc-error', message); }
  function card(label, value, detail) {
    const wrapper = element('div', 'cc-card');
    wrapper.append(element('h5', '', label), element('div', 'cc-value', value));
    if (detail) wrapper.append(element('div', 'cc-meta', detail));
    return wrapper;
  }

  async function api(path, options = {}, retried = false) {
    const method = (options.method || 'GET').toUpperCase();
    const headers = new Headers(options.headers || {});
    if (options.body && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json');
    if (!['GET', 'HEAD'].includes(method) && state.csrf) headers.set('X-CSRF-Token', state.csrf);
    const response = await fetch(`${API}${path}`, { ...options, method, headers, credentials: 'same-origin' });
    if (response.status === 204) return null;
    const body = await response.json().catch(() => ({ error: { message: 'Invalid server response.' } }));
    if (!response.ok) {
      // Another tab (or the installed app) refreshed the session's CSRF token.
      // Fetch the current one and retry the request exactly once.
      if (response.status === 403 && body.error?.code === 'csrf_failed' && !retried && state.user) {
        const status = await api('/auth/status', {}, true).catch(() => null);
        if (status && status.authenticated) {
          state.csrf = status.csrf_token;
          return api(path, options, true);
        }
      }
      if (response.status === 401) showAuth();
      const failure = new Error(body.error?.message || `Request failed (${response.status}).`);
      failure.code = body.error?.code;
      failure.status = response.status;
      throw failure;
    }
    return body.data;
  }

  function setConnection(label, mode) {
    const badge = $('#ccConnection');
    if (!badge) return;
    badge.textContent = label;
    badge.className = `cc-connection ${mode || ''}`.trim();
  }
  function setOffline() {
    const offline = !navigator.onLine;
    $('#ccOffline')?.classList.toggle('visible', offline);
    if (offline) setConnection('Offline', 'offline');
    else if (state.user) setConnection('Live', 'online');
  }

  function openDialog(dialog) {
    if (typeof dialog.showModal === 'function') {
      if (!dialog.open) dialog.showModal();
    } else dialog.setAttribute('open', '');
  }
  function showAuth() {
    const title = $('#ccAuthTitle');
    const help = $('#ccAuthHelp');
    title.textContent = state.initialized ? 'Sign in to operations' : 'Create the first administrator';
    help.textContent = state.initialized
      ? 'Use an authorized CodeImpact account.'
      : 'Initial setup is restricted to the machine running CodeImpact. Use a unique password with at least 12 characters.';
    openDialog($('#ccAuthDialog'));
  }
  function closeAuth() {
    const dialog = $('#ccAuthDialog');
    if (typeof dialog.close === 'function') dialog.close();
    else dialog.removeAttribute('open');
  }

  async function establishSession() {
    try {
      const status = await api('/auth/status');
      state.initialized = status.initialized;
      if (!status.authenticated) {
        setConnection('Sign in required', '');
        showAuth();
        return false;
      }
      state.user = status.user;
      state.csrf = status.csrf_token;
      state.permissions = new Set(status.permissions || []);
      applyPermissions();
      $('#ccIdentity').textContent = `${state.user.username} · ${state.user.role.replace('_', ' ')}`;
      $('#ccUserDetail').textContent = `${state.user.username} (${state.user.role.replace('_', ' ')})`;
      setConnection('Live', 'online');
      closeAuth();
      return true;
    } catch (failure) {
      setConnection('Unavailable', 'offline');
      return false;
    }
  }

  function applyPermissions() {
    $$('[data-cc-requires]').forEach(node => { node.hidden = !can(node.dataset.ccRequires); });
  }

  async function handleAuth(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const credentials = { username: data.get('username'), password: data.get('password') };
    const output = $('#ccAuthError');
    output.textContent = '';
    try {
      if (!state.initialized) {
        await api('/auth/bootstrap', { method: 'POST', body: JSON.stringify(credentials) });
        state.initialized = true;
      }
      const login = await api('/auth/login', { method: 'POST', body: JSON.stringify(credentials) });
      state.user = login.user;
      state.csrf = login.csrf_token;
      form.reset();
      closeAuth();
      await establishSession();
      // A remote, signed-out visitor was served the page without private evidence.
      if (document.body.dataset.restricted === 'true') { window.location.reload(); return; }
      await loadAll();
    } catch (failure) {
      output.textContent = failure.message;
    }
  }

  function renderOverview(data) {
    const pane = $('[data-cc-pane="overview"]');
    const grid = element('div', 'cc-grid four');
    grid.append(
      card('System', data.status, 'Live application status'),
      card('Saved analyses', data.reports.reports, data.reports.available ? 'Report store available' : `Storage ${data.reports.storage_status}`),
      card('Active alerts', data.alerts.active, `${data.notifications ? data.notifications.unread : 0} unread notification(s)`),
      card('Watchdog jobs', data.monitoring.pending_jobs, `${data.monitoring.enabled} monitored target(s)`),
      card('CPU', `${data.system.cpu_percent}%`, 'Current host measurement'),
      card('Memory', `${data.system.memory_percent}%`, 'Current host measurement'),
      card('Disk', `${data.system.disk_percent}%`, 'Operational storage volume'),
      card('Database', data.system.database.available ? 'Healthy' : 'Unavailable', `Schema ${data.system.database.schema_version || 'unknown'}`)
    );
    const recent = element('div', 'cc-list cc-wide');
    const reports = data.reports.recent_reports || [];
    recent.append(element('div', 'cc-toolbar', ''));
    recent.firstChild.append(element('h4', '', 'Latest analyses'));
    reports.forEach(report => recent.append(row(
      report.summary || report.id,
      `${formatTime(report.created_at)} · ${(report.changed_files || []).length} changed file(s)`,
      report.risk
    )));
    if (!reports.length) recent.append(empty(data.reports.available ? 'No analyses have been saved yet.' : 'Report storage is unavailable.'));
    replace(pane, grid, recent);
  }

  function renderReports(data) {
    const pane = $('[data-cc-pane="reports"]');
    const toolbar = element('div', 'cc-toolbar');
    toolbar.append(element('h4', '', `Saved analysis reports (${data.total})`));
    const list = element('div', 'cc-list');
    const reports = data.items || [];
    if (!data.available) list.append(errorView(`Report storage is ${data.storage_status}.`));
    reports.forEach(report => {
      const actions = [];
      if (report.id) {
        const link = element('a', 'cc-btn', 'Open report');
        link.href = `/api/reports/${encodeURIComponent(report.id)}`;
        link.target = '_blank';
        link.rel = 'noopener';
        actions.push(link);
      }
      list.append(row(report.summary || report.id, `${formatTime(report.created_at)} · ${report.repository || 'repository unavailable'}`, report.risk, actions));
    });
    if (!reports.length && data.available) list.append(empty('No saved reports are available.'));
    const skipped = (data.data_quality || {}).skipped_records || 0;
    replace(pane, toolbar, skipped ? element('div', 'cc-notice', `${skipped} report file(s) were skipped because they are not valid reports.`) : null, list);
  }

  function renderMetrics(data) {
    const target = $('#ccMetricsResult');
    const reportQuality = data.reports.data_quality || {};
    const evaluation = data.evaluation;
    replace(target,
      row('Observed report metrics', `${data.reports.reports} structurally valid · ${reportQuality.skipped_records || 0} skipped · storage ${data.reports.storage_status}`, data.reports.available ? 'available' : 'unavailable'),
      row('Saved evaluation evidence', evaluation.available ? `${evaluation.models.length} model aggregate(s)` : `No valid measured metrics · storage ${evaluation.storage_status}`, evaluation.available ? 'measured' : 'unavailable')
    );
  }

  function renderMonitoring(targets, jobs) {
    const targetList = $('#ccTargets');
    const jobList = $('#ccJobs');
    replace(targetList, element('div', 'cc-toolbar', ''));
    targetList.firstChild.append(element('h4', '', 'Monitoring targets'));
    targets.items.forEach(target => {
      const actions = [];
      if (can('monitoring.write')) {
        actions.push(button(target.enabled ? 'Pause' : 'Resume', () => mutateTarget(target.id, 'PATCH', { enabled: !target.enabled })));
        actions.push(button('Remove', () => {
          if (window.confirm(`Stop monitoring ${target.name} and delete its job history?`)) mutateTarget(target.id, 'DELETE');
        }, 'danger'));
      }
      targetList.append(row(
        target.name,
        `${target.repository} · Last scan ${formatTime(target.last_scan_at)}${target.last_commit ? ` · ${target.last_commit.slice(0, 12)}` : ''}${target.latest_error ? ` · ${target.latest_error}` : ''}`,
        target.enabled ? 'running' : 'stopped',
        actions
      ));
    });
    if (!targets.items.length) targetList.append(empty('No repositories are monitored. Add a validated repository above.'));
    replace(jobList, element('div', 'cc-toolbar', ''));
    jobList.firstChild.append(element('h4', '', 'Processing history'));
    jobs.items.slice(0, 20).forEach(job => jobList.append(row(
      `Commit ${job.commit_sha.slice(0, 12)}`,
      `${job.changed_files.length} changed file(s) · ${job.attempts}/${job.max_attempts} attempt(s)${job.error ? ` · ${job.error}` : ''}`,
      job.status
    )));
    if (!jobs.items.length) jobList.append(empty('No Watchdog work has been detected yet.'));
  }

  async function mutateTarget(id, method, body) {
    try {
      await api(`/monitoring/targets/${encodeURIComponent(id)}`, { method, body: body ? JSON.stringify(body) : undefined });
      notify(method === 'DELETE' ? 'Monitoring target removed.' : 'Monitoring target updated.');
      await loadMonitoring();
    } catch (failure) { notify(failure.message, 'error'); }
  }
  async function serviceControl(serviceId, operation) {
    try {
      const result = await api(`/services/${encodeURIComponent(serviceId)}/${operation}`, { method: 'POST', body: JSON.stringify({ confirm: true }) });
      notify(`${operation} ${result.status}.`);
    } catch (failure) { notify(failure.message, 'error'); }
    await loadServices().catch(() => {});
  }
  async function serviceHealth(serviceId) {
    try { await api(`/services/${encodeURIComponent(serviceId)}/health-check`, { method: 'POST' }); await loadServices(); }
    catch (failure) { notify(failure.message, 'error'); }
  }
  function renderServices(data) {
    const pane = $('[data-cc-pane="services"]');
    const toolbar = element('div', 'cc-toolbar');
    toolbar.append(element('h4', '', 'Detected application services'));
    const list = element('div', 'cc-list');
    data.items.forEach(service => {
      const detail = `${service.description} · ${service.identity}${service.latest_error ? ` · ${service.latest_error}` : ''}`;
      const controls = (service.operations || []).filter(item => item.id !== 'health_check');
      const supported = controls.filter(item => item.supported).map(item => item.id);
      const controlNote = supported.length ? ` · Controls: ${supported.join(', ')}` : ' · Start/stop/restart not configured on this host';
      const actions = can('services.health') ? [button('Health check', () => serviceHealth(service.id))] : [];
      if (can('services.control')) {
        supported.forEach(operation => actions.push(button(operation[0].toUpperCase() + operation.slice(1), () => {
          if (window.confirm(`${operation} ${service.name}?`)) serviceControl(service.id, operation);
        }, operation === 'stop' ? 'danger' : '')));
      }
      list.append(row(service.name, detail + controlNote, service.health, actions));
    });
    replace(pane, toolbar, list);
  }

  async function mutateAlert(id, action) {
    try { await api(`/alerts/${id}/${action}`, { method: 'POST' }); await loadAlerts(); }
    catch (failure) { notify(failure.message, 'error'); }
  }
  function renderAlerts(alertData, notifications) {
    const pane = $('[data-cc-pane="alerts"]');
    const toolbar = element('div', 'cc-toolbar');
    toolbar.append(element('h4', '', 'Alerts and notifications'));
    const list = element('div', 'cc-list');
    alertData.items.forEach(alert => {
      const actions = [];
      if (can('alerts.write') && !alert.acknowledged_at) actions.push(button('Acknowledge', () => mutateAlert(alert.id, 'acknowledge')));
      if (can('alerts.write') && !alert.resolved_at) actions.push(button('Resolve', () => mutateAlert(alert.id, 'resolve')));
      list.append(row(alert.title, `${formatTime(alert.created_at)} · ${alert.message}`, alert.resolved_at ? 'resolved' : alert.severity, actions));
    });
    if (!alertData.items.length) list.append(empty('No alerts have been recorded.'));
    const note = element('div', 'cc-notice', `${notifications.unread} unread of ${notifications.items.length} in-app notification(s). ${notifications.push && !notifications.push.configured ? notifications.push.detail : ''}`);
    const inbox = element('div', 'cc-list');
    inbox.append(element('div', 'cc-toolbar', ''));
    inbox.firstChild.append(element('h4', '', 'Notifications'));
    notifications.items.slice(0, 20).forEach(item => {
      const actions = item.read_at ? [] : [button('Mark read', () => readNotification(item.id))];
      inbox.append(row(item.title, `${formatTime(item.created_at)} · ${item.message}`, item.read_at ? 'read' : item.severity, actions));
    });
    if (!notifications.items.length) inbox.append(empty('No notifications.'));
    const alertsHeading = element('div', 'cc-toolbar', '');
    alertsHeading.append(element('h4', '', 'Alerts'));
    replace(pane, toolbar, note, inbox, alertsHeading, list);
    const badge = $('[data-cc-tab="alerts"]');
    if (badge) badge.textContent = notifications.unread ? `Alerts (${notifications.unread})` : 'Alerts';
  }

  async function readNotification(id) {
    try { await api(`/notifications/${id}/read`, { method: 'POST' }); await loadAlerts(); }
    catch (failure) { notify(failure.message, 'error'); }
  }
  async function backupAction(id, action) {
    try {
      const result = await api(`/backups/${id}/${action}`, { method: 'POST' });
      notify(action === 'verify' ? `Backup verified: ${result.files} file(s) match their checksums.` : `Isolated restore test passed: database ${result.database}, ${result.reports} report(s).`);
      await loadBackups();
    }
    catch (failure) { notify(failure.message, 'error'); }
  }
  function renderBackups(data) {
    const list = $('#ccBackups');
    const mirror = data.mirror || { configured: false, detail: '' };
    replace(list, element('div', 'cc-notice', mirror.configured
      ? `Mirror: ${mirror.directory} (${mirror.reachable ? 'reachable' : 'NOT reachable'}). ${mirror.detail}`
      : mirror.detail));
    data.items.forEach(item => {
      const actions = [];
      if (item.status === 'completed' && can('backup.verify')) {
        actions.push(button('Verify', () => backupAction(item.id, 'verify')));
        actions.push(button('Test recovery', () => backupAction(item.id, 'test-restore')));
      }
      list.append(row(item.filename, `${formatTime(item.created_at)} · ${item.size_bytes || 0} bytes · Verified ${formatTime(item.verified_at)} · Restore tested ${formatTime(item.restore_tested_at)}${item.error ? ` · ${item.error}` : ''}`, item.status, actions));
    });
    if (!data.items.length) list.append(empty('No backups exist yet. Create one to protect operational state and reports.'));
  }

  async function safeLoad(container, loader) {
    try { await loader(); }
    catch (failure) { if (container) replace(container, errorView(failure.message)); }
  }
  async function loadOverview() {
    const data = await api('/overview');
    renderOverview(data);
  }
  async function loadReports() { renderReports(await api('/reports?limit=50')); }
  async function loadMetrics() { renderMetrics(await api('/metrics')); }
  async function loadMonitoring() {
    const [targets, jobs] = await Promise.all([api('/monitoring/targets'), api('/monitoring/jobs')]);
    renderMonitoring(targets, jobs);
  }
  async function loadServices() { renderServices(await api('/services')); }
  async function loadAlerts() {
    const [alerts, notifications] = await Promise.all([api('/alerts'), api('/notifications')]);
    renderAlerts(alerts, notifications);
  }
  function renderUsers(data) {
    const list = $('#ccUsers');
    replace(list);
    data.items.forEach(user => {
      const actions = [];
      if (user.id !== state.user.id) {
        actions.push(button(user.active ? 'Deactivate' : 'Activate', () => userAction(user.id, 'active', { active: !user.active }), user.active ? 'danger' : ''));
        if (user.active_sessions) actions.push(button('Sign out sessions', () => userAction(user.id, 'revoke-sessions')));
      }
      list.append(row(`${user.username}`, `${user.role.replace('_', ' ')} · ${user.active_sessions} active session(s) · Last login ${formatTime(user.last_login_at)}`, user.active ? 'active' : 'disabled', actions));
    });
  }
  async function userAction(id, action, body) {
    try {
      await api(`/users/${encodeURIComponent(id)}/${action}`, { method: 'POST', body: JSON.stringify(body || {}) });
      notify('User updated.'); await loadUsers();
    } catch (failure) { notify(failure.message, 'error'); }
  }
  async function createUser(event) {
    event.preventDefault();
    const form = event.currentTarget;
    const values = new FormData(form);
    try {
      await api('/users', { method: 'POST', body: JSON.stringify({ username: values.get('username'), password: values.get('password'), role: values.get('role') }) });
      form.reset(); notify('User created.'); await loadUsers();
    } catch (failure) { notify(failure.message, 'error'); }
  }
  function renderAudit(data) {
    const list = $('#ccAudit');
    replace(list);
    data.items.slice(0, 30).forEach(entry => list.append(row(entry.action, `${formatTime(entry.created_at)} · ${entry.object_type}${entry.object_id ? ` ${entry.object_id}` : ''} · ${entry.remote_addr || 'unknown address'}`, entry.outcome)));
    if (!data.items.length) list.append(empty('No audit entries yet.'));
  }
  async function loadUsers() { if (can('users.manage')) renderUsers(await api('/users')); }
  async function loadAudit() { if (can('audit.read')) renderAudit(await api('/audit')); }
  async function loadBackups() { renderBackups(await api('/backups')); }
  async function loadAll() {
    await Promise.all([
      safeLoad($('[data-cc-pane="overview"]'), loadOverview),
      safeLoad($('[data-cc-pane="reports"]'), loadReports),
      safeLoad($('#ccMetricsResult'), loadMetrics),
      safeLoad($('#ccTargets'), loadMonitoring),
      safeLoad($('[data-cc-pane="services"]'), loadServices),
      safeLoad($('[data-cc-pane="alerts"]'), loadAlerts),
      safeLoad($('#ccBackups'), loadBackups),
      safeLoad($('#ccUsers'), loadUsers),
      safeLoad($('#ccAudit'), loadAudit)
    ]);
  }

  async function companyFit(event) {
    event.preventDefault();
    const profile = new FormData(event.currentTarget).get('profile');
    const target = $('#ccCompanyResult');
    try {
      const data = await api('/company/fit', { method: 'POST', body: JSON.stringify({ profile }) });
      const dimensions = data.fit.dimensions.map(item => `${item.name}: ${item.score}/100`).join(' · ');
      replace(target, row(`${data.label}: ${data.fit.overall}/100`, dimensions, 'estimate'));
    } catch (failure) { replace(target, errorView(failure.message)); }
  }
  async function calculateRoi(event) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    const target = $('#ccRoiResult');
    try {
      const data = await api('/company/roi', { method: 'POST', body: JSON.stringify({
        parameters: { engineers: Number(values.get('engineers')) }, currency: values.get('currency'), all_scenarios: true
      }) });
      const cards = Object.entries(data).map(([name, result]) => card(name, `${result.money.currency} ${result.money.net_year.toLocaleString()}`, `${result.workforce.hours_saved_month} assumed hours/month · ${result.money.roi_year_pct ?? 'n/a'}% first-year ROI`));
      replace(target, ...cards);
    } catch (failure) { replace(target, errorView(failure.message)); }
  }
  async function addTarget(event) {
    event.preventDefault();
    const values = new FormData(event.currentTarget);
    try {
      await api('/monitoring/targets', { method: 'POST', body: JSON.stringify({ name: values.get('name'), repository: values.get('repository') }) });
      event.currentTarget.reset(); await loadMonitoring();
    } catch (failure) { notify(failure.message, 'error'); }
  }
  async function createBackup() {
    const control = $('#ccCreateBackup');
    control.disabled = true; control.textContent = 'Creating…';
    try {
      const result = await api('/backups', { method: 'POST' });
      const mirror = result.mirror && result.mirror.configured ? (result.mirror.verified ? ' Mirror copy verified.' : ` Mirror copy FAILED: ${result.mirror.error}`) : '';
      notify(`Backup created and verified.${mirror}`, result.mirror && result.mirror.configured && !result.mirror.verified ? 'error' : 'info');
      await loadBackups();
    }
    catch (failure) { notify(failure.message, 'error'); }
    finally { control.disabled = false; control.textContent = 'Create verified backup'; }
  }
  async function logout() {
    try { await api('/auth/logout', { method: 'POST' }); } catch (_) { /* session may already be gone */ }
    state.user = null; state.csrf = ''; state.permissions = new Set(); applyPermissions();
    setConnection('Signed out', ''); showAuth();
  }

  function bindTabs() {
    $$('.cc-tab').forEach(tab => tab.addEventListener('click', () => {
      $$('.cc-tab').forEach(item => item.setAttribute('aria-selected', String(item === tab)));
      $$('.cc-pane').forEach(pane => { pane.hidden = pane.dataset.ccPane !== tab.dataset.ccTab; });
    }));
  }
  function bindPwa() {
    window.addEventListener('beforeinstallprompt', event => {
      event.preventDefault(); state.installPrompt = event;
      $('#ccInstall').disabled = false;
    });
    $('#ccInstall')?.addEventListener('click', async () => {
      if (!state.installPrompt) return;
      await state.installPrompt.prompt(); state.installPrompt = null; $('#ccInstall').disabled = true;
    });
    if ('serviceWorker' in navigator) {
      let reloading = false;
      navigator.serviceWorker.addEventListener('controllerchange', () => {
        if (reloading) return; reloading = true; window.location.reload();
      });
      const offerUpdate = worker => {
        const banner = $('#ccUpdate');
        if (!banner || !worker) return;
        banner.hidden = false;
        $('#ccUpdateApply').onclick = () => worker.postMessage({ type: 'SKIP_WAITING' });
      };
      navigator.serviceWorker.register('/service-worker.js').then(registration => {
        // Only offer an update when an older version already controls this page.
        if (registration.waiting && navigator.serviceWorker.controller) offerUpdate(registration.waiting);
        registration.addEventListener('updatefound', () => {
          const incoming = registration.installing;
          incoming?.addEventListener('statechange', () => {
            if (incoming.state === 'installed' && navigator.serviceWorker.controller) offerUpdate(incoming);
          });
        });
        registration.update();
      }).catch(() => {});
    }
  }

  document.addEventListener('DOMContentLoaded', async () => {
    if (!$('#commandCentre')) return;
    bindTabs(); bindPwa(); setOffline();
    window.addEventListener('online', async () => { setOffline(); if (state.user) await loadAll(); });
    window.addEventListener('offline', setOffline);
    $('#ccAuthForm').addEventListener('submit', handleAuth);
    $('#ccCompanyForm').addEventListener('submit', companyFit);
    $('#ccRoiForm').addEventListener('submit', calculateRoi);
    $('#ccTargetForm').addEventListener('submit', addTarget);
    $('#ccCreateBackup').addEventListener('click', createBackup);
    $('#ccLogout').addEventListener('click', logout);
    $('#ccUserForm')?.addEventListener('submit', createUser);
    applyPermissions();
    if (await establishSession()) await loadAll();
  });
})();
