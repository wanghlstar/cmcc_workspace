/* 移动云盘·趣玩AI 与 会员宠爱礼：本地页面内完成查询 → 选择 → 确认 → 提交 → 核对。
   会员宠爱礼按官方口径分三步：① 校验资格（预检）→ ② 获取并填写短信验证码 → ③ 提交领取。 */
(function () {
  'use strict';

  var state = { status: null, accountId: '', observation: null, prizeId: '', precheck: null, sms: null };
  var el = function (id) { return document.getElementById(id); };

  function text(node, value) { node.textContent = value == null ? '' : String(value); }

  function show(node, message, isError) {
    if (!message) { node.hidden = true; return; }
    node.hidden = false;
    node.classList.toggle('error', Boolean(isError));
    text(node, message);
  }

  function hint(message, isError) {
    var node = document.createElement('p');
    node.className = 'cp-hint' + (isError ? ' error' : '');
    node.textContent = message;
    return node;
  }

  async function call(path, payload) {
    var options = { headers: { 'Accept': 'application/json' } };
    if (payload !== undefined) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(payload);
    }
    var response = await fetch(path, options);
    var data = null;
    try { data = await response.json(); } catch (error) { data = null; }
    if (!response.ok || !data) {
      throw new Error((data && data.error) || ('请求失败（HTTP ' + response.status + '）'));
    }
    return data;
  }

  function accountLabel(row) {
    return (row.name || '未命名') + (row.phone_masked ? '（' + row.phone_masked + '）' : '');
  }

  function resetGiftFlow() {
    state.precheck = null;
    state.sms = null;
  }

  function renderAccounts() {
    var select = el('cp-account');
    var rows = (state.status && state.status.accounts) || [];
    select.innerHTML = '';
    rows.forEach(function (row) {
      var option = document.createElement('option');
      option.value = row.id;
      option.textContent = accountLabel(row) + (row.status === 'active' ? '' : ' · 未就绪');
      select.appendChild(option);
    });
    if (!rows.length) {
      var empty = document.createElement('option');
      empty.value = '';
      empty.textContent = '暂无共享账号';
      select.appendChild(empty);
    }
    if (state.accountId && rows.some(function (row) { return row.id === state.accountId; })) {
      select.value = state.accountId;
    } else {
      state.accountId = rows.length ? rows[0].id : '';
      select.value = state.accountId;
    }
    el('cp-query').disabled = !state.accountId;
  }

  function tagFor(record) {
    var span = document.createElement('span');
    var status = (record && record.status) || 'none';
    span.className = 'cp-tag ' + (status === 'claimed' ? 'claimed' : (status === 'unknown' ? 'unknown' : ''));
    span.textContent = status === 'claimed' ? '官方已确认' : (status === 'unknown' ? '结果待核实' : '无记录');
    return span;
  }

  function renderRecords() {
    var body = el('cp-records');
    body.innerHTML = '';
    var rows = (state.status && state.status.accounts) || [];
    var actions = (state.status && state.status.actions) || [];
    var count = 0;
    rows.forEach(function (row) {
      actions.forEach(function (action) {
        var record = (row.records || {})[action.key];
        var pending = (row.pending || {})[action.key];
        if (!record && !pending) { return; }
        count += 1;
        var tr = document.createElement('tr');
        var cells = [
          accountLabel(row),
          action.title,
          record ? (record.period + ' · ' + (record.verified_by || record.error || '')) : '—',
          pending ? ('提交于 ' + new Date((pending.created_at || 0) * 1000).toLocaleString()) : '—',
        ];
        cells.forEach(function (value) {
          var td = document.createElement('td');
          td.textContent = value;
          tr.appendChild(td);
        });
        var statusCell = document.createElement('td');
        statusCell.appendChild(tagFor(record));
        tr.appendChild(statusCell);
        var opCell = document.createElement('td');
        if (pending) {
          var button = document.createElement('button');
          button.type = 'button';
          button.className = 'secondary';
          button.textContent = '已在官方核对，解除待核实';
          button.addEventListener('click', function () { clearPending(row.id, action.key); });
          opCell.appendChild(button);
        }
        tr.appendChild(opCell);
        body.appendChild(tr);
      });
    });
    if (!count) {
      var tr = document.createElement('tr');
      var td = document.createElement('td');
      td.className = 'cp-empty';
      td.colSpan = 6;
      td.textContent = '暂无本地记录。';
      tr.appendChild(td);
      body.appendChild(tr);
    }
  }

  function renderLists() {
    var campaign = (state.status && state.status.campaign) || {};
    var link = el('cp-official');
    if (campaign.official_entry) { link.href = campaign.official_entry; }
    var giftLink = el('cp-gift-entry');
    if (campaign.gift_entry) { giftLink.href = campaign.gift_entry; }
    show(el('cp-sms-note'), campaign.sms_note);
    var verified = el('cp-verified');
    verified.innerHTML = '';
    (campaign.verified_submit || []).forEach(function (item) {
      var li = document.createElement('li');
      li.textContent = item.title + '：' + item.note;
      verified.appendChild(li);
    });
    var notConnected = el('cp-not-connected');
    notConnected.innerHTML = '';
    (campaign.not_connected || []).forEach(function (item) {
      var li = document.createElement('li');
      li.textContent = item.title + '：' + item.reason;
      notConnected.appendChild(li);
    });
    var unverified = el('cp-unverified');
    unverified.innerHTML = '';
    (campaign.unverified_submit || []).forEach(function (item) {
      var li = document.createElement('li');
      li.textContent = item.title + '：' + item.note;
      unverified.appendChild(li);
    });
    text(el('cp-sync'), '服务器时间 ' + ((state.status && state.status.server_time) || ''));
    show(el('cp-warning'), state.status && state.status.warning);
  }

  function renderObservation() {
    var box = el('cp-observation');
    box.innerHTML = '';
    var observation = state.observation;
    if (!observation) {
      var empty = document.createElement('p');
      empty.className = 'cp-empty';
      empty.textContent = '尚未查询。';
      box.appendChild(empty);
      return;
    }
    var checked = document.createElement('p');
    checked.className = 'cp-hint';
    checked.textContent = '查询时间：' + new Date((observation.checked_at || 0) * 1000).toLocaleString()
      + '（只读，未提交任何操作）';
    box.appendChild(checked);

    if (observation.target === 'funai') {
      var module = observation.module || {};
      var title = document.createElement('p');
      title.textContent = '活动：' + (module.title || '') + '（' + (module.module_id || '') + '）'
        + ' 期间：' + (module.start_time || '?') + ' ~ ' + (module.end_time || '?');
      box.appendChild(title);
      box.appendChild(prizeTable(observation.prizes || [], '我的奖品（prizes）'));
      box.appendChild(prizeTable(observation.prize_list || [], '奖品池（prizeList）'));
      var note = document.createElement('p');
      note.className = 'cp-hint';
      note.textContent = '支付宝话费红包的领取方式未核实，本页未接通，不会代为领取。';
      box.appendChild(note);
      return;
    }

    var table = document.createElement('table');
    table.className = 'cp-table';
    var head = document.createElement('tr');
    ['选择', '奖品', '范围', '库存', '官方领取状态'].forEach(function (label) {
      var th = document.createElement('th');
      th.textContent = label;
      head.appendChild(th);
    });
    var thead = document.createElement('thead');
    thead.appendChild(head);
    table.appendChild(thead);
    var tbody = document.createElement('tbody');
    var gifts = observation.gifts || [];
    gifts.forEach(function (gift) {
      var tr = document.createElement('tr');
      var pick = document.createElement('td');
      var radio = document.createElement('input');
      radio.type = 'radio';
      radio.name = 'cp-prize';
      radio.value = gift.prize_id;
      radio.checked = state.prizeId === gift.prize_id;
      radio.disabled = Boolean(gift.received) || !gift.has_stock;
      radio.addEventListener('change', function () {
        state.prizeId = gift.prize_id;
        resetGiftFlow();
        renderActions();
      });
      pick.appendChild(radio);
      tr.appendChild(pick);
      [gift.name || gift.prize_id, gift.scope === 'prov' ? ('省专：' + (gift.prov || '')) : '全网',
        gift.has_stock ? '有' : '无', gift.received ? '已领取' : '未领取'].forEach(function (value) {
        var td = document.createElement('td');
        td.textContent = value;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    if (!gifts.length) {
      var none = document.createElement('p');
      none.className = 'cp-empty';
      none.textContent = '官方未返回奖品列表。';
      box.appendChild(none);
    } else {
      box.appendChild(table);
    }
    box.appendChild(prizeTable(observation.blindbox_records || [], '盲盒记录（listCloudRecord）'));
  }

  function prizeTable(rows, caption) {
    var wrap = document.createElement('div');
    var title = document.createElement('p');
    title.textContent = caption + '（' + rows.length + ' 条）';
    wrap.appendChild(title);
    if (!rows.length) { return wrap; }
    var table = document.createElement('table');
    table.className = 'cp-table';
    var tbody = document.createElement('tbody');
    rows.forEach(function (row) {
      var tr = document.createElement('tr');
      [row.name || row.prize_id || '', row.won_at || '', row.status || ''].forEach(function (value) {
        var td = document.createElement('td');
        td.textContent = value;
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    wrap.appendChild(table);
    return wrap;
  }

  function noteFor(action) {
    var campaign = (state.status && state.status.campaign) || {};
    var found = (campaign.unverified_submit || []).filter(function (item) { return item.key === action.key; });
    return found.length ? found[0].note : '';
  }

  function currentRow() {
    return ((state.status && state.status.accounts) || []).filter(function (item) {
      return item.id === state.accountId;
    })[0];
  }

  function stepButton(label, disabled, handler) {
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'primary';
    button.textContent = label;
    button.disabled = Boolean(disabled);
    button.addEventListener('click', handler);
    return button;
  }

  /* 会员宠爱礼三步：预检 → 短信验证码 → 提交领取（deviceId 由服务端按账号生成复用，页面不展示）。 */
  function giftSteps(action, row) {
    var box = document.createElement('div');
    box.className = 'cp-steps';
    var pending = row && (row.pending || {})[action.key];
    var record = row && (row.records || {})[action.key];
    var claimed = record && record.status === 'claimed';
    var blocked = !row || row.status !== 'active' || Boolean(pending) || Boolean(claimed) || row.running;
    var precheck = state.precheck;

    var first = document.createElement('div');
    first.className = 'cp-step';
    first.appendChild(stepButton('① 校验领取资格', blocked || !state.prizeId, function () { precheck(action); }));
    if (!state.prizeId) { first.appendChild(hint('请先在上方查询结果里选择要领取的奖品。')); }
    if (precheck) {
      first.appendChild(hint('官方返回：' + (precheck.message || '') + '（code=' + precheck.code + '）', !precheck.eligible));
    }
    box.appendChild(first);

    var second = document.createElement('div');
    second.className = 'cp-step';
    var smsReady = Boolean(precheck && precheck.eligible && precheck.need_sms);
    second.appendChild(stepButton('② 获取短信验证码', blocked || !smsReady || Boolean(state.sms),
      function () { sendSms(action); }));
    if (state.sms) {
      second.appendChild(hint('验证码已发送（' + (state.sms.message || '') + '）。请填写后提交；不会自动重发。'));
    } else if (precheck && precheck.eligible && !precheck.need_sms) {
      second.appendChild(hint('官方预检未要求短信验证码，可直接提交领取。'));
    } else if (!precheck) {
      second.appendChild(hint('需先完成①校验资格。'));
    }
    box.appendChild(second);

    var third = document.createElement('div');
    third.className = 'cp-step';
    var input = document.createElement('input');
    input.type = 'text';
    input.id = 'cp-sms-code';
    input.inputMode = 'numeric';
    input.autocomplete = 'one-time-code';
    input.placeholder = '短信验证码';
    input.maxLength = 6;
    input.disabled = blocked || !precheck || !precheck.eligible;
    var needsSix = Boolean(state.sms && state.sms.sms_seq && state.sms.order_id);
    third.appendChild(input);
    third.appendChild(stepButton('③ 提交领取', blocked || !precheck || !precheck.eligible || !state.prizeId,
      function () { submitGift(action, input.value, needsSix); }));
    third.appendChild(hint(needsSix
      ? '本次领取为 6 位验证码（已带短信流水号），提交时按官方编码处理。'
      : '本次领取为 4 位数字验证码，提交时按官方 MD5 处理。'));
    box.appendChild(third);
    return box;
  }

  function renderActions() {
    var box = el('cp-actions');
    box.innerHTML = '';
    var actions = (state.status && state.status.actions) || [];
    var row = currentRow();
    actions.forEach(function (action) {
      var card = document.createElement('div');
      card.className = 'cp-action';
      var info = document.createElement('div');
      var title = document.createElement('p');
      title.textContent = action.title + '（周期：' + (action.period === 'day' ? '每日' : '每月') + '）';
      info.appendChild(title);
      var note = document.createElement('p');
      note.className = 'cp-hint';
      note.textContent = noteFor(action);
      info.appendChild(note);
      var record = row && (row.records || {})[action.key];
      if (record) { info.appendChild(tagFor(record)); }
      card.appendChild(info);

      if (action.key === 'gift_receive') {
        card.appendChild(giftSteps(action, row));
        box.appendChild(card);
        return;
      }

      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'primary';
      button.textContent = '确认并提交';
      var pending = row && (row.pending || {})[action.key];
      var claimed = record && record.status === 'claimed';
      button.disabled = !row || row.status !== 'active' || Boolean(pending) || Boolean(claimed) || row.running;
      if (pending) { button.textContent = '待核实，不自动重放'; }
      else if (claimed) { button.textContent = '官方已确认完成'; }
      button.addEventListener('click', function () { submit(action); });
      card.appendChild(button);
      box.appendChild(card);
    });
  }

  async function load() {
    state.status = await call('/api/cloud-play/status');
    renderAccounts();
    renderRecords();
    renderLists();
    renderActions();
  }

  async function query() {
    var target = el('cp-target').value;
    show(el('cp-feedback'), '正在只读查询官方状态…');
    try {
      var data = await call('/api/cloud-play/query', { id: state.accountId, target: target });
      state.observation = data.observation;
      state.prizeId = '';
      resetGiftFlow();
      renderObservation();
      renderActions();
      show(el('cp-feedback'), data.message);
      await load();
    } catch (error) {
      show(el('cp-feedback'), error.message, true);
    }
  }

  async function precheck(action) {
    show(el('cp-feedback'), '正在校验领取资格（官方预检，只发 prizeId，不改变账号状态）…');
    try {
      var data = await call('/api/cloud-play/precheck', {
        id: state.accountId, prize_id: state.prizeId, confirmed: true,
      });
      state.precheck = data;
      state.sms = null;
      show(el('cp-feedback'), (data.eligible ? '资格校验通过：' : '资格校验未通过：') + (data.message || ''),
        !data.eligible);
      renderActions();
    } catch (error) {
      state.precheck = null;
      show(el('cp-feedback'), error.message, true);
      renderActions();
    }
  }

  async function sendSms(action) {
    if (!window.confirm('即将向该账号发送 1 条官方短信验证码。\n页面不会自动重发，失败也不会自动重试。\n确认发送？')) {
      return;
    }
    show(el('cp-feedback'), '正在请求官方发送短信验证码…');
    try {
      var data = await call('/api/cloud-play/sms', {
        id: state.accountId, prize_id: state.prizeId, confirmed: true,
      });
      state.sms = data;
      show(el('cp-feedback'), data.message || '验证码已发送，请填写后提交领取。');
      renderActions();
    } catch (error) {
      show(el('cp-feedback'), error.message, true);
      renderActions();
    }
  }

  async function submitGift(action, rawCode, needsSix) {
    var code = String(rawCode || '').trim();
    var valid = needsSix ? /^\d{6}$/.test(code) : /^\d{4}$/.test(code);
    if (!valid) {
      show(el('cp-feedback'), needsSix ? '请输入 6 位数字验证码。' : '请输入 4 位数字验证码。', true);
      return;
    }
    if (!window.confirm('即将向官方提交领取：' + action.title + '（奖品 ' + state.prizeId + '）。\n'
      + '该操作会真实改变账号状态；写接口按官方口径实现，尚未实测通过。\n确认提交？')) {
      return;
    }
    show(el('cp-feedback'), '正在提交并回查官方状态…');
    try {
      var data = await call('/api/cloud-play/submit', {
        id: state.accountId, action: 'gift_receive', prize_id: state.prizeId, confirmed: true,
        sms_code: code,
        sms_seq: (state.sms && state.sms.sms_seq) || null,
        order_id: (state.sms && state.sms.order_id) || null,
      });
      resetGiftFlow();
      show(el('cp-feedback'), data.message, data.status === 'unknown');
      await load();
    } catch (error) {
      show(el('cp-feedback'), error.message, true);
      await load();
    }
  }

  async function submit(action) {
    var label = action.title;
    if (!window.confirm('即将向官方提交：' + label + '。\n该操作会真实改变账号状态，写接口尚未实测通过。\n确认提交？')) {
      return;
    }
    show(el('cp-feedback'), '正在提交并回查官方状态…');
    try {
      var data = await call('/api/cloud-play/submit', {
        id: state.accountId, action: action.key, prize_id: state.prizeId || null, confirmed: true,
      });
      show(el('cp-feedback'), data.message, data.status === 'unknown');
      await load();
    } catch (error) {
      show(el('cp-feedback'), error.message, true);
      await load();
    }
  }

  async function clearPending(loginId, actionKey) {
    if (!window.confirm('请确认你已在官方页面核对结果。\n解除后不会补发任何请求。')) { return; }
    try {
      var data = await call('/api/cloud-play/clear-pending', { id: loginId, action: actionKey, confirmed: true });
      show(el('cp-feedback'), data.message);
      await load();
    } catch (error) {
      show(el('cp-feedback'), error.message, true);
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    el('cp-refresh').addEventListener('click', function () {
      load().catch(function (error) { show(el('cp-feedback'), error.message, true); });
    });
    el('cp-query').addEventListener('click', query);
    el('cp-account').addEventListener('change', function () {
      state.accountId = el('cp-account').value;
      state.observation = null;
      state.prizeId = '';
      resetGiftFlow();
      renderObservation();
      renderActions();
    });
    load().catch(function (error) { show(el('cp-feedback'), error.message, true); });
  });
})();
