(() => {
  'use strict';

  const state = {
    agents: [], accounts: [], jobs: [], selected: new Set(),
    route: 'overview', accountPage: 1, accountPageSize: 12, accountView: 'cards', quotaGroup: 'gemini',
    quotaBatchMessage: '', quotaSubmitting: new Set(), drafts: new Map(), jobFilter: 'all', selectedJob: null,
    jobsFlight: null, jobsVersion: 0, pollFailures: 0, accountsVersion: 0, agentsVersion: 0, historyVersion: 0, selectorSignature: '',
    initializing: true, loaded: { agents: false, accounts: false, context: false }, jobsConnected: false, contextFlight: null,
    editedFields: new Set(), detailVersion: 0, detailLoading: null, selectedResultKey: null, selectedDetail: null,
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
    runResultPanel: $('run-result-panel'), runResultTitle: $('run-result-title'), runResultMeta: $('run-result-meta'), runResultStatus: $('run-result-status'), runResultBody: $('run-result-body'), runStop: $('run-stop'), runRetry: $('run-retry'), runCopy: $('run-copy'), runDiagnostics: $('run-diagnostics'), runDiagnosticsList: $('run-diagnostics-list'), runCwdSummary: $('run-cwd-summary'),
    providerGrid: $('provider-grid'), loginNext: $('login-next'), loginNextText: $('login-next-text'), loginNextAction: $('login-next-action'), capabilityGrid: $('agent-capability-grid'), loginRetry: $('login-retry'), loginSteps: $('login-steps'),
    quotaGroup: $('quota-group'), quotaGrid: $('quota-grid'), quotaBusyNote: $('quota-busy-note'), refreshQuotaAll: $('refresh-quota-all'),
    historyAgent: $('history-agent-filter'), historyAccount: $('history-account-filter'), historyStatus: $('history-status-filter'), historyBody: $('history-table-body'), historyEmpty: $('history-empty'), historySummary: $('history-summary'), historyPage: $('history-page'), historyPrev: $('history-prev'), historyNext: $('history-next'),
    systemDetails: $('system-details'), accountDialog: $('account-dialog'), accountForm: $('account-form'), accountAgent: $('account-agent'), accountMode: $('account-mode'), accountLabel: $('account-label'), accountName: $('account-name'), modeHelp: $('mode-help'), accountFormError: $('account-form-error'), accountsAddInline: $('accounts-add-inline'),
    detailDialog: $('account-detail-dialog'), detailForm: $('account-detail-form'), detailTitle: $('detail-title'), detailList: $('account-detail-list'), detailLabel: $('detail-label'), detailLogin: $('detail-login'), detailError: $('detail-error'),
    confirmDialog: $('confirm-dialog'), confirmForm: $('confirm-form'), confirmTitle: $('confirm-title'), confirmMessage: $('confirm-message'), confirmAction: $('confirm-action'), commandDialog: $('command-dialog'), commandMessage: $('command-message'), commandHint: $('command-hint'), commandDoc: $('command-doc'), loginStatus: $('login-status'), authLink: $('auth-link'), loginCancel: $('login-cancel'), loginTerminal: $('login-terminal'), loginCommand: $('login-command'), copyCommand: $('copy-command')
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
    const error = ({ timeout: '检查超时', isolation_permission_denied: '系统拒绝启动隔离', auth_probe_failed: '官方检查失败', auth_status_unknown: '状态输出无法识别', profile_missing: '请先连接账号' })[v.error?.code];
    return `${label}${v.auth_method ? ` · ${v.auth_method}` : ''}${error ? ` · ${error}${v.error?.phase ? ` (${v.error.phase})` : ''}` : ''}${fresh ? '' : ' · 已过期'}`;
  }
  function verificationPending(account) { return state.verifySubmitting.has(account.name) || state.jobs.some((job) => job.kind === 'verify' && job.account === account.name && isActive(job)); }
  function jobTitle(job) { return `${({ quota: '配额刷新', verify: '登录态检查', agents: '本机 CLI 检测', run: '请求' })[job.kind] || '任务'}${job.agent ? ` · ${titleForAgent(job.agent)}` : ''}`; }
  function installationText(agent) { const i = agent.installation; return !i ? '尚未检测安装' : i.installed ? `已安装 · ${i.version || '版本未知'}` : `未通过安装检测 · ${i.error || '请检查官方 CLI'}`; }
  function formatDate(value) { if (!value) return '—'; const date = new Date(Number(value) * 1000 || value); return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }); }
  function formatDuration(value) { if (value == null || value === '') return '—'; const seconds = Number(value); return Number.isFinite(seconds) ? `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} 秒` : String(value); }
  const isActive = (job) => ['running', 'queued'].includes(job.status);
  const statusLabel = (status) => ({ queued: '排队中', running: '运行中', success: '已完成', error: '失败', cancelled: '已取消' }[status] || '未知');
  function quotaJob(account, group = state.quotaGroup) { return state.jobs.find((job) => job.kind === 'quota' && isActive(job) && job.agent === account.agent && job.group === group && (!job.account || job.account === account.name)); }
  function quotaPending(account) { return quotaJob(account) || state.quotaSubmitting.has(`${account.agent}:${account.name}:${state.quotaGroup}`) || state.quotaSubmitting.has(`${account.agent}:all:${state.quotaGroup}`); }
  function connection(ok = state.jobsConnected) {
    state.jobsConnected = ok;
    const ready = ok && Object.values(state.loaded).every(Boolean);
    $('connection-state').classList.toggle('offline', !ready);
    text($('connection-label'), ready ? '本机已连接' : ok ? '连接恢复中 · 正在补齐页面数据' : '连接中断 · 正在重连');
  }
  function rememberJob(job) { const { result, ...summary } = job; state.jobsVersion += 1; state.jobs = [summary, ...state.jobs.filter((item) => item.id !== job.id)]; renderJobs(); renderQuota(); renderAccounts(); updatePolling(); }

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
      if (!data || typeof data !== 'object' || Array.isArray(data)) data = { error: { code: 'invalid_response', message: '服务返回了无法读取的响应' } };
      if (!response.ok) {
        const failure = data.error ? data : { error: { code: `http_${response.status}`, message: data.message || '请求未成功' } };
        return { ...failure, deliveryUnknown: response.status >= 500 || data.error?.code === 'invalid_response' };
      }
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
    const aliases = { overview: 'run', login: 'accounts', agents: 'system' };
    const allowed = ['run', 'accounts', 'quota', 'history', 'system'];
    const previousRoute = state.route;
    state.route = aliases[route] || (allowed.includes(route) ? route : 'run');
    if (previousRoute !== state.route) window.scrollTo(0, 0);
    document.querySelectorAll('.view-section').forEach((section) => { section.hidden = section.dataset.view !== state.route; });
    document.querySelectorAll('[data-route]').forEach((link) => { const active = link.dataset.route === state.route; link.classList.toggle('active', active); if (active) link.setAttribute('aria-current', 'page'); else link.removeAttribute('aria-current'); });
    text(els.pageTitle, ({ run: '工作台', accounts: '账号', quota: '额度', history: '历史', system: '系统' })[state.route]);
    if (state.route === 'history') loadHistory();
    if (state.route === 'system') loadSystem();
    if (state.route === 'quota') refreshAccounts(false, true);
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
    return (windows.length ? windows : [{ name: 'unknown', remaining: null }]).map((entry) => ({ ...entry, error: group ? group.error : 'not_measured', available: Boolean(group && group.available), fresh: Boolean(group && group.fresh), observed_at: group && group.observed_at, ttl: group && group.ttl, source: group && group.source }));
  }
  function quotaState(entry, account) {
    if (entry.error === 'account_busy') return { className: 'busy', text: Number.isFinite(Number(entry.remaining)) && entry.remaining != null ? `忙碌 · 上次 ${Math.round(Number(entry.remaining) * 100)}%` : '忙碌' };
    if (entry.error === 'quota_group_unavailable') return { className: 'unknown', text: '官方未提供此组额度' };
    if (['auth_required', 'profile_missing'].includes(entry.error)) return { className: 'error', text: '需要登录' };
    const checkError = ({ timeout: '查询超时', quota_access_denied: '官方拒绝额度访问', quota_rate_limited: '官方额度查询限流', unsafe_credentials: '凭据路径或权限不安全' })[entry.error];
    if (entry.error && !['not_measured', 'quota_incomplete'].includes(entry.error)) return { className: 'error', text: `${checkError || '查询失败'}${entry.remaining != null ? ` · 上次 ${Math.round(Number(entry.remaining) * 100)}%` : ''}` };
    if (entry.remaining === null || entry.remaining === undefined || !Number.isFinite(Number(entry.remaining))) return { className: 'unknown', text: '未知' };
    const percent = Math.max(0, Math.min(100, Math.round(Number(entry.remaining) * 100)));
    if (!entry.fresh || (entry.resets_at && Number(entry.resets_at) <= Date.now() / 1000)) return { className: 'expired', text: `${percent}% · 已过期` };
    if (!entry.available && entry.error !== 'quota_incomplete') return { className: 'unknown', text: '未知' };
    return { className: '', text: percent === 0 ? '0% · 已耗尽' : `${percent}%` };
  }
  function quotaUpdated(account) { if (!agentByName(account.agent)?.quota_supported) return '不以猜测的额度参与自动选路'; const group = (account.quotas || []).find((entry) => entry.group === state.quotaGroup); return group && group.observed_at ? `${group.source || '来源未知'} · ${formatDate(group.observed_at)}${group.error === 'quota_incomplete' ? ' · 窗口不完整，不参与自动选路' : ''}` : '尚未探测；不会把未知配额当满额'; }
  function buildQuotaList(account) {
    const list = document.createElement('div'); list.className = 'quota-list';
    if (!agentByName(account.agent)?.quota_supported) { const note = document.createElement('p'); note.className = 'quota-unavailable'; text(note, '暂无官方配额查询 · 请显式选择账号执行任务'); list.append(note); return list; }
    quotaRows(account).forEach((entry) => { const row = document.createElement('div'); row.className = 'quota-row'; const copy = document.createElement('div'); copy.className = 'quota-copy'; const name = document.createElement('span'); name.className = 'quota-name'; text(name, ({ '5h': '五小时窗口', weekly: '每周窗口', unknown: '额度' })[entry.name] || entry.name); const status = document.createElement('span'); status.className = 'quota-status'; const result = quotaState(entry, account); if (result.className) status.classList.add(result.className); status.title = result.text; copy.append(name, status); const value = document.createElement('span'); value.className = `quota-value${result.className ? ' muted' : ''}`; text(value, result.text); row.append(copy, value); if (!result.className) { const meter = document.createElement('meter'); meter.className = 'quota-meter'; meter.min = 0; meter.max = 100; meter.value = Math.max(0, Math.min(100, Number(entry.remaining) * 100)); meter.setAttribute('aria-label', `${entry.name === '5h' ? '五小时' : '每周'}剩余额度`); meter.title = result.text; row.append(meter); } if (entry.resets_at) { const reset = document.createElement('small'); reset.className = 'quota-reset'; text(reset, `重置：${formatDate(entry.resets_at)}`); row.append(reset); } list.append(row); });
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
    const agent = els.runAgent.value; els.runAccount.replaceChildren(); const auto = document.createElement('option'); auto.value = 'auto'; text(auto, '自动选择账号'); els.runAccount.append(auto); state.accounts.filter((account) => account.agent === agent).forEach((account) => { const option = document.createElement('option'); option.value = account.name; text(option, `${account.label || account.name}${account.enabled ? '' : ' · 已停用'}`); option.disabled = !account.enabled || account.oauth_supported === false; els.runAccount.append(option); }); if ([...els.runAccount.options].some((option) => option.value === currentAccount && !option.disabled)) els.runAccount.value = currentAccount; else if (currentAccount === 'auto') els.runAccount.value = 'auto';
  }
  function renderJobs() {
    const visibleJobs = state.jobs.filter((job) => job.kind === 'run');
    const active = visibleJobs.filter((job) => job.status === 'running').length;
    const queued = visibleJobs.filter((job) => job.status === 'queued').length;
    text(els.navJobCount, active + queued); els.navJobCount.hidden = active + queued === 0;
    text($('job-total'), visibleJobs.length);
    const signature = JSON.stringify([visibleJobs, state.jobFilter]);
    if (signature === state.jobsRender) return;
    state.jobsRender = signature;
    els.jobList.replaceChildren();
    const jobs = visibleJobs.filter((job) => state.jobFilter === 'all' || (state.jobFilter === 'active' ? isActive(job) : job.status === state.jobFilter));
    if (!jobs.length) {
      const empty = document.createElement('div'); empty.className = 'task-empty';
      const title = document.createElement('h3'); text(title, visibleJobs.length ? '没有匹配的记录' : '准备好开始了吗？');
      const note = document.createElement('p'); text(note, visibleJobs.length ? '切换筛选条件查看其他记录。' : '输入指令后发送，回复会直接显示在结果区。');
      empty.append(title, note); els.jobList.append(empty);
    }
    jobs.forEach((job) => {
      const node = document.importNode($('job-template').content, true);
      const card = node.querySelector('.job-card'); card.dataset.jobId = job.id; card.classList.add(job.status);
      text(node.querySelector('.job-kind'), job.kind === 'quota' ? '◔' : '↗');
      text(node.querySelector('.job-title'), jobTitle(job));
      const detail = node.querySelector('.job-detail'); text(detail, `${accountByName(job.account)?.label || job.account || '自动选路'}${job.model ? ` · ${job.model}` : ''}`);
      const result = node.querySelector('.job-result'); result.classList.add(job.status); text(result, job.permissions?.length ? '等待授权' : statusLabel(job.status));
      const cancel = node.querySelector('.cancel-job'); cancel.hidden = !isActive(job); cancel.addEventListener('click', () => cancelJob(job));
      const open = document.createElement('button'); open.className = 'secondary-button open-reply'; open.type = 'button'; text(open, '打开回复'); open.addEventListener('click', () => { viewJob(job); els.runResultPanel.scrollIntoView({ block: 'nearest' }); }); card.append(open);
      if (job.progress?.total) {
        const note = document.createElement('p'); note.className = 'job-progress-note'; text(note, `${job.progress.completed}/${job.progress.total} 已处理 · ${job.progress.failed} 项未成功`); card.append(note);
        const items = document.createElement('div'); items.className = 'quota-batch-items';
        (job.progress.items || []).forEach((item) => { const chip = document.createElement('span'); chip.className = `quota-item-chip ${item.status}`; text(chip, `${item.account} · ${{queued:'排队中',running:'查询中',success:'完成',error:'失败',skipped:'跳过'}[item.status] || item.status}`); items.append(chip); }); card.append(items);
      }
      if (job.error) { const note = document.createElement('p'); note.className = 'job-error'; text(note, job.error.message); card.append(note); }
      (job.permissions || []).forEach((permission) => {
        const section = document.createElement('section'); section.className = 'job-permission';
        const title = document.createElement('strong'); text(title, '等待你的单次授权');
        const detail = document.createElement('pre'); text(detail, permission.detail);
        section.append(title, detail);
        permission.options.forEach((option) => {
          const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary-button';
          text(button, option.kind === 'allow_once' ? '仅允许这一次' : '拒绝');
          button.addEventListener('click', async () => {
            section.querySelectorAll('button').forEach((item) => { item.disabled = true; });
            const response = await request(`/api/jobs/${encodeURIComponent(job.id)}/permissions/${encodeURIComponent(permission.id)}`, { method: 'POST', body: { option_id: option.id } });
            if (!handleError(response)) { await refreshJobs(); }
            else section.querySelectorAll('button').forEach((item) => { item.disabled = false; });
          });
          section.append(button);
        });
        card.append(section);
      });
      els.jobList.append(node);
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
      panel.append(head, buildQuotaList(account), updated);
      const progress = state.jobs.find((job) => job.kind === 'quota' && job.group === state.quotaGroup && job.agent === account.agent && job.progress?.items?.some((item) => item.account === account.name))?.progress.items.find((item) => item.account === account.name);
      if (progress) { panel.dataset.refreshStatus = progress.status; const line = document.createElement('p'); line.className = 'quota-item-status field-help'; text(line, ({queued:'等待查询', running:'正在查询', success:'已更新', error:'查询失败，可点击刷新重试', skipped:'账号忙碌，暂未更新'})[progress.status]); panel.append(line); if (quotaPending(account) && ['success', 'error', 'skipped'].includes(progress.status)) text(button, ({success:'已更新', error:'查询失败', skipped:'暂未更新'})[progress.status]); }
      els.quotaGrid.append(panel);
    });
    const jobs = state.jobs.filter((job) => job.kind === 'quota' && job.group === state.quotaGroup && isActive(job)).slice(0, 4);
    els.quotaBusyNote.hidden = !jobs.length; els.quotaBusyNote.replaceChildren();
    jobs.forEach((job) => {
      const row = document.createElement('div'); row.className = 'quota-activity-row';
      const label = document.createElement('span'); const p = job.progress;
      text(label, `${job.account ? accountByName(job.account)?.label || job.account : titleForAgent(job.agent) + ' · 批量'}：${statusLabel(job.status)}${p?.total ? ` · ${p.completed}/${p.total} 已处理，${p.failed} 项未成功` : ''}`);
      const action = document.createElement('button'); action.type = 'button'; action.className = 'text-button'; text(action, '停止刷新');
      action.addEventListener('click', () => cancelJob(job)); row.append(label, action); els.quotaBusyNote.append(row);
    });
    els.refreshQuotaAll.disabled = [...state.quotaSubmitting].some((key) => key.endsWith(`:all:${state.quotaGroup}`)) || jobs.some((job) => !job.account && isActive(job));
    text(els.refreshQuotaAll, els.refreshQuotaAll.disabled ? '批量刷新中…' : '并行刷新全部');
  }

  function renderAll() { renderAgentsNav(); renderAccounts(); renderRunSelectors(); renderJobs(); renderCapabilities(); renderQuota(); }

  function applyContextDefaults() {
    if (!state.editedFields.has('cwd') && !els.runCwd.value && state.context?.cwd) els.runCwd.value = state.context.cwd;
    if (!els.runCwd.value) $('run-advanced').open = true;
    text(els.runCwdSummary, els.runCwd.value || '请选择工作目录');
    if (!state.editedFields.has('model') && !els.runModel.value && state.context?.default_models?.[els.runAgent.value]) els.runModel.value = state.context.default_models[els.runAgent.value];
  }
  function loadContext() {
    if (state.contextFlight) return state.contextFlight;
    state.contextFlight = (async () => {
      const result = await request('/api/context');
      if (result.error) return false;
      state.context = result; state.loaded.context = true;
      applyContextDefaults(); connection(); return true;
    })().finally(() => { state.contextFlight = null; });
    return state.contextFlight;
  }
  async function loadSettings() {
    const result = await request('/api/settings');
    if (!result.settings) return;
    // 静态文件可先于常驻后端更新；旧API未声明该设置时不显示或提交新字段。
    const transport = $('setting-quota_transport');
    if (transport) {
      transport.disabled = !Object.hasOwn(result.settings, 'quota_transport');
      transport.closest('.field').hidden = transport.disabled;
    }
    Object.entries(result.settings).forEach(([key, value]) => { const input = $(`setting-${key}`); if (input && document.activeElement !== input) input.value = value; });
  }
  async function saveSettings(event) {
    event.preventDefault();
    const button = event.currentTarget.querySelector('button'); button.disabled = true;
    const body = Object.fromEntries([...event.currentTarget.querySelectorAll('input:not(:disabled), select:not(:disabled)')].map((input) => [input.id.replace('setting-', ''), input.type === 'number' ? Number(input.value) : input.value]));
    try {
      const result = await request('/api/settings', { method: 'PATCH', body });
      if (!handleError(result)) { text($('settings-status'), '设置已保存并生效；在途请求不会中断。'); await refreshJobs(); }
    } finally { button.disabled = false; }
  }
  async function batchCheck(kind, all = false) {
    const accounts = state.accounts.filter((account) => (all || state.selected.has(account.name)) && account.enabled && account.supported !== false && account.oauth_supported !== false && (kind !== 'quota' || agentByName(account.agent)?.quota_supported));
    if (!accounts.length) { toast('没有符合条件的账号。'); return; }
    const results = await Promise.allSettled(accounts.map(async (account) => {
      const result = await request(kind === 'verify' ? `/api/accounts/${encodeURIComponent(account.name)}/verify` : '/api/quota/refresh', { method: 'POST', body: kind === 'verify' ? {} : { agent: account.agent, account: account.name, group: state.quotaGroup } });
      if (result.job) rememberJob(result.job);
      return { account, error: result.error ? apiError(result).message : null };
    }));
    const panel = $('batch-results'); panel.hidden = false; panel.replaceChildren();
    results.forEach((result, index) => { const row = document.createElement('p'); const value = result.status === 'fulfilled' ? result.value : { account: accounts[index], error: '提交状态未确认，请检查任务列表，不要重复发送。' }; text(row, `${value.account.label || value.account.name}：${value.error || '已提交，结果会逐项更新'}`); panel.append(row); });
    await refreshAccounts();
  }
  async function loadInitial() {
    try {
      await Promise.all([refreshAgents(false), refreshAccounts(false, true), loadContext(), refreshJobs()]);
      renderAll(); applyContextDefaults(); connection();
      if (els.accountDialog.open) fillAgentOptions(els.accountAgent.value);
    } finally { state.initializing = false; updatePolling(); }
    loadSettings();
  }
  async function refreshAccounts(showToast = false, quiet = false) {
    const version = ++state.accountsVersion;
    const result = await request('/api/accounts');
    if (version !== state.accountsVersion) return false;
    if (result.error) { if (!quiet) handleError(result); return false; }
    if (!Array.isArray(result.accounts)) return false;
    if (state.loaded.accounts && JSON.stringify(state.accounts) === JSON.stringify(result.accounts)) {
      connection(); if (showToast) toast('账号列表已刷新', 'success'); return true;
    }
    state.accounts = result.accounts; state.loaded.accounts = true;
    state.selected.forEach((name) => { if (!accountByName(name)) state.selected.delete(name); });
    renderAll(); applyContextDefaults(); connection(); if (showToast) toast('账号列表已刷新', 'success'); return true;
  }
  async function refreshAll() {
    els.refreshAll.disabled = true;
    try {
      const [agentsOk, accountsOk] = await Promise.all([refreshAgents(), refreshAccounts(false), refreshJobs()]);
      renderAll(); if (agentsOk && accountsOk) toast('Agent 与账号信息已刷新', 'success');
    } finally { els.refreshAll.disabled = false; }
  }
  function refreshJobs() {
    if (state.jobsFlight) return state.jobsFlight;
    window.clearTimeout(state.pollTimer); state.pollTimer = null;
    const version = state.jobsVersion;
    state.jobsFlight = (async () => {
      const result = await request('/api/jobs');
      if (result.error || !Array.isArray(result.jobs)) { state.pollFailures += 1; connection(false); return; }
      const reconnected = state.pollFailures > 0;
      state.pollFailures = 0; connection(true);
      if (!state.initializing) {
        if (reconnected) { Object.keys(state.loaded).forEach((key) => { state.loaded[key] = false; }); connection(); }
        await Promise.all([
          state.loaded.agents ? null : refreshAgents(false),
          state.loaded.accounts ? null : refreshAccounts(false, true),
          state.loaded.context ? null : loadContext()
        ]);
        connection();
      }
      if (version !== state.jobsVersion) return;
      const previous = new Map(state.jobs.map((job) => [job.id, job]));
      state.jobs = result.jobs || []; state.jobCounts = result.counts || {}; state.jobLimits = result.limits || null;
      const retained = new Set(state.jobs.map((job) => job.id));
      for (const id of state.drafts.keys()) if (!retained.has(id)) state.drafts.delete(id);
      const changed = state.jobs.filter((job) => previous.has(job.id) && isActive(previous.get(job.id)) && !isActive(job));
      const quotaCompleted = state.jobs.some((job) => job.kind === 'quota' && (job.progress?.completed || 0) > (previous.get(job.id)?.progress?.completed || 0));
      renderJobs(); renderQuota();
      const quotaTargetsChanged = JSON.stringify(state.jobs.filter((job) => job.kind === 'quota' && isActive(job)).map((job) => job.id)) !== JSON.stringify([...previous.values()].filter((job) => job.kind === 'quota' && isActive(job)).map((job) => job.id));
      if (quotaTargetsChanged) renderAccounts();
      if (changed.length || quotaCompleted) await refreshAccounts();
      if (changed.length) {
        text($('live-status'), '运行状态已更新。');
        if (changed.some((job) => ['agents', 'run', 'verify'].includes(job.kind))) await refreshAgents();
        if (state.route === 'history') await loadHistory();
      }
      await syncSelectedJob();
      if (!changed.length && !quotaCompleted && state.loaded.accounts) await refreshAccounts(false, true);
    })().finally(() => { state.jobsFlight = null; updatePolling(); });
    return state.jobsFlight;
  }

  function loginActive() { return state.loginSession && ['starting', 'auth_url_available', 'verifying'].includes(state.loginSession.status); }
  function closeBlankLoginPopup() { if (state.loginPopup && !state.loginOpenedUrl) { try { state.loginPopup.close(); } catch (_) {} } state.loginPopup = null; }
  function setLoginStep(step) {
    if (!els.loginSteps) return;
    const order = ['prepare', 'authorize', 'verify', 'done']; const current = order.indexOf(step);
    els.loginSteps.querySelectorAll('[data-step]').forEach((item) => { const index = order.indexOf(item.dataset.step); item.classList.toggle('active', index === current); item.classList.toggle('done', index < current); item.classList.toggle('error', step === 'error'); });
  }
  function showLoginGuide(result) {
    setLoginStep('prepare');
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
    if (!wasActive && loginActive()) setLoginStep('authorize');
    const verified = session.status === 'completed' && session.auth_verified === true;
    if (verified) setLoginStep('done'); else if (session.status === 'verifying') setLoginStep('verify'); else if (session.status === 'failed' || session.status === 'cancelled' || session.status === 'timed_out') setLoginStep('error');
    const messages = { starting: '正在准备官方授权页面…', auth_url_available: '请在新窗口选择账号并授权，完成后会自动检查连接。', verifying: '授权已收到，正在检查账号连接…', cancelled: '连接已取消，可以重新连接。', timed_out: '授权等待超时，请重新连接。' };
    text(els.loginStatus, verified ? '已连接。授权信息已由官方客户端保存，可以开始使用。' : session.status === 'completed' ? `连接检查未通过：${session.verification?.error?.message || '请重新授权后重试。'}` : messages[session.status] || session.message || '连接失败，请重试。');
    els.loginCancel.hidden = !loginActive(); els.loginCancel.disabled = false;
    els.loginRetry.hidden = loginActive() || verified;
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
    const terminalKey = `${session.id}:${session.status}:${session.auth_verified}`;
    if (!loginActive() && state.loginTerminalKey !== terminalKey) {
      state.loginTerminalKey = terminalKey;
      if (verified && state.loginPopup && !state.loginPopup.closed) state.loginPopup.close();
      closeBlankLoginPopup();
      refreshAccounts(false).then(async () => {
        await refreshAgents();
        if (verified) {
          toast('账号已连接', 'success');
          const account = accountByName(session.account);
          if (account && agentByName(account.agent)?.quota_supported) submitQuota(account.agent, account.name, state.quotaGroup);
        }
      });
    }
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
    if (mode === 'auto' && agent && ['browser', 'web_config'].includes(agent.login_mode) && (!state.loginPopup || state.loginPopup.closed)) {
      state.loginPopup = window.open('about:blank', '_blank');
      if (state.loginPopup) state.loginPopup.opener = null;
    }
    setLoginStep('prepare');
    const endpoint = `/api/accounts/${encodeURIComponent(account.name)}/login`;
    let result = await request(endpoint, { method: 'POST', body: { mode } });
    if (mode === 'auto' && result.error && (result.deliveryUnknown || ['network_error', 'invalid_response'].includes(result.error.code))) {
      const recovered = await request(endpoint);
      if (recovered.session) result = recovered;
      else result = { error: { code: 'login_delivery_unknown', message: '认证请求的结果尚未确认；恢复连接后可再次点击浏览器认证，继续已有会话，不会重复启动。' } };
    }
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
  function updateModeHelp() { const agent = agentByName(els.accountAgent.value); els.accountMode.value = 'managed'; $('create-account').disabled = !agent?.managed_supported; text(els.modeHelp, agent?.managed_supported ? '授权信息由官方客户端保存在此账号的独立目录中。' : '独立账号隔离尚不可用，请先在系统页检查运行环境。'); }
  async function createAccount(event) {
    if (event.submitter && event.submitter.value === 'cancel') return;
    event.preventDefault(); if (state.creatingAccount) return; els.accountFormError.hidden = true;
    state.creatingAccount = true; $('create-account').disabled = true;
    try {
    const payload = { agent: els.accountAgent.value, label: els.accountLabel.value.trim(), mode: els.accountMode.value };
    if (els.accountName.value.trim()) payload.name = els.accountName.value.trim();
    const agent = agentByName(payload.agent);
    if (agent && ['browser', 'web_config'].includes(agent.login_mode) && (!state.loginPopup || state.loginPopup.closed)) { state.loginPopup = window.open('about:blank', '_blank'); if (state.loginPopup) state.loginPopup.opener = null; }
    const result = await request('/api/accounts', { method: 'POST', body: payload });
    if (handleError(result)) { closeBlankLoginPopup(); text(els.accountFormError, apiError(result).message); els.accountFormError.hidden = false; return; }
    els.accountDialog.close(); els.accountForm.reset(); await refreshAccounts();
    state.loginNextAccount = result.account || state.accounts.find((account) => account.agent === payload.agent);
    window.location.hash = '#/accounts';
    if (state.loginNextAccount) { await login(state.loginNextAccount); }
    } finally { state.creatingAccount = false; updateModeHelp(); }
  }
  function openAccountDetail(account) { state.detailAccount = account; $('detail-parallel').value = account.max_parallel ?? 1; $('detail-parallel').disabled = account.agent !== 'antigravity'; text(els.detailTitle, account.label || account.name); text(els.detailLabel, account.label || ''); els.detailLabel.value = account.label || ''; els.detailError.hidden = true; els.detailList.replaceChildren(); [['账号 ID', account.name], ['Agent', titleForAgent(account.agent)], ['模式', account.mode || '未知'], ['占用', account.inflight > 0 ? `${account.inflight} 个任务` : '空闲'], ['配额来源', quotaRows(account)[0]?.source || '未提供官方额度接口'], ['登录态', verificationText(account)], ['检查时间', formatDate(account.verification?.checked_at)], ['下次检查', formatDate(account.checks?.next_check_at)], ['并发上限', account.max_parallel === 0 ? 'unlimited' : account.max_parallel]].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value); item.append(dt, dd); els.detailList.append(item); }); els.detailLogin.disabled = account.supported === false || account.oauth_supported === false || !account.enabled; $('detail-verify').disabled = account.supported === false || account.oauth_supported === false || !account.enabled || Boolean(verificationPending(account)); if (!els.detailDialog.open) els.detailDialog.showModal(); }
  async function saveAccountDetail(event) { if (event.submitter && event.submitter.value === 'cancel') return; event.preventDefault(); if (!state.detailAccount) return; const result = await request(`/api/accounts/${encodeURIComponent(state.detailAccount.name)}`, { method: 'PATCH', body: { label: els.detailLabel.value.trim(), max_parallel: Number($('detail-parallel').value) } }); if (handleError(result)) { text(els.detailError, apiError(result).message); els.detailError.hidden = false; return; } els.detailDialog.close(); await refreshAccounts(); toast('显示名称已更新', 'success'); }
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

  async function refreshAgents(showError = true) {
    const version = ++state.agentsVersion;
    const result = await request('/api/agents');
    if (version !== state.agentsVersion) return false;
    if (result.error) { if (showError) handleError(result); return false; }
    if (!Array.isArray(result.agents)) return false;
    state.agents = result.agents; state.loaded.agents = true;
    renderAll(); applyContextDefaults(); connection(); return true;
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
      if (!handleError(result)) { rememberJob(result.job); toast('正在检查连接，结果会自动显示在账号卡片中。'); }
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
    if (existing) { toast('正在更新，结果会在此处自动显示。'); return; }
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
    const payload = { agent: els.runAgent.value, account: els.runAccount.value || 'auto', model: els.runModel.value.trim() || undefined, prompt: els.runPrompt.value, cwd: els.runCwd.value.trim(), timeout: Number(els.runTimeout.value) };
    button.disabled = true; button.setAttribute('aria-busy', 'true');
    const selectionVersion = ++state.detailVersion;
    state.selectedJob = null; state.retryPayload = payload; state.selectedResultKey = null; state.selectedDetail = null; state.detailLoading = null;
    els.runResultBody.classList.remove('is-error'); els.runDiagnostics.hidden = true; els.runDiagnosticsList.replaceChildren(); els.runCopy.hidden = true; els.runStop.hidden = true; els.runRetry.hidden = true; els.runResultStatus.hidden = true;
    text(els.runResultTitle, '正在发送'); text(els.runResultMeta, '正在提交请求，请勿重复发送。'); text(els.runResultBody, '正在准备请求…');
    try {
      const result = await request('/api/runs', { method: 'POST', body: payload });
      const validJob = result.job && typeof result.job.id === 'string' && result.job.kind === 'run' && ['queued', 'running', 'success', 'error', 'cancelled'].includes(result.job.status);
      if (validJob && !result.error) { state.drafts.set(result.job.id, payload); rememberJob(result.job); }
      if (selectionVersion !== state.detailVersion) return;
      if (result.error || !validJob) {
        const unknown = result.deliveryUnknown || ['network_error', 'invalid_response'].includes(result.error?.code) || !result.error;
        const message = result.error?.message || '服务未返回可确认的任务记录。';
        text(els.runResultTitle, unknown ? '发送状态未确认' : '发送失败');
        text(els.runResultMeta, unknown ? '输入已保留。请先检查本次会话记录或刷新状态；再次发送可能重复执行。' : '输入已保留，请修改后重新发送。');
        els.runResultBody.classList.add('is-error'); text(els.runResultBody, message); els.runRetry.hidden = false;
        text($('live-status'), unknown ? '发送状态未确认，请先核对任务记录，避免重复执行。' : '发送失败，输入已保留。');
        return;
      }
      await viewJob(result.job);
    } finally { button.disabled = false; button.removeAttribute('aria-busy'); }
  }
  const jobResultKey = (job) => JSON.stringify([job.id, job.status, (job.permissions || []).map((item) => item.id)]);
  async function syncSelectedJob() {
    if (!state.selectedJob || state.detailLoading?.id === state.selectedJob) return;
    const job = state.jobs.find((item) => item.id === state.selectedJob);
    if (job) {
      if (state.selectedResultKey !== jobResultKey(job)) await viewJob(job);
      return;
    }
    if (state.selectedDetail && !isActive(state.selectedDetail)) return;
    ++state.detailVersion; state.selectedJob = null; state.selectedResultKey = null;
    text(els.runResultTitle, '任务记录不再可用');
    text(els.runResultMeta, '服务可能已重启或记录已被淘汰；可在历史中检查摘要，不会自动重新执行。');
    text(els.runResultBody, '该任务的在线记录不再可用，无法继续获取回复或确认执行状态。输入仍保留在页面中。');
    els.runStop.hidden = true; els.runCopy.hidden = true; els.runRetry.hidden = true; els.runResultStatus.hidden = true; els.runDiagnostics.hidden = true;
    text($('live-status'), '选中的任务记录不再可用。');
  }
  async function viewJob(job) {
    if (!job || job.kind !== 'run') return;
    const version = ++state.detailVersion;
    const loading = { id: job.id, version };
    if (state.selectedJob !== job.id) { state.selectedDetail = null; state.selectedResultKey = null; }
    state.detailLoading = loading; state.selectedJob = job.id;
    els.runStop.hidden = !isActive(job); els.runCopy.hidden = true; els.runDiagnostics.hidden = true;
    els.runResultStatus.hidden = false; els.runResultStatus.className = `status-chip ${job.status}`; text(els.runResultStatus, statusLabel(job.status));
    let fetched;
    try { fetched = job.result ? { job } : await request(`/api/jobs/${encodeURIComponent(job.id)}`); }
    finally { if (state.detailLoading === loading) state.detailLoading = null; }
    if (state.selectedJob !== job.id || version !== state.detailVersion) return;
    if (fetched.error || !fetched.job || fetched.job.id !== job.id) {
      state.selectedResultKey = null;
      text(els.runResultTitle, '回复暂时不可用'); text(els.runResultBody, `${fetched.error?.message || '任务详情尚不可读。'} 页面会自动重新读取，不会重新执行任务。`);
      els.runResultBody.classList.add('is-error'); return;
    }
    const data = fetched.job;
    state.selectedResultKey = jobResultKey(data); state.selectedDetail = data;
    const result = data.result || {};
    const failed = ['error', 'timeout'].includes(data.status) || ['error', 'timeout'].includes(result.status);
    const cancelled = data.status === 'cancelled';
    const waitingPermission = Boolean(data.permissions?.length);
    text(els.runResultTitle, waitingPermission ? '等待工具授权' : cancelled ? '已停止' : failed ? '执行失败' : data.status === 'success' ? '执行完成' : '正在执行');
    text(els.runResultMeta, `${accountByName(data.account)?.label || data.account || '自动选路'} · ${formatDate(data.created_at)}${data.model ? ` · ${data.model}` : ''}`);
    els.runResultStatus.hidden = false; els.runResultStatus.className = `status-chip ${data.status}`; text(els.runResultStatus, waitingPermission ? '等待授权' : statusLabel(data.status));
    text(els.runResultBody, waitingPermission ? '工具正在等待你的单次授权，请在下方任务卡片查看完整请求并选择允许或拒绝。' : cancelled ? '本次执行已停止，输入已保留，可以修改后重新发送。' : failed ? (data.error?.message || result.error?.message || '请求失败，请查看诊断详情。') : String(result.response || (isActive(data) ? '正在等待回复…' : '本次请求已完成，未返回正文。')));
    els.runResultBody.classList.toggle('is-error', failed);
    els.runCopy.hidden = !result.response || failed;
    els.runRetry.hidden = isActive(data) || !state.drafts.has(job.id);
    els.runStop.hidden = !isActive(data);
    els.runDiagnostics.hidden = !failed;
    text($('live-status'), `选中的请求${statusLabel(data.status)}。`);
    els.runDiagnosticsList.replaceChildren();
    [['任务 ID', data.id], ['状态', statusLabel(data.status)], ['退出码', result.native_exit_code ?? data.error?.code ?? '—'], ['时间', formatDate(data.finished_at || data.created_at)]].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value); item.append(dt, dd); els.runDiagnosticsList.append(item); });
  }
  async function cancelJob(job) {
    const button = els.jobList.querySelector(`[data-job-id="${CSS.escape(job.id)}"] .cancel-job`);
    if (button) { button.disabled = true; text(button, '取消中…'); }
    const result = await request(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: 'POST', body: {} });
    if (!handleError(result)) { rememberJob(result.job); if (state.selectedJob === job.id) await viewJob(result.job); await refreshAccounts(); if (state.route === 'history') await loadHistory(); }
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
  function renderDeployment(data) {
    let panel = $('deployment-details');
    if (!panel) { panel = document.createElement('article'); panel.id = 'deployment-details'; panel.className = 'panel'; els.systemDetails.closest('.system-grid').append(panel); }
    panel.replaceChildren();
    const heading = document.createElement('h3'); text(heading, '部署与维护'); panel.append(heading);
    if (!data) { text(panel, '当前服务未返回部署信息；请升级后重试。'); return; }
    const manager = data.service_manager || {};
    const values = [['运行 / 安装版本', `${data.running_version || '未知'} / ${data.installed_version || '未知'}`], ['运行方式', data.mode], ['数据目录', data.data_home], ['服务', data.unit || '未登记'], ['启用 / 运行 / linger', `${manager.enabled ?? '未知'} / ${manager.active_state ?? '未知'} / ${manager.linger ?? '未知'}`]];
    for (const [label, value] of values) { const p = document.createElement('p'); text(p, `${label}：${value ?? '未知'}`); panel.append(p); }
    const notice = document.createElement('p'); text(notice, '仅监听 loopback。健康不等于原生任务成功；以下命令需在正确主机上显式执行。'); panel.append(notice);
    const labels = {health:'健康检查', foreground:'前台启动（先停止当前进程）', doctor:'诊断', upgrade:'升级', rollback:'回滚', restart:'重启', tunnel:'SSH 隧道（本地电脑执行）', uninstall:'卸载服务（保留账号）'};
    for (const [key, label] of Object.entries(labels)) {
      const command = data.commands?.[key]; if (!command) continue;
      const title = document.createElement('h4'); text(title, label);
      const pre = document.createElement('pre'); pre.style.whiteSpace = 'pre-wrap'; pre.style.overflowWrap = 'anywhere'; text(pre, command);
      const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary-button'; text(button, '复制');
      button.onclick = async () => { try { await navigator.clipboard.writeText(command); text(button, '已复制，未执行'); } catch { text(button, '复制失败，请手动选择命令'); } };
      panel.append(title, pre, button);
    }
  }
  async function loadSystem() { const result = await request('/api/system'); renderDeployment(result.deployment); if (handleError(result)) return; els.systemDetails.replaceChildren(); [['版本', result.version], ['监听', result.listen], ['Web 并行度', result.security && result.security.web_job_parallelism], ['结果保留', result.security && result.security.result_retention ? `${result.security.result_retention} 条` : '—'], ['官方 CLI 认证', result.security && result.security.official_cli_auth ? '已启用' : '未启用'], ['凭证导入', result.security && result.security.credential_import ? '已启用' : '未启用'], ['响应持久化', result.security && result.security.response_persisted ? '已启用' : '未启用']].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value == null ? '未知' : value); item.append(dt, dd); els.systemDetails.append(item); }); }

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
    $('settings-form').addEventListener('submit', saveSettings);
    $('batch-verify').addEventListener('click', () => batchCheck('verify'));
    $('batch-quota').addEventListener('click', () => batchCheck('quota'));
    $('verify-all').addEventListener('click', () => batchCheck('verify', true));
    // Keep the primary account action available even if a browser omits an optional control.
    $('open-add')?.addEventListener('click', () => openAddDialog());
    els.accountsAddInline?.addEventListener('click', () => openAddDialog());
    els.runForm?.addEventListener('submit', runTask);
    $('sidebar-open').setAttribute('aria-controls', 'sidebar'); els.sidebar.inert = window.innerWidth <= 720;
    window.addEventListener('resize', () => { if (window.innerWidth > 720) closeSidebar(); else els.sidebar.inert = !els.sidebar.classList.contains('mobile-open'); });
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape' && els.sidebar.classList.contains('mobile-open')) { event.preventDefault(); closeSidebar(); }
      if (event.key === 'Tab' && els.sidebar.classList.contains('mobile-open')) { const focusable = [...els.sidebar.querySelectorAll('a, button')].filter((node) => node.offsetParent !== null); const first = focusable[0], last = focusable.at(-1); if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); } else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); } }
      if (!event.isComposing && !event.repeat && (event.ctrlKey || event.metaKey) && event.key === 'Enter' && document.activeElement === els.runPrompt) { event.preventDefault(); els.runForm.requestSubmit(); }
    });
    document.querySelectorAll('dialog').forEach((dialog) => { const title = dialog.querySelector('h2'); if (title) { if (!title.id) title.id = `${dialog.id}-title`; dialog.setAttribute('aria-labelledby', title.id); } });
    document.querySelectorAll('[data-check-agents]').forEach((button) => button.addEventListener('click', checkAgents));
    $('detail-verify').addEventListener('click', () => { if (state.detailAccount) verifyAccount(state.detailAccount); });
    $('job-filter').addEventListener('change', (event) => { state.jobFilter = event.target.value; renderJobs(); });
    els.runCopy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(els.runResultBody.textContent); toast('结果已复制', 'success'); } catch (_) { toast('复制失败，请手动复制。', 'error'); } });
    els.runStop.addEventListener('click', () => { const job = state.jobs.find((item) => item.id === state.selectedJob); if (job) cancelJob(job); });
    els.runRetry.addEventListener('click', () => { const payload = state.drafts.get(state.selectedJob) || state.retryPayload; if (!payload) return; els.runAgent.value = payload.agent; state.selectorSignature = ''; renderRunSelectors(); els.runAccount.value = payload.account; els.runModel.value = payload.model || ''; els.runCwd.value = payload.cwd; els.runTimeout.value = payload.timeout; els.runPrompt.value = payload.prompt; els.runCwd.dispatchEvent(new Event('input')); els.runModel.dispatchEvent(new Event('input')); els.runPrompt.dispatchEvent(new Event('input')); els.runPrompt.focus(); });
    els.runPrompt.addEventListener('input', () => { els.runPrompt.style.height = 'auto'; els.runPrompt.style.height = `${Math.min(360, Math.max(112, els.runPrompt.scrollHeight))}px`; });
    els.runModel.addEventListener('input', () => state.editedFields.add('model'));
    els.runCwd.addEventListener('input', () => { state.editedFields.add('cwd'); text(els.runCwdSummary, els.runCwd.value.trim() || '请选择工作目录'); });
    document.addEventListener('visibilitychange', () => { if (document.hidden) { window.clearTimeout(state.pollTimer); state.pollTimer = null; } else { refreshJobs(); if (state.route === 'quota') refreshAccounts(false, true); } });
    window.addEventListener('hashchange', handleRoute); $('sidebar-open').addEventListener('click', openSidebar); $('sidebar-close').addEventListener('click', closeSidebar); els.sidebarScrim.addEventListener('click', closeSidebar); $('sidebar-toggle').addEventListener('click', () => els.shell.classList.toggle('sidebar-collapsed'));
    els.refreshAll.addEventListener('click', refreshAll); $('accounts-refresh').addEventListener('click', () => refreshAccounts(true)); $('refresh-quota-all').addEventListener('click', refreshQuotaAll); $('history-refresh').addEventListener('click', loadHistory); document.querySelector('[data-empty-add]').addEventListener('click', () => openAddDialog());
    els.accountSearch.addEventListener('input', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); }); [els.accountAgentFilter, els.accountEnabledFilter, els.accountBusyFilter].forEach((control) => control.addEventListener('change', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); })); els.accountPageSize.addEventListener('change', (event) => { state.accountPageSize = Number(event.target.value); state.accountPage = 1; state.selected.clear(); renderAccounts(); }); els.accountPrev.addEventListener('click', () => { state.accountPage -= 1; state.selected.clear(); renderAccounts(); }); els.accountNext.addEventListener('click', () => { state.accountPage += 1; state.selected.clear(); renderAccounts(); }); $('accounts-card-view').addEventListener('click', () => { state.accountView = 'cards'; writeLocal('seatmux-account-view', 'cards'); renderAccounts(); }); $('accounts-list-view').addEventListener('click', () => { state.accountView = 'list'; writeLocal('seatmux-account-view', 'list'); renderAccounts(); }); $('clear-account-selection').addEventListener('click', () => { state.selected.clear(); renderAccounts(); }); $('select-visible-accounts').addEventListener('click', () => { const filtered = filteredAccounts(); const start = (state.accountPage - 1) * state.accountPageSize; filtered.slice(start, start + state.accountPageSize).forEach((account) => state.selected.add(account.name)); renderAccounts(); }); $('batch-enable').addEventListener('click', () => batchAccounts(true)); $('batch-disable').addEventListener('click', () => batchAccounts(false)); $('batch-remove').addEventListener('click', () => batchAccounts(null));
    $('quota-search').addEventListener('input', renderQuota); els.runAgent.addEventListener('change', () => { state.editedFields.delete('model'); renderRunSelectors(); els.runModel.value = state.context?.default_models?.[els.runAgent.value] || ''; }); els.quotaGroup.addEventListener('change', (event) => { state.quotaGroup = event.target.value; renderAccounts(); renderQuota(); if (state.route === 'quota') refreshAccounts(false, true); }); els.accountAgent.addEventListener('change', updateModeHelp); els.accountMode.addEventListener('change', updateModeHelp); els.accountForm.addEventListener('submit', createAccount); els.detailForm.addEventListener('submit', saveAccountDetail); els.detailLogin.addEventListener('click', () => { if (state.detailAccount) login(state.detailAccount); });
    els.loginCancel.addEventListener('click', cancelLogin); els.loginRetry.addEventListener('click', () => { if (state.loginAccount) login(state.loginAccount); });
    els.loginTerminal.addEventListener('click', async () => { const account = state.loginAccount; if (account && (!loginActive() || await cancelLogin())) login(account, 'terminal'); });
    els.confirmForm.addEventListener('submit', async (event) => { if (event.submitter && event.submitter.value === 'default' && state.confirmAction) { event.preventDefault(); const action = state.confirmAction; state.confirmAction = null; els.confirmDialog.close(); await action(); } }); els.copyCommand.addEventListener('click', async () => { try { await navigator.clipboard.writeText(els.loginCommand.textContent); toast('命令已复制', 'success'); } catch (_) { toast('复制失败，请手动复制命令', 'error'); } });
    els.historyAgent.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyAccount.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyStatus.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyPrev.addEventListener('click', () => { state.historyPage -= 1; loadHistory(); }); els.historyNext.addEventListener('click', () => { state.historyPage += 1; loadHistory(); }); els.themeToggle.addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark')); els.themeSelect.addEventListener('change', (event) => setTheme(event.target.value)); $('view-density').addEventListener('change', (event) => { document.body.classList.toggle('compact-density', event.target.value === 'compact'); writeLocal('seatmux-density', event.target.value); });
  }

  initPreferences();
  bind();
  handleRoute(); renderAll(); loadInitial();
})();
