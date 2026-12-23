(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const SESSION_KEY = 'playshelf.access-token';
  const RESOURCE_PAGE_SIZE = 48;
  const PAGES = { library: '游戏资源库', console: '主机游戏', jobs: '下载任务', sources: '资源站', storage: '存储管理', cloud: '网盘管理', settings: '商店设置' };
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const ICONS = {
    'chevron-up': ['m6 15 6-6 6 6'],
    'chevron-down': ['m6 9 6 6 6-6'],
    library: ['M3 3h7v7H3z', 'M14 3h7v7h-7z', 'M3 14h7v7H3z', 'M14 14h7v7h-7z'],
    download: ['M12 3v12', 'm7 10 5 5 5-5', 'M4 16v4h16v-4'],
    settings: ['M4 7h16', 'M4 17h16', 'M8 4v6', 'M16 14v6'],
    console: ['M7 6h10c2 0 3 2 3.5 5l1 7c.3 2-2 3-3.2 1l-2-3H7.7l-2 3c-1.2 2-3.5 1-3.2-1l1-7C4 8 5 6 7 6Z', 'M7 9v5', 'M4.5 11.5h5', 'M16 10h.01', 'M18 12.5h.01'],
    logout: ['M9 4H4v16h5', 'M10 12h11', 'm17 8 4 4-4 4'],
    refresh: ['M20 11a8 8 0 0 0-14-5L3 9', 'M3 3v6h6', 'M4 13a8 8 0 0 0 14 5l3-3', 'M15 15h6v6'],
    plus: ['M12 5v14', 'M5 12h14'],
    search: ['M21 21l-5-5', 'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Z'],
    info: ['M12 8h.01', 'M12 11v6', 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z'],
    storage: ['M4 3h16v18H4z', 'M4 14h16', 'M8 18h.01', 'M12 18h.01'],
    lock: ['M6 10h12v11H6z', 'M8 10V6a4 4 0 0 1 8 0v4', 'M12 14v3'],
    'arrow-right': ['M4 12h16', 'm14 6 6 6-6 6'],
    close: ['m6 6 12 12', 'm18 6-12 12'],
    cloud: ['M7 18h11a4 4 0 0 0 1-7.9A7 7 0 0 0 5.2 9 4.6 4.6 0 0 0 7 18Z'],
    external: ['M14 3h7v7', 'm21 3-10 10', 'M10 3H3v18h18v-7'],
    'chevron-left': ['m15 5-7 7 7 7'],
    'chevron-right': ['m9 5 7 7-7 7'],
    package: ['m12 3 9 5v9l-9 5-9-5V8l9-5Z', 'm3 8 9 5 9-5', 'M12 13v9', 'm7 5.8 9 5V14'],
    folder: ['M3 7V5h6l2 2h10v13H3V7Z'],
    file: ['M5 3h9l5 5v13H5V3Z', 'M14 3v6h5', 'M8 13h8', 'M8 17h5'],
    check: ['m5 12 4 4 10-10'],
    clock: ['M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z', 'M12 6v6l4 2'],
    play: ['m8 5 11 7-11 7V5Z'],
    warning: ['m12 3 10 18H2L12 3Z', 'M12 9v5', 'M12 17h.01'],
    globe: ['M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Z', 'M2 12h20', 'M12 2c5 5 5 15 0 20', 'M12 2c-5 5-5 15 0 20'],
    trash: ['M3 6h18', 'M5 6l1 15h12l1-15', 'M9 6V3h6v3', 'M10 10v7', 'M14 10v7'],
    moon: ['M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z'],
    sun: ['M12 2v2', 'M12 20v2', 'm4.9 4.9 1.4 1.4', 'm17.7 17.7 1.4 1.4', 'M2 12h2', 'M20 12h2', 'm6.3 17.7-1.4 1.4', 'm19.1 4.9-1.4 1.4', 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8Z'],
  };
  const PHASES = {
    queued: '排队中', validating: '检查资源', transferring_cloud: '转存到网盘',
    downloading: '下载到 NAS', verifying: '校验文件', ready_to_install: '等待安装',
    inspecting_archive: '检查压缩包', extracting: 'NAS 正在解压', awaiting_package: '等待选择安装包',
    waiting_console: '等待主机上线', installing: '正在安装', completed: '已完成', skipped: '已复用本体',
    failed: '任务失败', cancelling: '正在取消', cancelled: '已取消', interrupted: '任务已中断',
  };
  const TERMINAL = new Set(['completed', 'failed', 'cancelled', 'interrupted', 'skipped']);
  const SOURCE_ACTIVE = new Set(['queued', 'running', 'paused']);
  const SOURCE_STATUS = { queued: '排队中', running: '正在同步', paused: '已暂停', completed: '同步完成', partial: '部分完成', failed: '同步失败', cancelled: '已取消', interrupted: '同步已中断' };
  const ATTENTION = new Set(['failed', 'interrupted', 'ready_to_install', 'waiting_console', 'awaiting_package']);
  const AFTER_DOWNLOAD = new Set(['ready_to_install', 'waiting_console', 'installing', 'completed', 'inspecting_archive', 'extracting', 'awaiting_package']);
  const state = {
    token: '', authenticated: false, authenticating: false, sessionSeq: 0, page: 'library',
    catalog: [], games: [], catalogCounts: {}, jobs: [], plans: [], status: null, settings: null, platform: 'all', jobFilter: 'all',
    libraryCategory: 'sites', libraryChannel: null, libraryPath: '/', libraryPage: 1, libraryReadSeq: 0,
    librarySelection: null, libraryRequests: new Map(), librarySubmitting: false,
    formatFilter: 'all', showUnknown: false, variantGame: null, variantFormat: 'all', variantPage: 1,
    query: '', catalogPage: 1, catalogLoaded: false, jobsLoaded: false, jobsSignature: '',
    polling: false, timer: null, jobsTimer: null, jobsPolling: false, jobsRequest: null, jobsSyncedAt: null, jobsError: '', pendingActions: new Set(),
    cloudAccount: null, cloudLoading: false, cloudError: '', cloudStale: false, cloudRequest: null, cloudSeq: 0, cloudTimer: null,
    fnosAccount: null, fnosError: '', fnosStale: false, settingsSeq: 0,
    cloudConfig: null, cloudConfigError: '', cloudConfigSeq: 0, cloudConfigSaving: false, cloudConfigDirty: false, cloudChannelDirty: false,
    cloudAuth: null, cloudAuthChannel: null, cloudAuthSeq: 0, cloudAuthBusy: false, cloudAuthTimer: null, cloudAuthError: '',
    share: null, browseSeq: 0, submittingJob: false, packageChoice: null, packageSubmitting: false, passwordRetryJob: null, passwordRetrySubmitting: false,
    reuseBase: null, reuseBaseSeq: 0, reuseBaseSubmitting: false, reuseBaseAfterStop: null,
    consoleData: null, installed: [], installedAddress: '', installedQuery: '', consoleLoaded: false, consoleLoading: false,
    consoleConnection: null, consoleConnectionSeq: 0, consoleConnectionBusy: false, consoleConnectionError: '', consoleConnectionSaved: false,
    sources: [], sourcesLoaded: false, sourceLoading: false, editingSource: null, pendingSources: new Set(), sourceRuns: new Map(), sourceManualModes: new Map(), sourcePollTick: 0,
    sourceHistory: new Map(), sourceHistoryOpen: new Set(), sourceHistoryLoading: new Set(), sourceHistoryErrors: new Map(), sourceCatalogDirty: false,
    sourceAuth: new Map(), sourceAuthSource: null, sourceAuthSeq: 0, sourceAuthBusy: false, sourceCaptcha: null, sourceCaptchaSeq: 0, sourceResolving: new Set(),
    remoteSearch: null, remotePage: 1, remoteSubmitting: false, remotePollBusy: false, remoteSearchSeq: 0, remoteSelectedSources: null, pendingImports: new Set(),
    storageTab: 'nas', storageData: null, storagePath: '', storageLoading: false, storageSelected: new Map(), storageLoaded: false,
    storagePaths: { nas: '', ps5: '/data' }, storageSeq: 0, storageVolumesSeq: 0, appDetailSeq: 0, appDetail: null,
    confirmation: null, confirming: false, retentionPreviewBusy: false, retentionPreviewSeq: 0, storagePreviewBusy: false,
  };
  const busyContents = new WeakMap();
  const consoleCovers = { epoch: 0, cache: new Map(), targets: new Map(), queue: [], active: 0 };

  function el(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined && text !== null) element.textContent = String(text);
    return element;
  }
  function icon(name) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('class', 'icon');
    svg.setAttribute('aria-hidden', 'true');
    for (const d of ICONS[name] || ICONS.file) {
      const path = document.createElementNS(SVG_NS, 'path');
      path.setAttribute('d', d);
      svg.append(path);
    }
    return svg;
  }
  function button(text, className, onClick, iconName) {
    const b = el('button', `button ${className || ''}`);
    b.type = 'button';
    if (iconName) b.append(icon(iconName));
    b.append(el('span', '', text));
    b.addEventListener('click', onClick);
    return b;
  }
  function restoreRenderedFocus(container, key) {
    if (!key) return;
    const target = [...container.querySelectorAll('[data-focus-key]')].find((element) => element.dataset.focusKey === key);
    if (target && !target.disabled) target.focus({ preventScroll: true });
  }
  function finite(value) {
    if (value === null || value === undefined || value === '') return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  function bytes(value) {
    const n = finite(value);
    if (n === null || n < 0) return '—';
    if (n === 0) return '0 B';
    const units = ['B', 'KB', 'MB', 'GB', 'TB'];
    const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), units.length - 1);
    return `${(n / (1024 ** i)).toFixed(i < 2 ? 0 : 1)} ${units[i]}`;
  }
  function dateText(value, compact = false) {
    if (value === null || value === undefined || value === '') return '—';
    const raw = typeof value === 'number' && value < 1e12 ? value * 1000 : value;
    const d = new Date(raw);
    if (Number.isNaN(d.getTime())) return '—';
    return d.toLocaleString('zh-CN', compact
      ? { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }
      : { year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
  }
  function retainText(value) {
    const n = finite(value);
    if (n === -1) return '安装成功后永久保留';
    if (n === 0) return '安装成功后清理 NAS 安装包';
    return `安装成功后保留 ${n === null ? 24 : n} 小时`;
  }
  function errorText(error) { return error instanceof Error ? error.message : String(error || '操作未完成，请重试。'); }
  function safeUrl(value) {
    try {
      const url = new URL(value);
      return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null;
    } catch (_) { return null; }
  }
  function safeCover(value) {
    if (!value) return null;
    try {
      const url = new URL(String(value), location.origin);
      return url.origin === location.origin && ['http:', 'https:'].includes(url.protocol) ? url.href : null;
    } catch (_) { return null; }
  }
  function platformName(item) {
    const value = String(item.platform || '').toUpperCase();
    if (value.includes('PS5') || value.includes('PLAYSTATION5') || value.includes('PLAYSTATION 5')) return 'PS5';
    if (value.includes('PS4') || value.includes('PLAYSTATION4') || value.includes('PLAYSTATION 4')) return 'PS4';
    return value || '游戏资源';
  }
  function showError(id, message) {
    const target = $(id);
    target.textContent = message || '';
    target.hidden = !message;
  }
  function setBusy(target, busy, label = '处理中…') {
    if (busy) {
      if (!busyContents.has(target)) busyContents.set(target, [...target.childNodes]);
      target.replaceChildren(el('span', 'spinner'), el('span', '', label));
      target.disabled = true;
      target.setAttribute('aria-busy', 'true');
    } else {
      const original = busyContents.get(target);
      if (original) target.replaceChildren(...original);
      busyContents.delete(target);
      target.disabled = false;
      target.removeAttribute('aria-busy');
    }
  }
  function toast(message, isError = false) {
    const node = el('div', `toast${isError ? ' error' : ''}`);
    node.setAttribute('role', isError ? 'alert' : 'status');
    node.append(icon(isError ? 'warning' : 'check'), el('span', '', message));
    $('toast-container').append(node);
    setTimeout(() => { node.classList.add('leaving'); setTimeout(() => node.remove(), 220); }, isError ? 7000 : 4500);
  }
  function loading(target, message) {
    const node = el('div', 'loading-state');
    node.append(el('span', 'spinner'), el('span', '', message));
    target.replaceChildren(node);
  }
  function empty(target, title, description, iconName, action) {
    const node = el('div', 'empty-state');
    const symbol = el('span', 'empty-state-icon'); symbol.append(icon(iconName));
    node.append(symbol, el('h3', '', title), el('p', '', description));
    if (action) node.append(button(action.text, 'secondary', action.run, action.icon));
    target.replaceChildren(node);
  }

  async function api(path, { method = 'GET', body, timeout = 30000, lockOnUnauthorized = true, asFile = false } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
      const headers = { 'X-Store-Token': state.token, Accept: 'application/json' };
      if (body !== undefined) headers['Content-Type'] = 'application/json';
      const response = await fetch(path, { method, headers, signal: controller.signal, cache: 'no-store', credentials: 'same-origin', ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
      if (asFile && response.ok) return await response.blob();
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        if (response.status === 401 && state.authenticated && lockOnUnauthorized) lockApp('访问密钥已失效，请重新输入。');
        const detail = typeof data.error === 'string' ? data.error : `请求失败（${response.status}）`;
        const error = new Error(detail); error.httpStatus = response.status; throw error;
      }
      return data;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('服务响应超时，请稍后重试。');
      if (error instanceof TypeError) throw new Error('暂时无法连接 NAS，请检查网络或服务状态。');
      throw error;
    } finally { clearTimeout(timer); }
  }

  function lockApp(message = '') {
    state.authenticated = false;
    state.token = '';
    clearTimeout(state.timer);
    state.timer = null;
    clearTimeout(state.jobsTimer); state.jobsTimer = null; state.jobsSyncedAt = null; state.jobsError = ''; state.sessionSeq += 1; state.jobsRequest = null; state.jobsPolling = false;
    state.consoleLoaded = false; state.sourcesLoaded = false; state.storageLoaded = false;
    state.consoleData = null; state.installed = []; state.sources = []; state.storageData = null;
    state.reuseBase = null; state.reuseBaseSeq += 1; state.reuseBaseAfterStop = null;
    state.installedAddress = '';
    resetCloudAccounts(true);
    resetConsoleConnection();
    state.retentionPreviewSeq += 1; state.retentionPreviewBusy = false; setBusy($('retention-preview-button'), false);
    state.settingsSeq += 1; state.settings = null; setBusy($('save-settings-button'), false);
    resetConsoleCovers();
    state.catalog = []; state.games = []; state.catalogCounts = {}; state.plans = []; state.variantGame = null;
    state.libraryReadSeq += 1; state.libraryChannel = null; state.librarySelection = null; state.librarySubmitting = false;
    state.libraryRequests.clear(); selectLibraryCategory('sites'); $('cloud-library-files').replaceChildren();
    state.sourceRuns.clear(); state.sourceManualModes.clear(); state.storageSelected.clear(); state.appDetailSeq += 1; state.storageSeq += 1;
    state.sourceHistory.clear(); state.sourceHistoryOpen.clear(); state.sourceHistoryErrors.clear(); state.sourcePollTick = 0;
    state.sourceAuth.clear(); resetSourceAuth(); state.sourceResolving.clear();
    state.remoteSearch = null; state.remoteSearchSeq += 1; state.remoteSelectedSources = null; state.pendingImports.clear();
    try { sessionStorage.removeItem(SESSION_KEY); } catch (_) { /* Storage can be disabled by browser policy. */ }
    for (const dialog of document.querySelectorAll('dialog[open]')) dialog.close();
    $('app-shell').hidden = true;
    $('login-screen').hidden = false;
    $('access-key').value = '';
    showError('login-error', message);
    document.title = 'PlayShelf · 私人游戏商店';
  }

  async function login(token) {
    if (state.authenticating) return;
    state.authenticating = true;
    state.token = token.trim();
    showError('login-error', '');
    setBusy($('login-button'), true, '正在连接…');
    try {
      await api('/api/login', { method: 'POST', body: {}, timeout: 15000 });
      state.authenticated = true;
      state.sessionSeq += 1; state.jobsRequest = null; state.jobsPolling = false;
      scheduleJobsPoll();
      try { sessionStorage.setItem(SESSION_KEY, state.token); } catch (_) { /* Keep the key in memory when storage is unavailable. */ }
      $('access-key').value = '';
      $('login-screen').hidden = true;
      $('app-shell').hidden = false;
      showPage(state.page, false);
      await loadInitial();
      schedulePoll();
    } catch (error) {
      state.token = '';
      try { sessionStorage.removeItem(SESSION_KEY); } catch (_) { /* No persisted key. */ }
      showError('login-error', errorText(error));
      $('access-key').focus();
    } finally {
      state.authenticating = false;
      setBusy($('login-button'), false);
    }
  }

  function showPage(page, updateHistory = true) {
    if (!Object.keys(PAGES).includes(page)) page = 'library';
    if (state.page === 'cloud' && page !== 'cloud') resetCloudAccounts();
    if (state.page !== page && $('console-connection-dialog').open) $('console-connection-dialog').close();
    if (state.page === 'settings' && page !== 'settings') { state.retentionPreviewSeq += 1; state.retentionPreviewBusy = false; setBusy($('retention-preview-button'), false); }
    state.page = page;
    for (const name of Object.keys(PAGES)) $(`page-${name}`).hidden = name !== page;
    document.querySelectorAll('.nav-item').forEach((node) => {
      const active = node.dataset.page === page;
      node.classList.toggle('active', active);
      if (active) node.setAttribute('aria-current', 'page'); else node.removeAttribute('aria-current');
    });
    $('current-page-name').textContent = PAGES[page];
    document.title = `${PAGES[page]} · PlayShelf`;
    if (updateHistory) history.replaceState(null, '', `${location.pathname}${location.search}#${page}`);
    if (state.authenticated) {
      if (page === 'console' && !state.consoleLoaded) loadConsole();
      if (page === 'sources' && !state.sourcesLoaded) loadSources();
      if (page === 'storage' && !state.storageLoaded) loadStorage();
      if (page === 'cloud') loadCloudAccounts();
      if (page === 'settings') loadSettings().catch(() => {});
    }
  }

  async function loadInitial() {
    loading($('catalog-grid'), '正在读取游戏资源…');
    loading($('job-list'), '正在读取下载任务…');
    const results = await Promise.allSettled([loadStatus(), loadJobs(), loadCatalog(), loadSettings()]);
    const errors = results.filter((r) => r.status === 'rejected').map((r) => errorText(r.reason));
    if (state.authenticated) showError('connection-error', errors.length ? [...new Set(errors)].join('；') : '');
  }

  function schedulePoll() {
    clearTimeout(state.timer);
    if (state.authenticated) state.timer = setTimeout(poll, 2000);
  }
  function scheduleJobsPoll() {
    clearTimeout(state.jobsTimer);
    if (state.authenticated) state.jobsTimer = setTimeout(pollJobs, 2000);
  }
  async function pollJobs() {
    if (!state.authenticated) return;
    if (state.jobsPolling) { scheduleJobsPoll(); return; }
    const generation = state.sessionSeq;
    state.jobsPolling = true;
    try { await loadJobs(); }
    catch (_) { /* loadJobs exposes the error while retaining the last data. */ }
    finally { if (state.sessionSeq === generation) { state.jobsPolling = false; scheduleJobsPoll(); } }
  }
  async function poll() {
    if (!state.authenticated) return;
    if (state.polling) { schedulePoll(); return; }
    state.polling = true;
    try {
      const results = await Promise.allSettled([loadStatus()]);
      const errors = results.filter((r) => r.status === 'rejected').map((r) => errorText(r.reason));
      if (state.authenticated) showError('connection-error', errors.length ? `状态同步暂时中断：${[...new Set(errors)].join('；')}` : '');
      if (state.authenticated) {
        state.sourcePollTick += 1;
        if (!state.sourcesLoaded || state.sourcePollTick % 3 === 0) await loadSources(true);
        if (state.sourceRuns.size) await pollSourceRuns();
        if (state.page === 'sources' && state.sourcePollTick % 3 === 0) await Promise.allSettled([...state.sourceHistoryOpen].map((id) => loadSourceHistory(id, true)));
        if (state.sourceCatalogDirty) { state.sourceCatalogDirty = false; await loadCatalog().catch(() => { state.sourceCatalogDirty = true; }); }
        if (remoteSearchHasWork()) await pollRemoteSearch();
      }
    } finally { state.polling = false; schedulePoll(); }
  }

  async function loadStatus() {
    try {
      const data = await api('/api/status', { timeout: 15000 });
      if (!state.authenticated) return;
      state.status = data;
      renderStatus();
    } catch (error) {
      setPill('nas-status', 'NAS 未连接', 'bad');
      throw error;
    }
  }
  function setPill(id, label, status) {
    const target = $(id);
    target.replaceChildren(el('span', `status-dot ${status}`), el('span', '', label));
  }
  function currentTheme() {
    try {
      const saved = globalThis.localStorage?.getItem?.('playshelf.theme');
      if (saved === 'light' || saved === 'dark') return saved;
    } catch (_) { /* Ignore storage restrictions. */ }
    const attr = document.documentElement?.getAttribute?.('data-theme');
    return attr === 'light' ? 'light' : 'dark';
  }
  function applyTheme(theme, persist = false) {
    const next = theme === 'light' ? 'light' : 'dark';
    document.documentElement?.setAttribute?.('data-theme', next);
    if (persist) { try { globalThis.localStorage?.setItem?.('playshelf.theme', next); } catch (_) { /* Ignore storage restrictions. */ } }
    const label = $('theme-toggle-label');
    const glyph = $('theme-toggle-icon');
    if (label) label.textContent = next === 'dark' ? '暗夜主机' : '陶瓷浅色';
    if (glyph) glyph.replaceChildren(icon(next === 'dark' ? 'moon' : 'sun'));
  }
  function toggleTheme() {
    const next = currentTheme() === 'dark' ? 'light' : 'dark';
    applyTheme(next, true);
    toast(next === 'dark' ? '已切换至暗夜主机主题' : '已切换至陶瓷浅色主题');
  }
  function renderStatus() {
    const data = state.status || {};
    const consoleState = data.console || {};
    const engine = data.engine || {};
    const ready = consoleState.ready === true;
    const freeText = finite(data.storage?.free_bytes) !== null ? bytes(data.storage.free_bytes) : '';
    setPill('nas-status', freeText ? `NAS · ${freeText}` : 'NAS 已连接', 'good');
    setPill('ps5-status', ready ? 'PS5 已就绪' : 'PS5 未就绪', ready ? 'good' : 'warn');
    $('sidebar-console-state').textContent = ready ? '准备好开始游戏' : '等待主机就绪';
    $('sidebar-console-address').textContent = consoleState.address || state.settings?.ps5_addr || '尚未设置地址';
    $('sidebar-console-dot').className = `status-dot ${ready ? 'good' : 'warn'}`;
    const detail = typeof consoleState.detail === 'string' ? consoleState.detail : (ready ? '连接正常' : '请检查主机与 ps5upload');
    $('sidebar-console-detail').textContent = detail;
    $('sidebar-console-detail').title = detail;
    const statusBox = $('settings-console-status');
    statusBox.replaceChildren(el('span', `status-dot ${ready ? 'good' : 'warn'}`), el('span', '', detail));
    $('library-free-space').textContent = bytes(data.storage?.free_bytes);
    $('settings-free-space').textContent = bytes(data.storage?.free_bytes);
    $('engine-state').textContent = engine.online ? '运行中' : '未连接';
    $('engine-state').className = engine.online ? 'online' : 'offline';
    $('engine-version').textContent = engine.version || '—';
    const authenticated = data.download?.authenticated;
    $('download-auth-state').textContent = authenticated === true ? '已授权' : authenticated === false ? '需要授权' : '待检测';
    $('download-auth-state').className = authenticated === true ? 'online' : authenticated === false ? 'offline' : '';
    $('last-updated').textContent = `最近同步 ${new Date().toLocaleTimeString('zh-CN', { hour12: false })}`;
  }

  function resetConsoleConnection() {
    state.consoleConnectionSeq += 1;
    state.consoleConnection = null; state.consoleConnectionBusy = false;
    state.consoleConnectionError = ''; state.consoleConnectionSaved = false;
    $('console-connection-code').value = '';
  }
  function openConsoleConnection() {
    if (!state.authenticated) return;
    resetConsoleConnection();
    $('console-connection-address').value = state.settings?.ps5_addr || state.status?.console?.address || '';
    $('console-connection-dialog').showModal();
    renderConsoleConnection(); $('console-connection-address').focus();
  }
  function consoleConnectionAddress() { return $('console-connection-address').value.trim(); }
  function connectionMatchesAddress(result = state.consoleConnection) {
    return result && typeof result.address === 'string' && result.address === consoleConnectionAddress();
  }
  function connectionIsReady() {
    return connectionMatchesAddress() && state.consoleConnection.readiness?.ready === true;
  }
  function renderConsoleConnection() {
    const current = connectionMatchesAddress() ? state.consoleConnection : null;
    const busy = state.consoleConnectionBusy;
    const error = state.consoleConnectionError;
    const ready = connectionIsReady() && !busy && !error;
    const paired = current?.pairing?.state;
    const codeNeeded = ['code', 'wrong_code'].includes(paired);
    const steps = $('console-connection-steps'); steps.replaceChildren();
    function step(title, label, value, detail = '') {
      const row = el('li', `connection-step ${value === true ? 'passed' : value === false ? 'pending' : 'unchecked'}`);
      const mark = el('span', 'connection-step-mark'); mark.append(icon(value === true ? 'check' : value === false ? 'warning' : 'clock'));
      const text = el('div'); text.append(el('strong', '', title), el('span', '', label));
      if (detail) text.append(el('small', '', detail));
      row.append(mark, text); steps.append(row);
    }
    step('NAS 安装引擎', current ? current.engine?.online === true ? '运行正常' : '尚未连接' : '待检测', current?.engine?.online, current?.engine?.version || '');
    const tcp = current?.tcp?.helper;
    step('局域网连接', tcp === true ? 'Helper 端口 9120 可达' : tcp === false ? 'Helper 端口 9120 未连接' : '待检测', tcp,
      current?.tcp?.loader === true ? 'ELF 加载器端口 9021 可达' : current?.tcp?.loader === false ? 'ELF 加载器端口 9021 未连接' : '');
    const helper = current?.helper?.responding;
    step('PS5 Helper', helper === true ? 'Helper 已响应' : helper === false ? '未收到 Helper 协议响应' : '待检测', helper, current?.helper?.console_name || '');
    const pairingLabels = { none: '配对状态待确认', code: '等待屏幕配对码', wrong_code: '配对码错误，请输入新码', accepted: '已配对', closed: '主机暂未允许新设备', blocked: '主机拒绝此设备', wrong_console: '此地址的主机身份与记录不一致' };
    step('设备配对', current ? pairingLabels[paired] || '状态待确认' : '待检测', paired === 'accepted' ? true : current ? false : null);
    step('安装就绪', ready ? '主机已就绪' : busy ? '检测中' : current ? '尚未就绪' : '待检测', ready ? true : current ? false : null);
    $('console-connection-address').disabled = busy;
    $('console-connection-check').disabled = busy;
    $('console-connection-check').textContent = busy ? '正在处理…' : current ? '重新检测连接' : '检测连接';
    $('console-connection-save').disabled = !ready || state.consoleConnectionSaved;
    const mayPair = current?.engine?.online === true && helper === true && !ready && !codeNeeded && paired !== 'wrong_console' && paired !== 'accepted';
    $('console-connection-pair').hidden = !mayPair;
    $('console-connection-pair').disabled = busy || !!error;
    $('console-connection-cancel').hidden = !codeNeeded;
    $('console-connection-cancel').disabled = busy;
    $('console-connection-code-form').hidden = !codeNeeded;
    $('console-connection-code').disabled = busy;
    $('console-connection-confirm').disabled = busy || !codeNeeded || !/^[0-9]{6}$/.test($('console-connection-code').value);
    showError('console-connection-error', error);
    let result = '填写 PS5 地址后开始检测。';
    let guidance = '关闭向导不会撤销已完成的配对。';
    if (busy) result = '正在由 NAS 检测或连接这台 PS5，请稍候。';
    else if (error) { result = '本次操作未完成，请重新检测。'; guidance = '上一次检测结果不作为当前就绪证明。'; }
    else if (ready) { result = state.consoleConnectionSaved ? '主机已就绪，已保存为商店安装目标。' : '主机已就绪，可以保存为商店安装目标。'; guidance = '安装时主机仍需保持开机；保存会再次检查就绪状态。'; }
    else if (current?.engine?.online !== true && current) { result = 'NAS 安装引擎未连接。'; guidance = '请在 Dockge 检查商店容器与内置 PS5Upload 引擎状态。此结果不能说明 PS5 是否在线。'; }
    else if (current && helper !== true) { result = tcp === true ? '端口可达，但尚未确认 Helper 正常响应。' : '暂时无法连接 PS5 Helper。'; guidance = '核对 PS5 IP、主机开机状态与局域网连接。若尚未加载 Helper，请按上方首次使用步骤完成；加载后重新检测。'; }
    else if (paired === 'wrong_console') { result = '主机身份与已保存的配对记录不一致。'; guidance = '请核对 IP 是否分配给了另一台主机，并使用原先信任的 PS5Upload 客户端检查。向导不会删除或覆盖身份记录。'; }
    else if (paired === 'blocked' || paired === 'closed') { result = paired === 'blocked' ? 'Helper 已响应，但主机拒绝此设备。' : 'Helper 已响应，主机尚未开放配对。'; guidance = '在已配对的 PS5Upload 客户端或主机端页面允许新设备；必要时解除对此设备的阻止，然后再发起配对。不要重置现有身份。'; }
    else if (codeNeeded) { result = paired === 'wrong_code' ? '配对码不正确，请查看主机屏幕上的新码。' : '请查看 PS5 屏幕并输入六位配对码。'; guidance = '如主机提示允许新设备，请在主机或已信任客户端确认。配对后仍需通过安装就绪检测。'; }
    else if (paired === 'accepted') { result = '配对已完成，主机尚未就绪。'; guidance = current?.readiness?.detail || '请等待主机完成启动或当前操作，再重新检测。配对成功不会直接记为可安装。'; }
    else if (current) { result = 'Helper 已响应，可以发起连接与配对。'; guidance = '点击“发起配对”以连接，已有配对会直接复用。按主机提示允许 NAS 连接；若显示六位码，再输入确认。'; }
    $('console-connection-result').textContent = result;
    $('console-connection-result').className = `notice connection-result${ready ? ' connection-ready' : ''}`;
    $('console-connection-guidance').textContent = guidance;
    $('console-connection-saved').textContent = state.consoleConnectionSaved ? `安装目标：${current?.saved_address || current?.address || ''}` : '';
  }
  async function consoleConnectionAction(action, code) {
    if (!state.authenticated || !$('console-connection-dialog').open || state.consoleConnectionBusy) return;
    const address = consoleConnectionAddress();
    if (!address || /[\s/\\?#@]/.test(address)) { state.consoleConnectionError = '请填写 PS5 的局域网 IP 地址，不要填写网页链接。'; renderConsoleConnection(); return; }
    if (action === 'save' && (!connectionIsReady() || state.consoleConnectionError || state.consoleConnectionSaved)) return;
    if (action === 'confirm' && (!['code', 'wrong_code'].includes(state.consoleConnection?.pairing?.state) || !/^[0-9]{6}$/.test(code || ''))) return;
    const request = ++state.consoleConnectionSeq, session = state.sessionSeq;
    const page = state.page;
    const current = () => state.authenticated && state.sessionSeq === session && state.consoleConnectionSeq === request && state.page === page && $('console-connection-dialog').open && consoleConnectionAddress() === address;
    state.consoleConnectionBusy = true; state.consoleConnectionError = ''; state.consoleConnectionSaved = false;
    if (action === 'confirm') $('console-connection-code').value = '';
    renderConsoleConnection();
    try {
      const result = await api(`/api/console/connection/${action}`, { method: 'POST', body: { address, ...(action === 'confirm' ? { code } : {}) }, timeout: 45000, lockOnUnauthorized: false });
      if (!current()) return;
      if (!result || result.address !== address) throw new Error('检测返回的主机地址不匹配，请重新检测。');
      state.consoleConnection = result;
      if (!['code', 'wrong_code'].includes(result.pairing?.state)) $('console-connection-code').value = '';
      if (action === 'save') {
        if (result.readiness?.ready !== true || result.saved_address !== address || result.saved !== true) throw new Error('主机尚未确认就绪或地址未保存，请重新检测。');
        state.consoleConnectionSaved = true;
        if (state.settings) state.settings.ps5_addr = address;
        $('ps5-address').value = address;
        state.consoleLoaded = false; state.storageLoaded = false;
        state.consoleData = null; state.installed = []; state.installedAddress = ''; resetConsoleCovers();
        $('device-console-address').textContent = address; $('device-console-detail').textContent = '安装目标已更新，刷新主机以读取游戏和存储信息。';
        $('device-facts').replaceChildren(); $('console-volumes').replaceChildren(); $('installed-note').hidden = true;
        $('installed-count').textContent = '需要刷新已保存主机的游戏条目';
        empty($('installed-grid'), '主机连接已保存', '刷新主机以读取这台 PS5 的游戏和存储信息。', 'console', { text: '刷新主机', icon: 'refresh', run: loadConsole });
      }
    } catch (error) {
      if (!current()) return;
      if (error.httpStatus === 401) { lockApp('访问密钥已失效，请重新输入。'); return; }
      state.consoleConnectionError = errorText(error);
    } finally {
      if (current()) { state.consoleConnectionBusy = false; renderConsoleConnection(); }
    }
  }

  async function loadCatalog() {
    try {
      const data = await api('/api/catalog');
      if (!state.authenticated) return;
      state.catalog = Array.isArray(data.items) ? data.items : [];
      state.games = Array.isArray(data.games) ? data.games : [];
      state.catalogCounts = data.counts || {};
      state.catalogLoaded = true;
      renderCatalog();
      if (state.variantGame && $('game-variants-dialog').open) {
        const updated = state.games.find((game) => game.id === state.variantGame.id);
        if (updated) { state.variantGame = updated; renderVariants(); }
        else $('game-variants-dialog').close();
      }
    } catch (error) {
      empty($('catalog-grid'), '暂时无法读取资源库', errorText(error), 'warning', { text: '重新加载', icon: 'refresh', run: () => loadCatalog().catch((e) => toast(errorText(e), true)) });
      $('catalog-result-count').textContent = '资源加载失败';
      throw error;
    }
  }
  function packageFormats(item) {
    return [...new Set((Array.isArray(item.package_formats) ? item.package_formats : []).filter((format) => ['PKG', 'FPKG'].includes(format)))];
  }
  function formatBadge(format, compact = false) {
    const known = ['PKG', 'FPKG'].includes(format);
    const badge = el('span', `package-format ${known ? format.toLowerCase() : 'unknown'}${compact ? ' compact' : ''}`, known ? format : '格式待确认');
    badge.setAttribute('aria-label', known ? `${format} 安装格式` : '资源格式尚未确认');
    badge.title = known ? '格式依据来源标注，实际文件仍需核验' : '来源尚未明确标注安装格式';
    return badge;
  }
  function addFormatBadges(target, item, compact = false) {
    const formats = packageFormats(item);
    if (item.format_status === 'unknown' || !formats.length) target.append(formatBadge('unknown', compact));
    else for (const format of formats) target.append(formatBadge(format, compact));
  }
  function variantMatches(variant, format = state.formatFilter, showUnknown = state.showUnknown) {
    if (variant.format_status === 'unsupported') return false;
    if (variant.format_status !== 'supported') return (showUnknown || variant.is_manual_resource === true) && format === 'all';
    const formats = packageFormats(variant);
    return formats.length > 0 && (format === 'all' || formats.includes(format));
  }
  function gameVariants(game, format = state.formatFilter, showUnknown = state.showUnknown) {
    const includeUnknown = showUnknown || !!catalogSearchTerms(state.query).length;
    return (Array.isArray(game.variants) ? game.variants : []).filter((variant) => variantMatches(variant, format, includeUnknown));
  }
  function variantSearchText(variant) {
    return [variant.title, channelName(variant), variant.title_id, variant.variant_title_id, variant.share_url, variant.source_url, variant.variant_label, variant.option_label,
      variant.description, variant.source_name, ...(variant.sources || []).map((source) => source.name), variant.format_label, ...packageFormats(variant)].filter(Boolean).join(' ').toLocaleLowerCase();
  }
  function normalizedSearchText(value) {
    return String(value ?? '').normalize('NFKC').toLocaleLowerCase().replace(/\s+/gu, ' ').trim();
  }
  function compactSearchText(value) { return normalizedSearchText(value).replace(/[\s\p{P}\p{S}]/gu, ''); }
  function catalogSearchTerms(value) {
    let query = normalizedSearchText(value);
    // Share passwords and tracking parameters are not part of the stored URL.
    if (/^https?:\/\/\S+$/i.test(query)) {
      try { const url = new URL(query); query = url.origin + url.pathname; } catch (_) { /* Treat incomplete links as text. */ }
    }
    return query.split(' ').map(compactSearchText).filter(Boolean);
  }
  function catalogMatchesQuery(game, variants, terms) {
    const text = compactSearchText([game.title, game.title_id, ...(game.title_ids || []), ...variants.map(variantSearchText)].filter(Boolean).join(' '));
    return terms.every((term) => text.includes(term));
  }
  function clearCatalogFilters() {
    state.platform = 'all'; state.catalogPage = 1;
    document.querySelectorAll('[data-platform]').forEach((control) => { const active = control.dataset.platform === 'all'; control.classList.toggle('selected', active); control.setAttribute('aria-pressed', String(active)); });
    setFormatFilter('all');
  }
  function setFormatFilter(value) {
    state.formatFilter = ['PKG', 'FPKG'].includes(value) ? value : 'all';
    state.catalogPage = 1;
    document.querySelectorAll('[data-format]').forEach((control) => {
      const active = control.dataset.format === state.formatFilter;
      control.classList.toggle('selected', active); control.setAttribute('aria-pressed', String(active));
    });
    renderCatalog();
  }
  function showUnknownResources(value) {
    state.showUnknown = !!value;
    $('catalog-show-unknown').checked = state.showUnknown;
    $('variant-show-unknown').checked = state.showUnknown;
    if (state.showUnknown) { state.variantFormat = 'all'; setFormatFilter('all'); }
    else { state.catalogPage = 1; renderCatalog(); }
    state.variantPage = 1;
    if (state.variantGame && $('game-variants-dialog').open) renderVariants();
  }
  function renderCatalog() {
    const eligible = state.games.filter((game) => gameVariants(game, 'all').length);
    $('library-resource-count').textContent = String(eligible.length).padStart(2, '0');
    const terms = catalogSearchTerms(state.query);
    const allMatches = state.games.filter((game) => {
      const variants = gameVariants(game, 'all');
      return variants.length > 0 && catalogMatchesQuery(game, variants, terms);
    });
    const items = state.games.filter((game) => {
      const platformMatches = state.platform === 'all' || platformName(game) === state.platform;
      const variants = gameVariants(game);
      return platformMatches && variants.length > 0 && catalogMatchesQuery(game, variants, terms);
    });
    const hiddenMatches = terms.length ? allMatches.length - items.length : 0;
    const entries = items.reduce((sum, game) => sum + gameVariants(game).length, 0);
    const unknown = finite(state.catalogCounts.unknown) || 0;
    const unsupported = finite(state.catalogCounts.unsupported) || 0;
    $('catalog-result-count').textContent = `${items.length} 款游戏 · ${entries} 个版本 / 来源入口`;
    $('catalog-format-note').textContent = `全部格式会保留手动添加的待确认入口${terms.length ? '，搜索也包含匹配的待确认资源' : ''}；${unsupported} 个明确不支持的入口已隐藏${unknown ? `，${unknown} 个入口格式待确认` : ''}。格式标记依据来源标注，实际文件仍需核验。`;
    $('catalog-filter-feedback').hidden = hiddenMatches <= 0;
    $('catalog-filter-feedback').replaceChildren();
    if (hiddenMatches > 0) $('catalog-filter-feedback').append(el('span', '', `共找到 ${allMatches.length} 款匹配资源，${hiddenMatches} 款被当前平台或格式筛选隐藏。`), button('查看全部匹配资源', 'text-button', clearCatalogFilters, 'search'));
    const pages = Math.max(1, Math.ceil(items.length / RESOURCE_PAGE_SIZE));
    state.catalogPage = Math.max(1, Math.min(state.catalogPage, pages));
    $('catalog-pagination').hidden = pages <= 1;
    $('catalog-page-label').textContent = `第 ${state.catalogPage} / ${pages} 页 · 每页 ${RESOURCE_PAGE_SIZE} 项`;
    $('catalog-prev').disabled = state.catalogPage <= 1; $('catalog-next').disabled = state.catalogPage >= pages;
    if (!items.length) {
      const hasItems = state.catalog.length || state.games.length;
      empty($('catalog-grid'), hiddenMatches > 0 ? '匹配资源被当前筛选隐藏' : hasItems ? '没有符合当前条件的安装资源' : '还没有游戏资源', hiddenMatches > 0 ? '手动分享的平台或格式可能尚未确认。可保留关键词查看全部匹配资源。' : hasItems ? '尝试其他名称、分享地址或 Title ID，也可调整平台及格式筛选。' : '添加网盘分享、文件直链、磁力链接或种子文件。', 'library', hiddenMatches > 0 ? { text: '查看全部匹配资源', icon: 'search', run: clearCatalogFilters } : !hasItems ? { text: '添加游戏资源', icon: 'plus', run: openAddDialog } : unknown && !state.showUnknown ? { text: '显示待确认资源', icon: 'search', run: () => showUnknownResources(true) } : null);
      return;
    }
    const fragment = document.createDocumentFragment();
    const offset = (state.catalogPage - 1) * RESOURCE_PAGE_SIZE;
    items.slice(offset, offset + RESOURCE_PAGE_SIZE).forEach((item, index) => {
      const variants = gameVariants(item);
      const directBaidu = variants.length === 1 && (variants[0].provider ?? 'baidu') === 'baidu' && !variants[0].source_resolve_required;
      const openCard = () => (directBaidu ? openShare(variants[0]) : openVariants(item));
      const card = el('article', 'game-card');
      card.addEventListener('click', (event) => {
        if (event.target?.closest?.('button, a')) return;
        openCard();
      });
      const cover = el('div', 'game-cover');
      const src = safeCover(item.cover);
      const placeholder = () => { const existing = cover.querySelector('img'); if (existing) existing.remove(); cover.append(el('span', 'cover-placeholder', platformName(item) === 'PS4' ? '04' : '05')); };
      if (src) {
        const img = el('img');
        img.src = src;
        img.alt = `${item.title || '游戏'}封面`;
        img.loading = 'lazy';
        img.addEventListener('error', placeholder, { once: true });
        cover.append(img);
      } else placeholder();
      const topBar = el('div', 'cover-top-bar');
      topBar.append(el('span', `platform-badge${platformName(item) === 'PS5' ? ' is-ps5' : ''}`, platformName(item)));
      const hoverCta = el('div', 'cover-hover-cta');
      hoverCta.append(el('span', 'cover-cta-pill', directBaidu ? '直进网盘选包 →' : `选择版本 (${variants.length}) →`));
      if (directBaidu) {
        const detailBtn = el('button', 'cover-detail-btn', '详情');
        detailBtn.type = 'button';
        detailBtn.addEventListener('click', (event) => { event.stopPropagation(); openVariants(item); });
        hoverCta.append(detailBtn);
      }
      cover.append(topBar, hoverCta);
      const body = el('div', 'game-body');
      body.append(el('h2', 'game-card-title', item.title || '未命名资源'));
      const formats = el('div', 'game-package-formats'); addFormatBadges(formats, item); formats.append(el('span', 'format-evidence-caption', '来源标注')); body.append(formats);
      const titleIds = Array.isArray(item.title_ids) ? item.title_ids : [];
      body.append(el('p', 'game-title-id', titleIds.length === 1 ? titleIds[0] : titleIds.length > 1 ? `${titleIds.length} 个版本编号 · 选择入口查看` : '版本编号以入口及安装包为准'));
      const sourceNames = Array.isArray(item.source_names) ? item.source_names.filter(Boolean) : [];
      body.append(el('p', 'game-description grouped-description', `${variants.length} 个可选入口${sourceNames.length ? ` · ${sourceNames.join(' / ')}` : ''}`));
      const meta = el('div', 'game-meta');
      for (const name of new Set(variants.map(channelName))) meta.append(el('span', 'tag', name));
      body.append(meta);
      const actions = el('div', 'game-actions');
      const browse = button(directBaidu ? '直进网盘选包' : `选择版本 · ${variants.length} 个入口`, '', openCard);
      browse.append(icon('arrow-right'));
      browse.setAttribute('aria-label', directBaidu ? `直接浏览 ${item.title || '游戏'} 的网盘安装包` : `选择 ${item.title || '游戏'} 的版本与安装格式，共 ${variants.length} 个入口`);
      actions.append(browse);
      body.append(actions); card.append(cover, body); fragment.append(card);
    });
    $('catalog-grid').replaceChildren(fragment);
  }

  function openVariants(game) {
    state.variantGame = game; state.variantFormat = state.formatFilter; state.variantPage = 1;
    $('game-variants-title').textContent = game.title || '选择游戏版本';
    $('variant-show-unknown').checked = state.showUnknown;
    renderVariants(); $('game-variants-dialog').showModal();
  }
  function renderVariants() {
    const game = state.variantGame;
    if (!game) return;
    const variants = gameVariants(game, state.variantFormat);
    const unknown = finite(game.unknown_count) || 0;
    const unsupported = finite(game.unsupported_count) || 0;
    $('game-variants-summary').textContent = `${platformName(game)} · ${(game.variants || []).length} 个来源入口，按版本和格式选择。`;
    $('game-variants-note').textContent = `显示 ${variants.length} 个入口${unknown ? ` · ${unknown} 个格式待确认` : ''}${unsupported ? ` · 已隐藏 ${unsupported} 个不支持入口` : ''}。手动分享及搜索匹配的待确认入口会保留，实际安装格式需浏览文件确认。`;
    document.querySelectorAll('[data-variant-format]').forEach((control) => {
      const active = control.dataset.variantFormat === state.variantFormat;
      control.classList.toggle('selected', active); control.setAttribute('aria-pressed', String(active));
    });
    const list = $('game-variants-list'); list.replaceChildren();
    const pages = Math.max(1, Math.ceil(variants.length / RESOURCE_PAGE_SIZE));
    state.variantPage = Math.max(1, Math.min(state.variantPage, pages));
    $('variant-pagination').hidden = pages <= 1;
    $('variant-page-label').textContent = `第 ${state.variantPage} / ${pages} 页 · ${variants.length} 个入口`;
    $('variant-prev').disabled = state.variantPage <= 1; $('variant-next').disabled = state.variantPage >= pages;
    if (!variants.length) { empty(list, '此筛选下没有安装入口', '尝试其他安装格式，或显示待确认入口后检查网盘实际文件。', 'package'); return; }
    const offset = (state.variantPage - 1) * RESOURCE_PAGE_SIZE;
    for (const variant of variants.slice(offset, offset + RESOURCE_PAGE_SIZE)) {
      const row = el('article', `game-variant${variant.format_status === 'unknown' ? ' unconfirmed' : ''}`);
      const main = el('div', 'variant-main'); const badges = el('div', 'variant-format-badges'); addFormatBadges(badges, variant); badges.append(el('span', 'format-evidence-caption', '来源标注')); main.append(badges);
      main.append(el('h3', 'variant-title', variant.variant_label || variant.format_label || '资源入口 · 版本待确认'));
      const details = el('div', 'variant-details');
      const sourceNames = [...new Set((variant.sources || []).map((source) => source.name).filter(Boolean))];
      details.append(el('span', 'tag', channelName(variant)), el('span', '', sourceNames.length ? sourceNames.join(' / ') : variant.source_name || '手动分享'));
      details.append(el('span', 'mono', variant.variant_title_id ? `编号 ${variant.variant_title_id}` : '编号待安装包确认'));
      main.append(details);
      const baidu = (variant.provider ?? 'baidu') === 'baidu';
      const delivery = variant.source_resolve_required ? '获取下载入口会使用本站账号的正常下载配额；同步资源列表不消耗配额。' : baidu ? (variant.delivery === 'archive' ? '压缩包 / 分卷 · 下载到 NAS 后解压安装包' : '进入百度网盘选择安装包或压缩分卷') : variant.share_pwd ? `提取码 ${variant.share_pwd}` : '';
      if (delivery) main.append(el('p', 'variant-delivery', delivery));
      if (variant.format_note) main.append(el('p', 'variant-format-note', variant.format_note));
      const actions = el('div', 'variant-actions');
      if (baidu) {
        actions.append(button('浏览安装包', 'primary', () => { $('game-variants-dialog').close(); openShare(variant); }, 'arrow-right'));
      } else {
        appendResourceAction(actions, variant);
      }
      const sources = variant.sources?.length ? variant.sources : [{ url: variant.source_url, name: variant.source_name }];
      const seenUrls = new Set();
      for (const source of sources) {
        const href = safeUrl(source.url);
        if (!href || seenUrls.has(href)) continue;
        seenUrls.add(href);
        const link = el('a', 'variant-source-link', sources.length > 1 ? source.name || '查看来源' : '查看来源');
        link.href = href; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.append(icon('external')); actions.append(link);
      }
      row.append(main, actions); list.append(row);
    }
  }

  function channelName(item) {
    return ({ baidu: '百度网盘', quark: '夸克网盘', '115': '115 网盘', direct: '文件直链', magnet: '磁力链接', torrent: 'BT 种子', source: '站点下载入口' })[item.provider ?? 'baidu'] || '资源链接';
  }
  function appendResourceAction(actions, item) {
    if (item.source_resolve_required || item.provider === 'source') {
      const resolve = button('获取下载入口', 'primary', () => resolveSourceResource(item, resolve), 'lock');
      resolve.disabled = state.sourceResolving.has(String(item.id));
      actions.append(resolve); return;
    }
    if (item.provider === 'torrent' && /^\/api\/catalog\/torrents\/[a-f0-9]{64}$/.test(item.share_url)) {
      const download = button('保存种子文件', 'primary', async () => {
        setBusy(download, true, '正在读取…');
        try {
          const blob = await api(item.share_url, { asFile: true });
          const url = URL.createObjectURL(blob), link = el('a');
          link.href = url; link.download = item.torrent_filename || 'resource.torrent'; link.click();
          setTimeout(() => URL.revokeObjectURL(url), 30000);
        } catch (error) { toast(errorText(error), true); }
        finally { setBusy(download, false); }
      }, 'download');
      actions.append(download); return;
    }
    let href = safeUrl(item.share_url);
    if (item.provider === 'magnet') {
      try {
        const url = new URL(item.share_url);
        if (url.protocol === 'magnet:' && url.searchParams.getAll('xt').some(xt => /^urn:bt(?:ih|mh):/i.test(xt))) href = url.href;
      } catch (_) { return; }
    }
    if (!href) return;
    const labels = { magnet: '打开磁力链接', torrent: '获取种子文件', direct: '打开文件直链' };
    const link = el('a', 'button primary', labels[item.provider] || `打开${channelName(item)}`);
    link.href = href; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.append(icon('external')); actions.append(link);
  }
  function updateResourceInput() {
    const local = $('resource-input-kind').value === 'torrent';
    $('resource-link-fields').hidden = local; $('resource-file-field').hidden = !local;
    $('resource-share').disabled = local; $('resource-password').disabled = local; $('resource-file').disabled = !local;
  }
  function openAddDialog() {
    $('add-resource-form').reset();
    updateResourceInput();
    showError('add-error', '');
    $('add-dialog').showModal();
    $('resource-title').focus();
  }
  async function addResource(event) {
    event.preventDefault();
    const submit = $('add-submit-button');
    if (submit.disabled) return;
    const local = $('resource-input-kind').value === 'torrent';
    setBusy(submit, true, '正在添加…'); showError('add-error', '');
    try {
      const body = { title: $('resource-title').value.trim(), source_url: $('resource-source').value.trim() };
      if (local) {
        const file = $('resource-file').files[0];
        if (!file || file.size > 8 * 1024 * 1024) throw new Error('请选择最大 8 MiB 的 .torrent 文件。');
        body.filename = file.name;
        body.content = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(String(reader.result).split(',')[1]);
          reader.onerror = () => reject(new Error('无法读取所选文件'));
          reader.readAsDataURL(file);
        });
      } else {
        body.share_url = $('resource-share').value.trim(); body.share_pwd = $('resource-password').value.trim();
      }
      const saved = await api(local ? '/api/catalog/torrents' : '/api/catalog', { method: 'POST', body });
      $('add-dialog').close();
      await loadCatalog();
      if (state.catalog.find((item) => item.id === saved.id)?.format_status === 'unknown') showUnknownResources(true);
      toast('已添加到资源库');
    } catch (error) { showError('add-error', errorText(error)); }
    finally { setBusy(submit, false); }
  }

  function syncCloudLibraryChannelUI() {
    const channel = state.libraryChannel || (state.settings?.download_backend === 'fnos' ? 'fnos' : 'bdpan');
    const fnosBtn = $('cloud-channel-fnos');
    const bdpanBtn = $('cloud-channel-bdpan');
    fnosBtn.classList.toggle('selected', channel === 'fnos');
    fnosBtn.setAttribute('aria-pressed', String(channel === 'fnos'));
    bdpanBtn.classList.toggle('selected', channel === 'bdpan');
    bdpanBtn.setAttribute('aria-pressed', String(channel === 'bdpan'));
    $('cloud-library-channel').value = channel;

    const fnosUser = $('cloud-channel-fnos-user');
    if (state.fnosAccount?.username) {
      fnosUser.textContent = state.fnosAccount.username;
      fnosUser.className = 'tag verified';
    } else if (state.fnosAccount?.configured === false) {
      fnosUser.textContent = '未配置';
      fnosUser.className = 'tag';
    } else {
      fnosUser.textContent = '读取根目录';
      fnosUser.className = 'tag';
    }

    const bdpanUser = $('cloud-channel-bdpan-user');
    if (state.cloudAccount?.username) {
      bdpanUser.textContent = state.cloudAccount.username;
      bdpanUser.className = 'tag verified';
    } else if (state.cloudAccount?.auth_state === 'not_authorized') {
      bdpanUser.textContent = '尚未授权';
      bdpanUser.className = 'tag';
    } else {
      bdpanUser.textContent = '应用专用目录';
      bdpanUser.className = 'tag';
    }

    const tip = $('cloud-library-path-tip');
    tip.hidden = false;
    tip.classList.toggle('is-bdpan', channel === 'bdpan');
    $('cloud-library-path-tip-text').textContent = channel === 'bdpan'
      ? '百度官方 CLI 受应用目录沙箱限制，仅可读取网盘里的 /我的应用数据/bdpan/PS5（接口路径 /apps/bdpan/PS5），无法读取网盘根目录 /PS5。若资源放在 /PS5，请在百度网盘内「移动」到 /我的应用数据/bdpan/PS5（秒移不占额外空间）后刷新。'
      : '当前读取飞牛百度账号的网盘根目录 /PS5。如需查看百度 CLI 授权账号的资源，请点击右侧「百度 CLI 账号」切换。';
  }

  function prefetchCloudLibraryAccounts() {
    if (!state.authenticated || state.cloudLoading || (state.cloudAccount && state.fnosAccount)) return;
    const session = state.sessionSeq;
    const fetchOne = async (path, assign) => {
      try {
        const result = await api(path, { timeout: 15000, lockOnUnauthorized: false });
        if (!state.authenticated || state.sessionSeq !== session) return;
        assign(result);
        syncCloudLibraryChannelUI();
      } catch (_) { /* Non-blocking badge enrichment only. */ }
    };
    if (!state.cloudAccount) void fetchOne('/api/cloud/accounts', (data) => {
      const account = Array.isArray(data?.items) ? data.items.find((item) => item?.id === 'baidu') || data.items[0] : null;
      if (account) state.cloudAccount = account;
    });
    if (!state.fnosAccount) void fetchOne('/api/cloud/fnos', (data) => {
      if (data && typeof data === 'object') state.fnosAccount = data;
    });
  }

  function selectCloudLibraryChannel(channel) {
    if (channel !== 'fnos' && channel !== 'bdpan') return;
    state.libraryChannel = channel;
    syncCloudLibraryChannelUI();
    browseCloudLibrary('/', 1);
  }

  function selectLibraryCategory(category) {
    const cloud = category === 'cloud';
    state.libraryCategory = category;
    state.libraryReadSeq += 1;
    $('library-sites').hidden = cloud;
    $('library-cloud').hidden = !cloud;
    $('add-resource-button').hidden = cloud;
    $('remote-search-button').hidden = cloud;
    document.querySelectorAll('[data-library-category]').forEach((button) => {
      const active = button.dataset.libraryCategory === category;
      button.classList.toggle('selected', active);
      button.setAttribute('aria-pressed', String(active));
    });
    if (cloud) {
      if (!state.libraryChannel) {
        state.libraryChannel = state.settings?.download_backend === 'fnos' ? 'fnos' : 'bdpan';
        state.libraryPath = '/'; state.libraryPage = 1;
      }
      syncCloudLibraryChannelUI();
      prefetchCloudLibraryAccounts();
      browseCloudLibrary(state.libraryPath, state.libraryPage);
    }
  }

  async function browseCloudLibrary(path = '/', page = 1) {
    const channel = state.libraryChannel;
    const seq = ++state.libraryReadSeq;
    const target = $('cloud-library-files');
    state.libraryPath = path; state.libraryPage = page;
    const crumbs = $('cloud-library-breadcrumbs');
    crumbs.replaceChildren();
    let dir = '';
    const rootCrumb = channel === 'bdpan' ? 'bdpan/PS5' : 'PS5';
    for (const part of [rootCrumb, ...path.split('/').filter(Boolean)]) {
      if (crumbs.childElementCount) { dir += '/' + part; crumbs.append(icon('chevron-right')); }
      const parent = dir || '/';
      crumbs.append(button(part, 'text-button', () => browseCloudLibrary(parent, 1)));
    }
    $('cloud-library-root').textContent = channel === 'bdpan'
      ? '正在读取百度 CLI 账号目录 /我的应用数据/bdpan/PS5…'
      : '正在读取飞牛百度账号目录 /PS5…';
    $('cloud-library-pages').hidden = true;
    loading(target, '正在读取目录…');
    try {
      const query = new URLSearchParams({ channel, path, page: String(page) });
      const result = await api(`/api/cloud/library?${query}`, { timeout: 60000, lockOnUnauthorized: false });
      if (state.libraryReadSeq !== seq || !state.authenticated) return;
      if (result.channel !== channel || !Array.isArray(result.items) || !Array.isArray(result.archives)) throw new Error('网盘返回的目录信息不完整。');
      $('cloud-library-root').textContent = channel === 'bdpan'
        ? '百度网盘可见路径 /我的应用数据/bdpan/PS5（CLI 路径 /apps/bdpan/PS5）'
        : `百度网盘根目录 ${result.root}`;
      if (!result.items.length && !result.archives.length) {
        if (channel === 'bdpan' && path === '/') {
          empty(target, '未在 /我的应用数据/bdpan/PS5 中找到资源', '百度 CLI 受应用权限限制，无法读取网盘根目录 /PS5。请在百度网盘客户端将 /PS5 中的游戏移动到 /我的应用数据/bdpan/PS5 后点击“刷新”。', 'folder', { text: '刷新目录', icon: 'refresh', run: () => browseCloudLibrary('/', 1) });
        } else {
          empty(target, '这个文件夹是空的', '在所选网盘的此目录放入 PKG / FPKG 或压缩包后，点击“刷新”。', 'folder');
        }
      } else {
        renderFiles(result.items, result.archives, { target, select: confirmCloudLibraryFile, openFolder: browseCloudLibrary });
      }
      $('cloud-library-pages').hidden = page <= 1 && !result.has_more;
      $('cloud-library-prev').disabled = page <= 1;
      $('cloud-library-next').disabled = !result.has_more;
      $('cloud-library-page-label').textContent = `第 ${page} 页`;
    } catch (error) {
      if (state.libraryReadSeq !== seq || !state.authenticated) return;
      const detail = errorText(error);
      $('cloud-library-root').textContent = channel === 'bdpan'
        ? '百度 CLI 对应路径：/我的应用数据/bdpan/PS5（接口路径 /apps/bdpan/PS5）'
        : '请在“网盘管理”中检查所选账号的授权与 /PS5 目录。';
      const hint = channel === 'bdpan' && detail.includes('/apps/bdpan/PS5')
        ? `${detail}（在百度网盘网页 / App 中显示为 /我的应用数据/bdpan/PS5；CLI 无法直接读取根目录 /PS5，可先在网盘内创建或将游戏移入该目录。）`
        : detail;
      empty(target, '无法读取网盘目录', hint, 'cloud', { text: '重试', icon: 'refresh', run: () => browseCloudLibrary(path, page) });
    }
  }

  function confirmCloudLibraryFile(file) {
    if (!selectionSupported(file) || state.librarySubmitting) return;
    const channel = state.libraryChannel;
    state.librarySelection = { file, channel };
    const archive = file.archive_group;
    const account = channel === 'fnos' ? '飞牛百度账号' : '百度 CLI 账号';
    $('cloud-library-filename').textContent = archive?.name || file.name;
    $('cloud-library-detail').textContent = `${account} · ${archive ? `${archive.files_count} 卷 · ` : ''}${bytes(archive?.total_bytes ?? file.size)}`;
    $('cloud-library-password-field').hidden = !archive;
    $('cloud-library-password').value = '';
    showError('cloud-library-error', '');
    $('cloud-library-dialog').showModal();
  }

  async function submitCloudLibraryFile(mode) {
    const selection = state.librarySelection;
    if (!selection || state.librarySubmitting) return;
    const { channel, file } = selection;
    const key = JSON.stringify([channel, file.path, file.fs_id]);
    const body = { channel, path: file.path, fs_id: file.fs_id, mode };
    if (file.archive_group) body.archive_password = $('cloud-library-password').value;
    const signature = JSON.stringify(body);
    const pending = state.libraryRequests.get(key);
    if (pending && pending.signature !== signature) {
      showError('cloud-library-error', '上次提交结果待确认。请用原下载方式和解压密码重试。'); return;
    }
    state.librarySubmitting = true;
    const dialog = $('cloud-library-dialog');
    const controls = dialog.querySelectorAll('button, input');
    controls.forEach((control) => { control.disabled = true; });
    showError('cloud-library-error', '');
    try {
      const request = pending || { id: newRequestId(), signature };
      state.libraryRequests.set(key, request);
      const result = await api('/api/cloud/library/jobs', { method: 'POST', body: { ...body, request_id: request.id }, timeout: 60000, lockOnUnauthorized: false });
      if (selection !== state.librarySelection) return;
      if (!result?.id) throw new Error('未收到任务确认，请在此重试。');
      state.libraryRequests.delete(key);
      dialog.close(); showPage('jobs'); toast('网盘文件已加入下载任务');
      void loadJobs(true).catch((error) => toast(errorText(error), true));
    } catch (error) {
      if (selection !== state.librarySelection) return;
      if (error.httpStatus >= 400 && error.httpStatus < 500 && error.httpStatus !== 409) state.libraryRequests.delete(key);
      showError('cloud-library-error', errorText(error));
    } finally {
      state.librarySubmitting = false;
      controls.forEach((control) => { control.disabled = false; });
    }
  }

  const SHARE_MAX_AUTO_EXPAND = 6;
  const SHARE_MAX_MANUAL_EXPAND = 12;
  const SHARE_MAX_TREE_DEPTH = 4;
  const SHARE_SCAN_CONCURRENCY = 2;

  function normalizeShareDir(path) {
    const value = String(path || '/').trim().replace(/\/+$/, '');
    return value || '/';
  }
  function folderDisplayName(path) {
    const clean = normalizeShareDir(path);
    if (clean === '/') return '分享根目录';
    return clean.split('/').filter(Boolean).pop() || clean;
  }
  function relativeShareDir(filePath, basePath) {
    const cleanFile = String(filePath || '');
    const slash = cleanFile.lastIndexOf('/');
    const parent = slash > 0 ? cleanFile.slice(0, slash) : '/';
    const base = normalizeShareDir(basePath);
    const parentKey = normalizeShareDir(parent);
    if (parentKey === base) return '当前目录';
    if (base !== '/' && parentKey.startsWith(`${base}/`)) return parentKey.slice(base.length + 1);
    return parentKey.replace(/^\//, '') || '分享根目录';
  }
  function entrySelectableFiles(entry) {
    if (!entry) return [];
    const results = [];
    for (const group of Array.isArray(entry.archives) ? entry.archives : []) {
      if (group.complete === true && group.first_file) results.push({ ...group.first_file, archive_group: group });
    }
    for (const file of Array.isArray(entry.items) ? entry.items : []) {
      if (isSupported(file)) results.push(file);
    }
    return results;
  }
  function countSelectedUnderPath(share, dirPath) {
    const selections = shareSelections(share);
    if (!selections.size) return 0;
    const key = normalizeShareDir(dirPath);
    const prefix = key === '/' ? '/' : `${key}/`;
    let count = 0;
    for (const entry of selections.values()) {
      const p = String(entry.file?.path || '');
      if (p === key || p.startsWith(prefix)) count += 1;
    }
    return count;
  }
  function matchesShareFilter(query, ...values) {
    if (!query) return true;
    const needle = query.toLowerCase();
    return values.some((value) => String(value || '').toLowerCase().includes(needle));
  }
  function stopShareScan(share = state.share) {
    if (!share) return;
    share.scanSeq = (share.scanSeq || 0) + 1;
    share.scanActive = false;
    share.scanMessage = '';
    if (share.loadingDirs instanceof Set) share.loadingDirs.clear();
    updateShareBrowserToolbar(share);
  }
  function updateShareBrowserToolbar(share = state.share) {
    const toolbar = $('share-browser-toolbar');
    const scanBar = $('share-scan-status');
    if (!share?.treeEnabled) {
      toolbar.hidden = true;
      scanBar.hidden = true;
      return;
    }
    toolbar.hidden = false;
    const isTree = share.viewMode !== 'grouped';
    $('share-view-tree').classList.toggle('selected', isTree);
    $('share-view-tree').setAttribute('aria-pressed', String(isTree));
    $('share-view-grouped').classList.toggle('selected', !isTree);
    $('share-view-grouped').setAttribute('aria-pressed', String(!isTree));

    const rootEntry = share.currentEntry;
    const directDirs = (rootEntry?.items || []).filter((item) => item.is_dir);
    const uncachedDirect = directDirs.filter((dir) => !share.cache.has(normalizeShareDir(dir.path)));
    const collapsedDirect = directDirs.filter((dir) => !share.expanded.has(normalizeShareDir(dir.path)));
    const expandButton = $('share-expand-all');
    if (share.scanActive) {
      expandButton.hidden = true;
    } else if (uncachedDirect.length > 0) {
      expandButton.hidden = false;
      expandButton.textContent = uncachedDirect.length > SHARE_MAX_MANUAL_EXPAND
        ? `展开前 ${SHARE_MAX_MANUAL_EXPAND} 个子目录`
        : `展开子目录 (${uncachedDirect.length})`;
    } else if (isTree && collapsedDirect.length > 0) {
      expandButton.hidden = false;
      expandButton.textContent = `展开子目录 (${collapsedDirect.length})`;
    } else {
      expandButton.hidden = true;
    }
    $('share-collapse-all').hidden = !isTree || !share.expanded.size;
    scanBar.hidden = !share.scanActive;
    $('share-scan-text').textContent = share.scanMessage || `正在展开子目录 (${share.scanDone || 0}/${share.scanTotal || 0})…`;
  }
  function setShareViewMode(mode) {
    const share = state.share;
    if (!share?.treeEnabled || !['tree', 'grouped'].includes(mode)) return;
    share.viewMode = mode;
    renderShareView(share);
  }
  function collapseAllShareFolders() {
    const share = state.share;
    if (!share?.treeEnabled) return;
    stopShareScan(share);
    share.expanded.clear();
    renderShareView(share);
  }
  function expandAllShareFolders() {
    const share = state.share;
    if (!share?.treeEnabled || !share.currentEntry) return;
    const directDirs = (share.currentEntry.items || []).filter((item) => item.is_dir);
    const targets = directDirs.filter((dir) => !share.cache.has(normalizeShareDir(dir.path)) || !share.expanded.has(normalizeShareDir(dir.path)))
      .slice(0, SHARE_MAX_MANUAL_EXPAND)
      .map((dir) => dir.path);
    if (!targets.length) return;
    void expandShareFolders(share, targets, { auto: false });
  }
  function toggleBatchSelect(files) {
    if (state.submittingJob || state.share?.planAttempt?.uncertain || !state.share) return;
    const selectable = files.filter(selectionSupported);
    if (!selectable.length) return;
    const selected = shareSelections();
    const allSelected = selectable.every((file) => selected.has(selectionKey(file)));
    for (const file of selectable) {
      const key = selectionKey(file);
      if (allSelected) selected.delete(key);
      else if (!selected.has(key)) selected.set(key, { key, file, role: inferComponentRole(file), attempt: null });
    }
    showError('job-submit-error', '');
    updateSelection();
  }
  async function fetchSharePage(share, path, page = 1, { force = false } = {}) {
    const key = path !== undefined ? normalizeShareDir(path) : null;
    if (!force && page === 1 && key && share.cache instanceof Map && share.cache.has(key)) {
      return share.cache.get(key);
    }
    const body = { share_url: share.item.share_url, share_pwd: share.item.share_pwd || '', page };
    if (path !== undefined) body.path = path;
    const data = await api('/api/share/browse', { method: 'POST', body, timeout: 60000 });
    const resolvedPath = data.path ?? path ?? '/';
    const entry = {
      path: resolvedPath,
      items: Array.isArray(data.items) ? data.items : [],
      archives: Array.isArray(data.archives) ? data.archives : [],
      page: finite(data.page) || page,
      hasMore: data.has_more === true,
    };
    if (entry.page === 1 && share.cache instanceof Map) {
      share.cache.set(normalizeShareDir(resolvedPath), entry);
    }
    return entry;
  }
  async function expandShareFolders(share, paths, { auto = false } = {}) {
    if (!share?.treeEnabled || state.share !== share || !$('share-dialog').open) return;
    const uniquePaths = [];
    const seen = new Set();
    for (const rawPath of paths) {
      const key = normalizeShareDir(rawPath);
      if (seen.has(key)) continue;
      seen.add(key);
      share.expanded.add(key);
      if (!share.cache.has(key)) uniquePaths.push({ path: rawPath, key });
    }
    renderShareView(share);
    if (!uniquePaths.length) return;

    const myScanSeq = ++share.scanSeq;
    const myBrowseSeq = state.browseSeq;
    const queue = [...uniquePaths];
    share.scanActive = true;
    share.scanDone = 0;
    share.scanTotal = queue.length;
    share.scanMessage = `正在展开 ${queue.length} 个子目录…`;
    updateShareBrowserToolbar(share);

    const active = () => state.share === share && share.scanSeq === myScanSeq && state.browseSeq === myBrowseSeq && $('share-dialog').open && !state.submittingJob;

    const worker = async () => {
      while (queue.length && active()) {
        const next = queue.shift();
        if (!next || share.cache.has(next.key)) {
          share.scanDone += 1;
          continue;
        }
        share.loadingDirs.add(next.key);
        share.dirErrors.delete(next.key);
        share.scanMessage = `正在展开「${folderDisplayName(next.path)}」(${share.scanDone + 1}/${share.scanTotal})…`;
        renderShareView(share);
        try {
          const entry = await fetchSharePage(share, next.path, 1, { force: true });
          if (!active()) return;
          // If an auto-expanded component folder is itself a 1-folder wrapper, expand one extra hop within budget.
          if (auto && !next.nested && !entry.hasMore && !entry.archives.length && entry.items.length === 1 && entry.items[0].is_dir && share.scanTotal < SHARE_MAX_AUTO_EXPAND + 2) {
            const innerPath = entry.items[0].path;
            const innerKey = normalizeShareDir(innerPath);
            share.expanded.add(innerKey);
            if (!share.cache.has(innerKey)) {
              queue.push({ path: innerPath, key: innerKey, nested: true });
              share.scanTotal += 1;
            }
          }
        } catch (error) {
          if (!active()) return;
          share.dirErrors.set(next.key, errorText(error));
        } finally {
          share.loadingDirs.delete(next.key);
          share.scanDone += 1;
          if (active()) renderShareView(share);
        }
      }
    };

    const workerCount = Math.min(SHARE_SCAN_CONCURRENCY, queue.length);
    await Promise.all(Array.from({ length: workerCount }, () => worker()));
    if (state.share === share && share.scanSeq === myScanSeq) {
      share.scanActive = false;
      share.scanMessage = '';
      renderShareView(share);
    }
  }
  function maybeAutoExpandShare(share, entry) {
    if (!share?.treeEnabled || !entry || entry.page !== 1) return;
    const dirs = entry.items.filter((item) => item.is_dir);
    if (!dirs.length) return;
    const roleDirs = dirs.filter((dir) => inferComponentRole(dir) !== 'unknown');
    let targets = [];
    if (dirs.length <= 4) targets = dirs;
    else if (roleDirs.length > 0) targets = roleDirs.slice(0, SHARE_MAX_AUTO_EXPAND);
    if (!targets.length) return;
    void expandShareFolders(share, targets.map((dir) => dir.path), { auto: true });
  }
  function toggleShareFolder(share, dirPath) {
    if (!share?.treeEnabled || state.share !== share) return;
    const key = normalizeShareDir(dirPath);
    if (share.expanded.has(key)) {
      share.expanded.delete(key);
      renderShareView(share);
      return;
    }
    share.expanded.add(key);
    if (share.cache.has(key)) {
      renderShareView(share);
      return;
    }
    void expandShareFolders(share, [dirPath], { auto: false });
  }

  function openShare(item) {
    if (state.submittingJob) { toast('正在提交已选任务，请稍候。'); return; }
    if (state.share?.planAttempt?.uncertain) {
      $('share-dialog').showModal(); updateSelection();
      showError('job-submit-error', '上次安装计划的提交结果尚未确认。请先用原下载方式重试确认，已选内容已保留。'); return;
    }
    state.browseSeq += 1;
    state.share = {
      item, selections: new Map(), path: '', rootPath: null, page: 1, hasMore: false, loading: false,
      treeEnabled: true, viewMode: 'tree', filterQuery: '', currentEntry: null,
      cache: new Map(), expanded: new Set(), loadingDirs: new Set(), dirErrors: new Map(),
      scanActive: false, scanDone: 0, scanTotal: 0, scanSeq: 0, scanMessage: '',
    };
    $('share-game-title').textContent = item.title || '游戏资源';
    if (item.variant_label) $('share-game-title').append(el('span', 'share-variant-label', item.variant_label));
    if (item.format_status) {
      const formats = el('span', 'share-source-formats'); addFormatBadges(formats, item, true);
      formats.append(el('span', 'format-evidence-caption', '来源标注 · 以实际文件为准')); $('share-game-title').append(formats);
    }
    $('share-password-label').textContent = item.share_pwd ? `提取码 ${item.share_pwd}` : '未设置提取码';
    $('share-copy-password').hidden = !item.share_pwd;
    const href = safeUrl(item.share_url);
    $('share-external-link').hidden = !href;
    if (href) $('share-external-link').href = href; else $('share-external-link').removeAttribute('href');
    $('drawer-retention-note').textContent = retainText(state.settings?.retain_hours ?? 24);
    $('archive-password').value = '';
    $('share-file-filter').value = '';
    showError('share-error', ''); showError('job-submit-error', '');
    updateShareBrowserToolbar(state.share);
    updateSelection();
    $('share-dialog').showModal();
    browseShare(undefined, 1, { autoDrill: true });
  }
  async function browseShare(path, page = 1, { autoDrill = false, force = false } = {}) {
    const share = state.share;
    if (!share || share.loading || state.submittingJob) return;
    const seq = ++state.browseSeq;
    stopShareScan(share);
    share.loading = true;
    share.filterQuery = '';
    $('share-file-filter').value = '';
    updateSelection();
    showError('share-error', ''); showError('job-submit-error', '');
    const cachedHit = !force && page === 1 && path !== undefined && share.cache instanceof Map && share.cache.has(normalizeShareDir(path));
    if (!cachedHit) loading($('share-file-list'), '正在读取网盘文件…');
    $('file-prev-page').disabled = true; $('file-next-page').disabled = true;
    try {
      let entry = await fetchSharePage(share, path, page, { force });
      if (state.share !== share || state.browseSeq !== seq || !$('share-dialog').open) return;
      if (share.rootPath === null) share.rootPath = entry.path;
      // Automatically step through up to 2 single-folder wrappers when opening a share root.
      let drilled = 0;
      while (autoDrill && drilled < 2 && !entry.hasMore && !entry.archives.length && entry.items.length === 1 && entry.items[0].is_dir) {
        drilled += 1;
        entry = await fetchSharePage(share, entry.items[0].path, 1, { force });
        if (state.share !== share || state.browseSeq !== seq || !$('share-dialog').open) return;
      }
      share.path = entry.path;
      share.page = entry.page;
      share.hasMore = entry.hasMore;
      share.currentEntry = entry;
      renderBreadcrumbs();
      if (share.treeEnabled) renderShareView(share);
      else renderFiles(entry.items, entry.archives);
      $('file-page-label').textContent = `第 ${share.page} 页`;
      $('file-prev-page').disabled = share.page <= 1;
      $('file-next-page').disabled = !share.hasMore;
      if (share.treeEnabled && share.page === 1) maybeAutoExpandShare(share, entry);
    } catch (error) {
      if (state.share !== share || state.browseSeq !== seq) return;
      showError('share-error', errorText(error));
      empty($('share-file-list'), '文件列表暂不可用', '可稍后重试，或在网盘分享页确认提取码与文件状态。', 'cloud', { text: '重试', icon: 'refresh', run: () => browseShare(path, page, { autoDrill, force: true }) });
    } finally { if (state.share === share) { share.loading = false; updateSelection(); } }
  }
  function renderBreadcrumbs() {
    const share = state.share;
    const root = String(share.rootPath || '/').replace(/\/$/, '');
    const current = String(share.path || '/').replace(/\/$/, '');
    const nav = $('share-breadcrumbs');
    nav.replaceChildren();
    const crumb = (label, path) => {
      if (nav.childElementCount) nav.append(icon('chevron-right'));
      const b = el('button', '', label); b.type = 'button'; b.addEventListener('click', () => browseShare(path, 1)); nav.append(b);
    };
    crumb('分享根目录', share.rootPath || '/');
    const relative = root && current.startsWith(`${root}/`) ? current.slice(root.length + 1) : !root ? current.replace(/^\//, '') : '';
    let accumulated = root;
    relative.split('/').filter(Boolean).forEach((part) => { accumulated += `/${part}`; crumb(part, accumulated); });
    if (!relative && current !== root && current) crumb(current.split('/').pop() || '当前目录', current);
  }
  function isSupported(file) { return !file.is_dir && file.supported === true && /\.(pkg|fpkg)$/i.test(String(file.name || '')); }
  function isArchiveSelection(file) { return !!file?.archive_group; }
  function selectionSupported(file) {
    return !!file && (isArchiveSelection(file) ? file.archive_group.complete === true && !!file.archive_group.first_file : isSupported(file));
  }
  function selectionKey(file) {
    return `${isArchiveSelection(file) ? 'archive' : 'file'}:${String(file.fs_id || file.path || file.name)}`;
  }
  function shareSelections(share = state.share) {
    if (!share) return new Map();
    if (!(share.selections instanceof Map)) share.selections = new Map();
    return share.selections;
  }
  const COMPONENT_ROLES = { base: '游戏本体', update: '升级补丁', dlc: 'DLC', unknown: '待确认类型' };
  const COMPONENT_ORDER = { base: 0, update: 1, dlc: 2, unknown: 3 };
  function componentRole(value) { return Object.hasOwn(COMPONENT_ROLES, value) ? value : 'unknown'; }
  function inferComponentRole(file) {
    const parts = String(file.path || file.name || '').split(/[\\/]/).reverse();
    for (const part of parts) {
      if (/(?:(?:^|[^a-zA-Z])dlc(?=$|[^a-zA-Z])|追加内容|附加内容|扩展包|扩展内容|资料片)/i.test(part)) return 'dlc';
      if (/(?:补丁|升级|更新|(?:^|[^a-zA-Z])(?:update|patch)(?=$|[^a-zA-Z]))/i.test(part)) return 'update';
      if (/(?:本体|主体|基础游戏|(?:^|[^a-zA-Z])(?:base|main game)(?=$|[^a-zA-Z]))/i.test(part)) return 'base';
    }
    return 'unknown';
  }
  function sortedComponentSelections(share = state.share) {
    return [...shareSelections(share).values()].sort((a, b) => COMPONENT_ORDER[componentRole(a.role)] - COMPONENT_ORDER[componentRole(b.role)]);
  }
  function componentSelectionError(entries) {
    if (entries.some((entry) => componentRole(entry.role) === 'unknown')) return '请先确认每一项是游戏本体、升级补丁还是 DLC，再下载安装。';
    if (entries.filter((entry) => entry.role === 'base').length > 1) return '一次安装计划只能选择一个游戏本体，请移除重复版本。';
    if (entries.filter((entry) => entry.role === 'update').length > 1) return '一次安装计划只能选择一个升级补丁，请保留需要的版本。';
    return '';
  }
  function componentBadge(role, suggested = false) {
    role = componentRole(role);
    const badge = el('span', `component-badge component-${role}`, COMPONENT_ROLES[role]);
    badge.title = suggested ? '根据目录或文件名建议；请在已选项目中确认，安装前仍会核对安装包信息。' : '安装计划中的内容类型；实际安装包信息由 NAS 核对。';
    return badge;
  }
  function selectFile(file, row) {
    if (state.submittingJob || state.share?.planAttempt?.uncertain || !state.share || !selectionSupported(file)) return;
    const selected = shareSelections(); const key = selectionKey(file);
    if (selected.has(key)) selected.delete(key); else selected.set(key, { key, file, role: inferComponentRole(file), attempt: null });
    showError('job-submit-error', ''); updateSelection();
  }
  function moveSelection(key, offset) {
    if (!state.share || state.submittingJob || state.share.planAttempt?.uncertain) return;
    const entries = sortedComponentSelections().map((entry) => [entry.key, entry]); const index = entries.findIndex(([id]) => id === key); const destination = index + offset;
    if (index < 0 || destination < 0 || destination >= entries.length) return;
    if (componentRole(entries[index][1].role) !== componentRole(entries[destination][1].role)) return;
    [entries[index], entries[destination]] = [entries[destination], entries[index]];
    state.share.selections = new Map(entries); updateSelection();
  }
  function renderSelectionList(entries) {
    const list = $('share-selection-list'); list.replaceChildren(); list.hidden = !entries.length;
    entries.forEach((entry, index) => {
      const file = entry.file; const archive = file.archive_group;
      const locked = state.submittingJob || !!state.share?.planAttempt?.uncertain;
      const currentRole = componentRole(entry.role);
      const row = el('li', `share-selection-item${currentRole === 'unknown' ? ' needs-role' : ''}`);
      const head = el('div', 'share-selection-head');
      const info = el('div', 'share-selection-info');
      info.append(el('strong', '', `${index + 1}. ${archive?.name || file.name}`), el('span', 'share-selection-path', file.path || file.name), el('small', '', archive ? `${archive.files_count || archive.members?.length || 0} 卷 · ${bytes(archive.total_bytes)}` : bytes(file.size)));
      if (entry.attempt?.uncertain) info.append(el('small', 'share-selection-uncertain', '提交结果待确认，重试时会查询同一任务。'));
      const actions = el('div', 'share-selection-actions');
      const up = button('上移', 'text-button', () => moveSelection(entry.key, -1)); up.disabled = index === 0 || locked || componentRole(entries[index - 1]?.role) !== currentRole; up.setAttribute('aria-label', `上移 ${archive?.name || file.name}`);
      const down = button('下移', 'text-button', () => moveSelection(entry.key, 1)); down.disabled = index === entries.length - 1 || locked || componentRole(entries[index + 1]?.role) !== currentRole; down.setAttribute('aria-label', `下移 ${archive?.name || file.name}`);
      const remove = button('移除', 'text-button', () => { if (state.submittingJob || state.share?.planAttempt?.uncertain) return; shareSelections().delete(entry.key); updateSelection(); }, 'close'); remove.disabled = locked; remove.setAttribute('aria-label', `移除 ${archive?.name || file.name}`);
      actions.append(up, down, remove);
      head.append(info, actions);
      const role = el('select', 'component-role-select sr-only'); role.setAttribute('aria-label', `${archive?.name || file.name} 的内容类型`);
      for (const [value, label] of Object.entries(COMPONENT_ROLES)) { const option = el('option', '', label); option.value = value; role.append(option); }
      role.value = currentRole; role.disabled = locked;
      role.addEventListener('change', () => { if (state.submittingJob || state.share?.planAttempt?.uncertain) return; entry.role = componentRole(role.value); updateSelection(); showError('job-submit-error', ''); });
      const pills = el('div', 'role-pill-group');
      for (const [value, label] of [['base', '本体'], ['update', '补丁'], ['dlc', 'DLC']]) {
        const pill = el('button', `role-pill${currentRole === value ? ' active' : ''}`, label);
        pill.type = 'button'; pill.dataset.role = value; pill.disabled = locked;
        pill.setAttribute('aria-pressed', String(currentRole === value));
        pill.addEventListener('click', () => { if (locked) return; entry.role = value; role.value = value; updateSelection(); showError('job-submit-error', ''); });
        pills.append(pill);
      }
      row.append(head, role, pills); list.append(row);
    });
  }
  function createArchiveRow(group, { select = selectFile, browser = null, originDir = '' } = {}) {
    const first = group.first_file;
    const count = finite(group.files_count) ?? (Array.isArray(group.members) ? group.members.length : 0);
    const available = group.complete === true && !!first;
    const row = el('button', 'file-row archive-row'); row.type = 'button'; row.disabled = !available; row.setAttribute('aria-pressed', 'false');
    const symbol = el('span', 'file-symbol'); symbol.append(icon('package'));
    const name = el('span', 'file-row-name', group.name || first?.name || '压缩包');
    const role = inferComponentRole(first || { name: group.name });
    if (!browser && !originDir && role !== 'unknown') name.append(componentBadge(role, true));
    if (originDir) name.append(el('span', 'file-origin-dir', `目录 · ${originDir}`));
    name.append(el('small', available ? '' : 'archive-group-error', available ? `${String(group.kind || '压缩包').toUpperCase()} · 共 ${count} 卷，下载后校验` : group.error || '分卷编号存在缺口，暂不能下载'));
    if (available) name.append(el('span', 'archive-format-tag', '压缩包 · 解压后确认安装格式'));
    row.append(symbol, name, el('span', 'file-size', bytes(group.total_bytes)), el('span', 'file-radio'));
    row.setAttribute('aria-label', `${group.name || '压缩包'}，共 ${count} 卷，${bytes(group.total_bytes)}，${available ? '选择整组下载并解压' : group.error || '暂不能选择'}`);
    if (available) {
      const selectedFile = { ...first, archive_group: group };
      row.dataset.selectionKey = selectionKey(selectedFile);
      row.addEventListener('click', () => select(selectedFile, row));
    }
    return row;
  }

  function createFileRow(file, { select = selectFile, openFolder = browseShare, members = new Set(), browser = null, originDir = '' } = {}) {
    const supported = isSupported(file);
    const row = el('button', 'file-row'); row.type = 'button';
    const symbol = el('span', `file-symbol${file.is_dir ? ' folder' : ''}`); symbol.append(icon(file.is_dir ? 'folder' : supported ? 'package' : 'file'));
    const name = el('span', 'file-row-name', file.name || '未命名文件');
    const role = inferComponentRole(file);
    if (!browser && !originDir && (file.is_dir || supported) && role !== 'unknown') name.append(componentBadge(role, true));
    if (originDir) name.append(el('span', 'file-origin-dir', `目录 · ${originDir}`));
    if (supported) {
      const format = /\.fpkg$/i.test(String(file.name)) ? 'FPKG' : 'PKG';
      const tag = formatBadge(format, true); tag.textContent = `${format} 文件`;
      tag.title = '按网盘文件扩展名识别；是否为伪装包仍以安装包解析为准';
      tag.setAttribute('aria-label', `${format} 文件扩展名`); name.append(tag);
    }
    if (!file.is_dir && !supported) name.append(el('small', '', members.has(String(file.fs_id)) ? '属于上方压缩包，请选择整组' : '暂不支持此格式'));
    row.append(symbol, name, el('span', 'file-size', file.is_dir ? '文件夹' : bytes(file.size)));
    if (file.is_dir) {
      const arrow = el('span', 'arrow'); arrow.append(icon('chevron-right')); row.append(arrow);
      row.setAttribute('aria-label', `打开文件夹 ${file.name || ''}`);
      row.addEventListener('click', () => openFolder(file.path, 1));
    } else {
      row.append(el('span', 'file-radio')); row.disabled = !supported; row.setAttribute('aria-pressed', 'false');
      row.setAttribute('aria-label', `${file.name || '文件'}，${bytes(file.size)}${supported ? '，选择此安装包' : '，暂不支持'}`);
      if (supported) { row.dataset.selectionKey = selectionKey(file); row.addEventListener('click', () => select(file, row)); }
    }
    return row;
  }

  function folderSummaryText(entry) {
    if (!entry) return '点击展开';
    const archives = (entry.archives || []).length;
    const pkgs = (entry.items || []).filter((item) => isSupported(item)).length;
    const dirs = (entry.items || []).filter((item) => item.is_dir).length;
    const parts = [];
    if (archives) parts.push(`${archives} 组压缩包`);
    if (pkgs) parts.push(`${pkgs} 个安装包`);
    if (dirs) parts.push(`${dirs} 个子目录`);
    if (entry.hasMore) parts.push('更多');
    return parts.length ? parts.join(' · ') : ((entry.items || []).length ? `${entry.items.length} 个文件` : '空目录');
  }

  function cachedSubtreeMatches(share, entry, query, depth = 0, visited = new Set()) {
    if (!query) return true;
    if (!entry) return false;
    const key = normalizeShareDir(entry.path);
    if (visited.has(key)) return false;
    visited.add(key);
    for (const group of entry.archives || []) {
      if (matchesShareFilter(query, group.name, group.first_file?.name, group.first_file?.path)) return true;
    }
    for (const item of entry.items || []) {
      if (!item.is_dir && matchesShareFilter(query, item.name, item.path)) return true;
      if (item.is_dir) {
        if (matchesShareFilter(query, item.name, item.path)) return true;
        const child = share.cache?.get(normalizeShareDir(item.path));
        if (child && depth < SHARE_MAX_TREE_DEPTH && cachedSubtreeMatches(share, child, query, depth + 1, visited)) return true;
      }
    }
    return false;
  }

  function renderTreeNodeContents(share, entry, depth, filterQuery, container) {
    const members = new Set();
    for (const group of entry.archives || []) {
      for (const member of Array.isArray(group.members) ? group.members : []) members.add(String(member.fs_id));
      if (group.first_file) members.add(String(group.first_file.fs_id));
    }

    const matchingArchives = (entry.archives || []).filter((group) => matchesShareFilter(filterQuery, group.name, group.first_file?.name, group.first_file?.path));
    if (matchingArchives.length) {
      const groups = el('div', 'archive-groups');
      groups.append(el('p', 'archive-groups-label', '压缩包与分卷 · 按整组下载'));
      for (const group of matchingArchives) groups.append(createArchiveRow(group));
      if (depth === 0) groups.append(el('p', 'archive-groups-note', '下载后会检查压缩包，并提取其中的 PKG / FPKG。若包含多个安装包，需在任务页选择。'));
      container.append(groups);
    }

    const dirs = (entry.items || []).filter((item) => item.is_dir);
    const files = (entry.items || []).filter((item) => !item.is_dir);
    const supportedFiles = files.filter((file) => isSupported(file) && matchesShareFilter(filterQuery, file.name, file.path));
    const extraFiles = files.filter((file) => !isSupported(file) && matchesShareFilter(filterQuery, file.name, file.path));

    for (const file of supportedFiles) {
      container.append(createFileRow(file, { members }));
    }

    for (const dir of dirs) {
      const dirKey = normalizeShareDir(dir.path);
      const cached = share.cache?.get(dirKey) || null;
      const nameMatches = matchesShareFilter(filterQuery, dir.name, dir.path);
      const subtreeMatches = !filterQuery || nameMatches || (cached && cachedSubtreeMatches(share, cached, filterQuery, depth + 1));
      if (!subtreeMatches) continue;

      const forceOpen = Boolean(filterQuery && cached && !nameMatches);
      const expanded = forceOpen || share.expanded.has(dirKey);
      const isLoading = share.loadingDirs.has(dirKey);
      const dirError = share.dirErrors.get(dirKey);
      const selectedCount = countSelectedUnderPath(share, dir.path);

      const folderNode = el('div', `tree-folder${expanded ? ' is-expanded' : ''}${selectedCount ? ' has-selected' : ''}`);
      folderNode.dataset.dirPath = dirKey;

      const headerRow = el('div', 'tree-folder-row');
      const toggleBtn = el('button', 'tree-folder-toggle');
      toggleBtn.type = 'button';
      toggleBtn.setAttribute('aria-expanded', String(expanded));
      toggleBtn.setAttribute('aria-label', `${expanded ? '收起' : '展开'}文件夹 ${dir.name || ''}`);
      toggleBtn.addEventListener('click', () => toggleShareFolder(share, dir.path));

      const chevron = el('span', 'tree-chevron'); chevron.append(icon('chevron-right'));
      const symbol = el('span', 'file-symbol folder'); symbol.append(icon('folder'));
      const info = el('span', 'tree-folder-info');
      info.append(el('span', 'tree-folder-title', dir.name || '文件夹'));
      const role = inferComponentRole(dir);
      if (role !== 'unknown') info.append(componentBadge(role, true));

      const selPill = el('span', 'tree-folder-selected-pill', selectedCount ? `已选 ${selectedCount}` : '');
      selPill.dataset.dirPath = dirKey;
      selPill.hidden = !selectedCount;
      info.append(selPill);

      const metaText = isLoading ? '读取中…' : dirError ? '读取失败' : cached ? folderSummaryText(cached) : '点击展开';
      info.append(el('span', 'tree-folder-meta', metaText));
      toggleBtn.append(chevron, symbol, info);

      const actions = el('div', 'tree-folder-actions');
      if (cached && expanded) {
        const selectable = entrySelectableFiles(cached);
        if (selectable.length >= 2) {
          const allSelected = selectable.every((file) => shareSelections(share).has(selectionKey(file)));
          const batchBtn = el('button', 'button text-button tree-folder-select-all', allSelected ? '取消本目录' : `全选 (${selectable.length})`);
          batchBtn.type = 'button';
          batchBtn.dataset.dirPath = dirKey;
          batchBtn.disabled = state.submittingJob || !!share.planAttempt?.uncertain;
          batchBtn.addEventListener('click', (event) => { event?.stopPropagation?.(); toggleBatchSelect(selectable); });
          actions.append(batchBtn);
        }
      }
      const enterBtn = el('button', 'button text-button tree-folder-enter', '进入');
      enterBtn.type = 'button';
      enterBtn.setAttribute('aria-label', `进入文件夹 ${dir.name || ''}`);
      enterBtn.addEventListener('click', (event) => { event?.stopPropagation?.(); browseShare(dir.path, 1); });
      actions.append(enterBtn);

      headerRow.append(toggleBtn, actions);
      folderNode.append(headerRow);

      if (expanded) {
        const childrenBox = el('div', 'tree-children');
        if (isLoading) {
          const loadingRow = el('div', 'tree-inline-state is-loading');
          loadingRow.append(el('span', 'spinner'), el('span', '', `正在读取「${dir.name || '子目录'}」…`));
          childrenBox.append(loadingRow);
        } else if (dirError) {
          const errRow = el('div', 'tree-inline-state is-error');
          errRow.append(el('span', '', dirError), button('重试', 'text-button', () => void expandShareFolders(share, [dir.path], { auto: false }), 'refresh'));
          childrenBox.append(errRow);
        } else if (cached) {
          if (depth < SHARE_MAX_TREE_DEPTH) {
            if (!cached.items.length && !cached.archives.length) {
              childrenBox.append(el('div', 'tree-inline-state', '这个文件夹是空的'));
            } else {
              renderTreeNodeContents(share, cached, depth + 1, nameMatches ? '' : filterQuery, childrenBox);
            }
          } else {
            const deepRow = el('div', 'tree-more-row');
            deepRow.append(el('span', '', '目录层级较深，点击单独打开浏览'), button('进入目录', 'text-button', () => browseShare(dir.path, 1), 'arrow-right'));
            childrenBox.append(deepRow);
          }
          if (cached.hasMore) {
            const moreRow = el('div', 'tree-more-row');
            moreRow.append(el('span', '', '此目录超过 100 项，仅预览第 1 页'), button('进入分页浏览', 'text-button', () => browseShare(dir.path, 1), 'arrow-right'));
            childrenBox.append(moreRow);
          }
        }
        folderNode.append(childrenBox);
      }
      container.append(folderNode);
    }

    if (extraFiles.length) {
      const hasPrimary = matchingArchives.length > 0 || supportedFiles.length > 0 || dirs.length > 0;
      if (hasPrimary && !filterQuery) {
        const details = el('details', 'tree-extra-files');
        const memberCount = extraFiles.filter((file) => members.has(String(file.fs_id))).length;
        const summaryText = memberCount === extraFiles.length
          ? `查看已归组的 ${memberCount} 个压缩包分卷明细`
          : `查看另外 ${extraFiles.length} 个分卷或非安装包文件`;
        details.append(el('summary', '', summaryText));
        const inner = el('div', 'tree-extra-files-list');
        for (const file of extraFiles) inner.append(createFileRow(file, { members }));
        details.append(inner);
        container.append(details);
      } else {
        for (const file of extraFiles) container.append(createFileRow(file, { members }));
      }
    }
  }

  function renderShareTree(share) {
    const target = $('share-file-list');
    target.replaceChildren();
    const entry = share.currentEntry;
    if (!entry || (!entry.items.length && !entry.archives.length)) {
      empty(target, '这个文件夹是空的', '返回上一层，或检查资源是否仍在上传。', 'folder');
      return;
    }
    const query = String(share.filterQuery || '').trim();
    renderTreeNodeContents(share, entry, 0, query, target);
    if (query && !target.childElementCount) {
      empty(target, `没有匹配“${query}”的已加载文件`, '可清除筛选，或先展开更多子目录后再筛选。', 'search', {
        text: '清除筛选', run: () => { share.filterQuery = ''; $('share-file-filter').value = ''; renderShareView(share); },
      });
    }
  }

  function collectGroupedEntries(share) {
    const items = [];
    const seenKeys = new Set();
    const visitedDirs = new Set();
    const unexpandedDirs = [];
    const seenUnexpanded = new Set();

    const walk = (entry, depth) => {
      if (!entry) return;
      const dirKey = normalizeShareDir(entry.path);
      if (visitedDirs.has(dirKey)) return;
      visitedDirs.add(dirKey);
      for (const selectable of entrySelectableFiles(entry)) {
        const key = selectionKey(selectable);
        if (seenKeys.has(key)) continue;
        seenKeys.add(key);
        items.push({
          file: selectable,
          role: inferComponentRole(selectable),
          originDir: relativeShareDir(selectable.path, share.path),
        });
      }
      for (const child of (entry.items || []).filter((item) => item.is_dir)) {
        const childKey = normalizeShareDir(child.path);
        const cachedChild = share.cache?.get(childKey);
        if (cachedChild && depth < SHARE_MAX_TREE_DEPTH) {
          walk(cachedChild, depth + 1);
        } else if (!cachedChild && depth < 2 && !seenUnexpanded.has(childKey)) {
          seenUnexpanded.add(childKey);
          unexpandedDirs.push(child);
        }
      }
    };
    walk(share.currentEntry, 0);
    return { items, unexpandedDirs };
  }

  function renderShareGrouped(share) {
    const target = $('share-file-list');
    target.replaceChildren();
    const { items, unexpandedDirs } = collectGroupedEntries(share);
    const query = String(share.filterQuery || '').trim();
    const filtered = items.filter(({ file, originDir }) => matchesShareFilter(query, file.archive_group?.name || file.name, file.path, originDir));

    if (!filtered.length) {
      if (share.scanActive) {
        loading(target, '正在展开子目录并汇总可安装文件…');
        return;
      }
      if (query) {
        empty(target, `没有匹配“${query}”的可安装文件`, '可清除筛选，或切回目录树查看全部目录。', 'search', {
          text: '清除筛选', run: () => { share.filterQuery = ''; $('share-file-filter').value = ''; renderShareView(share); },
        });
        return;
      }
      if (unexpandedDirs.length) {
        empty(target, '尚未展开子目录', `当前目录有 ${unexpandedDirs.length} 个未展开子目录，展开后将按游戏本体、升级补丁和 DLC 自动汇总。`, 'folder', {
          text: '展开子目录并汇总', run: () => expandAllShareFolders(),
        });
        return;
      }
      empty(target, '未发现可安装文件', '当前已加载目录中没有 PKG / FPKG 或完整压缩包；可切回目录树检查其他目录。', 'folder', {
        text: '切回目录树', run: () => setShareViewMode('tree'),
      });
      return;
    }

    const sections = [
      { role: 'base', title: '游戏本体' },
      { role: 'update', title: '升级补丁' },
      { role: 'dlc', title: 'DLC' },
      { role: 'unknown', title: '待确认类型 / 其他安装包' },
    ];
    for (const section of sections) {
      const groupItems = filtered.filter((entry) => entry.role === section.role);
      if (!groupItems.length) continue;
      const box = el('section', 'grouped-section');
      const head = el('div', 'grouped-section-head');
      const title = el('div', 'grouped-section-title');
      title.append(componentBadge(section.role), el('span', 'grouped-section-count', `${groupItems.length} 项`));
      head.append(title);
      if (section.role === 'dlc' && groupItems.length >= 2) {
        const groupFiles = groupItems.map((entry) => entry.file);
        const allSelected = groupFiles.every((file) => shareSelections(share).has(selectionKey(file)));
        const toggleAll = el('button', 'button text-button grouped-section-select-all', allSelected ? '取消全部 DLC' : `全选全部 DLC (${groupFiles.length})`);
        toggleAll.type = 'button';
        toggleAll.disabled = state.submittingJob || !!share.planAttempt?.uncertain;
        toggleAll.addEventListener('click', () => toggleBatchSelect(groupFiles));
        head.append(toggleAll);
      }
      const list = el('div', 'grouped-section-list');
      for (const entry of groupItems) {
        if (isArchiveSelection(entry.file)) list.append(createArchiveRow(entry.file.archive_group, { originDir: entry.originDir }));
        else list.append(createFileRow(entry.file, { originDir: entry.originDir }));
      }
      box.append(head, list);
      target.append(box);
    }

    if (unexpandedDirs.length && !share.scanActive) {
      const banner = el('div', 'grouped-unscanned-banner');
      banner.append(
        el('span', '', `还有 ${unexpandedDirs.length} 个子目录尚未展开，展开后可一并汇总`),
        button('展开并汇总', 'secondary', () => expandAllShareFolders()),
      );
      target.append(banner);
    }
  }

  function renderShareView(share = state.share) {
    if (!share?.treeEnabled) return;
    updateShareBrowserToolbar(share);
    if (share.viewMode === 'grouped') renderShareGrouped(share);
    else renderShareTree(share);
    updateSelection();
  }

  function syncShareTreeSelectionBadges() {
    const share = state.share;
    if (!share?.treeEnabled) return;
    const list = $('share-file-list');
    const selections = shareSelections(share);
    const locked = state.submittingJob || !!share.planAttempt?.uncertain;
    list.querySelectorAll('.tree-folder').forEach((node) => {
      const dirPath = node.dataset.dirPath;
      if (!dirPath) return;
      const count = countSelectedUnderPath(share, dirPath);
      node.classList.toggle('has-selected', count > 0);
    });
    list.querySelectorAll('.tree-folder-selected-pill').forEach((pill) => {
      const dirPath = pill.dataset.dirPath;
      if (!dirPath) return;
      const count = countSelectedUnderPath(share, dirPath);
      pill.hidden = count <= 0;
      pill.textContent = count > 0 ? `已选 ${count}` : '';
    });
    list.querySelectorAll('.tree-folder-select-all').forEach((btn) => {
      const cached = share.cache?.get(btn.dataset.dirPath);
      if (!cached) return;
      const selectable = entrySelectableFiles(cached);
      const allSelected = selectable.length > 0 && selectable.every((file) => selections.has(selectionKey(file)));
      btn.textContent = allSelected ? '取消本目录' : `全选 (${selectable.length})`;
      btn.disabled = locked;
    });
    list.querySelectorAll('.grouped-section-select-all').forEach((btn) => {
      btn.disabled = locked;
      const { items } = collectGroupedEntries(share);
      const query = String(share.filterQuery || '').trim();
      const dlcs = items.filter(({ file, role, originDir }) => role === 'dlc' && matchesShareFilter(query, file.archive_group?.name || file.name, file.path, originDir)).map((entry) => entry.file);
      if (dlcs.length >= 2) {
        const allSelected = dlcs.every((file) => selections.has(selectionKey(file)));
        btn.textContent = allSelected ? '取消全部 DLC' : `全选全部 DLC (${dlcs.length})`;
      }
    });
  }

  function renderFiles(items, archives = [], browser = null) {
    const target = browser?.target || $('share-file-list'); target.replaceChildren();
    const select = browser?.select || selectFile;
    const openFolder = browser?.openFolder || browseShare;
    if (!browser) updateShareBrowserToolbar(state.share);
    if (!items.length && !archives.length) { empty(target, '这个文件夹是空的', '返回上一层，或检查资源是否仍在上传。', 'folder'); return; }
    const members = new Set();
    if (archives.length) {
      const groups = el('div', 'archive-groups');
      groups.append(el('p', 'archive-groups-label', '压缩包与分卷 · 按整组下载'));
      for (const group of archives) {
        for (const member of Array.isArray(group.members) ? group.members : []) members.add(String(member.fs_id));
        if (group.first_file) members.add(String(group.first_file.fs_id));
        groups.append(createArchiveRow(group, { select, browser }));
      }
      groups.append(el('p', 'archive-groups-note', '下载后会检查压缩包，并提取其中的 PKG / FPKG。若包含多个安装包，需在任务页选择。'));
      target.append(groups);
    }
    const sorted = [...items].sort((a, b) => Number(!!b.is_dir) - Number(!!a.is_dir));
    for (const file of sorted) {
      target.append(createFileRow(file, { select, openFolder, members, browser }));
    }
    if (!browser) updateSelection();
  }
  function updateSelection() {
    const selections = shareSelections(); const entries = sortedComponentSelections();
    const archiveCount = entries.filter(({ file }) => isArchiveSelection(file)).length;
    const total = entries.reduce((sum, { file }) => sum + (finite(file.archive_group?.total_bytes ?? file.size) || 0), 0);
    $('file-selection').classList.toggle('has-selection', !!entries.length);
    $('selected-filename').textContent = entries.length ? `已选择 ${entries.length} 项` : '尚未选择安装包';
    $('selected-filesize').textContent = entries.length ? `${bytes(total)}${archiveCount ? ` · ${archiveCount} 组压缩包` : ''} · 本体 → 升级补丁 → DLC` : '可跨目录多选本体、升级补丁和 DLC';
    $('share-file-list').querySelectorAll('.file-row').forEach((row) => { const selected = selections.has(row.dataset.selectionKey); row.classList.toggle('selected', selected); if (row.hasAttribute('aria-pressed')) row.setAttribute('aria-pressed', String(selected)); });
    syncShareTreeSelectionBadges();
    renderSelectionList(entries);
    $('selection-clear-button').hidden = !entries.length; $('selection-clear-button').disabled = state.submittingJob || !!state.share?.planAttempt?.uncertain;
    $('archive-password-field').hidden = !archiveCount;
    $('archive-password').disabled = !archiveCount || state.submittingJob || !!state.share?.planAttempt?.uncertain;
    const selectionError = componentSelectionError(entries);
    $('share-selection-note').textContent = state.share?.planAttempt?.uncertain ? '上次计划提交结果待确认。请用原按钮重试确认同一计划，避免重复下载。' : entries.length && selectionError ? selectionError : '选择跨目录保留，按本体 → 升级补丁 → DLC 安装。类型由目录建议，可手动调整。只选补丁时会检查已安装本体；DLC 归属需自行确认，实际类型以安装包信息为准。';
    const disabled = !entries.length || entries.some(({ file }) => !selectionSupported(file)) || state.share?.loading || state.submittingJob;
    $('download-only-button').disabled = !!disabled;
    $('download-install-button').disabled = !!disabled || !!selectionError;
    if (!state.submittingJob) {
      $('download-only-button').replaceChildren(icon('download'), document.createTextNode(entries.length > 1 ? `下载 ${entries.length} 项` : '仅下载'));
      $('download-install-button').replaceChildren(document.createTextNode(entries.length > 1 ? `安装 ${entries.length} 项` : '下载并安装'), icon('arrow-right'));
    }
  }
  function newRequestId() {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
    if (!globalThis.crypto?.getRandomValues) throw new Error('浏览器不支持安全的任务标识，请使用新版浏览器。');
    const values = new Uint8Array(16); globalThis.crypto.getRandomValues(values); values[6] = (values[6] & 15) | 64; values[8] = (values[8] & 63) | 128;
    const hex = [...values].map((value) => value.toString(16).padStart(2, '0')).join('');
    return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
  }
  function prepareJobRequest(share, entry, mode, password) {
    const file = entry.file;
    const body = { share_url: share.item.share_url, share_pwd: share.item.share_pwd || '', file: { fs_id: file.fs_id, path: file.path, name: file.name, size: file.size }, title: share.item.title || file.name, mode, retain_hours: state.settings?.retain_hours ?? 24 };
    if (isArchiveSelection(file)) { body.archive = true; body.archive_password = password; }
    const signature = JSON.stringify(body);
    if (entry.attempt && entry.attempt.signature !== signature && entry.attempt.uncertain) {
      throw new Error(`${file.archive_group?.name || file.name} 的上次提交结果尚未确认。请保持原模式和解压密码重试，确认后再修改参数。`);
    }
    if (!entry.attempt || entry.attempt.signature !== signature) entry.attempt = { requestId: newRequestId(), signature, uncertain: false };
    return { ...body, request_id: entry.attempt.requestId };
  }
  function prepareInstallPlanRequest(share, entries, mode, password) {
    const body = { title: share.item.title || entries[0].file.name, share_url: share.item.share_url, share_pwd: share.item.share_pwd || '', mode,
      components: entries.map(({ file, role }) => ({ file: { fs_id: file.fs_id, path: file.path, name: file.name, size: file.size }, archive: isArchiveSelection(file),
        ...(isArchiveSelection(file) ? { archive_password: password } : {}), role: componentRole(role), label: String(file.archive_group?.name || file.name).slice(0, 160) })) };
    const signature = JSON.stringify(body);
    if (share.planAttempt?.uncertain && share.planAttempt.signature !== signature) throw new Error('上次计划提交结果尚未确认，请保持原下载方式和已选项目重试。');
    if (!share.planAttempt || share.planAttempt.signature !== signature) share.planAttempt = { requestId: newRequestId(), signature, uncertain: false };
    return { ...body, request_id: share.planAttempt.requestId };
  }
  async function createInstallPlan(share, entries, mode, password) {
    state.submittingJob = true; updateSelection(); showError('job-submit-error', '');
    const submit = $(mode === 'download' ? 'download-only-button' : 'download-install-button'); setBusy(submit, true, '正在创建安装计划…');
    let sent = false;
    try {
      const body = prepareInstallPlanRequest(share, entries, mode, password);
      sent = true; share.planAttempt.uncertain = true;
      const result = await api('/api/install-plans', { method: 'POST', body, timeout: 60000 });
      if (!result?.id || !Array.isArray(result.components)) throw new Error('未收到安装计划确认，请重试确认同一计划。');
      share.planAttempt.uncertain = false; shareSelections(share).clear();
      toast(`${entries.length} 项${mode === 'download' ? '下载' : '安装'}计划已加入队列`);
      if (state.share === share) { $('share-dialog').close(); showPage('jobs'); }
      try { await loadJobs(true); } catch (_) { toast('计划已提交，任务列表暂时刷新失败，可稍后刷新。', true); }
    } catch (error) {
      if (sent && share.planAttempt && error.httpStatus >= 400 && error.httpStatus < 500 && error.httpStatus !== 409) share.planAttempt.uncertain = false;
      if (state.share === share) showError('job-submit-error', `${errorText(error)} 已保留全部选择，可重试。`);
    } finally { state.submittingJob = false; setBusy(submit, false); updateSelection(); }
  }
  async function createJob(mode) {
    const share = state.share;
    const selections = shareSelections(share); const entries = sortedComponentSelections(share);
    if (!share || !entries.length || entries.some(({ file }) => !selectionSupported(file)) || state.submittingJob || share.loading) return;
    if (!['download', 'download_install'].includes(mode)) return;
    if (mode === 'download_install' && componentSelectionError(entries)) { showError('job-submit-error', componentSelectionError(entries)); return; }
    stopShareScan(share);
    const password = $('archive-password').value;
    if (entries.length > 1 || mode === 'download_install' || componentRole(entries[0].role) !== 'unknown') return createInstallPlan(share, entries, mode, password);
    state.submittingJob = true;
    updateSelection(); showError('job-submit-error', '');
    const submit = $(mode === 'download' ? 'download-only-button' : 'download-install-button');
    setBusy(submit, true, '正在创建任务…');
    let accepted = 0; let failure = null;
    try {
      for (const entry of entries) {
        if (state.share !== share || !state.authenticated) break;
        let sent = false;
        try {
          const body = prepareJobRequest(share, entry, mode, password);
          submit.textContent = `正在加入队列 ${accepted + 1}/${entries.length}…`;
          sent = true; entry.attempt.uncertain = true;
          const result = await api('/api/jobs', { method: 'POST', body, timeout: 60000 });
          if (!result || result.id === undefined) throw new Error('未收到任务确认，请重试确认同一任务。');
          entry.attempt.uncertain = false; selections.delete(entry.key); accepted += 1;
          if (state.share === share) updateSelection();
        } catch (error) {
          if (sent && entry.attempt && error.httpStatus >= 400 && error.httpStatus < 500 && error.httpStatus !== 409) entry.attempt.uncertain = false;
          failure = error; break;
        }
      }
      if (state.share === share && failure) showError('job-submit-error', `${accepted ? `已加入 ${accepted} 项；` : ''}${errorText(failure)} 未确认或尚未提交的项目仍保留，可重试。`);
      if (accepted) {
        toast(`${accepted} 项${mode === 'download' ? '下载' : '下载并安装'}任务已加入队列`);
        if (state.share === share && !selections.size) { $('share-dialog').close(); showPage('jobs'); }
        try { await loadJobs(true); } catch (_) { toast('任务已提交，任务列表暂时刷新失败，可稍后刷新。', true); }
      }
    } finally { state.submittingJob = false; setBusy(submit, false); updateSelection(); }
  }

  async function loadJobs(force = false) {
    const generation = state.sessionSeq;
    if (state.jobsRequest) { await state.jobsRequest; if (force && state.authenticated && state.sessionSeq === generation) renderJobs(); return; }
    const token = state.token;
    const request = (async () => {
      try {
        const data = await api('/api/jobs', { timeout: 10000 });
        if (!state.authenticated || state.token !== token || state.sessionSeq !== generation) return;
        if (!Array.isArray(data.items)) throw new Error('任务列表返回异常，保留上次数据。');
        const items = data.items; const plans = Array.isArray(data.plans) ? data.plans : []; const signature = JSON.stringify([items, plans]);
        state.jobs = items; state.plans = plans; state.jobsLoaded = true; state.jobsSyncedAt = Date.now(); state.jobsError = '';
        if (signature !== state.jobsSignature || force) { state.jobsSignature = signature; renderJobs(); }
        else refreshJobTimes();
        renderJobsSync();
        maybeOpenStoppedBase();
      } catch (error) {
        if (state.authenticated && state.token === token && state.sessionSeq === generation) { state.jobsError = errorText(error); renderJobsSync(); }
        throw error;
      }
    })();
    state.jobsRequest = request;
    try { await request; } finally { if (state.jobsRequest === request) state.jobsRequest = null; }
  }
  function timeValue(value) {
    if (value === null || value === undefined || value === '') return null;
    const date = new Date(typeof value === 'number' && value < 1e12 ? value * 1000 : value);
    return Number.isNaN(date.getTime()) ? null : date.getTime();
  }
  function clockText(value) {
    const time = timeValue(value);
    return time === null ? '—' : new Date(time).toLocaleTimeString('zh-CN', { hour12: false });
  }
  function renderJobsSync() {
    const live = $('jobs-live-status');
    live.replaceChildren(el('span', `status-dot ${state.jobsError ? 'warn' : state.jobsSyncedAt ? 'good' : ''}`), document.createTextNode(state.jobsError ? '任务同步中断' : state.jobsSyncedAt ? `任务已同步 ${clockText(state.jobsSyncedAt)}` : '正在读取任务…'));
    showError('jobs-sync-error', state.jobsError ? `${state.jobsError} 已保留上次任务数据，后台下载不会因页面同步失败而取消；页面会自动重试。${state.jobsSyncedAt ? ` 最近成功同步 ${clockText(state.jobsSyncedAt)}。` : ''}` : '');
  }
  function refreshJobTimes() {
    $('job-list').querySelectorAll('[data-verification-started]').forEach((node) => {
      const start = timeValue(node.dataset.verificationStarted);
      const end = node.dataset.verificationLive === 'true' ? Date.now() : timeValue(node.dataset.verificationEnded);
      if (start === null || end === null) { node.textContent = ''; return; }
      const seconds = Math.max(0, Math.floor((end - start) / 1000));
      const elapsed = seconds >= 3600 ? `${Math.floor(seconds / 3600)}小时 ${Math.floor(seconds % 3600 / 60)}分` : seconds >= 60 ? `${Math.floor(seconds / 60)}分 ${seconds % 60}秒` : `${seconds}秒`;
      node.textContent = `本次校验已用 ${elapsed}`;
    });
  }
  function currentJobWork(job) {
    if (TERMINAL.has(job.phase)) return null;
    if (job.dependency_state === 'blocked' || job.dependency_blocked) return job.blocked_reason || job.block_reason || '等待前置内容安装完成并核验';
    if (job.phase === 'cancelling') return '正在确认飞牛远端下载已停止；确认前保留并保护暂存文件。';
    if (job.phase === 'queued') {
      const queued = state.jobs.filter((item) => item.phase === 'queued').slice().reverse();
      const position = queued.findIndex((item) => item.id === job.id) + 1;
      const active = state.jobs.find((item) => ['validating', 'transferring_cloud', 'downloading', 'verifying', 'inspecting_archive', 'extracting', 'waiting_console', 'installing', 'cancelling'].includes(item.phase));
      return `排队第 ${Math.max(1, position)} 项${active ? ` · 等待「${active.title || active.filename || '前一任务'}」完成当前处理` : ' · 等待 NAS 处理'}`;
    }
    if (job.verification?.state === 'hashing') return job.verification.label || '正在校验 NAS 文件';
    if (job.phase === 'inspecting_archive') return job.extraction?.state === 'verifying_crc' ? '正在校验完整压缩包' : job.extraction?.state === 'verifying_volumes' ? '正在复核下载分卷' : '正在读取压缩包目录';
    if (job.phase === 'validating' || job.phase === 'verifying') return '正在检查资源或校验 NAS 文件；等待后台返回实际进度';
    return PHASES[job.phase] || null;
  }
  function makeVerificationProgress(job) {
    const verification = job.verification;
    if (!verification || typeof verification !== 'object') return null;
    const running = verification.state === 'hashing' && !TERMINAL.has(job.phase);
    const packageIntegrity = verification.operation === 'package_integrity';
    const wholeFile = packageIntegrity && verification.progress_scope === 'whole_file';
    const data = progressData(verification);
    if (packageIntegrity && data.total > 0 && data.received !== null && data.received < data.total && data.percent !== null) {
      // Backend percentages are rounded to tenths before the last data block arrives.
      data.percent = Math.min(data.percent, 99.9);
    }
    const card = el('section', `job-verification${running ? ' current' : ''}`);
    const title = el('div', 'job-verification-heading');
    const states = { hashing: TERMINAL.has(job.phase) ? '校验已停止' : '正在读取', completed: job.phase === 'failed' ? '读取完成，任务失败' : '文件读取完成', failed: '校验失败', cancelled: '校验已取消', interrupted: '校验已中断' };
    if (packageIntegrity) {
      if (running) states.hashing = '正在校验';
      states.completed = '包内检查结束';
    }
    title.append(el('strong', '', verification.label || (packageIntegrity ? '校验安装包内部数据' : 'NAS 文件校验')), el('span', '', states[verification.state] || '文件校验'));
    card.append(title);
    if (verification.file_name) card.append(el('p', 'job-verification-file', verification.file_name));
    const stage = makeProgressStage('•', wholeFile ? '安装包完整校验 · 读取进度' : packageIntegrity ? 'PFS 镜像数据块' : '文件校验 · 读取进度', data, { current: running, idleText: '尚无实际读取进度' });
    if (running && data.percent === 100) {
      const detail = packageIntegrity && !wholeFile ? '镜像数据块已读完，正在核对包内校验表' : '读取完成，正在确认校验结果';
      stage.querySelector('.stage-detail').append(document.createTextNode(` · ${detail}`));
    }
    const note = wholeFile ? '按完整安装包的实际读取量显示；同次读取完成完整性检查，通过后开始传输。' : packageIntegrity ? '此进度按安装包内的 PFS 镜像字节计算。' : '百分比表示已读取的数据，是否校验通过以任务结果为准。';
    card.append(stage, el('p', 'job-verification-note', note));
    const times = el('div', 'job-verification-times');
    if (timeValue(verification.started_at) !== null) {
      const elapsed = el('span'); elapsed.setAttribute('data-verification-started', verification.started_at);
      elapsed.setAttribute('data-verification-live', String(running)); elapsed.setAttribute('data-verification-ended', verification.updated_at || ''); times.append(elapsed);
    }
    if (verification.updated_at) times.append(el('span', '', `读取记录更新 ${clockText(verification.updated_at)}`));
    card.append(times); return card;
  }
  function jobGroup(job) { return TERMINAL.has(job.phase) ? 'done' : 'active'; }
  function progressData(data) {
    const received = finite(data?.bytes);
    const total = finite(data?.total_bytes);
    let percent = finite(data?.percent);
    if (percent === null && received !== null && total !== null && total > 0) percent = received / total * 100;
    if (percent !== null) percent = Math.max(0, Math.min(100, percent));
    return { received, total, percent };
  }
  function makeProgressStage(index, label, data, { current = false, done = false, idleText = '等待开始', speed = null } = {}) {
    const stage = el('div', `progress-stage${current ? ' current' : ''}${done ? ' done' : ''}`);
    const header = el('div', 'stage-header');
    const title = el('span', 'stage-title'); title.append(el('span', 'stage-number', done ? '✓' : index), document.createTextNode(label));
    const display = data.percent === null ? (done ? '已完成' : current ? '进行中' : '—') : `${data.percent.toFixed(1)}%`;
    header.append(title, el('span', 'stage-value', display));
    const bar = el('progress', 'progress-track'); bar.max = 100;
    bar.setAttribute('aria-label', `${label}进度`);
    if (data.percent !== null) bar.value = data.percent; else if (!current) bar.value = 0;
    let detail = data.received !== null ? `${bytes(data.received)}${data.total !== null ? ` / ${bytes(data.total)}` : ''}` : (done ? '已完成此阶段' : idleText);
    if (current && finite(speed) !== null) detail += ` · ${bytes(speed)}/s`;
    stage.append(header, bar, el('p', 'stage-detail', detail));
    return stage;
  }
  function existingBaseReused(job) {
    return job.phase === 'skipped' && job.download_skipped === true && job.installation?.state === 'existing_verified';
  }
  function installationLabel(job) {
    const data = job.installation || {};
    if (existingBaseReused(job)) return '已安装本体核验通过';
    if (data.reused === true && job.phase === 'completed') return '已安装，复用并核验';
    const labels = { pending: '等待主机安装', queued: '等待主机安装', waiting: '等待主机就绪', resolve: '准备安装资源', install: '主机正在安装', installing: '主机正在安装', running: '主机正在安装', transferring: '传输安装包', completed: '安装完成', installed: '安装完成', success: '安装完成', succeeded: '安装完成', failed: '安装失败', error: '安装失败', cancelled: '已取消', not_started: '尚未开始', not_requested: '仅下载，不安装', verify: '核实安装结果', verifying: '核实安装结果', done: '主机处理完成，正在核验', verified: '安装完成（已核验）' };
    if (job.mode === 'download' && job.phase === 'completed') return '仅下载，文件已就绪';
    if (job.phase === 'cancelled') return '已取消';
    if (job.phase === 'waiting_console') return '等待主机上线';
    if (job.phase === 'ready_to_install') return '等待发起安装';
    if (data.state) return labels[data.state] || String(data.state);
    if (job.phase === 'installing') return '等待主机返回安装结果';
    if (job.phase === 'completed' && job.mode !== 'download') return '安装完成';
    return '等待前序阶段';
  }
  function jobRetry(job) {
    const retry = job.retry;
    if (!retry || typeof retry !== 'object') return null;
    const active = !TERMINAL.has(job.phase) && ['waiting', 'running'].includes(retry.state);
    const recovered = retry.state === 'recovered' && !['failed', 'interrupted', 'cancelled'].includes(job.phase);
    const exhausted = retry.state === 'exhausted' && ['failed', 'interrupted'].includes(job.phase);
    if (!active && !recovered && !exhausted) return null;
    const attempt = finite(retry.attempt);
    const maximum = finite(retry.max_attempts);
    const count = Number.isInteger(attempt) && attempt > 0 && Number.isInteger(maximum) && maximum >= attempt
      ? `（第 ${attempt}/${maximum} 次）` : '';
    const exhaustedTitle = Number.isInteger(attempt) && Number.isInteger(maximum) && maximum > 0 && attempt >= maximum
      ? '自动重试次数已用尽' : '自动重试已停止';
    const titles = { waiting: '等待自动重试', running: '正在自动重试', recovered: '自动重试成功，已恢复任务', exhausted: exhaustedTitle };
    return { ...retry, active, count, title: `${titles[retry.state]}${count}` };
  }
  function makeRetryNotice(job, retry) {
    const notice = el('div', `job-retry ${retry.state}`);
    notice.setAttribute('role', 'status');
    const title = el('p', 'job-retry-title');
    title.append(icon(retry.state === 'waiting' ? 'clock' : retry.state === 'recovered' ? 'check' : 'refresh'), el('span', '', retry.title));
    notice.append(title);
    if (retry.state === 'waiting') {
      const timestamp = finite(retry.next_retry_at);
      const next = timestamp !== null && timestamp > 0 ? new Date(timestamp * 1000) : null;
      const schedule = next && !Number.isNaN(next.getTime())
        ? `下次重试：${next.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })}`
        : '等待后台安排下一次重试';
      notice.append(el('p', 'job-retry-schedule', schedule));
    }
    if (retry.active || retry.state === 'exhausted') {
      notice.append(el('p', 'job-retry-note', job.archive
        ? '已完成的分卷保留，恢复后继续处理未完成分卷。'
        : '已完成下载的文件保留，未完成的文件可能重新下载。'));
    }
    if (typeof retry.message === 'string' && retry.message && (retry.active || !job.error)) {
      notice.append(el('p', 'job-retry-message', retry.message));
    }
    return notice;
  }
  function setJobFilter(filter) {
    state.jobFilter = filter;
    document.querySelectorAll('[data-job-filter]').forEach((node) => {
      const active = node.dataset.jobFilter === filter;
      node.classList.toggle('selected', active);
      node.setAttribute('aria-pressed', String(active));
    });
    document.querySelectorAll('[data-job-summary-filter]').forEach((node) => {
      node.classList.toggle('active', node.dataset.jobSummaryFilter === filter);
    });
    renderJobs();
  }
  function renderJobs() {
    const active = state.jobs.filter((j) => !TERMINAL.has(j.phase)).length;
    $('jobs-active-count').textContent = String(active).padStart(2, '0');
    $('jobs-completed-count').textContent = String(state.jobs.filter((j) => j.phase === 'completed' || existingBaseReused(j)).length).padStart(2, '0');
    $('jobs-attention-count').textContent = String(state.jobs.filter((j) => ATTENTION.has(j.phase)).length).padStart(2, '0');
    $('nav-jobs-count').textContent = String(active); $('nav-jobs-count').hidden = active === 0;
    const jobs = state.jobs.filter((j) => state.jobFilter === 'all' || (state.jobFilter === 'attention' ? ATTENTION.has(j.phase) : jobGroup(j) === state.jobFilter));
    const list = $('job-list');
    if (!jobs.length) { empty(list, state.jobs.length ? '这里暂时没有任务' : '还没有下载任务', state.jobs.length ? '选择其他筛选条件查看任务。' : '前往游戏资源库，选择安装包后开始下载。', 'download', state.jobs.length ? null : { text: '浏览资源库', icon: 'library', run: () => showPage('library') }); return; }
    const focusedKey = document.activeElement?.dataset?.focusKey;
    const fragment = document.createDocumentFragment();
    const planContainers = new Map(); const orderedJobs = []; const seenPlans = new Set();
    for (const job of jobs) {
      if (!job.plan_id) { orderedJobs.push(job); continue; }
      if (seenPlans.has(String(job.plan_id))) continue;
      seenPlans.add(String(job.plan_id));
      orderedJobs.push(...jobs.filter((item) => String(item.plan_id) === String(job.plan_id)).sort((a, b) => (finite(a.component_order) ?? 0) - (finite(b.component_order) ?? 0)));
    }
    for (const job of orderedJobs) {
      let destination = fragment;
      if (job.plan_id) {
        const planId = String(job.plan_id);
        if (!planContainers.has(planId)) {
          const members = state.jobs.filter((item) => String(item.plan_id) === planId);
          const plan = state.plans.find((item) => String(item.id) === planId);
          const group = el('section', 'install-plan'); group.setAttribute('aria-label', `${plan?.title || job.title || '游戏'}的安装计划`);
          const title = el('div', 'install-plan-title'); title.append(el('p', 'eyebrow', plan?.mode === 'download' ? 'DOWNLOAD PLAN' : 'INSTALL PLAN'), el('h3', '', plan?.title || job.title || '游戏安装计划'));
          const summary = el('div', 'install-plan-summary');
          summary.append(el('strong', '', `${members.filter((item) => item.phase === 'completed' || existingBaseReused(item)).length} / ${members.length} 项完成`), el('span', '', '游戏本体 → 升级补丁 → DLC'));
          const header = el('header', 'install-plan-header'); header.append(title, summary); group.append(header);
          if (members.some((item) => item.dependency_state === 'blocked')) group.append(el('p', 'install-plan-notice', '部分内容等待前置安装核验。前置任务失败时，后续内容会保留并等待处理。'));
          const items = el('div', 'install-plan-items'); group.append(items); fragment.append(group); planContainers.set(planId, items);
        }
        destination = planContainers.get(planId);
      }
      const retry = jobRetry(job);
      const waitingRetry = retry?.state === 'waiting';
      const reusedBase = existingBaseReused(job);
      const installComplete = reusedBase || (job.phase === 'completed' && job.mode !== 'download');
      const compactDone = (reusedBase || job.phase === 'completed') && !job.error && !job.cleanup_error && !retry?.active;
      const planHasActiveSibling = !!job.plan_id && state.jobs.some((item) => String(item.plan_id) === String(job.plan_id) && !TERMINAL.has(item.phase));
      const card = el('article', `job-card${compactDone ? ' is-compact-done' : ATTENTION.has(job.phase) ? ' is-attention' : !TERMINAL.has(job.phase) ? ' is-active' : ''}`);
      const header = el('div', 'job-card-header');
      const symbol = el('span', 'job-package-icon'); symbol.append(icon('package'));
      const heading = el('div', 'job-header-text');
      if (job.component_role) heading.append(componentBadge(job.component_role));
      heading.append(el('h3', '', job.plan_id ? job.component_label || job.filename || COMPONENT_ROLES[componentRole(job.component_role)] : job.title || job.filename || '下载任务'), el('p', 'job-filename', job.filename || '等待文件信息'));
      const phaseClass = waitingRetry ? 'waiting' : job.phase === 'completed' || reusedBase ? 'completed' : ['failed', 'interrupted'].includes(job.phase) ? 'failed' : ['ready_to_install', 'waiting_console', 'awaiting_package'].includes(job.phase) ? 'waiting' : !TERMINAL.has(job.phase) ? 'active' : '';
      const phase = el('span', `job-phase ${phaseClass}`, job.dependency_state === 'blocked' && !TERMINAL.has(job.phase) ? '等待前置内容' : retry?.active ? retry.title : PHASES[job.phase] || job.phase || '等待状态');
      header.append(symbol, heading, phase); card.append(header);
      const work = reusedBase ? '使用已安装本体，已跳过下载' : retry?.active ? retry.title : currentJobWork(job);
      if (work) { const current = el('p', `job-current-work${job.phase === 'queued' ? ' queued' : ''}`); current.append(icon(job.phase === 'queued' || waitingRetry ? 'clock' : 'info'), el('span', '', work)); card.append(current); }
      const bodyHost = compactDone && planHasActiveSibling ? el('div', 'job-collapse-body') : card;
      if (bodyHost !== card) {
        const collapse = el('details', 'job-collapse');
        const summary = el('summary', 'job-collapse-summary');
        summary.append(el('span', '', reusedBase ? '已复用主机本体 · 点击展开核验与阶段详情' : '此组件已完成 · 点击展开进度与安装路径'), el('span', '', '详情 ▾'));
        collapse.append(summary, bodyHost);
        card.append(collapse);
      }
      const stages = el('div', `job-progress${job.archive ? ' has-extraction' : ''}`);
      const transfer = progressData(job.transfer);
      const download = progressData(job.download);
      const downloadDone = AFTER_DOWNLOAD.has(job.phase) || download.percent === 100;
      const transferDone = transfer.percent === 100 || (job.phase === 'completed' && job.mode !== 'download');
      stages.append(makeProgressStage('1', job.download_backend === 'fnos' ? '飞牛百度 → NAS' : '百度 → NAS', download, { current: job.phase === 'downloading' && !waitingRetry, done: downloadDone, idleText: waitingRetry ? '等待自动重试' : job.phase === 'transferring_cloud' ? '正在转存网盘资源' : job.phase === 'validating' ? '正在检查资源' : '等待下载', speed: waitingRetry ? null : job.download?.speed_bps }));
      if (job.archive) {
        const extracting = job.phase === 'extracting';
        const inspecting = job.phase === 'inspecting_archive';
        const verificationState = inspecting || ['failed', 'interrupted', 'cancelled'].includes(job.phase);
        const verifyingCrc = verificationState && job.extraction?.state === 'verifying_crc';
        const verifyingVolumes = verificationState && job.extraction?.state === 'verifying_volumes';
        const showingVerification = inspecting || verifyingCrc || verifyingVolumes;
        const done = ['ready_to_install', 'waiting_console', 'installing', 'completed'].includes(job.phase) || ['completed', 'extracted', 'done'].includes(job.extraction?.state);
        const reportedPercent = finite(job.extraction?.percent);
        const crcPercent = verifyingCrc && reportedPercent !== null && reportedPercent >= 0 && reportedPercent <= 100 ? reportedPercent : null;
        const extractionData = showingVerification ? { received: null, total: null, percent: crcPercent } : progressData(job.extraction);
        const extraction = makeProgressStage('2', showingVerification ? 'NAS 校验' : 'NAS 解压', extractionData, { current: extracting || inspecting, done, idleText: job.phase === 'awaiting_package' ? '请先选择压缩包中的安装包' : '等待压缩包下载完成' });
        if (showingVerification) {
          const checked = finite(job.extraction?.checked_volumes); const total = finite(job.extraction?.total_volumes);
          const validCounts = Number.isInteger(checked) && checked >= 0 && Number.isInteger(total) && total > 0 && checked <= total;
          extraction.querySelector('.stage-value').textContent = verifyingCrc ? crcPercent === null ? '校验中' : `校验 ${crcPercent}%` : verifyingVolumes ? validCounts ? `${checked} / ${total} 卷` : '复核中' : '检查中';
          extraction.querySelector('.stage-detail').textContent = verifyingCrc ? '测试完整归档，并核对全部分卷；完成后还需复核分卷与解压' : verifyingVolumes ? '归档测试已通过，正在逐卷复核本地 SHA-256；尚未开始解压' : '读取压缩包并检查可用安装包';
        }
        if (job.phase === 'awaiting_package') { extraction.querySelector('.stage-value').textContent = '待选择'; extraction.querySelector('.stage-detail').textContent = `发现 ${Array.isArray(job.extraction?.packages) ? job.extraction.packages.length : 0} 个安装包，请选择需要的内容`; }
        stages.append(extraction);
      }
      const transferStage = makeProgressStage(job.archive ? '3' : '2', 'NAS → PS5', transfer, { current: job.phase === 'installing' && !transferDone, done: transferDone, idleText: job.mode === 'download' ? '仅下载模式' : '等待传输' });
      if (job.installation?.reused === true && job.phase === 'completed') {
        transferStage.querySelector('.stage-value').textContent = '无需传输';
        transferStage.querySelector('progress').remove();
        transferStage.querySelector('.stage-detail').textContent = '复用并核验主机上已有安装';
      }
      stages.append(transferStage);
      if (reusedBase) {
        for (const stage of stages.querySelectorAll('.progress-stage')) {
          stage.classList.remove('done', 'current'); stage.classList.add('skipped');
          stage.querySelector('.stage-value').textContent = '已跳过'; stage.querySelector('progress')?.remove();
          stage.querySelector('.stage-detail').textContent = '使用已安装本体，无需此步骤';
          stage.querySelector('.stage-number').textContent = '—';
        }
      }
      const install = el('div', `progress-stage${job.phase === 'installing' ? ' current' : ''}${installComplete ? ' done' : ''}`);
      const installHeader = el('div', 'stage-header'); const installTitle = el('span', 'stage-title'); installTitle.append(el('span', 'stage-number', installComplete ? '✓' : job.archive ? '4' : '3'), document.createTextNode(reusedBase ? 'PS5 已有本体' : 'PS5 安装')); installHeader.append(installTitle);
      const installStatus = el('div', `installation-state${installComplete ? ' is-complete' : ''}`); installStatus.append(el('span', `status-dot${job.phase === 'installing' ? ' pulse' : installComplete ? ' good' : ''}`), el('span', '', installationLabel(job)));
      install.append(installHeader, installStatus, el('p', 'stage-detail', reusedBase ? '已核对主机登记及本体文件，后续继续补丁与 DLC' : '以主机返回的安装结果为准')); stages.append(install); bodyHost.append(stages);
      const verification = reusedBase ? null : makeVerificationProgress(job); if (verification) bodyHost.append(verification);
      const details = el('div', 'job-details');
      if (job.verification_method === 'package_integrity' && !reusedBase) {
        const proof = el('p', 'job-verdict');
        proof.append(icon('info'), el('span', '', '安装包内部完整性校验已通过'));
        details.append(proof);
      }
      if (job.archive && !reusedBase) {
        const archive = job.archive;
        const counts = finite(archive.volumes_count);
        const downloaded = finite(archive.downloaded_volumes);
        const info = el('p', 'job-archive-info');
        info.append(icon('package'), el('span', '', `${String(archive.kind || '压缩包').toUpperCase()}${counts !== null ? ` · 已下载 ${downloaded ?? 0} / ${counts} 卷` : ''}${archive.current_volume && (job.phase === 'downloading' || retry?.active) ? ` · 当前 ${archive.current_volume}` : ''}`));
        details.append(info);
        if (typeof archive.verification_note === 'string' && archive.verification_note) {
          const verification = el('p', 'job-verdict job-archive-verification'); verification.append(icon('info'), el('span', '', archive.verification_note)); details.append(verification);
        }
        if (job.extraction?.selected_name) details.append(el('p', 'job-extracted-name', `提取安装包：${job.extraction.selected_name}`));
      }
      const result = job.installation || {};
      if (result.verdict) { const verdict = el('p', 'job-verdict'); const verdictLabels = { reused: '已核验并复用主机上已有的安装', installed: '主机已确认安装成功', verified: '安装结果已核验', success: '安装成功', completed: '安装完成', failed: '安装结果未通过核验' }; verdict.append(icon('info'), el('span', '', verdictLabels[result.verdict] || result.verdict)); details.append(verdict); }
      if (typeof result.verification_note === 'string' && result.verification_note) { const note = el('p', 'job-verdict job-installation-verification'); note.append(icon('info'), el('span', '', result.verification_note)); details.append(note); }
      if (result.path) { const path = el('div', 'job-path'); path.append(icon('storage')); if (result.medium === 'M.2') path.append(el('span', 'storage-tag', 'M.2')); const pathText = el('span'); pathText.append(el('span', '', '实际安装路径 '), el('code', '', result.path)); path.append(pathText); details.append(path); }
      if (job.can_cancel === false && !TERMINAL.has(job.phase) && !['ready_to_install', 'cancelling'].includes(job.phase)) {
        const note = el('p', 'job-verdict'); note.append(icon('info'), el('span', '', '安装请求已提交，暂不能安全取消；请等待主机结果及核验。')); details.append(note);
      }
      if (retry) details.append(makeRetryNotice(job, retry));
      const filing = job.cloud_filing;
      if (filing?.status === 'not_moved' || filing?.status === 'filed') {
        const filed = filing.status === 'filed';
        const note = el('p', 'job-archive-info');
        note.append(icon(filed ? 'folder' : 'info'), el('span', '', [
          filed ? '网盘文件已归档' : '网盘文件保留在原位置',
          typeof filing.message === 'string' ? filing.message : '',
          filed && typeof filing.path === 'string' ? filing.path : '',
        ].filter(Boolean).join(' · ')));
        details.append(note);
      }
      if (job.error && !retry?.active) details.append(el('p', 'job-error', typeof job.error === 'string' ? job.error : JSON.stringify(job.error)));
      if (job.cleanup_state || job.cleanup_error || job.cleaned_at || job.cleanup_at) {
        const checking = job.cleanup_state === 'checking';
        const cleaned = job.cleanup_state === 'cleaned' || !!job.cleaned_at;
        const cleanup = el('p', `job-cleanup${!checking && !cleaned && job.cleanup_error ? ' error' : ''}`); let text;
        if (checking) text = '正在核验并清理 NAS 缓存，较大文件需要一些时间';
        else if (cleaned) text = `NAS 安装包已清理${job.cleaned_at ? ` · ${dateText(job.cleaned_at, true)}` : ''}`;
        else if (job.cleanup_error) text = `文件清理未完成：${job.cleanup_error}`;
        else {
          const raw = typeof job.cleanup_at === 'number' && job.cleanup_at < 1e12 ? job.cleanup_at * 1000 : job.cleanup_at;
          const due = job.cleanup_at && Number.isFinite(new Date(raw).getTime()) && new Date(raw).getTime() <= Date.now();
          text = due ? `等待清理 NAS 安装包 · 计划时间 ${dateText(job.cleanup_at)}` : job.cleanup_at ? `预计清理 NAS 安装包 · ${dateText(job.cleanup_at)}` : '等待清理 NAS 安装包';
        }
        cleanup.append(icon('clock'), el('span', '', text)); details.append(cleanup);
      }
      if (details.childElementCount) bodyHost.append(details);
      if (job.plan_id && job.component_role === 'base' && job.can_cancel === true && job.can_use_installed_base !== true) card.append(el('p', 'job-reuse-hint', '本体已经安装？先取消当前本体任务，等待停止后可选择“使用已安装本体”，继续补丁与 DLC。'));
      const footer = el('div', 'job-card-footer'); const meta = el('div', 'job-card-meta'); meta.append(el('span', 'mode-label', reusedBase ? '复用已安装本体' : job.mode === 'download' ? '仅下载' : '下载并安装'), el('span', '', `创建于 ${dateText(job.created_at, true)}`));
      if (job.updated_at) meta.append(el('span', '', `状态更新 ${clockText(job.updated_at)}`));
      const actions = el('div', 'job-card-actions');
      const addAction = (name, label, style, symbolName) => {
        const action = button(label, style, () => jobAction(job, name), symbolName); action.dataset.focusKey = `${job.id}:${name}`; action.disabled = state.pendingActions.has(String(job.id)); actions.append(action);
      };
      if (job.plan_id && job.component_role === 'base' && job.can_use_installed_base === true) {
        const reuse = button('使用已安装本体', 'primary', () => openReuseBase(job), 'console'); reuse.dataset.focusKey = `${job.id}:reuse-base`; reuse.disabled = state.pendingActions.has(String(job.id)); actions.append(reuse);
      } else if (job.plan_id && job.component_role === 'base' && job.can_cancel === true) {
        const stop = button('停止后复用本体', 'secondary', () => stopBaseForReuse(job), 'console'); stop.dataset.focusKey = `${job.id}:stop-reuse-base`; stop.disabled = state.pendingActions.has(String(job.id)); actions.append(stop);
      }
      if (job.phase === 'ready_to_install' || (job.phase === 'completed' && job.mode === 'download' && !job.cleaned_at)) addAction('install', '安装到 PS5', 'primary', 'play');
      if (job.phase === 'awaiting_package') {
        const select = button('选择安装包', 'primary', () => openPackageChoice(job), 'package'); select.dataset.focusKey = `${job.id}:select-package`; select.disabled = state.pendingActions.has(String(job.id)); actions.append(select);
      }
      if (['failed', 'interrupted'].includes(job.phase)) addAction(job.can_recheck === true ? 'recheck' : 'retry', job.can_recheck === true ? '重新核验' : '重试', 'secondary', 'refresh');
      if (job.archive && job.can_recheck !== true && ['failed', 'interrupted'].includes(job.phase)) {
        const password = button('修改密码并重试', 'secondary', () => openPasswordRetry(job), 'lock'); password.dataset.focusKey = `${job.id}:password-retry`; password.disabled = state.pendingActions.has(String(job.id)); actions.append(password);
      }
      if (job.can_cancel === true) addAction('cancel', '取消', 'secondary', 'close');
      if (Array.isArray(job.package_bundle) && job.package_bundle.length && !reusedBase) {
        const bundle = el('div', 'package-bundle'); bundle.append(el('h4', '', `压缩包内安装包 · ${job.package_bundle.filter((item) => item.state === 'completed').length} / ${job.package_bundle.length} 项完成`));
        const items = el('ol', 'package-bundle-list');
        const stopped = ['failed', 'interrupted', 'cancelled'].includes(job.phase);
        for (const item of job.package_bundle) {
          const row = el('li', 'package-bundle-item'); row.append(el('span', 'package-bundle-name', item.name || '安装包'));
          const current = String(item.id) === String(job.bundle_current);
          let detail = item.state === 'ready' ? '等待安装' : stopped ? '尚未处理' : '等待处理';
          let statusClass = '';
          if (item.state === 'completed') {
            detail = job.mode === 'download' ? '已解压' : '安装完成';
            statusClass = ' completed';
          } else if (current) {
            detail = currentJobWork(job) || PHASES[job.phase] || '等待任务状态';
            if (job.phase === 'failed' || job.phase === 'interrupted') statusClass = ' failed';
          }
          row.append(el('span', 'package-bundle-state' + statusClass, detail));
          const transfer = progressData(item.transfer);
          if (transfer.total > 0 && transfer.received !== null) row.append(el('small', '', `传输 ${bytes(transfer.received)} / ${bytes(transfer.total)}${transfer.percent !== null ? ` · ${transfer.percent.toFixed(1)}%` : ''}`));
          items.append(row);
        }
        bundle.append(items); card.append(bundle);
      }
      footer.append(meta, actions); card.append(footer); destination.append(card);
    }
    list.replaceChildren(fragment);
    refreshJobTimes();
    if (focusedKey) [...list.querySelectorAll('[data-focus-key]')].find((node) => node.dataset.focusKey === focusedKey)?.focus({ preventScroll: true });
  }
  function maybeOpenStoppedBase() {
    const intent = state.reuseBaseAfterStop;
    if (!intent || intent.session !== state.sessionSeq || !state.authenticated) return;
    const job = state.jobs.find((item) => String(item.id) === intent.jobId);
    if (!job || ['completed', 'skipped'].includes(job.phase)) { state.reuseBaseAfterStop = null; return; }
    if (job.can_use_installed_base === true) { state.reuseBaseAfterStop = null; void openReuseBase(job); }
  }
  async function stopBaseForReuse(job) {
    if (job.can_cancel !== true || !job.plan_id || job.component_role !== 'base' || state.pendingActions.has(String(job.id))) return;
    state.reuseBaseAfterStop = { jobId: String(job.id), session: state.sessionSeq };
    await jobAction(job, 'cancel'); maybeOpenStoppedBase();
    if (state.reuseBaseAfterStop) toast('已请求停止本体任务，确认停止后将打开已安装本体选择。');
  }
  async function openReuseBase(job) {
    if (!job.plan_id || job.component_role !== 'base' || job.can_use_installed_base !== true || state.reuseBaseSubmitting) return;
    const selection = { jobId: String(job.id), planId: String(job.plan_id), titleId: '', items: [], seq: ++state.reuseBaseSeq, session: state.sessionSeq };
    state.reuseBase = selection;
    $('reuse-base-game').textContent = job.title || '游戏安装计划'; $('reuse-base-submit').disabled = true;
    showError('reuse-base-error', ''); loading($('reuse-base-list'), '正在读取 PS5 已安装本体…'); $('reuse-base-dialog').showModal();
    const current = () => state.authenticated && state.reuseBase === selection && state.sessionSeq === selection.session && selection.seq === state.reuseBaseSeq;
    try {
      const data = await api('/api/console/apps', { timeout: 60000 });
      if (!current()) return;
      if (!Array.isArray(data.titles) || data.incomplete === true || data.registration_complete !== true) throw new Error('主机已安装游戏信息不完整，请确认主机在线后重试。');
      selection.items = data.titles.filter((item) => item.registration_verified === true && !item.system && !item.image_backed && String(item.origin || item.source || '').toLowerCase() === 'pkg' && /^[A-Z0-9]{9}$/.test(String(item.title_id || '')));
      const list = $('reuse-base-list'); list.replaceChildren();
      if (!selection.items.length) { empty(list, '没有可复用的已安装本体', '需要已在主机登记的游戏包；挂载内容、系统条目或未完成登记的文件不在此列表。', 'console'); return; }
      for (const item of selection.items) {
        const row = el('label', 'package-choice-row'); const input = el('input'); input.type = 'radio'; input.name = 'reuse-base-title'; input.value = String(item.title_id);
        input.addEventListener('change', () => { if (!current() || state.reuseBaseSubmitting) return; selection.titleId = String(item.title_id); $('reuse-base-submit').disabled = false; showError('reuse-base-error', ''); });
        const text = el('span'); text.append(el('strong', '', item.title_name || item.title || item.title_id), el('small', '', `${item.title_id}${item.storage ? ` · ${storageLabel(item.storage)}` : ''}`));
        row.append(input, icon('console'), text); list.append(row);
      }
    } catch (error) { if (current()) { $('reuse-base-list').replaceChildren(); showError('reuse-base-error', errorText(error)); } }
  }
  async function submitReuseBase(event) {
    event.preventDefault(); const selection = state.reuseBase;
    if (!selection?.titleId || state.reuseBaseSubmitting || !selection.items.some((item) => item.title_id === selection.titleId)) return;
    const job = state.jobs.find((item) => String(item.id) === selection.jobId);
    if (!job || job.plan_id !== selection.planId || job.can_use_installed_base !== true) { showError('reuse-base-error', '本体任务状态已变化，请等待下载停止后刷新任务，再选择复用。'); return; }
    state.reuseBaseSubmitting = true; state.pendingActions.add(selection.jobId); renderJobs();
    $('reuse-base-list').querySelectorAll('input').forEach((input) => { input.disabled = true; });
    setBusy($('reuse-base-submit'), true, '正在核验已有本体…'); showError('reuse-base-error', '');
    try {
      const plan = await api(`/api/install-plans/${encodeURIComponent(selection.planId)}/use-installed-base`, { method: 'POST', body: { title_id: selection.titleId }, timeout: 60000 });
      if (state.sessionSeq !== selection.session || !state.authenticated) return;
      if (String(plan?.id) !== selection.planId || !Array.isArray(plan.components)) throw new Error('未收到本体复用确认，请刷新任务查看实际状态。');
      const updated = plan.components.find((item) => String(item.id) === selection.jobId);
      if (!updated || !existingBaseReused(updated)) throw new Error('主机尚未确认本体可复用，已保留原任务。');
      const members = new Map(plan.components.map((item) => [String(item.id), item]));
      state.jobs = state.jobs.map((item) => members.get(String(item.id)) || item);
      state.plans = [...state.plans.filter((item) => String(item.id) !== selection.planId), plan];
      if (state.reuseBase === selection) $('reuse-base-dialog').close();
      toast('使用已安装本体，已跳过下载；继续处理后续补丁与 DLC');
      try { await loadJobs(true); } catch (_) { toast('本体复用已确认，任务列表稍后自动刷新。'); }
    } catch (error) { if (state.reuseBase === selection) showError('reuse-base-error', errorText(error)); else toast(errorText(error), true); }
    finally { state.reuseBaseSubmitting = false; state.pendingActions.delete(selection.jobId); setBusy($('reuse-base-submit'), false); $('reuse-base-submit').disabled = !state.reuseBase?.titleId; $('reuse-base-list').querySelectorAll('input').forEach((input) => { input.disabled = false; }); renderJobs(); }
  }
  async function jobAction(job, action) {
    const key = String(job.id);
    if (state.pendingActions.has(key)) return;
    state.pendingActions.add(key); renderJobs();
    try {
      const updated = await api(`/api/jobs/${encodeURIComponent(key)}/${action}`, { method: 'POST', body: {} });
      if (updated && updated.id !== undefined) state.jobs = state.jobs.map((item) => String(item.id) === key ? updated : item);
      toast({ cancel: '已提交取消请求', install: '安装任务已提交', retry: '已重新加入任务队列', recheck: '已提交安装结果核验，沿用已有安装任务' }[action]);
      await loadJobs(true);
    } catch (error) { toast(errorText(error), true); }
    finally { state.pendingActions.delete(key); renderJobs(); }
  }

  function openPackageChoice(job) {
    if (state.pendingActions.has(String(job.id)) || state.packageSubmitting) return;
    const single = ['base', 'update'].includes(job.component_role);
    state.packageChoice = { jobId: String(job.id), selectedId: null, selectedIds: new Set(), single };
    $('package-choice-title').textContent = '选择压缩包中的安装包';
    $('package-choice-game').textContent = job.title || job.filename || '下载任务';
    $('package-choice-note').textContent = single ? '本体或升级补丁请选择一个所需版本。实际类型与兼容性将在安装前核对。' : `可多选所需 PKG / FPKG，${job.mode === 'download' ? '依次解压到 NAS' : '依次解压、核对并安装'}。全部所选安装包完成后，这项内容才会显示完成。`;
    $('package-choice-submit').textContent = job.mode === 'download' ? '解压所选安装包' : '解压并继续安装';
    $('package-choice-submit').disabled = true;
    showError('package-choice-error', '');
    const choices = Array.isArray(job.extraction?.packages) ? job.extraction.packages : [];
    const list = $('package-choice-list'); list.replaceChildren();
    list.setAttribute('role', single ? 'radiogroup' : 'group');
    if (!single && choices.length) {
      const toolbar = el('div', 'package-choice-toolbar');
      const selectAll = button('全选', 'text-button', () => {
        if (state.packageSubmitting || state.packageChoice?.jobId !== String(job.id)) return;
        state.packageChoice.selectedIds = new Set(choices.map((item) => String(item.id)));
        list.querySelectorAll('input').forEach((input) => { input.checked = true; }); $('package-choice-submit').disabled = false;
      });
      const clear = button('清空', 'text-button', () => {
        if (state.packageSubmitting || state.packageChoice?.jobId !== String(job.id)) return;
        state.packageChoice.selectedIds.clear(); list.querySelectorAll('input').forEach((input) => { input.checked = false; }); $('package-choice-submit').disabled = true;
      });
      toolbar.append(selectAll, clear); list.append(toolbar);
    }
    if (!choices.length) empty(list, '暂无可选择的安装包', '关闭窗口并刷新任务状态后重试。', 'package');
    for (const candidate of choices) {
      const row = el('label', 'package-choice-row');
      const radio = el('input'); radio.type = single ? 'radio' : 'checkbox'; radio.name = 'archive-package'; radio.value = String(candidate.id);
      radio.addEventListener('change', () => {
        if (state.packageChoice?.jobId !== String(job.id) || state.packageSubmitting) return;
        if (single) { state.packageChoice.selectedIds = new Set([String(candidate.id)]); state.packageChoice.selectedId = String(candidate.id); }
        else if (radio.checked) state.packageChoice.selectedIds.add(String(candidate.id)); else state.packageChoice.selectedIds.delete(String(candidate.id));
        $('package-choice-submit').disabled = !state.packageChoice.selectedIds.size; showError('package-choice-error', '');
      });
      const text = el('span'); text.append(el('strong', '', candidate.name || '安装包'), el('small', '', bytes(candidate.size)));
      row.append(radio, icon('package'), text); list.append(row);
    }
    $('package-choice-dialog').showModal();
  }
  async function submitPackageChoice(event) {
    event.preventDefault();
    const selection = state.packageChoice;
    const packageIds = selection ? [...(selection.selectedIds || (selection.selectedId ? [selection.selectedId] : []))] : [];
    if (!packageIds.length || state.packageSubmitting || state.pendingActions.has(selection.jobId)) return;
    const job = state.jobs.find((item) => String(item.id) === selection.jobId);
    if (!job || job.phase !== 'awaiting_package' || packageIds.some((id) => !(job.extraction?.packages || []).some((item) => String(item.id) === id)) || (['base', 'update'].includes(job.component_role) && packageIds.length > 1)) { showError('package-choice-error', '任务或候选安装包已变化，请关闭窗口并重新选择。'); return; }
    state.packageSubmitting = true; state.pendingActions.add(selection.jobId); renderJobs();
    $('package-choice-list').querySelectorAll('input').forEach((input) => { input.disabled = true; });
    setBusy($('package-choice-submit'), true, '正在提交…'); showError('package-choice-error', '');
    try {
      const updated = await api(`/api/jobs/${encodeURIComponent(selection.jobId)}/${packageIds.length > 1 ? 'select-packages' : 'select-package'}`, { method: 'POST', body: packageIds.length > 1 ? { package_ids: packageIds } : { package_id: packageIds[0] } });
      if (updated?.id !== undefined) state.jobs = state.jobs.map((item) => String(item.id) === selection.jobId ? updated : item);
      if (state.packageChoice === selection) $('package-choice-dialog').close();
      toast('已选择安装包，NAS 将继续解压'); await loadJobs(true);
    } catch (error) { if (state.packageChoice === selection) showError('package-choice-error', errorText(error)); else toast(errorText(error), true); }
    finally { state.packageSubmitting = false; state.pendingActions.delete(selection.jobId); setBusy($('package-choice-submit'), false); $('package-choice-submit').disabled = !state.packageChoice?.selectedIds?.size; $('package-choice-list').querySelectorAll('input').forEach((input) => { input.disabled = false; }); renderJobs(); }
  }
  function openPasswordRetry(job) {
    if (state.pendingActions.has(String(job.id)) || state.passwordRetrySubmitting) return;
    state.passwordRetryJob = String(job.id);
    $('archive-retry-game').textContent = job.title || job.filename || '下载任务';
    $('archive-retry-password').value = '';
    showError('archive-retry-error', '');
    $('archive-retry-dialog').showModal(); $('archive-retry-password').focus();
  }
  async function submitPasswordRetry(event) {
    event.preventDefault();
    const jobId = state.passwordRetryJob;
    if (!jobId || state.passwordRetrySubmitting || state.pendingActions.has(jobId)) return;
    const job = state.jobs.find((item) => String(item.id) === jobId);
    if (!job?.archive || !['failed', 'interrupted'].includes(job.phase)) { showError('archive-retry-error', '任务状态已变化，请关闭窗口后检查任务。'); return; }
    const password = $('archive-retry-password').value;
    state.passwordRetrySubmitting = true; state.pendingActions.add(jobId); renderJobs();
    $('archive-retry-password').disabled = true;
    setBusy($('archive-retry-submit'), true, '正在提交…'); showError('archive-retry-error', '');
    try {
      const updated = await api(`/api/jobs/${encodeURIComponent(jobId)}/retry`, { method: 'POST', body: { archive_password: password } });
      if (updated?.id !== undefined) state.jobs = state.jobs.map((item) => String(item.id) === jobId ? updated : item);
      if (state.passwordRetryJob === jobId) $('archive-retry-dialog').close();
      toast('已更新解压密码，任务重新加入队列'); await loadJobs(true);
    } catch (error) { if (state.passwordRetryJob === jobId) showError('archive-retry-error', errorText(error)); else toast(errorText(error), true); }
    finally { state.passwordRetrySubmitting = false; state.pendingActions.delete(jobId); $('archive-retry-password').disabled = false; setBusy($('archive-retry-submit'), false); renderJobs(); }
  }

  function resetCloudAccounts(clear = false) {
    state.cloudSeq += 1;
    state.cloudConfigSeq += 1; state.cloudConfigSaving = false;
    stopCloudAuthPolling();
    clearTimeout(state.cloudTimer); state.cloudTimer = null;
    state.cloudRequest = null; state.cloudLoading = false;
    if (clear) {
      state.cloudAccount = null; state.cloudError = ''; state.cloudStale = false; state.fnosAccount = null; state.fnosError = ''; state.fnosStale = false;
      state.cloudConfig = null; state.cloudConfigError = ''; state.cloudConfigDirty = false; state.cloudChannelDirty = false;
      state.cloudAuth = null; state.cloudAuthChannel = null; state.cloudAuthError = '';
      for (const id of ['fnos-address-input', 'fnos-root-input', 'fnos-mapping-input', 'cloud-auth-code']) $(id).value = '';
      $('cloud-auth-accepted').checked = false;
      for (const id of ['cloud-channel-feedback', 'fnos-config-feedback']) $(id).textContent = '';
    }
    if ($('cloud-auth-dialog').open) $('cloud-auth-dialog').close();
    renderCloudAccounts();
  }
  function scheduleCloudCheck() {
    clearTimeout(state.cloudTimer); state.cloudTimer = null;
    if (state.authenticated && state.page === 'cloud') state.cloudTimer = setTimeout(() => loadCloudAccounts(), 60000);
  }
  async function loadCloudAccounts(force = false) {
    if (!state.authenticated || state.page !== 'cloud') return;
    if (state.cloudRequest) return state.cloudRequest;
    clearTimeout(state.cloudTimer); state.cloudTimer = null;
    const sequence = ++state.cloudSeq, session = state.sessionSeq, token = state.token;
    const current = () => state.authenticated && state.page === 'cloud' && state.sessionSeq === session && state.token === token && state.cloudSeq === sequence;
    state.cloudLoading = true; renderCloudAccounts();
    const baiduRequest = (async () => {
      try {
        const data = await api(force ? '/api/cloud/baidu/check' : '/api/cloud/accounts', { ...(force ? { method: 'POST', body: {} } : {}), timeout: 35000, lockOnUnauthorized: false });
        if (!current()) return;
        const account = force ? data : Array.isArray(data?.items) ? data.items.find((item) => item?.id === 'baidu') : null;
        if (!account || account.id !== 'baidu' || !['valid', 'expired', 'not_authorized', 'unknown', 'not_checked'].includes(account.auth_state)) throw new Error('Invalid account response');
        if (account.auth_state === 'unknown' && account.error && state.cloudAccount?.username && !account.username) {
          // Keep a recognizable last account, clearly marked as stale below.
          state.cloudError = '本次检测未能确认授权状态，请稍后重试。';
          state.cloudStale = true;
        } else {
          state.cloudAccount = account;
          state.cloudStale = false;
          state.cloudError = account.error ? '本次检测未能完成，授权与连接结果请分别查看。' : '';
        }
      } catch (error) {
        if (!current()) return;
        if (error.httpStatus === 401) { lockApp('访问密钥已失效，请重新输入。'); return; }
        state.cloudError = error.httpStatus === 403 ? '无权读取网盘账号，请检查商店访问权限后重试。' : '检测失败，暂时无法确认网盘状态，请稍后重试。';
        state.cloudStale = true;
      }
    })();
    const fnosRequest = (async () => {
      try {
        const account = await api(force ? '/api/cloud/fnos/check' : '/api/cloud/fnos', { ...(force ? { method: 'POST', body: {} } : {}), timeout: 35000, lockOnUnauthorized: false });
        if (!current()) return;
        if (account?.id !== 'fnos' || typeof account.configured !== 'boolean' || !['valid', 'not_authorized', 'unknown', 'not_checked'].includes(account.auth_state)) throw new Error('Invalid fnOS response');
        if (account.auth_state === 'unknown' && account.error && state.fnosAccount?.username && !account.username) {
          state.fnosStale = true;
          state.fnosError = '本次检测未能确认飞牛连接状态，请稍后重试。';
        } else {
          state.fnosAccount = account; state.fnosStale = false;
          state.fnosError = account.error ? '飞牛检测未完成，请检查 NAS 上的应用授权与连接配置。' : '';
        }
      } catch (error) {
        if (!current()) return;
        if (error.httpStatus === 401) { lockApp('访问密钥已失效，请重新输入。'); return; }
        state.fnosStale = true;
        state.fnosError = error.httpStatus === 403 ? '无权读取飞牛连接，请检查商店访问权限。' : '暂时无法确认飞牛连接状态，请稍后检测。';
      }
    })();
    const configGeneration = state.cloudConfigSeq;
    const configRequest = (async () => {
      if (state.cloudConfigSaving) return;
      try {
        const config = await api('/api/cloud/config', { lockOnUnauthorized: false });
        if (!current() || state.cloudConfigSeq !== configGeneration || state.cloudConfigSaving) return;
        acceptCloudConfig(config);
      } catch (error) {
        if (!current() || state.cloudConfigSeq !== configGeneration) return;
        if (error.httpStatus === 401) { lockApp('访问密钥已失效，请重新输入。'); return; }
        state.cloudConfigError = '无法读取网盘配置，请重新检测后再修改。';
      }
    })();
    const request = Promise.allSettled([baiduRequest, fnosRequest, configRequest]).finally(() => {
      if (current()) { state.cloudLoading = false; renderCloudAccounts(); scheduleCloudCheck(); }
    });
    state.cloudRequest = request;
    try { await request; } finally { if (state.cloudRequest === request) state.cloudRequest = null; }
  }
  function renderCloudAccounts() {
    const account = state.cloudAccount;
    const labels = { valid: '授权有效', expired: '授权已过期', not_authorized: '尚未授权', unknown: '授权状态待确认', not_checked: '尚未检测' };
    const auth = state.cloudStale ? 'unknown' : account?.auth_state || 'not_checked';
    setPill('cloud-auth-state', state.cloudLoading ? '正在检测…' : labels[auth], state.cloudLoading ? '' : auth === 'valid' ? 'good' : auth === 'expired' ? 'bad' : ['unknown', 'not_authorized'].includes(auth) ? 'warn' : '');
    $('cloud-username').textContent = typeof account?.username === 'string' && account.username ? account.username : auth === 'not_authorized' ? '还没有已授权账号' : '暂未取得账号信息';
    const descriptions = { valid: '商店用此账号浏览分享。选择百度 CLI 下载时，会从此账号下载自己的文件。', expired: '授权已过期，请点击下方按钮重新授权。', not_authorized: '点击下方按钮，在百度官方页面授权自己的账号。', unknown: '当前授权状态尚未确认，请重新检测。', not_checked: '授权百度 CLI 后即可在商店浏览分享。' };
    $('cloud-account-description').textContent = state.cloudStale && account ? '以下保留上次取得的账号信息，本次状态尚未确认。' : descriptions[auth];
    $('cloud-expires-at').textContent = dateText(account?.expires_at);
    $('cloud-token-remaining').textContent = typeof account?.token_expires_in === 'string' && account.token_expires_in ? `${account.token_expires_in}（检测时）` : '未提供';
    $('cloud-checked-at').textContent = dateText(account?.checked_at);
    const remoteLabels = { ok: '访问正常', failed: '访问检测失败', not_checked: '尚未检测' };
    $('cloud-remote-state').textContent = state.cloudStale ? '本次结果待确认' : remoteLabels[account?.remote_state] || '尚未检测';
    $('cloud-remote-state').className = !state.cloudStale && account?.remote_state === 'ok' ? 'online' : account?.remote_state === 'failed' ? 'offline' : '';
    $('cloud-membership').textContent = typeof account?.membership?.label === 'string' && account.membership.label ? account.membership.label : '暂未识别';
    $('cloud-membership-note').textContent = state.cloudStale && account ? '此处为上次检测信息，不代表当前权益状态。' : '此处为普通网盘会员识别结果，与 NAS 专属会员分开。';
    const quota = account?.quota;
    const validQuota = quota && ['total_bytes', 'used_bytes', 'free_bytes'].every((key) => Number.isSafeInteger(quota[key]) && quota[key] >= 0) && quota.free_bytes <= quota.total_bytes;
    $('cloud-quota').hidden = !validQuota;
    if (validQuota) {
      $('cloud-used-space').textContent = bytes(quota.used_bytes); $('cloud-total-space').textContent = bytes(quota.total_bytes); $('cloud-free-space').textContent = bytes(quota.free_bytes);
      $('cloud-quota-progress').value = quota.total_bytes > 0 ? Math.min(100, quota.used_bytes * 100 / quota.total_bytes) : 0;
    }
    $('cloud-check-note').textContent = state.cloudLoading ? '正在检查凭据和网盘服务连接，不影响下载队列。' : '本页停留时每分钟检查一次，也可立即检测。';
    showError('cloud-page-error', state.cloudError);
    setBusy($('cloud-check-button'), state.cloudLoading, '正在检测…');
    renderFnosAccount();
    renderCloudConfiguration();
    syncCloudLibraryChannelUI();
  }

  function renderFnosAccount() {
    const account = state.fnosAccount;
    const configured = account?.configured === true;
    const auth = state.fnosStale ? 'unknown' : account?.auth_state || 'not_checked';
    const labels = { valid: '授权有效', not_authorized: '尚未授权', unknown: '连接状态待确认', not_checked: '尚未检测' };
    const label = state.cloudLoading ? '正在检测…' : !state.fnosStale && account?.configured === false ? '未配置' : labels[auth];
    setPill('fnos-auth-state', label, state.cloudLoading ? '' : configured && !state.fnosStale && auth === 'valid' ? 'good' : ['unknown', 'not_authorized'].includes(auth) ? 'warn' : '');
    $('fnos-username').textContent = typeof account?.username === 'string' && account.username ? account.username : auth === 'not_authorized' ? '请在飞牛应用中授权百度账号' : '暂未取得账号信息';
    $('fnos-account-description').textContent = state.fnosStale && account ? '下方显示上次检测结果。本次连接和会员权益待确认。' : configured ? '飞牛用这个百度账号下载，网盘空间和 NAS 会员权益均以此账号为准。' : '填写飞牛地址后授权，再绑定用于下载的百度账号并验证共享目录。';
    const member = account?.nas_member;
    $('fnos-membership').textContent = typeof account?.membership_label === 'string' && account.membership_label ? account.membership_label : member === true ? 'NAS 会员权益已识别' : member === false ? '未检测到 NAS 会员权益' : 'NAS 会员权益待确认';
    $('fnos-mapping-state').textContent = state.fnosStale ? '本次映射状态待确认' : account?.verified_mapping === true ? '已核验' : '尚未核验，暂不可选用';
    $('fnos-download-backend').textContent = account?.download_backend === 'fnos' ? '飞牛官方百度应用' : account?.download_backend === 'bdpan' ? '百度 CLI' : '尚未取得设置';
    $('fnos-host').textContent = typeof account?.host === 'string' && account.host ? account.host : '未配置';
    $('fnos-remote-root').textContent = typeof account?.remote_root === 'string' && account.remote_root ? account.remote_root : '未配置';
    $('fnos-checked-at').textContent = dateText(account?.checked_at);
    showError('fnos-page-error', state.fnosError);
  }

  function renderDownloadBackend(settings) {
    const available = settings?.fnos_available === true;
    $('download-backend-fnos').disabled = !available;
    if (!state.cloudChannelDirty) $('download-backend').value = settings?.download_backend === 'fnos' ? 'fnos' : 'bdpan';
    $('download-backend-hint').textContent = available ? '飞牛账号与共享目录已核验。只影响新建任务，已有任务保持原下载方式。' : '飞牛账号与共享目录尚未全部核验，暂不可选用；可以先使用百度 CLI。';
  }

  function acceptCloudConfig(config, fill = false) {
    if (!config || !Array.isArray(config.providers) || !config.fnos || typeof config.fnos !== 'object' || typeof config.busy !== 'boolean'
        || !config.providers.some((provider) => provider?.id === 'baidu' && Array.isArray(provider.channels))) throw new Error('网盘配置响应无效');
    state.cloudConfig = config; state.cloudConfigError = '';
    if (fill || !state.cloudConfigDirty) {
      $('fnos-address-input').value = typeof config.fnos.address === 'string' ? config.fnos.address : '';
      $('fnos-root-input').value = typeof config.fnos.remote_root === 'string' ? config.fnos.remote_root : '';
    }
    $('fnos-mapping-input').value = typeof config.fnos.mapping_id === 'string' ? config.fnos.mapping_id : '';
    if (config.active_auth && !state.cloudAuth && !state.cloudAuthBusy && ['bdpan', 'fnos'].includes(config.active_auth.channel)) {
      acceptCloudAuth(config.active_auth, config.active_auth.channel); state.cloudAuthChannel = config.active_auth.channel;
    }
    if (state.settings) state.settings.download_backend = config.providers.find((provider) => provider.id === 'baidu').default_channel;
  }
  function cloudConfigAvailable() {
    return state.authenticated && state.page === 'cloud' && state.cloudConfig && !state.cloudConfigError && !state.cloudConfig.busy && !state.cloudConfigSaving;
  }
  function cloudChannelSupported(channel) {
    return ['bdpan', 'fnos'].includes(channel) && state.cloudConfig?.providers?.find((item) => item.id === 'baidu')?.channels?.some((item) => item.id === channel && item.supported === true);
  }
  function cloudAuthActive() {
    return state.cloudAuth && !['succeeded', 'failed', 'cancelled', 'expired'].includes(state.cloudAuth.state);
  }
  function renderCloudConfiguration() {
    const config = state.cloudConfig, available = Boolean(cloudConfigAvailable());
    const locked = Array.isArray(config?.locked_channels) ? config.locked_channels : [];
    const fnosEditable = available && !locked.includes('fnos');
    const fnosReady = state.fnosAccount?.auth_state === 'valid' && state.fnosAccount?.verified_mapping === true && !state.fnosStale;
    const baidu = config?.providers?.find((provider) => provider.id === 'baidu');
    renderDownloadBackend({ download_backend: baidu?.default_channel, fnos_available: fnosReady && cloudChannelSupported('fnos') });
    $('download-backend').disabled = !available;
    $('cloud-channel-save').disabled = !available;
    $('fnos-config-save').disabled = !fnosEditable;
    $('fnos-address-input').disabled = !fnosEditable; $('fnos-root-input').disabled = !fnosEditable;
    $('fnos-bound-account').textContent = config?.fnos?.expected_uk ? String(config.fnos.expected_uk) : '尚未绑定';
    $('fnos-local-root').textContent = typeof config?.fnos?.local_root === 'string' ? config.fnos.local_root : '商店下载根目录下的 .fnos-staging';
    const savedAddress = Boolean(config?.fnos?.address);
    const busyAuth = state.cloudAuthBusy || cloudAuthActive();
    const resumable = (channel) => state.authenticated && state.page === 'cloud' && cloudAuthActive() && state.cloudAuthChannel === channel;
    $('cloud-baidu-authorize').disabled = !resumable('bdpan') && (!available || locked.includes('bdpan') || Boolean(busyAuth));
    $('cloud-fnos-authorize').disabled = !resumable('fnos') && (!fnosEditable || !savedAddress || state.cloudConfigDirty || Boolean(busyAuth));
    $('cloud-baidu-authorize').textContent = cloudAuthActive() && state.cloudAuthChannel === 'bdpan' ? '继续百度授权' : '授权百度账号';
    $('cloud-fnos-authorize').textContent = cloudAuthActive() && state.cloudAuthChannel === 'fnos' ? '继续飞牛授权' : '授权飞牛';
    for (const id of ['fnos-bind-button', 'fnos-mapping-button']) $(id).disabled = !fnosEditable || !savedAddress || state.cloudConfigDirty || Boolean(busyAuth);
    $('cloud-busy-note').hidden = !config?.busy && !locked.length;
    $('cloud-busy-note').textContent = config?.busy ? cloudAuthActive() ? '账号授权正在进行，请点击“继续授权”完成或取消，再修改配置。' : '正在结束授权操作，请稍后重新检测。' : '正在使用的账号暂不能修改或重新授权；选择默认下载方式只影响后续新任务。';
    showError('cloud-config-error', state.cloudConfigError);
    const defaults = {
      baidu: [{ id: 'bdpan', name: '百度 CLI', note: '在 NAS 中运行' }, { id: 'fnos', name: '飞牛官方百度应用', note: '需授权、绑定账号及共享目录核验' }, { id: 'windows', name: 'Windows 客户端', note: '待接入，尚无可用任务通道' }],
      quark: [{ id: 'quarkcli', name: '夸克官方 CLI', note: '待接入与验证' }, { id: 'fnos', name: '飞牛', note: '未接入夸克下载模块' }, { id: 'windows', name: 'Windows 客户端', note: '待接入' }],
      '115': [{ id: '115api', name: '115 官方 API', note: '待接入，需应用审核' }, { id: 'fnos', name: '飞牛', note: '未接入 115 下载模块' }, { id: 'windows', name: 'Windows 客户端', note: '待接入' }],
    };
    for (const provider of ['baidu', 'quark', '115']) {
      const box = $(`cloud-${provider}-channels`); box.replaceChildren();
      const channels = config?.providers?.find((item) => item.id === provider)?.channels;
      for (const channel of Array.isArray(channels) && channels.length ? channels : defaults[provider]) {
        const row = el('div', 'cloud-channel-row'), implemented = provider === 'baidu' && cloudChannelSupported(channel.id);
        row.append(el('span', '', typeof channel.name === 'string' ? channel.name : String(channel.id || '下载方式')), el('span', `tag${implemented ? ' supported' : ''}`, implemented ? '已接入' : '待接入'));
        if (typeof channel.note === 'string' && channel.note) row.append(el('p', '', channel.note));
        box.append(row);
      }
    }
  }
  async function changeCloudConfig(body, path = '/api/cloud/config', feedbackId = 'fnos-config-feedback') {
    if (!cloudConfigAvailable()) return;
    if (!body.provider && state.cloudConfig.locked_channels?.includes('fnos')) return;
    const sequence = ++state.cloudConfigSeq, session = state.sessionSeq, token = state.token;
    const current = () => state.authenticated && state.page === 'cloud' && state.sessionSeq === session && state.token === token && state.cloudConfigSeq === sequence;
    const feedback = $(feedbackId); feedback.classList.remove('error'); feedback.textContent = '正在保存…';
    state.cloudConfigSaving = true; renderCloudConfiguration();
    try {
      const config = await api(path, { method: 'POST', body, timeout: 35000, lockOnUnauthorized: false });
      if (!current()) return;
      acceptCloudConfig(config, Boolean(body.fnos));
      if (body.fnos) state.cloudConfigDirty = false;
      if (body.provider) state.cloudChannelDirty = false;
      feedback.textContent = path.endsWith('/bind') ? '已绑定检测到的百度账号' : path.endsWith('/mapping') ? '共享目录已核验' : '配置已保存';
      if (!body.provider) state.fnosStale = true;
    } catch (error) {
      if (!current()) return;
      if (error.httpStatus === 401) { lockApp('访问密钥已失效，请重新输入。'); return; }
      feedback.classList.add('error'); feedback.textContent = errorText(error);
    } finally {
      if (current()) { state.cloudConfigSaving = false; renderCloudAccounts(); loadCloudAccounts(true); }
    }
  }
  function saveCloudChannel(event) {
    event.preventDefault();
    const channel = $('download-backend').value;
    if (!cloudChannelSupported(channel) || (channel === 'fnos' && (state.fnosStale || state.fnosAccount?.auth_state !== 'valid' || state.fnosAccount?.verified_mapping !== true))) {
      $('cloud-channel-feedback').classList.add('error'); $('cloud-channel-feedback').textContent = '此下载方式尚未接入或未完成授权及目录核验。'; return;
    }
    return changeCloudConfig({ provider: 'baidu', default_channel: channel }, '/api/cloud/config', 'cloud-channel-feedback');
  }
  function saveFnosConfig(event) {
    event.preventDefault();
    return changeCloudConfig({ fnos: { address: $('fnos-address-input').value.trim(), remote_root: $('fnos-root-input').value.trim(), mapping_id: state.cloudConfig?.fnos?.mapping_id || '', expected_uk: state.cloudConfig?.fnos?.expected_uk || '' } });
  }

  function stopCloudAuthPolling(invalidate = true) {
    clearTimeout(state.cloudAuthTimer); state.cloudAuthTimer = null;
    if (invalidate) { state.cloudAuthSeq += 1; state.cloudAuthBusy = false; }
    $('cloud-auth-code').value = '';
  }
  function scheduleCloudAuthPoll() {
    clearTimeout(state.cloudAuthTimer); state.cloudAuthTimer = null;
    if (state.authenticated && state.page === 'cloud' && $('cloud-auth-dialog').open && cloudAuthActive()) state.cloudAuthTimer = setTimeout(() => pollCloudAuth(), 5000);
  }
  function openCloudAuth(channel) {
    if (!state.authenticated || state.page !== 'cloud') return;
    const resuming = cloudAuthActive() && state.cloudAuthChannel === channel;
    if (!resuming && (!cloudConfigAvailable() || !cloudChannelSupported(channel) || state.cloudConfig.locked_channels?.includes(channel)
        || (channel === 'fnos' && (!state.cloudConfig.fnos.address || state.cloudConfigDirty)))) return;
    if ((state.cloudAuthBusy || cloudAuthActive()) && state.cloudAuthChannel !== channel) return;
    if (!cloudAuthActive() && !state.cloudAuthBusy) {
      state.cloudAuth = null; state.cloudAuthChannel = channel; state.cloudAuthError = '';
      $('cloud-auth-accepted').checked = false; $('cloud-auth-code').value = '';
    }
    renderCloudAuth();
    if (!$('cloud-auth-dialog').open) $('cloud-auth-dialog').showModal();
    scheduleCloudAuthPoll();
  }
  function safeAuthorizationURL(value) {
    if (typeof value !== 'string' || !value) return null;
    try { const url = new URL(value); return ['https:', 'http:'].includes(url.protocol) && !url.username && !url.password ? url.href : null; } catch (_) { return null; }
  }
  function acceptCloudAuth(result, channel) {
    if (!result || typeof result.id !== 'string' || !/^[a-zA-Z0-9_-]{16,128}$/.test(result.id) || result.channel !== channel
        || !['starting', 'awaiting_browser', 'awaiting_code', 'running', 'checking', 'succeeded', 'failed', 'cancelled', 'expired'].includes(result.state)) throw new Error('授权响应无效，请重新检测。');
    state.cloudAuth = result;
    if (result.url && !safeAuthorizationURL(result.url)) state.cloudAuthError = '授权页面地址无效，未打开链接。请取消后重试。';
  }
  function renderCloudAuth() {
    const auth = state.cloudAuth, channel = state.cloudAuthChannel, active = Boolean(cloudAuthActive());
    const labels = { starting: '正在准备授权', awaiting_browser: '等待你完成浏览器授权', awaiting_code: '等待一次性授权码', running: '正在核验授权', checking: '正在核验授权', succeeded: '授权已完成', failed: '授权未完成', cancelled: '本次授权已取消', expired: '授权链接已过期' };
    $('cloud-auth-title').textContent = channel === 'fnos' ? '授权飞牛连接' : '授权百度账号';
    $('cloud-auth-description').textContent = channel === 'fnos' ? '授权商店访问你配置的飞牛。百度账号仍需在飞牛官方百度应用中登录，之后回到本页检测并绑定。' : '使用你自己的百度账号，在百度官方页面完成授权，然后回到这里点击“已在百度完成授权，检查一次”。凭据由 NAS 上的官方 CLI 保管。';
    $('cloud-auth-status').textContent = state.cloudAuthBusy ? '正在处理，请稍候…' : auth ? labels[auth.state] : '请先阅读并勾选授权须知。';
    $('cloud-auth-message').textContent = typeof auth?.message === 'string' ? auth.message : '';
    $('cloud-auth-expiry').textContent = auth?.expires_at ? `本次授权有效期：${dateText(auth.expires_at)}` : '';
    const url = auth && ['awaiting_browser', 'awaiting_code', 'starting'].includes(auth.state) ? safeAuthorizationURL(auth.url) : null;
    $('cloud-auth-link').hidden = !url;
    if (url) $('cloud-auth-link').setAttribute('href', url); else $('cloud-auth-link').removeAttribute('href');
    $('cloud-auth-consent').hidden = Boolean(auth);
    $('cloud-auth-accepted').disabled = state.cloudAuthBusy || active;
    $('cloud-auth-start').hidden = Boolean(auth);
    $('cloud-auth-start').disabled = state.cloudAuthBusy || !$('cloud-auth-accepted').checked || !cloudConfigAvailable() || state.cloudConfig?.locked_channels?.includes(channel);
    $('cloud-auth-code-form').hidden = channel !== 'fnos' || auth?.state !== 'awaiting_code';
    $('cloud-auth-code-submit').disabled = state.cloudAuthBusy || !$('cloud-auth-code').value.trim();
    $('cloud-auth-check').hidden = channel !== 'bdpan' || auth?.state !== 'awaiting_browser';
    $('cloud-auth-check').disabled = state.cloudAuthBusy || channel !== 'bdpan' || auth?.state !== 'awaiting_browser' || Boolean(auth?.inflight);
    $('cloud-auth-cancel').hidden = !active;
    $('cloud-auth-cancel').disabled = state.cloudAuthBusy;
    showError('cloud-auth-error', state.cloudAuthError);
    renderCloudConfiguration();
  }
  async function cloudAuthRequest(path, options = {}) {
    if (!state.authenticated || state.page !== 'cloud' || state.cloudAuthBusy) return;
    clearTimeout(state.cloudAuthTimer); state.cloudAuthTimer = null;
    const sequence = ++state.cloudAuthSeq, session = state.sessionSeq, token = state.token, channel = state.cloudAuthChannel;
    const current = () => state.authenticated && state.page === 'cloud' && state.sessionSeq === session && state.token === token && state.cloudAuthSeq === sequence && state.cloudAuthChannel === channel;
    state.cloudAuthBusy = true; state.cloudAuthError = ''; renderCloudAuth();
    try {
      const result = await api(path, { ...options, timeout: 35000, lockOnUnauthorized: false });
      if (!current()) return;
      acceptCloudAuth(result, channel);
      if (['succeeded', 'failed', 'cancelled', 'expired'].includes(result.state)) loadCloudAccounts(true);
    } catch (error) {
      if (!current()) return;
      if (error.httpStatus === 401) { lockApp('访问密钥已失效，请重新输入。'); return; }
      if (error.httpStatus === 404 && state.cloudAuth) {
        state.cloudAuth = { ...state.cloudAuth, state: 'failed', url: null, message: '授权会话不存在或服务已重启，请关闭窗口后重新发起授权。' };
        loadCloudAccounts(true);
      } else state.cloudAuthError = error.httpStatus === 409 ? '当前配置或授权状态已变化，请关闭窗口并重新检测。' : '授权检测暂未完成，请稍后重试；不要重复提交授权码。';
    } finally {
      if (current()) { state.cloudAuthBusy = false; renderCloudAuth(); scheduleCloudAuthPoll(); }
    }
  }
  function startCloudAuth() {
    if (!$('cloud-auth-accepted').checked || !cloudConfigAvailable() || state.cloudAuth || !cloudChannelSupported(state.cloudAuthChannel) || state.cloudConfig.locked_channels?.includes(state.cloudAuthChannel)) return;
    return cloudAuthRequest('/api/cloud/auth/start', { method: 'POST', body: { channel: state.cloudAuthChannel, accepted: true } });
  }
  function pollCloudAuth() {
    if (!cloudAuthActive()) return;
    return cloudAuthRequest(`/api/cloud/auth/${encodeURIComponent(state.cloudAuth.id)}`);
  }
  function checkCloudAuth() {
    if (state.cloudAuthBusy || state.cloudAuthChannel !== 'bdpan' || state.cloudAuth?.channel !== 'bdpan'
        || state.cloudAuth?.state !== 'awaiting_browser' || state.cloudAuth.inflight) return;
    return cloudAuthRequest(`/api/cloud/auth/${encodeURIComponent(state.cloudAuth.id)}/check`, { method: 'POST', body: {} });
  }
  function submitCloudAuthCode(event) {
    event.preventDefault();
    if (state.cloudAuthBusy || state.cloudAuthChannel !== 'fnos' || state.cloudAuth?.state !== 'awaiting_code') return;
    const code = $('cloud-auth-code').value.trim(); if (!code) return;
    $('cloud-auth-code').value = '';
    return cloudAuthRequest(`/api/cloud/auth/${encodeURIComponent(state.cloudAuth.id)}/code`, { method: 'POST', body: { code } });
  }
  function cancelCloudAuth() {
    if (!cloudAuthActive()) return;
    return cloudAuthRequest(`/api/cloud/auth/${encodeURIComponent(state.cloudAuth.id)}/cancel`, { method: 'POST', body: {} });
  }

  async function loadSettings() {
    if ($('save-settings-button').disabled) return;
    const sequence = ++state.settingsSeq, session = state.sessionSeq, token = state.token;
    const current = () => state.authenticated && sequence === state.settingsSeq && session === state.sessionSeq && token === state.token;
    let settings;
    try { settings = await api('/api/settings', { lockOnUnauthorized: false }); }
    catch (error) { if (!current()) return; if (error.httpStatus === 401) lockApp('访问密钥已失效，请重新输入。'); throw error; }
    if (!current()) return;
    state.settings = settings;
    $('ps5-address').value = settings.ps5_addr || '';
    $('download-root').value = settings.download_root || '';
    $('retain-hours').value = settings.retain_hours ?? 24;
    $('download-subdir').value = settings.download_subdir || '';
    $('auto-cleanup').checked = settings.auto_cleanup !== false;
    $('console-cleanup-roots').value = (settings.console_cleanup_roots || ['/data/ps5-store']).join('\n');
    if (state.page === 'cloud') renderCloudConfiguration();
    updateRetentionPresets();
  }
  function updateRetentionPresets() {
    const value = $('retain-hours').value;
    document.querySelectorAll('[data-retention]').forEach((b) => { const active = b.dataset.retention === value; b.classList.toggle('selected', active); b.setAttribute('aria-pressed', String(active)); });
  }
  async function saveSettings(event) {
    event.preventDefault();
    const save = $('save-settings-button'); if (save.disabled) return;
    const retention = Number($('retain-hours').value);
    const feedback = $('settings-feedback'); feedback.classList.remove('error'); feedback.textContent = '';
    if (!Number.isInteger(retention) || retention < -1) { feedback.classList.add('error'); feedback.textContent = '保留时间需为 −1 或非负整数。'; return; }
    const sequence = ++state.settingsSeq, session = state.sessionSeq, token = state.token;
    const current = () => state.authenticated && sequence === state.settingsSeq && session === state.sessionSeq && token === state.token;
    setBusy(save, true, '正在保存…');
    try {
      const updated = await api('/api/settings', { method: 'POST', lockOnUnauthorized: false, body: { ps5_addr: $('ps5-address').value.trim(), retain_hours: retention, download_subdir: $('download-subdir').value.trim(), auto_cleanup: $('auto-cleanup').checked, console_cleanup_roots: $('console-cleanup-roots').value.split(/\r?\n/).map((line) => line.trim()).filter(Boolean) } });
      if (!current()) return;
      state.settings = updated;
      $('ps5-address').value = updated.ps5_addr || '';
      $('retain-hours').value = updated.retain_hours ?? retention;
      $('download-root').value = updated.download_root || '';
      $('download-subdir').value = updated.download_subdir || '';
      $('auto-cleanup').checked = updated.auto_cleanup !== false;
      $('console-cleanup-roots').value = (updated.console_cleanup_roots || []).join('\n');
      if (state.page === 'cloud') renderCloudConfiguration();
      state.consoleLoaded = false; state.storageLoaded = false; state.storageSelected.clear();
      resetConsoleCovers();
      state.confirmation = null;
      if ($('confirm-dialog').open) $('confirm-dialog').close();
      updateRetentionPresets(); feedback.textContent = '设置已保存'; toast('商店设置已保存');
      loadStatus().catch(() => {});
    } catch (error) { if (!current()) return; if (error.httpStatus === 401) { lockApp('访问密钥已失效，请重新输入。'); return; } feedback.classList.add('error'); feedback.textContent = errorText(error); }
    finally { if (current()) setBusy(save, false); }
  }

  function summaryStat(label, value, className = 'storage-summary-stat') {
    const node = el('div', className); node.append(el('span', '', label), el('strong', '', value)); return node;
  }
  function firstValue(object, keys) {
    for (const key of keys) if (object?.[key] !== undefined && object[key] !== null) return object[key];
    return null;
  }
  function storageLabel(value) {
    const labels = { m2: 'M.2', internal: '主机内部存储', extended: '扩展存储', usb: 'USB', unknown: '未知', mixed: '多个存储卷' };
    const name = String(value || '').trim();
    return labels[name.toLowerCase()] || name || '未知';
  }
  function textList(value) {
    const list = Array.isArray(value) ? value : value ? [value] : [];
    return list.map((entry) => typeof entry === 'string' ? entry : String(entry?.message || entry?.detail || entry?.error || '')).filter(Boolean);
  }

  async function loadConsole() {
    if (state.consoleLoading || !state.authenticated) return;
    resetConsoleCovers();
    const coverEpoch = consoleCovers.epoch;
    state.consoleLoading = true; $('console-refresh-button').disabled = true;
    showError('console-page-error', '');
    if (!state.consoleLoaded) loading($('installed-grid'), '正在读取 PS5 游戏条目…');
    try {
      const [statusResult, appsResult] = await Promise.allSettled([api('/api/console/status', { timeout: 40000 }), api('/api/console/apps', { timeout: 60000 })]);
      if (!state.authenticated || coverEpoch !== consoleCovers.epoch) return;
      const errors = [];
      if (statusResult.status === 'fulfilled') { state.consoleData = statusResult.value; errors.push(...textList(statusResult.value.errors)); renderConsoleDevice(); }
      else errors.push(errorText(statusResult.reason));
      if (appsResult.status === 'fulfilled') {
        state.installed = Array.isArray(appsResult.value.titles) ? appsResult.value.titles : [];
        state.installedAddress = String(appsResult.value.address || '');
        state.consoleLoaded = true;
        const note = appsResult.value.registration_note || (appsResult.value.registration_complete ? '已读取主机系统登记信息。已登记表示系统数据库中存在此游戏，启动情况请在 PS5 上确认。' : '系统登记信息尚未读取完整。游戏包的磁盘路径与系统登记状态分别展示。');
        $('installed-note').textContent = note;
        $('installed-note').hidden = false;
        if (appsResult.value.incomplete) errors.push('部分主机条目暂未读取完整，请稍后刷新。');
        if (appsResult.value.registration_error) errors.push(`系统登记核实：${typeof appsResult.value.registration_error === 'string' ? appsResult.value.registration_error : '暂未获取完整结果'}`);
        renderInstalled();
      } else {
        errors.push(errorText(appsResult.reason));
        if (!state.consoleLoaded) empty($('installed-grid'), '暂时无法读取主机游戏', errorText(appsResult.reason), 'console', { text: '重试', icon: 'refresh', run: loadConsole });
      }
      showError('console-page-error', [...new Set(errors)].join('；'));
    } finally { state.consoleLoading = false; $('console-refresh-button').disabled = false; }
  }
  function renderConsoleDevice() {
    const data = state.consoleData || {};
    const readiness = data.readiness || {};
    $('device-console-address').textContent = data.address || state.status?.console?.address || '尚未设置主机';
    const readinessText = typeof readiness === 'string' ? readiness : firstValue(readiness, ['detail', 'message', 'reason']);
    $('device-console-detail').textContent = readinessText || (data.ready ? '主机已就绪，可读取游戏与存储状态' : '主机暂未就绪，请检查网络与服务');
    const facts = $('device-facts'); facts.replaceChildren(summaryStat('连接状态', data.ready ? '已就绪' : '待连接', 'device-fact'));
    const firmware = firstValue(readiness, ['firmware', 'fw_version', 'system_version']) || firstValue(data, ['firmware', 'system_version']);
    if (firmware) facts.append(summaryStat('系统版本', firmware, 'device-fact'));
    facts.append(summaryStat('已识别条目', state.consoleLoaded ? state.installed.length : '—', 'device-fact'));
    renderConsoleVolumes($('console-volumes'), data);
  }
  function renderConsoleVolumes(grid, data) {
    const reported = Array.isArray(data.volumes) ? data.volumes : data.volumes?.volumes;
    const volumes = Array.isArray(reported) ? reported.filter((v) => v && !v.is_placeholder) : [];
    grid.replaceChildren();
    if (!volumes.length) { grid.append(el('p', 'subtle', '暂未获取 PS5 存储容量。')); return; }
    let hasM2 = false;
    volumes.forEach((volume) => {
      const path = String(firstValue(volume, ['mountpoint', 'mount', 'path', 'root']) || '');
      const storage = firstValue(volume, ['storage', 'medium']) || ({ '/data': 'internal', '/mnt/ext1': 'm2' })[path];
      const name = storageLabel(storage || firstValue(volume, ['name', 'label']) || path);
      if (storage === 'm2' || path === '/mnt/ext1') hasM2 = true;
      const free = firstValue(volume, ['free_bytes', 'available_bytes', 'free', 'available']);
      const total = firstValue(volume, ['total_bytes', 'size_bytes', 'total', 'size']);
      const card = el('article', 'volume-card'); const heading = el('div', 'volume-title'); heading.append(icon('storage'), el('span', '', name), el('span', '', '可用空间'));
      const capacity = el('div', 'volume-size', bytes(free)); capacity.append(el('small', '', finite(total) > 0 ? `/ 总容量 ${bytes(total)}` : '总容量未知'));
      card.append(heading, capacity);
      if (finite(free) !== null && finite(total) > 0) { const progress = el('progress'); progress.max = 100; progress.value = Math.max(0, Math.min(100, (Number(total) - Number(free)) / Number(total) * 100)); progress.setAttribute('aria-label', `${name}已使用空间比例`); card.append(progress); }
      card.append(el('p', 'volume-path', path)); grid.append(card);
    });
    if (!hasM2) grid.append(el('p', 'subtle', 'PS5 未报告 M.2 存储容量。'));
  }
  function originLabel(item) {
    const origin = String(item.origin || item.source || '').toLowerCase();
    if (item.image_backed) return '挂载镜像';
    if (origin === 'registered') return '系统登记条目';
    if (origin === 'pkg') return '主机游戏包';
    return origin || '主机条目';
  }
  function registrationLabel(item) {
    return item.registration_verified === true ? '系统已登记' : item.registration_verified === false ? '未在系统登记' : '登记状态待核实';
  }
  function resetConsoleCovers() {
    consoleCovers.epoch += 1;
    consoleCovers.cache.clear(); consoleCovers.targets.clear(); consoleCovers.queue = [];
  }
  function showInstalledCover(target, path) {
    const img = el('img'); img.src = path; img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
    img.addEventListener('error', () => { if (target.querySelector('img') === img) target.replaceChildren(icon('console')); }, { once: true });
    target.replaceChildren(img);
  }
  function requestInstalledCover(item, target) {
    const titleId = String(item.title_id || '');
    if (!state.authenticated || !state.consoleLoaded || !state.installedAddress || !/^[A-Z0-9]{9}$/.test(titleId)) return;
    consoleCovers.targets.set(titleId, target);
    if (consoleCovers.cache.has(titleId)) {
      const path = consoleCovers.cache.get(titleId);
      if (path) showInstalledCover(target, path);
      return;
    }
    // null also marks an in-flight/missing icon, so filtering does not repeat requests.
    consoleCovers.cache.set(titleId, null);
    consoleCovers.queue.push({ titleId, address: state.installedAddress, epoch: consoleCovers.epoch, token: state.token });
    pumpConsoleCovers();
  }
  function pumpConsoleCovers() {
    while (state.authenticated && consoleCovers.active < 3 && consoleCovers.queue.length) {
      const request = consoleCovers.queue.shift();
      if (request.epoch !== consoleCovers.epoch || request.token !== state.token) continue;
      consoleCovers.active += 1;
      api(`/api/console/apps/${request.titleId}/cover`, { timeout: 20000, lockOnUnauthorized: false })
        .then((data) => {
          if (!state.authenticated || request.epoch !== consoleCovers.epoch || request.token !== state.token ||
              request.address !== state.installedAddress || data.address !== request.address) return;
          const path = safeCover(data.cover);
          consoleCovers.cache.set(request.titleId, path);
          const target = consoleCovers.targets.get(request.titleId);
          if (path && target) showInstalledCover(target, path);
        })
        .catch(() => { /* Missing/offline icons keep their placeholder; refresh retries them. */ })
        .finally(() => { consoleCovers.active -= 1; pumpConsoleCovers(); });
    }
  }
  function renderInstalled() {
    const query = state.installedQuery.trim().toLocaleLowerCase();
    const items = state.installed.filter((item) => `${item.title_name || item.title || ''} ${item.title_id || ''}`.toLocaleLowerCase().includes(query));
    $('installed-count').textContent = `${items.length} 个主机条目 · 与网盘资源目录分开管理`;
    if (state.consoleData) renderConsoleDevice();
    const grid = $('installed-grid');
    consoleCovers.targets.clear();
    if (!items.length) { empty(grid, query ? '未找到匹配的主机游戏' : '暂未识别到游戏条目', query ? '尝试游戏名称或 Title ID。' : '确认主机服务已运行，然后刷新列表。游戏资源库中的资源不会自动出现在这里。', 'console'); return; }
    const fragment = document.createDocumentFragment();
    for (const item of items) {
      const card = el('article', 'installed-card'); const cover = el('div', 'installed-cover');
      const coverPath = safeCover(item.cover);
      if (coverPath) showInstalledCover(cover, coverPath);
      else if (item.title_id === 'SKID02048') cover.append(el('strong', 'tile-2048', '2048'));
      else cover.append(icon('console'));
      if (!safeCover(item.cover)) requestInstalledCover(item, cover);
      const body = el('div', 'installed-info'); body.append(el('h3', '', item.title_name || item.title || item.title_id || '主机游戏'), el('p', 'installed-id', item.title_id || '编号未知'));
      const meta = el('div', 'installed-meta'); meta.append(el('span', `tag ${item.registration_verified === true ? 'verified' : ''}`, registrationLabel(item))); if (item.image_backed) meta.append(el('span', 'tag', originLabel(item))); if (item.system) meta.append(el('span', 'tag', '系统条目')); if (item.storage) meta.append(el('span', 'tag', storageLabel(item.storage))); body.append(meta);
      if (item.path) body.append(el('p', 'installed-path', item.path));
      const footer = el('div', 'installed-footer'); footer.append(el('span', '', item.can_uninstall ? '可预览卸载' : (item.protection_reason || '受保护条目')));
      footer.append(button('查看详情', 'secondary', () => openAppDetails(item), 'info'));
      body.append(footer); card.append(cover, body); fragment.append(card);
    }
    grid.replaceChildren(fragment);
  }
  async function openAppDetails(item) {
    const seq = ++state.appDetailSeq;
    state.appDetail = null; $('app-details-title').textContent = item.title_name || item.title || item.title_id || '游戏详情';
    $('app-details-uninstall').hidden = true; loading($('app-details-body'), '正在读取实际安装位置…'); $('app-details-dialog').showModal();
    try {
      const data = await api(`/api/console/apps/${encodeURIComponent(item.title_id)}`, { timeout: 60000 });
      if (seq !== state.appDetailSeq || !$('app-details-dialog').open) return;
      state.appDetail = data;
      const body = $('app-details-body'); body.replaceChildren();
      const facts = el('dl', 'app-detail-facts');
      for (const [label, value] of [['Title ID', data.title_id || item.title_id], ['识别类型', originLabel(data)], ['包体大小', bytes(data.package_bytes)], ['存储位置', data.storage ? storageLabel(data.storage) : '以实际路径为准'], ['系统注册', data.registration_verified === true ? '已核实注册' : data.registration_verified === false ? '未注册' : '尚未核实']]) { const row = el('div'); row.append(el('dt', '', label), el('dd', '', value)); facts.append(row); }
      body.append(facts);
      body.append(el('p', 'inventory-note', data.registration_verified === true ? '已在 PS5 系统数据库中确认登记。此状态未包含游戏启动验证，请在主机游戏库中查看。' : data.registration_verified === false ? '主机系统数据库中未找到此游戏登记。发现安装包不代表游戏已出现在主屏幕。' : '系统登记状态尚未核实。此处展示已发现的主机条目和实际文件路径。'));
      const artifacts = Array.isArray(data.artifacts) ? data.artifacts : [];
      if (artifacts.length) {
        body.append(el('h3', 'detail-section-heading', '主机上的实际文件'));
        const list = el('div', 'artifact-list');
        artifacts.forEach((entry) => { const row = el('div', 'confirm-target'); row.append(el('strong', '', entry.storage ? storageLabel(entry.storage) : '游戏文件'), el('code', '', entry.path || '路径未知'), el('p', '', bytes(entry.size))); list.append(row); }); body.append(list);
      } else body.append(el('p', 'subtle', '未读取到对应的实际文件路径。'));
      if (data.protection_reason) body.append(el('p', 'field-hint', data.protection_reason));
      $('app-details-uninstall').hidden = data.can_uninstall !== true;
    } catch (error) { if (seq === state.appDetailSeq) empty($('app-details-body'), '无法读取游戏详情', errorText(error), 'warning'); }
  }

  function remoteSearchHasWork() {
    const search = state.remoteSearch;
    return !!search && (['queued', 'running'].includes(search.status) || state.pendingImports.size > 0 || (search.results || []).some((result) => ['queued', 'importing'].includes(result.import_status)));
  }
  async function openRemoteSearch() {
    $('remote-search-dialog').showModal(); showError('remote-search-error', '');
    if (!state.sourcesLoaded) { loading($('remote-source-options'), '正在读取可搜索站点…'); await loadSources(true); }
    if (!$('remote-search-dialog').open) return;
    renderRemoteSourceOptions(); renderRemoteSearch(); $('remote-search-query').focus();
  }
  function renderRemoteSourceOptions() {
    const sources = state.sources.filter((source) => source.enabled !== false);
    const container = $('remote-source-options'); container.replaceChildren();
    if (!state.sourcesLoaded) {
      container.append(el('p', 'field-error', '暂时无法读取资源站配置。'), button('重新读取', 'secondary', async () => { await loadSources(true); renderRemoteSourceOptions(); }, 'refresh'));
      return;
    }
    if (!state.remoteSelectedSources) state.remoteSelectedSources = new Set(sources.map((source) => String(source.id)));
    if (!sources.length) { container.append(el('p', 'field-hint', '还没有已启用的资源站。请关闭此窗口，在“资源站”页面配置或启用站点。')); return; }
    sources.forEach((source) => {
      const label = el('label', 'checkbox-label'); const checkbox = el('input'); checkbox.type = 'checkbox'; checkbox.value = String(source.id); checkbox.checked = state.remoteSelectedSources.has(String(source.id));
      checkbox.addEventListener('change', () => { if (checkbox.checked) state.remoteSelectedSources.add(String(source.id)); else state.remoteSelectedSources.delete(String(source.id)); });
      label.append(checkbox, el('span', '', source.name || '资源站')); container.append(label);
    });
  }
  async function startRemoteSearch(event) {
    event.preventDefault();
    if (state.remoteSubmitting || remoteSearchHasWork()) return;
    const query = $('remote-search-query').value.trim();
    const enabled = new Set(state.sources.filter((source) => source.enabled !== false).map((source) => String(source.id)));
    const sourceIds = [...(state.remoteSelectedSources || [])].filter((id) => enabled.has(id));
    if (!query) { showError('remote-search-error', '请输入游戏名称或关键词。'); return; }
    if (!sourceIds.length) { showError('remote-search-error', '请选择至少一个已启用的资源站。'); return; }
    state.remoteSubmitting = true; const seq = ++state.remoteSearchSeq;
    showError('remote-search-error', ''); setBusy($('remote-search-submit'), true, '提交搜索…'); renderRemoteSearch();
    try {
      const search = await api('/api/resource-searches', { method: 'POST', body: { query, source_ids: sourceIds } });
      if (seq !== state.remoteSearchSeq || !state.authenticated) return;
      if (!search.id) throw new Error('服务器未返回搜索任务编号，请重试。');
      state.remoteSearch = search; state.remotePage = 1;
    } catch (error) { showError('remote-search-error', errorText(error)); }
    finally { state.remoteSubmitting = false; setBusy($('remote-search-submit'), false); renderRemoteSearch(); }
  }
  function renderRemoteSearch() {
    const focusKey = document.activeElement?.dataset?.focusKey;
    const search = state.remoteSearch; const status = $('remote-search-status'); const sourcesStatus = $('remote-search-source-status');
    sourcesStatus.replaceChildren();
    $('remote-pagination').hidden = true;
    const submit = $('remote-search-submit'); submit.disabled = state.remoteSubmitting || remoteSearchHasWork();
    if (!search) {
      status.textContent = state.remoteSubmitting ? '正在创建后台搜索任务…' : '输入关键词，搜索你选择的资源站。';
      empty($('remote-search-results'), '搜索站点里的游戏', '选中结果加入资源库后，可以查看该版本提供的下载入口。', 'search'); return;
    }
    const results = Array.isArray(search.results) ? search.results : [];
    const pages = Math.max(1, Math.ceil(results.length / RESOURCE_PAGE_SIZE));
    state.remotePage = Math.max(1, Math.min(state.remotePage, pages));
    $('remote-pagination').hidden = pages <= 1;
    $('remote-page-label').textContent = `第 ${state.remotePage} / ${pages} 页 · 共 ${results.length} 条`;
    $('remote-prev').disabled = state.remotePage <= 1; $('remote-next').disabled = state.remotePage >= pages;
    const labels = { queued: '搜索排队中', running: '正在搜索', completed: '搜索完成', partial: '部分站点完成', failed: '搜索失败', interrupted: '搜索已中断' };
    const importing = results.filter((result) => ['queued', 'importing'].includes(result.import_status)).length;
    status.textContent = `“${search.query || ''}” · ${labels[search.status] || search.status} · ${results.length} 条结果${importing ? ` · ${importing} 项正在加入资源库` : ''}`;
    (Array.isArray(search.sources) ? search.sources : []).forEach((source) => {
      const row = el('div', 'remote-source-state'); row.append(el('strong', '', source.name || '资源站'), el('span', '', `${labels[source.status] || source.status || '待搜索'}${source.count !== undefined ? ` · ${source.count} 条` : ''}`));
      if (source.error) row.append(el('p', '', typeof source.error === 'string' ? source.error : '站点暂时不可用')); sourcesStatus.append(row);
    });
    if (search.error) showError('remote-search-error', typeof search.error === 'string' ? search.error : '搜索任务发生错误，请查看各站点状态。');
    const container = $('remote-search-results'); container.replaceChildren();
    if (!results.length) {
      if (['queued', 'running'].includes(search.status)) loading(container, 'NAS 正在搜索资源站，结果会陆续显示…');
      else empty(container, '没有找到结果', search.status === 'failed' ? '请检查站点错误，或稍后再次搜索。' : '尝试缩短关键词、更换名称，或选择其他已启用站点。', 'search');
      return;
    }
    const offset = (state.remotePage - 1) * RESOURCE_PAGE_SIZE;
    results.slice(offset, offset + RESOURCE_PAGE_SIZE).forEach((result) => {
      const row = el('article', 'remote-result'); const cover = el('div', 'remote-result-cover'); const coverUrl = safeCover(result.cover);
      if (coverUrl) { const img = el('img'); img.src = coverUrl; img.alt = ''; img.loading = 'lazy'; img.addEventListener('error', () => cover.replaceChildren(icon('console')), { once: true }); cover.append(img); } else cover.append(icon('console'));
      const body = el('div', 'remote-result-body'); body.append(el('h3', '', result.title || '未命名资源'));
      const tags = el('div', 'game-meta'); tags.append(el('span', 'tag', result.source_name || '资源站')); if (result.platform) tags.append(el('span', 'tag', platformName(result))); body.append(tags);
      const url = safeUrl(result.url);
      if (url) { const link = el('a', 'remote-result-link', '查看来源文章'); link.href = url; link.target = '_blank'; link.rel = 'noopener noreferrer'; link.append(icon('external')); body.append(link); }
      if (result.import_error) body.append(el('p', 'field-error', result.import_error));
      if (result.import_status === 'imported') body.append(el('p', 'remote-import-note', `已加入资源库${result.added_count !== undefined ? ` · ${result.added_count} 个资源入口` : ''}。格式未明确的入口可在资源库勾选“显示格式待确认的资源”。`));
      const pending = state.pendingImports.has(String(result.id)); const active = ['queued', 'importing'].includes(result.import_status);
      const label = pending ? '正在提交…' : result.import_status === 'imported' ? '已加入' : result.import_status === 'queued' ? '等待读取详情' : result.import_status === 'importing' ? '正在读取详情' : result.import_status === 'failed' ? '重试加入' : '加入资源库';
      const add = button(label, result.import_status === 'imported' ? 'secondary' : 'primary', () => importRemoteResult(result), result.import_status === 'imported' ? 'check' : 'plus');
      add.dataset.focusKey = `remote-import:${result.id}`;
      add.disabled = pending || active || result.import_status === 'imported' || state.remoteSubmitting;
      row.append(cover, body, add); container.append(row);
    });
    restoreRenderedFocus(container, focusKey);
  }
  async function pollRemoteSearch() {
    if (!state.remoteSearch?.id || state.remotePollBusy || !state.authenticated) return;
    const seq = state.remoteSearchSeq; const id = String(state.remoteSearch.id);
    const imported = new Set((state.remoteSearch.results || []).filter((item) => item.import_status === 'imported').map((item) => String(item.id)));
    state.remotePollBusy = true;
    try {
      const updated = await api(`/api/resource-searches/${encodeURIComponent(id)}`, { timeout: 15000 });
      if (seq !== state.remoteSearchSeq || !state.authenticated) return;
      state.remoteSearch = updated; showError('remote-search-error', ''); renderRemoteSearch();
      if ((updated.results || []).some((item) => item.import_status === 'imported' && !imported.has(String(item.id)))) { await loadCatalog(); toast('资源站结果已加入资源库；未标注格式的入口可勾选“显示格式待确认的资源”查看。'); }
    } catch (error) { showError('remote-search-error', `搜索状态暂未更新：${errorText(error)}`); }
    finally { state.remotePollBusy = false; }
  }
  async function importRemoteResult(result) {
    const id = String(result.id); const searchId = state.remoteSearch?.id;
    if (!searchId || state.pendingImports.has(id) || ['queued', 'importing', 'imported'].includes(result.import_status)) return;
    state.pendingImports.add(id); showError('remote-search-error', ''); renderRemoteSearch();
    try {
      const updated = await api(`/api/resource-searches/${encodeURIComponent(searchId)}/results/${encodeURIComponent(id)}/import`, { method: 'POST', body: {} });
      if (String(state.remoteSearch?.id) !== String(searchId) || !state.authenticated) return;
      state.remoteSearch.results = (state.remoteSearch.results || []).map((item) => String(item.id) === id ? { ...item, ...updated } : item);
      if (updated.import_status === 'imported') { await loadCatalog(); toast('已加入资源库；未标注格式的入口可勾选“显示格式待确认的资源”查看。'); }
      else toast('已提交详情读取，完成后加入资源库');
    } catch (error) { showError('remote-search-error', errorText(error)); }
    finally { state.pendingImports.delete(id); renderRemoteSearch(); }
  }

  function sourceRunActive(run) { return SOURCE_ACTIVE.has(run?.status); }
  function elapsedText(value) {
    const seconds = Math.max(0, Math.floor(finite(value) || 0));
    if (seconds >= 3600) return `${Math.floor(seconds / 3600)} 小时 ${Math.floor(seconds % 3600 / 60)} 分`;
    return seconds >= 60 ? `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒` : `${seconds} 秒`;
  }
  function sourceScheduleText(source) {
    if (source.enabled === false) return '站点已停用 · 定时同步停用';
    const schedules = [source.sync_interval_hours ? `每日增量${source.next_sync_at ? ' · 下次 ' + dateText(source.next_sync_at) : ''}` : '每日增量已关闭'];
    schedules.push(source.full_interval_days ? `每 ${source.full_interval_days} 天全量${source.next_full_at ? ' · 下次 ' + dateText(source.next_full_at) : ''}` : '仅首次自动全量');
    return schedules.join(' ｜ ');
  }
  function trackSourceRun(sourceId, run) {
    if (!run?.id) return;
    const id = String(sourceId); const source = state.sources.find((item) => String(item.id) === id);
    const previous = source?.last_run;
    if ((finite(run.items_saved) || 0) > (previous?.id === run.id ? finite(previous.items_saved) || 0 : 0)) state.sourceCatalogDirty = true;
    if (source && (!previous || previous.id === run.id || sourceRunActive(run))) source.last_run = run;
    if (sourceRunActive(run)) state.sourceRuns.set(String(run.id), id); else state.sourceRuns.delete(String(run.id));
    const history = state.sourceHistory.get(id);
    if (history) {
      const index = history.findIndex((item) => String(item.id) === String(run.id));
      if (index >= 0) history[index] = run;
      else { history.unshift(run); if (history.length > 20) history.pop(); }
    }
  }
  async function loadSources(silent = false) {
    if (state.sourceLoading || !state.authenticated) return;
    state.sourceLoading = true;
    if (!silent) showError('sources-page-error', '');
    if (!state.sourcesLoaded && !silent) loading($('source-list'), '正在读取资源站配置…');
    try {
      const data = await api('/api/sources');
      if (!state.authenticated) return;
      const items = Array.isArray(data.items) ? data.items : [];
      const previous = new Map(state.sources.map((source) => [String(source.id), source.last_run]));
      state.sources = items; state.sourcesLoaded = true; state.sourceRuns.clear();
      for (const source of items) {
        const run = source.last_run; const old = previous.get(String(source.id));
        if ((finite(run?.items_saved) || 0) > (run?.id === old?.id ? finite(old?.items_saved) || 0 : 0)) state.sourceCatalogDirty = true;
        if (run) trackSourceRun(source.id, run);
      }
      showError('sources-page-error', ''); renderSources();
    } catch (error) {
      showError('sources-page-error', `资源站状态暂未更新：${errorText(error)}`);
      if (!state.sourcesLoaded && !silent) empty($('source-list'), '暂时无法读取资源站', errorText(error), 'globe', { text: '重试', icon: 'refresh', run: () => loadSources() });
    } finally { state.sourceLoading = false; }
  }
  function renderSourceRun(run, source, history = false) {
    const sync = el('div', `source-sync${history ? ' source-history-run' : ''}`);
    const heading = el('div', 'source-sync-heading');
    const mode = run.mode || source.sync_mode || 'limited';
    const modeLabel = { full: '全量扫描', incremental: '增量检测', limited: '限定页数' }[mode] || mode;
    const triggerLabel = { initial: '首次扫描', manual: '手动触发', scheduled: '定时触发' }[run.trigger] || '后台触发';
    heading.append(el('span', '', `${history ? dateText(run.created_at) : '当前 / 最近任务'} · ${modeLabel} · ${triggerLabel}`), el('span', `job-phase ${['queued', 'running'].includes(run.status) ? 'active' : run.status === 'completed' ? 'completed' : ['failed', 'interrupted'].includes(run.status) ? 'failed' : 'waiting'}`, SOURCE_STATUS[run.status] || run.status)); sync.append(heading);
    const counters = el('div', 'source-counters');
    const apiCatalog = run.api_catalog === true;
    const resourceTotal = Math.max(0, finite(run.resources_total) ?? 0);
    const examined = Math.max(0, finite(run.items_examined) ?? 0);
    const counterValues = apiCatalog
      ? [['已检查 / 资源总数', run.api_list_ready ? `${examined} / ${resourceTotal}` : '—'], ['待处理资源', run.api_list_ready ? Math.max(0, finite(run.resources_pending) ?? resourceTotal - examined) : '—'], ['保存资源', run.items_saved], ['未变化资源', run.items_unchanged]]
      : [['已读取', run.pages_fetched], ['待处理', run.pages_pending], ['失败', run.pages_failed], ['发现资源', run.items_found], ['保存资源', run.items_saved]];
    for (const [label, value] of counterValues) {
      const counter = el('div'); counter.append(el('strong', '', typeof value === 'string' ? value : finite(value) ?? 0), el('span', '', label)); counters.append(counter);
    }
    sync.append(counters);
    if (apiCatalog && run.api_list_ready && resourceTotal > 0) {
      const progress = el('progress', 'source-resource-progress'); progress.max = resourceTotal; progress.value = Math.min(examined, resourceTotal);
      progress.setAttribute('aria-label', `已检查 ${examined} / ${resourceTotal} 个资源`); sync.append(progress);
    }
    if (!apiCatalog && mode === 'incremental') sync.append(el('p', 'source-run-timing', `已跳过 ${finite(run.pages_skipped) || 0} 个已知详情页`));
    const timing = el('p', 'source-run-timing', `后台已耗时 ${elapsedText(run.elapsed_seconds)}（不含暂停与排队）${apiCatalog ? ` · ${run.api_list_ready ? '目录已载入，按资源逐条处理' : '等待载入资源目录'}` : finite(run.pages_discovered) !== null ? ` · 已发现 ${run.pages_discovered} 个页面` : ''}`); sync.append(timing);
    if (apiCatalog && run.current_title) sync.append(el('p', 'source-current-url', `${run.status === 'paused' ? '暂停位置' : '最近处理资源'}：${run.current_title}`));
    if (run.current_url) { const current = el('p', 'source-current-url'); current.append(el('span', '', run.status === 'paused' ? '暂停位置' : run.status === 'running' ? '正在处理' : '最近处理'), el('code', '', run.current_url)); sync.append(current); }
    if (sourceRunActive(run)) sync.append(el('p', 'source-background-note', run.status === 'paused' ? '任务已保存在 NAS，继续后从已保存进度接着扫描；暂停期间不会新建同站定时任务。' : apiCatalog ? '正在检查游戏资料并缓存封面。目录载入后仍需处理其中的资源；关闭网页后，NAS 会继续运行。' : '扫描范围随发现的链接增长，因此不显示总百分比。关闭网页后，NAS 会继续运行。'));
    if (run.stop_reason) sync.append(el('p', 'source-background-note', `停止原因：${run.stop_reason}`));
    if (run.incomplete && !sourceRunActive(run)) sync.append(el('p', 'source-background-note', apiCatalog ? '本次任务尚未处理全部资源，已保存内容仍然保留。' : '本次扫描未覆盖全部发现的页面，已保存资源仍然保留。'));
    const messages = [...(Array.isArray(run.errors) ? run.errors : []).map((error) => `${error.status_code ? `${error.status_code} · ` : ''}${error.message || ''}${error.url ? `（${error.url}）` : ''}`), ...textList(run.warnings)];
    if (messages.length) { const errors = el('div', 'source-sync-errors'); messages.slice(0, history ? 3 : 8).forEach((message) => errors.append(el('p', '', message))); const shown = history ? 3 : 8; if (messages.length > shown) errors.append(el('p', '', `另有 ${messages.length - shown} 条记录`)); sync.append(errors); }
    if (sourceRunActive(run)) {
      const actions = el('div', 'source-run-actions'); const pending = state.pendingSources.has(String(source.id));
      const nextAction = run.status === 'paused' ? 'resume' : 'pause';
      const control = button(nextAction === 'resume' ? '继续同步' : '暂停同步', 'secondary', () => runSourceControl(source, run, nextAction), nextAction === 'resume' ? 'refresh' : 'clock'); control.disabled = pending;
      const cancel = button('取消任务', 'danger', () => confirmCancelSourceRun(source, run), 'close'); cancel.disabled = pending;
      control.dataset.focusKey = `run:${run.id}:${history}:${nextAction}`; cancel.dataset.focusKey = `run:${run.id}:${history}:cancel`;
      actions.append(control, cancel); sync.append(actions);
    }
    return sync;
  }
  function renderSourceHistory(source) {
    const id = String(source.id); const wrap = el('div', 'source-history'); const open = state.sourceHistoryOpen.has(id);
    const toggle = button(open ? '收起同步历史' : '查看同步历史（最近 20 次）', 'text-button', async () => {
      if (state.sourceHistoryOpen.has(id)) state.sourceHistoryOpen.delete(id);
      else { state.sourceHistoryOpen.add(id); if (!state.sourceHistory.has(id)) loadSourceHistory(id); }
      renderSources();
    }, open ? 'chevron-up' : 'chevron-down');
    toggle.setAttribute('aria-expanded', String(open)); toggle.dataset.sourceAction = 'history'; toggle.dataset.sourceId = id; wrap.append(toggle);
    toggle.dataset.focusKey = `source:${id}:history`;
    if (open) {
      const content = el('div', 'source-history-content');
      if (state.sourceHistoryErrors.has(id)) { const error = el('div', 'notice error-notice', state.sourceHistoryErrors.get(id)); error.append(button('重试', 'text-button', () => loadSourceHistory(id), 'refresh')); content.append(error); }
      const history = state.sourceHistory.get(id);
      if (!history && state.sourceHistoryLoading.has(id)) loading(content, '正在读取同步历史…');
      else if (history?.length) history.slice(0, 20).forEach((run) => content.append(renderSourceRun(run, source, true)));
      else if (!state.sourceHistoryErrors.has(id)) content.append(el('p', 'source-background-note', '暂无同步历史。此处记录资源站扫描，与游戏下载任务分开。'));
      wrap.append(content);
    }
    return wrap;
  }
  async function loadSourceHistory(sourceId, silent = false) {
    const id = String(sourceId); if (state.sourceHistoryLoading.has(id) || !state.authenticated) return;
    state.sourceHistoryLoading.add(id); state.sourceHistoryErrors.delete(id);
    if (!silent) renderSources();
    try {
      const result = await api(`/api/source-runs?source_id=${encodeURIComponent(id)}`);
      if (!state.authenticated) return;
      state.sourceHistory.set(id, (Array.isArray(result.items) ? result.items : []).slice(0, 20));
    } catch (error) { state.sourceHistoryErrors.set(id, errorText(error)); }
    finally { state.sourceHistoryLoading.delete(id); if (state.authenticated) renderSources(); }
  }
  function isAuthenticatedSource(source) {
    return source?.source_kind === 'dabings' || source?.adapter === 'dabings' || (source?.seed_urls || []).some((value) => {
      try { return new URL(value).hostname === 'dabings.cn'; } catch (_) { return false; }
    });
  }
  function sourceAuthText(status) {
    if (!status) return '登录本站账号后可获取下载入口';
    const labels = { valid: '登录有效', authorized: '登录有效', authenticated: '登录有效', expired: '登录已过期', unauthorized: '尚未登录', not_authorized: '尚未登录', not_configured: '尚未登录', invalid: '登录已失效', unknown: '登录状态待检测', error: '检测未完成' };
    const name = status.account?.nickname || status.account?.username;
    return `${labels[status.status] || (status.configured ? '已保存登录，待检测' : '尚未登录')}${name ? ` · ${name}` : ''}`;
  }
  function sourceQuotaText(quota) {
    if (!quota || typeof quota !== 'object') return '获取入口使用站点的正常配额，不自动兑换积分。';
    const remaining = finite(quota.remaining ?? quota.left ?? quota.remain);
    const total = finite(quota.total ?? quota.limit);
    const used = finite(quota.used);
    if (remaining !== null) return `今日剩余 ${remaining} 次${total === null ? '' : ` / 共 ${total} 次`}。不会自动兑换积分。`;
    if (used !== null && total !== null) return `今日已用 ${used} / ${total} 次。不会自动兑换积分。`;
    return '配额以站点返回的下载结果为准，不自动兑换积分。';
  }
  function resetSourceAuth() {
    state.sourceAuthSeq += 1; state.sourceCaptchaSeq += 1; state.sourceAuthSource = null; state.sourceCaptcha = null; state.sourceAuthBusy = false;
    $('source-auth-password').value = ''; $('source-auth-captcha-input').value = ''; $('source-auth-username').value = '';
    $('source-auth-captcha-image').removeAttribute('src'); $('source-auth-captcha-image').hidden = true;
    setBusy($('source-auth-submit'), false); setBusy($('source-auth-check'), false); setBusy($('source-auth-logout'), false); setBusy($('source-auth-captcha-refresh'), false);
  }
  function renderSourceAuth() {
    const source = state.sourceAuthSource;
    if (!source) return;
    const status = state.sourceAuth.get(String(source.id));
    $('source-auth-status').textContent = sourceAuthText(status);
    $('source-auth-quota').textContent = sourceQuotaText(status?.quota);
    $('source-auth-logout').hidden = !status?.configured;
    for (const id of ['source-auth-submit', 'source-auth-check', 'source-auth-logout', 'source-auth-captcha-refresh', 'source-auth-username', 'source-auth-password', 'source-auth-captcha-input']) $(id).disabled = state.sourceAuthBusy;
    $('source-auth-submit').disabled = state.sourceAuthBusy || !state.sourceCaptcha;
  }
  async function openSourceAuth(source) {
    resetSourceAuth(); state.sourceAuthSource = source;
    $('source-auth-title').textContent = `${source.name || '资源站'} · 账号登录`;
    showError('source-auth-error', ''); renderSourceAuth(); $('source-auth-dialog').showModal();
    await checkSourceAuth(false);
  }
  async function checkSourceAuth(check = true) {
    const source = state.sourceAuthSource; if (!source || state.sourceAuthBusy) return;
    const seq = state.sourceAuthSeq; state.sourceAuthBusy = true; renderSourceAuth(); setBusy($('source-auth-check'), true, '正在检测…');
    try {
      const result = await api(`/api/sources/${encodeURIComponent(source.id)}/auth${check ? '?check=true' : ''}`, { lockOnUnauthorized: false });
      if (seq !== state.sourceAuthSeq) return;
      state.sourceAuth.set(String(source.id), result); showError('source-auth-error', ''); renderSources();
    } catch (error) { if (seq === state.sourceAuthSeq) showError('source-auth-error', errorText(error)); }
    finally { if (seq === state.sourceAuthSeq) { state.sourceAuthBusy = false; setBusy($('source-auth-check'), false); renderSourceAuth(); } }
  }
  async function refreshSourceCaptcha() {
    const source = state.sourceAuthSource; if (!source || state.sourceAuthBusy) return;
    const seq = state.sourceAuthSeq, captchaSeq = ++state.sourceCaptchaSeq;
    state.sourceAuthBusy = true; state.sourceCaptcha = null; $('source-auth-captcha-input').value = '';
    $('source-auth-captcha-image').hidden = true; $('source-auth-captcha-image').removeAttribute('src');
    renderSourceAuth(); setBusy($('source-auth-captcha-refresh'), true, '正在加载…'); showError('source-auth-error', '');
    try {
      const result = await api(`/api/sources/${encodeURIComponent(source.id)}/captcha`, { lockOnUnauthorized: false });
      if (seq !== state.sourceAuthSeq || captchaSeq !== state.sourceCaptchaSeq) return;
      const image = String(result.image_data_url || ''), captchaId = result.captcha_id || result.id;
      if (!captchaId || !/^data:image\/(?:svg\+xml|png|jpeg|webp);base64,[A-Za-z0-9+/=]+$/.test(image)) throw new Error('站点未返回可显示的验证码，请重新获取。');
      state.sourceCaptcha = String(captchaId); $('source-auth-captcha-image').src = image; $('source-auth-captcha-image').hidden = false;
    } catch (error) { if (seq === state.sourceAuthSeq) showError('source-auth-error', errorText(error)); }
    finally { if (seq === state.sourceAuthSeq && captchaSeq === state.sourceCaptchaSeq) { state.sourceAuthBusy = false; setBusy($('source-auth-captcha-refresh'), false); renderSourceAuth(); } }
  }
  async function submitSourceLogin(event) {
    event.preventDefault(); const source = state.sourceAuthSource;
    if (!source || state.sourceAuthBusy || !state.sourceCaptcha) return;
    const body = { username: $('source-auth-username').value.trim(), password: $('source-auth-password').value, captcha_id: state.sourceCaptcha, captcha: $('source-auth-captcha-input').value.trim() };
    if (!body.username || !body.password || !body.captcha) { showError('source-auth-error', '请填写账号、密码和验证码。'); return; }
    const seq = state.sourceAuthSeq; state.sourceAuthBusy = true; renderSourceAuth(); setBusy($('source-auth-submit'), true, '正在登录…'); showError('source-auth-error', '');
    $('source-auth-password').value = ''; $('source-auth-captcha-input').value = ''; state.sourceCaptcha = null;
    try {
      const result = await api(`/api/sources/${encodeURIComponent(source.id)}/login`, { method: 'POST', body, lockOnUnauthorized: false });
      if (seq !== state.sourceAuthSeq) return;
      state.sourceAuth.set(String(source.id), result); renderSources(); toast('资源站账号已登录');
    } catch (error) { if (seq === state.sourceAuthSeq) showError('source-auth-error', `${errorText(error)} 请重新获取验证码后再试。`); }
    finally { body.password = ''; body.captcha = ''; if (seq === state.sourceAuthSeq) { state.sourceAuthBusy = false; setBusy($('source-auth-submit'), false); $('source-auth-captcha-image').hidden = true; $('source-auth-captcha-image').removeAttribute('src'); renderSourceAuth(); } }
  }
  async function logoutSource() {
    const source = state.sourceAuthSource; if (!source || state.sourceAuthBusy) return;
    const seq = state.sourceAuthSeq; state.sourceAuthBusy = true; renderSourceAuth(); setBusy($('source-auth-logout'), true, '正在退出…');
    try {
      const result = await api(`/api/sources/${encodeURIComponent(source.id)}/logout`, { method: 'POST', body: {}, lockOnUnauthorized: false });
      if (seq !== state.sourceAuthSeq) return;
      state.sourceAuth.set(String(source.id), result); showError('source-auth-error', ''); renderSources(); toast('已清除 NAS 保存的本站登录');
    } catch (error) { if (seq === state.sourceAuthSeq) showError('source-auth-error', errorText(error)); }
    finally { if (seq === state.sourceAuthSeq) { state.sourceAuthBusy = false; setBusy($('source-auth-logout'), false); renderSourceAuth(); } }
  }
  async function resolveSourceResource(item, control) {
    const id = String(item.id); if (state.sourceResolving.has(id)) return;
    state.sourceResolving.add(id); const seq = state.sessionSeq; setBusy(control, true, '正在获取…');
    try {
      const result = await api(`/api/resources/${encodeURIComponent(id)}/resolve`, { method: 'POST', body: {}, lockOnUnauthorized: false, timeout: 60000 });
      if (!state.authenticated || seq !== state.sessionSeq) return;
      const entries = (Array.isArray(result.items) ? result.items : []).filter((entry) => !entry.source_resolve_required && entry.provider !== 'source');
      if (!entries.length) throw new Error('站点尚未提供可用下载入口。');
      await loadCatalog(true);
      if (!state.authenticated || seq !== state.sessionSeq) return;
      if ($('game-variants-dialog').open) $('game-variants-dialog').close();
      if (entries.length === 1 && entries[0].provider === 'baidu') { openShare(entries[0]); return; }
      $('source-links-title').textContent = item.title || '选择下载入口'; $('source-links-list').replaceChildren();
      for (const entry of entries) {
        const row = el('div', 'source-link-choice'); row.append(el('strong', '', channelName(entry)));
        if (entry.share_pwd) row.append(el('p', 'field-hint', `提取码 ${entry.share_pwd}`));
        if (entry.provider === 'baidu') row.append(button('浏览安装包', 'primary', () => { $('source-links-dialog').close(); openShare(entry); }, 'arrow-right'));
        else appendResourceAction(row, entry);
        $('source-links-list').append(row);
      }
      $('source-links-dialog').showModal();
    } catch (error) {
      if (seq !== state.sessionSeq) return;
      toast(errorText(error), true);
      if (error.httpStatus === 401) {
        if (!state.sourcesLoaded) await loadSources(true);
        if (!state.authenticated || seq !== state.sessionSeq) return;
        const source = state.sources.find((source) => String(source.id) === String(item.source_id));
        if (source) await openSourceAuth(source);
      }
    } finally { state.sourceResolving.delete(id); setBusy(control, false); }
  }
  function renderSources() {
    const target = $('source-list');
    const focusKey = document.activeElement?.dataset?.focusKey;
    if (!state.sources.length) { empty(target, '连接第一个资源站', '添加站点后，NAS 会在后台扫描资源。', 'globe', { text: '配置资源站', icon: 'plus', run: () => openSourceDialog() }); return; }
    const fragment = document.createDocumentFragment();
    for (const source of state.sources) {
      const card = el('article', 'source-card'); const header = el('div', 'source-card-heading'); const symbol = el('span', 'source-icon'); symbol.append(icon('globe'));
      const title = el('div', 'source-card-title'); title.append(el('h2', '', source.name || '资源站'));
      (source.seed_urls || []).forEach((url) => title.append(el('p', 'source-url', url)));
      header.append(symbol, title, el('span', `job-phase ${source.enabled !== false ? 'completed' : ''}`, source.enabled !== false ? '已启用' : '已停用')); card.append(header);
      const tags = el('div', 'source-config-tags');
      if (source.qr_enabled) tags.append(el('span', 'tag', '二维码识别已开启'));
      if (source.last_full_at) tags.append(el('span', 'tag', `最近全量 ${dateText(source.last_full_at, true)}`));
      if (tags.childElementCount) card.append(tags);
      card.append(el('p', 'source-schedule', sourceScheduleText(source)));
      if (isAuthenticatedSource(source)) {
        const login = el('div', 'source-login-summary'); const info = el('div');
        const auth = state.sourceAuth.get(String(source.id)) || source.auth;
        info.append(el('strong', '', sourceAuthText(auth)), el('p', 'field-hint', sourceQuotaText(auth?.quota)));
        const manage = button('站点账号', 'secondary', () => openSourceAuth(source), 'lock'); manage.dataset.focusKey = `source:${source.id}:auth`;
        login.append(info, manage); card.append(login);
      }
      const run = source.last_run; if (run) card.append(renderSourceRun(run, source));
      const footer = el('div', 'source-card-footer');
      footer.append(el('span', 'subtle', run?.status === 'paused' ? '任务已暂停；删除站点前请先取消任务。' : run ? `最近同步 ${dateText(run.finished_at || run.created_at, true)}` : '尚未同步 · 访问失败会保留已有资源'));
      const actions = el('div', 'source-actions'); const pending = state.pendingSources.has(String(source.id)); const active = sourceRunActive(run);
      const edit = button('配置', 'secondary', () => openSourceDialog(source), 'settings'); edit.disabled = pending || active;
      const toggle = button(source.enabled !== false ? '停用' : '启用', 'secondary', () => updateSourceEnabled(source), source.enabled !== false ? 'close' : 'check'); toggle.disabled = pending || active;
      const mode = el('select', 'source-manual-mode'); mode.setAttribute('aria-label', `${source.name} 手动扫描方式`);
      for (const [value, label] of [['incremental','增量检测'], ['full','全量扫描'], ['limited','限定页数']]) {
        const option = el('option', '', label); option.value = value; mode.append(option);
      }
      mode.value = state.sourceManualModes.get(source.id) || (source.initial_full_pending ? 'full' : 'incremental');
      mode.dataset.focusKey = `source:${source.id}:mode`; mode.addEventListener('change', () => state.sourceManualModes.set(source.id, mode.value));
      const sync = button(active ? run.status === 'paused' ? '任务已暂停' : '同步进行中' : '立即运行', 'primary', () => syncSource(source, mode.value), 'refresh'); sync.disabled = pending || active || source.enabled === false; mode.disabled = sync.disabled;
      const remove = button('删除站点', 'danger', () => confirmDeleteSource(source), 'trash'); remove.disabled = pending || active;
      [[edit, 'edit'], [toggle, 'toggle'], [sync, 'sync'], [remove, 'delete']].forEach(([element, action]) => { element.dataset.focusKey = `source:${source.id}:${action}`; });
      if (active) remove.title = '请先完成或取消同步任务，再删除站点配置';
      actions.append(edit, toggle, remove, mode, sync); footer.append(actions); card.append(footer, renderSourceHistory(source)); fragment.append(card);
    }
    target.replaceChildren(fragment);
    restoreRenderedFocus(target, focusKey);
  }
  function openSourceDialog(source = null) {
    state.editingSource = source;
    $('source-dialog-title').textContent = source ? '编辑资源站' : '配置资源站';
    $('source-name').value = source?.name || '';
    $('source-url').value = (source?.seed_urls || []).join('\n');
    $('source-max-pages').value = source?.max_pages ?? 3;
    $('source-max-depth').value = source?.max_depth ?? 1;
    $('source-sync-interval').value = String(source?.sync_interval_hours ?? 24);
    $('source-full-interval').value = String(source?.full_interval_days ?? 0);
    $('source-enabled').checked = source?.enabled !== false;
    $('source-qr-enabled').checked = source?.qr_enabled !== false;
    updateSourceScheduleHint();
    showError('source-form-error', ''); $('source-dialog').showModal(); $('source-name').focus();
  }
  function updateSourceScheduleHint() {
    $('source-next-sync').textContent = !$('source-enabled').checked ? '站点已停用，启用后执行扫描计划。' : '保存后可在站点卡片查看下次运行时间。';
  }
  async function saveSource(event) {
    event.preventDefault(); const save = $('source-save-button'); if (save.disabled) return;
    const urls = $('source-url').value.split(/\s+/).filter(Boolean);
    try {
      if (!urls.length) throw new Error('请填写至少一个资源入口地址。');
      const parsed = urls.map((value) => new URL(value));
      if (parsed.some((url) => !['http:', 'https:'].includes(url.protocol))) throw new Error('资源入口只支持 HTTP 或 HTTPS 地址。');
      if (new Set(parsed.map((url) => url.hostname.toLowerCase())).size > 1) throw new Error('同一资源站的所有入口必须属于同一个网站域名。');
    } catch (error) { showError('source-form-error', error instanceof TypeError ? '请检查资源入口的网址格式。' : errorText(error)); return; }
    const payload = { name: $('source-name').value.trim(), seed_urls: urls, enabled: $('source-enabled').checked, sync_interval_hours: Number($('source-sync-interval').value), full_interval_days: Number($('source-full-interval').value), qr_enabled: $('source-qr-enabled').checked, max_pages: Number($('source-max-pages').value), max_depth: Number($('source-max-depth').value) };
    setBusy(save, true, '正在保存…'); showError('source-form-error', '');
    try {
      await api(state.editingSource ? `/api/sources/${encodeURIComponent(state.editingSource.id)}/update` : '/api/sources', { method: 'POST', body: payload });
      $('source-dialog').close(); toast('资源站配置已保存'); await loadSources();
    } catch (error) { showError('source-form-error', errorText(error)); }
    finally { setBusy(save, false); }
  }
  async function updateSourceEnabled(source) {
    const id = String(source.id); if (state.pendingSources.has(id)) return;
    state.pendingSources.add(id); renderSources();
    try { await api(`/api/sources/${encodeURIComponent(id)}/update`, { method: 'POST', body: { enabled: source.enabled === false } }); await loadSources(); toast(source.enabled === false ? '资源站已启用' : '资源站已停用'); }
    catch (error) { toast(errorText(error), true); }
    finally { state.pendingSources.delete(id); renderSources(); }
  }
  function confirmDeleteSource(source) {
    const id = String(source.id);
    if (state.pendingSources.has(id) || sourceRunActive(source.last_run)) return;
    openConfirmation({
      title: '删除资源站配置',
      intro: `确认删除“${source.name || '资源站'}”的配置？已有游戏资源、封面缓存和下载任务会保留。`,
      preview: { entries: [{ name: source.name || '资源站', path: (source.seed_urls || []).join('\n') }] },
      notice: '删除后，此站点不再出现在资源站列表中。如需再次同步，可以重新添加站点。',
      errorInstruction: '请关闭此窗口，刷新站点状态后重新确认。',
      submitLabel: '确认删除站点',
      execute: async () => {
        state.pendingSources.add(id); renderSources();
        try {
          const result = await api(`/api/sources/${encodeURIComponent(id)}/delete`, { method: 'POST', body: {} });
          return { ...result, ok: result.deleted === true };
        } finally { state.pendingSources.delete(id); renderSources(); }
      },
      onSuccess: async () => {
        for (const [runId, sourceId] of state.sourceRuns) if (String(sourceId) === id) state.sourceRuns.delete(runId);
        state.sourceHistory.delete(id); state.sourceHistoryOpen.delete(id); state.sourceHistoryErrors.delete(id);
        if (String(state.editingSource?.id) === id) { if ($('source-dialog').open) $('source-dialog').close(); state.editingSource = null; }
        state.sources = state.sources.filter((item) => String(item.id) !== id); renderSources();
        toast('资源站已删除，已有资源和下载任务已保留'); await loadSources();
      },
    });
  }
  async function syncSource(source, mode) {
    const id = String(source.id); if (state.pendingSources.has(id)) return;
    state.pendingSources.add(id); renderSources();
    try {
      const run = await api(`/api/sources/${encodeURIComponent(id)}/sync`, { method: 'POST', body: { mode } });
      trackSourceRun(id, run);
      toast('后台同步已提交，关闭网页后会继续运行');
      if (!sourceRunActive(run)) await loadCatalog();
    } catch (error) { toast(errorText(error), true); }
    finally { state.pendingSources.delete(id); renderSources(); }
  }
  async function pollSourceRuns() {
    const results = await Promise.allSettled([...state.sourceRuns].map(async ([runId, sourceId]) => {
      const run = await api(`/api/source-runs/${encodeURIComponent(runId)}`, { timeout: 12000 });
      if (!state.authenticated) return;
      trackSourceRun(sourceId, run);
    }));
    const errors = results.filter((result) => result.status === 'rejected').map((result) => errorText(result.reason));
    if (errors.length) showError('sources-page-error', `任务进度暂未更新：${[...new Set(errors)].join('；')}`);
    if (state.authenticated && state.sourcesLoaded) renderSources();
  }
  async function sourceRunAction(source, run, action) {
    const id = String(source.id);
    if (state.pendingSources.has(id)) throw new Error('站点操作正在进行，请稍后重试。');
    state.pendingSources.add(id); renderSources();
    try {
      const updated = await api(`/api/source-runs/${encodeURIComponent(run.id)}/${action}`, { method: 'POST', body: {} });
      trackSourceRun(id, updated); return updated;
    } finally { state.pendingSources.delete(id); renderSources(); }
  }
  async function runSourceControl(source, run, action) {
    try { await sourceRunAction(source, run, action); toast(action === 'pause' ? '任务已暂停，当前页面请求结束后保存进度' : '任务已继续，从保存进度接着扫描'); }
    catch (error) { toast(errorText(error), true); }
  }
  function confirmCancelSourceRun(source, run) {
    if (!sourceRunActive(run) || state.pendingSources.has(String(source.id))) return;
    openConfirmation({ title: '取消资源站同步', intro: `停止“${source.name || '资源站'}”的这次同步？已保存的资源、封面和游戏下载任务会保留。`,
      preview: { entries: [{ name: source.name || '资源站', path: run.current_url || (source.seed_urls || []).join('\n') }] },
      notice: '当前页面请求结束后停止扫描。此操作仅取消本次任务，站点的后续定时同步计划仍然保留。',
      errorInstruction: '请关闭窗口，刷新任务状态后重新确认。', submitLabel: '确认取消同步',
      execute: async () => { const updated = await sourceRunAction(source, run, 'cancel'); return { ...updated, ok: updated.status === 'cancelled' }; },
      onSuccess: async () => { toast('本次同步已取消，已保存资源保留'); await loadSources(true); },
    });
  }

  function setStorageTab(tab) {
    if (!['nas', 'ps5'].includes(tab)) return;
    state.storageTab = tab; state.storageLoaded = false; state.storageData = null; state.storageSelected.clear();
    document.querySelectorAll('[data-storage-tab]').forEach((b) => { const active = b.dataset.storageTab === tab; b.classList.toggle('selected', active); b.setAttribute('aria-pressed', String(active)); });
    $('nas-cache-options').hidden = tab !== 'nas'; $('ps5-file-options').hidden = tab !== 'ps5';
    $('storage-ps5-volumes').hidden = tab !== 'ps5';
    $('storage-select-all').hidden = tab === 'ps5';
    loadStorage();
  }
  async function loadStorageVolumes() {
    const seq = ++state.storageVolumesSeq, session = state.sessionSeq;
    const grid = $('storage-ps5-volumes');
    const current = () => seq === state.storageVolumesSeq && session === state.sessionSeq && state.storageTab === 'ps5' && state.authenticated;
    grid.replaceChildren(el('p', 'subtle', '正在读取 PS5 存储容量…'));
    try {
      const data = await api('/api/console/status', { timeout: 40000 });
      if (current()) renderConsoleVolumes(grid, data);
    } catch (error) {
      if (current()) grid.replaceChildren(el('p', 'subtle', `无法读取 PS5 存储容量：${errorText(error)}`));
    }
  }
  async function loadStorage(path, append = false) {
    if (!state.authenticated) return;
    const tab = state.storageTab; const seq = ++state.storageSeq;
    if (tab === 'ps5' && path === undefined && !append) loadStorageVolumes();
    const targetPath = path === undefined ? state.storagePaths[tab] : path;
    state.storageLoading = true; $('storage-refresh-button').disabled = true; $('storage-more-button').disabled = true;
    showError('storage-page-error', '');
    if (!append) { state.storageSelected.clear(); loading($('storage-file-list'), tab === 'nas' ? '正在读取 NAS 缓存…' : '正在读取 PS5 文件…'); }
    updateStorageSelection();
    const offset = append ? state.storageData?.next_offset || 0 : 0;
    try {
      const url = tab === 'nas' ? `/api/cache?path=${encodeURIComponent(targetPath || '')}` : `/api/console/files?path=${encodeURIComponent(targetPath || '/data')}&offset=${offset}&limit=128`;
      const data = await api(url, { timeout: 60000 });
      if (seq !== state.storageSeq || !state.authenticated) return;
      if (append && state.storageData) data.entries = [...(state.storageData.entries || []), ...(data.entries || [])];
      state.storageData = data; state.storagePaths[tab] = data.path ?? targetPath; state.storageLoaded = true;
      renderStorage();
    } catch (error) {
      if (seq !== state.storageSeq) return;
      showError('storage-page-error', errorText(error));
      if (!append) empty($('storage-file-list'), '目录暂不可用', errorText(error), 'folder', { text: '重试', icon: 'refresh', run: () => loadStorage(targetPath) });
    } finally { if (seq === state.storageSeq) { state.storageLoading = false; $('storage-refresh-button').disabled = false; $('storage-more-button').disabled = false; updateStorageSelection(); } }
  }
  function directoryEntry(entry) { return entry.is_dir === true || entry.is_dir === 1 || ['dir', 'directory', 'folder'].includes(String(entry.kind || '').toLowerCase()); }
  function renderStorage() {
    const data = state.storageData || {}; const nas = state.storageTab === 'nas'; const entries = Array.isArray(data.entries) ? data.entries : [];
    const summary = $('storage-summary'); const title = el('div', 'storage-summary-title');
    title.append(el('h2', '', nas ? 'NAS 下载缓存' : 'PS5 文件目录'), el('p', '', nas ? data.root || '下载根目录' : data.path || '/data')); summary.replaceChildren(title);
    if (nas) {
      summary.append(summaryStat('可用空间', bytes(data.usage?.free_bytes)), summaryStat('总容量', bytes(data.usage?.total_bytes)));
      const settings = data.settings || state.settings || {};
      $('cache-retention-summary').textContent = settings.auto_cleanup === false ? '自动清理已关闭，可在此手动预览并清理缓存。' : retainText(settings.retain_hours ?? 24);
      $('storage-footnote').textContent = data.notice || '活跃任务、待核实安装结果和引擎使用中的文件会被保护。清理前请核对预览中的路径。';
    } else {
      summary.append(summaryStat('已读取项目', entries.length));
      $('ps5-file-path').value = data.path || '/data';
      const roots = Array.isArray(data.roots) ? data.roots : [];
      $('ps5-root-shortcuts').replaceChildren(...roots.map((root) => { const path = typeof root === 'string' ? root : root.path; const b = el('button', '', path); b.type = 'button'; b.addEventListener('click', () => loadStorage(path)); return b; }));
      const cleanupRoots = Array.isArray(data.cleanup_roots) ? data.cleanup_roots.join('、') : '/data/ps5-store';
      $('storage-footnote').textContent = `主机清理仅限 ${cleanupRoots} 下的普通文件或空目录，一次选择一项。游戏包请从“主机游戏”预览卸载，不做目录递归删除。`;
    }
    renderStorageBreadcrumbs(data.path || '', nas);
    const hasMore = !nas && data.next_offset !== null && data.next_offset !== undefined;
    $('storage-item-count').textContent = `${entries.length} 项${hasMore ? ' · 后面还有文件' : ''}`;
    $('storage-load-more').hidden = !hasMore;
    const list = $('storage-file-list'); list.replaceChildren();
    if (!entries.length) {
      const cleaned = nas && data.cleaned_directories > 0;
      empty(list, cleaned ? '没有待清理的缓存文件' : '这个目录是空的', cleaned
        ? `已清理 ${data.cleaned_directories} 个任务的缓存，任务记录可在下载任务中查看。`
        : nas ? '新的下载任务会把文件保存在下载目录中。' : '可以选择其他主机目录继续浏览。', 'folder');
    }
    for (const entry of entries) {
      const isDir = directoryEntry(entry); const path = String(entry.path || ''); const row = el('div', 'storage-file-row'); row.classList.toggle('selected', state.storageSelected.has(path));
      const nameCell = el('div', 'storage-name-cell'); const checkbox = el('input'); checkbox.type = 'checkbox'; checkbox.checked = state.storageSelected.has(path); checkbox.disabled = entry.can_delete !== true; checkbox.setAttribute('aria-label', `选择清理 ${entry.name || path}`);
      checkbox.addEventListener('change', () => {
        if (checkbox.checked) { if (!nas) state.storageSelected.clear(); state.storageSelected.set(path, entry); } else state.storageSelected.delete(path);
        renderStorage();
      });
      nameCell.append(checkbox, icon(isDir ? 'folder' : 'file')); const nameText = el('div');
      if (isDir) { const link = el('button', '', entry.name || path || '文件夹'); link.type = 'button'; link.addEventListener('click', () => loadStorage(path)); nameText.append(link); }
      else nameText.append(el('span', 'storage-entry-name', entry.name || path || '文件'));
      const detail = nas ? (entry.job_id ? `任务 ${entry.job_id}` : entry.managed ? '商店管理的缓存' : '普通缓存文件') : path;
      if (detail) nameText.append(el('p', 'storage-entry-detail', detail)); nameCell.append(nameText);
      row.append(nameCell, el('span', 'storage-file-size', isDir && finite(entry.size) === null ? '目录' : bytes(entry.size)));
      const status = entry.can_delete === true ? (entry.phase ? PHASES[entry.phase] || entry.phase : isDir ? '可预览清理' : '可清理') : entry.blocked_reason || (isDir ? '保护目录，可进入浏览' : '受保护文件');
      const statusCell = el('div', `storage-file-state${entry.can_delete === true ? '' : ' protected'}`, status);
      if (nas && entry.can_delete === true) {
        const remove = button('删除', 'danger storage-row-delete', () => previewStorageCleanup([entry], remove));
        remove.setAttribute('aria-label', `删除 NAS 缓存：${entry.name || path}`);
        statusCell.append(remove);
      }
      row.append(statusCell); list.append(row);
    }
    updateStorageSelection();
  }
  function renderStorageBreadcrumbs(path, nas) {
    const nav = $('storage-breadcrumbs'); nav.replaceChildren();
    const add = (name, target) => { if (nav.childElementCount) nav.append(icon('chevron-right')); const b = el('button', '', name); b.type = 'button'; b.addEventListener('click', () => loadStorage(target)); nav.append(b); };
    if (nas) {
      add('下载根目录', ''); let accumulated = '';
      String(path).split('/').filter(Boolean).forEach((part) => { accumulated = accumulated ? `${accumulated}/${part}` : part; add(part, accumulated); });
    } else {
      const data = state.storageData || {}; const roots = (data.roots || []).map((root) => typeof root === 'string' ? root : root.path).filter(Boolean).sort((a, b) => b.length - a.length);
      const root = roots.find((candidate) => path === candidate || path.startsWith(`${candidate}/`));
      if (root) { add(root, root); let accumulated = root; String(path).slice(root.length).split('/').filter(Boolean).forEach((part) => { accumulated += `/${part}`; add(part, accumulated); }); }
      else add(path || '当前目录', path || '/data');
    }
  }
  function updateStorageSelection() {
    const selected = [...state.storageSelected.values()];
    $('storage-selected-count').textContent = selected.length ? `已选 ${selected.length} 项 · ${bytes(selected.reduce((total, entry) => total + (finite(entry.size) || 0), 0))}` : '未选择清理项目';
    $('storage-clean-button').disabled = !selected.length || state.storageLoading;
    const allowed = (state.storageData?.entries || []).filter((entry) => entry.can_delete === true);
    $('storage-select-all').checked = allowed.length > 0 && allowed.every((entry) => state.storageSelected.has(String(entry.path)));
    $('storage-select-all').indeterminate = selected.length > 0 && !$('storage-select-all').checked;
    $('storage-select-all').disabled = !allowed.length || state.storageLoading;
  }

  function openConfirmation({ title, intro, preview, submitLabel, execute, onSuccess, notice, errorInstruction }) {
    state.confirmation = { preview, execute, onSuccess, errorInstruction }; state.confirming = false;
    $('confirm-dialog-title').textContent = title; $('confirm-intro').textContent = intro; $('confirm-submit-button').textContent = submitLabel; $('confirm-submit-button').disabled = true;
    $('confirm-ack-label').textContent = '我已核对上述对象，确认执行此操作';
    $('confirm-ack').checked = false; $('confirm-ack').disabled = false; showError('confirm-error', '');
    const rows = Array.isArray(preview.entries) ? preview.entries : Array.isArray(preview.items) ? preview.items : [];
    const panel = $('confirm-preview'); panel.replaceChildren();
    if (rows.length) rows.forEach((raw) => {
      const entry = typeof raw === 'string' ? { path: raw } : raw; const row = el('div', 'confirm-target');
      row.append(el('strong', '', entry.name || entry.title_name || entry.title_id || (entry.path ? entry.path.split('/').pop() : '待处理项目')), el('code', '', entry.path || entry.title_id || entry.target || ''));
      const size = entry.size ?? entry.package_bytes;
      if (size !== undefined) row.append(el('p', '', `${bytes(size)}${entry.file_count !== undefined ? ` · ${entry.file_count} 个文件` : ''}`));
      if (Array.isArray(entry.artifacts)) entry.artifacts.forEach((artifact) => { row.append(el('code', '', artifact.path || '路径未知')); if (artifact.size !== undefined) row.append(el('p', '', `${artifact.storage ? storageLabel(artifact.storage) : '游戏文件'} · ${bytes(artifact.size)}`)); });
      if (Object.hasOwn(entry, 'new_cleanup_at')) {
        row.append(el('p', '', `原策略：${retainText(entry.old_retain_hours)}；原清理时间：${entry.old_cleanup_at ? dateText(entry.old_cleanup_at) : '未安排'}`));
        row.append(el('p', '', `新清理时间：${entry.new_cleanup_at ? dateText(entry.new_cleanup_at) : '不安排自动清理'}`));
        if (entry.will_cleanup_now === true) row.append(el('p', '', '已到清理时间：确认后后台会校验并清理此任务缓存。'));
      }
      panel.append(row);
    });
    else { const row = el('div', 'confirm-target'); row.append(el('strong', '', typeof preview.target === 'string' ? preview.target : preview.target?.title_name || preview.target?.title_id || preview.target?.path || '选中的项目')); panel.append(row); }
    if (preview.total_bytes !== undefined || preview.file_count !== undefined) { const total = el('div', 'confirm-total'); total.append(el('span', '', preview.file_count !== undefined ? `共 ${preview.file_count} 个文件` : `共 ${rows.length} 项`), el('strong', '', bytes(preview.total_bytes))); panel.append(total); }
    const warnings = $('confirm-warnings'); warnings.replaceChildren(...textList(preview.warnings).map((message) => el('p', '', message)));
    warnings.append(el('p', '', notice || '此操作会删除上述对象，请核对后再确认。预览令牌过期后，需要重新预览。'));
    $('confirm-dialog').showModal();
  }
  async function previewUninstall() {
    const app = state.appDetail; if (!app || app.can_uninstall !== true) return;
    const b = $('app-details-uninstall'); if (b.disabled) return; setBusy(b, true, '生成预览…');
    try {
      const preview = await api('/api/console/preview', { method: 'POST', body: { action: 'uninstall', title_id: app.title_id }, timeout: 60000 });
      if (!preview.confirmation_token) throw new Error('主机没有返回有效的确认令牌，不能继续卸载。');
      openConfirmation({ title: '预览游戏卸载', intro: `即将卸载 ${app.title_name || app.title || app.title_id}。以下是主机返回的具体处理范围。`, preview, submitLabel: '确认卸载', execute: () => api('/api/console/execute', { method: 'POST', body: { confirmation_token: preview.confirmation_token }, timeout: 60000 }), onSuccess: async () => { $('app-details-dialog').close(); toast('卸载请求已执行，请核对主机最新状态'); await loadConsole(); } });
    } catch (error) { toast(errorText(error), true); }
    finally { setBusy(b, false); }
  }
  async function previewRetentionUpdate() {
    if (!state.authenticated || state.page !== 'settings' || state.retentionPreviewBusy) return;
    const session = state.sessionSeq, request = ++state.retentionPreviewSeq;
    const current = () => state.authenticated && state.sessionSeq === session && state.retentionPreviewSeq === request && state.page === 'settings';
    const control = $('retention-preview-button'); state.retentionPreviewBusy = true; setBusy(control, true, '生成保留策略预览…');
    try {
      const preview = await api('/api/cache/retention/preview', { method: 'POST', body: {}, lockOnUnauthorized: false });
      if (!current()) return;
      if (!preview.confirmation_token || !Array.isArray(preview.entries)) throw new Error('未收到有效的保留策略预览，请稍后重试。');
      if (!preview.entries.length) { toast('没有可更新保留策略的已完成任务'); return; }
      const skipped = Array.isArray(preview.skipped) ? preview.skipped : [];
      const presented = { ...preview, entries: preview.entries.map((entry) => ({ ...entry, name: entry.title || entry.job_id, path: entry.job_id })), warnings: [preview.notice || '', '清理时间已到且自动清理启用时，确认后文件可能很快被删除。仅影响符合条件的已完成任务。', ...skipped.map((entry) => `跳过 ${entry.title || entry.job_id || '任务'}：${entry.reason || '不符合更新条件'}`)].filter(Boolean) };
      openConfirmation({ title: '预览已完成任务的保留策略', intro: `使用已保存的设置：${retainText(preview.retain_hours)}；自动清理${preview.auto_cleanup === true ? '已启用' : '已关闭'}。请逐项核对清理时间。`, preview: presented, submitLabel: '确认更新保留策略', notice: '这次只调整预览中的任务，不会修改正在下载或安装的任务。', errorInstruction: '请重新生成预览后核对，不要重复提交旧的确认令牌。',
        execute: async () => {
          if (!state.authenticated || state.sessionSeq !== session) throw new Error('登录会话已变化，请重新预览。');
          const result = await api('/api/cache/retention/apply', { method: 'POST', body: { confirmation_token: preview.confirmation_token } });
          if (!Number.isInteger(result.applied_count) || result.applied_count < 0 || result.ok === false) throw new Error('服务未确认保留策略更新结果，请刷新后检查。');
          return { ...result, ok: true };
        }, onSuccess: async (result) => { toast(`已更新 ${result.applied_count} 项已完成任务的保留策略`); await loadJobs(); },
      });
      $('confirm-ack-label').textContent = '我已核对清理时间，确认将已保存的保留策略应用到这些任务';
    } catch (error) { if (current()) { if (error.httpStatus === 401) lockApp('访问密钥已失效，请重新输入。'); else toast(errorText(error), true); } }
    finally { if (state.sessionSeq === session && state.retentionPreviewSeq === request) { state.retentionPreviewBusy = false; setBusy(control, false); } }
  }
  async function previewStorageCleanup(entries = [...state.storageSelected.values()], b = $('storage-clean-button')) {
    if (!entries.length || state.storageLoading || state.storagePreviewBusy || b.disabled) return;
    const nas = state.storageTab === 'nas', seq = state.storageSeq, session = state.sessionSeq;
    const current = () => state.authenticated && state.page === 'storage' && seq === state.storageSeq && session === state.sessionSeq;
    state.storagePreviewBusy = true; setBusy(b, true, '生成预览…');
    try {
      const preview = await api(nas ? '/api/cache/preview' : '/api/console/preview', { method: 'POST', body: nas ? { paths: entries.map((entry) => entry.path) } : { action: 'delete', path: entries[0].path }, timeout: 60000 });
      if (!current()) return;
      if (!preview.confirmation_token) throw new Error('未收到有效的清理确认令牌，不能继续操作。');
      openConfirmation({ title: nas ? '预览 NAS 缓存清理' : '预览 PS5 文件清理', intro: nas ? '以下文件将从 NAS 缓存中删除。已安装到 PS5 的游戏不受这次缓存清理影响。' : '以下对象将从 PS5 删除。主机目录只允许清理普通文件或空目录。', preview, submitLabel: nas ? '确认清理缓存' : '确认删除文件', execute: () => api(nas ? '/api/cache/clean' : '/api/console/execute', { method: 'POST', body: { confirmation_token: preview.confirmation_token }, timeout: 60000 }), onSuccess: async (result) => { toast(nas ? `缓存清理完成${result.removed_bytes !== undefined ? `，释放 ${bytes(result.removed_bytes)}` : ''}` : '文件清理已执行'); if (state.storageTab === (nas ? 'nas' : 'ps5')) await loadStorage(); loadStatus().catch(() => {}); } });
    } catch (error) { if (current()) toast(errorText(error), true); }
    finally { state.storagePreviewBusy = false; setBusy(b, false); updateStorageSelection(); }
  }
  async function executeConfirmation(event) {
    event.preventDefault(); const confirmation = state.confirmation;
    if (!confirmation || state.confirming || !$('confirm-ack').checked) return;
    state.confirming = true; $('confirm-ack').disabled = true; const b = $('confirm-submit-button'); setBusy(b, true, '正在执行…'); showError('confirm-error', '');
    try {
      const result = await confirmation.execute();
      if (result.ok !== true) {
        let message = typeof result.detail === 'string' ? result.detail : result.error || `操作尚未确认完成${result.status ? `（${result.status}）` : ''}。`;
        if (result.status === 'partial') message = `清理仅部分完成：已删除 ${result.removed_files ?? 0} 个文件、${result.removed_directories ?? 0} 个目录，释放 ${bytes(result.removed_bytes)}。${message}${result.failed_path ? ` 未完成路径：${result.failed_path}。` : ''}`;
        if (result.requires_refresh) { state.storageLoaded = false; state.storageSelected.clear(); if (state.page === 'storage') await loadStorage(); }
        throw new Error(message);
      }
      $('confirm-dialog').close(); await confirmation.onSuccess(result);
    } catch (error) { const message = `${errorText(error)} ${confirmation.errorInstruction || '请关闭此窗口后重新预览，勿重复提交。'}`; state.confirmation = null; showError('confirm-error', message); if (!$('confirm-dialog').open) toast(message, true); $('confirm-ack').checked = false; }
    finally { state.confirming = false; $('confirm-ack').disabled = !state.confirmation; setBusy(b, false); b.disabled = !state.confirmation || !$('confirm-ack').checked; }
  }

  function bindEvents() {
    document.querySelectorAll('[data-icon]').forEach((node) => node.replaceChildren(icon(node.dataset.icon)));
    document.querySelectorAll('[data-page]').forEach((node) => node.addEventListener('click', (event) => { event.preventDefault(); showPage(node.dataset.page); }));
    $('login-form').addEventListener('submit', (event) => { event.preventDefault(); const key = $('access-key').value; if (key.trim()) login(key); });
    $('toggle-key').addEventListener('click', () => { const visible = $('access-key').type === 'password'; $('access-key').type = visible ? 'text' : 'password'; $('toggle-key').textContent = visible ? '隐藏' : '显示'; $('toggle-key').setAttribute('aria-label', visible ? '隐藏访问密钥' : '显示访问密钥'); });
    $('logout-button').addEventListener('click', () => lockApp());
    $('refresh-button').addEventListener('click', async () => { const b = $('refresh-button'); if (b.disabled || state.polling) return; b.disabled = true; await poll(); b.disabled = false; });
    $('add-resource-button').addEventListener('click', openAddDialog);
    $('remote-search-button').addEventListener('click', openRemoteSearch);
    $('remote-search-form').addEventListener('submit', startRemoteSearch);
    $('add-resource-form').addEventListener('submit', addResource);
    $('resource-share').addEventListener('input', () => {
      const input = $('resource-password');
      if (input.value && input.value !== input.dataset.detected) return;
      let code = '';
      try {
        const url = new URL($('resource-share').value);
        if (['pan.baidu.com','pan.quark.cn','115.com','115cdn.com','anxia.com'].includes(url.hostname)) {
          code = url.searchParams.get('pwd') || url.searchParams.get('password') || url.searchParams.get('passcode') || '';
        }
      } catch (_) { /* Wait for a complete URL. */ }
      input.value = input.dataset.detected = code;
    });
    $('catalog-search').addEventListener('input', (event) => { state.query = event.target.value; state.catalogPage = 1; if (state.page !== 'library' && state.authenticated) showPage('library'); renderCatalog(); });
    applyTheme(currentTheme(), false);
    $('theme-toggle-button').addEventListener('click', toggleTheme);
    $('sidebar-console-card').addEventListener('click', openConsoleConnection);
    $('ps5-status').addEventListener('click', openConsoleConnection);
    $('share-copy-password').addEventListener('click', async () => {
      const pwd = state.share?.item?.share_pwd;
      if (!pwd) return;
      try { await navigator.clipboard?.writeText?.(pwd); toast(`已复制提取码 ${pwd}`); }
      catch (_) { toast(`提取码：${pwd}`); }
    });
    document.querySelectorAll('[data-job-summary-filter]').forEach((b) => b.addEventListener('click', () => {
      const target = b.dataset.jobSummaryFilter;
      setJobFilter(state.jobFilter === target ? 'all' : target);
    }));
    document.addEventListener?.('keydown', (event) => {
      if (event.key !== '/' || !state.authenticated || event.ctrlKey || event.metaKey || event.altKey) return;
      const tag = String(document.activeElement?.tagName || '').toLowerCase();
      if (['input', 'textarea', 'select'].includes(tag)) return;
      event.preventDefault();
      $('catalog-search').focus();
    });
    document.querySelectorAll('dialog').forEach((dialog) => dialog.addEventListener('click', (event) => {
      if (event.target !== dialog) return;
      if (dialog.id === 'confirm-dialog' && state.confirming) return;
      if (dialog.id === 'share-dialog' && state.submittingJob) return;
      if (dialog.id === 'cloud-library-dialog' && state.librarySubmitting) return;
      if (dialog.id === 'reuse-base-dialog' && state.reuseBaseSubmitting) return;
      if (dialog.id === 'package-choice-dialog' && state.packageSubmitting) return;
      dialog.close();
    }));
    document.querySelectorAll('[data-library-category]').forEach((button) => button.addEventListener('click', () => selectLibraryCategory(button.dataset.libraryCategory)));
    $('cloud-library-channel').addEventListener('change', (event) => selectCloudLibraryChannel(event.target.value));
    $('cloud-channel-fnos').addEventListener('click', () => selectCloudLibraryChannel('fnos'));
    $('cloud-channel-bdpan').addEventListener('click', () => selectCloudLibraryChannel('bdpan'));
    $('cloud-library-refresh').addEventListener('click', () => browseCloudLibrary(state.libraryPath, state.libraryPage));
    $('cloud-library-prev').addEventListener('click', () => browseCloudLibrary(state.libraryPath, state.libraryPage - 1));
    $('cloud-library-next').addEventListener('click', () => browseCloudLibrary(state.libraryPath, state.libraryPage + 1));
    $('cloud-library-download').addEventListener('click', () => submitCloudLibraryFile('download'));
    $('cloud-library-install').addEventListener('click', () => submitCloudLibraryFile('download_install'));
    $('cloud-library-dialog').addEventListener('cancel', (event) => { if (state.librarySubmitting) event.preventDefault(); });
    $('cloud-library-dialog').addEventListener('close', () => { state.librarySelection = null; $('cloud-library-password').value = ''; });
    document.querySelectorAll('[data-format]').forEach((control) => control.addEventListener('click', () => setFormatFilter(control.dataset.format)));
    $('catalog-show-unknown').addEventListener('change', (event) => showUnknownResources(event.target.checked));
    $('variant-show-unknown').addEventListener('change', (event) => showUnknownResources(event.target.checked));
    document.querySelectorAll('[data-variant-format]').forEach((control) => control.addEventListener('click', () => { state.variantFormat = control.dataset.variantFormat; state.variantPage = 1; renderVariants(); }));
    $('variant-prev').addEventListener('click', () => { state.variantPage -= 1; renderVariants(); });
    $('variant-next').addEventListener('click', () => { state.variantPage += 1; renderVariants(); });
    $('game-variants-dialog').addEventListener('close', () => { state.variantGame = null; });
    $('catalog-prev').addEventListener('click', () => { state.catalogPage -= 1; renderCatalog(); });
    $('catalog-next').addEventListener('click', () => { state.catalogPage += 1; renderCatalog(); });
    $('remote-prev').addEventListener('click', () => { state.remotePage -= 1; renderRemoteSearch(); });
    $('remote-next').addEventListener('click', () => { state.remotePage += 1; renderRemoteSearch(); });
    document.querySelectorAll('[data-platform]').forEach((b) => b.addEventListener('click', () => { state.platform = b.dataset.platform; state.catalogPage = 1; document.querySelectorAll('[data-platform]').forEach((other) => { const active = other === b; other.classList.toggle('selected', active); other.setAttribute('aria-pressed', String(active)); }); renderCatalog(); }));
    document.querySelectorAll('[data-job-filter]').forEach((b) => b.addEventListener('click', () => setJobFilter(b.dataset.jobFilter)));
    document.querySelectorAll('[data-close-dialog]').forEach((b) => b.addEventListener('click', () => $(b.dataset.closeDialog).close()));
    $('share-dialog').addEventListener('close', () => {
      if (state.share) stopShareScan(state.share);
      state.browseSeq += 1;
      state.share = null;
      $('archive-password').value = '';
      $('share-file-filter').value = '';
      updateShareBrowserToolbar(null);
    });
    $('share-view-tree').addEventListener('click', () => setShareViewMode('tree'));
    $('share-view-grouped').addEventListener('click', () => setShareViewMode('grouped'));
    $('share-expand-all').addEventListener('click', () => expandAllShareFolders());
    $('share-collapse-all').addEventListener('click', () => collapseAllShareFolders());
    $('share-scan-stop').addEventListener('click', () => { stopShareScan(); if (state.share?.treeEnabled) renderShareView(state.share); });
    $('share-file-filter').addEventListener('input', (event) => {
      if (!state.share?.treeEnabled) return;
      state.share.filterQuery = event.target.value;
      renderShareView(state.share);
    });
    $('package-choice-form').addEventListener('submit', submitPackageChoice);
    $('reuse-base-form').addEventListener('submit', submitReuseBase);
    $('reuse-base-dialog').addEventListener('close', () => { state.reuseBase = null; state.reuseBaseSeq += 1; });
    $('reuse-base-refresh').addEventListener('click', () => { const job = state.jobs.find((item) => String(item.id) === state.reuseBase?.jobId); if (job) openReuseBase(job); });
    $('package-choice-dialog').addEventListener('close', () => { state.packageChoice = null; });
    $('archive-retry-form').addEventListener('submit', submitPasswordRetry);
    $('archive-retry-dialog').addEventListener('close', () => { state.passwordRetryJob = null; $('archive-retry-password').value = ''; });
    $('file-prev-page').addEventListener('click', () => { if (state.share && state.share.page > 1) browseShare(state.share.path, state.share.page - 1); });
    $('file-next-page').addEventListener('click', () => { if (state.share?.hasMore) browseShare(state.share.path, state.share.page + 1); });
    $('download-only-button').addEventListener('click', () => createJob('download'));
    $('download-install-button').addEventListener('click', () => createJob('download_install'));
    $('selection-clear-button').addEventListener('click', () => { if (state.submittingJob || state.share?.planAttempt?.uncertain) return; shareSelections().clear(); updateSelection(); showError('job-submit-error', ''); });
    $('settings-form').addEventListener('submit', saveSettings);
    $('retention-preview-button').addEventListener('click', previewRetentionUpdate);
    $('cloud-check-button').addEventListener('click', () => loadCloudAccounts(true));
    $('cloud-channel-form').addEventListener('submit', saveCloudChannel);
    $('download-backend').addEventListener('change', () => { state.cloudChannelDirty = true; });
    $('fnos-config-form').addEventListener('submit', saveFnosConfig);
    for (const id of ['fnos-address-input', 'fnos-root-input']) $(id).addEventListener('input', () => { state.cloudConfigDirty = true; renderCloudConfiguration(); });
    $('cloud-baidu-authorize').addEventListener('click', () => openCloudAuth('bdpan'));
    $('cloud-fnos-authorize').addEventListener('click', () => openCloudAuth('fnos'));
    $('fnos-bind-button').addEventListener('click', () => changeCloudConfig({}, '/api/cloud/fnos/bind'));
    $('fnos-mapping-button').addEventListener('click', () => changeCloudConfig({}, '/api/cloud/fnos/mapping'));
    $('cloud-auth-accepted').addEventListener('change', renderCloudAuth);
    $('cloud-auth-start').addEventListener('click', startCloudAuth);
    $('cloud-auth-check').addEventListener('click', checkCloudAuth);
    $('cloud-auth-cancel').addEventListener('click', cancelCloudAuth);
    $('cloud-auth-code').addEventListener('input', renderCloudAuth);
    $('cloud-auth-code-form').addEventListener('submit', submitCloudAuthCode);
    $('cloud-auth-dialog').addEventListener('close', () => { stopCloudAuthPolling(false); });
    $('console-refresh-button').addEventListener('click', loadConsole);
    $('console-connect-button').addEventListener('click', openConsoleConnection);
    $('settings-connect-button').addEventListener('click', openConsoleConnection);
    $('console-connection-dialog').addEventListener('close', resetConsoleConnection);
    $('console-connection-address').addEventListener('input', () => { resetConsoleConnection(); renderConsoleConnection(); });
    $('console-connection-form').addEventListener('submit', (event) => { event.preventDefault(); consoleConnectionAction('check'); });
    $('console-connection-pair').addEventListener('click', () => consoleConnectionAction('pair'));
    $('console-connection-cancel').addEventListener('click', () => consoleConnectionAction('cancel'));
    $('console-connection-save').addEventListener('click', () => consoleConnectionAction('save'));
    $('console-connection-code').addEventListener('input', renderConsoleConnection);
    $('console-connection-code-form').addEventListener('submit', (event) => { event.preventDefault(); consoleConnectionAction('confirm', $('console-connection-code').value); });
    $('installed-search').addEventListener('input', (event) => { state.installedQuery = event.target.value; renderInstalled(); });
    $('app-details-dialog').addEventListener('close', () => { state.appDetailSeq += 1; state.appDetail = null; });
    $('app-details-uninstall').addEventListener('click', previewUninstall);
    $('add-source-button').addEventListener('click', () => openSourceDialog());
    $('source-form').addEventListener('submit', saveSource);
    $('source-auth-form').addEventListener('submit', submitSourceLogin);
    $('source-auth-dialog').addEventListener('close', resetSourceAuth);
    $('source-auth-captcha-refresh').addEventListener('click', refreshSourceCaptcha);
    $('source-auth-check').addEventListener('click', () => checkSourceAuth(true));
    $('source-auth-logout').addEventListener('click', logoutSource);
    $('resource-input-kind').addEventListener('change', updateResourceInput);
    $('resource-file').addEventListener('change', () => {
      if (!$('resource-title').value && $('resource-file').files[0]) $('resource-title').value = $('resource-file').files[0].name.replace(/\.torrent$/i, '');
    });
    $('source-sync-interval').addEventListener('change', updateSourceScheduleHint);
    $('source-enabled').addEventListener('change', updateSourceScheduleHint);
    document.querySelectorAll('[data-storage-tab]').forEach((b) => b.addEventListener('click', () => setStorageTab(b.dataset.storageTab)));
    $('storage-refresh-button').addEventListener('click', () => loadStorage());
    $('ps5-file-path-form').addEventListener('submit', (event) => { event.preventDefault(); loadStorage($('ps5-file-path').value.trim()); });
    $('storage-more-button').addEventListener('click', () => loadStorage(undefined, true));
    $('storage-select-all').addEventListener('change', (event) => {
      if (state.storageTab !== 'nas') return;
      state.storageSelected.clear();
      if (event.target.checked) (state.storageData?.entries || []).filter((entry) => entry.can_delete === true).forEach((entry) => state.storageSelected.set(String(entry.path), entry));
      renderStorage();
    });
    $('storage-clean-button').addEventListener('click', () => previewStorageCleanup());
    $('confirm-ack').addEventListener('change', () => { $('confirm-submit-button').disabled = state.confirming || !$('confirm-ack').checked; });
    $('confirm-form').addEventListener('submit', executeConfirmation);
    $('confirm-dialog').addEventListener('close', () => { state.confirmation = null; });
    $('retain-hours').addEventListener('input', updateRetentionPresets);
    document.querySelectorAll('[data-retention]').forEach((b) => b.addEventListener('click', () => { $('retain-hours').value = b.dataset.retention; updateRetentionPresets(); }));
    window.addEventListener('hashchange', () => { const page = location.hash.slice(1); if (Object.keys(PAGES).includes(page)) showPage(page, false); });
  }

  function boot() {
    bindEvents();
    const fragment = location.hash.slice(1);
    let token = '';
    if (fragment.startsWith('token=')) {
      try { token = new URLSearchParams(fragment).get('token') || ''; } catch (_) { /* Clear malformed fragments as well. */ }
      history.replaceState(null, '', `${location.pathname}${location.search}`);
    } else if (Object.keys(PAGES).includes(fragment)) state.page = fragment;
    if (!token) { try { token = sessionStorage.getItem(SESSION_KEY) || ''; } catch (_) { /* Login remains available. */ } }
    if (token) login(token);
  }
  boot();
})();
