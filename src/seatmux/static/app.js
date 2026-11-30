(() => {
  'use strict';

  const state = {
    token: null, agents: [], accounts: [], jobs: [], selected: new Set(),
    route: 'overview', accountPage: 1, accountPageSize: 12, accountView: 'cards', quotaGroup: 'gemini',
    quotaBatch: false, quotaBatchMessage: '', historyPage: 1, historyPageSize: 20, historyData: null,
    detailAccount: null, loginNextAccount: null, confirmAction: null, pollTimer: null, malformedToken: false
  };
  const $ = (id) => document.getElementById(id);
  const els = {
    shell: document.querySelector('.app-shell'), sidebar: $('sidebar'), sidebarScrim: $('sidebar-scrim'), pageTitle: $('page-title'), authWarning: $('auth-warning'), toastRegion: $('toast-region'),
    agentCount: $('provider-count'), refreshAll: $('refresh-all'), themeToggle: $('theme-toggle'), themeSelect: $('theme-select'), navJobCount: $('nav-job-count'),
    overviewStats: $('overview-stats'), overviewAccounts: $('overview-accounts'), overviewRuns: $('overview-runs'),
    accountGrid: $('account-grid'), accountCount: $('account-count'), accountEmpty: $('account-empty'), accountSearch: $('account-search'), accountAgentFilter: $('account-agent-filter'), accountEnabledFilter: $('account-enabled-filter'), accountBusyFilter: $('account-busy-filter'), accountBatch: $('account-batch'), accountSelectedCount: $('account-selected-count'), accountPageSummary: $('account-page-summary'), accountPage: $('account-page'), accountPrev: $('account-prev'), accountNext: $('account-next'), accountPageSize: $('account-page-size'), accountsRefresh: $('accounts-refresh'),
    runForm: $('run-form'), runAgent: $('run-agent'), runAccount: $('run-account'), runModel: $('run-model'), runCwd: $('run-cwd'), runTimeout: $('run-timeout'), runPrompt: $('run-prompt'), jobList: $('job-list'),
    providerGrid: $('provider-grid'), loginNext: $('login-next'), loginNextText: $('login-next-text'), loginNextAction: $('login-next-action'), capabilityGrid: $('agent-capability-grid'),
    quotaGroup: $('quota-group'), quotaGrid: $('quota-grid'), quotaBusyNote: $('quota-busy-note'), refreshQuotaAll: $('refresh-quota-all'),
    historyAgent: $('history-agent-filter'), historyAccount: $('history-account-filter'), historyStatus: $('history-status-filter'), historyBody: $('history-table-body'), historyEmpty: $('history-empty'), historySummary: $('history-summary'), historyPage: $('history-page'), historyPrev: $('history-prev'), historyNext: $('history-next'),
    systemDetails: $('system-details'), accountDialog: $('account-dialog'), accountForm: $('account-form'), accountAgent: $('account-agent'), accountMode: $('account-mode'), accountLabel: $('account-label'), accountName: $('account-name'), modeHelp: $('mode-help'), accountFormError: $('account-form-error'),
    detailDialog: $('account-detail-dialog'), detailForm: $('account-detail-form'), detailTitle: $('detail-title'), detailList: $('account-detail-list'), detailLabel: $('detail-label'), detailLogin: $('detail-login'), detailError: $('detail-error'),
    confirmDialog: $('confirm-dialog'), confirmForm: $('confirm-form'), confirmTitle: $('confirm-title'), confirmMessage: $('confirm-message'), confirmAction: $('confirm-action'), commandDialog: $('command-dialog'), commandMessage: $('command-message'), loginCommand: $('login-command'), copyCommand: $('copy-command'), resultDialog: $('result-dialog')
  };

  function readSession(key) { try { return window.sessionStorage.getItem(key); } catch (_) { return null; } }
  function writeSession(key, value) { try { window.sessionStorage.setItem(key, value); } catch (_) {} }
  function readLocal(key) { try { return window.localStorage.getItem(key); } catch (_) { return null; } }
  function writeLocal(key, value) { try { window.localStorage.setItem(key, value); } catch (_) {} }
  function text(node, value) { node.textContent = value == null ? '' : String(value); return node; }
  function initials(value) { return String(value || '?').slice(0, 2).toUpperCase(); }
  function agentByName(name) { return state.agents.find((item) => item.name === name); }
  function accountByName(name) { return state.accounts.find((item) => item.name === name); }
  function titleForAgent(name) { return String(name || '').replace(/[-_]+/g, ' ').replace(/\b\w/g, (letter) => letter.toUpperCase()); }
  function formatDate(value) { if (!value) return '—'; const date = new Date(Number(value) * 1000 || value); return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }); }
  function formatDuration(value) { if (value == null || value === '') return '—'; const seconds = Number(value); return Number.isFinite(seconds) ? `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} 秒` : String(value); }
  function delay(ms) { return new Promise((resolve) => window.setTimeout(resolve, ms)); }

  function toast(message, type = 'info') {
    const item = document.createElement('div'); item.className = `toast ${type}`; text(item, message); els.toastRegion.replaceChildren(item);
    window.setTimeout(() => item.remove(), 4600);
  }
  function apiError(data) { return data && data.error ? data.error : { code: 'unknown_error', message: '请求失败，请稍后重试' }; }
  function handleError(data, fallback = '操作失败') { if (data && data.error) { toast(apiError(data).message || fallback, 'error'); return true; } return false; }

  function readTokenFragment() {
    const hash = window.location.hash;
    if (hash.startsWith('#token=')) {
      try {
        const token = decodeURIComponent(hash.slice(7));
        if (!token) throw new Error('empty token');
        state.token = token; writeSession('seatmux-token', token);
        window.history.replaceState(null, document.title, `${window.location.pathname}${window.location.search}#/overview`);
      } catch (_) {
        state.token = null; state.malformedToken = true;
        window.history.replaceState(null, document.title, `${window.location.pathname}${window.location.search}#/overview`);
      }
    } else state.token = readSession('seatmux-token');
    els.authWarning.hidden = Boolean(state.token);
  }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {}); headers.set('Accept', 'application/json');
    if (state.token) headers.set('X-SeatMux-Token', state.token);
    const requestOptions = { ...options, headers };
    if (options.body !== undefined) { headers.set('Content-Type', 'application/json'); requestOptions.body = JSON.stringify(options.body); }
    try {
      const response = await fetch(path, requestOptions); let data;
      try { data = await response.json(); } catch (_) { data = { error: { code: 'invalid_response', message: '服务返回了无法读取的响应' } }; }
      if (response.status === 401) { els.authWarning.hidden = false; toast('访问令牌已失效，请重新使用本次启动链接打开 SeatMux。', 'error'); }
      if (!response.ok) return data && data.error ? data : { error: { code: `http_${response.status}`, message: data.message || '请求未成功' } };
      return data;
    } catch (error) { return { error: { code: 'network_error', message: error instanceof Error ? error.message : '网络请求失败' } }; }
  }

  function setTheme(value) {
    if (value === 'dark' || value === 'light') document.documentElement.dataset.theme = value;
    else delete document.documentElement.dataset.theme;
    if (els.themeSelect) els.themeSelect.value = value;
    writeLocal('seatmux-theme', value);
  }
  function initPreferences() {
    const theme = readLocal('seatmux-theme'); setTheme(theme === 'dark' || theme === 'light' || theme === 'system' ? theme : 'dark');
    const view = readLocal('seatmux-account-view'); if (view === 'list' || view === 'cards') state.accountView = view;
    const density = readLocal('seatmux-density'); if (density === 'compact') document.body.classList.add('compact-density'); if ($('view-density')) $('view-density').value = density === 'compact' ? 'compact' : 'comfortable';
  }

  function setRoute(route) {
    const allowed = ['overview', 'run', 'accounts', 'login', 'agents', 'quota', 'history', 'system'];
    state.route = allowed.includes(route) ? route : 'overview';
    document.querySelectorAll('.view-section').forEach((section) => { section.hidden = section.dataset.view !== state.route; });
    document.querySelectorAll('[data-route]').forEach((link) => link.classList.toggle('active', link.dataset.route === state.route));
    text(els.pageTitle, ({ overview: '概览', run: '任务运行', accounts: '账号管理', login: '官方登录', agents: 'Agent 能力', quota: '配额管理', history: '运行记录', system: '系统设置' })[state.route]);
    if (state.route === 'history') loadHistory();
    if (state.route === 'system') loadSystem();
    if (window.innerWidth <= 720) closeSidebar();
  }
  function handleRoute() { const raw = window.location.hash.replace(/^#\/?/, ''); setRoute(raw || 'overview'); }

  function renderAgentsNav() {
    const count = state.jobs.filter((job) => job.status === 'running').length;
    els.navJobCount.hidden = count === 0; text(els.navJobCount, count);
    const accountFilter = els.accountAgentFilter.value || 'all';
    const historyAgent = els.historyAgent.value;
    const selectors = [els.accountAgentFilter, els.historyAgent];
    selectors.forEach((select) => {
      if (!select) return;
      const previous = select === els.accountAgentFilter ? accountFilter : historyAgent;
      while (select.options.length > 1) select.remove(1);
      state.agents.forEach((agent) => { const option = document.createElement('option'); option.value = agent.name; text(option, titleForAgent(agent.name)); select.append(option); });
      if ([...select.options].some((option) => option.value === previous)) select.value = previous;
    });
    const accountPrevious = els.historyAccount.value;
    while (els.historyAccount.options.length > 1) els.historyAccount.remove(1);
    state.accounts.forEach((account) => { const option = document.createElement('option'); option.value = account.name; text(option, account.label || account.name); els.historyAccount.append(option); });
    if ([...els.historyAccount.options].some((option) => option.value === accountPrevious)) els.historyAccount.value = accountPrevious;
  }

  function quotaRows(account) {
    const group = (account.quotas || []).find((entry) => entry.group === state.quotaGroup);
    const windows = group && Array.isArray(group.windows) ? group.windows : [];
    return ['5h', 'weekly'].map((name) => ({ ...(windows.find((entry) => entry.name === name) || { name, remaining: null, resets_at: null }), error: group ? group.error : 'not_measured', available: Boolean(group && group.available), observed_at: group && group.observed_at, ttl: group && group.ttl, source: group && group.source }));
  }
  function quotaState(entry, account) {
    if (account.inflight > 0 || entry.error === 'account_busy') return { className: 'busy', text: '忙碌' };
    if (entry.error === 'auth_required') return { className: 'error', text: '需要登录' };
    if (entry.error && entry.error !== 'not_measured') return { className: 'error', text: '查询失败' };
    if (entry.remaining === null || entry.remaining === undefined || !Number.isFinite(Number(entry.remaining))) return { className: 'unknown', text: '未知' };
    const percent = Math.max(0, Math.min(100, Math.round(Number(entry.remaining) * 100)));
    if ((entry.observed_at && Number(entry.observed_at) + Number(entry.ttl || 0) <= Date.now() / 1000) || (entry.resets_at && Number(entry.resets_at) <= Date.now() / 1000)) return { className: 'expired', text: `${percent}% · 已过期` };
    if (!entry.available) return { className: 'unknown', text: '未知' };
    return { className: '', text: `${percent}%` };
  }
  function quotaUpdated(account) { const group = (account.quotas || []).find((entry) => entry.group === state.quotaGroup); return group && group.observed_at ? `${group.source || '来源未知'} · ${formatDate(group.observed_at)}` : '尚未探测；不会把未知配额当满额'; }
  function buildQuotaList(account) {
    const list = document.createElement('div'); list.className = 'quota-list';
    quotaRows(account).forEach((entry) => { const row = document.createElement('div'); row.className = 'quota-row'; const copy = document.createElement('div'); copy.className = 'quota-copy'; const name = document.createElement('span'); name.className = 'quota-name'; text(name, entry.name === '5h' ? '五小时窗口' : '每周窗口'); const status = document.createElement('span'); status.className = 'quota-status'; const result = quotaState(entry, account); if (result.className) status.classList.add(result.className); status.title = result.text; copy.append(name, status); const value = document.createElement('span'); value.className = `quota-value${result.className ? ' muted' : ''}`; text(value, result.text); row.append(copy, value); if (entry.resets_at) { const reset = document.createElement('small'); reset.className = 'quota-reset'; text(reset, `重置：${formatDate(entry.resets_at)}`); row.append(reset); } list.append(row); });
    return list;
  }

  function renderOverview() {
    const total = state.accounts.length; const enabled = state.accounts.filter((account) => account.enabled).length; const busy = state.accounts.filter((account) => Number(account.inflight) > 0).length; const running = state.jobs.filter((job) => job.status === 'running').length;
    els.overviewStats.replaceChildren(); [['登记账号', total, total ? `${enabled} 个已启用` : '等待添加账号'], ['当前占用', busy, busy ? '账号正在执行任务' : '没有账号忙碌'], ['进行中任务', running, running ? '当前 Web 会话' : '没有活动任务'], ['适配入口', state.agents.length, '不代表已安装或通过实机验收']].forEach(([label, value, note]) => { const tile = document.createElement('article'); tile.className = 'stat-tile'; const name = document.createElement('p'); name.className = 'stat-label'; text(name, label); const number = document.createElement('p'); number.className = 'stat-value'; text(number, value); const detail = document.createElement('p'); detail.className = 'stat-note'; text(detail, note); tile.append(name, number, detail); els.overviewStats.append(tile); });
    els.overviewAccounts.replaceChildren(); if (!total) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, '还没有登记账号。打开账号管理开始添加。'); els.overviewAccounts.append(empty); } else state.accounts.slice(0, 5).forEach((account) => { const row = document.createElement('div'); row.className = 'overview-line'; const primary = document.createElement('div'); primary.className = 'line-primary'; const name = document.createElement('strong'); text(name, account.label || account.name); const meta = document.createElement('small'); text(meta, `${titleForAgent(account.agent)} · ${account.enabled ? '已启用' : '已停用'}`); primary.append(name, meta); const value = document.createElement('span'); value.className = `line-value${account.inflight > 0 ? ' busy' : ''}`; text(value, account.inflight > 0 ? `${account.inflight} 个任务` : '空闲'); row.append(primary, value); els.overviewAccounts.append(row); });
    els.overviewRuns.replaceChildren(); if (!state.jobs.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, '本次服务还没有任务。'); els.overviewRuns.append(empty); } else state.jobs.slice(0, 5).forEach((job) => { const row = document.createElement('div'); row.className = 'overview-line'; const primary = document.createElement('div'); primary.className = 'line-primary'; const name = document.createElement('strong'); text(name, job.kind === 'quota' ? `配额刷新 · ${titleForAgent(job.agent)}` : `运行任务 · ${titleForAgent(job.agent)}`); const meta = document.createElement('small'); text(meta, formatDate(job.created_at)); primary.append(name, meta); const value = document.createElement('span'); value.className = `line-value${job.status === 'success' ? ' good' : job.status === 'running' ? ' busy' : ''}`; text(value, ({ running: '运行中', success: '已完成', error: '失败', cancelled: '已取消' })[job.status] || job.status || '未知'); row.append(primary, value); els.overviewRuns.append(row); });
  }

  function filteredAccounts() {
    const query = els.accountSearch.value.trim().toLowerCase(); const agent = els.accountAgentFilter.value; const enabled = els.accountEnabledFilter.value; const busy = els.accountBusyFilter.value;
    return state.accounts.filter((account) => (!query || `${account.name} ${account.label || ''}`.toLowerCase().includes(query)) && (agent === 'all' || account.agent === agent) && (enabled === 'all' || (enabled === 'enabled' ? account.enabled : !account.enabled)) && (busy === 'all' || (busy === 'busy' ? account.inflight > 0 : !account.inflight)));
  }
  function renderAccounts() {
    const filtered = filteredAccounts(); const pageCount = Math.max(1, Math.ceil(filtered.length / state.accountPageSize)); if (state.accountPage > pageCount) state.accountPage = pageCount; const start = (state.accountPage - 1) * state.accountPageSize; const visible = filtered.slice(start, start + state.accountPageSize);
    const visibleNames = new Set(visible.map((account) => account.name));
    state.selected.forEach((name) => { if (!visibleNames.has(name)) state.selected.delete(name); });
    text(els.accountCount, filtered.length); els.accountEmpty.hidden = filtered.length > 0; els.accountGrid.classList.toggle('list-view', state.accountView === 'list'); els.accountGrid.replaceChildren();
    visible.forEach((account) => els.accountGrid.append(buildAccountCard(account)));
    text(els.accountPage, `${state.accountPage} / ${pageCount}`); text(els.accountPageSummary, filtered.length ? `${start + 1}–${Math.min(start + state.accountPageSize, filtered.length)} / ${filtered.length}` : '0 个结果'); els.accountPrev.disabled = state.accountPage <= 1; els.accountNext.disabled = state.accountPage >= pageCount; text(els.accountSelectedCount, state.selected.size); els.accountBatch.hidden = state.selected.size === 0;
  }
  function buildAccountCard(account) {
    const node = document.createElement('article'); node.className = 'account-card'; node.dataset.account = account.name; const select = document.createElement('div'); select.className = 'account-select'; const check = document.createElement('input'); check.className = 'account-check'; check.type = 'checkbox'; check.checked = state.selected.has(account.name); check.setAttribute('aria-label', `选择${account.label || account.name}`); check.addEventListener('change', () => { if (check.checked) state.selected.add(account.name); else state.selected.delete(account.name); renderAccounts(); }); select.append(check);
    const head = document.createElement('div'); head.className = 'card-head'; const identity = document.createElement('div'); identity.className = 'account-identity'; const avatar = document.createElement('span'); avatar.className = 'account-avatar'; text(avatar, initials(account.label || account.name)); const copy = document.createElement('div'); const title = document.createElement('h3'); title.className = 'account-title'; text(title, account.label || account.name); const id = document.createElement('p'); id.className = 'account-id'; text(id, account.name); copy.append(title, id); identity.append(avatar, copy); const badge = document.createElement('span'); badge.className = `enabled-badge${account.enabled ? '' : ' off'}`; text(badge, account.enabled ? '已启用' : '已停用'); head.append(identity, badge);
    const meta = document.createElement('div'); meta.className = 'account-meta'; [['mode-label', account.mode === 'managed' ? 'managed · 独立' : 'current · 当前会话'], ['isolation-label', account.profile_isolation || '隔离未知'], ['identity-label', '身份未核实']].forEach(([className, value]) => { const chip = document.createElement('span'); chip.className = className; text(chip, value); meta.append(chip); });
    const updated = document.createElement('p'); updated.className = 'quota-updated field-help'; text(updated, quotaUpdated(account)); const inflight = document.createElement('span'); inflight.className = `inflight-label${account.inflight > 0 ? ' busy' : ''}`; text(inflight, account.inflight > 0 ? `忙碌 · ${account.inflight} 个任务` : '空闲'); const actions = document.createElement('div'); actions.className = 'card-actions'; const buttons = [['login-action', '官方登录', () => login(account)], ['refresh-action', '刷新配额', () => refreshQuota(account)], ['rename-action', '改名', () => openAccountDetail(account)], ['remove-action', '移除', () => removeAccount(account)]]; buttons.forEach(([className, label, action]) => { const button = document.createElement('button'); button.className = `text-button ${className}`; button.type = 'button'; text(button, label); button.addEventListener('click', action); if (className === 'refresh-action') { button.disabled = !Boolean(agentByName(account.agent) && agentByName(account.agent).quota_supported); button.title = button.disabled ? '该 Agent 没有已实现的官方配额查询' : '查询官方真实配额'; } actions.append(button); }); const more = document.createElement('button'); more.className = 'icon-button-small more-action'; more.type = 'button'; more.setAttribute('aria-label', '更多操作'); text(more, '···'); more.addEventListener('click', () => toggleAccount(account)); actions.append(more); const foot = document.createElement('div'); foot.className = 'card-foot'; foot.append(inflight, actions);
    node.append(select, head, meta, buildQuotaList(account), updated, foot); return node;
  }
  function toggleAccount(account) { showConfirm(account.enabled ? '停用账号' : '启用账号', account.enabled ? `停用“${account.label || account.name}”？不会删除凭证。` : `重新启用“${account.label || account.name}”？`, async () => { const result = await request(`/api/accounts/${encodeURIComponent(account.name)}`, { method: 'PATCH', body: { enabled: !account.enabled } }); if (!handleError(result)) { await refreshAccounts(); toast(account.enabled ? '账号已停用' : '账号已启用', 'success'); } }); }

  function renderRunSelectors() {
    const currentAgent = els.runAgent.value || (state.accounts.find((account) => account.enabled) || {}).agent || (agentByName('antigravity') || state.agents[0] || {}).name; const currentAccount = els.runAccount.value;
    els.runAgent.replaceChildren(); state.agents.forEach((agent) => { const option = document.createElement('option'); option.value = agent.name; text(option, titleForAgent(agent.name)); option.disabled = agent.profile_isolation === 'unavailable'; els.runAgent.append(option); }); if ([...els.runAgent.options].some((option) => option.value === currentAgent)) els.runAgent.value = currentAgent;
    const agent = els.runAgent.value; els.runAccount.replaceChildren(); const auto = document.createElement('option'); auto.value = 'auto'; text(auto, 'auto · 由后端选择'); els.runAccount.append(auto); state.accounts.filter((account) => account.agent === agent).forEach((account) => { const option = document.createElement('option'); option.value = account.name; text(option, `${account.label || account.name}${account.enabled ? '' : ' · 已停用'}`); option.disabled = !account.enabled; els.runAccount.append(option); }); if ([...els.runAccount.options].some((option) => option.value === currentAccount && !option.disabled)) els.runAccount.value = currentAccount; else if (currentAccount === 'auto') els.runAccount.value = 'auto';
  }
  function renderJobs() {
    els.jobList.replaceChildren(); if (!state.jobs.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, '当前会话还没有任务。'); els.jobList.append(empty); return; }
    state.jobs.slice().sort((a, b) => Number(b.created_at || 0) - Number(a.created_at || 0)).forEach((job) => { const node = document.importNode($('job-template').content, true); text(node.querySelector('.job-kind'), job.kind === 'quota' ? 'Q' : 'R'); text(node.querySelector('.job-title'), job.kind === 'quota' ? `配额刷新 · ${titleForAgent(job.agent)}` : `运行任务 · ${titleForAgent(job.agent)}`); text(node.querySelector('.job-detail'), `${job.account || 'auto'} · ${job.id || '无任务 ID'}`); const result = node.querySelector('.job-result'); text(result, job.error ? job.error.message : ({ running: '运行中', success: '已完成', error: '失败', cancelled: '已取消' }[job.status] || job.status || '未知')); if (job.status === 'success' || job.status === 'error') result.classList.add(job.status); node.querySelector('.view-job').addEventListener('click', () => viewJob(job)); const cancel = node.querySelector('.cancel-job'); cancel.hidden = job.status !== 'running'; cancel.addEventListener('click', () => cancelJob(job)); els.jobList.append(node); });
  }

  function renderLogin() {
    els.providerGrid.replaceChildren(); text(els.agentCount, `${state.agents.length} 个 registry Agent`); const ordered = state.agents.slice().sort((a, b) => (a.name === 'antigravity' ? -1 : b.name === 'antigravity' ? 1 : 0)); ordered.forEach((agent, index) => { const card = document.createElement('article'); card.className = `provider-card${agent.name === 'antigravity' || (!state.agents.some((item) => item.name === 'antigravity') && index === 0) ? ' featured' : ''}`; card.dataset.agent = agent.name; const top = document.createElement('div'); top.className = 'provider-top'; const icon = document.createElement('span'); icon.className = 'provider-icon'; text(icon, initials(agent.name)); const plus = document.createElement('button'); plus.className = 'provider-add'; plus.type = 'button'; plus.setAttribute('aria-label', `为 ${titleForAgent(agent.name)} 添加账号`); text(plus, '+'); plus.addEventListener('click', () => openAddDialog(agent.name)); const badge = document.createElement('span'); badge.className = `provider-badge${agent.quota_supported ? ' ready' : ''}`; text(badge, agent.quota_supported ? '配额已适配' : '能力未检测'); top.append(icon, plus); const title = document.createElement('h3'); text(title, titleForAgent(agent.name)); const desc = document.createElement('p'); text(desc, agent.managed_supported ? '支持独立账号登记；安装与认证需另行完成。' : '入口存在，但独立认证能力尚未验证。'); const foot = document.createElement('div'); foot.className = 'provider-foot'; const count = state.accounts.filter((account) => account.agent === agent.name).length; const small = document.createElement('small'); text(small, `${count} 个已登记账号`); foot.append(small, badge); card.append(top, title, desc, foot); els.providerGrid.append(card); }); if (!ordered.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, 'registry 暂无可用 Agent。'); els.providerGrid.append(empty); }
    if (state.loginNextAccount) { els.loginNext.hidden = false; text(els.loginNextText, `“${state.loginNextAccount.label || state.loginNextAccount.name}”已创建。点击官方登录，SeatMux 会打开独立终端。`); } else els.loginNext.hidden = true;
  }
  function renderCapabilities() {
    els.capabilityGrid.replaceChildren(); state.agents.forEach((agent) => { const card = document.createElement('article'); card.className = 'capability-card'; const title = document.createElement('h3'); text(title, titleForAgent(agent.name)); const desc = document.createElement('p'); text(desc, agent.description || '由 registry 提供的 Agent 能力边界。'); const list = document.createElement('dl'); list.className = 'capability-list'; [['执行方式', agent.backend === 'native' ? '原生 CLI' : '官方 ACP', 'no'], ['真实生成验收', '未验收', 'no'], ['入口适配', '是', 'yes'], ['managed 隔离', agent.managed_supported ? '是' : '未支持', agent.managed_supported ? 'yes' : 'no'], ['官方配额', agent.quota_supported ? '已适配' : '未适配', agent.quota_supported ? 'yes' : 'no'], ['安装检测', '未检测', 'no']].forEach(([label, value, className]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); dd.className = className; text(dd, value); item.append(dt, dd); list.append(item); }); card.append(title, desc, list); if (agent.install_url && agent.install_url.startsWith('https://')) { const link = document.createElement('a'); link.className = 'quiet-link'; link.href = agent.install_url; link.target = '_blank'; link.rel = 'noopener noreferrer'; text(link, '官方文档 ↗'); card.append(link); } els.capabilityGrid.append(card); });
  }
  function renderQuota() {
    els.quotaGrid.replaceChildren(); const query = $('quota-search').value.trim().toLowerCase(); const accounts = state.accounts.filter((account) => agentByName(account.agent) && agentByName(account.agent).quota_supported && (!query || `${account.name} ${account.label || ''} ${account.agent}`.toLowerCase().includes(query))); if (!accounts.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, '当前没有已适配官方配额查询的账号。'); els.quotaGrid.append(empty); return; }
    accounts.forEach((account) => { const panel = document.createElement('article'); panel.className = 'quota-panel'; panel.dataset.account = account.name; const head = document.createElement('div'); head.className = 'quota-panel-head'; const copy = document.createElement('div'); const title = document.createElement('h3'); text(title, account.label || account.name); const meta = document.createElement('p'); text(meta, `${titleForAgent(account.agent)} · ${account.enabled ? '已启用' : '已停用'}`); copy.append(title, meta); const button = document.createElement('button'); button.className = 'quota-refresh refresh-action'; button.type = 'button'; text(button, '刷新'); button.disabled = state.quotaBatch; button.addEventListener('click', () => refreshQuota(account)); head.append(copy, button); const list = buildQuotaList(account); const updated = document.createElement('p'); updated.className = 'quota-updated field-help'; text(updated, quotaUpdated(account)); panel.append(head, list, updated); els.quotaGrid.append(panel); });
    els.quotaBusyNote.hidden = !state.quotaBatch && !state.quotaBatchMessage; text(els.quotaBusyNote, state.quotaBatchMessage || '批量刷新按 Agent 串行进行，请勿重复点击。');
  }

  function renderAll() { renderAgentsNav(); renderOverview(); renderAccounts(); renderRunSelectors(); renderJobs(); renderLogin(); renderCapabilities(); renderQuota(); setRoute(state.route); }

  async function loadInitial() {
    if (!state.token) { if (state.malformedToken) toast('启动链接中的访问令牌格式无效，请重新复制链接。', 'error'); renderAll(); return; }
    const [agents, accounts, jobs] = await Promise.all([request('/api/agents'), request('/api/accounts'), request('/api/jobs')]);
    if (!handleError(agents)) state.agents = Array.isArray(agents.agents) ? agents.agents : [];
    if (!handleError(accounts)) state.accounts = Array.isArray(accounts.accounts) ? accounts.accounts : [];
    if (!handleError(jobs)) state.jobs = Array.isArray(jobs.jobs) ? jobs.jobs : [];
    renderAll(); updatePolling();
  }
  async function refreshAccounts(showToast = false) { const result = await request('/api/accounts'); if (handleError(result)) return false; state.accounts = Array.isArray(result.accounts) ? result.accounts : []; state.selected.forEach((name) => { if (!accountByName(name)) state.selected.delete(name); }); renderAll(); if (showToast) toast('账号列表已刷新', 'success'); return true; }
  async function refreshAll() { if (!state.token) { toast('请重新使用 seatmux ui 启动链接打开页面。', 'error'); return; } const [agents, accounts] = await Promise.all([request('/api/agents'), request('/api/accounts')]); if (!handleError(agents)) state.agents = agents.agents || []; if (!handleError(accounts)) state.accounts = accounts.accounts || []; renderAll(); toast('Agent 与账号信息已刷新', 'success'); }
  async function refreshJobs() {
    const result = await request('/api/jobs');
    if (handleError(result)) return;
    const previousRunning = new Set(state.jobs.filter((job) => job.status === 'running').map((job) => job.id));
    state.jobs = result.jobs || [];
    renderJobs(); renderOverview(); renderAgentsNav(); updatePolling();
    if (state.jobs.some((job) => previousRunning.has(job.id) && job.status !== 'running')) await refreshAccounts();
  }

  async function login(account) { const result = await request(`/api/accounts/${encodeURIComponent(account.name)}/login`, { method: 'POST', body: {} }); if (handleError(result)) return; text(els.commandMessage, result.message || '请在新终端中完成官方登录。'); text(els.loginCommand, result.command || '终端命令不可用，请查看 SeatMux 输出。'); els.commandDialog.showModal(); }
  function openAddDialog(agentName) { fillAgentOptions(agentName); els.accountDialog.showModal(); }
  function fillAgentOptions(preferred) { els.accountAgent.replaceChildren(); state.agents.forEach((agent) => { const option = document.createElement('option'); option.value = agent.name; text(option, titleForAgent(agent.name)); els.accountAgent.append(option); }); const choice = preferred && agentByName(preferred) ? preferred : (agentByName('antigravity') || state.agents[0] || {}).name; if (choice) els.accountAgent.value = choice; updateModeHelp(); }
  function updateModeHelp() { const agent = agentByName(els.accountAgent.value); const managed = Boolean(agent && agent.managed_supported); const option = els.accountMode.querySelector('option[value="managed"]'); option.disabled = !managed; if (!managed && els.accountMode.value === 'managed') els.accountMode.value = ''; text(els.modeHelp, managed ? 'managed 使用 Agent 支持的隔离能力。' : '该 Agent 未声明 managed；current 必须由你明确选择。'); }
  async function createAccount(event) { if (event.submitter && event.submitter.value === 'cancel') return; event.preventDefault(); els.accountFormError.hidden = true; const payload = { agent: els.accountAgent.value, label: els.accountLabel.value.trim(), mode: els.accountMode.value }; if (els.accountName.value.trim()) payload.name = els.accountName.value.trim(); const result = await request('/api/accounts', { method: 'POST', body: payload }); if (handleError(result)) { text(els.accountFormError, apiError(result).message); els.accountFormError.hidden = false; return; } els.accountDialog.close(); els.accountForm.reset(); await refreshAccounts(); state.loginNextAccount = result.account || state.accounts.find((account) => account.agent === payload.agent); renderLogin(); window.location.hash = '#/login'; toast('账号已创建，下一步请明确点击官方登录。', 'success'); }
  function openAccountDetail(account) { state.detailAccount = account; text(els.detailTitle, account.label || account.name); text(els.detailLabel, account.label || ''); els.detailLabel.value = account.label || ''; els.detailError.hidden = true; els.detailList.replaceChildren(); [['账号 ID', account.name], ['Agent', titleForAgent(account.agent)], ['模式', account.mode || '未知'], ['占用', account.inflight > 0 ? `${account.inflight} 个任务` : '空闲'], ['配额来源', quotaRows(account)[0].source || '尚未观测']].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value); item.append(dt, dd); els.detailList.append(item); }); els.detailDialog.showModal(); }
  async function saveAccountDetail(event) { if (event.submitter && event.submitter.value === 'cancel') return; event.preventDefault(); if (!state.detailAccount) return; const result = await request(`/api/accounts/${encodeURIComponent(state.detailAccount.name)}`, { method: 'PATCH', body: { label: els.detailLabel.value.trim() } }); if (handleError(result)) { text(els.detailError, apiError(result).message); els.detailError.hidden = false; return; } els.detailDialog.close(); await refreshAccounts(); toast('显示名称已更新', 'success'); }
  function showConfirm(title, message, action, label = '确认') { state.confirmAction = action; text(els.confirmTitle, title); text(els.confirmMessage, message); text(els.confirmAction, label); els.confirmDialog.showModal(); }
  function removeAccount(account) { showConfirm('移除账号', `确定移除“${account.label || account.name}”？此操作只移除 SeatMux 登记，不注销账号，也不会删除凭证。忙碌账号会被服务端拒绝。`, async () => { const result = await request(`/api/accounts/${encodeURIComponent(account.name)}`, { method: 'DELETE', body: { confirmed: true } }); if (!handleError(result)) { state.selected.delete(account.name); await refreshAccounts(); toast('账号已移除，凭证保留', 'success'); } }, '移除'); }
  function batchAccounts(enabled) {
    const names = [...state.selected];
    if (!names.length) return;
    showConfirm(enabled === null ? '批量移除账号' : `批量${enabled ? '启用' : '停用'}账号`, enabled === null ? `确认逐项移除当前选择的 ${names.length} 个账号？凭证会保留，忙碌账号会失败。` : `确认逐项${enabled ? '启用' : '停用'}当前选择的 ${names.length} 个账号？`, async () => {
      let ok = 0;
      const results = $('batch-results'); results.replaceChildren(); results.hidden = false;
      for (const name of names) {
        const path = `/api/accounts/${encodeURIComponent(name)}`;
        const result = enabled === null ? await request(path, { method: 'DELETE', body: { confirmed: true } }) : await request(path, { method: 'PATCH', body: { enabled } });
        const line = document.createElement('p');
        if (result.error) text(line, `${name}：失败 · ${apiError(result).message}`);
        else { ok += 1; text(line, `${name}：${enabled === null ? '已移除，凭证保留' : enabled ? '已启用' : '已停用'}`); state.selected.delete(name); }
        results.append(line);
      }
      await refreshAccounts();
      toast(`批量操作完成：${ok}/${names.length} 项成功`, ok === names.length ? 'success' : 'error');
    });
  }

  async function startQuotaJob(account) { const agent = agentByName(account.agent); if (!agent || !agent.quota_supported) { toast('该 Agent 不支持配额刷新', 'error'); return null; } const result = await request('/api/quota/refresh', { method: 'POST', body: { agent: account.agent, account: account.name, group: state.quotaGroup } }); if (handleError(result)) return null; return result.job || null; }
  async function waitForJob(id) { let last = null; for (let attempt = 0; attempt < 180; attempt += 1) { const result = await request(`/api/jobs/${encodeURIComponent(id)}`); if (result.error) return result; last = result.job; if (last && last.status !== 'running') return last; await delay(700); } return { error: { code: 'job_still_running', message: '任务仍在运行，已停止后续刷新；请在任务页查看或取消。' } }; }
  function quotaIssue(job) {
    if (!job || job.status !== 'success') return job && job.error ? apiError(job).message : '配额刷新未成功';
    const snapshots = job.result && job.result.snapshots;
    if (!Array.isArray(snapshots) || !snapshots.length) return '没有取得官方配额数据';
    const failed = snapshots.filter((snapshot) => !snapshot.available);
    return failed.length ? failed.map((snapshot) => `${snapshot.account}：${snapshot.error || '配额不可用'}`).join('；') : null;
  }
  async function refreshQuota(account) {
    if (state.quotaBatch) { toast('批量配额刷新进行中，请等待当前结果。', 'error'); return; }
    const job = await startQuotaJob(account);
    if (!job) return;
    await refreshJobs();
    const result = await waitForJob(job.id);
    await refreshAccounts(false);
    const issue = quotaIssue(result);
    toast(issue || `${account.label || account.name} 配额已更新`, issue ? 'error' : 'success');
  }
  async function refreshQuotaAll() {
    if (state.quotaBatch) return;
    const agents = state.agents.filter((agent) => agent.quota_supported && state.accounts.some((account) => account.agent === agent.name && account.enabled));
    if (!agents.length) { toast('没有可批量刷新的已启用配额 Agent。', 'error'); return; }
    const group = state.quotaGroup;
    state.quotaBatch = true;
    const outcomes = [];
    try {
      for (const agent of agents) {
        state.quotaBatchMessage = `正在刷新 ${titleForAgent(agent.name)}（${outcomes.length}/${agents.length}）`;
        renderQuota();
        const result = await request('/api/quota/refresh', { method: 'POST', body: { agent: agent.name, group } });
        if (result.error) {
          outcomes.push(`${titleForAgent(agent.name)}：${apiError(result).message}`);
          if (apiError(result).code === 'ui_busy') break;
          continue;
        }
        await refreshJobs();
        const finished = await waitForJob(result.job.id);
        const issue = quotaIssue(finished);
        outcomes.push(`${titleForAgent(agent.name)}：${issue || '配额已更新'}`);
        if (finished.error && ['ui_busy', 'job_still_running', 'network_error', 'unauthorized'].includes(finished.error.code)) break;
      }
    } finally {
      state.quotaBatch = false;
      state.quotaBatchMessage = outcomes.join('；');
      await refreshAccounts(false); await refreshJobs(); renderQuota();
    }
  }

  async function runTask(event) { event.preventDefault(); const payload = { agent: els.runAgent.value, account: els.runAccount.value || 'auto', model: els.runModel.value.trim() || undefined, prompt: els.runPrompt.value.trim(), cwd: els.runCwd.value.trim(), timeout: Number(els.runTimeout.value) }; const result = await request('/api/runs', { method: 'POST', body: payload }); if (handleError(result)) return; await refreshJobs(); toast('任务已提交，表单内容保留在当前页面。', 'success'); }
  async function viewJob(job) { const result = await request(`/api/jobs/${encodeURIComponent(job.id)}`); if (handleError(result)) return; const data = result.job; const output = data.kind === 'run' && data.result ? `${data.result.response || ''}\n\n${JSON.stringify({ ...data.result, response: undefined }, null, 2)}` : JSON.stringify(data, null, 2); text($('job-output'), output); els.resultDialog.showModal(); }
  async function cancelJob(job) { const result = await request(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: 'POST', body: {} }); if (!handleError(result)) await refreshJobs(); }
  function updatePolling() { const running = state.jobs.some((job) => job.status === 'running'); if (running && !state.pollTimer) state.pollTimer = window.setInterval(refreshJobs, 1000); if (!running && state.pollTimer) { window.clearInterval(state.pollTimer); state.pollTimer = null; } }

  async function loadHistory() { if (!state.token) return; const params = new URLSearchParams({ page: String(state.historyPage), page_size: String(state.historyPageSize) }); if (els.historyAgent.value) params.set('agent', els.historyAgent.value); if (els.historyAccount.value) params.set('account', els.historyAccount.value); if (els.historyStatus.value) params.set('status', els.historyStatus.value); const result = await request(`/api/history?${params.toString()}`); if (handleError(result)) return; state.historyData = result; renderHistory(); }
  function renderHistory() { const data = state.historyData || { runs: [], total: 0, page: 1, page_size: state.historyPageSize }; els.historyBody.replaceChildren(); els.historyEmpty.hidden = Boolean(data.runs && data.runs.length); (data.runs || []).forEach((run) => { const row = document.createElement('tr'); [formatDate(run.finished), `${run.account || '—'} / ${titleForAgent(run.agent)}`, run.model || '—'].forEach((value) => { const cell = document.createElement('td'); text(cell, value); row.append(cell); }); const statusCell = document.createElement('td'); const chip = document.createElement('span'); chip.className = `status-chip ${run.status || ''}`; text(chip, ({ success: '成功', error: '失败', cancelled: '已取消' })[run.status] || run.status || '未知'); statusCell.append(chip); row.append(statusCell); const code = document.createElement('td'); text(code, run.native_exit_code == null ? '—' : run.native_exit_code); row.append(code); const duration = document.createElement('td'); text(duration, formatDuration(run.duration)); row.append(duration); els.historyBody.append(row); }); const total = Number(data.total || 0); const pages = Math.max(1, Math.ceil(total / Number(data.page_size || state.historyPageSize))); text(els.historySummary, total ? `${(data.page - 1) * data.page_size + 1}–${Math.min(data.page * data.page_size, total)} / ${total}` : '0 条记录'); text(els.historyPage, `${data.page || state.historyPage} / ${pages}`); els.historyPrev.disabled = (data.page || state.historyPage) <= 1; els.historyNext.disabled = (data.page || state.historyPage) >= pages; }
  async function loadSystem() { if (!state.token) return; const result = await request('/api/system'); if (handleError(result)) return; els.systemDetails.replaceChildren(); [['版本', result.version], ['监听', result.listen], ['Web 并行度', result.security && result.security.web_job_parallelism], ['结果保留', result.security && result.security.result_retention ? `${result.security.result_retention} 条` : '—'], ['官方 CLI 认证', result.security && result.security.official_cli_auth ? '已启用' : '未启用'], ['凭证导入', result.security && result.security.credential_import ? '已启用' : '未启用'], ['响应持久化', result.security && result.security.response_persisted ? '已启用' : '未启用']].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value == null ? '未知' : value); item.append(dt, dd); els.systemDetails.append(item); }); }

  function openSidebar() { els.shell.classList.remove('sidebar-collapsed'); els.sidebar.classList.add('mobile-open'); els.sidebarScrim.hidden = false; }
  function closeSidebar() { els.sidebar.classList.remove('mobile-open'); els.sidebarScrim.hidden = true; }
  function bind() {
    window.addEventListener('hashchange', handleRoute); $('sidebar-open').addEventListener('click', openSidebar); $('sidebar-close').addEventListener('click', closeSidebar); els.sidebarScrim.addEventListener('click', closeSidebar); $('sidebar-toggle').addEventListener('click', () => els.shell.classList.toggle('sidebar-collapsed'));
    els.refreshAll.addEventListener('click', refreshAll); $('accounts-refresh').addEventListener('click', () => refreshAccounts(true)); $('refresh-quota-all').addEventListener('click', refreshQuotaAll); $('history-refresh').addEventListener('click', loadHistory); $('open-add').addEventListener('click', () => openAddDialog()); document.querySelector('[data-empty-add]').addEventListener('click', () => openAddDialog());
    els.accountSearch.addEventListener('input', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); }); [els.accountAgentFilter, els.accountEnabledFilter, els.accountBusyFilter].forEach((control) => control.addEventListener('change', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); })); els.accountPageSize.addEventListener('change', (event) => { state.accountPageSize = Number(event.target.value); state.accountPage = 1; state.selected.clear(); renderAccounts(); }); els.accountPrev.addEventListener('click', () => { state.accountPage -= 1; state.selected.clear(); renderAccounts(); }); els.accountNext.addEventListener('click', () => { state.accountPage += 1; state.selected.clear(); renderAccounts(); }); $('accounts-card-view').addEventListener('click', () => { state.accountView = 'cards'; writeLocal('seatmux-account-view', 'cards'); $('accounts-card-view').classList.add('active'); $('accounts-list-view').classList.remove('active'); renderAccounts(); }); $('accounts-list-view').addEventListener('click', () => { state.accountView = 'list'; writeLocal('seatmux-account-view', 'list'); $('accounts-list-view').classList.add('active'); $('accounts-card-view').classList.remove('active'); renderAccounts(); }); $('clear-account-selection').addEventListener('click', () => { state.selected.clear(); renderAccounts(); }); $('select-visible-accounts').addEventListener('click', () => { const filtered = filteredAccounts(); const start = (state.accountPage - 1) * state.accountPageSize; filtered.slice(start, start + state.accountPageSize).forEach((account) => state.selected.add(account.name)); renderAccounts(); }); $('batch-enable').addEventListener('click', () => batchAccounts(true)); $('batch-disable').addEventListener('click', () => batchAccounts(false)); $('batch-remove').addEventListener('click', () => batchAccounts(null));
    $('quota-search').addEventListener('input', renderQuota);
    els.runAgent.addEventListener('change', renderRunSelectors); els.runForm.addEventListener('submit', runTask); els.quotaGroup.addEventListener('change', (event) => { state.quotaGroup = event.target.value; renderAccounts(); renderQuota(); }); els.accountAgent.addEventListener('change', updateModeHelp); els.accountMode.addEventListener('change', updateModeHelp); els.accountForm.addEventListener('submit', createAccount); els.detailForm.addEventListener('submit', saveAccountDetail); els.detailLogin.addEventListener('click', () => { if (state.detailAccount) login(state.detailAccount); }); els.loginNextAction.addEventListener('click', () => { if (state.loginNextAccount) login(state.loginNextAccount); });
    els.confirmForm.addEventListener('submit', async (event) => { if (event.submitter && event.submitter.value === 'default' && state.confirmAction) { event.preventDefault(); const action = state.confirmAction; state.confirmAction = null; els.confirmDialog.close(); await action(); } }); els.copyCommand.addEventListener('click', async () => { try { await navigator.clipboard.writeText(els.loginCommand.textContent); toast('命令已复制', 'success'); } catch (_) { toast('复制失败，请手动复制命令', 'error'); } });
    els.historyAgent.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyAccount.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyStatus.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyPrev.addEventListener('click', () => { state.historyPage -= 1; loadHistory(); }); els.historyNext.addEventListener('click', () => { state.historyPage += 1; loadHistory(); }); els.themeToggle.addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark')); els.themeSelect.addEventListener('change', (event) => setTheme(event.target.value)); $('view-density').addEventListener('change', (event) => { document.body.classList.toggle('compact-density', event.target.value === 'compact'); writeLocal('seatmux-density', event.target.value); });
  }

  readTokenFragment(); initPreferences(); bind(); handleRoute(); renderAll(); loadInitial();
})();
