(() => {
  'use strict';
  const page = document.body.dataset.workspace;
  if (!page) return;
  const currentFeature=document.body.dataset.checkinChannel?document.body.dataset.checkinChannel+'-checkin':({'chat':'lingxi','lingxi-tasks':'lingxi','recharge-tasks':'recharge'}[page]||page);
  if (!window.__lingxiWorkspaceFetchWrapped__) {
    window.__lingxiWorkspaceFetchWrapped__ = true;
    const workspaceFetch = window.fetch.bind(window);
    const safeMethods = new Set(['GET', 'HEAD', 'OPTIONS']);
    let featureReloading = false;
    let cachedCsrfToken = null;
    let pendingCsrfRefresh = null;

    const readCsrfToken = () => {
      if (cachedCsrfToken) return cachedCsrfToken;
      const token = document.querySelector?.('meta[name="workspace-csrf-token"]')?.content?.trim() || '';
      if (token) cachedCsrfToken = token;
      return token;
    };
    const writeCsrfToken = token => {
      const meta = document.querySelector?.('meta[name="workspace-csrf-token"]');
      if (meta) meta.setAttribute('content', token);
    };
    const clearCsrfCache = () => {
      cachedCsrfToken = null;
      writeCsrfToken('');
    };
    const refreshCsrfToken = () => {
      if (pendingCsrfRefresh) return pendingCsrfRefresh;
      pendingCsrfRefresh = (async () => {
        try {
          const res = await workspaceFetch('/api/csrf', {
            method: 'GET',
            credentials: 'same-origin',
            cache: 'no-store',
          });
          if (!res || !res.ok) return '';
          const data = typeof res.json === 'function' ? await res.json().catch(() => null) : null;
          const token = typeof data?.csrf_token === 'string' ? data.csrf_token.trim() : '';
          if (token) {
            cachedCsrfToken = token;
            writeCsrfToken(token);
            return token;
          }
          return '';
        } catch {
          return '';
        }
      })().finally(() => {
        pendingCsrfRefresh = null;
      });
      return pendingCsrfRefresh;
    };
    const resolveCsrfTarget = (input, init) => {
      const method = (
        (init && init.method)
        || (input && typeof input === 'object' && typeof input.method === 'string' && input.method)
        || 'GET'
      ).toUpperCase();
      if (safeMethods.has(method)) return false;
      const rawUrl = typeof input === 'string'
        ? input
        : (input && typeof input.href === 'string'
            ? input.href
            : (input && typeof input.url === 'string' ? input.url : ''));
      if (!rawUrl) return false;
      if (typeof URL === 'function' && location?.href) {
        try {
          const parsed = new URL(rawUrl, location.href);
          if (parsed.origin !== location.origin) return false;
          if (parsed.pathname === '/recharge' || parsed.pathname.startsWith('/recharge/')) return false;
          return true;
        } catch {
          return false;
        }
      }
      if (!rawUrl.startsWith('/') || rawUrl.startsWith('//')) return false;
      return !(rawUrl === '/recharge' || rawUrl.startsWith('/recharge/'));
    };
    const hasCsrfHeader = (input, init) => {
      if (typeof Headers === 'function') {
        if (init && init.headers && new Headers(init.headers).has('X-CSRF-Token')) return true;
        if (typeof Request === 'function' && input instanceof Request && input.headers.has('X-CSRF-Token')) return true;
        return false;
      }
      const headers = (init && init.headers) || {};
      return Object.keys(headers).some(key => key.toLowerCase() === 'x-csrf-token');
    };
    const attachCsrfHeader = (input, init, token) => {
      if (typeof Headers === 'function') {
        const merged = new Headers(
          (typeof Request === 'function' && input instanceof Request) ? input.headers : undefined
        );
        if (init && init.headers) {
          new Headers(init.headers).forEach((value, key) => merged.set(key, value));
        }
        merged.set('X-CSRF-Token', token);
        return { ...(init || {}), headers: merged };
      }
      return { ...(init || {}), headers: { ...((init && init.headers) || {}), 'X-CSRF-Token': token } };
    };

    window.fetch = async (input, init) => {
      let nextInit = init;
      const needsCsrf = resolveCsrfTarget(input, init);
      if (needsCsrf && !hasCsrfHeader(input, init)) {
        const token = readCsrfToken() || await refreshCsrfToken();
        if (token) nextInit = attachCsrfHeader(input, init, token);
      }
      const response = nextInit === undefined ? await workspaceFetch(input) : await workspaceFetch(input, nextInit);
      if (response.headers.get('X-Workspace-Access')) location.replace('/access?next=' + encodeURIComponent((location.pathname || '') + (location.search || '')));
      if (response.headers.get('X-Workspace-Feature-Disabled') === currentFeature && !featureReloading) { featureReloading = true; location.reload(); }
      if (needsCsrf && response.status === 403 && typeof response.clone === 'function') {
        const payload = await response.clone().json().catch(() => null);
        if (payload && payload.code === 'CSRF_REJECTED') {
          clearCsrfCache();
          void refreshCsrfToken().catch(() => {});
        }
      }
      return response;
    };
  }
  const localHost=['localhost','127.0.0.1','[::1]'].includes(location.hostname);
  if(new URLSearchParams(location.search).get('desktop')==='1')sessionStorage.setItem('desktop-client','1');
  if(localHost&&sessionStorage.getItem('desktop-client')==='1')import('/static/desktop-window.js');
  if(new URLSearchParams(location.search).get('embed')==='1'){
    document.body.classList.add('workspace-embedded');
    window.addEventListener('message', event => {
      if (event.origin === location.origin && event.data?.type === 'accounts-changed') {
        window.dispatchEvent(new Event('accounts-changed'));
      }
    });
    return;
  }
  const favicon=document.querySelector('link[rel="icon"]')||document.createElement('link');
  favicon.rel='icon';favicon.href='/favicon.ico';document.head.append(favicon);
  const symbols={grid:'layout-dashboard',chat:'message-circle',star:'star',recharge:'calendar-clock',
    checkin:'calendar-check-2',monthly:'ticket-percent',wallet:'wallet-cards',rights:'badge-check',
    information:'file-search',users:'users-round',settings:'sliders-horizontal',menu:'menu',
    calendar:'calendar-days',coins:'coins'};
  const icon=name=>`<svg class="workspace-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false"><use href="/static/navigation-icons.svg#${symbols[name]}"/></svg>`;
  const pages = [
    ['home','/','工作台'], ['chat','/lingxi','即时对话'],
    ['lingxi-tasks','/lingxi/tasks','定时发送'],
    ['star-day','/star-day','星动日'], ['net-age','/net-age','网龄'],
    ['recharge','/recharge/','周三充值日'],
    ['recharge-tasks','/recharge/?tab=tasks','周三充值日'],
    ['checkin','/checkin','签到有礼'],
    ['monthly-coupon','/monthly-coupon','每月话费券'],
    ['coupons','/coupons','我的卡券'],
    ['mobile-rights','/mobile-rights','权益领取'],
    ['member-benefits','/member-benefits','会员领取'],
    ['bills','/information','信息查询'],
    ['platforms','/platforms','平台管理'],
  ];
  const chatGroup = {title:'灵犀对话',icon:'chat',keys:['chat','lingxi-tasks'],issueKey:'/lingxi/tasks'};
  const rightsGroup = {title:'我的权益',icon:'rights',keys:['mobile-rights','member-benefits'],issueKey:'/member-benefits'};
  const checkinChannelTitle = {'/checkin/wechat':'微信渠道签到'}[location.pathname];
  const currentGroup = [chatGroup, rightsGroup].find(group => group.keys.includes(page)) || (checkinChannelTitle ? {title:'签到有礼'} : null);

  function renderGroup(group, expanded = false) {
    const links = pages.filter(([key]) => group.keys.includes(key)).map(([key, url, label]) => {
      const active = page === key;
      return `<a href="${url}" class="workspace-subnav-item${active ? ' active' : ''}"${active ? ' aria-current="page"' : ''}>${label}</a>`;
    }).join('');
    return `<details class="workspace-nav-group${currentGroup === group ? ' contains-current' : ''}"${expanded ? ' open' : ''}>
      <summary data-issue-key="${group.issueKey}">${icon(group.icon)}<span>${group.title}</span><svg class="workspace-group-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="m8 10 4 4 4-4"/></svg></summary>
      <div class="workspace-subnav">${links}</div></details>`;
  }

  const nav = document.createElement('aside'); nav.className = 'workspace-nav'; nav.id = 'workspace-navigation';
  nav.innerHTML = `<a class="workspace-brand" href="/" aria-label="本地工具台首页"><span class="workspace-logo"><svg viewBox="0 0 32 32" aria-hidden="true"><path fill="#84beff" d="m16 2 13 7-13 7L3 9Z"/><path fill="#398cff" d="m3 12 11 6v13L3 25Z"/><path fill="#b9daff" d="m18 18 11-6v13l-11 6Z"/></svg></span><span>本地工具台<small>账号与任务</small></span></a>
    <div class="workspace-nav-label">工作空间</div><nav aria-label="主导航"><a href="/" class="workspace-nav-item${page === 'home' ? ' active' : ''}"${page === 'home' ? ' aria-current="page"' : ''}>${icon('grid')}<span>工作台</span></a>
    ${renderGroup(chatGroup)}
    <a href="/star-day" class="workspace-nav-item${page === 'star-day' ? ' active' : ''}"${page === 'star-day' ? ' aria-current="page"' : ''}>${icon('star')}<span>星动日</span></a>
    <a href="/net-age" class="workspace-nav-item${page === 'net-age' ? ' active' : ''}"${page === 'net-age' ? ' aria-current="page"' : ''}>${icon('calendar')}<span>网龄</span></a>
    <a href="/recharge/" class="workspace-nav-item${['recharge','recharge-tasks'].includes(page) ? ' active' : ''}"${['recharge','recharge-tasks'].includes(page) ? ' aria-current="page"' : ''}>${icon('recharge')}<span>周三充值日</span></a>
    <a href="/checkin" class="workspace-nav-item${page === 'checkin' ? ' active' : ''}"${page === 'checkin' ? ' aria-current="page"' : ''}>${icon('checkin')}<span>签到有礼</span></a>
    <a href="/monthly-coupon" class="workspace-nav-item${page === 'monthly-coupon' ? ' active' : ''}"${page === 'monthly-coupon' ? ' aria-current="page"' : ''}>${icon('monthly')}<span>每月话费券</span></a>
    <a href="/coupons" class="workspace-nav-item${page === 'coupons' ? ' active' : ''}"${page === 'coupons' ? ' aria-current="page"' : ''}>${icon('wallet')}<span>我的卡券</span></a>
    ${renderGroup(rightsGroup, currentGroup === rightsGroup)}
    <a href="/information" class="workspace-nav-item${page === 'bills' ? ' active' : ''}"${page === 'bills' ? ' aria-current="page"' : ''}>${icon('information')}<span>信息查询</span></a>
    <div id="workspace-activity-navigation"></div></nav>
    <div class="workspace-nav-divider"></div><a href="/accounts" class="workspace-nav-item${page === 'accounts' ? ' active' : ''}"${page === 'accounts' ? ' aria-current="page"' : ''}>${icon('users')}<span>账号管理</span></a>
    <a href="/platforms" class="workspace-nav-item${page === 'platforms' ? ' active' : ''}"${page === 'platforms' ? ' aria-current="page"' : ''}>${icon('settings')}<span>平台管理</span></a>
    <button type="button" class="workspace-nav-item" data-workspace-logout><svg class="workspace-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4 M16 17l5-5-5-5 M21 12H9"/></svg><span aria-live="polite">退出后台</span></button>
    <div class="workspace-nav-footer"><span class="workspace-service-dot"></span><div>本地服务<small id="workspace-host"></small></div><span class="workspace-private">本机</span></div>`;
  nav.querySelector('#workspace-host').textContent = location.host;
  nav.querySelector('.workspace-private').textContent = localHost?'本机':'远程';
  const logout = nav.querySelector('[data-workspace-logout]');
  logout.addEventListener('click', async () => {
    if (logout.disabled) return;
    logout.disabled = true;
    try {
      const response = await fetch('/api/access/logout', {method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
      if (!response.ok) throw new Error('退出失败');
      location.replace('/access');
    } catch {
      logout.querySelector('span').textContent = '退出失败，点击重试';
      logout.disabled = false;
    }
  });
  const closeNavigation=document.createElement('button');closeNavigation.type='button';closeNavigation.className='workspace-nav-close';closeNavigation.setAttribute('aria-label','收起导航');
  closeNavigation.innerHTML='<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" aria-hidden="true"><path d="m6 6 12 12 M18 6 6 18"/></svg>';
  nav.append(closeNavigation);
  const footer = nav.querySelector('.workspace-nav-footer');
  const networkAddresses = document.createElement('div');networkAddresses.id='workspace-addresses';
  footer.append(networkAddresses);
  window.mountWorkspaceTheme?.(footer);
  const initialNetwork = document.querySelector('meta[name="workspace-network"]');
  if (window.mountWorkspaceNetwork) {
    window.mountWorkspaceNetwork(networkAddresses, initialNetwork ? JSON.parse(initialNetwork.content) : null);
  }
  const current = pages.find(item => item[0] === page);
  const sidebarStorageKey = 'workspace-sidebar-collapsed';
  const sidebarToggleIcon = collapsed => collapsed
    ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/><path d="m14 9 3 3-3 3"/></svg>'
    : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect width="18" height="18" x="3" y="3" rx="2"/><path d="M9 3v18"/><path d="m16 15-3-3 3-3"/></svg>';
  const topbar = document.createElement('header'); topbar.className = 'workspace-topbar';
  topbar.innerHTML = `<div class="workspace-location"><button class="workspace-menu" aria-label="展开导航" aria-controls="workspace-navigation" aria-expanded="false" type="button">${icon('menu')}</button><button class="workspace-sidebar-toggle" aria-label="收起侧边栏" aria-controls="workspace-navigation" aria-expanded="true" type="button">${sidebarToggleIcon(false)}</button><span class="workspace-location-root">工作空间</span><span class="workspace-location-divider">/</span>${currentGroup ? `<span class="workspace-location-parent">${currentGroup.title}</span><span class="workspace-location-divider">/</span>` : ''}<strong></strong></div><div class="workspace-topbar-actions"><span class="workspace-local"><i></i>本地运行</span><a href="/accounts" class="workspace-account-button"><span class="workspace-account-avatar">${icon('users')}</span><span>共享账号</span><span class="workspace-chevron">⌄</span></a></div>`;
  topbar.querySelector('.workspace-location strong').textContent = checkinChannelTitle || (current ? current[2] : document.querySelector('h1')?.textContent || '账号管理');
  const sidebarToggle = topbar.querySelector('.workspace-sidebar-toggle');
  function applyDesktopSidebar(collapsed, persist = false) {
    if (persist) localStorage.setItem(sidebarStorageKey, collapsed ? '1' : '0');
    if (collapsed) document.documentElement.dataset.sidebar = 'collapsed';
    else delete document.documentElement.dataset.sidebar;
    sidebarToggle.setAttribute('aria-expanded', String(!collapsed));
    sidebarToggle.setAttribute('aria-label', collapsed ? '展开侧边栏' : '收起侧边栏');
    sidebarToggle.title = collapsed ? '展开侧边栏' : '收起侧边栏';
    sidebarToggle.innerHTML = sidebarToggleIcon(collapsed);
  }
  applyDesktopSidebar(localStorage.getItem(sidebarStorageKey) === '1');
  sidebarToggle.addEventListener('click', () => {
    applyDesktopSidebar(document.documentElement.dataset.sidebar !== 'collapsed', true);
  });
  window.addEventListener('storage', event => {
    if (event.key === sidebarStorageKey) applyDesktopSidebar(event.newValue === '1');
  });
  const shade = document.createElement('button'); shade.type = 'button'; shade.className = 'workspace-nav-shade'; shade.setAttribute('aria-label','收起导航'); shade.hidden = true;
  function toggleNavigation() {
    const open = document.body.classList.toggle('workspace-nav-open');
    topbar.querySelector('.workspace-menu').setAttribute('aria-expanded',String(open));
    topbar.querySelector('.workspace-menu').setAttribute('aria-label',open ? '收起导航' : '展开导航');
    shade.hidden = !open;
  }
  topbar.querySelector('.workspace-menu').addEventListener('click',toggleNavigation);
  shade.addEventListener('click',toggleNavigation);
  closeNavigation.addEventListener('click',toggleNavigation);
  nav.addEventListener('click',event => {
    if(event.target.closest('[data-account-window]') && document.body.classList.contains('workspace-nav-open')) toggleNavigation();
    const summary = event.target.closest('.workspace-nav-group > summary');
    if (summary && document.documentElement.dataset.sidebar === 'collapsed' && matchMedia('(min-width: 901px)').matches) {
      event.preventDefault();
      applyDesktopSidebar(false, true);
      summary.parentElement.open = true;
    }
  });
  document.addEventListener('keydown',event => { if(event.key === 'Escape' && document.body.classList.contains('workspace-nav-open')) toggleNavigation(); });
  for (const item of nav.querySelectorAll('.workspace-nav-item, .workspace-nav-group > summary')) {
    const text = item.querySelector('span')?.textContent?.trim();
    if (text) { item.dataset.navLabel = text; item.title = text; }
  }
  for (const link of nav.querySelectorAll('a.workspace-nav-item, a.workspace-subnav-item')) {
    link.dataset.issueKey = link.getAttribute('href');
  }
  const accountsLink = nav.querySelector('a[href="/accounts"]');
  if (accountsLink) accountsLink.dataset.issueKey = 'accounts';

  const marker = nav.querySelector('#workspace-activity-navigation');
  const navigation = marker.parentElement;
  let seasonalTimer;
  let refreshing = false, refreshPending = false;

  function renderNavigation(features) {
    clearTimeout(seasonalTimer);
    const active = features.filter(feature => feature.can_delete && feature.active);
    const visible = new Map(active.filter(platform => platform.navigation !== 'checkin').map(platform => [platform.id, platform]));
    const existing = new Map([...navigation.querySelectorAll('a[data-platform-id]')].map(link => [link.dataset.platformId, link]));
    for (const [id, link] of existing) {
      if (!visible.has(id)) link.remove();
    }
    for (const platform of visible.values()) {
      if (existing.has(platform.id)) continue;
      const link = document.createElement('a'); link.href = platform.home;
      link.dataset.platformId=platform.id;
      link.dataset.issueKey = platform.home;
      link.className = 'workspace-nav-item'+(location.pathname === platform.home ? ' active' : '');
      if (location.pathname === platform.home) link.setAttribute('aria-current','page');
      link.innerHTML = icon(platform.home==='/daily-gold'?'coins':'calendar');
      const label = document.createElement('span');label.className='workspace-activity-title';label.textContent = platform.title; link.append(label);
      link.dataset.navLabel = platform.title;
      link.title = platform.title;
      navigation.insertBefore(link, marker);
    }

    const positions = new Map(features.map((feature, index) => [feature.home, index]));
    const roots = [...navigation.children].filter(node => node !== marker && node.getAttribute('href') !== '/');
    const position = node => {
      const link = node.matches('.workspace-nav-group') ? node.querySelector('.workspace-subnav-item') : node;
      return positions.get(link?.getAttribute('href')) ?? positions.size;
    };
    roots.sort((left, right) => position(left) - position(right));
    for (const [index, node] of roots.entries()) {
      const current = navigation.children[index + 1];
      if (current !== node) navigation.insertBefore(node, current);
    }

    for (const link of nav.querySelectorAll('a[href]')) {
      const path = link.getAttribute('href');
      const feature = features.find(item => path === item.home || item.id === 'lingxi' && path === '/lingxi/tasks'
        || item.id === 'recharge' && path.startsWith('/recharge/'));
      if (!feature) continue;
      link.classList.toggle('workspace-feature-disabled', !feature.enabled);
      link.title = feature.enabled ? (link.dataset.navLabel || '') : feature.title + '已关闭，可在平台管理重新开启';
    }

    const remaining = active.map(platform => Date.parse(platform.end_at)-Date.parse(platform.server_time)).filter(Number.isFinite);
    if (remaining.length) seasonalTimer = setTimeout(refreshNavigation, Math.min(Math.max(1000, Math.min(...remaining)), 2147483647));
  }

  async function refreshNavigation() {
    if (refreshing) { refreshPending = true; return; }
    refreshing = true;
    try {
      const response = await fetch('/api/features');
      if (!response.ok) return;
      const {features} = await response.json();
      const current = features.find(item => item.id === currentFeature);
      if (current && !current.enabled !== (document.body.dataset.featureDisabled === 'true')) {
        location.reload();
        return;
      }
      renderNavigation(features);
      window.dispatchEvent(new Event('workspace-navigation-changed'));
    } catch { /* Keep the last confirmed navigation while the service reconnects. */ }
    finally {
      refreshing = false;
      if (refreshPending) { refreshPending = false; void refreshNavigation(); }
    }
  }

  const initialFeatures = document.querySelector('meta[name="workspace-features"]');
  if (initialFeatures) renderNavigation(JSON.parse(initialFeatures.content));
  document.body.prepend(nav, topbar, shade);
  import('/static/updates.js');
  if (!window.mountWorkspaceNetwork) import('/static/network.js');
  import('/static/navigation-issues.js');
  if (!initialFeatures) void refreshNavigation();
  window.addEventListener('features-changed', refreshNavigation);
  window.addEventListener('platforms-changed', refreshNavigation);
  window.addEventListener('focus', refreshNavigation);
  setInterval(() => { if (!document.hidden) refreshNavigation(); }, 15000);

  if (page !== 'home') return;
  const date = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'long',day:'numeric',weekday:'long'});
  document.getElementById('dashboard-date').textContent = date.format(new Date());
  const activeStates = new Set(['preparing','running','queued','receiving','stopping','armed','cancelling','settling']);
  const labels = {waiting:'待执行',preparing:'准备中',running:'执行中',queued:'排队中',receiving:'接收中',stopping:'停止中',completed:'已完成',partial:'部分完成',failed:'失败',cancelled:'已停止',missed:'已错过',interrupted:'已中断'};
  const time = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false});
  function element(tag, className, text) {
    const node = document.createElement(tag); node.className = className; node.textContent = text; return node;
  }
  async function refreshDashboard() {
    const results = await Promise.allSettled(['/api/lingxi/tasks','/recharge/api/accounts'].map(async url => {
      const response = await fetch(url);
      if (!response.ok) throw new Error('暂时无法读取任务');
      return response.json();
    }));
    const [lingxi,recharge] = results;
    document.getElementById('overview-lingxi-waiting').textContent = lingxi.status === 'fulfilled' ? lingxi.value.tasks.filter(job => job.enabled && !activeStates.has(job.state)).length : '—';
    document.getElementById('overview-recharge-waiting').textContent = recharge.status === 'fulfilled' ? Object.values(recharge.value.jobs).filter(job => job.enabled && !activeStates.has(job.state)).length : '—';
    const rows = document.getElementById('dashboard-task-rows');
    if (lingxi.status !== 'fulfilled') {
      const cell = element('td','dashboard-empty','暂时无法读取，进入定时发送页查看。'); cell.colSpan = 4;
      const row = document.createElement('tr'); row.append(cell); rows.replaceChildren(row); return;
    }
    const tasks = [...lingxi.value.tasks].sort((a,b) => Number(b.enabled)-Number(a.enabled) || (b.updated_at || '').localeCompare(a.updated_at || '')).slice(0,5);
    const rendered = tasks.map(job => {
      const row = document.createElement('tr'), account = document.createElement('td');
      account.append(element('strong','',job.account_name),element('small','',job.content));
      const state = document.createElement('td');
      state.append(element('span','dashboard-badge ' + (activeStates.has(job.state) ? 'running' : job.state === 'completed' ? 'success' : job.state === 'waiting' ? 'waiting' : 'attention'),labels[job.state] || job.state));
      const reply = document.createElement('td'), text = element('p','dashboard-reply',job.last_reply?.text || job.message || '暂无回复'); text.title = text.textContent; reply.append(text);
      row.append(account,element('td','dashboard-time',time.format(new Date(job.enabled ? job.next_run_at : job.run_at))),state,reply); return row;
    });
    if (!rendered.length) { const cell = element('td','dashboard-empty','还没有定时任务，先创建第一项预约。'); cell.colSpan = 4; const row = document.createElement('tr'); row.append(cell); rendered.push(row); }
    rows.replaceChildren(...rendered);
    document.getElementById('dashboard-task-total').textContent = `${lingxi.value.tasks.length} 项任务`;
  }
  refreshDashboard();
  window.addEventListener('focus',refreshDashboard);
  setInterval(() => { if (!document.hidden) refreshDashboard(); },15000);
})();
