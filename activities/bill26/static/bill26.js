/* 年度通信人设（act-bill26）本地页面逻辑：查询 → 选择 → 确认 → 提交 → 结果核对。 */
(function () {
  'use strict';
  var state = { accounts: [], selected: null, campaign: null, quiz: [], answer: '', busy: false };

  function $(id) { return document.getElementById(id); }
  function show(node, text) { node.textContent = text; node.hidden = false; }
  function hide(node) { node.hidden = true; }

  function post(path, body) {
    return fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {})
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (data) {
        if (!response.ok) { throw new Error(data.error || '操作失败'); }
        return data;
      });
    });
  }

  function feedback(text, isError) {
    var node = $('b26-feedback');
    show(node, text);
    node.style.background = isError ? '#fef2f2' : '#eff6ff';
    node.style.color = isError ? '#991b1b' : '#1e40af';
  }

  function text(value, fallback) {
    return value === undefined || value === null || value === '' ? (fallback || '—') : String(value);
  }

  /* 官方续答进度：prepare.quiz.answeredCount；entry.flow 实测没有 answeredCount。 */
  function answeredCount(observation) {
    var prepare = observation && observation.prepare ? observation.prepare : null;
    if (prepare && prepare.answered_count !== null && prepare.answered_count !== undefined) {
      return prepare.answered_count;
    }
    var entry = observation && observation.entry ? observation.entry : null;
    return entry ? entry.answered_count : null;
  }

  /* 题目只来自 prepare.data.quiz.questions；entry 不含题目。 */
  function questionsOf(observation) {
    var prepare = observation && observation.prepare ? observation.prepare : null;
    return prepare && prepare.questions ? prepare.questions : [];
  }

  function authorizationToggle() {
    var account = state.accounts.filter(function (item) { return item.id === state.selected; })[0] || {};
    var observation = account.observation || {};
    var authorized = observation.user && observation.user.authorized === true;
    var allowed = !authorized && account.status === 'active' && !account.running && !account.pending && !state.busy;
    var consent = $('b26-auth-consent');
    consent.disabled = !allowed;
    if (!allowed) { consent.checked = false; }
    $('b26-authorize').disabled = !allowed || !consent.checked;
  }

  function render() {
    var body = $('b26-accounts');
    body.innerHTML = '';
    $('b26-total').textContent = String(state.accounts.length);
    if (!state.accounts.length) {
      body.innerHTML = '<tr><td class="b26-empty" colspan="5">共享账号池中没有账号。</td></tr>';
      return;
    }
    state.accounts.forEach(function (account) {
      var row = document.createElement('tr');
      var observation = account.observation;
      var entry = observation && observation.entry ? observation.entry : null;
      var answered = answeredCount(observation);
      var cells = [
        (account.name || '未命名') + ' ' + (account.phone_masked || ''),
        account.status === 'active' ? '已登录' : '需恢复登录',
        observation ? ('已查询 ' + text(observation.day)) : '未查询',
        entry ? ('抽奖券 ' + text(entry.tickets, '官方未返回') + ' / 已答 ' + text(answered, '官方未返回') +
                 (observation.user && observation.user.authorized ? '' : ' / 未授权')) : '—'
      ];
      cells.forEach(function (value) {
        var cell = document.createElement('td');
        cell.textContent = value;
        row.appendChild(cell);
      });
      var actions = document.createElement('td');
      var query = document.createElement('button');
      query.type = 'button'; query.className = 'secondary';
      query.textContent = '查询官方状态';
      query.disabled = account.status !== 'active' || account.running;
      query.addEventListener('click', function () { refresh(account.id, false); });
      var recheck = document.createElement('button');
      recheck.type = 'button'; recheck.className = 'secondary';
      recheck.textContent = '仍要重新查询';
      recheck.disabled = account.status !== 'active' || account.running;
      recheck.addEventListener('click', function () { refresh(account.id, true); });
      var open = document.createElement('button');
      open.type = 'button'; open.className = 'primary';
      open.textContent = '操作';
      open.disabled = !observation;
      open.addEventListener('click', function () { select(account.id); });
      actions.appendChild(query); actions.appendChild(recheck); actions.appendChild(open);
      row.appendChild(actions);
      body.appendChild(row);
    });
  }

  function select(loginId) {
    state.selected = loginId;
    var account = state.accounts.filter(function (item) { return item.id === loginId; })[0];
    if (!account) { return; }
    $('b26-auth-consent').checked = false;
    $('b26-detail').hidden = false;
    $('b26-detail-title').textContent = (account.name || '账号') + ' ' + (account.phone_masked || '');
    var observation = account.observation || {};
    var entry = observation.entry || {};
    var user = observation.user || {};
    var matchState = observation.match_state || {};
    var authorized = user.authorized === true;
    $('b26-detail-note').textContent = observation.checked_at
      ? '官方状态已查询；下列内容均来自官方接口返回。' : '尚未查询官方状态。';
    if (observation.prepare_error) {
      $('b26-detail-note').textContent = '报告与题目（prepare）本次未装载成功：' +
        observation.prepare_error + '；未自动重放，请稍后重新查询。';
    }
    $('b26-auth').textContent = authorized
      ? '官方已记录授权同意（authorized=true）。'
      : '官方显示尚未授权同意（authorized=false）：本页不会自动授权；请先阅读官方活动规则，再由你明确确认提交。';
    authorizationToggle();

    state.quiz = questionsOf(observation);
    state.answer = '';
    state.qid = '';
    var quiz = $('b26-quiz');
    quiz.innerHTML = '';
    if (!state.quiz.length) {
      quiz.innerHTML = '<p class="b26-empty">' + (authorized
        ? '官方本次未返回题目：可能已答完、授权后题目尚未下发或响应字段有变化；请稍后点“查询官方状态”核对。'
        : '官方 prepare 未返回题目：需先完成“授权同意”后重新查询。') +
        '</p>';
    }
    state.quiz.forEach(function (item) {
      var title = document.createElement('div');
      title.textContent = (item.answered ? '【已作答】' : '') + text(item.question, '（题干未返回）');
      quiz.appendChild(title);
      (item.options || []).forEach(function (option) {
        var label = document.createElement('label');
        var input = document.createElement('input');
        input.type = 'radio'; input.name = 'b26-quiz-' + item.qid; input.value = option.value;
        input.disabled = item.answered;
        input.addEventListener('change', function () {
          state.answer = option.value;
          state.qid = item.qid;
          /* 未授权（authorized=false）时不提供答题提交，需另行明确确认授权。 */
          $('b26-answer').disabled = !authorized;
        });
        label.appendChild(input);
        label.appendChild(document.createTextNode(option.label));
        quiz.appendChild(label);
      });
    });
    $('b26-answer').disabled = true;

    var matches = $('b26-matches');
    matches.innerHTML = '';
    var pendingEvent = '';
    (observation.matches || []).forEach(function (item) {
      var line = document.createElement('div');
      line.textContent = item.group + ' · 暗号 ' + text(item.report_id) + ' · ' + text(item.phone_masked) +
        ' · ' + text(item.match_time) + (item.ticket_granted ? ' · 已发券' : '');
      matches.appendChild(line);
      if (item.group === 'pending' && item.event_id) { pendingEvent = item.event_id; }
    });
    if (!(observation.matches || []).length) { matches.textContent = '官方暂无组队记录。'; }
    $('b26-ack').disabled = !pendingEvent;
    $('b26-ack').dataset.eventId = pendingEvent;
    var quotaText = '本轮输入 ' + text(matchState.input_used, '0') + ' / ' + text(matchState.input_limit, '—') +
      ' · 本轮已组队 ' + text(matchState.round_matched, '0') + ' / ' + text(matchState.matched_limit, '—') +
      ' · 我的暗号：' + text(matchState.my_report_id, '官方未返回');
    var matchNote = $('b26-match-note');
    if (matchNote) { matchNote.textContent = quotaText; }
    $('b26-match').disabled = !authorized || !observation.checked_at;

    $('b26-tickets').textContent = entry.tickets === null || entry.tickets === undefined
      ? '官方未返回抽奖券数量，无法确认，未提交抽奖。'
      : ('官方抽奖券：' + entry.tickets + ' · 官方是否允许抽奖：' +
         (entry.can_draw === null || entry.can_draw === undefined ? '未返回' : (entry.can_draw ? '是' : '否')) +
         ' · 剩余奖品数：' + text(entry.stock, '未返回'));
    $('b26-draw').disabled = !authorized || !(entry.tickets > 0) || entry.can_draw === false;

    var prizes = $('b26-prizes');
    prizes.innerHTML = '';
    (observation.prizes || []).forEach(function (item) {
      var line = document.createElement('div');
      line.textContent = text(item.name) + ' · ' + text(item.status) + ' · ' + text(item.won_at);
      prizes.appendChild(line);
    });
    if (!(observation.prizes || []).length) { prizes.textContent = '官方暂无奖品记录。'; }

    var rewards = $('b26-rewards');
    rewards.innerHTML = '';
    (observation.rewards || []).forEach(function (item) {
      var line = document.createElement('div');
      line.textContent = text(item.name) + ' · 省份 ' + text(item.province) + ' · 尾号 ' + text(item.phone_tail);
      rewards.appendChild(line);
    });
    if (!(observation.rewards || []).length) { rewards.textContent = '官方暂无公示记录。'; }

    var pending = account.pending;
    $('b26-pending').textContent = pending
      ? ('操作 ' + text(pending.operation) + ' · 目标 ' + text(pending.target) +
         (pending.uncertain ? ' · 结果不确定' : '') + '；请先查询官方状态，不会自动重放。')
      : '无';
    $('b26-clear').disabled = !pending;
    authorizationToggle();
  }

  function load() {
    return fetch('/api/bill26/status').then(function (response) { return response.json(); })
      .then(function (data) {
        state.accounts = data.accounts || [];
        state.campaign = data.campaign || {};
        var settings = data.settings || {};
        $('b26-enabled').checked = settings.enabled !== false;
        $('b26-auto-draw').checked = settings.auto_draw !== false;
        $('b26-time').value = settings.time || '09:30';
        $('b26-period').textContent = '活动至 ' + text(state.campaign.end_at) +
          '（开始时间未核实）';
        $('b26-sync').textContent = '北京时间 ' + text(data.server_time);
        if (data.warning) { show($('b26-warning'), data.warning); } else { hide($('b26-warning')); }
        $('b26-summary').textContent = '后台默认自动查询、答题与抽奖；手动提交先核对官方状态。';
        render();
        if (state.selected) { select(state.selected); }
      });
  }

  function refresh(loginId, recheck) {
    feedback('正在查询官方状态…');
    post('/api/bill26/refresh', { id: loginId, recheck: recheck })
      .then(function (data) {
        feedback(data.message || '已查询。');
        state.selected = loginId;
        return load();
      })
      .catch(function (error) { feedback(error.message, true); });
  }

  function submit(path, body, confirmText) {
    if (!state.selected || state.busy) { return; }
    if (!window.confirm(confirmText)) { return; }
    state.busy = true;
    authorizationToggle();
    feedback('正在提交，请勿重复点击…');
    return post(path, Object.assign({ id: state.selected, confirmed: true }, body))
      .then(function (data) {
        feedback(data.message || '已提交。');
      })
      .catch(function (error) { feedback(error.message, true); })
      .then(function () { state.busy = false; return load(); })
      .catch(function (error) { feedback(error.message, true); });
  }

  $('b26-refresh').addEventListener('click', function () { load(); });
  $('b26-auth-consent').addEventListener('change', authorizationToggle);
  $('b26-authorize').addEventListener('click', function () {
    if (!$('b26-auth-consent').checked) { return; }
    submit('/api/bill26/authorize', {},
      '确认以该共享账号向中国移动官方提交授权同意？这会写入官方记录；请先核对官方活动规则，结果不确定时不会自动重试。');
  });
  $('b26-save-settings').addEventListener('click', function () {
    post('/api/bill26/settings', {
      enabled: $('b26-enabled').checked,
      auto_draw: $('b26-auto-draw').checked,
      time: $('b26-time').value
    }).then(function (data) { feedback(data.message || '设置已保存。'); return load(); })
      .catch(function (error) { feedback(error.message, true); });
  });
  $('b26-answer').addEventListener('click', function () {
    if (!state.qid || !state.answer) { feedback('请先选择答案。', true); return; }
    submit('/api/bill26/answer', { qid: state.qid, answer: state.answer },
      '确认提交该答案？提交后不可撤销。');
  });
  $('b26-match').addEventListener('click', function () {
    var reportId = $('b26-report').value.trim();
    if (!reportId) { feedback('请输入对方暗号。', true); return; }
    if (!/^[A-Za-z0-9]{8}$/.test(reportId)) {
      feedback('暗号格式不正确，请输入对方分享的 8 位字母数字暗号。', true); return;
    }
    /* matchState 是 select() 的局部变量，这里从当前账号的官方查询结果里取本人暗号。 */
    var account = state.accounts.filter(function (item) { return item.id === state.selected; })[0];
    var mine = account && account.observation && account.observation.match_state
      ? account.observation.match_state.my_report_id : '';
    if (mine && reportId.toLowerCase() === String(mine).toLowerCase()) {
      feedback('不能和自己匹配哦~', true); return;
    }
    submit('/api/bill26/match', { report_id: reportId }, '确认用该暗号组队？将提交到官方接口。');
  });
  $('b26-ack').addEventListener('click', function () {
    var eventId = $('b26-ack').dataset.eventId;
    if (!eventId) { return; }
    submit('/api/bill26/ack', { event_id: eventId }, '确认向官方确认该次发券？');
  });
  $('b26-draw').addEventListener('click', function () {
    submit('/api/bill26/draw', {}, '确认抽奖一次？将消耗一张抽奖券。');
  });
  $('b26-clear').addEventListener('click', function () {
    if (!window.confirm('请先在中国移动 App 核对官方记录。确认清除本地待核实标记？')) { return; }
    post('/api/bill26/clear-pending', { id: state.selected, confirmed: true })
      .then(function (data) { feedback(data.message || '已清除。'); return load(); })
      .catch(function (error) { feedback(error.message, true); });
  });

  load().catch(function (error) { feedback(error.message, true); });
})();
