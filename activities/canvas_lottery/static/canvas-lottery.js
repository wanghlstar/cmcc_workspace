/* 画布抽奖页面：查询 → 选择账号 → 用户确认 → 提交 → 结果核对。 */
(function () {
  'use strict';
  var state = { data: null, activity: null, pendingConfirm: null };

  function $(id) { return document.getElementById(id); }
  function text(value) { return value === null || value === undefined ? '' : String(value); }

  function show(node, message) {
    node.textContent = message;
    node.hidden = !message;
  }

  function activityByKey(key) {
    var rows = (state.data && state.data.activities) || [];
    for (var i = 0; i < rows.length; i += 1) { if (rows[i].key === key) { return rows[i]; } }
    return null;
  }

  function period(activity) {
    if (!activity) { return ''; }
    var start = text(activity.start_at).slice(0, 10);
    var end = text(activity.end_at).slice(0, 10);
    var label = activity.ended ? '已结束' : (activity.active ? '进行中' : '未开始');
    return label + '：' + start + ' 至 ' + end;
  }

  function renderActivities() {
    var select = $('cl-activity');
    var rows = (state.data && state.data.activities) || [];
    var previous = state.activity;
    select.textContent = '';
    rows.forEach(function (activity) {
      var option = document.createElement('option');
      option.value = activity.key;
      option.textContent = activity.title + (activity.ended ? '（已结束）' : '');
      select.appendChild(option);
    });
    if (!activityByKey(previous) && rows.length) { state.activity = rows[0].key; }
    select.value = state.activity || '';
    var activity = activityByKey(state.activity);
    $('cl-period').textContent = period(activity) || '暂无活动';
    var note = $('cl-chance-note');
    note.textContent = activity ? text(activity.chance_note) : '';
    note.dataset.external = activity && activity.external_chances ? 'true' : 'false';
  }

  function cell(row, value, className) {
    var td = document.createElement('td');
    if (className) { td.className = className; }
    td.textContent = text(value);
    row.appendChild(td);
    return td;
  }

  function renderAccounts() {
    var body = $('cl-accounts');
    body.textContent = '';
    var accounts = (state.data && state.data.accounts) || [];
    if (!accounts.length) {
      var empty = document.createElement('tr');
      cell(empty, '暂无共享账号。', 'cl-empty').colSpan = 6;
      body.appendChild(empty);
      return;
    }
    var active = activityByKey(state.activity);
    accounts.forEach(function (account) {
      var info = (account.activities || {})[state.activity] || {};
      var observation = info.observation || null;
      var pending = info.pending || null;
      var needSms = !!(observation && observation.need_sms);
      var row = document.createElement('tr');
      cell(row, account.name || account.phone_masked || '账号');
      cell(row, account.status === 'active' ? '已登录' : '未就绪');
      cell(row, observation ? observation.remaining : '—');
      var prize = observation && observation.prizes && observation.prizes.length
        ? observation.prizes[0].name + (observation.prizes[0].date ? '（' + observation.prizes[0].date + '）' : '')
        : '—';
      cell(row, prize);
      var statusCell = cell(row, pending ? '有抽奖待核对' : (needSms ? '官方要求短信验证码，无法提交' : '无'),
           pending || needSms ? 'cl-pending' : '');
      if (observation && observation.official_note) {
        var note = document.createElement('div');
        note.className = 'cl-note';
        note.textContent = '官方提示：' + observation.official_note;
        statusCell.appendChild(note);
      }
      var actions = document.createElement('td');
      actions.className = 'cl-actions-cell';
      var query = document.createElement('button');
      query.type = 'button'; query.className = 'secondary'; query.textContent = '查询';
      query.disabled = account.status !== 'active' || info.running;
      query.addEventListener('click', function () { run(account.id, 'query', false); });
      var draw = document.createElement('button');
      draw.type = 'button'; draw.className = 'primary'; draw.textContent = '抽奖';
      draw.disabled = account.status !== 'active' || info.running || !active || !active.active
        || !!pending || needSms;
      draw.addEventListener('click', function () { askConfirm(account, observation); });
      actions.appendChild(query); actions.appendChild(draw);
      row.appendChild(actions);
      body.appendChild(row);
    });
  }

  function render() {
    renderActivities();
    renderAccounts();
    show($('cl-warning'), (state.data && state.data.warning) || '');
    $('cl-sync').textContent = '北京时间 ' + text((state.data && state.data.server_time) || '').slice(11, 19);
  }

  function load() {
    return fetch('/api/canvas-lottery/status', { headers: { Accept: 'application/json' } })
      .then(function (response) { return response.json(); })
      .then(function (data) { state.data = data; render(); });
  }

  function run(loginId, kind, confirmed) {
    show($('cl-feedback'), '正在处理…');
    return fetch('/api/canvas-lottery/run', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: loginId, activity: state.activity, kind: kind, confirmed: confirmed })
    }).then(function (response) {
      return response.json().then(function (data) { return { ok: response.ok, data: data }; });
    }).then(function (result) {
      if (!result.ok) { throw new Error(result.data.error || '操作失败'); }
      var outcome = result.data.outcome;
      show($('cl-feedback'), result.data.message + (outcome && outcome.name ? '：' + outcome.name : ''));
      return load();
    }).catch(function (error) { show($('cl-feedback'), error.message); });
  }

  function askConfirm(account, observation) {
    state.pendingConfirm = account.id;
    var name = account.name || account.phone_masked || '该账号';
    var remaining = observation ? observation.remaining : '未知';
    $('cl-confirm-text').textContent = '将为「' + name + '」在「' +
      text(activityByKey(state.activity) && activityByKey(state.activity).title) +
      '」提交一次抽奖，官方剩余次数 ' + remaining + '，提交后消耗一次且不可撤销。';
    $('cl-confirm').hidden = false;
  }

  function init() {
    $('cl-refresh').addEventListener('click', function () { load(); });
    $('cl-activity').addEventListener('change', function (event) {
      state.activity = event.target.value; render();
    });
    $('cl-confirm-no').addEventListener('click', function () {
      state.pendingConfirm = null; $('cl-confirm').hidden = true;
    });
    $('cl-confirm-yes').addEventListener('click', function () {
      var loginId = state.pendingConfirm;
      state.pendingConfirm = null; $('cl-confirm').hidden = true;
      if (loginId) { run(loginId, 'draw', true); }
    });
    load().catch(function (error) { show($('cl-feedback'), error.message); });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else { init(); }
}());
