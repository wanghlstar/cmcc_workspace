/* 卡券兑换：猫池自动接码（React 页面版）
 *
 * 背景：/coupons 走的是 React 单页（react_page.html + CouponsPage-*.js），
 * 旧的 static/coupons.js 只服务于老模板页，改它不会生效。
 * 这里不碰编译产物，只在浏览器侧观察兑换流程：
 *   1. 拦截 /api/coupons/use/sms 的请求体，拿到 operation_id
 *   2. 轮询 /api/coupons/use/sms-code，等服务端从猫池取到验证码
 *   3. 用 React 认识的方式写进输入框（原生 setter + input 事件），再点「确认兑换」
 */
(function () {
  'use strict';
  if (window.__couponSmsPool) return;
  window.__couponSmsPool = true;

  var SEND = '/api/coupons/use/sms';
  var POLL = '/api/coupons/use/sms-code';
  var nativeFetch = window.fetch ? window.fetch.bind(window) : null;
  var running = '';
  var submitToken = null;

  var ROUTE_PATH = '/coupons';

  /* 脚本在所有工作区都引入（客户端路由切页不重新加载文档），只在 /coupons 上动作。 */
  function onCouponsRoute() {
    var path = window.location.pathname || '';
    return path === ROUTE_PATH || path.indexOf(ROUTE_PATH + '/') === 0;
  }

  function toast(text) {
    var el = document.getElementById('coupon-pool-toast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'coupon-pool-toast';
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

  function dialogScope() {
    var all = [].slice.call(document.querySelectorAll('dialog,[role="dialog"]'));
    var open = all.filter(function (el) {
      return el.open || el.getClientRects().length > 0;
    });
    return open.length ? open[open.length - 1] : document;
  }

  function codeInput() {
    var scope = dialogScope();
    var list = [].slice.call(scope.querySelectorAll('input')).filter(function (el) {
      if (el.disabled || el.type === 'hidden') return false;
      if (!el.getClientRects().length) return false;
      var hint = (el.placeholder || '') + ' ' + (el.getAttribute('aria-label') || '') +
        ' ' + (el.getAttribute('autocomplete') || '') + ' ' + (el.name || '');
      return /验证码|one-time-code/i.test(hint) || el.getAttribute('inputmode') === 'numeric';
    });
    return list[0] || null;
  }

  function submitWith(input) {
    var scope = input.closest('form') || dialogScope();
    var buttons = [].slice.call(scope.querySelectorAll('button')).filter(function (btn) {
      return btn.getClientRects().length && !btn.disabled && btn.type !== 'button-real-never';
    });
    var hit = buttons.filter(function (btn) {
      return /确认兑换|生成支付订单|确认使用|立即兑换/.test(btn.textContent || '');
    })[0];
    if (hit) { hit.click(); return true; }
    var form = input.closest('form');
    if (form) {
      if (typeof form.requestSubmit === 'function') form.requestSubmit();
      else form.dispatchEvent(new Event('submit', { cancelable: true, bubbles: true }));
      return true;
    }
    return false;
  }

  function applyCode(code, operationId) {
    if (running !== operationId || !onCouponsRoute()) return false;
    var input = codeInput();
    if (!input) return false;
    var setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input, code);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
    var token = {};
    submitToken = token;
    setTimeout(function () {
      if (submitToken !== token || running !== operationId || !onCouponsRoute()) return;
      if (submitWith(input)) toast('已从猫池取到验证码，正在提交兑换…');
      else toast('已自动填入验证码，请点「确认兑换」。');
    }, 700);
    return true;
  }

  function poll(operationId) {
    if (!operationId || running === operationId) return;
    running = operationId;
    submitToken = null;
    toast('验证码已发送，正在从猫池自动读取…');
    var end = Date.now() + 165000;
    var waited = 0;
    (function tick() {
      if (running !== operationId) return;
      if (Date.now() > end) { running = ''; submitToken = null; return; }
      if (!onCouponsRoute()) { running = ''; submitToken = null; return; }
      setTimeout(function () {
        if (running !== operationId) return;
        waited += 2;
        var request = nativeFetch
          ? nativeFetch(POLL + '?operation_id=' + encodeURIComponent(operationId), { credentials: 'same-origin' })
          : Promise.reject(new Error('no fetch'));
        request.then(function (response) {
          if (!response.ok) throw new Error('HTTP ' + response.status);
          return response.json();
        }).then(function (data) {
          if (running !== operationId || !onCouponsRoute()) return;
          if (!data) return tick();
          if (data.state === 'code' && data.code) {
            if (applyCode(String(data.code), operationId)) return;
            return tick();  // 输入框可能还没渲染出来，继续等
          }
          if (data.state === 'timeout' || data.state === 'idle' || data.state === 'unsupported') {
            if (running !== operationId) return;
            toast(data.state === 'unsupported' ? '该号不在猫池，请手动填写验证码。'
              : '猫池没读到这条短信，请手动填写验证码，或稍后重新获取。');
            running = '';
            return;
          }
          if (waited % 10 === 0) toast('正在从猫池读取验证码…（已等 ' + waited + ' 秒）');
          tick();
        }).catch(function () { tick(); });
      }, 2000);
    })();
  }

  function lookup(body) {
    var operationId = '';
    try {
      operationId = (JSON.parse(body || '{}') || {}).operation_id || '';
    } catch (error) { operationId = ''; }
    if (operationId && onCouponsRoute()) poll(operationId);
  }

  function isSmsSend(url) {
    if (typeof url !== 'string') return false;
    var path = url.split('?')[0];
    return path === SEND || path.slice(-SEND.length) === SEND;
  }

  if (nativeFetch) {
    window.fetch = function (input, init) {
      try {
        var url = typeof input === 'string' ? input : (input && input.url) || '';
        var method = (init && init.method) || (input && input.method) || 'GET';
        var headers = init && init.headers;
        var autoFlow = false;
        try {
          autoFlow = !!(headers && (
            (typeof headers.get === 'function' && headers.get('X-Lingxi-Auto-Redeem') === '1')
            || headers['X-Lingxi-Auto-Redeem'] === '1' || headers['x-lingxi-auto-redeem'] === '1'));
        } catch (error) { autoFlow = false; }
        if (!autoFlow && isSmsSend(url) && String(method).toUpperCase() === 'POST') {
          lookup(typeof (init && init.body) === 'string' ? init.body : '');
        }
      } catch (error) { /* 观察失败不影响原请求 */ }
      return nativeFetch(input, init);
    };
  }

  var openXhr = XMLHttpRequest.prototype.open;
  var sendXhr = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function (method, url) {
    try { this.__couponUrl = url; this.__couponMethod = method; } catch (error) { /* ignore */ }
    return openXhr.apply(this, arguments);
  };
  XMLHttpRequest.prototype.send = function (body) {
    try {
      if (isSmsSend(this.__couponUrl) && String(this.__couponMethod || 'POST').toUpperCase() !== 'GET') {
        lookup(typeof body === 'string' ? body : '');
      }
    } catch (error) { /* ignore */ }
    return sendXhr.apply(this, arguments);
  };
})();
