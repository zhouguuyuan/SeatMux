(() => {
  'use strict';

  const state = {
    agents: [], accounts: [], jobs: [], selected: new Set(),
    route: 'overview', accountPage: 1, accountPageSize: 12, accountView: 'cards', quotaGroup: 'gemini',
    quotaBatchMessage: '', quotaSubmitting: new Set(), drafts: new Map(), jobFilter: 'all', selectedJob: null,
    jobsFlight: null, jobsVersion: 0, pollFailures: 0, accountsVersion: 0, agentsVersion: 0, historyVersion: 0, selectorSignature: '',
    verifySubmitting: new Set(), installationSubmitting: false,
    jobCounts: { running: 0, queued: 0 }, jobLimits: null, historyPage: 1, historyPageSize: 20, historyData: null,
    detailAccount: null, loginNextAccount: null, confirmAction: null, pollTimer: null,
    loginSession: null, loginTimer: null, loginPopup: null, loginPending: false, loginAccount: null, loginOpenedUrl: null
  };
  const $ = (id) => document.getElementById(id);
  const els = {
    shell: document.querySelector('.app-shell'), sidebar: $('sidebar'), sidebarScrim: $('sidebar-scrim'), pageTitle: $('page-title'), toastRegion: $('toast-region'),
    agentCount: $('provider-count'), refreshAll: $('refresh-all'), themeToggle: $('theme-toggle'), themeSelect: $('theme-select'), navJobCount: $('nav-job-count'),
    overviewStats: $('overview-stats'), overviewAccounts: $('overview-accounts'), overviewRuns: $('overview-runs'),
    accountGrid: $('account-grid'), accountCount: $('account-count'), accountEmpty: $('account-empty'), accountSearch: $('account-search'), accountAgentFilter: $('account-agent-filter'), accountEnabledFilter: $('account-enabled-filter'), accountBusyFilter: $('account-busy-filter'), accountBatch: $('account-batch'), accountSelectedCount: $('account-selected-count'), accountPageSummary: $('account-page-summary'), accountPage: $('account-page'), accountPrev: $('account-prev'), accountNext: $('account-next'), accountPageSize: $('account-page-size'), accountsRefresh: $('accounts-refresh'),
    runForm: $('run-form'), runAgent: $('run-agent'), runAccount: $('run-account'), runModel: $('run-model'), runCwd: $('run-cwd'), runTimeout: $('run-timeout'), runPrompt: $('run-prompt'), jobList: $('job-list'),
    providerGrid: $('provider-grid'), loginNext: $('login-next'), loginNextText: $('login-next-text'), loginNextAction: $('login-next-action'), capabilityGrid: $('agent-capability-grid'),
    quotaGroup: $('quota-group'), quotaGrid: $('quota-grid'), quotaBusyNote: $('quota-busy-note'), refreshQuotaAll: $('refresh-quota-all'),
    historyAgent: $('history-agent-filter'), historyAccount: $('history-account-filter'), historyStatus: $('history-status-filter'), historyBody: $('history-table-body'), historyEmpty: $('history-empty'), historySummary: $('history-summary'), historyPage: $('history-page'), historyPrev: $('history-prev'), historyNext: $('history-next'),
    systemDetails: $('system-details'), accountDialog: $('account-dialog'), accountForm: $('account-form'), accountAgent: $('account-agent'), accountMode: $('account-mode'), accountLabel: $('account-label'), accountName: $('account-name'), modeHelp: $('mode-help'), accountFormError: $('account-form-error'),
    detailDialog: $('account-detail-dialog'), detailForm: $('account-detail-form'), detailTitle: $('detail-title'), detailList: $('account-detail-list'), detailLabel: $('detail-label'), detailLogin: $('detail-login'), detailError: $('detail-error'),
    confirmDialog: $('confirm-dialog'), confirmForm: $('confirm-form'), confirmTitle: $('confirm-title'), confirmMessage: $('confirm-message'), confirmAction: $('confirm-action'), commandDialog: $('command-dialog'), commandMessage: $('command-message'), commandHint: $('command-hint'), commandDoc: $('command-doc'), loginStatus: $('login-status'), authLink: $('auth-link'), loginCancel: $('login-cancel'), loginTerminal: $('login-terminal'), loginCommand: $('login-command'), copyCommand: $('copy-command'), resultDialog: $('result-dialog')
  };

  function readLocal(key) { try { return window.localStorage.getItem(key); } catch (_) { return null; } }
  function writeLocal(key, value) { try { window.localStorage.setItem(key, value); } catch (_) {} }
  function text(node, value) { node.textContent = value == null ? '' : String(value); return node; }
  function initials(value) { return String(value || '?').slice(0, 2).toUpperCase(); }
  function agentByName(name) { return state.agents.find((item) => item.name === name); }
  function accountByName(name) { return state.accounts.find((item) => item.name === name); }
  function loginLabel(account) { const agent = agentByName(account.agent); return agent && agent.login_mode === 'web_config' ? '官方配置' : agent && agent.login_mode === 'browser' ? '浏览器认证' : '官方终端'; }
  function titleForAgent(name) { return ({ antigravity: 'Antigravity · agy', claude: 'Claude Code · cc', codex: 'Codex' })[name] || String(name || '本机 CLI'); }
  function verificationText(account) {
    if (account.supported === false) return '已退出支持 · 登记保留';
    if (account.mode === 'current') return '旧默认会话 · 仅保留记录，请新建 OAuth 账号';
    if (account.oauth_supported === false) return '认证环境放行已阻止 · 请新建 OAuth 账号';
    const v = account.verification;
    if (!v || v.status === 'unverified') return 'OAuth 待核验 · 旧结果不作为依据';
    const label = ({ authenticated: '官方 OAuth 已核实', blocked: '非 OAuth 或配置冲突 · 已阻止', unauthenticated: '待完成官方 OAuth 授权', error: 'OAuth 未核实' })[v.status] || '状态未知';
    const fresh = v.fresh && Date.now() / 1000 - v.checked_at < v.ttl;
    return `${label}${v.auth_method ? ` · ${v.auth_method}` : ''}${fresh ? '' : ' · 已过期'}`;
  }
  function verificationPending(account) { return state.verifySubmitting.has(account.name) || state.jobs.some((job) => job.kind === 'verify' && job.account === account.name && isActive(job)); }
  function jobTitle(job) { return `${({ quota: '配额刷新', verify: '登录态检查', agents: '本机 CLI 检测', run: '运行任务' })[job.kind] || '任务'}${job.agent ? ` · ${titleForAgent(job.agent)}` : ''}`; }
  function installationText(agent) { const i = agent.installation; return !i ? '尚未检测安装' : i.installed ? `已安装 · ${i.version || '版本未知'}` : `未通过安装检测 · ${i.error || '请检查官方 CLI'}`; }
  function formatDate(value) { if (!value) return '—'; const date = new Date(Number(value) * 1000 || value); return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }); }
  function formatDuration(value) { if (value == null || value === '') return '—'; const seconds = Number(value); return Number.isFinite(seconds) ? `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} 秒` : String(value); }
  const isActive = (job) => ['running', 'queued'].includes(job.status);
  const statusLabel = (status) => ({ queued: '排队中', running: '运行中', success: '已完成', error: '失败', cancelled: '已取消' }[status] || '未知');
  function quotaJob(account, group = state.quotaGroup) { return state.jobs.find((job) => job.kind === 'quota' && isActive(job) && job.agent === account.agent && job.group === group && (!job.account || job.account === account.name)); }
  function quotaPending(account) { return quotaJob(account) || state.quotaSubmitting.has(`${account.agent}:${account.name}:${state.quotaGroup}`) || state.quotaSubmitting.has(`${account.agent}:all:${state.quotaGroup}`); }
  function connection(ok) { $('connection-state').classList.toggle('offline', !ok); text($('connection-label'), ok ? '本机已连接' : '连接中断 · 正在重连'); }
  function rememberJob(job) { const { result, ...summary } = job; state.jobsVersion += 1; state.jobs = [summary, ...state.jobs.filter((item) => item.id !== job.id)]; renderJobs(); renderOverview(); renderQuota(); renderAccounts(); updatePolling(); }

  function toast(message, type = 'info') {
    const item = document.createElement('div'); item.className = `toast ${type}`; text(item, message); els.toastRegion.replaceChildren(item); text($('live-status'), message);
    window.setTimeout(() => item.remove(), 4600);
  }
  function apiError(data) { return data && data.error ? data.error : { code: 'unknown_error', message: '请求失败，请稍后重试' }; }
  function handleError(data, fallback = '操作失败') { if (data && data.error) { toast(apiError(data).message || fallback, 'error'); return true; } return false; }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {}); headers.set('Accept', 'application/json');
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    const requestOptions = { ...options, headers, signal: controller.signal };
    if (options.body !== undefined) { headers.set('Content-Type', 'application/json'); requestOptions.body = JSON.stringify(options.body); }
    try {
      const response = await fetch(path, requestOptions); let data;
      try { data = await response.json(); } catch (_) { data = { error: { code: 'invalid_response', message: '服务返回了无法读取的响应' } }; }
      if (!response.ok) return data && data.error ? data : { error: { code: `http_${response.status}`, message: data.message || '请求未成功' } };
      return data;
    } catch (error) { return { error: { code: 'network_error', message: error.name === 'AbortError' ? '请求超时；请检查任务列表，勿重复提交可能已被接受的操作。' : '无法连接本机服务，请检查服务是否仍在运行。' } }; }
    finally { window.clearTimeout(timer); }
  }

  function setTheme(value) {
    if (value === 'dark' || value === 'light') document.documentElement.dataset.theme = value;
    else delete document.documentElement.dataset.theme;
    if (els.themeSelect) els.themeSelect.value = value;
    writeLocal('seatmux-theme', value);
    const dark = value === 'dark' || (value === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches);
    els.themeToggle.setAttribute('aria-label', dark ? '切换至浅色主题' : '切换至深色主题'); text(els.themeToggle, dark ? '☼' : '☾');
  }
  function initPreferences() {
    const theme = readLocal('seatmux-theme'); setTheme(theme === 'dark' || theme === 'light' || theme === 'system' ? theme : 'dark');
    const view = readLocal('seatmux-account-view'); if (view === 'list' || view === 'cards') state.accountView = view;
    const density = readLocal('seatmux-density'); if (density === 'compact') document.body.classList.add('compact-density'); if ($('view-density')) $('view-density').value = density === 'compact' ? 'compact' : 'comfortable';
  }

  function setRoute(route) {
    const allowed = ['overview', 'run', 'accounts', 'login', 'agents', 'quota', 'history', 'system'];
    const previousRoute = state.route;
    state.route = allowed.includes(route) ? route : 'overview';
    if (previousRoute !== state.route) window.scrollTo(0, 0);
    document.querySelectorAll('.view-section').forEach((section) => { section.hidden = section.dataset.view !== state.route; });
    document.querySelectorAll('[data-route]').forEach((link) => { const active = link.dataset.route === state.route; link.classList.toggle('active', active); if (active) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current'); });
    text(els.pageTitle, ({ overview: '概览', run: '任务运行', accounts: '账号管理', login: '官方登录', agents: 'Agent 能力', quota: '配额管理', history: '运行记录', system: '系统设置' })[state.route]);
    if (state.route === 'history') loadHistory();
    if (state.route === 'system') loadSystem();
    if (window.innerWidth <= 720) closeSidebar();
  }
  function handleRoute() { const raw = window.location.hash.replace(/^#\/?/, ''); setRoute(raw || 'overview'); }

  function renderAgentsNav() {
    const count = state.jobs.filter(isActive).length;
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
    if (account.inflight > 0 || entry.error === 'account_busy') return { className: 'busy', text: Number.isFinite(Number(entry.remaining)) && entry.remaining != null ? `忙碌 · 上次 ${Math.round(Number(entry.remaining) * 100)}%` : '忙碌' };
    if (entry.error === 'auth_required') return { className: 'error', text: '需要登录' };
    if (entry.error && !['not_measured', 'quota_incomplete'].includes(entry.error)) return { className: 'error', text: '查询失败' };
    if (entry.remaining === null || entry.remaining === undefined || !Number.isFinite(Number(entry.remaining))) return { className: 'unknown', text: '未知' };
    const percent = Math.max(0, Math.min(100, Math.round(Number(entry.remaining) * 100)));
    if ((entry.observed_at && Number(entry.observed_at) + Number(entry.ttl || 0) <= Date.now() / 1000) || (entry.resets_at && Number(entry.resets_at) <= Date.now() / 1000)) return { className: 'expired', text: `${percent}% · 已过期` };
    if (!entry.available && entry.error !== 'quota_incomplete') return { className: 'unknown', text: '未知' };
    return { className: '', text: `${percent}%` };
  }
  function quotaUpdated(account) { if (!agentByName(account.agent)?.quota_supported) return '不以猜测的额度参与自动选路'; const group = (account.quotas || []).find((entry) => entry.group === state.quotaGroup); return group && group.observed_at ? `${group.source || '来源未知'} · ${formatDate(group.observed_at)}${group.error === 'quota_incomplete' ? ' · 窗口不完整，不参与自动选路' : ''}` : '尚未探测；不会把未知配额当满额'; }
  function buildQuotaList(account) {
    const list = document.createElement('div'); list.className = 'quota-list';
    if (!agentByName(account.agent)?.quota_supported) { const note = document.createElement('p'); note.className = 'quota-unavailable'; text(note, '暂无官方配额查询 · 请显式选择账号执行任务'); list.append(note); return list; }
    quotaRows(account).forEach((entry) => { const row = document.createElement('div'); row.className = 'quota-row'; const copy = document.createElement('div'); copy.className = 'quota-copy'; const name = document.createElement('span'); name.className = 'quota-name'; text(name, entry.name === '5h' ? '五小时窗口' : '每周窗口'); const status = document.createElement('span'); status.className = 'quota-status'; const result = quotaState(entry, account); if (result.className) status.classList.add(result.className); status.title = result.text; copy.append(name, status); const value = document.createElement('span'); value.className = `quota-value${result.className ? ' muted' : ''}`; text(value, result.text); row.append(copy, value); if (!result.className) { const meter = document.createElement('meter'); meter.className = 'quota-meter'; meter.min = 0; meter.max = 100; meter.value = Math.max(0, Math.min(100, Number(entry.remaining) * 100)); meter.setAttribute('aria-label', `${entry.name === '5h' ? '五小时' : '每周'}剩余额度`); meter.title = result.text; row.append(meter); } if (entry.resets_at) { const reset = document.createElement('small'); reset.className = 'quota-reset'; text(reset, `重置：${formatDate(entry.resets_at)}`); row.append(reset); } list.append(row); });
    return list;
  }

  function renderOverview() {
    const total = state.accounts.length; const enabled = state.accounts.filter((account) => account.enabled).length; const busy = state.accounts.filter((account) => Number(account.inflight) > 0).length; const running = state.jobs.filter(isActive).length;
    els.overviewStats.replaceChildren(); [['登记账号', total, total ? `${enabled} 个已启用` : '等待添加账号'], ['当前占用', busy, busy ? '账号正在执行任务' : '没有账号忙碌'], ['进行中任务', running, running ? '当前 Web 会话' : '没有活动任务'], ['适配入口', state.agents.length, '不代表已安装或通过实机验收']].forEach(([label, value, note]) => { const tile = document.createElement('article'); tile.className = 'stat-tile'; const name = document.createElement('p'); name.className = 'stat-label'; text(name, label); const number = document.createElement('p'); number.className = 'stat-value'; text(number, value); const detail = document.createElement('p'); detail.className = 'stat-note'; text(detail, note); tile.append(name, number, detail); els.overviewStats.append(tile); });
    els.overviewAccounts.replaceChildren(); if (!total) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, '还没有登记账号。打开账号管理开始添加。'); els.overviewAccounts.append(empty); } else state.accounts.slice(0, 5).forEach((account) => { const row = document.createElement('div'); row.className = 'overview-line'; const primary = document.createElement('div'); primary.className = 'line-primary'; const name = document.createElement('strong'); text(name, account.label || account.name); const meta = document.createElement('small'); text(meta, `${titleForAgent(account.agent)} · ${account.enabled ? '已启用' : '已停用'}`); primary.append(name, meta); const value = document.createElement('span'); value.className = `line-value${account.inflight > 0 ? ' busy' : ''}`; text(value, account.inflight > 0 ? `${account.inflight} 个任务` : '空闲'); row.append(primary, value); els.overviewAccounts.append(row); });
    els.overviewRuns.replaceChildren(); if (!state.jobs.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, '本次服务还没有任务。'); els.overviewRuns.append(empty); } else state.jobs.slice(0, 5).forEach((job) => { const row = document.createElement('div'); row.className = 'overview-line'; const primary = document.createElement('div'); primary.className = 'line-primary'; const name = document.createElement('strong'); text(name, jobTitle(job)); const meta = document.createElement('small'); text(meta, formatDate(job.created_at)); primary.append(name, meta); const value = document.createElement('span'); value.className = `line-value${job.status === 'success' ? ' good' : job.status === 'running' ? ' busy' : ''}`; text(value, statusLabel(job.status)); row.classList.add('overview-job'); row.tabIndex = 0; row.setAttribute('role', 'button'); const inspect = () => { window.location.hash = '#/run'; viewJob(job, false); }; row.addEventListener('click', inspect); row.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); inspect(); } }); row.append(primary, value); els.overviewRuns.append(row); });
  }

  function filteredAccounts() {
    const query = els.accountSearch.value.trim().toLowerCase(); const agent = els.accountAgentFilter.value; const enabled = els.accountEnabledFilter.value; const busy = els.accountBusyFilter.value;
    return state.accounts.filter((account) => (!query || `${account.name} ${account.label || ''}`.toLowerCase().includes(query)) && (agent === 'all' || account.agent === agent) && (enabled === 'all' || (enabled === 'enabled' ? account.enabled : !account.enabled)) && (busy === 'all' || (busy === 'busy' ? account.inflight > 0 : !account.inflight)));
  }
  function renderAccounts() {
    ['cards', 'list'].forEach((view) => { const button = $(view === 'cards' ? 'accounts-card-view' : 'accounts-list-view'); button.classList.toggle('active', state.accountView === view); button.setAttribute('aria-pressed', String(state.accountView === view)); });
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
    const meta = document.createElement('div'); meta.className = 'account-meta'; [['mode-label', account.mode === 'managed' ? 'managed · 独立' : 'current · 当前会话'], ['isolation-label', account.profile_isolation || '隔离未知'], ['identity-label', verificationText(account)]].forEach(([className, value]) => { const chip = document.createElement('span'); chip.className = className; text(chip, value); meta.append(chip); });
    const updated = document.createElement('p'); updated.className = 'quota-updated field-help'; text(updated, quotaUpdated(account)); const inflight = document.createElement('span'); inflight.className = `inflight-label${account.inflight > 0 ? ' busy' : ''}`; text(inflight, account.inflight > 0 ? `忙碌 · ${account.inflight} 个任务` : '空闲'); const actions = document.createElement('div'); actions.className = 'card-actions'; const buttons = [['login-action', loginLabel(account), () => login(account)], ['verify-action', verificationPending(account) ? '检查中…' : '验证登录态', () => verifyAccount(account)], ['refresh-action', '刷新配额', () => refreshQuota(account)], ['rename-action', '改名', () => openAccountDetail(account)], ['remove-action', '移除', () => removeAccount(account)]]; buttons.forEach(([className, label, action]) => { const button = document.createElement('button'); button.className = `text-button ${className}`; button.type = 'button'; text(button, label); button.addEventListener('click', action); if (['login-action', 'verify-action'].includes(className)) button.disabled = account.supported === false || account.oauth_supported === false || !account.enabled || (className === 'verify-action' && Boolean(verificationPending(account))); if (className === 'refresh-action') { button.disabled = account.oauth_supported === false || !agentByName(account.agent)?.quota_supported || Boolean(quotaPending(account)); if (quotaPending(account)) text(button, '刷新中…'); button.title = !agentByName(account.agent)?.quota_supported ? '该 Agent 没有已实现的官方配额查询' : '跨账号并行查询；本账号的独占租约仍然生效'; } actions.append(button); }); const more = document.createElement('button'); more.className = 'icon-button-small more-action'; more.type = 'button'; more.setAttribute('aria-label', account.enabled ? '停用账号' : '启用账号'); more.classList.add('text-button'); text(more, account.enabled ? '停用' : '启用'); more.addEventListener('click', () => toggleAccount(account)); actions.append(more); const foot = document.createElement('div'); foot.className = 'card-foot'; foot.append(inflight, actions);
    const verification = document.createElement('p'); verification.className = 'field-help verification-note'; text(verification, `${verificationText(account)}${account.verification?.checked_at ? ` · ${formatDate(account.verification.checked_at)}` : ''}${account.verification?.error ? ` · ${account.verification.error.message}` : ''}`); node.append(select, head, meta, verification, buildQuotaList(account), updated, foot); return node;
  }
  function toggleAccount(account) { showConfirm(account.enabled ? '停用账号' : '启用账号', account.enabled ? `停用“${account.label || account.name}”？不会删除凭证。` : `重新启用“${account.label || account.name}”？`, async () => { const result = await request(`/api/accounts/${encodeURIComponent(account.name)}`, { method: 'PATCH', body: { enabled: !account.enabled } }); if (!handleError(result)) { await refreshAccounts(); toast(account.enabled ? '账号已停用' : '账号已启用', 'success'); } }); }

  function renderRunSelectors() {
    const signature = JSON.stringify([state.agents.map((a) => [a.name, a.profile_isolation]), state.accounts.map((a) => [a.name, a.label, a.agent, a.enabled]), els.runAgent.value]);
    if (state.selectorSignature === signature) return;
    state.selectorSignature = signature;
    const currentAgent = els.runAgent.value || (state.accounts.find((account) => account.enabled) || {}).agent || (agentByName('antigravity') || state.agents[0] || {}).name; const currentAccount = els.runAccount.value;
    els.runAgent.replaceChildren(); state.agents.forEach((agent) => { const option = document.createElement('option'); option.value = agent.name; text(option, titleForAgent(agent.name)); option.disabled = agent.profile_isolation === 'unavailable'; els.runAgent.append(option); }); if ([...els.runAgent.options].some((option) => option.value === currentAgent)) els.runAgent.value = currentAgent;
    const agent = els.runAgent.value; els.runAccount.replaceChildren(); const auto = document.createElement('option'); auto.value = 'auto'; text(auto, 'auto · 由后端选择'); els.runAccount.append(auto); state.accounts.filter((account) => account.agent === agent).forEach((account) => { const option = document.createElement('option'); option.value = account.name; text(option, `${account.label || account.name}${account.enabled ? '' : ' · 已停用'}`); option.disabled = !account.enabled || account.oauth_supported === false; els.runAccount.append(option); }); if ([...els.runAccount.options].some((option) => option.value === currentAccount && !option.disabled)) els.runAccount.value = currentAccount; else if (currentAccount === 'auto') els.runAccount.value = 'auto';
  }
  function renderJobs() {
    const active = state.jobs.filter((job) => job.status === 'running').length;
    const queued = state.jobs.filter((job) => job.status === 'queued').length;
    text(els.navJobCount, active + queued); els.navJobCount.hidden = active + queued === 0;
    text($('job-capacity'), `${active} 项运行 · ${queued} 项等待${state.jobLimits ? ` / 最多 ${state.jobLimits.running} 项并行` : ' / 容量待同步'}`);
    $('job-capacity').title = state.jobLimits ? `最多 ${state.jobLimits.queued} 项等待，满队列会明确拒绝新请求` : '正在读取服务容量';
    text($('job-total'), state.jobs.length);
    const signature = JSON.stringify([state.jobs, state.jobFilter, state.selectedJob]);
    if (signature !== state.jobsRender) {
      state.jobsRender = signature;
      const focused = document.activeElement;
      const focusId = focused.closest('.job-card')?.dataset.jobId;
      const focusClass = focused.classList.contains('cancel-job') ? '.cancel-job' : '.view-job';
      els.jobList.replaceChildren();
      const jobs = state.jobs.filter((job) => state.jobFilter === 'all' || (state.jobFilter === 'active' ? isActive(job) : job.status === state.jobFilter));
      if (!jobs.length) {
        const empty = document.createElement('div'); empty.className = 'task-empty';
        const title = document.createElement('h3'); text(title, state.jobs.length ? '没有匹配的任务' : '准备好开始了吗？');
        const note = document.createElement('p'); text(note, state.jobs.length ? '切换筛选条件查看其他任务。' : '在左侧提交任务。你可以同时运行多个任务，或在执行期间刷新其他账号的额度。');
        empty.append(title, note); els.jobList.append(empty);
      }
      jobs.forEach((job) => {
        const node = document.importNode($('job-template').content, true);
        const card = node.querySelector('.job-card'); card.dataset.jobId = job.id; card.classList.add(job.status); card.classList.toggle('selected', state.selectedJob === job.id);
        text(node.querySelector('.job-kind'), job.kind === 'quota' ? '↻' : '↗');
        const title = document.createElement('button'); title.type = 'button'; title.className = 'job-select';
        text(title, jobTitle(job));
        title.addEventListener('click', () => viewJob(job, false)); node.querySelector('.job-title').append(title);
        const detail = node.querySelector('.job-detail');
        text(detail, `${accountByName(job.account)?.label || job.account || '自动选路'}${job.model ? ` · ${job.model}` : ''} · `);
        const clock = document.createElement('span'); clock.dataset.jobClock = job.id; detail.append(clock);
        const result = node.querySelector('.job-result'); result.classList.add(job.status); text(result, statusLabel(job.status));
        if (job.progress && job.progress.total) {
          const note = document.createElement('p'); note.className = 'job-progress-note';
          text(note, `${job.progress.completed}/${job.progress.total} 已处理 · ${job.progress.failed} 项未成功`); card.append(note);
          const progress = document.createElement('progress'); progress.max = job.progress.total; progress.value = job.progress.completed; progress.className = 'job-progress'; progress.setAttribute('aria-label', '额度刷新进度'); card.append(progress);
        }
        if (job.error) { const note = document.createElement('p'); note.className = 'job-error'; text(note, job.error.message); card.append(note); }
        const view = node.querySelector('.view-job'); text(view, isActive(job) ? '查看详情' : '查看结果'); view.addEventListener('click', () => viewJob(job));
        const cancel = node.querySelector('.cancel-job'); cancel.hidden = !isActive(job); cancel.addEventListener('click', () => cancelJob(job));
        els.jobList.append(node);
      });
      if (focusId) els.jobList.querySelector(`[data-job-id="${CSS.escape(focusId)}"] ${focusClass}`)?.focus({ preventScroll: true });
    }
    document.querySelectorAll('[data-job-clock]').forEach((clock) => {
      const job = state.jobs.find((item) => item.id === clock.dataset.jobClock);
      if (job) text(clock, `${job.status === 'queued' ? '等待 ' : ''}${formatDuration((job.finished_at || Date.now() / 1000) - (job.started_at || job.created_at))}`);
    });
  }

  function renderLogin() {
    els.providerGrid.replaceChildren(); text(els.agentCount, `${state.agents.length} 家官方 CLI · 登录态与任务分别验证`); const ordered = state.agents.slice().sort((a, b) => (a.name === 'antigravity' ? -1 : b.name === 'antigravity' ? 1 : Number(b.managed_supported) - Number(a.managed_supported))); let previousGroup = ''; ordered.forEach((agent) => { const group = agent.managed_supported ? '独立账号 · 隔离工作区' : '当前官方会话 · 显式绑定'; if (group !== previousGroup) { previousGroup = group; const heading = document.createElement('h3'); heading.className = 'provider-group'; text(heading, group); els.providerGrid.append(heading); } const card = document.createElement('article'); card.className = 'provider-card'; card.dataset.agent = agent.name; const top = document.createElement('div'); top.className = 'provider-top'; const icon = document.createElement('span'); icon.className = 'provider-icon'; text(icon, initials(agent.name)); const plus = document.createElement('button'); plus.className = 'provider-add'; plus.type = 'button'; plus.setAttribute('aria-label', `为 ${titleForAgent(agent.name)} 添加账号`); text(plus, '+'); plus.addEventListener('click', () => openAddDialog(agent.name)); const badge = document.createElement('span'); badge.className = `provider-badge${agent.installation?.installed ? ' ready' : ''}`; text(badge, installationText(agent)); top.append(icon, plus); const title = document.createElement('h3'); text(title, titleForAgent(agent.name)); const desc = document.createElement('p'); text(desc, [agent.managed_supported ? '支持独立账号登记；安装与认证需另行完成。' : '仅支持明确选择 current 默认会话，非独立账号。', agent.login_hint].filter(Boolean).join(' ')); const foot = document.createElement('div'); foot.className = 'provider-foot'; const count = state.accounts.filter((account) => account.agent === agent.name).length; const small = document.createElement('small'); text(small, `${count} 个已登记账号`); foot.append(small, badge); const checks = document.createElement('p'); checks.className = 'provider-checks'; text(checks, state.accounts.filter((account) => account.agent === agent.name).map((account) => `${account.label || account.name}：${verificationText(account)}`).join('；') || '尚未登记账号；安装不表示已登录。'); card.append(top, title, desc, checks, foot); els.providerGrid.append(card); }); if (!ordered.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, 'registry 暂无可用 Agent。'); els.providerGrid.append(empty); }
    const next = loginActive() ? state.loginAccount : state.loginNextAccount;
    if (next) {
      const agent = agentByName(next.agent); els.loginNext.hidden = false;
      text(els.loginNextText, loginActive() ? `“${next.label || next.name}”正在等待官方认证；其他页面和任务仍可使用。` : `“${next.label || next.name}”已创建。下一步：${loginLabel(next)}。${agent?.login_hint || ''}`);
      text(els.loginNextAction, loginActive() ? '继续当前认证' : loginLabel(next));
    } else els.loginNext.hidden = true;
  }
  function renderCapabilities() {
    els.capabilityGrid.replaceChildren(); state.agents.forEach((agent) => { const card = document.createElement('article'); card.className = 'capability-card'; const title = document.createElement('h3'); text(title, titleForAgent(agent.name)); const desc = document.createElement('p'); text(desc, agent.note || '官方 CLI 能力边界。'); const list = document.createElement('dl'); list.className = 'capability-list'; [['执行方式', agent.backend === 'native' ? '原生 CLI' : '官方 ACP', 'no'], ['最近任务成功', agent.last_success ? `${formatDate(agent.last_success.finished)} · ${agent.last_success.model || '默认模型'}` : '没有成功运行记录', agent.last_success ? 'yes' : 'no'], ['登录态', state.accounts.filter((account) => account.agent === agent.name).map(verificationText).join('；') || '尚未登记账号', 'no'], ['入口适配', '是', 'yes'], ['managed 隔离', agent.managed_supported ? '是' : '未支持', agent.managed_supported ? 'yes' : 'no'], ['官方配额', agent.quota_supported ? '已适配' : '未适配', agent.quota_supported ? 'yes' : 'no'], ['安装检测', installationText(agent), agent.installation?.installed ? 'yes' : 'no']].forEach(([label, value, className]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); dd.className = className; text(dd, value); item.append(dt, dd); list.append(item); }); card.append(title, desc, list); if (agent.install_url && agent.install_url.startsWith('https://')) { const link = document.createElement('a'); link.className = 'quiet-link'; link.href = agent.install_url; link.target = '_blank'; link.rel = 'noopener noreferrer'; text(link, '官方文档 ↗'); card.append(link); } els.capabilityGrid.append(card); });
  }
  function renderQuota() {
    els.quotaGrid.replaceChildren();
    const query = $('quota-search').value.trim().toLowerCase();
    const accounts = state.accounts.filter((account) => agentByName(account.agent)?.quota_supported && (!query || `${account.name} ${account.label || ''} ${account.agent}`.toLowerCase().includes(query)));
    if (!accounts.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, '当前没有匹配的官方配额账号。添加支持配额查询的账号后即可开始。'); els.quotaGrid.append(empty); }
    accounts.forEach((account) => {
      const panel = document.createElement('article'); panel.className = 'quota-panel'; panel.dataset.account = account.name;
      const head = document.createElement('div'); head.className = 'quota-panel-head';
      const copy = document.createElement('div'); const title = document.createElement('h3'); text(title, account.label || account.name);
      const meta = document.createElement('p'); text(meta, `${titleForAgent(account.agent)} · ${account.enabled ? '已启用' : '已停用'}`); copy.append(title, meta);
      const button = document.createElement('button'); button.className = 'quota-refresh refresh-action'; button.type = 'button';
      text(button, quotaPending(account) ? '刷新中…' : '刷新'); button.disabled = Boolean(quotaPending(account)); button.addEventListener('click', () => refreshQuota(account));
      head.append(copy, button); const updated = document.createElement('p'); updated.className = 'quota-updated field-help'; text(updated, quotaUpdated(account));
      panel.append(head, buildQuotaList(account), updated); els.quotaGrid.append(panel);
    });
    const jobs = state.jobs.filter((job) => job.kind === 'quota' && job.group === state.quotaGroup).slice(0, 4);
    els.quotaBusyNote.hidden = !jobs.length; els.quotaBusyNote.replaceChildren();
    jobs.forEach((job) => {
      const row = document.createElement('div'); row.className = 'quota-activity-row';
      const label = document.createElement('span'); const p = job.progress;
      text(label, `${job.account ? accountByName(job.account)?.label || job.account : titleForAgent(job.agent) + ' · 批量'}：${statusLabel(job.status)}${p?.total ? ` · ${p.completed}/${p.total} 已处理，${p.failed} 项未成功` : ''}`);
      const action = document.createElement('button'); action.type = 'button'; action.className = 'text-button'; text(action, isActive(job) ? '取消刷新' : '逐项结果');
      action.addEventListener('click', () => isActive(job) ? cancelJob(job) : viewJob(job)); row.append(label, action); els.quotaBusyNote.append(row);
    });
    els.refreshQuotaAll.disabled = [...state.quotaSubmitting].some((key) => key.endsWith(`:all:${state.quotaGroup}`)) || jobs.some((job) => !job.account && isActive(job));
    text(els.refreshQuotaAll, els.refreshQuotaAll.disabled ? '批量刷新中…' : '并行刷新全部');
  }

  function renderAll() { renderAgentsNav(); renderOverview(); renderAccounts(); renderRunSelectors(); renderJobs(); renderLogin(); renderCapabilities(); renderQuota(); }

  async function loadInitial() {
    const [agents, accounts, jobs] = await Promise.all([request('/api/agents'), request('/api/accounts'), request('/api/jobs')]);
    if (!handleError(agents)) state.agents = Array.isArray(agents.agents) ? agents.agents : [];
    if (!handleError(accounts)) state.accounts = Array.isArray(accounts.accounts) ? accounts.accounts : [];
    if (!handleError(jobs)) { state.jobs = Array.isArray(jobs.jobs) ? jobs.jobs : []; state.jobLimits = jobs.limits || null; }
    connection(!agents.error && !accounts.error && !jobs.error); renderAll(); updatePolling();
  }
  async function refreshAccounts(showToast = false) {
    const version = ++state.accountsVersion;
    const result = await request('/api/accounts');
    if (version !== state.accountsVersion || handleError(result)) return false;
    state.accounts = Array.isArray(result.accounts) ? result.accounts : [];
    state.selected.forEach((name) => { if (!accountByName(name)) state.selected.delete(name); });
    renderAll(); if (showToast) toast('账号列表已刷新', 'success'); return true;
  }
  async function refreshAll() {
    const version = ++state.agentsVersion;
    els.refreshAll.disabled = true;
    try {
      const [agents, ok] = await Promise.all([request('/api/agents'), refreshAccounts(false), refreshJobs()]);
      if (version === state.agentsVersion && !handleError(agents)) state.agents = agents.agents || [];
      renderAll(); if (ok && !agents.error) toast('Agent 与账号信息已刷新', 'success');
    } finally { els.refreshAll.disabled = false; }
  }
  function refreshJobs() {
    if (state.jobsFlight) return state.jobsFlight;
    window.clearTimeout(state.pollTimer); state.pollTimer = null;
    const version = state.jobsVersion;
    state.jobsFlight = (async () => {
      const result = await request('/api/jobs');
      if (result.error) { state.pollFailures += 1; connection(false); return; }
      state.pollFailures = 0; connection(true);
      if (version !== state.jobsVersion) return;
      const previous = new Map(state.jobs.map((job) => [job.id, job]));
      state.jobs = result.jobs || []; state.jobCounts = result.counts || {}; state.jobLimits = result.limits || null;
      const retained = new Set(state.jobs.map((job) => job.id));
      for (const id of state.drafts.keys()) if (!retained.has(id)) state.drafts.delete(id);
      const changed = state.jobs.filter((job) => previous.has(job.id) && isActive(previous.get(job.id)) && !isActive(job));
      renderJobs(); renderOverview(); renderQuota();
      const quotaTargetsChanged = JSON.stringify(state.jobs.filter((job) => job.kind === 'quota' && isActive(job)).map((job) => job.id)) !== JSON.stringify([...previous.values()].filter((job) => job.kind === 'quota' && isActive(job)).map((job) => job.id));
      if (quotaTargetsChanged) renderAccounts();
      if (changed.length) {
        text($('live-status'), `${changed.length} 个任务状态已更新。`);
        await refreshAccounts();
        if (changed.some((job) => ['agents', 'run', 'verify'].includes(job.kind))) await refreshAgents();
        if (state.route === 'history') await loadHistory();
        if (changed.some((job) => job.id === state.selectedJob)) await viewJob(changed.find((job) => job.id === state.selectedJob), false);
      }
    })().finally(() => { state.jobsFlight = null; updatePolling(); });
    return state.jobsFlight;
  }

  function loginActive() { return state.loginSession && ['starting', 'auth_url_available', 'verifying'].includes(state.loginSession.status); }
  function closeBlankLoginPopup() { if (state.loginPopup && !state.loginOpenedUrl) { try { state.loginPopup.close(); } catch (_) {} } state.loginPopup = null; }
  function showLoginGuide(result) {
    text(els.commandMessage, result.message || '请在官方界面完成登录／配置，这不表示认证已成功。');
    text(els.commandHint, result.login_hint || ''); els.commandHint.hidden = !result.login_hint;
    const doc = typeof result.login_url === 'string' && result.login_url.startsWith('https://') ? result.login_url : '';
    els.commandDoc.hidden = !doc;
    if (doc) els.commandDoc.href = doc; else els.commandDoc.removeAttribute('href');
    text(els.loginCommand, result.command || '无需输入命令；授权窗口会在官方地址就绪后打开。');
    if (!els.commandDialog.open) els.commandDialog.showModal();
  }
  function showLoginSession(session) {
    const wasActive = loginActive();
    state.loginSession = session;
    if (!wasActive && loginActive()) renderLogin();
    text(els.loginStatus, session.message || `官方认证：${session.status}。身份仍未核实。`);
    els.loginCancel.hidden = !loginActive(); els.loginCancel.disabled = false;
    els.loginTerminal.hidden = false;
    let url = '';
    try {
      const target = new URL(session.auth_url);
      const agent = state.loginAccount && agentByName(state.loginAccount.agent);
      if (!target.username && !target.password && (target.protocol === 'https:' || (agent && agent.login_mode === 'web_config' && target.protocol === 'http:' && target.hostname === '127.0.0.1'))) url = target.href;
    } catch (_) {}
    els.authLink.hidden = !url;
    if (url) {
      els.authLink.href = url;
      if (state.loginPopup && !state.loginPopup.closed && !state.loginOpenedUrl) {
        try { state.loginPopup.location.replace(url); state.loginOpenedUrl = url; } catch (_) { closeBlankLoginPopup(); }
      }
      if (!state.loginOpenedUrl) text(els.loginStatus, '授权页已就绪，请点击“打开官方授权页面”；浏览器可能阻止了自动弹窗。身份仍未核实。');
    } else els.authLink.removeAttribute('href');
    if (!loginActive()) { closeBlankLoginPopup(); refreshAccounts(false); }
  }
  async function pollLogin(key) {
    const result = await request(`/api/logins/${encodeURIComponent(key)}`);
    if (!state.loginSession || state.loginSession.id !== key) return;
    if (handleError(result)) { text(els.loginStatus, '无法读取认证状态，请检查服务；可以取消或重试。'); return; }
    showLoginSession(result.session);
    if (loginActive()) state.loginTimer = window.setTimeout(() => pollLogin(key), 700);
  }
  async function cancelLogin() {
    if (!state.loginSession) return true;
    if (state.loginTimer) window.clearTimeout(state.loginTimer);
    els.loginCancel.disabled = true;
    const result = await request(`/api/logins/${encodeURIComponent(state.loginSession.id)}/cancel`, { method: 'POST', body: {} });
    els.loginCancel.disabled = false;
    if (handleError(result)) return false;
    showLoginSession(result.session); return true;
  }
  async function login(account, mode = 'auto') {
    if (account.supported === false) { toast('该 Agent 已退出支持，登记和历史仍保留。', 'error'); return; }
    if (state.loginPending) return;
    if (loginActive()) { toast('请先完成或取消当前认证。'); if (!els.commandDialog.open) els.commandDialog.showModal(); return; }
    state.loginPending = true; state.loginAccount = account; state.loginSession = null; state.loginOpenedUrl = null;
    const agent = agentByName(account.agent);
    if (mode === 'auto' && agent && ['browser', 'web_config'].includes(agent.login_mode)) {
      state.loginPopup = window.open('about:blank', '_blank');
      if (state.loginPopup) state.loginPopup.opener = null;
    }
    const result = await request(`/api/accounts/${encodeURIComponent(account.name)}/login`, { method: 'POST', body: { mode } });
    state.loginPending = false;
    if (handleError(result)) { closeBlankLoginPopup(); return; }
    els.authLink.hidden = true; els.authLink.removeAttribute('href'); text(els.loginStatus, '');
    els.loginCancel.hidden = true; els.loginTerminal.hidden = true;
    showLoginGuide(result.session || result);
    if (result.session) { showLoginSession(result.session); if (loginActive()) state.loginTimer = window.setTimeout(() => pollLogin(result.session.id), 300); }
    else closeBlankLoginPopup();
  }
  function openAddDialog(agentName) { fillAgentOptions(agentName); els.accountDialog.showModal(); }
  function fillAgentOptions(preferred) { els.accountAgent.replaceChildren(); state.agents.forEach((agent) => { const option = document.createElement('option'); option.value = agent.name; text(option, titleForAgent(agent.name)); els.accountAgent.append(option); }); const choice = preferred && agentByName(preferred) ? preferred : (agentByName('antigravity') || state.agents[0] || {}).name; if (choice) els.accountAgent.value = choice; updateModeHelp(); }
  function updateModeHelp() { const agent = agentByName(els.accountAgent.value); const managed = Boolean(agent && agent.managed_supported); const option = els.accountMode.querySelector('option[value="managed"]'); option.disabled = !managed; if (!managed && els.accountMode.value === 'managed') els.accountMode.value = ''; text(els.modeHelp, managed ? 'managed 使用 Agent 支持的隔离能力。' : '该 Agent 未声明 managed；current 必须由你明确选择。'); }
  async function createAccount(event) { if (event.submitter && event.submitter.value === 'cancel') return; event.preventDefault(); els.accountFormError.hidden = true; const payload = { agent: els.accountAgent.value, label: els.accountLabel.value.trim(), mode: els.accountMode.value }; if (els.accountName.value.trim()) payload.name = els.accountName.value.trim(); const result = await request('/api/accounts', { method: 'POST', body: payload }); if (handleError(result)) { text(els.accountFormError, apiError(result).message); els.accountFormError.hidden = false; return; } els.accountDialog.close(); els.accountForm.reset(); await refreshAccounts(); state.loginNextAccount = result.account || state.accounts.find((account) => account.agent === payload.agent); renderLogin(); window.location.hash = '#/login'; toast('账号已创建，下一步请明确点击官方登录。', 'success'); }
  function openAccountDetail(account) { state.detailAccount = account; text(els.detailTitle, account.label || account.name); text(els.detailLabel, account.label || ''); els.detailLabel.value = account.label || ''; els.detailError.hidden = true; els.detailList.replaceChildren(); [['账号 ID', account.name], ['Agent', titleForAgent(account.agent)], ['模式', account.mode || '未知'], ['占用', account.inflight > 0 ? `${account.inflight} 个任务` : '空闲'], ['配额来源', quotaRows(account)[0]?.source || '未提供官方额度接口'], ['登录态', verificationText(account)], ['检查时间', formatDate(account.verification?.checked_at)]].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value); item.append(dt, dd); els.detailList.append(item); }); els.detailLogin.disabled = account.supported === false || account.oauth_supported === false || !account.enabled; $('detail-verify').disabled = account.supported === false || account.oauth_supported === false || !account.enabled || Boolean(verificationPending(account)); if (!els.detailDialog.open) els.detailDialog.showModal(); }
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

  async function refreshAgents() {
    const version = ++state.agentsVersion;
    const result = await request('/api/agents');
    if (version !== state.agentsVersion || handleError(result)) return;
    state.agents = result.agents || []; renderLogin(); renderCapabilities(); renderRunSelectors();
  }
  async function checkAgents() {
    if (state.installationSubmitting) return;
    state.installationSubmitting = true;
    document.querySelectorAll('[data-check-agents]').forEach((button) => { button.disabled = true; });
    try {
      const result = await request('/api/agents/check', { method: 'POST', body: {} });
      if (!handleError(result)) { rememberJob(result.job); toast('已提交本机 CLI 检测，不会运行生成任务。'); }
    } finally {
      state.installationSubmitting = false;
      document.querySelectorAll('[data-check-agents]').forEach((button) => { button.disabled = false; });
    }
  }
  async function verifyAccount(account) {
    if (account.supported === false || verificationPending(account)) return;
    state.verifySubmitting.add(account.name); renderAccounts();
    try {
      const result = await request(`/api/accounts/${encodeURIComponent(account.name)}/verify`, { method: 'POST', body: {} });
      if (!handleError(result)) { rememberJob(result.job); toast('已提交官方登录态检查；结果会同步到账户和任务列表。'); }
    } finally { state.verifySubmitting.delete(account.name); renderAccounts(); }
  }

  async function submitQuota(agent, account, group) {
    const key = `${agent}:${account || 'all'}:${group}`;
    if (state.quotaSubmitting.has(key)) return;
    state.quotaSubmitting.add(key); renderQuota(); renderAccounts();
    try {
      const result = await request('/api/quota/refresh', { method: 'POST', body: { agent, account, group } });
      if (handleError(result)) return;
      rememberJob(result.job);
      toast('配额刷新已提交，可继续其他操作。', 'success');
    } finally { state.quotaSubmitting.delete(key); renderQuota(); renderAccounts(); }
  }
  async function refreshQuota(account) {
    if (!agentByName(account.agent)?.quota_supported) { toast('该 Agent 不支持官方配额刷新', 'error'); return; }
    const existing = quotaJob(account);
    if (existing) { viewJob(existing, false); window.location.hash = '#/run'; return; }
    await submitQuota(account.agent, account.name, state.quotaGroup);
  }
  async function refreshQuotaAll() {
    const agents = state.agents.filter((agent) => agent.quota_supported && state.accounts.some((account) => account.agent === agent.name && account.enabled));
    if (!agents.length) { toast('没有可刷新的已启用配额账号。', 'error'); return; }
    const group = state.quotaGroup;
    await Promise.all(agents.map((agent) => submitQuota(agent.name, undefined, group)));
  }

  async function runTask(event) {
    event.preventDefault();
    const button = els.runForm.querySelector('[type="submit"]'); if (button.disabled) return;
    const payload = { agent: els.runAgent.value, account: els.runAccount.value || 'auto', model: els.runModel.value.trim() || undefined, prompt: els.runPrompt.value.trim(), cwd: els.runCwd.value.trim(), timeout: Number(els.runTimeout.value) };
    button.disabled = true; button.setAttribute('aria-busy', 'true');
    try {
      const result = await request('/api/runs', { method: 'POST', body: payload });
      if (handleError(result)) return;
      state.drafts.set(result.job.id, payload); rememberJob(result.job);
      toast('任务已提交，可继续提交其他账号的任务。', 'success');
    } finally { button.disabled = false; button.removeAttribute('aria-busy'); }
  }
  async function viewJob(job, modal = true) {
    const version = state.detailVersion = (state.detailVersion || 0) + 1;
    state.selectedJob = job.id; renderJobs();
    const panel = $('job-detail'); panel.hidden = false;
    text($('selected-job-title'), jobTitle(job));
    text($('selected-job-status'), statusLabel(job.status)); $('selected-job-status').className = `status-chip ${job.status}`;
    text($('selected-job-meta'), `${job.account || '自动选路'} · ${formatDate(job.created_at)} · ${job.id}`);
    text($('selected-job-output'), '正在加载详情…'); $('copy-result').disabled = true;
    $('reuse-input').disabled = !state.drafts.has(job.id);
    const result = await request(`/api/jobs/${encodeURIComponent(job.id)}`);
    if (state.selectedJob !== job.id || version !== state.detailVersion) return;
    if (handleError(result)) { text($('selected-job-output'), apiError(result).message); return; }
    const data = result.job;
    const output = data.kind === 'run' && data.result ? `${data.result.response || ''}\n\n${JSON.stringify({ ...data.result, response: undefined }, null, 2)}` : JSON.stringify(data, null, 2);
    text($('selected-job-output'), output); text($('job-output'), output); $('copy-result').disabled = false;
    if (modal && !els.resultDialog.open) els.resultDialog.showModal();
  }
  async function cancelJob(job) {
    const button = els.jobList.querySelector(`[data-job-id="${CSS.escape(job.id)}"] .cancel-job`);
    if (button) { button.disabled = true; text(button, '取消中…'); }
    const result = await request(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: 'POST', body: {} });
    if (!handleError(result)) { rememberJob(result.job); await refreshAccounts(); if (state.route === 'history') await loadHistory(); }
    else if (button) { button.disabled = false; text(button, '取消'); }
  }
  function updatePolling() {
    window.clearTimeout(state.pollTimer); state.pollTimer = null;
    if (document.hidden || state.jobsFlight) return;
    const interval = state.pollFailures ? Math.min(30000, 1000 * (2 ** Math.min(state.pollFailures, 5))) : state.jobs.some(isActive) ? 800 : 6000;
    state.pollTimer = window.setTimeout(() => { state.pollTimer = null; refreshJobs(); }, interval);
  }

  async function loadHistory() { const version = ++state.historyVersion; const params = new URLSearchParams({ page: String(state.historyPage), page_size: String(state.historyPageSize) }); if (els.historyAgent.value) params.set('agent', els.historyAgent.value); if (els.historyAccount.value) params.set('account', els.historyAccount.value); if (els.historyStatus.value) params.set('status', els.historyStatus.value); const result = await request(`/api/history?${params.toString()}`); if (version !== state.historyVersion || handleError(result)) return; state.historyData = result; renderHistory(); }
  function renderHistory() { const data = state.historyData || { runs: [], total: 0, page: 1, page_size: state.historyPageSize }; els.historyBody.replaceChildren(); els.historyEmpty.hidden = Boolean(data.runs && data.runs.length); (data.runs || []).forEach((run) => { const row = document.createElement('tr'); [formatDate(run.finished), `${run.account || '—'} / ${titleForAgent(run.agent)}`, run.model || '—'].forEach((value) => { const cell = document.createElement('td'); text(cell, value); row.append(cell); }); const statusCell = document.createElement('td'); const chip = document.createElement('span'); chip.className = `status-chip ${run.status || ''}`; text(chip, ({ success: '成功', error: '失败', cancelled: '已取消' })[run.status] || run.status || '未知'); statusCell.append(chip); row.append(statusCell); const code = document.createElement('td'); text(code, run.native_exit_code == null ? '—' : run.native_exit_code); row.append(code); const duration = document.createElement('td'); text(duration, formatDuration(run.duration)); row.append(duration); ['完成时间', '账号 / Agent', '模型', '状态', '退出码', '耗时'].forEach((label, index) => row.children[index].dataset.label = label); els.historyBody.append(row); }); const total = Number(data.total || 0); const pages = Math.max(1, Math.ceil(total / Number(data.page_size || state.historyPageSize))); text(els.historySummary, total ? `${(data.page - 1) * data.page_size + 1}–${Math.min(data.page * data.page_size, total)} / ${total}` : '0 条记录'); text(els.historyPage, `${data.page || state.historyPage} / ${pages}`); els.historyPrev.disabled = (data.page || state.historyPage) <= 1; els.historyNext.disabled = (data.page || state.historyPage) >= pages; }
  async function loadSystem() { const result = await request('/api/system'); if (handleError(result)) return; els.systemDetails.replaceChildren(); [['版本', result.version], ['监听', result.listen], ['Web 并行度', result.security && result.security.web_job_parallelism], ['结果保留', result.security && result.security.result_retention ? `${result.security.result_retention} 条` : '—'], ['官方 CLI 认证', result.security && result.security.official_cli_auth ? '已启用' : '未启用'], ['凭证导入', result.security && result.security.credential_import ? '已启用' : '未启用'], ['响应持久化', result.security && result.security.response_persisted ? '已启用' : '未启用']].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value == null ? '未知' : value); item.append(dt, dd); els.systemDetails.append(item); }); }

  function openSidebar() {
    state.sidebarFocus = document.activeElement; els.shell.classList.remove('sidebar-collapsed'); els.sidebar.inert = false;
    els.sidebar.classList.add('mobile-open'); els.sidebarScrim.hidden = false; $('main-content').inert = true; document.body.classList.add('drawer-open');
    $('sidebar-open').setAttribute('aria-expanded', 'true'); els.sidebar.querySelector('a.active')?.focus();
  }
  function closeSidebar() {
    const wasOpen = els.sidebar.classList.contains('mobile-open');
    els.sidebar.classList.remove('mobile-open'); els.sidebarScrim.hidden = true; $('main-content').inert = false; document.body.classList.remove('drawer-open');
    $('sidebar-open').setAttribute('aria-expanded', 'false'); els.sidebar.inert = window.innerWidth <= 720;
    if (wasOpen) state.sidebarFocus?.focus({ preventScroll: true });
  }
  function bind() {
    $('sidebar-open').setAttribute('aria-controls', 'sidebar'); $('sidebar-open').setAttribute('aria-expanded', 'false');
    els.sidebar.inert = window.innerWidth <= 720;
    window.addEventListener('resize', () => { if (window.innerWidth > 720) closeSidebar(); else els.sidebar.inert = !els.sidebar.classList.contains('mobile-open'); });
    document.addEventListener('keydown', (event) => {
      if (!els.sidebar.classList.contains('mobile-open')) return;
      if (event.key === 'Escape') { event.preventDefault(); closeSidebar(); }
      if (event.key === 'Tab') {
        const focusable = [...els.sidebar.querySelectorAll('a, button')].filter((node) => node.offsetParent !== null);
        const first = focusable[0], last = focusable.at(-1);
        if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
        else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
      }
    });
    document.querySelectorAll('dialog').forEach((dialog) => { const title = dialog.querySelector('h2'); if (title) { if (!title.id) title.id = `${dialog.id}-title`; dialog.setAttribute('aria-labelledby', title.id); } });
    const icons = { overview: 'M3 10 12 3l9 7v10H3Z M9 20v-7h6v7', run: 'm8 5 11 7-11 7Z', accounts: 'M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2 M9 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8 M17 4a4 4 0 0 1 0 8 M22 21v-2a4 4 0 0 0-3-4', login: 'M14 3h7v7 M21 3 11 13 M10 3H3v18h18v-7', agents: 'M5 5h14v14H5Z M9 9h6v6H9Z M9 1v4 M15 1v4 M9 19v4 M15 19v4 M1 9h4 M19 9h4 M1 15h4 M19 15h4', quota: 'M3 3v18h18 M7 16v-4 M12 16V8 M17 16V5', history: 'M3 12a9 9 0 1 0 3-7 M3 3v5h5 M12 7v5l3 2', system: 'M4 6h16 M4 12h16 M4 18h16 M8 3v6 M16 9v6 M10 15v6' };
    document.querySelectorAll('[data-route] .nav-icon').forEach((node) => { const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg'); svg.setAttribute('viewBox', '0 0 24 24'); svg.setAttribute('aria-hidden', 'true'); const path = document.createElementNS(svg.namespaceURI, 'path'); path.setAttribute('d', icons[node.parentElement.dataset.route]); svg.append(path); node.replaceChildren(svg); });
    document.querySelectorAll('[data-check-agents]').forEach((button) => button.addEventListener('click', checkAgents));
    $('detail-verify').addEventListener('click', () => { if (state.detailAccount) verifyAccount(state.detailAccount); });
    $('job-filter').addEventListener('change', (event) => { state.jobFilter = event.target.value; renderJobs(); });
    $('copy-result').addEventListener('click', async () => { try { await navigator.clipboard.writeText($('selected-job-output').textContent); toast('结果已复制', 'success'); } catch (_) { toast('复制失败，请选中结果手动复制。', 'error'); } });
    $('reuse-input').addEventListener('click', () => {
      const payload = state.drafts.get(state.selectedJob); if (!payload) return;
      if (payload.account !== 'auto' && !accountByName(payload.account)?.enabled) { toast('原账号已移除或停用，请手动选择新账号。', 'error'); return; }
      els.runAgent.value = payload.agent; state.selectorSignature = ''; renderRunSelectors(); els.runAccount.value = payload.account;
      els.runModel.value = payload.model || ''; els.runCwd.value = payload.cwd; els.runTimeout.value = payload.timeout; els.runPrompt.value = payload.prompt;
      els.runPrompt.focus(); toast('输入已填回表单，尚未提交。');
    });
    document.addEventListener('visibilitychange', () => { if (document.hidden) { window.clearTimeout(state.pollTimer); state.pollTimer = null; } else refreshJobs(); });
    window.addEventListener('hashchange', handleRoute); $('sidebar-open').addEventListener('click', openSidebar); $('sidebar-close').addEventListener('click', closeSidebar); els.sidebarScrim.addEventListener('click', closeSidebar); $('sidebar-toggle').addEventListener('click', () => els.shell.classList.toggle('sidebar-collapsed'));
    els.refreshAll.addEventListener('click', refreshAll); $('accounts-refresh').addEventListener('click', () => refreshAccounts(true)); $('refresh-quota-all').addEventListener('click', refreshQuotaAll); $('history-refresh').addEventListener('click', loadHistory); $('open-add').addEventListener('click', () => openAddDialog()); document.querySelector('[data-empty-add]').addEventListener('click', () => openAddDialog());
    els.accountSearch.addEventListener('input', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); }); [els.accountAgentFilter, els.accountEnabledFilter, els.accountBusyFilter].forEach((control) => control.addEventListener('change', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); })); els.accountPageSize.addEventListener('change', (event) => { state.accountPageSize = Number(event.target.value); state.accountPage = 1; state.selected.clear(); renderAccounts(); }); els.accountPrev.addEventListener('click', () => { state.accountPage -= 1; state.selected.clear(); renderAccounts(); }); els.accountNext.addEventListener('click', () => { state.accountPage += 1; state.selected.clear(); renderAccounts(); }); $('accounts-card-view').addEventListener('click', () => { state.accountView = 'cards'; writeLocal('seatmux-account-view', 'cards'); $('accounts-card-view').classList.add('active'); $('accounts-list-view').classList.remove('active'); renderAccounts(); }); $('accounts-list-view').addEventListener('click', () => { state.accountView = 'list'; writeLocal('seatmux-account-view', 'list'); $('accounts-list-view').classList.add('active'); $('accounts-card-view').classList.remove('active'); renderAccounts(); }); $('clear-account-selection').addEventListener('click', () => { state.selected.clear(); renderAccounts(); }); $('select-visible-accounts').addEventListener('click', () => { const filtered = filteredAccounts(); const start = (state.accountPage - 1) * state.accountPageSize; filtered.slice(start, start + state.accountPageSize).forEach((account) => state.selected.add(account.name)); renderAccounts(); }); $('batch-enable').addEventListener('click', () => batchAccounts(true)); $('batch-disable').addEventListener('click', () => batchAccounts(false)); $('batch-remove').addEventListener('click', () => batchAccounts(null));
    $('quota-search').addEventListener('input', renderQuota);
    els.runAgent.addEventListener('change', renderRunSelectors); els.runForm.addEventListener('submit', runTask); els.quotaGroup.addEventListener('change', (event) => { state.quotaGroup = event.target.value; renderAccounts(); renderQuota(); }); els.accountAgent.addEventListener('change', updateModeHelp); els.accountMode.addEventListener('change', updateModeHelp); els.accountForm.addEventListener('submit', createAccount); els.detailForm.addEventListener('submit', saveAccountDetail); els.detailLogin.addEventListener('click', () => { if (state.detailAccount) login(state.detailAccount); }); els.loginNextAction.addEventListener('click', () => { if (loginActive()) { if (!els.commandDialog.open) els.commandDialog.showModal(); } else if (state.loginNextAccount) login(state.loginNextAccount); });
    els.loginCancel.addEventListener('click', cancelLogin);
    els.loginTerminal.addEventListener('click', async () => { const account = state.loginAccount; if (account && (!loginActive() || await cancelLogin())) login(account, 'terminal'); });
    els.confirmForm.addEventListener('submit', async (event) => { if (event.submitter && event.submitter.value === 'default' && state.confirmAction) { event.preventDefault(); const action = state.confirmAction; state.confirmAction = null; els.confirmDialog.close(); await action(); } }); els.copyCommand.addEventListener('click', async () => { try { await navigator.clipboard.writeText(els.loginCommand.textContent); toast('命令已复制', 'success'); } catch (_) { toast('复制失败，请手动复制命令', 'error'); } });
    els.historyAgent.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyAccount.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyStatus.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyPrev.addEventListener('click', () => { state.historyPage -= 1; loadHistory(); }); els.historyNext.addEventListener('click', () => { state.historyPage += 1; loadHistory(); }); els.themeToggle.addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark')); els.themeSelect.addEventListener('change', (event) => setTheme(event.target.value)); $('view-density').addEventListener('change', (event) => { document.body.classList.toggle('compact-density', event.target.value === 'compact'); writeLocal('seatmux-density', event.target.value); });
  }

  initPreferences(); bind(); handleRoute(); renderAll(); loadInitial();
})();
