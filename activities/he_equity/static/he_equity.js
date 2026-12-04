(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let model = {accounts: [], settings: {enabled: true, times: [], lead_seconds: 40}};
  const stateText = s => ({pending:'待领取', success:'领取成功', claimed:'已领取', soldout:'已领完',
    not_started:'未开始', ended:'已结束', failed:'本次未完成', login_required:'Cookie 失效',
    unbound:'未绑定'}[s] || s || '待领取');
  const stateClass = s => s === 'success' || s === 'claimed' ? 'ok'
    : (s === 'failed' || s === 'login_required') ? 'err' : 'warn';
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
    $('lead').value = model.settings.lead_seconds || 40;
    $('summary').textContent = `共 ${model.accounts.length} 个账号 · 已绑定 ${model.accounts.filter(a => a.bound).length} · 北京时间 ${model.server_time ? new Date(model.server_time).toLocaleTimeString('zh-CN', {hour12:false}) : '—'}`;
    const select = $('bind-target');
    const selected = select.value;
    select.innerHTML = '';
    for (const account of model.accounts) {
      const option = document.createElement('option');
      option.value = account.id;
      option.textContent = account.name ? `${account.name} · ${account.phone_masked}` : account.phone_masked;
      select.append(option);
    }
    if (selected && model.accounts.some(a => a.id === selected)) select.value = selected;
    const body = $('rows'); body.innerHTML = '';
    if (!model.accounts.length) { body.innerHTML = '<tr><td colspan="5" class="note">共享账号池里还没有账号，请先到账号管理登录。</td></tr>'; return; }
    for (const account of model.accounts) {
      const tr = document.createElement('tr');
      const cell = text => { const td = document.createElement('td'); td.textContent = text; tr.append(td); return td; };
      cell(account.name ? `${account.name} · ${account.phone_masked}` : account.phone_masked);
      cell(account.level ? `${account.level} · ${account.amount || '?'} 元` : '—');
      const stateCell = cell('');
      const stateTag = document.createElement('span'); stateTag.className = `tag ${stateClass(account.state)}`;
      stateTag.textContent = stateText(account.state); stateCell.append(stateTag);
      cell(account.message || '—');
      const actions = document.createElement('td');
      if (account.bound) {
        const run = document.createElement('button'); run.textContent = account.running ? '执行中' : '领取';
        run.disabled = account.running; run.onclick = () => runOne(account.id, run);
        const del = document.createElement('button'); del.textContent = '解绑'; del.className = 'danger';
        del.onclick = () => unbind(account);
        actions.append(run, del);
      } else {
        const bind = document.createElement('button'); bind.textContent = '绑定 Cookie';
        bind.onclick = () => { select.value = account.id; $('cookies').focus(); };
        actions.append(bind);
      }
      tr.append(actions); body.append(tr);
    }
  }
  async function load() {
    try { model = await api('/api/he-equity/status'); $('warning').hidden = !model.warning; $('warning').textContent = model.warning || ''; render(); }
    catch (error) { message(error.message, true); }
  }
  async function runOne(id, node) {
    node.disabled = true; node.textContent = '执行中…'; message('正在登录并领取，请稍候…');
    try { const result = await api('/api/he-equity/run', {id}); message(result.message || '已完成', result.state === 'failed' || result.state === 'login_required'); }
    catch (error) { message(error.message, true); }
    await load();
  }
  async function unbind(account) {
    if (!confirm(`解除 ${account.phone_masked} 的河北 Cookie 绑定？共享账号本身不会删除。`)) return;
    try { const result = await api('/api/he-equity/accounts/delete', {id: account.id}); message(result.message); await load(); }
    catch (error) { message(error.message, true); }
  }
  $('import').onclick = async () => {
    const id = $('bind-target').value;
    if (!id) { message('请先选择共享账号。', true); return; }
    message('正在保存…');
    try {
      const result = await api('/api/he-equity/accounts', {text: $('cookies').value, id});
      $('cookies').value = ''; message(result.message + (result.warning ? ' ' + result.warning : '')); await load();
    } catch (error) { message(error.message, true); }
  };
  $('run-all').onclick = async () => {
    try { const result = await api('/api/he-equity/run', {}); message(result.message); await load(); }
    catch (error) { message(error.message, true); }
  };
  $('refresh').onclick = () => void load();
  $('save-settings').onclick = async () => {
    const times = $('times').value.split(/[,，\s]+/).map(item => item.trim()).filter(Boolean);
    const lead_seconds = Number($('lead').value || 40);
    try { const result = await api('/api/he-equity/settings', {enabled: $('enabled').checked, times, lead_seconds}); message(result.message); await load(); }
    catch (error) { message(error.message, true); }
  };
  void load(); setInterval(load, 15000);
})();
