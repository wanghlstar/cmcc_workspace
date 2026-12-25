/* QWHD 活动好礼：本地记录展示 + 用户主动触发的查询/领取/短信登录。不做轮询。 */
(function () {
  'use strict';
  var state = { accounts: [], activities: [], accountId: '' };
  var el = function (id) { return document.getElementById(id); };

  function text(tag, value, className) {
    var node = document.createElement(tag);
    node.textContent = value === undefined || value === null ? '' : String(value);
    if (className) { node.className = className; }
    return node;
  }

  function feedback(message, kind) {
    var box = el('qg-feedback');
    box.textContent = message || '';
    box.dataset.kind = kind || 'info';
    box.hidden = !message;
  }

  function post(path, body) {
    return fetch(path, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body)
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (value) {
        if (!response.ok) { throw new Error(value.error || ('请求失败（HTTP ' + response.status + '）')); }
        return value;
      });
    });
  }

  function currentAccount() {
    return state.accounts.filter(function (row) { return row.id === state.accountId; })[0] || null;
  }

  function entryUrl(activity) {
    var url = 'https://wx.10086.cn/qwhdhub/' + activity.template + '/' + activity.id;
    return activity.a_c_code ? url + '?A_C_CODE=' + activity.a_c_code : url;
  }

  function statusTag(label, kind) {
    var tag = text('span', label, 'qg-tag');
    tag.dataset.state = kind;
    return tag;
  }

  function describeRecord(record) {
    var box = document.createElement('div');
    box.className = 'qg-record';
    if (!record || !record.status) {
      box.appendChild(text('p', '本地暂无该活动的领取记录。', 'qg-meta'));
      return box;
    }
    box.appendChild(text('p', '本地记录：' + record.status + (record.month ? '（' + record.month + '）' : '')
      + (record.message ? ' — ' + record.message : ''), 'qg-meta'));
    if (record.error) { box.appendChild(text('p', '错误：' + record.error, 'qg-meta')); }
    if (record.prizes && record.prizes.length) {
      var list = document.createElement('ul');
      record.prizes.forEach(function (prize) {
        list.appendChild(text('li', (prize.name || '未命名奖品')
          + (prize.use_status_text ? '（' + prize.use_status_text + '）' : '')));
      });
      box.appendChild(list);
    }
    if (record.history && record.history.length) {
      var rows = document.createElement('ul');
      record.history.forEach(function (prize) {
        rows.appendChild(text('li', '官方记录：' + (prize.name || '未命名奖品')
          + (prize.win_at ? ' @ ' + prize.win_at : '') + (prize.use_status ? '（' + prize.use_status + '）' : '')));
      });
      box.appendChild(rows);
    }
    if (typeof record.history_total === 'number') {
      box.appendChild(text('p', '官方中奖记录条数：' + record.history_total, 'qg-meta'));
    }
    return box;
  }

  function describeObservation(observation) {
    var box = document.createElement('div');
    box.className = 'qg-record';
    if (!observation || !observation.checked_at) {
      box.appendChild(text('p', '尚未查询官方状态（点击「查询」按需访问官方接口）。', 'qg-meta'));
      return box;
    }
    var parts = ['入口：' + (observation.entry_state || '未知')];
    var prelogin = observation.prelogin;
    if (prelogin) {
      parts.push('活动状态：' + prelogin.state + (prelogin.name ? '（' + prelogin.name + '）' : ''));
      if (prelogin.message) { parts.push(prelogin.message); }
      if (prelogin.start_at || prelogin.end_at) {
        parts.push('官方时间：' + (prelogin.start_at || '?') + ' ~ ' + (prelogin.end_at || '?'));
      }
    }
    if (observation.user) {
      parts.push('会话：渠道 ' + (observation.user.channel || '?')
        + '，省份 ' + (observation.user.province_code || '?')
        + (observation.user.is_black ? '，官方黑名单' : ''));
    }
    if (observation.history) { parts.push('中奖记录条数：' + observation.history.total); }
    box.appendChild(text('p', parts.join('；'), 'qg-meta'));
    if (prelogin && prelogin.rules && prelogin.rules.length) {
      var rules = document.createElement('ul');
      prelogin.rules.forEach(function (rule) { rules.appendChild(text('li', rule)); });
      box.appendChild(rules);
    }
    box.appendChild(text('p', '查询时间：' + new Date(observation.checked_at * 1000).toLocaleString('zh-CN'),
      'qg-meta'));
    return box;
  }

  function action(label, className, handler, disabled) {
    var button = text('button', label, className);
    button.type = 'button';
    button.disabled = !!disabled;
    button.addEventListener('click', handler);
    return button;
  }

  function run(activityId, kind) {
    if (!state.accountId) { feedback('请先选择共享账号。', 'error'); return; }
    var body = { id: state.accountId, activity: activityId, kind: kind };
    if (kind === 'claim') {
      if (!window.confirm('确认提交领取？该操作会消耗该账号在本活动的参与机会，且不会自动重放。')) { return; }
      body.confirmed = true;
    }
    feedback('正在处理，请稍候…', 'info');
    post('/api/qwhd-gifts/run', body).then(function (value) {
      feedback(value.message || '已完成。', 'info');
      return load();
    }).catch(function (error) { feedback(error.message, 'error'); });
  }

  function smsSend(activityId) {
    if (!state.accountId) { feedback('请先选择共享账号。', 'error'); return; }
    if (!window.confirm('确认向该账号手机号发送官方短信验证码？')) { return; }
    feedback('正在请求验证码…', 'info');
    post('/api/qwhd-gifts/sms/send', { id: state.accountId, activity: activityId, confirmed: true })
      .then(function (value) { feedback(value.message || '验证码已发送。', 'info'); return load(); })
      .catch(function (error) { feedback(error.message, 'error'); });
  }

  function smsVerify(activityId, input) {
    if (!state.accountId) { feedback('请先选择共享账号。', 'error'); return; }
    var code = (input.value || '').trim();
    if (!code) { feedback('请输入短信验证码。', 'error'); return; }
    feedback('正在校验验证码…', 'info');
    post('/api/qwhd-gifts/sms/verify', { id: state.accountId, activity: activityId, code: code })
      .then(function (value) { feedback(value.message || '验证完成。', 'info'); return load(); })
      .catch(function (error) { feedback(error.message, 'error'); });
  }

  function renderCard(activity, account) {
    var card = document.createElement('article');
    card.className = 'qg-card';
    card.appendChild(text('h2', activity.title));
    var tags = document.createElement('div');
    tags.className = 'qg-tags';
    tags.appendChild(statusTag(activity.claimable ? '领取已实现' : '领取接口待确认',
      activity.claimable ? 'ready' : 'pending'));
    if (activity.active === true) { tags.appendChild(statusTag('活动进行中', 'ready')); }
    if (activity.ended === true) { tags.appendChild(statusTag('活动已结束', 'blocked')); }
    var record = account && account.records ? account.records[activity.id] : null;
    var pending = account && account.pending ? account.pending[activity.id] : null;
    if (record && record.status) { tags.appendChild(statusTag('本地：' + record.status, 'ready')); }
    if (pending) { tags.appendChild(statusTag('有未核实的提交', 'pending')); }
    card.appendChild(tags);
    card.appendChild(text('p', '奖品：' + activity.prize_hint, 'qg-meta'));
    if (activity.start_at || activity.end_at) {
      card.appendChild(text('p', '活动期：' + (activity.start_at || '?') + ' ~ ' + (activity.end_at || '?'),
        'qg-meta'));
    }
    card.appendChild(text('p', activity.rule, 'qg-meta'));
    if (!activity.claimable) {
      card.appendChild(text('p', '领取接口待确认，暂不能提交：本页只提供只读查询，未做任何提交。', 'qg-unconfirmed'));
    }
    var buttons = document.createElement('div');
    buttons.className = 'qg-buttons';
    buttons.appendChild(action('查询（只读）', 'secondary', function () { run(activity.id, 'check'); },
      !account || account.running));
    buttons.appendChild(action('领取', 'primary', function () { run(activity.id, 'claim'); },
      !activity.claimable || !account || account.running || !!pending));
    card.appendChild(buttons);
    if (activity.kind === 'leadin') {
      var sms = document.createElement('div');
      sms.className = 'qg-sms';
      var input = document.createElement('input');
      input.type = 'text';
      input.inputMode = 'numeric';
      input.placeholder = '短信验证码';
      input.autocomplete = 'one-time-code';
      var smsState = account && account.sms ? account.sms[activity.id] : null;
      sms.appendChild(action('获取验证码', 'secondary', function () { smsSend(activity.id); },
        !account || account.running));
      sms.appendChild(input);
      sms.appendChild(action('验证并登录', 'secondary', function () { smsVerify(activity.id, input); },
        !smsState || smsState.verified));
      sms.appendChild(text('small', smsState
        ? (smsState.verified ? '短信会话已登录，可用于提交领取。' : '验证码已发送，等待输入。')
        : '短信登录为备用链路：仅在您点击「获取验证码」后发送，程序不会自动发短信。'));
      card.appendChild(sms);
    }
    card.appendChild(describeObservation(account && account.observations ? account.observations[activity.id] : null));
    card.appendChild(describeRecord(record));
    var link = text('a', '官方活动入口（仅供参考）', 'qg-link');
    link.href = entryUrl(activity);
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    card.appendChild(link);
    return card;
  }

  function render() {
    var select = el('qg-account');
    var previous = state.accountId;
    select.textContent = '';
    state.accounts.forEach(function (row) {
      var option = text('option', (row.name || row.phone_masked || row.id)
        + (row.status === 'active' ? '' : '（未就绪）'));
      option.value = row.id;
      select.appendChild(option);
    });
    if (previous && state.accounts.some(function (row) { return row.id === previous; })) {
      state.accountId = previous;
    } else if (state.accounts.length) {
      state.accountId = state.accounts[0].id;
    } else {
      state.accountId = '';
    }
    select.value = state.accountId;
    var box = el('qg-activities');
    box.textContent = '';
    var account = currentAccount();
    state.activities.forEach(function (activity) { box.appendChild(renderCard(activity, account)); });
    var warning = el('qg-warning');
    warning.textContent = state.warning || '';
    warning.hidden = !state.warning;
    el('qg-sync').textContent = '北京时间 ' + new Date(state.serverTime || Date.now()).toLocaleString('zh-CN');
  }

  function load() {
    return fetch('/api/qwhd-gifts/status', { credentials: 'same-origin' })
      .then(function (response) { return response.json(); })
      .then(function (value) {
        state.accounts = value.accounts || [];
        state.activities = value.activities || [];
        state.warning = value.warning || '';
        state.serverTime = value.server_time ? Date.parse(value.server_time) : Date.now();
        render();
      })
      .catch(function (error) { feedback('读取本地记录失败：' + error.message, 'error'); });
  }

  document.addEventListener('DOMContentLoaded', function () {
    el('qg-account').addEventListener('change', function (event) {
      state.accountId = event.target.value;
      render();
    });
    el('qg-refresh').addEventListener('click', function () { load(); });
    load();
  });
}());
