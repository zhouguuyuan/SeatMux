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
  function loginLabel(account) { const agent = agentByName(account.agent); return agent && agent.login_mode === 'web_config' ? 'Official configuration' : agent && agent.login_mode === 'browser' ? 'Browser authentication' : 'Official terminal'; }
  function titleForAgent(name) { return ({ antigravity: 'Antigravity · agy', claude: 'Claude Code · cc', codex: 'Codex' })[name] || String(name || 'Local CLI'); }
  function verificationText(account) {
    if (account.supported === false) return 'Unsupported · registration retained';
    if (account.mode === 'current') return 'Legacy default session · record only; create an OAuth account';
    if (account.oauth_supported === false) return 'Authentication environment bypass blocked · create an OAuth account';
    const v = account.verification;
    if (!v || v.status === 'unverified') return 'OAuth verification pending · old results are not evidence';
    const label = ({ authenticated: 'Official OAuth verified', blocked: 'Non-OAuth or configuration conflict · blocked', unauthenticated: 'Official OAuth authorization pending', error: 'OAuth unverified' })[v.status] || 'Unknown status';
    const fresh = v.fresh && Date.now() / 1000 - v.checked_at < v.ttl;
    const error = ({ timeout: 'Check timed out', isolation_permission_denied: 'System denied isolation startup', auth_probe_failed: 'Official check failed', auth_status_unknown: 'Unrecognized status output', profile_missing: 'Connect an account first' })[v.error?.code];
    return `${label}${v.auth_method ? ` · ${v.auth_method}` : ''}${error ? ` · ${error}${v.error?.phase ? ` (${v.error.phase})` : ''}` : ''}${fresh ? '' : ' · Expired'}`;
  }
  function verificationPending(account) { return state.verifySubmitting.has(account.name) || state.jobs.some((job) => job.kind === 'verify' && job.account === account.name && isActive(job)); }
  function jobTitle(job) { return `${({ quota: 'Quota refresh', verify: 'Sign-in status check', agents: 'Local CLI check', run: 'Request' })[job.kind] || 'Task'}${job.agent ? ` · ${titleForAgent(job.agent)}` : ''}`; }
  function installationText(agent) { const i = agent.installation; return !i ? 'Installation not checked' : i.installed ? `Installed · ${i.version || 'Unknown version'}` : `Installation check failed · ${i.error || 'Check the official CLI'}`; }
  function formatDate(value) { if (!value) return '—'; const date = new Date(Number(value) * 1000 || value); return Number.isNaN(date.getTime()) ? '—' : date.toLocaleString('en-US', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }); }
  function formatDuration(value) { if (value == null || value === '') return '—'; const seconds = Number(value); return Number.isFinite(seconds) ? `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} seconds` : String(value); }
  const isActive = (job) => ['running', 'queued'].includes(job.status);
  const statusLabel = (status) => ({ queued: 'Queued', running: 'Running', success: 'Completed', error: 'Failed', cancelled: 'Cancelled' }[status] || 'Unknown');
  function quotaJob(account, group = state.quotaGroup) { return state.jobs.find((job) => job.kind === 'quota' && isActive(job) && job.agent === account.agent && job.group === group && (!job.account || job.account === account.name)); }
  function quotaPending(account) { return quotaJob(account) || state.quotaSubmitting.has(`${account.agent}:${account.name}:${state.quotaGroup}`) || state.quotaSubmitting.has(`${account.agent}:all:${state.quotaGroup}`); }
  function connection(ok = state.jobsConnected) {
    state.jobsConnected = ok;
    const ready = ok && Object.values(state.loaded).every(Boolean);
    $('connection-state').classList.toggle('offline', !ready);
    text($('connection-label'), ready ? 'Connected locally' : ok ? 'Reconnecting · loading missing page data' : 'Disconnected · reconnecting');
  }
  function rememberJob(job) { const { result, ...summary } = job; state.jobsVersion += 1; state.jobs = [summary, ...state.jobs.filter((item) => item.id !== job.id)]; renderJobs(); renderQuota(); renderAccounts(); updatePolling(); }

  function toast(message, type = 'info') {
    const item = document.createElement('div'); item.className = `toast ${type}`; text(item, message); els.toastRegion.replaceChildren(item); text($('live-status'), message);
    window.setTimeout(() => item.remove(), 4600);
  }
  function apiError(data) { return data && data.error ? data.error : { code: 'unknown_error', message: 'Request failed. Try again later' }; }
  function handleError(data, fallback = 'Operation failed') { if (data && data.error) { toast(apiError(data).message || fallback, 'error'); return true; } return false; }

  async function request(path, options = {}) {
    const headers = new Headers(options.headers || {}); headers.set('Accept', 'application/json');
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    const requestOptions = { ...options, headers, signal: controller.signal };
    if (options.body !== undefined) { headers.set('Content-Type', 'application/json'); requestOptions.body = JSON.stringify(options.body); }
    try {
      const response = await fetch(path, requestOptions); let data;
      try { data = await response.json(); } catch (_) { data = { error: { code: 'invalid_response', message: 'The service returned an unreadable response' } }; }
      if (!data || typeof data !== 'object' || Array.isArray(data)) data = { error: { code: 'invalid_response', message: 'The service returned an unreadable response' } };
      if (!response.ok) {
        const failure = data.error ? data : { error: { code: `http_${response.status}`, message: data.message || 'Request unsuccessful' } };
        return { ...failure, deliveryUnknown: response.status >= 500 || data.error?.code === 'invalid_response' };
      }
      return data;
    } catch (error) { return { error: { code: 'network_error', message: error.name === 'AbortError' ? 'Request timed out. Check the task list; do not resubmit an operation that may already have been accepted.' : 'Cannot reach the local service. Check that it is still running.' } }; }
    finally { window.clearTimeout(timer); }
  }

  function setTheme(value) {
    if (value === 'dark' || value === 'light') document.documentElement.dataset.theme = value;
    else delete document.documentElement.dataset.theme;
    if (els.themeSelect) els.themeSelect.value = value;
    writeLocal('seatmux-theme', value);
    const dark = value === 'dark' || (value === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches);
    els.themeToggle.setAttribute('aria-label', dark ? 'Switch to light theme' : 'Switch to dark theme'); text(els.themeToggle, dark ? '☼' : '☾');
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
    text(els.pageTitle, ({ run: 'Workbench', accounts: 'Accounts', quota: 'Quota', history: 'History', system: 'System' })[state.route]);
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
    if (entry.error === 'account_busy') return { className: 'busy', text: Number.isFinite(Number(entry.remaining)) && entry.remaining != null ? `Busy · previously${Math.round(Number(entry.remaining) * 100)}%` : 'Busy' };
    if (entry.error === 'quota_group_unavailable') return { className: 'unknown', text: 'Provider did not report quota for this group' };
    if (['auth_required', 'profile_missing'].includes(entry.error)) return { className: 'error', text: 'Sign-in required' };
    const checkError = ({ timeout: 'Query timed out', quota_access_denied: 'Provider denied quota access', quota_rate_limited: 'Provider quota query rate-limited', unsafe_credentials: 'Unsafe credential path or permissions' })[entry.error];
    if (entry.error && !['not_measured', 'quota_incomplete'].includes(entry.error)) return { className: 'error', text: `${checkError || 'Query failed'}${entry.remaining != null ? ` · previously${Math.round(Number(entry.remaining) * 100)}%` : ''}` };
    if (entry.remaining === null || entry.remaining === undefined || !Number.isFinite(Number(entry.remaining))) return { className: 'unknown', text: 'Unknown' };
    const percent = Math.max(0, Math.min(100, Math.round(Number(entry.remaining) * 100)));
    if (!entry.fresh || (entry.resets_at && Number(entry.resets_at) <= Date.now() / 1000)) return { className: 'expired', text: `${percent}% · Expired` };
    if (!entry.available && entry.error !== 'quota_incomplete') return { className: 'unknown', text: 'Unknown' };
    return { className: '', text: percent === 0 ? '0% · Exhausted' : `${percent}%` };
  }
  function quotaUpdated(account) { if (!agentByName(account.agent)?.quota_supported) return 'Guessed quota is never used for automatic routing'; const group = (account.quotas || []).find((entry) => entry.group === state.quotaGroup); return group && group.observed_at ? `${group.source || 'Unknown source'} · ${formatDate(group.observed_at)}${group.error === 'quota_incomplete' ? ' · Incomplete windows; excluded from automatic routing' : ''}` : 'Not probed; unknown quota is never treated as full'; }
  function buildQuotaList(account) {
    const list = document.createElement('div'); list.className = 'quota-list';
    if (!agentByName(account.agent)?.quota_supported) { const note = document.createElement('p'); note.className = 'quota-unavailable'; text(note, 'No official quota query; explicitly choose an account for tasks'); list.append(note); return list; }
    quotaRows(account).forEach((entry) => { const row = document.createElement('div'); row.className = 'quota-row'; const copy = document.createElement('div'); copy.className = 'quota-copy'; const name = document.createElement('span'); name.className = 'quota-name'; text(name, ({ '5h': 'Five-hour window', weekly: 'Weekly window', unknown: 'Quota' })[entry.name] || entry.name); const status = document.createElement('span'); status.className = 'quota-status'; const result = quotaState(entry, account); if (result.className) status.classList.add(result.className); status.title = result.text; copy.append(name, status); const value = document.createElement('span'); value.className = `quota-value${result.className ? ' muted' : ''}`; text(value, result.text); row.append(copy, value); if (!result.className) { const meter = document.createElement('meter'); meter.className = 'quota-meter'; meter.min = 0; meter.max = 100; meter.value = Math.max(0, Math.min(100, Number(entry.remaining) * 100)); meter.setAttribute('aria-label', `${entry.name === '5h' ? 'Five-hour' : 'Weekly'} remaining quota`); meter.title = result.text; row.append(meter); } if (entry.resets_at) { const reset = document.createElement('small'); reset.className = 'quota-reset'; text(reset, `Resets: ${formatDate(entry.resets_at)}`); row.append(reset); } list.append(row); });
    return list;
  }

  function renderOverview() {
    const total = state.accounts.length; const enabled = state.accounts.filter((account) => account.enabled).length; const busy = state.accounts.filter((account) => Number(account.inflight) > 0).length; const running = state.jobs.filter(isActive).length;
    els.overviewStats.replaceChildren(); [['Registered accounts', total, total ? `${enabled} enabled` : 'Add an account to begin'], ['Currently occupied', busy, busy ? 'Accounts are executing tasks' : 'No busy accounts'], ['Active tasks', running, running ? 'Current Web session' : 'No active tasks'], ['Adapters', state.agents.length, 'Does not prove installation or real-system acceptance']].forEach(([label, value, note]) => { const tile = document.createElement('article'); tile.className = 'stat-tile'; const name = document.createElement('p'); name.className = 'stat-label'; text(name, label); const number = document.createElement('p'); number.className = 'stat-value'; text(number, value); const detail = document.createElement('p'); detail.className = 'stat-note'; text(detail, note); tile.append(name, number, detail); els.overviewStats.append(tile); });
    els.overviewAccounts.replaceChildren(); if (!total) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, 'No accounts registered. Open Account management to add one.'); els.overviewAccounts.append(empty); } else state.accounts.slice(0, 5).forEach((account) => { const row = document.createElement('div'); row.className = 'overview-line'; const primary = document.createElement('div'); primary.className = 'line-primary'; const name = document.createElement('strong'); text(name, account.label || account.name); const meta = document.createElement('small'); text(meta, `${titleForAgent(account.agent)} · ${account.enabled ? 'Enabled' : 'Disabled'}`); primary.append(name, meta); const value = document.createElement('span'); value.className = `line-value${account.inflight > 0 ? ' busy' : ''}`; text(value, account.inflight > 0 ? `${account.inflight} tasks` : 'Idle'); row.append(primary, value); els.overviewAccounts.append(row); });
    els.overviewRuns.replaceChildren(); if (!state.jobs.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, 'No tasks in this service session yet.'); els.overviewRuns.append(empty); } else state.jobs.slice(0, 5).forEach((job) => { const row = document.createElement('div'); row.className = 'overview-line'; const primary = document.createElement('div'); primary.className = 'line-primary'; const name = document.createElement('strong'); text(name, jobTitle(job)); const meta = document.createElement('small'); text(meta, formatDate(job.created_at)); primary.append(name, meta); const value = document.createElement('span'); value.className = `line-value${job.status === 'success' ? ' good' : job.status === 'running' ? ' busy' : ''}`; text(value, statusLabel(job.status)); row.classList.add('overview-job'); row.tabIndex = 0; row.setAttribute('role', 'button'); const inspect = () => { window.location.hash = '#/run'; viewJob(job, false); }; row.addEventListener('click', inspect); row.addEventListener('keydown', (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); inspect(); } }); row.append(primary, value); els.overviewRuns.append(row); });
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
    text(els.accountPage, `${state.accountPage} / ${pageCount}`); text(els.accountPageSummary, filtered.length ? `${start + 1}–${Math.min(start + state.accountPageSize, filtered.length)} / ${filtered.length}` : '0 results'); els.accountPrev.disabled = state.accountPage <= 1; els.accountNext.disabled = state.accountPage >= pageCount; text(els.accountSelectedCount, state.selected.size); els.accountBatch.hidden = state.selected.size === 0;
  }
  function buildAccountCard(account) {
    const node = document.createElement('article'); node.className = 'account-card'; node.dataset.account = account.name; const select = document.createElement('div'); select.className = 'account-select'; const check = document.createElement('input'); check.className = 'account-check'; check.type = 'checkbox'; check.checked = state.selected.has(account.name); check.setAttribute('aria-label', `Select ${account.label || account.name}`); check.addEventListener('change', () => { if (check.checked) state.selected.add(account.name); else state.selected.delete(account.name); renderAccounts(); }); select.append(check);
    const head = document.createElement('div'); head.className = 'card-head'; const identity = document.createElement('div'); identity.className = 'account-identity'; const avatar = document.createElement('span'); avatar.className = 'account-avatar'; text(avatar, initials(account.label || account.name)); const copy = document.createElement('div'); const title = document.createElement('h3'); title.className = 'account-title'; text(title, account.label || account.name); const id = document.createElement('p'); id.className = 'account-id'; text(id, account.name); copy.append(title, id); identity.append(avatar, copy); const badge = document.createElement('span'); badge.className = `enabled-badge${account.enabled ? '' : ' off'}`; text(badge, account.enabled ? 'Enabled' : 'Disabled'); head.append(identity, badge);
    const meta = document.createElement('div'); meta.className = 'account-meta'; [['mode-label', account.mode === 'managed' ? 'managed · isolated' : 'current · current session'], ['isolation-label', account.profile_isolation || 'Isolation unknown'], ['identity-label', verificationText(account)]].forEach(([className, value]) => { const chip = document.createElement('span'); chip.className = className; text(chip, value); meta.append(chip); });
    const updated = document.createElement('p'); updated.className = 'quota-updated field-help'; text(updated, quotaUpdated(account)); const inflight = document.createElement('span'); inflight.className = `inflight-label${account.inflight > 0 ? ' busy' : ''}`; text(inflight, account.inflight > 0 ? `Busy · ${account.inflight} tasks` : 'Idle'); const actions = document.createElement('div'); actions.className = 'card-actions'; const buttons = [['login-action', loginLabel(account), () => login(account)], ['verify-action', verificationPending(account) ? 'Checking…' : 'Verify sign-in', () => verifyAccount(account)], ['refresh-action', 'Refresh quota', () => refreshQuota(account)], ['rename-action', 'Rename', () => openAccountDetail(account)], ['remove-action', 'Remove', () => removeAccount(account)]]; buttons.forEach(([className, label, action]) => { const button = document.createElement('button'); button.className = `text-button ${className}`; button.type = 'button'; text(button, label); button.addEventListener('click', action); if (['login-action', 'verify-action'].includes(className)) button.disabled = account.supported === false || account.oauth_supported === false || !account.enabled || (className === 'verify-action' && Boolean(verificationPending(account))); if (className === 'refresh-action') { button.disabled = account.oauth_supported === false || !agentByName(account.agent)?.quota_supported || Boolean(quotaPending(account)); if (quotaPending(account)) text(button, 'Refreshing…'); button.title = !agentByName(account.agent)?.quota_supported ? 'This agent has no implemented official quota query' : 'Queries run across accounts in parallel; this account retains its exclusive lease'; } actions.append(button); }); const more = document.createElement('button'); more.className = 'icon-button-small more-action'; more.type = 'button'; more.setAttribute('aria-label', account.enabled ? 'Disable account' : 'Enable account'); more.classList.add('text-button'); text(more, account.enabled ? 'Disable' : 'Enable'); more.addEventListener('click', () => toggleAccount(account)); actions.append(more); const foot = document.createElement('div'); foot.className = 'card-foot'; foot.append(inflight, actions);
    const verification = document.createElement('p'); verification.className = 'field-help verification-note'; text(verification, `${verificationText(account)}${account.verification?.checked_at ? ` · ${formatDate(account.verification.checked_at)}` : ''}${account.verification?.error ? ` · ${account.verification.error.message}` : ''}`); node.append(select, head, meta, verification, buildQuotaList(account), updated, foot); return node;
  }
  function toggleAccount(account) { showConfirm(account.enabled ? 'Disable account' : 'Enable account', account.enabled ? `Disable “${account.label || account.name}”? Credentials are preserved.` : `Re-enable “${account.label || account.name}”?`, async () => { const result = await request(`/api/accounts/${encodeURIComponent(account.name)}`, { method: 'PATCH', body: { enabled: !account.enabled } }); if (!handleError(result)) { await refreshAccounts(); toast(account.enabled ? 'Account disabled' : 'Account enabled', 'success'); } }); }

  function renderRunSelectors() {
    const signature = JSON.stringify([state.agents.map((a) => [a.name, a.profile_isolation]), state.accounts.map((a) => [a.name, a.label, a.agent, a.enabled]), els.runAgent.value]);
    if (state.selectorSignature === signature) return;
    state.selectorSignature = signature;
    const currentAgent = els.runAgent.value || (state.accounts.find((account) => account.enabled) || {}).agent || (agentByName('antigravity') || state.agents[0] || {}).name; const currentAccount = els.runAccount.value;
    els.runAgent.replaceChildren(); state.agents.forEach((agent) => { const option = document.createElement('option'); option.value = agent.name; text(option, titleForAgent(agent.name)); option.disabled = agent.profile_isolation === 'unavailable'; els.runAgent.append(option); }); if ([...els.runAgent.options].some((option) => option.value === currentAgent)) els.runAgent.value = currentAgent;
    const agent = els.runAgent.value; els.runAccount.replaceChildren(); const auto = document.createElement('option'); auto.value = 'auto'; text(auto, 'Select account automatically'); els.runAccount.append(auto); state.accounts.filter((account) => account.agent === agent).forEach((account) => { const option = document.createElement('option'); option.value = account.name; text(option, `${account.label || account.name}${account.enabled ? '' : ' · Disabled'}`); option.disabled = !account.enabled || account.oauth_supported === false; els.runAccount.append(option); }); if ([...els.runAccount.options].some((option) => option.value === currentAccount && !option.disabled)) els.runAccount.value = currentAccount; else if (currentAccount === 'auto') els.runAccount.value = 'auto';
  }
  // Counts only include retained run records. Login, verification and quota jobs
  // never contribute to a request outcome or to the active-run filter.
  function runGroup(job) {
    if (isActive(job)) return 'active';
    return ['success', 'error', 'cancelled'].includes(job.status) ? job.status : 'other';
  }

  // Keep a fixed 2 × 8 bank. Empty pads are inert and have no status.
  function renderPads(runs) {
    const bank = $('run-pads');
    const recent = runs.slice().sort((a, b) => b.created_at - a.created_at).slice(0, 16);
    const symbols = { success: '✓', active: '▶', error: '!', cancelled: '■', other: '·' };
    const pads = document.createDocumentFragment();
    const focused = document.activeElement?.dataset.runId;
    for (let i = 0; i < 16; i++) {
      const job = recent[i];
      const pad = document.createElement(job ? 'button' : 'span');
      const number = String(i + 1).padStart(2, '0');
      text(pad, number);
      if (job) {
        const group = runGroup(job);
        pad.type = 'button';
        pad.dataset.runId = job.id;
        pad.dataset.tone = group;
        pad.dataset.symbol = symbols[group];
        pad.title = [number, job.agent, job.account, statusLabel(job.status), formatDate(job.created_at)].filter(Boolean).join(' · ');
        pad.setAttribute('aria-label', 'Open run ' + pad.title);
        pad.setAttribute('aria-controls', 'run-result-panel');
        pad.addEventListener('click', () => {
          viewJob(job);
          els.runResultPanel.scrollIntoView({ block: 'nearest' });
        });
      } else {
        pad.setAttribute('aria-hidden', 'true');
      }
      pads.append(pad);
    }
    bank.replaceChildren(pads);
    if (focused) Array.from(bank.children).find(pad => pad.dataset.runId === focused)?.focus({ preventScroll: true });
  }

  function renderDistribution(runs) {
    renderPads(runs);
    const chart = $('session-chart');
    chart.hidden = !runs.length;
    const counts = { success: 0, active: 0, error: 0, cancelled: 0, other: 0 };
    for (const job of runs) counts[runGroup(job)]++;
    for (const segment of chart.querySelectorAll('.run-distribution i')) {
      const count = counts[segment.dataset.state];
      segment.hidden = !count;
      segment.style.flexGrow = count;
    }
    for (const item of chart.querySelectorAll('.run-legend [data-state]')) {
      const group = item.dataset.state;
      text(item.querySelector('b'), counts[group]);
      if (group === 'other') item.hidden = !counts.other;
      else item.setAttribute('aria-pressed', String(state.jobFilter === group));
    }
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
    renderDistribution(visibleJobs);
    els.jobList.replaceChildren();
    const jobs = visibleJobs.filter((job) => state.jobFilter === 'all' || runGroup(job) === state.jobFilter);
    if (!jobs.length) {
      const empty = document.createElement('div'); empty.className = 'task-empty';
      const title = document.createElement('h3'); text(title, visibleJobs.length ? 'No matching records' : 'Ready to begin?');
      const note = document.createElement('p'); text(note, visibleJobs.length ? 'Change filters to view other records.' : 'Enter a prompt and send it. Replies appear in the result area.');
      empty.append(title, note); els.jobList.append(empty);
    }
    jobs.forEach((job) => {
      const node = document.importNode($('job-template').content, true);
      const card = node.querySelector('.job-card'); card.dataset.jobId = job.id; card.classList.add(job.status);
      text(node.querySelector('.job-kind'), job.kind === 'quota' ? '◔' : '↗');
      text(node.querySelector('.job-title'), jobTitle(job));
      const detail = node.querySelector('.job-detail'); text(detail, `${accountByName(job.account)?.label || job.account || 'Automatic routing'}${job.model ? ` · ${job.model}` : ''}`);
      const result = node.querySelector('.job-result'); result.classList.add(job.status); text(result, job.permissions?.length ? 'Awaiting permission' : statusLabel(job.status));
      const cancel = node.querySelector('.cancel-job'); cancel.hidden = !isActive(job); cancel.addEventListener('click', () => cancelJob(job));
      const open = document.createElement('button'); open.className = 'secondary-button open-reply'; open.type = 'button'; text(open, 'Open reply'); open.addEventListener('click', () => { viewJob(job); els.runResultPanel.scrollIntoView({ block: 'nearest' }); }); card.append(open);
      if (job.progress?.total) {
        const note = document.createElement('p'); note.className = 'job-progress-note'; text(note, `${job.progress.completed}/${job.progress.total} processed · ${job.progress.failed} unsuccessful`); card.append(note);
        const items = document.createElement('div'); items.className = 'quota-batch-items';
        (job.progress.items || []).forEach((item) => { const chip = document.createElement('span'); chip.className = `quota-item-chip ${item.status}`; text(chip, `${item.account} · ${{queued:'Queued',running:'Querying',success:'Completed',error:'Failed',skipped:'Skipped'}[item.status] || item.status}`); items.append(chip); }); card.append(items);
      }
      if (job.error) { const note = document.createElement('p'); note.className = 'job-error'; text(note, job.error.message); card.append(note); }
      (job.permissions || []).forEach((permission) => {
        const section = document.createElement('section'); section.className = 'job-permission';
        const title = document.createElement('strong'); text(title, 'Awaiting your one-time permission');
        const detail = document.createElement('pre'); text(detail, permission.detail);
        section.append(title, detail);
        permission.options.forEach((option) => {
          const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary-button';
          text(button, option.kind === 'allow_once' ? 'Allow once' : 'Deny');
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
    els.providerGrid.replaceChildren(); text(els.agentCount, `${state.agents.length} official CLIs · verify sign-in and tasks separately`); const ordered = state.agents.slice().sort((a, b) => (a.name === 'antigravity' ? -1 : b.name === 'antigravity' ? 1 : Number(b.managed_supported) - Number(a.managed_supported))); let previousGroup = ''; ordered.forEach((agent) => { const group = agent.managed_supported ? 'Isolated accounts · isolated workspaces' : 'Current official session · explicit binding'; if (group !== previousGroup) { previousGroup = group; const heading = document.createElement('h3'); heading.className = 'provider-group'; text(heading, group); els.providerGrid.append(heading); } const card = document.createElement('article'); card.className = 'provider-card'; card.dataset.agent = agent.name; const top = document.createElement('div'); top.className = 'provider-top'; const icon = document.createElement('span'); icon.className = 'provider-icon'; text(icon, initials(agent.name)); const plus = document.createElement('button'); plus.className = 'provider-add'; plus.type = 'button'; plus.setAttribute('aria-label', `Add an account for ${titleForAgent(agent.name)}`); text(plus, '+'); plus.addEventListener('click', () => openAddDialog(agent.name)); const badge = document.createElement('span'); badge.className = `provider-badge${agent.installation?.installed ? ' ready' : ''}`; text(badge, installationText(agent)); top.append(icon, plus); const title = document.createElement('h3'); text(title, titleForAgent(agent.name)); const desc = document.createElement('p'); text(desc, [agent.managed_supported ? 'Supports isolated account registration; installation and authentication are separate steps.' : 'Supports only an explicitly selected current default session, not an isolated account.', agent.login_hint].filter(Boolean).join(' ')); const foot = document.createElement('div'); foot.className = 'provider-foot'; const count = state.accounts.filter((account) => account.agent === agent.name).length; const small = document.createElement('small'); text(small, `${count} registered accounts`); foot.append(small, badge); const checks = document.createElement('p'); checks.className = 'provider-checks'; text(checks, state.accounts.filter((account) => account.agent === agent.name).map((account) => `${account.label || account.name}: ${verificationText(account)}`).join('; ') || 'No registered accounts; installation does not prove sign-in.'); card.append(top, title, desc, checks, foot); els.providerGrid.append(card); }); if (!ordered.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, 'No agents available in the registry.'); els.providerGrid.append(empty); }
    const next = loginActive() ? state.loginAccount : state.loginNextAccount;
    if (next) {
      const agent = agentByName(next.agent); els.loginNext.hidden = false;
      text(els.loginNextText, loginActive() ? `“${next.label || next.name}” is awaiting official authentication. Other pages and tasks remain available.` : `“${next.label || next.name}” has been created. Next: ${loginLabel(next)}. ${agent?.login_hint || ''}`);
      text(els.loginNextAction, loginActive() ? 'Continue current authentication' : loginLabel(next));
    } else els.loginNext.hidden = true;
  }
  function renderCapabilities() {
    els.capabilityGrid.replaceChildren(); state.agents.forEach((agent) => { const card = document.createElement('article'); card.className = 'capability-card'; const title = document.createElement('h3'); text(title, titleForAgent(agent.name)); const desc = document.createElement('p'); text(desc, agent.note || 'Official CLI capabilities and limits.'); const list = document.createElement('dl'); list.className = 'capability-list'; [['Execution method', agent.backend === 'native' ? 'Native CLI' : 'Official ACP', 'no'], ['Latest task success', agent.last_success ? `${formatDate(agent.last_success.finished)} · ${agent.last_success.model || 'Default model'}` : 'No successful run recorded', agent.last_success ? 'yes' : 'no'], ['Sign-in status', state.accounts.filter((account) => account.agent === agent.name).map(verificationText).join('; ') || 'No registered accounts', 'no'], ['Entry point adapter', 'Yes', 'yes'], ['Managed isolation', agent.managed_supported ? 'Yes' : 'Unsupported', agent.managed_supported ? 'yes' : 'no'], ['Official quota', agent.quota_supported ? 'Adapted' : 'Not adapted', agent.quota_supported ? 'yes' : 'no'], ['Installation check', installationText(agent), agent.installation?.installed ? 'yes' : 'no']].forEach(([label, value, className]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); dd.className = className; text(dd, value); item.append(dt, dd); list.append(item); }); card.append(title, desc, list); if (agent.install_url && agent.install_url.startsWith('https://')) { const link = document.createElement('a'); link.className = 'quiet-link'; link.href = agent.install_url; link.target = '_blank'; link.rel = 'noopener noreferrer'; text(link, 'Official documentation ↗'); card.append(link); } els.capabilityGrid.append(card); });
  }
  function renderQuota() {
    els.quotaGrid.replaceChildren();
    const query = $('quota-search').value.trim().toLowerCase();
    const accounts = state.accounts.filter((account) => agentByName(account.agent)?.quota_supported && (!query || `${account.name} ${account.label || ''} ${account.agent}`.toLowerCase().includes(query)));
    if (!accounts.length) { const empty = document.createElement('p'); empty.className = 'empty-inline'; text(empty, 'No matching official-quota accounts. Add an account with quota query support to begin.'); els.quotaGrid.append(empty); }
    accounts.forEach((account) => {
      const panel = document.createElement('article'); panel.className = 'quota-panel'; panel.dataset.account = account.name;
      const head = document.createElement('div'); head.className = 'quota-panel-head';
      const copy = document.createElement('div'); const title = document.createElement('h3'); text(title, account.label || account.name);
      const meta = document.createElement('p'); text(meta, `${titleForAgent(account.agent)} · ${account.enabled ? 'Enabled' : 'Disabled'}`); copy.append(title, meta);
      const button = document.createElement('button'); button.className = 'quota-refresh refresh-action'; button.type = 'button';
      text(button, quotaPending(account) ? 'Refreshing…' : 'Refresh'); button.disabled = Boolean(quotaPending(account)); button.addEventListener('click', () => refreshQuota(account));
      head.append(copy, button); const updated = document.createElement('p'); updated.className = 'quota-updated field-help'; text(updated, quotaUpdated(account));
      panel.append(head, buildQuotaList(account), updated);
      const progress = state.jobs.find((job) => job.kind === 'quota' && job.group === state.quotaGroup && job.agent === account.agent && job.progress?.items?.some((item) => item.account === account.name))?.progress.items.find((item) => item.account === account.name);
      if (progress) { panel.dataset.refreshStatus = progress.status; const line = document.createElement('p'); line.className = 'quota-item-status field-help'; text(line, ({queued:'Awaiting query', running:'Querying', success:'Updated', error:'Query failed; choose Refresh to retry', skipped:'Account busy; not updated yet'})[progress.status]); panel.append(line); if (quotaPending(account) && ['success', 'error', 'skipped'].includes(progress.status)) text(button, ({success:'Updated', error:'Query failed', skipped:'Not updated yet'})[progress.status]); }
      els.quotaGrid.append(panel);
    });
    const jobs = state.jobs.filter((job) => job.kind === 'quota' && job.group === state.quotaGroup && isActive(job)).slice(0, 4);
    els.quotaBusyNote.hidden = !jobs.length; els.quotaBusyNote.replaceChildren();
    jobs.forEach((job) => {
      const row = document.createElement('div'); row.className = 'quota-activity-row';
      const label = document.createElement('span'); const p = job.progress;
      text(label, `${job.account ? accountByName(job.account)?.label || job.account : titleForAgent(job.agent) + ' · batch'}: ${statusLabel(job.status)}${p?.total ? ` · ${p.completed}/${p.total} processed, ${p.failed} unsuccessful` : ''}`);
      const action = document.createElement('button'); action.type = 'button'; action.className = 'text-button'; text(action, 'Stop refresh');
      action.addEventListener('click', () => cancelJob(job)); row.append(label, action); els.quotaBusyNote.append(row);
    });
    els.refreshQuotaAll.disabled = [...state.quotaSubmitting].some((key) => key.endsWith(`:all:${state.quotaGroup}`)) || jobs.some((job) => !job.account && isActive(job));
    text(els.refreshQuotaAll, els.refreshQuotaAll.disabled ? 'Refreshing batch…' : 'Refresh all in parallel');
  }

  function renderAll() { renderAgentsNav(); renderAccounts(); renderRunSelectors(); renderJobs(); renderCapabilities(); renderQuota(); }

  function applyContextDefaults() {
    if (!state.editedFields.has('cwd') && !els.runCwd.value && state.context?.cwd) els.runCwd.value = state.context.cwd;
    if (!els.runCwd.value) $('run-advanced').open = true;
    text(els.runCwdSummary, els.runCwd.value || 'Choose a working directory');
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
    // Static assets may update before the resident backend; hide and omit new fields when the old API does not declare them.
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
      if (!handleError(result)) { text($('settings-status'), 'Settings saved and active; in-flight requests are not interrupted.'); await refreshJobs(); }
    } finally { button.disabled = false; }
  }
  async function batchCheck(kind, all = false) {
    const accounts = state.accounts.filter((account) => (all || state.selected.has(account.name)) && account.enabled && account.supported !== false && account.oauth_supported !== false && (kind !== 'quota' || agentByName(account.agent)?.quota_supported));
    if (!accounts.length) { toast('No eligible accounts.'); return; }
    const results = await Promise.allSettled(accounts.map(async (account) => {
      const result = await request(kind === 'verify' ? `/api/accounts/${encodeURIComponent(account.name)}/verify` : '/api/quota/refresh', { method: 'POST', body: kind === 'verify' ? {} : { agent: account.agent, account: account.name, group: state.quotaGroup } });
      if (result.job) rememberJob(result.job);
      return { account, error: result.error ? apiError(result).message : null };
    }));
    const panel = $('batch-results'); panel.hidden = false; panel.replaceChildren();
    results.forEach((result, index) => { const row = document.createElement('p'); const value = result.status === 'fulfilled' ? result.value : { account: accounts[index], error: 'Submission unconfirmed. Check the task list; do not send again.' }; text(row, `${value.account.label || value.account.name}: ${value.error || 'Submitted; results update individually'}`); panel.append(row); });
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
      connection(); if (showToast) toast('Account list refreshed', 'success'); return true;
    }
    state.accounts = result.accounts; state.loaded.accounts = true;
    state.selected.forEach((name) => { if (!accountByName(name)) state.selected.delete(name); });
    renderAll(); applyContextDefaults(); connection(); if (showToast) toast('Account list refreshed', 'success'); return true;
  }
  async function refreshAll() {
    els.refreshAll.disabled = true;
    try {
      const [agentsOk, accountsOk] = await Promise.all([refreshAgents(), refreshAccounts(false), refreshJobs()]);
      renderAll(); if (agentsOk && accountsOk) toast('Agent and account information refreshed', 'success');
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
        text($('live-status'), 'Runtime status updated.');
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
    text(els.commandMessage, result.message || 'Complete sign-in/configuration in the official interface; this does not establish authentication success.');
    text(els.commandHint, result.login_hint || ''); els.commandHint.hidden = !result.login_hint;
    const doc = typeof result.login_url === 'string' && result.login_url.startsWith('https://') ? result.login_url : '';
    els.commandDoc.hidden = !doc;
    if (doc) els.commandDoc.href = doc; else els.commandDoc.removeAttribute('href');
    text(els.loginCommand, result.command || 'No command needed. The authorization window opens when the official URL is ready.');
    if (!els.commandDialog.open) els.commandDialog.showModal();
  }
  function showLoginSession(session) {
    const wasActive = loginActive();
    state.loginSession = session;
    if (!wasActive && loginActive()) setLoginStep('authorize');
    const verified = session.status === 'completed' && session.auth_verified === true;
    if (verified) setLoginStep('done'); else if (session.status === 'verifying') setLoginStep('verify'); else if (session.status === 'failed' || session.status === 'cancelled' || session.status === 'timed_out') setLoginStep('error');
    const messages = { starting: 'Preparing the official authorization page…', auth_url_available: 'Choose an account and authorize in the new window. The connection is checked afterward.', verifying: 'Authorization received; checking the account connection…', cancelled: 'Connection cancelled. You can connect again.', timed_out: 'Authorization timed out. Connect again.' };
    text(els.loginStatus, verified ? 'Connected. The official client saved authorization information; you can begin.' : session.status === 'completed' ? `Connection check failed: ${session.verification?.error?.message || 'Reauthorize, then try again.'}` : messages[session.status] || session.message || 'Connection failed. Try again.');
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
      if (!state.loginOpenedUrl) text(els.loginStatus, 'Authorization page ready. Choose Open official authorization page; the browser may have blocked the popup. Identity remains unverified.');
    } else els.authLink.removeAttribute('href');
    const terminalKey = `${session.id}:${session.status}:${session.auth_verified}`;
    if (!loginActive() && state.loginTerminalKey !== terminalKey) {
      state.loginTerminalKey = terminalKey;
      if (verified && state.loginPopup && !state.loginPopup.closed) state.loginPopup.close();
      closeBlankLoginPopup();
      refreshAccounts(false).then(async () => {
        await refreshAgents();
        if (verified) {
          toast('Account connected', 'success');
          const account = accountByName(session.account);
          if (account && agentByName(account.agent)?.quota_supported) submitQuota(account.agent, account.name, state.quotaGroup);
        }
      });
    }
  }
  async function pollLogin(key) {
    const result = await request(`/api/logins/${encodeURIComponent(key)}`);
    if (!state.loginSession || state.loginSession.id !== key) return;
    if (handleError(result)) { text(els.loginStatus, 'Cannot read authentication status. Check the service; cancel or retry if needed.'); return; }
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
    if (account.supported === false) { toast('This agent is no longer supported. Registration and history are preserved.', 'error'); return; }
    if (state.loginPending) return;
    if (loginActive()) { toast('Complete or cancel the current authentication first.'); if (!els.commandDialog.open) els.commandDialog.showModal(); return; }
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
      else result = { error: { code: 'login_delivery_unknown', message: 'Authentication outcome is unconfirmed. After reconnecting, choose Browser authentication to continue the existing session without starting another.' } };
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
  function updateModeHelp() { const agent = agentByName(els.accountAgent.value); els.accountMode.value = 'managed'; $('create-account').disabled = !agent?.managed_supported; text(els.modeHelp, agent?.managed_supported ? 'The official client saves authorization information in the isolated directory for this account.' : 'Isolated accounts are unavailable. Check the runtime environment on the System page first.'); }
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
  function openAccountDetail(account) { state.detailAccount = account; $('detail-parallel').value = account.max_parallel ?? 1; $('detail-parallel').disabled = account.agent !== 'antigravity'; text(els.detailTitle, account.label || account.name); text(els.detailLabel, account.label || ''); els.detailLabel.value = account.label || ''; els.detailError.hidden = true; els.detailList.replaceChildren(); [['Account ID', account.name], ['Agent', titleForAgent(account.agent)], ['Mode', account.mode || 'Unknown'], ['Occupancy', account.inflight > 0 ? `${account.inflight} tasks` : 'Idle'], ['Quota source', quotaRows(account)[0]?.source || 'No official quota interface'], ['Sign-in status', verificationText(account)], ['Checked at', formatDate(account.verification?.checked_at)], ['Next check', formatDate(account.checks?.next_check_at)], ['Concurrency limit', account.max_parallel === 0 ? 'unlimited' : account.max_parallel]].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value); item.append(dt, dd); els.detailList.append(item); }); els.detailLogin.disabled = account.supported === false || account.oauth_supported === false || !account.enabled; $('detail-verify').disabled = account.supported === false || account.oauth_supported === false || !account.enabled || Boolean(verificationPending(account)); if (!els.detailDialog.open) els.detailDialog.showModal(); }
  async function saveAccountDetail(event) { if (event.submitter && event.submitter.value === 'cancel') return; event.preventDefault(); if (!state.detailAccount) return; const result = await request(`/api/accounts/${encodeURIComponent(state.detailAccount.name)}`, { method: 'PATCH', body: { label: els.detailLabel.value.trim(), max_parallel: Number($('detail-parallel').value) } }); if (handleError(result)) { text(els.detailError, apiError(result).message); els.detailError.hidden = false; return; } els.detailDialog.close(); await refreshAccounts(); toast('Display label updated', 'success'); }
  function showConfirm(title, message, action, label = 'Confirm') { state.confirmAction = action; text(els.confirmTitle, title); text(els.confirmMessage, message); text(els.confirmAction, label); els.confirmDialog.showModal(); }
  function removeAccount(account) { showConfirm('Remove account', `Remove “${account.label || account.name}”? Only the SeatMux registration is removed; sign-in and credentials are preserved. The server rejects removal of busy accounts.`, async () => { const result = await request(`/api/accounts/${encodeURIComponent(account.name)}`, { method: 'DELETE', body: { confirmed: true } }); if (!handleError(result)) { state.selected.delete(account.name); await refreshAccounts(); toast('Account removed; credentials preserved', 'success'); } }, 'Remove'); }
  function batchAccounts(enabled) {
    const names = [...state.selected];
    if (!names.length) return;
    showConfirm(enabled === null ? 'Remove selected accounts' : `${enabled ? 'Enable' : 'Disable'} selected accounts`, enabled === null ? `Remove the ${names.length} selected accounts one by one? Credentials are preserved; removal fails for busy accounts.` : `${enabled ? 'Enable' : 'Disable'} the ${names.length} selected accounts one by one?`, async () => {
      let ok = 0;
      const results = $('batch-results'); results.replaceChildren(); results.hidden = false;
      for (const name of names) {
        const path = `/api/accounts/${encodeURIComponent(name)}`;
        const result = enabled === null ? await request(path, { method: 'DELETE', body: { confirmed: true } }) : await request(path, { method: 'PATCH', body: { enabled } });
        const line = document.createElement('p');
        if (result.error) text(line, `${name}:Failed · ${apiError(result).message}`);
        else { ok += 1; text(line, `${name}:${enabled === null ? 'Removed; credentials preserved' : enabled ? 'Enabled' : 'Disabled'}`); state.selected.delete(name); }
        results.append(line);
      }
      await refreshAccounts();
      toast(`Bulk operation complete: ${ok}/${names.length} succeeded`, ok === names.length ? 'success' : 'error');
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
      if (!handleError(result)) { rememberJob(result.job); toast('Local CLI check submitted; no generation tasks will run.'); }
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
      if (!handleError(result)) { rememberJob(result.job); toast('Checking the connection. Results appear automatically on the account card.'); }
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
      toast('Quota refresh submitted. You can continue other work.', 'success');
    } finally { state.quotaSubmitting.delete(key); renderQuota(); renderAccounts(); }
  }
  async function refreshQuota(account) {
    if (!agentByName(account.agent)?.quota_supported) { toast('This agent does not support official quota refresh', 'error'); return; }
    const existing = quotaJob(account);
    if (existing) { toast('Updating. Results will appear here automatically.'); return; }
    await submitQuota(account.agent, account.name, state.quotaGroup);
  }
  async function refreshQuotaAll() {
    const agents = state.agents.filter((agent) => agent.quota_supported && state.accounts.some((account) => account.agent === agent.name && account.enabled));
    if (!agents.length) { toast('No enabled quota accounts available to refresh.', 'error'); return; }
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
    text(els.runResultTitle, 'Sending'); text(els.runResultMeta, 'Submitting request; do not send again.'); text(els.runResultBody, 'Preparing request…');
    try {
      const result = await request('/api/runs', { method: 'POST', body: payload });
      const validJob = result.job && typeof result.job.id === 'string' && result.job.kind === 'run' && ['queued', 'running', 'success', 'error', 'cancelled'].includes(result.job.status);
      if (validJob && !result.error) { state.drafts.set(result.job.id, payload); rememberJob(result.job); }
      if (selectionVersion !== state.detailVersion) return;
      if (result.error || !validJob) {
        const unknown = result.deliveryUnknown || ['network_error', 'invalid_response'].includes(result.error?.code) || !result.error;
        const message = result.error?.message || 'The service returned no verifiable task record.';
        text(els.runResultTitle, unknown ? 'Submission unconfirmed' : 'Submission failed');
        text(els.runResultMeta, unknown ? 'Input preserved. Check session records or refresh status first; resending may execute the task twice.' : 'Input preserved. Edit before sending again.');
        els.runResultBody.classList.add('is-error'); text(els.runResultBody, message); els.runRetry.hidden = false;
        text($('live-status'), unknown ? 'Submission unconfirmed. Check task records first to avoid duplicate execution.' : 'Submission failed; input preserved.');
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
    text(els.runResultTitle, 'Task record no longer available');
    text(els.runResultMeta, 'The service may have restarted or evicted the record. Check its summary in History; execution is not repeated automatically.');
    text(els.runResultBody, 'The live task record is unavailable, so replies and execution status cannot be retrieved. Input remains on this page.');
    els.runStop.hidden = true; els.runCopy.hidden = true; els.runRetry.hidden = true; els.runResultStatus.hidden = true; els.runDiagnostics.hidden = true;
    text($('live-status'), 'The selected task record is unavailable.');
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
      text(els.runResultTitle, 'Reply temporarily unavailable'); text(els.runResultBody, `${fetched.error?.message || 'Task details are not readable yet.'} The page rereads automatically without re-executing the task.`);
      els.runResultBody.classList.add('is-error'); return;
    }
    const data = fetched.job;
    state.selectedResultKey = jobResultKey(data); state.selectedDetail = data;
    const result = data.result || {};
    const failed = ['error', 'timeout'].includes(data.status) || ['error', 'timeout'].includes(result.status);
    const cancelled = data.status === 'cancelled';
    const waitingPermission = Boolean(data.permissions?.length);
    text(els.runResultTitle, waitingPermission ? 'Awaiting tool permission' : cancelled ? 'Stopped' : failed ? 'Execution failed' : data.status === 'success' ? 'Execution complete' : 'Executing');
    text(els.runResultMeta, `${accountByName(data.account)?.label || data.account || 'Automatic routing'} · ${formatDate(data.created_at)}${data.model ? ` · ${data.model}` : ''}`);
    els.runResultStatus.hidden = false; els.runResultStatus.className = `status-chip ${data.status}`; text(els.runResultStatus, waitingPermission ? 'Awaiting permission' : statusLabel(data.status));
    text(els.runResultBody, waitingPermission ? 'A tool awaits one-time permission. Inspect the full request in Session runs and allow or deny it.' : cancelled ? 'Execution stopped. Input is preserved; edit it before sending again.' : failed ? (data.error?.message || result.error?.message || 'Request failed. Inspect diagnostics.') : String(result.response || (isActive(data) ? 'Waiting for a reply…' : 'Request completed without a response body.')));
    els.runResultBody.classList.toggle('is-error', failed);
    els.runCopy.hidden = !result.response || failed;
    els.runRetry.hidden = isActive(data) || !state.drafts.has(job.id);
    els.runStop.hidden = !isActive(data);
    els.runDiagnostics.hidden = !failed;
    text($('live-status'), `Selected request: ${statusLabel(data.status)}.`);
    els.runDiagnosticsList.replaceChildren();
    [['Task ID', data.id], ['Status', statusLabel(data.status)], ['Exit code', result.native_exit_code ?? data.error?.code ?? '—'], ['Time', formatDate(data.finished_at || data.created_at)]].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value); item.append(dt, dd); els.runDiagnosticsList.append(item); });
  }
  async function cancelJob(job) {
    const button = els.jobList.querySelector(`[data-job-id="${CSS.escape(job.id)}"] .cancel-job`);
    if (button) { button.disabled = true; text(button, 'Cancelling…'); }
    const result = await request(`/api/jobs/${encodeURIComponent(job.id)}/cancel`, { method: 'POST', body: {} });
    if (!handleError(result)) { rememberJob(result.job); if (state.selectedJob === job.id) await viewJob(result.job); await refreshAccounts(); if (state.route === 'history') await loadHistory(); }
    else if (button) { button.disabled = false; text(button, 'Cancel'); }
  }
  function updatePolling() {
    window.clearTimeout(state.pollTimer); state.pollTimer = null;
    if (document.hidden || state.jobsFlight) return;
    const interval = state.pollFailures ? Math.min(30000, 1000 * (2 ** Math.min(state.pollFailures, 5))) : state.jobs.some(isActive) ? 800 : 6000;
    state.pollTimer = window.setTimeout(() => { state.pollTimer = null; refreshJobs(); }, interval);
  }

  async function loadHistory() { const version = ++state.historyVersion; const params = new URLSearchParams({ page: String(state.historyPage), page_size: String(state.historyPageSize) }); if (els.historyAgent.value) params.set('agent', els.historyAgent.value); if (els.historyAccount.value) params.set('account', els.historyAccount.value); if (els.historyStatus.value) params.set('status', els.historyStatus.value); const result = await request(`/api/history?${params.toString()}`); if (version !== state.historyVersion || handleError(result)) return; state.historyData = result; renderHistory(); }
  function renderHistory() { const data = state.historyData || { runs: [], total: 0, page: 1, page_size: state.historyPageSize }; els.historyBody.replaceChildren(); els.historyEmpty.hidden = Boolean(data.runs && data.runs.length); (data.runs || []).forEach((run) => { const row = document.createElement('tr'); [formatDate(run.finished), `${run.account || '—'} / ${titleForAgent(run.agent)}`, run.model || '—'].forEach((value) => { const cell = document.createElement('td'); text(cell, value); row.append(cell); }); const statusCell = document.createElement('td'); const chip = document.createElement('span'); chip.className = `status-chip ${run.status || ''}`; text(chip, ({ success: 'Success', error: 'Failed', cancelled: 'Cancelled' })[run.status] || run.status || 'Unknown'); statusCell.append(chip); row.append(statusCell); const code = document.createElement('td'); text(code, run.native_exit_code == null ? '—' : run.native_exit_code); row.append(code); const duration = document.createElement('td'); text(duration, formatDuration(run.duration)); row.append(duration); ['Finished at', 'Account / Agent', 'Model', 'Status', 'Exit code', 'Duration'].forEach((label, index) => row.children[index].dataset.label = label); els.historyBody.append(row); }); const total = Number(data.total || 0); const pages = Math.max(1, Math.ceil(total / Number(data.page_size || state.historyPageSize))); text(els.historySummary, total ? `${(data.page - 1) * data.page_size + 1}–${Math.min(data.page * data.page_size, total)} / ${total}` : '0 records'); text(els.historyPage, `${data.page || state.historyPage} / ${pages}`); els.historyPrev.disabled = (data.page || state.historyPage) <= 1; els.historyNext.disabled = (data.page || state.historyPage) >= pages; }
  function renderDeployment(data) {
    let panel = $('deployment-details');
    if (!panel) { panel = document.createElement('article'); panel.id = 'deployment-details'; panel.className = 'panel'; els.systemDetails.closest('.system-grid').append(panel); }
    panel.replaceChildren();
    const heading = document.createElement('h3'); text(heading, 'Deployment and maintenance'); panel.append(heading);
    if (!data) { text(panel, 'The service returned no deployment information. Upgrade, then retry.'); return; }
    const manager = data.service_manager || {};
    const values = [['Running / installed version', `${data.running_version || 'Unknown'} / ${data.installed_version || 'Unknown'}`], ['Run mode', data.mode], ['Data directory', data.data_home], ['Service', data.unit || 'Unregistered'], ['Enabled / active / linger', `${manager.enabled ?? 'Unknown'} / ${manager.active_state ?? 'Unknown'} / ${manager.linger ?? 'Unknown'}`]];
    for (const [label, value] of values) { const p = document.createElement('p'); text(p, `${label}:${value ?? 'Unknown'}`); panel.append(p); }
    const notice = document.createElement('p'); text(notice, 'Loopback only. Health does not prove native task success; execute the following commands explicitly on the correct host.'); panel.append(notice);
    const labels = {health:'Health check', foreground:'Foreground start (stop the current process first)', doctor:'Diagnostics', upgrade:'Upgrade', rollback:'Roll back', restart:'Restart', tunnel:'SSH tunnel (run on your local computer)', uninstall:'Uninstall service (preserve accounts)'};
    for (const [key, label] of Object.entries(labels)) {
      const command = data.commands?.[key]; if (!command) continue;
      const title = document.createElement('h4'); text(title, label);
      const pre = document.createElement('pre'); pre.style.whiteSpace = 'pre-wrap'; pre.style.overflowWrap = 'anywhere'; text(pre, command);
      const button = document.createElement('button'); button.type = 'button'; button.className = 'secondary-button'; text(button, 'Copy');
      button.onclick = async () => { try { await navigator.clipboard.writeText(command); text(button, 'Copied, not executed'); } catch { text(button, 'Copy failed; select the command manually'); } };
      panel.append(title, pre, button);
    }
  }
  async function loadSystem() { const result = await request('/api/system'); renderDeployment(result.deployment); if (handleError(result)) return; els.systemDetails.replaceChildren(); [['Version', result.version], ['Listen address', result.listen], ['Web parallelism', result.security && result.security.web_job_parallelism], ['Result retention', result.security && result.security.result_retention ? `${result.security.result_retention} records` : '—'], ['Official CLI authentication', result.security && result.security.official_cli_auth ? 'Enabled' : 'Disabled'], ['Credential import', result.security && result.security.credential_import ? 'Enabled' : 'Disabled'], ['Response persistence', result.security && result.security.response_persisted ? 'Enabled' : 'Disabled']].forEach(([label, value]) => { const item = document.createElement('div'); const dt = document.createElement('dt'); text(dt, label); const dd = document.createElement('dd'); text(dd, value == null ? 'Unknown' : value); item.append(dt, dd); els.systemDetails.append(item); }); }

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
    $('session-chart').addEventListener('click', (event) => {
      const item = event.target.closest('button[data-state]');
      if (!item) return;
      const filter = $('job-filter');
      filter.value = state.jobFilter === item.dataset.state ? 'all' : item.dataset.state;
      filter.dispatchEvent(new Event('change'));
    });
    $('job-filter').addEventListener('change', (event) => { state.jobFilter = event.target.value; renderJobs(); });
    els.runCopy.addEventListener('click', async () => { try { await navigator.clipboard.writeText(els.runResultBody.textContent); toast('Result copied', 'success'); } catch (_) { toast('Copy failed; copy manually.', 'error'); } });
    els.runStop.addEventListener('click', () => { const job = state.jobs.find((item) => item.id === state.selectedJob); if (job) cancelJob(job); });
    els.runRetry.addEventListener('click', () => { const payload = state.drafts.get(state.selectedJob) || state.retryPayload; if (!payload) return; els.runAgent.value = payload.agent; state.selectorSignature = ''; renderRunSelectors(); els.runAccount.value = payload.account; els.runModel.value = payload.model || ''; els.runCwd.value = payload.cwd; els.runTimeout.value = payload.timeout; els.runPrompt.value = payload.prompt; els.runCwd.dispatchEvent(new Event('input')); els.runModel.dispatchEvent(new Event('input')); els.runPrompt.dispatchEvent(new Event('input')); els.runPrompt.focus(); });
    els.runPrompt.addEventListener('input', () => { els.runPrompt.style.height = 'auto'; els.runPrompt.style.height = `${Math.min(360, Math.max(112, els.runPrompt.scrollHeight))}px`; });
    els.runModel.addEventListener('input', () => state.editedFields.add('model'));
    els.runCwd.addEventListener('input', () => { state.editedFields.add('cwd'); text(els.runCwdSummary, els.runCwd.value.trim() || 'Choose a working directory'); });
    document.addEventListener('visibilitychange', () => { if (document.hidden) { window.clearTimeout(state.pollTimer); state.pollTimer = null; } else { refreshJobs(); if (state.route === 'quota') refreshAccounts(false, true); } });
    window.addEventListener('hashchange', handleRoute); $('sidebar-open').addEventListener('click', openSidebar); $('sidebar-close').addEventListener('click', closeSidebar); els.sidebarScrim.addEventListener('click', closeSidebar); $('sidebar-toggle').addEventListener('click', () => els.shell.classList.toggle('sidebar-collapsed'));
    els.refreshAll.addEventListener('click', refreshAll); $('accounts-refresh').addEventListener('click', () => refreshAccounts(true)); $('refresh-quota-all').addEventListener('click', refreshQuotaAll); $('history-refresh').addEventListener('click', loadHistory); document.querySelector('[data-empty-add]').addEventListener('click', () => openAddDialog());
    els.accountSearch.addEventListener('input', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); }); [els.accountAgentFilter, els.accountEnabledFilter, els.accountBusyFilter].forEach((control) => control.addEventListener('change', () => { state.accountPage = 1; state.selected.clear(); renderAccounts(); })); els.accountPageSize.addEventListener('change', (event) => { state.accountPageSize = Number(event.target.value); state.accountPage = 1; state.selected.clear(); renderAccounts(); }); els.accountPrev.addEventListener('click', () => { state.accountPage -= 1; state.selected.clear(); renderAccounts(); }); els.accountNext.addEventListener('click', () => { state.accountPage += 1; state.selected.clear(); renderAccounts(); }); $('accounts-card-view').addEventListener('click', () => { state.accountView = 'cards'; writeLocal('seatmux-account-view', 'cards'); renderAccounts(); }); $('accounts-list-view').addEventListener('click', () => { state.accountView = 'list'; writeLocal('seatmux-account-view', 'list'); renderAccounts(); }); $('clear-account-selection').addEventListener('click', () => { state.selected.clear(); renderAccounts(); }); $('select-visible-accounts').addEventListener('click', () => { const filtered = filteredAccounts(); const start = (state.accountPage - 1) * state.accountPageSize; filtered.slice(start, start + state.accountPageSize).forEach((account) => state.selected.add(account.name)); renderAccounts(); }); $('batch-enable').addEventListener('click', () => batchAccounts(true)); $('batch-disable').addEventListener('click', () => batchAccounts(false)); $('batch-remove').addEventListener('click', () => batchAccounts(null));
    $('quota-search').addEventListener('input', renderQuota); els.runAgent.addEventListener('change', () => { state.editedFields.delete('model'); renderRunSelectors(); els.runModel.value = state.context?.default_models?.[els.runAgent.value] || ''; }); els.quotaGroup.addEventListener('change', (event) => { state.quotaGroup = event.target.value; renderAccounts(); renderQuota(); if (state.route === 'quota') refreshAccounts(false, true); }); els.accountAgent.addEventListener('change', updateModeHelp); els.accountMode.addEventListener('change', updateModeHelp); els.accountForm.addEventListener('submit', createAccount); els.detailForm.addEventListener('submit', saveAccountDetail); els.detailLogin.addEventListener('click', () => { if (state.detailAccount) login(state.detailAccount); });
    els.loginCancel.addEventListener('click', cancelLogin); els.loginRetry.addEventListener('click', () => { if (state.loginAccount) login(state.loginAccount); });
    els.loginTerminal.addEventListener('click', async () => { const account = state.loginAccount; if (account && (!loginActive() || await cancelLogin())) login(account, 'terminal'); });
    els.confirmForm.addEventListener('submit', async (event) => { if (event.submitter && event.submitter.value === 'default' && state.confirmAction) { event.preventDefault(); const action = state.confirmAction; state.confirmAction = null; els.confirmDialog.close(); await action(); } }); els.copyCommand.addEventListener('click', async () => { try { await navigator.clipboard.writeText(els.loginCommand.textContent); toast('Command copied', 'success'); } catch (_) { toast('Copy failed; copy the command manually', 'error'); } });
    els.historyAgent.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyAccount.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyStatus.addEventListener('change', () => { state.historyPage = 1; loadHistory(); }); els.historyPrev.addEventListener('click', () => { state.historyPage -= 1; loadHistory(); }); els.historyNext.addEventListener('click', () => { state.historyPage += 1; loadHistory(); }); els.themeToggle.addEventListener('click', () => setTheme(document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark')); els.themeSelect.addEventListener('change', (event) => setTheme(event.target.value)); $('view-density').addEventListener('change', (event) => { document.body.classList.toggle('compact-density', event.target.value === 'compact'); writeLocal('seatmux-density', event.target.value); });
  }

  initPreferences();
  bind();
  handleRoute(); renderAll(); loadInitial();
})();
