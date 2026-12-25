/* 咪咕视频「冰雪绽FUN」页面脚本：只调用本地接口，官方页面仅作参考入口。 */
(function () {
  'use strict';
  var STATUS_TEXT = {
    claimed: '官方记录：已领取',
    available: '官方记录：未领取',
    unknown: '未核实',
    manual: '需人工验证',
    rejected: '官方拒绝本次提交',
  };

  function el(id) { return document.getElementById(id); }
  function text(value) { return value === null || value === undefined ? '' : String(value); }

  function show(node, message) {
    node.textContent = message;
    node.hidden = !message;
  }

  function tag(connected) {
    var span = document.createElement('span');
    span.className = 'mv-tag ' + (connected ? 'mv-tag-on' : 'mv-tag-off');
    span.textContent = connected ? '已接通' : '未接通';
    return span;
  }

  function cell(row, value) {
    var td = document.createElement('td');
    td.textContent = text(value);
    row.appendChild(td);
    return td;
  }

  function renderCapabilities(campaign) {
    var body = el('mv-capabilities');
    body.textContent = '';
    (campaign.capabilities || []).forEach(function (item) {
      var row = document.createElement('tr');
      cell(row, item.title);
      var state = document.createElement('td');
      state.appendChild(tag(item.connected));
      row.appendChild(state);
      cell(row, item.note);
      body.appendChild(row);
    });
    var entry = el('mv-entry');
    if (campaign.entry) { entry.href = campaign.entry; }
  }

  function describe(record, pending, manual) {
    if (manual) { return STATUS_TEXT.manual + '：' + text(manual.reason); }
    if (pending) { return '待核实（不会自动重放）'; }
    if (!record) { return '尚未查询'; }
    if (record.status === 'rejected' && record.error) {
      return STATUS_TEXT.rejected + '：' + text(record.error);
    }
    return STATUS_TEXT[record.status] || '未核实';
  }

  function renderAccounts(data) {
    var body = el('mv-accounts');
    body.textContent = '';
    var accounts = data.accounts || [];
    el('mv-total').textContent = String(accounts.length);
    if (!accounts.length) {
      var empty = document.createElement('tr');
      var td = document.createElement('td');
      td.className = 'mv-empty';
      td.colSpan = 5;
      td.textContent = '共享账号池中还没有账号。';
      empty.appendChild(td);
      body.appendChild(empty);
      return;
    }
    accounts.forEach(function (account) {
      var row = document.createElement('tr');
      cell(row, (account.name || '') + ' ' + (account.phone_masked || ''));
      cell(row, account.status);
      cell(row, describe(account.records.traffic, account.pending && account.pending.kind === 'traffic', account.manual));
      cell(row, describe(account.records.lottery, account.pending && account.pending.kind === 'lottery', null));
      var actions = document.createElement('td');
      actions.className = 'mv-actions';
      ['check', 'claim-traffic', 'claim-lottery'].forEach(function (kind) {
        var button = document.createElement('button');
        button.type = 'button';
        button.className = kind === 'check' ? 'secondary' : 'primary';
        button.textContent = kind === 'check' ? '查询' : (kind === 'claim-traffic' ? '领取 50GB' : '抽奖');
        button.disabled = !!account.running || account.status !== 'active';
        button.addEventListener('click', function () { start(account, kind); });
        actions.appendChild(button);
      });
      row.appendChild(actions);
      body.appendChild(row);
    });
  }

  function request(url, options) {
    return fetch(url, options).then(function (response) {
      return response.json().then(function (value) {
        if (!response.ok) { throw new Error(value && value.error ? value.error : '请求失败'); }
        return value;
      });
    });
  }

  function confirmSubmit(account, kind) {
    var dialog = el('mv-confirm');
    el('mv-confirm-text').textContent = '将为 ' + (account.phone_masked || account.id) + ' 提交「'
      + (kind === 'claim-traffic' ? '0 元 50GB 定向流量' : '好礼上雪道抽奖') + '」。';
    if (typeof dialog.showModal !== 'function') { return Promise.resolve(window.confirm('确认提交领取？')); }
    return new Promise(function (resolve) {
      dialog.addEventListener('close', function handler() {
        dialog.removeEventListener('close', handler);
        resolve(dialog.returnValue === 'confirm');
      });
      dialog.showModal();
    });
  }

  function start(account, kind) {
    var feedback = el('mv-feedback');
    var confirmed = Promise.resolve(true);
    if (kind !== 'check') {
      confirmed = confirmSubmit(account, kind);
    }
    confirmed.then(function (ok) {
      if (!ok) { return null; }
      show(feedback, '正在处理…');
      return request('/api/migu-video/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ id: account.id, kind: kind, confirmed: true }),
      });
    }).then(function (result) {
      if (result) { show(feedback, result.message || '完成。'); }
      return load();
    }).catch(function (error) {
      show(feedback, error.message);
      return load();
    });
  }

  function load() {
    return request('/api/migu-video/status').then(function (data) {
      show(el('mv-warning'), data.warning || '');
      renderCapabilities(data.campaign || {});
      renderAccounts(data);
      el('mv-sync').textContent = '服务器时间 ' + text(data.server_time);
      el('mv-summary').textContent = '本地记录已刷新；查询与提交均按账号单独执行。';
    }).catch(function (error) {
      show(el('mv-warning'), error.message);
    });
  }

  document.addEventListener('DOMContentLoaded', function () {
    el('mv-refresh').addEventListener('click', load);
    load();
  });
})();
