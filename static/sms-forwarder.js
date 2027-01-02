(() => {
  'use strict';
  const API = '/api/sms-forwarder';
  const $ = id => document.getElementById(id);
  const formatTime = value => {
    if (value === null || value === undefined || value === '') return '—';
    const date = new Date(Number(value) * 1000);
    if (Number.isNaN(date.getTime())) return '—';
    return date.toLocaleString('zh-CN', {timeZone:'Asia/Shanghai',hour12:false,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});
  };
  let saving = false;
  let configured = false;

  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function buildSection() {
    const section = element('section', 'platforms-panel sms-forwarder-settings');
    section.id = 'sms-forwarder-settings';
    section.setAttribute('aria-labelledby', 'sms-forwarder-title');
    section.innerHTML = [
      '<div class="platforms-panel-heading"><h2 id="sms-forwarder-title">短信转发</h2><p>接收 SmsForwarder 后台转发的短信并保存在本机，供验证码等流程读取；本机不会主动外连。</p></div>',
      '<form id="sms-forwarder-form" autocomplete="off">',
      '  <div class="sms-forwarder-grid">',
      '    <label class="sms-forwarder-switch"><span><strong>启用短信转发接收</strong><small>关闭后 webhook 拒绝所有请求，已有记录保留。</small></span><input id="sf-enabled" type="checkbox" role="switch"></label>',
      '    <label class="sms-forwarder-switch"><span><strong>强制签名校验</strong><small>配置密钥后始终验签；仅当关闭强制且清空密钥时才允许无签名请求。</small></span><input id="sf-require-signature" type="checkbox" role="switch"></label>',
      '  </div>',
      '  <p class="sms-forwarder-note">Webhook 地址（填入 SmsForwarder 的 Webhook 通道）：<code id="sf-url">—</code></p>',
      '  <p class="sms-forwarder-note">本机号码：SmsForwarder 的 from 是发件人号码（如 10086），不是收信手机号。请在「通用设置 → 设备名称」填本机号码，并把 Webhook 消息模板设为：</p>',
      '  <pre class="sms-forwarder-template">{"phone":"[device_mark]","from":"[from]","content":"[msg]","timestamp":"[timestamp]","sign":"[sign]"}</pre>',
      '  <p class="sms-forwarder-note">也可把 [device_mark] 直接换成 11 位本机号码；「签名密钥」与 Webhook 通道的 secret 保持一致。</p>',
      '  <label class="sms-forwarder-field" for="sf-path"><span>接收路径<small>以 / 开头，仅允许字母、数字和 . _ ~ / -，默认 /sms/forwarder。</small></span><input id="sf-path" type="text" maxlength="121" spellcheck="false" autocapitalize="none" placeholder="/sms/forwarder"></label>',
      '  <label class="sms-forwarder-field" for="sf-secret"><span>签名密钥 <em id="sf-secret-state" class="sms-forwarder-state">未配置</em><small>留空表示不修改已保存的密钥；密钥不会回显。</small></span><input id="sf-secret" type="password" maxlength="512" autocomplete="new-password" spellcheck="false" placeholder="留空不修改"></label>',
      '  <label class="sms-forwarder-check"><input id="sf-clear-secret" type="checkbox"><span>清除已保存的签名密钥</span></label>',
      '  <div class="sms-forwarder-grid sms-forwarder-numbers">',
      '    <label class="sms-forwarder-field" for="sf-skew"><span>允许时钟偏差（秒）<small>30 – 86400，默认 300。</small></span><input id="sf-skew" type="number" min="30" max="86400" step="1" inputmode="numeric"></label>',
      '    <label class="sms-forwarder-field" for="sf-retain"><span>记录保留（小时）<small>1 – 720，默认 24。过期记录自动清理。</small></span><input id="sf-retain" type="number" min="1" max="720" step="1" inputmode="numeric"></label>',
      '  </div>',
      '  <p id="sf-warning" class="sms-forwarder-warning" role="status" hidden></p>',
      '  <p id="sf-feedback" class="sms-forwarder-feedback" role="status" hidden></p>',
      '  <div class="sms-forwarder-actions"><button id="sf-save" class="access-primary" type="submit">保存短信转发设置</button><button id="sf-refresh" class="secondary" type="button">刷新消息</button></div>',
      '</form>',
      '<div class="sms-forwarder-messages">',
      '  <div class="sms-forwarder-messages-heading"><h3>最近短信</h3><span id="sf-stats"></span></div>',
      '  <div class="sms-forwarder-table-wrap"><table class="sms-forwarder-table"><thead><tr><th scope="col">时间 · 北京时间</th><th scope="col">号码</th><th scope="col">发件人</th><th scope="col">正文</th></tr></thead><tbody id="sf-rows"><tr><td colspan="4" class="sms-forwarder-empty">正在读取…</td></tr></tbody></table></div>',
      '  <p class="sms-forwarder-note">签名算法：Base64(HMAC_SHA256(secret, 原始 timestamp + 换行符 + secret))，支持标准与 URL-safe Base64。本页最多显示最近 50 条。</p>',
      '</div>',
    ].join('');
    return section;
  }

  function setFeedback(message, isError) {
    const node = $('sf-feedback');
    node.textContent = message || '';
    node.hidden = !message;
    node.classList.toggle('error', !!isError);
  }

  function setWarning(settings) {
    const node = $('sf-warning');
    let message = '';
    if (!settings.enabled) message = '短信转发接收当前未启用，webhook 会拒绝所有请求。';
    else if (!settings.configured && !settings.require_signature) message = '安全提醒：未配置密钥且未强制签名，任何能访问该 Webhook 地址的请求都可以写入短信，请仅在可信内网使用。';
    else if (!settings.configured && settings.require_signature) message = '已开启强制签名但尚未配置密钥：webhook 会拒绝所有消息，请填写签名密钥后保存。';
    else if (settings.configured && !settings.require_signature) message = '已配置密钥：即使未强制签名，所有请求仍会验签；如需接收无签名请求，请同时清除密钥。';
    node.textContent = message;
    node.hidden = !message;
  }

  function updateUrl(settings) {
    const path = settings.path || '/sms/forwarder';
    $('sf-url').textContent = location.origin + path;
  }

  function localWarning() {
    setWarning({
      enabled: $('sf-enabled').checked,
      configured: (configured && !$('sf-clear-secret').checked) || !!$('sf-secret').value,
      require_signature: $('sf-require-signature').checked,
    });
  }

  function applySettings(settings) {
    settings = settings || {};
    $('sf-enabled').checked = !!settings.enabled;
    $('sf-require-signature').checked = settings.require_signature !== false;
    $('sf-path').value = settings.path || '/sms/forwarder';
    $('sf-skew').value = settings.max_skew_seconds ?? 300;
    $('sf-retain').value = settings.retain_hours ?? 24;
    configured = !!settings.configured;
    $('sf-secret').value = '';
    $('sf-secret').placeholder = configured ? '已配置，留空不修改' : '尚未配置密钥';
    $('sf-secret').disabled = false;
    $('sf-clear-secret').checked = false;
    $('sf-secret-state').textContent = configured ? '已配置' : '未配置';
    updateUrl(settings);
    setWarning(settings);
    return settings;
  }

  async function readJson(response) {
    let result = {};
    try { result = await response.json(); } catch (error) { result = {}; }
    if (!response.ok) throw new Error(result.error || `请求失败（${response.status}）`);
    return result;
  }

  async function loadSettings() {
    const response = await fetch(`${API}/settings`, {cache:'no-store'});
    const result = await readJson(response);
    applySettings(result.settings || result);
  }

  function renderMessages(messages, stats) {
    const body = $('sf-rows');
    const rows = [];
    const list = Array.isArray(messages) ? messages.slice(0, 50) : [];
    if (!list.length) {
      const row = document.createElement('tr');
      const cell = element('td', 'sms-forwarder-empty', '暂无短信');
      cell.colSpan = 4;
      row.append(cell);
      rows.push(row);
    } else {
      for (const message of list) {
        const row = document.createElement('tr');
        row.append(
          element('td', 'sms-forwarder-time', formatTime(message.received_at)),
          element('td', 'sms-forwarder-phone', message.phone || '—'),
          element('td', 'sms-forwarder-sender', message.sender || '—'),
          element('td', 'sms-forwarder-text', message.text === undefined || message.text === null ? '' : String(message.text)),
        );
        rows.push(row);
      }
    }
    body.replaceChildren(...rows);
    const total = stats && stats.total !== undefined ? stats.total : list.length;
    $('sf-stats').textContent = `显示 ${list.length} 条 · 共 ${total} 条`;
  }

  async function loadMessages() {
    const response = await fetch(`${API}/messages?limit=50`, {cache:'no-store'});
    const result = await readJson(response);
    renderMessages(result.messages, result.stats);
  }

  async function refreshAll() {
    try {
      await loadSettings();
      await loadMessages();
    } catch (error) {
      setFeedback(error.message || '读取短信转发设置失败。', true);
    }
  }

  async function save(event) {
    event.preventDefault();
    if (saving) return;
    const pathValue = $('sf-path').value.trim();
    const skew = Number($('sf-skew').value);
    const retain = Number($('sf-retain').value);
    if (!pathValue.startsWith('/')) { setFeedback('接收路径必须以 / 开头。', true); return; }
    if (!Number.isInteger(skew) || skew < 30 || skew > 86400) { setFeedback('允许时钟偏差必须是 30 到 86400 之间的整数秒。', true); return; }
    if (!Number.isInteger(retain) || retain < 1 || retain > 720) { setFeedback('记录保留必须是 1 到 720 之间的整数小时。', true); return; }
    const payload = {
      enabled: $('sf-enabled').checked,
      path: pathValue,
      require_signature: $('sf-require-signature').checked,
      max_skew_seconds: skew,
      retain_hours: retain,
    };
    const clear = $('sf-clear-secret').checked;
    const secret = $('sf-secret').value;
    if (clear) payload.clear_secret = true;
    else if (secret) payload.secret = secret;
    saving = true;
    $('sf-save').disabled = true;
    setFeedback('正在保存…', false);
    try {
      const headers = {'Content-Type': 'application/json'};
      const csrf = document.querySelector('meta[name="workspace-csrf-token"]');
      if (csrf && csrf.content.trim()) headers['X-CSRF-Token'] = csrf.content.trim();
      const response = await fetch(`${API}/settings`, {
        method: 'PUT',
        headers,
        body: JSON.stringify(payload),
      });
      const result = await readJson(response);
      applySettings(result.settings || result);
      setFeedback(result.message || '短信转发设置已保存。', false);
      try { await loadMessages(); } catch { /* 消息刷新失败不覆盖保存成功反馈 */ }
    } catch (error) {
      setFeedback(error.message || '保存失败，请稍后重试。', true);
    } finally {
      saving = false;
      $('sf-save').disabled = false;
    }
  }

  function bind() {
    $('sms-forwarder-form').addEventListener('submit', save);
    $('sf-refresh').addEventListener('click', async () => {
      try {
        await loadMessages();
        setFeedback('消息已刷新。', false);
      } catch (error) {
        setFeedback(error.message || '刷新失败。', true);
      }
    });
    $('sf-path').addEventListener('input', () => {
      $('sf-url').textContent = location.origin + ($('sf-path').value.trim() || '/sms/forwarder');
    });
    $('sf-clear-secret').addEventListener('change', () => {
      const clear = $('sf-clear-secret').checked;
      if (clear) $('sf-secret').value = '';
      $('sf-secret').disabled = clear;
      localWarning();
    });
    for (const id of ['sf-enabled', 'sf-require-signature']) {
      $(id).addEventListener('change', localWarning);
    }
    $('sf-secret').addEventListener('input', localWarning);
  }

  let spaMode = false;
  let observer = null;
  let queued = false;
  let polling = false;

  function onPlatformsRoute() {
    return location.pathname.replace(/\/+$/, '') === '/platforms';
  }

  function startPolling() {
    if (polling) return;
    polling = true;
    setInterval(() => {
      if (document.hidden || saving || !$('sms-forwarder-settings')) return;
      loadMessages().catch(() => {});
    }, 15000);
  }

  function ensureMounted() {
    if (!onPlatformsRoute()) return;
    const existing = $('sms-forwarder-settings');
    if (!spaMode) {
      const shell = document.querySelector('.platforms-shell');
      if (!shell || existing) return;
      const section = buildSection();
      const network = shell.querySelector('.network-settings');
      if (network) network.insertAdjacentElement('afterend', section);
      else shell.append(section);
      bind();
      void refreshAll();
      startPolling();
      return;
    }
    // SPA 的「平台管理」页：在页面内容容器末尾挂载独立卡片（不改构建产物）。
    const stats = document.querySelector('.ws-platform-stats');
    const host = stats && stats.parentElement;
    if (!host) return;
    if (!existing) {
      const section = buildSection();
      section.classList.add('sms-forwarder-spa');
      host.append(section);
      bind();
      void refreshAll();
    } else if (existing.parentElement !== host || existing !== host.lastElementChild) {
      // React 重排后把卡片挪回末尾；节点复用，不丢正在输入的内容。
      host.append(existing);
    }
    startPolling();
  }

  function scheduleMount() {
    if (queued) return;
    queued = true;
    Promise.resolve().then(() => { queued = false; ensureMounted(); });
  }

  function patchHistory() {
    ['pushState', 'replaceState'].forEach(name => {
      const original = window.history[name];
      if (typeof original !== 'function' || original.__sfPatched) return;
      const patched = function () {
        const result = original.apply(this, arguments);
        scheduleMount();
        return result;
      };
      patched.__sfPatched = true;
      window.history[name] = patched;
    });
  }

  function init() {
    spaMode = !document.querySelector('.platforms-shell') && !!document.querySelector('#workspace-root');
    if (!spaMode) {
      ensureMounted();
      return;
    }
    // workspace-shell 是客户端路由；所有页面都加载本脚本，由脚本自行判断是否挂载。
    patchHistory();
    window.addEventListener('popstate', scheduleMount);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) ensureMounted();
    });
    if (window.MutationObserver && document.body) {
      observer = new MutationObserver(scheduleMount);
      observer.observe(document.body, {childList: true, subtree: true});
    }
    ensureMounted();
    setInterval(ensureMounted, 500);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
