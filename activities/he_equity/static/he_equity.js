(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let model = {accounts: [], settings: {enabled: true, times: []}};
  const stateText = s => ({pending:'待领取', success:'领取成功', claimed:'已领取', soldout:'已领完',
    not_started:'未开始', ended:'已结束', failed:'本次未完成', login_required:'Cookie 失效'}[s] || s || '待领取');
  const stateClass = s => s === 'success' || s === 'claimed' ? 'ok' : (s === 'failed' || s === 'login_required') ? 'err' : 'warn';
  const message = (text, error) => { const node = $('feedback'); node.textContent = text || ''; node.classList.toggle('err', !!error); };
  let csrfToken = '';
  async function ensureCsrf() {
    if (csrfToken) return csrfToken;
    const response = await fetch('/api/csrf', {credentials:'same-origin', cache:'no-store'});
    const data = await response.json().catch(() => ({}));
    csrfToken = typeof data.csrf_token === 'string' ? data.csrf_token.trim() : '';
    return csrfToken;
  }
  async function api(path, body) {
    const headers = {'Content-Type':'application/json'};
    if (body !== undefined) headers['X-CSRF-Token'] = await ensureCsrf();
    const response = await fetch(path, body === undefined ? {cache:'no-store'} : {method:'POST', headers, body:JSON.stringify(body)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (data.code === 'CSRF_REJECTED') csrfToken = '';
      throw new Error(data.error || '请求失败');
    }
    return data;
  }
  function render() {
    $('enabled').checked = model.settings.enabled !== false;
    $('times').value = (model.settings.times || []).join(', ');
    $('summary').textContent = `共 ${model.accounts.length} 个账号 · 北京时间 ${model.server_time ? new Date(model.server_time).toLocaleTimeString('zh-CN', {hour12:false}) : '—'}`;
    const body = $('rows'); body.innerHTML = '';
    if (!model.accounts.length) { body.innerHTML = '<tr><td colspan="5" class="note">还没有账号，请先粘贴 Cookie。</td></tr>'; return; }
    for (const account of model.accounts) {
      const tr = document.createElement('tr');
      const cell = text => { const td = document.createElement('td'); td.textContent = text; tr.append(td); return td; };
      cell(account.phone_masked);
      cell(account.level ? `${account.level} · ${account.amount || '?'} 元` : '—');
      const stateCell = cell('');
      const stateTag = document.createElement('span'); stateTag.className = `tag ${stateClass(account.state)}`;
      stateTag.textContent = stateText(account.state); stateCell.append(stateTag);
      cell(account.message || '—');
      const actions = document.createElement('td');
      const run = document.createElement('button'); run.textContent = account.running ? '执行中' : '领取';
      run.disabled = account.running; run.onclick = () => runOne(account.id, run);
      const del = document.createElement('button'); del.textContent = '移除'; del.className = 'danger'; del.style.marginLeft = '6px';
      del.onclick = () => remove(account);
      actions.append(run, del); tr.append(actions); body.append(tr);
    }
  }
  async function load() {
    try { model = await api('/api/he-equity/status'); $('warning').hidden = !model.warning; $('warning').textContent = model.warning || ''; render(); }
    catch (error) { message(error.message, true); }
  }
  async function runOne(phone, node) {
    node.disabled = true; node.textContent = '执行中…'; message('正在登录并领取，请稍候…');
    try { const result = await api('/api/he-equity/run', {phone}); message(result.message || '已完成', result.state === 'failed' || result.state === 'login_required'); }
    catch (error) { message(error.message, true); }
    await load();
  }
  async function remove(account) {
    if (!confirm(`移除 ${account.phone_masked}？保存的 Cookie 会一并删除。`)) return;
    try { const result = await api('/api/he-equity/accounts/delete', {phone: account.id}); message(result.message); await load(); }
    catch (error) { message(error.message, true); }
  }
  $('import').onclick = async () => {
    message('正在保存…');
    try { const result = await api('/api/he-equity/accounts', {text: $('cookies').value}); $('cookies').value = ''; message(result.message + (result.warning ? ' ' + result.warning : '')); await load(); }
    catch (error) { message(error.message, true); }
  };
  $('run-all').onclick = async () => {
    try { const result = await api('/api/he-equity/run', {}); message(result.message); await load(); }
    catch (error) { message(error.message, true); }
  };
  $('refresh').onclick = () => void load();
  $('save-settings').onclick = async () => {
    const times = $('times').value.split(/[,，\s]+/).map(item => item.trim()).filter(Boolean);
    try { const result = await api('/api/he-equity/settings', {enabled: $('enabled').checked, times}); message(result.message); await load(); }
    catch (error) { message(error.message, true); }
  };
  void load(); setInterval(load, 15000);
})();
