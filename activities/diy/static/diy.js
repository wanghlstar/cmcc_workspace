(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const clock = new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai', hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false});
  const busy = new Set();
  let model = {accounts:[], activities:[], settings:{enabled:true, start_time:'09:40'}, server_time:''};
  let loading = false;

  const node = (tag, className = '', text) => {
    const element = document.createElement(tag);
    element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  };
  const feedback = (message, success = false) => {
    $('diy-feedback').textContent = message;
    $('diy-feedback').hidden = !message;
    $('diy-feedback').classList.toggle('success', success);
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

  function stateLabel(row) {
    if (row.running) return ['进行中', ''];
    if (row.state === 'done') return ['已完成', 'done'];
    if (row.state === 'login_required') return ['需要重新登录', 'failed'];
    if (row.state === 'failed') return ['本次未完成', 'failed'];
    return ['今日待执行', ''];
  }

  function render() {
    const body = $('diy-accounts');
    $('diy-total').textContent = model.accounts.length;
    $('diy-auto-summary').textContent = model.settings.enabled
      ? `每日 ${model.settings.start_time}（北京时间）自动执行全部活动，所有有效账号自动参与。`
      : '自动任务已关闭，可在「自动设置」里重新开启，手动按钮始终可用。';
    if (model.server_time) $('diy-sync').textContent = '本地时间 ' + clock.format(Date.parse(model.server_time));
    if (!model.accounts.length) {
      const row = node('tr');
      const cell = node('td', 'diy-empty', '还没有活动×账号可执行，先确认账号池和活动配置。');
      cell.colSpan = 5;
      row.append(cell);
      body.replaceChildren(row);
      return;
    }
    body.replaceChildren(...model.accounts.map(item => {
      const row = node('tr');
      const activity = node('td'); activity.append(node('div', 'diy-account', item.activity));
      const identity = node('td');
      identity.append(node('div', 'diy-account', item.name || item.phone_masked));
      if (item.name) identity.append(node('div', 'muted', item.phone_masked));
      const [label, kind] = stateLabel(item);
      const state = node('td'); state.append(node('span', 'diy-state ' + kind, label));
      const message = node('td', '', item.message || '—');
      const actions = node('td');
      const key = item.activity + ':' + item.id;
      const button = node('button', 'portal-secondary', busy.has(key) ? '执行中…' : '立即执行');
      button.type = 'button';
      button.disabled = busy.has(key) || item.status !== 'active';
      button.addEventListener('click', () => execute(item));
      actions.append(button);
      row.append(activity, identity, state, message, actions);
      return row;
    }));
  }

  async function refresh() {
    if (loading) return;
    loading = true;
    try {
      model = await api('/api/diy/status');
      $('diy-warning').textContent = model.warning || '';
      $('diy-warning').hidden = !model.warning;
      render();
    } catch (error) {
      feedback(error.message);
    } finally {
      loading = false;
    }
  }

  async function execute(item) {
    const key = item.activity + ':' + item.id;
    busy.add(key); render(); feedback('正在执行代币任务与抽奖…');
    try {
      const result = await api('/api/diy/run', {activity: item.activity, id: item.id});
      feedback(result.message || '已完成', true);
      await refresh();
    } catch (error) {
      feedback(error.message);
    } finally {
      busy.delete(key); render();
    }
  }

  function openSettings() {
    $('diy-enabled').checked = model.settings.enabled !== false;
    $('diy-start-time').value = model.settings.start_time || '09:40';
    $('diy-activities').value = JSON.stringify(model.activities || [], null, 2);
    $('diy-settings-error').hidden = true;
    $('diy-settings').showModal();
  }

  $('diy-refresh').addEventListener('click', () => refresh());
  $('diy-configure').addEventListener('click', openSettings);
  $('diy-settings-close').addEventListener('click', () => $('diy-settings').close());
  $('diy-settings-cancel').addEventListener('click', () => $('diy-settings').close());
  $('diy-settings-form').addEventListener('submit', async event => {
    event.preventDefault();
    let activities;
    try { activities = JSON.parse($('diy-activities').value); }
    catch (error) { $('diy-settings-error').textContent = '活动配置不是合法 JSON：' + error.message; $('diy-settings-error').hidden = false; return; }
    const payload = {enabled: $('diy-enabled').checked, start_time: $('diy-start-time').value, activities};
    try {
      await api('/api/diy/settings', payload);
      $('diy-settings').close();
      feedback('设置已保存', true);
      await refresh();
    } catch (error) {
      $('diy-settings-error').textContent = error.message;
      $('diy-settings-error').hidden = false;
    }
  });

  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
