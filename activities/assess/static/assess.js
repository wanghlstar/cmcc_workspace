(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const clock = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false});
  const busy = new Set();
  let model = {accounts:[], settings:{enabled:true, start_time:'09:20'}, server_time:''};
  let loading = false;

  const node = (tag, className = '', text) => {
    const element = document.createElement(tag);
    element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };
  const feedback = (message, success = false) => {
    $('assess-feedback').textContent = message;
    $('assess-feedback').hidden = !message;
    $('assess-feedback').classList.toggle('success', success);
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
    return ['今日待评价', ''];
  }

  function render() {
    const body = $('assess-accounts');
    $('assess-total').textContent = model.accounts.length;
    $('assess-auto-summary').textContent = model.settings.enabled
      ? `每日 ${model.settings.start_time}（北京时间）自动评价并兑换，所有有效账号自动参与。`
      : '自动评价已关闭，可在「自动设置」里重新开启，手动按钮始终可用。';
    if (model.server_time) $('assess-sync').textContent = '本地时间 ' + clock.format(Date.parse(model.server_time));
    if (!model.accounts.length) {
      const row = node('tr');
      const cell = node('td', 'assess-empty', '共享账号池里还没有账号。');
      cell.colSpan = 5;
      row.append(cell);
      body.replaceChildren(row);
      return;
    }
    body.replaceChildren(...model.accounts.map(account => {
      const row = node('tr');
      const identity = node('td');
      identity.append(node('div', 'assess-account', account.name || account.phone_masked));
      if (account.name) identity.append(node('div', 'muted', account.phone_masked));
      const [label, kind] = stateLabel(account);
      const state = node('td'); state.append(node('span', 'assess-state ' + kind, label));
      const balance = node('td', '', account.balance === null || account.balance === undefined ? '—' : String(account.balance));
      const message = node('td', '', account.message || (account.prize ? '已兑 ' + account.prize : '—'));
      const actions = node('td');
      const button = node('button', 'portal-secondary', busy.has(account.id) ? '执行中…' : '立即评价');
      button.type = 'button';
      button.disabled = busy.has(account.id) || account.status !== 'active';
      button.addEventListener('click', () => evaluate(account));
      actions.append(button);
      row.append(identity, state, balance, message, actions);
      return row;
    }));
  }

  async function refresh() {
    if (loading) return;
    loading = true;
    try {
      model = await api('/api/assess/status');
      $('assess-warning').textContent = model.warning || '';
      $('assess-warning').hidden = !model.warning;
      render();
    } catch (error) {
      feedback(error.message);
    } finally {
      loading = false;
    }
  }

  async function evaluate(account) {
    busy.add(account.id); render(); feedback('正在评价并处理兑换…');
    try {
      const result = await api('/api/assess/run', {id: account.id});
      feedback(result.message || '已完成', true);
      await refresh();
    } catch (error) {
      feedback(error.message);
    } finally {
      busy.delete(account.id); render();
    }
  }

  function openSettings() {
    $('assess-enabled').checked = model.settings.enabled !== false;
    $('assess-start-time').value = model.settings.start_time || '09:20';
    $('assess-settings-error').hidden = true;
    $('assess-settings').showModal();
  }

  $('assess-refresh').addEventListener('click', () => refresh());
  $('assess-configure').addEventListener('click', openSettings);
  $('assess-settings-close').addEventListener('click', () => $('assess-settings').close());
  $('assess-settings-cancel').addEventListener('click', () => $('assess-settings').close());
  $('assess-settings-form').addEventListener('submit', async event => {
    event.preventDefault();
    const payload = {enabled: $('assess-enabled').checked, start_time: $('assess-start-time').value};
    try {
      await api('/api/assess/settings', payload);
      $('assess-settings').close();
      feedback('设置已保存', true);
      await refresh();
    } catch (error) {
      $('assess-settings-error').textContent = error.message;
      $('assess-settings-error').hidden = false;
    }
  });

  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
