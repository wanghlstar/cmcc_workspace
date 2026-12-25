/* 和包活动页：只读展示官方状态；提交类操作必须用户点击确认。 */
(function () {
  'use strict';

  var ACTIONS = [
    { key: 'query', label: '查询官方状态', write: false },
    { key: 'sign', label: '今日签到', write: true },
    { key: 'exchange', label: '兑换话费券', write: true },
    { key: 'lead-claim', label: '领取狂欢季话费券', write: true },
    { key: 'new-year-join', label: '领取焕新好礼', write: true }
  ];

  function request(url, options) {
    return fetch(url, options).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok) {
          throw new Error(data.error || ('请求失败（' + response.status + '）'));
        }
        return data;
      });
    });
  }

  function text(value) {
    return document.createTextNode(value == null ? '' : String(value));
  }

  function el(tag, className, value) {
    var node = document.createElement(tag);
    if (className) { node.className = className; }
    if (value != null) { node.appendChild(text(value)); }
    return node;
  }

  function showResult(message) {
    var node = document.getElementById('result');
    node.hidden = !message;
    node.textContent = message || '';
  }

  // 只有回查官方记录确认后才算完成；其余状态一律如实显示，未知状态有安全兜底。
  var STATUS_TEXT = {
    ok: '官方记录已确认完成',
    already_done: '官方记录显示已完成，未重复提交',
    submitted_unverified: '已提交，结果待核实（尚未确认领取，请先查询官方状态）',
    uncertain: '结果不确定，已保留待核实（不会自动重放）',
    submission_pending: '该操作结果待核实，已停止自动重放',
    state_unknown: '官方状态无法判定，未提交',
    authorization_required: '和包授权尚未接通，未提交'
  };

  function resultText(data) {
    if (!data) { return '未获得结果，请先查询官方状态。'; }
    var status = String(data.status || '');
    if (status === 'ok' && data.action === 'query') {
      return '已读取官方状态（未提交任何操作）。';
    }
    if (status === 'ok' && data.verified !== true) {
      return '结果待核实（尚未确认完成），请先查询官方状态。';
    }
    var base = STATUS_TEXT[status];
    if (!base) {
      return '状态未知（' + (status || '无状态') + '），请先查询官方状态后再判断。';
    }
    return base + (data.message ? '：' + data.message : '') + (data.submitted ? '（已提交）' : '（未提交）');
  }

  function stateLine(activity, record) {
    if (!record) { return '未查询'; }
    if (activity === 'sign-exchange') {
      return '登录：' + (record.login === true ? '有效' : '未确认') +
        '｜今日签到：' + (record.day_signed ? '已签' : '未签') +
        '｜本月兑换：' + (record.monthly_awarded ? '已领取' : '未领取');
    }
    if (record.known === false) { return '官方状态无法判定'; }
    return record.received ? '已领取' : '未领取';
  }

  function renderAccount(row, activities) {
    var box = el('div', 'row');
    var head = el('div', 'head');
    head.appendChild(el('strong', null, row.name || row.phone_masked || row.id));
    head.appendChild(el('span', 'tag ' + (row.authorized ? 'on' : 'off'), row.authorized ? '和包已授权' : '和包授权尚未接通'));
    if (row.running) { head.appendChild(el('span', 'tag', '执行中')); }
    box.appendChild(head);

    activities.forEach(function (activity) {
      var line = el('div', 'hint', activity.title + '：' + stateLine(activity.key, row.records[activity.key]));
      box.appendChild(line);
    });
    if (row.pending && row.pending.length) {
      box.appendChild(el('div', 'hint', '待核实（不会自动重放）：' + row.pending.join('、')));
    }

    var actions = el('div', 'actions');
    ACTIONS.forEach(function (action) {
      var button = el('button', 'portal-secondary', action.label);
      button.type = 'button';
      if (action.write && !row.authorized) {
        button.disabled = true;
        button.title = '和包授权尚未接通，暂不能提交。';
      }
      button.addEventListener('click', function () {
        if (action.write && !window.confirm('确认执行「' + action.label + '」？会先核对官方当天状态。')) { return; }
        button.disabled = true;
        showResult('执行中…');
        request('/api/hebao/run', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ id: row.id, action: action.key, confirmed: action.write })
        }).then(function (data) {
          showResult(resultText(data));
          return load();
        }).catch(function (error) {
          showResult(error.message);
        }).then(function () { button.disabled = false; });
      });
      actions.appendChild(button);
    });
    box.appendChild(actions);
    return box;
  }

  function render(data) {
    var banner = document.getElementById('banner');
    banner.hidden = false;
    banner.className = 'hebao-banner' + (data.authorization_connected ? ' ready' : '');
    banner.textContent = data.authorization_connected
      ? '和包授权已接通：可以查询官方状态；提交类操作仍需逐次确认。'
      : '和包授权尚未接通，暂不能提交。未授权的账号不会发出任何和包请求。';
    document.getElementById('hebao-today').textContent = data.today || '';

    var list = document.getElementById('activities');
    list.textContent = '';
    data.activities.forEach(function (activity) {
      list.appendChild(el('li', null, activity.title + '（' + activity.jrn_no + ' / ' + activity.rule_id + '）：' + activity.summary));
    });

    var steps = document.getElementById('steps');
    steps.textContent = '';
    (data.manual_steps || []).forEach(function (step) { steps.appendChild(el('li', null, step)); });

    var accounts = document.getElementById('accounts');
    accounts.textContent = '';
    if (!data.accounts.length) { accounts.appendChild(el('div', 'hint', '暂无共享账号。')); }
    data.accounts.forEach(function (row) { accounts.appendChild(renderAccount(row, data.activities)); });

    var select = document.getElementById('auth-account');
    select.textContent = '';
    data.accounts.forEach(function (row) {
      var option = el('option', null, row.name || row.phone_masked || row.id);
      option.value = row.id;
      select.appendChild(option);
    });

    if (data.warnings && data.warnings.length) {
      showResult(data.warnings.join('\n'));
    }
  }

  function load() {
    return request('/api/hebao/status').then(render).catch(function (error) { showResult(error.message); });
  }

  document.getElementById('auth-form').addEventListener('submit', function (event) {
    event.preventDefault();
    var cookie = document.getElementById('auth-cookie').value;
    var ssoToken = document.getElementById('auth-sso').value;
    var id = document.getElementById('auth-account').value;
    if (!id) { showResult('请先选择账号。'); return; }
    request('/api/hebao/authorization', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: id, cookie: cookie, sso_token: ssoToken })
    }).then(function (data) {
      document.getElementById('auth-cookie').value = '';
      document.getElementById('auth-sso').value = '';
      showResult(data.message || '已保存');
      return load();
    }).catch(function (error) { showResult(error.message); });
  });

  document.getElementById('hebao-refresh').addEventListener('click', function () { load(); });

  load();
})();
