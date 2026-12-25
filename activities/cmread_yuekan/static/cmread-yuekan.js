/* 咪咕悦看随行页面逻辑：只读展示 + 需确认的单次提交。 */
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var state = null;
  var pendingConfirm = null;

  function text(value) { return value === null || value === undefined || value === '' ? '—' : String(value); }
  function esc(value) {
    return text(value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }
  function show(node, message, kind) {
    if (!node) { return; }
    node.hidden = !message;
    node.textContent = message || '';
    node.className = (node.className.split(' ')[0] || '') + (kind ? ' ' + kind : '');
  }
  function post(url, payload) {
    return fetch(url, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload || {})
    }).then(function (response) {
      return response.json().catch(function () { return {}; }).then(function (body) {
        if (!response.ok) { throw new Error(body.error || ('请求失败（HTTP ' + response.status + '）')); }
        return body;
      });
    });
  }

  function latestObservation(pluginId) {
    var best = null;
    (state.accounts || []).forEach(function (account) {
      var entry = (account.plugins || {})[pluginId];
      var observation = entry && entry.observation;
      if (observation && (!best || String(observation.checked_at) > String(best.checked_at))) { best = observation; }
    });
    return best;
  }

  function renderPlugins() {
    var box = $('cy-plugins');
    var html = (state.plugins || []).map(function (plugin) {
      var observation = latestObservation(plugin.id);
      if (!observation) {
        return '<article class="cy-card"><h3>' + esc(plugin.title) + '</h3>' +
          '<p class="cy-meta">' + esc(plugin.period_label) + ' · 本周期 ' + esc(plugin.period) + '</p>' +
          '<p class="cy-empty">尚未查询官方数据。</p></article>';
      }
      var prizes = (observation.prizes || []).map(function (prize) {
        return '<tr><td>' + esc(prize.name) + '</td><td>' + esc(prize.type_label || prize.type) +
          '</td><td>' + esc(prize.left) + '</td><td>' + esc(prize.total) + '</td></tr>';
      }).join('');
      var notes = [];
      if (!observation.service_available) {
        notes.push('插件服务不可用（' + text(observation.service_status) + '）：' + text(observation.service_message));
      }
      if (observation.is_verify === '1') { notes.push('需人工短信验证：' + text(state.manual_verification_note)); }
      var texts = Object.keys(observation.texts || {}).map(function (key) {
        return '<li>' + esc(observation.texts[key]) + '</li>';
      }).join('');
      return '<article class="cy-card"><h3>' + esc(plugin.title) + '</h3>' +
        '<p class="cy-meta">' + esc(plugin.period_label) + ' · 本周期 ' + esc(plugin.period) +
        ' · 活动时间 ' + esc(observation.start_time) + ' ~ ' + esc(observation.end_time) + '</p>' +
        '<p class="cy-meta">剩余次数：每日 ' + esc(observation.daily_left) + ' · 抽奖 ' +
        esc(observation.draw_left) + ' · 已参与 ' + esc(observation.drawed_times) + '</p>' +
        (notes.length ? '<p class="cy-flag">' + notes.map(esc).join('<br>') + '</p>' : '') +
        (prizes ? '<table class="cy-prizes"><thead><tr><th>奖品</th><th>类型</th><th>剩余</th><th>总量</th></tr></thead><tbody>' +
          prizes + '</tbody></table>' : '<p class="cy-empty">官方未下发奖品列表。</p>') +
        (texts ? '<ul class="cy-texts">' + texts + '</ul>' : '') +
        '<p class="cy-checked">查询时间 ' + esc(observation.checked_at) + '</p></article>';
    }).join('');
    box.innerHTML = html || '<p class="cy-empty">暂无活动。</p>';
  }

  function counts(observation) {
    if (!observation) { return '未查询'; }
    if (!observation.service_available) { return '服务不可用'; }
    return '每日 ' + text(observation.daily_left) + ' / 抽奖 ' + text(observation.draw_left) +
      ' / 已参与 ' + text(observation.drawed_times);
  }

  function renderAccounts() {
    var rows = [];
    (state.accounts || []).forEach(function (account) {
      (state.plugins || []).forEach(function (plugin) {
        var entry = (account.plugins || {})[plugin.id] || {};
        var observation = entry.observation;
        var blocked = entry.running || entry.pending ||
          (observation && (observation.is_verify === '1' || !observation.service_available));
        rows.push('<tr>' +
          '<td>' + esc(account.name || account.id) + '<br><span class="cy-sub">' + esc(account.phone_masked) + '</span></td>' +
          '<td>' + esc(plugin.title) + '</td>' +
          '<td>' + esc(counts(observation)) + '</td>' +
          '<td>' + esc(entry.period) + '：' + (entry.done ? '已确认完成' : '未完成') + '</td>' +
          '<td>' + (entry.pending ? '有（' + esc(entry.pending.created_at) + '）' : '—') + '</td>' +
          '<td class="cy-ops">' +
          '<button type="button" class="secondary" data-kind="query" data-id="' + esc(account.id) + '">查询官方状态</button>' +
          '<button type="button" class="primary" data-kind="claim" data-id="' + esc(account.id) +
          '" data-plugin="' + esc(plugin.id) + '"' + (blocked ? ' disabled' : '') + '>领取</button>' +
          '</td></tr>');
      });
    });
    $('cy-accounts').innerHTML = rows.join('') ||
      '<tr><td class="cy-empty" colspan="6">共享账号池中没有账号。</td></tr>';
  }

  function renderPending() {
    var items = [];
    (state.accounts || []).forEach(function (account) {
      (state.plugins || []).forEach(function (plugin) {
        var entry = (account.plugins || {})[plugin.id] || {};
        if (!entry.pending) { return; }
        var outcome = entry.pending.outcome || {};
        items.push('<li><strong>' + esc(account.name || account.id) + '</strong> · ' + esc(plugin.title) +
          ' · 提交于 ' + esc(entry.pending.created_at) + ' · 周期 ' + esc(entry.pending.period) +
          ' · 官方回执 ' + esc(outcome.status) + ' ' + esc(outcome.raw_message) +
          ' · 提交前剩余 每日 ' + esc((entry.pending.before || {}).daily_left) +
          ' / 抽奖 ' + esc((entry.pending.before || {}).draw_left) + '</li>');
      });
    });
    $('cy-pending').innerHTML = items.join('') || '<li class="cy-empty">暂无待核实记录。</li>';
  }

  function render() {
    show($('cy-warning'), state.warning || '', 'warn');
    $('cy-rules').innerHTML = (state.rules || []).map(function (rule) { return '<li>' + esc(rule) + '</li>'; }).join('');
    show($('cy-manual'), state.manual_verification_note || '', 'warn');
    $('cy-sync').textContent = '北京时间 ' + text(state.server_time);
    $('cy-auto').checked = !!(state.settings && state.settings.enabled);
    if (state.settings && state.settings.time) { $('cy-time').value = state.settings.time; }
    renderPlugins();
    renderAccounts();
    renderPending();
  }

  function load() {
    return fetch('/api/cmread-yuekan/status').then(function (response) { return response.json(); })
      .then(function (body) { state = body; render(); })
      .catch(function (error) { show($('cy-warning'), '读取本地状态失败：' + error.message, 'warn'); });
  }

  function run(payload) {
    show($('cy-feedback'), '正在处理…', '');
    return post('/api/cmread-yuekan/run', payload).then(function (body) {
      show($('cy-feedback'), body.message || '已完成。', 'ok');
      return load();
    }).catch(function (error) {
      show($('cy-feedback'), error.message, 'warn');
      return load();
    });
  }

  document.addEventListener('click', function (event) {
    var button = event.target.closest('button[data-kind]');
    if (!button) { return; }
    var loginId = button.getAttribute('data-id');
    if (button.getAttribute('data-kind') === 'query') {
      run({ id: loginId, kind: 'query' });
      return;
    }
    var pluginId = button.getAttribute('data-plugin');
    var plugin = (state.plugins || []).filter(function (item) { return item.id === pluginId; })[0] || {};
    pendingConfirm = { id: loginId, kind: 'claim', plugin: pluginId };
    $('cy-confirm-text').textContent = '确认对账号「' + loginId + '」提交一次「' + (plugin.title || pluginId) +
      '」领取？提交会消耗官方次数，且不会自动重试。';
    $('cy-confirm').hidden = false;
  });

  $('cy-confirm-yes').addEventListener('click', function () {
    if (!pendingConfirm) { return; }
    var payload = { id: pendingConfirm.id, kind: 'claim', plugin: pendingConfirm.plugin, confirmed: true };
    pendingConfirm = null;
    $('cy-confirm').hidden = true;
    run(payload);
  });
  $('cy-confirm-no').addEventListener('click', function () {
    pendingConfirm = null;
    $('cy-confirm').hidden = true;
  });
  $('cy-refresh').addEventListener('click', function () { load(); });
  $('cy-save').addEventListener('click', function () {
    post('/api/cmread-yuekan/settings', { enabled: $('cy-auto').checked, time: $('cy-time').value })
      .then(function (body) {
        show($('cy-feedback'), '设置已保存：自动任务' + (body.enabled ? '已开启' : '已关闭') + '，时间 ' + body.time + '。', 'ok');
        return load();
      }).catch(function (error) { show($('cy-feedback'), error.message, 'warn'); });
  });

  load();
})();
