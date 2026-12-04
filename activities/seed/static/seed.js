(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const clock = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false});
  const busy = new Set();
  let model = {accounts:[], settings:{enabled:true, start_time:'09:30'}, server_time:''};
  let loading = false;

  const node = (tag, className = '', text) => {
    const element = document.createElement(tag);
    element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };
  const feedback = (message, success = false) => {
    $('seed-feedback').textContent = message;
    $('seed-feedback').hidden = !message;
    $('seed-feedback').classList.toggle('success', success);
  };
  async function api(path, payload) {
    const response = await fetch(path, payload === undefined ? {}
      : {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)});
    if (!(response.headers.get('Content-Type') || '').includes('application/json')) {
      throw new Error(`本地服务返回异常页面（HTTP ${response.status}），请刷新后重试。`);
    }
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '操作未完成，请稍后重试。');
    return result;
  }

  function stateLabel(account) {
    if (account.running) return ['进行中', ''];
    if (account.state === 'done') return ['已完成', 'done'];
    if (account.state === 'login_required') return ['需要重新登录', 'failed'];
    if (account.state === 'failed') return ['本次未完成', 'failed'];
    return ['今日待执行', ''];
  }

  function render() {
    const body = $('seed-accounts');
    $('seed-total').textContent = model.accounts.length;
    $('seed-auto-summary').textContent = model.settings.enabled
      ? `每日 ${model.settings.start_time}（北京时间）自动签到、做任务并领取阳光值，所有有效账号自动参与。`
      : '自动任务已关闭，可在「自动设置」里重新开启，手动按钮始终可用。';
    if (model.server_time) $('seed-sync').textContent = '本地时间 ' + clock.format(Date.parse(model.server_time));
    if (!model.accounts.length) {
      const row = node('tr');
      const cell = node('td', 'seed-empty', '共享账号池里还没有账号。');
      cell.colSpan = 5;
      row.append(cell);
      body.replaceChildren(row);
      return;
    }
    body.replaceChildren(...model.accounts.map(account => {
      const row = node('tr');
      const identity = node('td');
      identity.append(node('div', 'seed-account', account.name || account.phone_masked));
      if (account.name) identity.append(node('div', 'muted', account.phone_masked));
      const [label, kind] = stateLabel(account);
      const state = node('td'); state.append(node('span', 'seed-state ' + kind, label));
      const balance = node('td', '', account.growth === null || account.growth === undefined ? '—' : String(account.growth));
      const message = node('td', '', account.message || '—');
      const actions = node('td');
      const button = node('button', 'portal-secondary', busy.has(account.id) ? '执行中…' : '立即执行');
      button.type = 'button';
      button.disabled = busy.has(account.id) || account.status !== 'active';
      button.addEventListener('click', () => execute(account));
      actions.append(button);
      row.append(identity, state, balance, message, actions);
      return row;
    }));
  }

  async function refresh() {
    if (loading) return;
    loading = true;
    try {
      model = await api('/api/seed/status');
      $('seed-warning').textContent = model.warning || '';
      $('seed-warning').hidden = !model.warning;
      render();
    } catch (error) {
      feedback(error.message);
    } finally {
      loading = false;
    }
  }

  async function execute(account) {
    busy.add(account.id); render(); feedback('正在执行签到与任务…');
    try {
      const result = await api('/api/seed/run', {id: account.id});
      feedback(result.message || '已完成', true);
      await refresh();
    } catch (error) {
      feedback(error.message);
    } finally {
      busy.delete(account.id); render();
    }
  }

  function openSettings() {
    $('seed-enabled').checked = model.settings.enabled !== false;
    $('seed-start-time').value = model.settings.start_time || '09:20';
    $('seed-settings-error').hidden = true;
    $('seed-settings').showModal();
  }

  $('seed-refresh').addEventListener('click', () => refresh());
  $('seed-configure').addEventListener('click', openSettings);
  $('seed-settings-close').addEventListener('click', () => $('seed-settings').close());
  $('seed-settings-cancel').addEventListener('click', () => $('seed-settings').close());
  $('seed-settings-form').addEventListener('submit', async event => {
    event.preventDefault();
    const payload = {enabled: $('seed-enabled').checked, start_time: $('seed-start-time').value};
    try {
      await api('/api/seed/settings', payload);
      $('seed-settings').close();
      feedback('设置已保存', true);
      await refresh();
    } catch (error) {
      $('seed-settings-error').textContent = error.message;
      $('seed-settings-error').hidden = false;
    }
  });

  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
