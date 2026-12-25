(() => {
  const byId = id => document.getElementById(id);
  let state = null;
  let busy = false;
  const rulesText = '活动对象：中国移动在网用户（不含港澳台），号码状态需正常。活动期间每个号码每月可参与一次，非 100% 中奖，库存有限。奖品为 7 张 0.39 元话费兑换券券包，领取后第 0–6 天分批生效，每张有效期 2 天；只能在中国移动客户端兑换，仅限领取号码本人使用。领取后请在中国移动 App 的“我的卡券”中核对。';

  async function api(path, payload) {
    const response = await fetch(path, payload === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload),
    });
    const contentType = response.headers.get('Content-Type') || '';
    if (!contentType.includes('application/json')) throw new Error(`本地服务返回异常页面（HTTP ${response.status}），请刷新后重试。`);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || result.message || '操作未完成，请稍后重试。');
    return result;
  }

  function setMessage(id, message, warning = false) {
    const node = byId(id);
    if (!node) return;
    if (!message) { node.hidden = true; node.textContent = ''; return; }
    node.hidden = false;
    node.textContent = message;
    node.classList.toggle('hw-warning', warning);
  }

  function showFeedback(message) { setMessage('hw-feedback', message); }
  function showWarning(message) { setMessage('hw-warning', message, true); }

  function claimLabel(account) {
    if (account.running) return '处理中';
    if (account.pending) return '待核实';
    const claim = account.claim;
    if (!claim) return '未领取';
    if (claim.status === 'claimed') return '本月已领取';
    if (claim.status === 'no_chance') return '本月无可领次数';
    if (claim.status === 'unknown') return '结果待核实';
    if (claim.status === 'empty') return '未返回券包';
    if (claim.status === 'failed') return '领取失败';
    if (claim.status === 'empty') return '未返回券包';
    return claim.status || '未知';
  }

  function receiptText(account) {
    const claim = account.claim;
    if (claim) {
      if (claim.order_numbers && claim.order_numbers.length) return `订单 ${claim.order_numbers[0]}`;
      if (claim.win_at && claim.win_at.length) return `领取时间 ${claim.win_at[0]}`;
      if (claim.error) return claim.error;
      if (claim.status === 'no_chance') return '官方剩余次数为 0';
    }
    const observation = account.observation;
    if (observation) return `官方剩余 ${observation.remaining ?? '—'} 次`;
    return '—';
  }

  function button(label, className, action) {
    const element = document.createElement('button');
    element.type = 'button';
    element.className = className || 'secondary';
    element.textContent = label;
    element.addEventListener('click', action);
    return element;
  }

  function render() {
    if (!state) return;
    const accounts = state.accounts || [];
    const catpool = accounts.filter(account => account.catpool && account.status === 'active');
    const catpoolDone = account => account.claim && ['claimed', 'no_chance'].includes(account.claim.status);
    const catpoolTodo = catpool.filter(account => !catpoolDone(account) && !account.pending && !account.running
      && !(account.claim && ['unknown', 'empty'].includes(account.claim.status)));
    byId('hw-total').textContent = accounts.length ? `（${accounts.length}）` : '';
    const claimed = accounts.filter(account => account.claim && account.claim.status === 'claimed').length;
    const catClaimed = catpool.filter(account => account.claim && account.claim.status === 'claimed').length;
    byId('hw-summary').textContent = `共 ${accounts.length} 个共享账号，本月已领取 ${claimed} 个；猫池 ${catpool.length} 个，已领取 ${catClaimed} 个。`;
    const campaign = state.campaign || {};
    const inactive = campaign.ended || !campaign.active;
    byId('hw-period').textContent = campaign.start_at && campaign.end_at
      ? `活动时间：${campaign.start_at.replace('T', ' ')} 至 ${campaign.end_at.replace('T', ' ')}`
      : '正在读取活动时间…';
    if (campaign.ended) showWarning('活动已结束，无法继续领取。');
    else if (!campaign.active) showWarning('活动尚未开始，暂时无法领取。');
    else if (state.warning) showWarning(state.warning);
    else setMessage('hw-warning', '');
    const catButton = byId('hw-claim-catpool');
    catButton.disabled = busy || inactive || !catpoolTodo.length;
    catButton.textContent = !catpool.length ? '猫池无账号'
      : campaign.ended ? '活动已结束'
      : !campaign.active ? '活动尚未开始'
      : catpoolTodo.length ? `领取猫池账号（${catpoolTodo.length}）` : '猫池账号本月已领取';

    const tbody = byId('hw-accounts');
    tbody.replaceChildren();
    if (!accounts.length) {
      const row = document.createElement('tr');
      const cell = document.createElement('td');
      cell.colSpan = 5; cell.className = 'hw-empty'; cell.textContent = '暂无共享账号。';
      row.appendChild(cell); tbody.appendChild(row); return;
    }
    for (const account of accounts) {
      const row = document.createElement('tr');
      const accountCell = document.createElement('td');
      const name = document.createElement('div'); name.className = 'hw-account-name'; name.textContent = account.name || '未命名账号';
      const phone = document.createElement('div'); phone.className = 'hw-account-phone'; phone.textContent = account.phone_masked || '';
      accountCell.append(name, phone);
      if (account.catpool) { const tag = document.createElement('span'); tag.className = 'hw-tag'; tag.textContent = '猫池'; accountCell.appendChild(tag); }
      row.appendChild(accountCell);
      const stateCell = document.createElement('td'); stateCell.textContent = account.status === 'active' ? '正常' : (account.status || '—'); row.appendChild(stateCell);
      const claimCell = document.createElement('td'); claimCell.textContent = claimLabel(account);
      claimCell.className = account.claim && account.claim.status === 'claimed' ? 'hw-claimed' : (account.pending || (account.claim && account.claim.status === 'unknown') ? 'hw-pending' : '');
      row.appendChild(claimCell);
      const receiptCell = document.createElement('td'); receiptCell.className = 'hw-receipt'; receiptCell.textContent = receiptText(account); row.appendChild(receiptCell);
      const actionCell = document.createElement('td'); const actions = document.createElement('div'); actions.className = 'hw-row-actions';
      actions.appendChild(button('查询', 'secondary', () => runOne(account, 'check')));
      const claimedNow = account.claim && account.claim.status === 'claimed';
      const noChance = account.claim && account.claim.status === 'no_chance';
      const blocked = account.pending || account.running || (account.claim && ['unknown', 'empty'].includes(account.claim.status));
      if (account.status === 'active' && !inactive && !claimedNow && !noChance && !blocked) {
        actions.appendChild(button('领取', 'primary', () => runOne(account, 'claim')));
      }
      actionCell.appendChild(actions); row.appendChild(actionCell);
      tbody.appendChild(row);
    }
    byId('hw-sync').textContent = `服务器时间：${state.server_time || '—'}`;
  }

  async function load() {
    try {
      state = await api('/api/hotline-week/status');
      render();
    } catch (error) {
      state = null;
      showWarning(error.message || '读取活动状态失败。');
      byId('hw-total').textContent = '';
      byId('hw-summary').textContent = '读取失败，请点击刷新重试。';
      byId('hw-claim-catpool').disabled = true;
      byId('hw-accounts').innerHTML = '<tr><td class="hw-empty" colspan="5">读取失败，请点击刷新重试。</td></tr>';
    }
  }

  async function runOne(account, kind) {
    if (busy) return;
    if (kind === 'claim' && !window.confirm(`确认领取 ${account.name || account.phone_masked} 的「热线七日礼」券包？\n每个号码每月只能领取一次。`)) return;
    busy = true;
    showFeedback(kind === 'claim' ? '正在领取，请稍候…' : '正在查询官方剩余次数…');
    try {
      const result = await api('/api/hotline-week/run', {id: account.id, kind, confirmed: kind === 'claim'});
      showFeedback(result.message || (kind === 'claim' ? '领取完成。' : '查询完成。'));
      await load();
    } catch (error) {
      showWarning(error.message || '操作失败。');
      showFeedback('');
      await load();
    } finally {
      busy = false;
      render();
    }
  }

  async function claimCatpool() {
    if (busy) return;
    if (!window.confirm('确认领取所有猫池账号的本月「热线七日礼」券包？\n每个号码每月只能领取一次。')) return;
    busy = true;
    showFeedback('正在处理猫池账号，请稍候…');
    try {
      const result = await api('/api/hotline-week/claim-catpool', {confirmed: true});
      const accounts = result.accounts || [];
      const claimed = accounts.filter(item => ['claimed', 'already_claimed'].includes(item.status)).length;
      const pending = accounts.filter(item => !['claimed', 'already_claimed'].includes(item.status));
      const detail = pending.slice(0, 3).map(item =>
        `${item.phone_masked || item.name || '账号'}：${item.status}${item.error ? '（' + item.error + '）' : ''}`).join('；');
      showFeedback(`猫池账号处理完成：共 ${accounts.length} 个，已领取/已领取过 ${claimed} 个。`
        + (pending.length ? ` 未完成：${detail}${pending.length > 3 ? ' 等' : ''}` : ''));
      await load();
    } catch (error) {
      showWarning(error.message || '批量领取失败。');
      showFeedback('');
      await load();
    } finally {
      busy = false;
      render();
    }
  }

  document.addEventListener('DOMContentLoaded', () => {
    byId('hw-rules-text').textContent = rulesText;
    byId('hw-rules').hidden = false;
    byId('hw-refresh').addEventListener('click', () => { if (!busy) load(); });
    byId('hw-claim-catpool').addEventListener('click', claimCatpool);
    load();
  });
})();
