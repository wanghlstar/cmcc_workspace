(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const dates = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false});
  const busy = new Set();
  let model = {accounts:[], settings:{enabled:true, refresh_time:'09:00'}, campaign:{active:false, ended:false, components:{}}};
  let loading = false, pendingQuery = false, pendingRefresh = false, loaded = false, saving = false, submitting = false, drawTarget = null, expiryTimer;

  function node(tag, className = '', text) {
    const element = document.createElement(tag); element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }
  function date(value) {
    if (!value) return '—';
    const stamp = Date.parse(String(value).replace(/^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})$/, '$1T$2+08:00'));
    return Number.isFinite(stamp) ? dates.format(stamp) : String(value);
  }
  function badge(text, kind = '') { return node('span', 'gd-badge '+kind, text); }
  function feedback(message, success = false) {
    $('gd-feedback').textContent = message; $('gd-feedback').hidden = !message;
    $('gd-feedback').classList.toggle('success', success);
  }
  async function api(path, payload) {
    const response = await fetch(path, payload === undefined ? {} : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    if (!(response.headers.get('Content-Type') || '').includes('application/json')) throw new Error(`本地服务返回异常页面（HTTP ${response.status}），请刷新或重启后重试。`);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || result.message || '操作未完成，请稍后重试。');
    return result;
  }
  // 官方组件视图：活动配置里的组件 + 该账号最近一次观察到的次数/券/任务。
  function componentsOf(account) {
    const observed = account.observation?.components || {};
    return Object.entries(model.campaign.components || {}).map(([id, meta]) => ({
      id, name: meta.name || id, prizes: meta.prizes || [],
      ...(observed[id] || {remaining:null, coupons:null, tasks:null}),
    }));
  }
  function totalRemain(account) {
    return componentsOf(account).reduce((sum, item) => sum + (item.remaining?.remain || 0), 0);
  }
  function couponCount(account) {
    return componentsOf(account).reduce((sum, item) => sum + (item.coupons?.length || 0), 0);
  }
  function remainCell(account) {
    const cell = node('td'), list = node('div', 'gd-stack');
    const items = componentsOf(account);
    if (!items.length) { cell.append(node('small', '', '待查询')); return cell; }
    for (const item of items) {
      const line = node('div', 'gd-line');
      line.append(node('span', 'gd-line-name', item.name));
      if (!item.remaining) line.append(badge('待查询'));
      else if (item.remaining.remain > 0) line.append(badge(`可抽 ${item.remaining.remain} 次`, 'success'));
      else line.append(badge('暂无次数', 'muted'));
      if (item.remaining?.win_remain) line.append(node('small', '', `中奖上限余 ${item.remaining.win_remain}`));
      list.append(line);
    }
    cell.append(list); return cell;
  }
  function couponCell(account) {
    const cell = node('td'), list = node('div', 'gd-stack');
    const items = componentsOf(account);
    const rows = [];
    for (const item of items) {
      for (const coupon of item.coupons || []) rows.push({component:item.name, ...coupon});
      if (item.coupons && !item.coupons.length) rows.push({component:item.name, name:'当前无可领券', muted:true});
    }
    if (!items.some(item => item.coupons)) { cell.append(node('small', '', '待查询')); return cell; }
    for (const row of rows) {
      const line = node('div', 'gd-line');
      line.append(node('span', 'gd-line-name', row.name || '名称待核对'));
      if (row.muted) line.append(node('small', '', row.component));
      else { line.append(node('small', '', row.component)); if (row.use_status) line.append(badge(row.use_status, 'muted')); }
      list.append(line);
    }
    cell.append(list); return cell;
  }
  function taskCell(account) {
    const cell = node('td'), list = node('div', 'gd-stack');
    const tasks = componentsOf(account).flatMap(item => (item.tasks || []).map(task => ({component:item.name, ...task})));
    if (!tasks.length) { cell.append(node('small', '', account.observation ? '官方未返回任务' : '待查询')); return cell; }
    for (const task of tasks) {
      const line = node('div', 'gd-line');
      line.append(node('span', 'gd-line-name', task.name || '任务名称待核对'));
      line.append(badge(task.stage === 'DONE' ? '已完成' : task.stage === 'UNDO' ? '未完成' : (task.stage || '状态未知'),
        task.stage === 'DONE' ? 'success' : 'pending'));
      if (task.today_remain) line.append(node('small', '', `今日余 ${task.today_remain}`));
      if (task.type === 'browse') line.append(node('small', 'gd-hint', '需在官方页面完成'));
      list.append(line);
    }
    cell.append(list); return cell;
  }
  function showRecords(account) {
    $('gd-records-account').textContent = `${account.name || account.phone_masked} · ${account.phone_masked}`;
    const rows = (account.records || []).map(record => {
      const item = node('section', 'gd-record');
      item.append(node('div', 'gd-record-name', record.name || '奖品名称待核对'));
      const meta = node('div', 'gd-record-meta');
      if (record.status) meta.append(node('span', '', record.status));
      if (record.received_at) meta.append(node('time', '', date(record.received_at)));
      item.append(meta); return item;
    });
    $('gd-records-list').replaceChildren(...(rows.length ? rows : [node('p','gd-record-empty','官方暂无中奖记录。')]));
    $('gd-records').showModal();
  }
  function drawDisabled(account) {
    return !model.campaign.active || account.status !== 'active' || account.running || busy.has(account.id)
      || Boolean(account.pending) || !account.observation;
  }
  function render() {
    const search = $('gd-search').value.trim().toLocaleLowerCase(), filter = $('gd-filter').value;
    const shown = model.accounts.filter(account => {
      if (!`${account.name || ''} ${account.phone_masked}`.toLocaleLowerCase().includes(search)) return false;
      if (filter === 'chance') return totalRemain(account) > 0;
      if (filter === 'coupons') return couponCount(account) > 0;
      if (filter === 'records') return (account.records || []).length > 0;
      if (filter === 'attention') return account.status !== 'active' || Boolean(account.observation?.error) || Boolean(account.pending);
      return true;
    });
    $('gd-total').textContent = model.accounts.length;
    $('gd-summary').textContent = `显示 ${shown.length} / ${model.accounts.length} 个 · 有抽奖次数 ${model.accounts.filter(account => totalRemain(account) > 0).length} 个 · 待核实 ${model.accounts.filter(account => account.pending).length} 个`;
    $('gd-auto-summary').textContent = model.settings.enabled
      ? `每天 ${model.settings.refresh_time} 自动查询一次官方状态 · 不自动抽奖 · 全部有效账号`
      : '自动查询已关闭 · 不自动抽奖';
    $('gd-configure').disabled = !loaded || saving || model.campaign.ended;
    $('gd-settings-save').disabled = saving || model.campaign.ended;
    $('gd-refresh').disabled = loading;
    $('gd-ended').hidden = !model.campaign.ended;
    const rows = shown.map(account => {
      const row = node('tr'), identity = node('td');
      identity.setAttribute('data-workspace-account', account.id);
      identity.setAttribute('data-workspace-phone', account.phone_masked || '');
      identity.append(node('strong', '', account.name || account.phone_masked), node('small', '', account.phone_masked));
      if (account.status !== 'active') identity.append(node('small', 'gd-login-warning', '需要重新登录'));
      if (account.pending) identity.append(node('small', 'gd-login-warning', '上一次抽奖待核实'));
      const recent = node('td', 'gd-recent');
      recent.append(node('p', '', account.running || busy.has(account.id) ? '正在处理…'
        : account.observation?.error || (account.observation ? '已查询官方状态' : '尚未查询')),
        node('time', '', account.observation?.date || ''));
      const operations = node('td'), buttons = node('div', 'gd-row-actions');
      const query = node('button', 'secondary', '查询'); query.type = 'button';
      query.disabled = account.running || busy.has(account.id) || account.status !== 'active';
      query.addEventListener('click', () => run(account, 'refresh'));
      const draw = node('button', 'quiet', '抽奖…'); draw.type = 'button';
      draw.disabled = drawDisabled(account);
      draw.addEventListener('click', () => openDraw(account));
    const records = node('button', 'quiet', '记录'); records.type = 'button';
    records.addEventListener('click', () => showRecords(account));
    buttons.append(query, draw, records);
    if (account.pending) {
      const release = node('button', 'quiet', '解除待核实'); release.type = 'button';
      release.disabled = account.running || busy.has(account.id) || account.status !== 'active';
      release.addEventListener('click', () => {
        if (window.confirm('请先在中国移动官方抽奖记录中核实：只有确认官方确实没有本次待核实的抽奖记录，'
            + '才能解除锁定。\n\n解除后再次抽奖会作为一次新的提交；如果官方其实已中奖，请勿解除。\n\n确认官方没有本次抽奖记录并解除待核实？')) {
          run(account, 'release', true);
        }
      });
      buttons.append(release);
    }
      if (account.status !== 'active') {
        const login = node('button', 'quiet', '重新登录'); login.type = 'button';
        login.dataset.accountWindow = ''; login.dataset.accountRelogin = account.id; buttons.append(login);
      }
      operations.append(buttons);
      row.append(identity, remainCell(account), couponCell(account), taskCell(account), recent, operations);
      return row;
    });
    if (!rows.length) {
      const row = node('tr'), cell = node('td', 'gd-empty', model.accounts.length ? '当前筛选下没有账号。' : '共享账号池为空，请从左侧“账号管理”登录。');
      cell.colSpan = 6; row.append(cell); rows.push(row);
    }
    $('gd-accounts').replaceChildren(...rows);
  }
  function updateCampaign() {
    clearTimeout(expiryTimer);
    $('gd-period').textContent = model.campaign.end_at ? `至 ${date(model.campaign.end_at)}` : '活动期限待官方确认';
    $('gd-warning').textContent = model.warning || ''; $('gd-warning').hidden = !model.warning;
    $('gd-rules-text').textContent = model.campaign.rules || ''; $('gd-rules').hidden = !model.campaign.rules;
    const remaining = Date.parse(model.campaign.end_at) - Date.parse(model.server_time);
    if (model.campaign.active && remaining > 0) {
      const deadline = Date.now() + remaining;
      const expire = () => {
        const delay = deadline - Date.now();
        if (delay > 0) { expiryTimer = setTimeout(expire, Math.min(delay, 2147483647)); return; }
        model.campaign.active = false; model.campaign.ended = true; render();
        window.dispatchEvent(new CustomEvent('platforms-changed'));
      };
      expiryTimer = setTimeout(expire, Math.min(remaining, 2147483647));
    }
  }
  async function refresh(query = false) {
    if (loading) { pendingRefresh = true; if (query) pendingQuery = true; return; }
    loading = true; render();
    try {
      model = await api('/api/guandan/status'); loaded = true;
      if (query && model.campaign.active) {
        const first = model.accounts.find(account => account.status === 'active' && !account.running);
        if (first) await api('/api/guandan/run', {id:first.id, kind:'refresh'});
        model = await api('/api/guandan/status');
        feedback('');
      }
      updateCampaign(); $('gd-sync').textContent = '最近同步 '+date(model.server_time);
    } catch (error) { feedback(error.message); }
    finally {
      loading = false; render();
      if (pendingRefresh || pendingQuery) {
        const runQuery = pendingQuery; pendingRefresh = false; pendingQuery = false;
        await refresh(runQuery);
      }
    }
  }
  async function run(account, kind, confirmed = false) {
    busy.add(account.id); render(); feedback('');
    try {
      const payload = {id:account.id, kind};
      if (confirmed) payload.confirmed = true;
      const result = await api('/api/guandan/run', payload);
      feedback(result.message || '已完成。', true);
    } catch (error) { feedback(error.message); }
    finally { busy.delete(account.id); await refresh(); }
  }
  // ------------------------------------------------------------ 抽奖确认
  function fillPrizes() {
    const account = drawTarget, componentId = $('gd-draw-component').value;
    const item = account ? componentsOf(account).find(entry => entry.id === componentId) : null;
    const coupons = item?.coupons || [];
    const options = coupons.map(coupon => {
      const option = node('option', '', `${coupon.name || '名称待核对'}${coupon.use_status ? ' · '+coupon.use_status : ''}`);
      option.value = coupon.prize_code; return option;
    });
    if (!options.length) {
      const option = node('option', '', item && !item.coupons ? '尚未查询，请先点“查询”' : '官方当前没有可领券');
      option.value = ''; options.push(option);
    }
    $('gd-draw-prize').replaceChildren(...options);
    $('gd-draw-note').textContent = item
      ? `${item.name}：剩余 ${item.remaining?.remain ?? '—'} 次${item.remaining?.win_remain ? `，中奖上限余 ${item.remaining.win_remain}` : ''}。`
      : '';
    syncDrawSubmit();
  }
  function syncDrawSubmit() {
    $('gd-draw-submit').disabled = submitting || !$('gd-draw-confirm').checked || !$('gd-draw-prize').value;
  }
  function openDraw(account) {
    drawTarget = account;
    $('gd-draw-account').textContent = `${account.name || account.phone_masked} · ${account.phone_masked}`;
    const options = componentsOf(account).map(item => {
      const option = node('option', '', item.name); option.value = item.id; return option;
    });
    $('gd-draw-component').replaceChildren(...options);
    $('gd-draw-confirm').checked = false; $('gd-draw-error').hidden = true;
    fillPrizes(); $('gd-draw').showModal();
  }
  $('gd-draw-component').addEventListener('change', fillPrizes);
  $('gd-draw-confirm').addEventListener('change', syncDrawSubmit);
  $('gd-draw-form').addEventListener('submit', async event => {
    event.preventDefault();
    const account = drawTarget, componentId = $('gd-draw-component').value, prizeCode = $('gd-draw-prize').value;
    if (!account || submitting || !$('gd-draw-confirm').checked || !prizeCode) return;
    submitting = true; syncDrawSubmit(); $('gd-draw-error').hidden = true;
    busy.add(account.id); render();
    try {
      const result = await api('/api/guandan/run', {id:account.id, kind:'draw', component_id:componentId, prize_code:prizeCode, confirmed:true});
      $('gd-draw').close(); feedback(result.message || '抽奖已提交，请刷新查看官方结果。', true);
    } catch (error) {
      $('gd-draw-error').textContent = error.message; $('gd-draw-error').hidden = false;
    } finally {
      submitting = false; syncDrawSubmit(); busy.delete(account.id); await refresh();
    }
  });
  $('gd-draw-close').addEventListener('click', () => $('gd-draw').close());
  $('gd-draw-cancel').addEventListener('click', () => $('gd-draw').close());
  // ------------------------------------------------------------ 设置
  $('gd-configure').addEventListener('click', () => {
    $('gd-enabled').checked = model.settings.enabled;
    $('gd-refresh-time').value = model.settings.refresh_time;
    $('gd-settings-error').hidden = true; $('gd-settings').showModal();
  });
  $('gd-settings-form').addEventListener('submit', async event => {
    event.preventDefault(); if (saving || model.campaign.ended) return;
    saving = true; render(); $('gd-settings-error').hidden = true;
    try {
      await api('/api/guandan/settings', {enabled:$('gd-enabled').checked, refresh_time:$('gd-refresh-time').value});
      $('gd-settings').close(); await refresh();
    } catch (error) { $('gd-settings-error').textContent = error.message; $('gd-settings-error').hidden = false; }
    finally { saving = false; render(); }
  });
  $('gd-settings-close').addEventListener('click', () => $('gd-settings').close());
  $('gd-settings-cancel').addEventListener('click', () => $('gd-settings').close());
  $('gd-records-close').addEventListener('click', () => $('gd-records').close());
  $('gd-refresh').addEventListener('click', () => refresh(true));
  $('gd-search').addEventListener('input', render); $('gd-filter').addEventListener('change', render);
  window.addEventListener('accounts-changed', () => refresh(true));
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
  refresh(false);
})();
