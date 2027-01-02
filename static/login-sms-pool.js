/* 账号「重新登录」全自动（猫池号专用）
 *
 * 需求：猫池里的号，点一下账号卡片上的「重新登录」就把整条链路跑完 ——
 *   自动点「获取验证码」→ 官方发短信 → 猫池读码 → 自动填 6 位输入框 → 自动点「确认重新登录」。
 * 不在猫池里的号（比如手工加的两个号）什么都不做，退化成原来的手动流程。
 *
 * ⚠️ 为什么在所有工作区都引入：workspace-shell 是客户端路由，侧边栏切页不会重新加载文档，
 *   所以不能只在 workspace=='accounts' 的文档里注入。这里按 location.pathname 自行挂载/卸载。
 *
 * 触发点只有一个：用户真的点了卡片上的「重新登录」按钮（armed 标记）。
 * 之后每号最多自动发一次码 —— 读不到就提示手动重发，绝不循环发短信。
 */
(function () {
  'use strict';
  if (window.__loginSmsPool) return;
  window.__loginSmsPool = true;

  var ROUTE = '/accounts';
  var POOL_URL = '/api/logins/sms-pool';
  var SEND_RE = /\/api\/logins\/(relogin\/)?sms$/;
  var POLL_URL = '/api/logins/relogin/sms-code';
  var POLL_MS = 500;
  var nativeFetch = window.fetch ? window.fetch.bind(window) : null;

  var pool = new Set();      // 猫池里的脱敏号码
  var armed = {};            // 手机号 -> 已点过「重新登录」，等面板出来就自动发码
  var sent = {};             // 手机号 -> 本次面板已经自动发过码
  var running = '';          // 正在轮询的 sms_request_id
  var submitToken = null;    // 当前验证码提交链；换号/重新取码时作废旧链
  var active = false;

  function onRoute() {
    var path = window.location.pathname || '';
    return path === ROUTE || path.indexOf(ROUTE + '/') === 0;
  }

  function toast(text) {
    var el = document.getElementById('login-pool-toast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'login-pool-toast';
      el.style.cssText = 'position:fixed;left:50%;transform:translateX(-50%);bottom:28px;z-index:2147483000;' +
        'max-width:78vw;padding:10px 16px;border-radius:10px;font-size:13px;line-height:1.5;' +
        'background:rgba(28,28,30,.94);color:#fff;box-shadow:0 6px 24px rgba(0,0,0,.28);' +
        'pointer-events:none;opacity:0;transition:opacity .2s';
      document.body.appendChild(el);
    }
    el.textContent = text;
    el.style.opacity = '1';
    clearTimeout(el.__timer);
    el.__timer = setTimeout(function () { el.style.opacity = '0'; }, 7000);
  }

  function visible(el) {
    return !!el && el.getClientRects().length > 0;
  }

  function findButton(pattern) {
    var list = [].slice.call(document.querySelectorAll('button'));
    for (var i = list.length - 1; i >= 0; i--) {
      if (visible(list[i]) && pattern.test(list[i].textContent || '')) return list[i];
    }
    return null;
  }

  function codeInput() {
    var list = [].slice.call(document.querySelectorAll('input[placeholder="6 位验证码"]'));
    for (var i = 0; i < list.length; i++) {
      if (visible(list[i]) && !list[i].disabled) return list[i];
    }
    return null;
  }

  /* 完整号和脱敏号归一化成同一个脱敏 key（接口只下发脱敏号，页面可能显示完整号）。 */
  function phoneKey(value) {
    var text = String(value || '').trim();
    if (/^1[3-9]\d{9}$/.test(text)) return text.slice(0, 3) + '****' + text.slice(-4);
    if (/^\d{3}\*{4}\d{4}$/.test(text)) return text;
    return '';
  }

  /* 面板顶部那条横幅（.ws-acct-relogin-banner）里写着「验证码将发送至 150****2454」，
   * 账号页显示完整号时是「验证码将发送至 15012342454」，两种都要认。 */
  function panelPhone() {
    var banner = document.querySelector('.ws-acct-relogin-banner');
    if (!banner) return '';
    var hit = /(?:^|[^\d])(1[3-9]\d{9}|\d{3}\*{4}\d{4})(?!\d)/.exec(banner.textContent || '');
    return hit ? phoneKey(hit[1]) : '';
  }

  function cardPhone(item) {
    var strongs = item.querySelectorAll('strong');
    for (var i = 0; i < strongs.length; i++) {
      var phone = phoneKey(strongs[i].textContent);
      if (phone) return phone;
    }
    return '';
  }

  /* ---------- 数据 ---------- */

  function loadPool() {
    if (!active || document.hidden || !nativeFetch) return;
    nativeFetch(POOL_URL, { credentials: 'same-origin' }).then(function (response) {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      return response.json();
    }).then(function (data) {
      pool = new Set((data && data.phones) || []);
    }).catch(function () { /* 拿不到就当没有猫池，全部走手动 */ });
  }

  /* ---------- 自动发码 ---------- */

  function sync() {
    if (!onRoute()) {
      if (active) { active = false; armed = {}; sent = {}; }
      return;
    }
    if (document.hidden) return;
    if (!active) { active = true; loadPool(); }
    var input = codeInput();
    if (!input) { sent = {}; return; }          // 面板关了：下次重新允许自动发码
    var phone = panelPhone();
    if (!phone || !armed[phone] || sent[phone]) return;
    if (!pool.has(phone)) { armed[phone] = false; return; }
    var send = findButton(/获取验证码|重新发送验证码/);
    if (!send || send.disabled) return;         // 冷却中，等它可点了再发
    sent[phone] = true;
    armed[phone] = false;
    toast(phone + ' 在猫池里，正在自动发送验证码…');
    send.click();
  }

  /* ---------- 取码 → 填表 → 提交 ---------- */

  /* 取到码后只留一个很短的停顿就提交。
   * 原来这里是随机 15~30 秒（为了模仿人工、避开官方风控），整条链路因此要 26~56 秒，
   * 用户明确要求压到 10 秒以内。现在改成 0.6~1.4 秒。
   * 代价：官方更可能在验码那一步要求滑块——那条链路已经有自动拖动兜底
   * （static/login-captcha.js，轮廓贴边定位）。
   */
  var SUBMIT_MIN_MS = 600;
  var SUBMIT_MAX_MS = 1400;

  function applyCode(code, phone) {
    if (phone && panelPhone() !== phone) return false;
    var input = codeInput();
    if (!input) return false;
    var setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input, code);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    var due = Date.now() + SUBMIT_MIN_MS + Math.random() * (SUBMIT_MAX_MS - SUBMIT_MIN_MS);
    toast('已从猫池取到验证码，正在自动提交…');
    var token = {};
    submitToken = token;
    var timer = setInterval(function () {
      var now = codeInput();
      // 面板关了、或者用户已经自己改过/提交过，就别再插手
      if (submitToken !== token || (phone && panelPhone() !== phone) || !now || now.value !== code) {
        clearInterval(timer);
        return;
      }
      if (Date.now() < due) return;
      clearInterval(timer);
      var confirm = findButton(/确认重新登录|确认登录/);
      if (confirm && !confirm.disabled) {
        confirm.click();
        toast('正在提交登录…');
      } else {
        toast('已自动填入验证码，请点「确认重新登录」。');
      }
    }, 200);
    return true;
  }

  function poll(requestId, phone) {
    if (!requestId || running === requestId) return;
    running = requestId;
    submitToken = null;
    phone = phoneKey(phone) || panelPhone();
    toast('验证码已发送，正在从猫池自动读取…');
    var end = Date.now() + 165000;
    var waited = 0;
    (function tick() {
      if (Date.now() > end) {
        running = '';
        toast('猫池读取超时，请手动点「重新发送验证码」。');
        return;
      }
      setTimeout(function () {
        if (running !== requestId) return;
        waited += 1;
        nativeFetch(POLL_URL + '?sms_request_id=' + encodeURIComponent(requestId),
          { credentials: 'same-origin' }).then(function (response) {
          if (!response.ok) throw new Error('HTTP ' + response.status);
          return response.json();
        }).then(function (data) {
          if (running !== requestId) return;
          if (!data) return tick();
          if (data.state === 'code' && data.code) {
            if (phone && panelPhone() !== phone) {
              running = '';
              submitToken = null;
              toast('登录账号已切换，已停止填入上一条验证码。');
              return;
            }
            running = '';
            if (!applyCode(String(data.code), phone)) tick();   // 输入框可能还没渲染出来
            return;
          }
          if (data.state === 'timeout' || data.state === 'idle' || data.state === 'unsupported') {
            running = '';
            toast(data.state === 'unsupported' ? '该号不在猫池，请手动填写验证码。'
              : '猫池没读到这条短信，请手动点「重新发送验证码」。');
            return;
          }
          if (waited % 10 === 0) toast('正在从猫池读取验证码…（已等 ' + waited + ' 秒）');
          tick();
        }).catch(function () { tick(); });
      }, 1000);
    })();
  }

  function onSendResponse(data) {
    if (!data || typeof data !== 'object') return;
    if (data.slider_required) {
      toast('官方要求滑块验证，请手动完成后再继续。');
      return;
    }
    if (data.reused) return;                    // 没发新短信，不用盯猫池
    if (data.pool === 'unsupported') {
      toast('该号不在猫池，请手动填写验证码。');
      return;
    }
    if (data.sms_request_id && data.pool === 'waiting') {
      poll(String(data.sms_request_id), data.phone_masked || panelPhone());
    }
  }

  /* ---------- 挂监听 ---------- */

  if (nativeFetch) {
    window.fetch = function (input, init) {
      var url = typeof input === 'string' ? input : (input && input.url) || '';
      var result = nativeFetch(input, init);
      if (SEND_RE.test(url)) {
        result.then(function (response) {
          // 必须读副本，不能吃掉原响应体；拿不到 clone 就放弃观察。
          if (!response || typeof response.clone !== 'function') return null;
          return response.clone().json();
        }).then(onSendResponse).catch(function () { /* 观察失败不影响原请求 */ });
      }
      return result;
    };
  }

  var openXhr = XMLHttpRequest.prototype.open;
  var sendXhr = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    try { this.__loginPoolUrl = url; } catch (error) { /* ignore */ }
    return openXhr.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    try {
      if (SEND_RE.test(this.__loginPoolUrl || '')) {
        this.addEventListener('load', function () {
          try { onSendResponse(JSON.parse(this.responseText || '{}')); } catch (error) { /* ignore */ }
        });
      }
    } catch (error) { /* ignore */ }
    return sendXhr.apply(this, arguments);
  };

  // 唯一的触发点：用户真的点了账号卡片上的「重新登录」
  document.addEventListener('click', function (event) {
    var button = event.target && event.target.closest ? event.target.closest('button') : null;
    if (!button || !/重新登录/.test(button.textContent || '')) return;
    var item = button.closest('.ws-acct-item');
    if (!item) return;
    var phone = cardPhone(item);
    if (!phone) return;
    if (!pool.has(phone)) return;               // 非猫池号：保持原样，手动操作
    armed[phone] = true;
    sent[phone] = false;
    toast(phone + ' 在猫池里，正在准备自动登录…');
    setTimeout(sync, 300);
  }, true);

  function patchHistory() {
    ['pushState', 'replaceState'].forEach(function (name) {
      var original = window.history[name];
      if (typeof original !== 'function' || original.__lpPatched) return;
      var patched = function () {
        var result = original.apply(this, arguments);
        setTimeout(sync, 0);
        return result;
      };
      patched.__lpPatched = true;
      window.history[name] = patched;
    });
  }

  function boot() {
    patchHistory();
    window.addEventListener('popstate', sync);
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden) { sync(); loadPool(); }
    });
    sync();
    setInterval(sync, POLL_MS);
    setInterval(loadPool, 60000);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function () { setTimeout(boot, 300); });
  } else {
    setTimeout(boot, 300);
  }
})();
