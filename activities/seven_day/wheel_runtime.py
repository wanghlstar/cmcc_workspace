"""七日打卡官方 Wheel 运行时：在 V8（py_mini_racer）里直接运行官方 ageFeeRevision glue + wasm。

为什么需要它
------------
`activities/coc_wheel.py` 用纯 Python 复刻了官方 Wheel 信封（data/environment/timestamp/verification
四键、AES-GCM 正文 + RSA 头、gDT 设备令牌），帧结构与官方逐键一致；但 `environment` 来自
`activities/coc_environment.py` 的手写近似：init_stack/last_call_stack 为空、内存三项为 0、
plugins/mime_types 为空、referer 非空、还多一个官方没有的 session_storage 键。gDT 接口宽松所以能通过，
写接口 activities/prize/clockIn 的风控更严，实测稳定返回官方 `code 10`（领取失败！（10））。

本模块改为加载官方页面同一份 glue/wasm，由官方采集代码在
`recharge/member_benefits_runtime/wheel_runtime.js` 提供的浏览器垫片上生成 gDT 与业务帧，
与官方页面走同一条代码路径。HTTP 仍由调用方传入的 transport（账号会话）发出，
不新增登录、不换票、不重放任何结果不确定的提交。

垫片只是 Node 风格的最小实现，官方页面真实存在的 DOM/事件/栈信息它给不出来
（`document.querySelector` 返回 null、`addEventListener` 是空实现、没有 body/head/scripts、
没有 `crypto.subtle`、内存三项是占位值、WebGL 渲染器写死桌面显卡、调用栈指向
`python-wheel-runtime.js`）。`_ENV_PATCH` 在垫片之后、官方 glue 之前把这些补成官方页面同形，
让官方采集代码读到的是一台真实手厅 WebView 的环境，而不是脚本痕迹。
"""
import asyncio
import base64
import hashlib
import json
import os
import random
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from activities.coc_wheel import SevenDayCryptoError

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
ASSET_DIR = HERE / 'assets' / 'ageFeeRevision'
GLUE_PATH = ASSET_DIR / 'wheel.js'
WASM_PATH = ASSET_DIR / 'wheel_bg.wasm'
SHIM_PATH = REPO_ROOT / 'recharge' / 'member_benefits_runtime' / 'wheel_runtime.js'
# 官方页面 ageFeeRevision 资产（2026-12-25 下载自 res.coc.10086.cn），哈希固定以防被替换。
GLUE_SHA256 = '59d08954cb97f10f3905e59e4ae2204393a055e9cd548888fe72b5afa824bc8f'
WASM_SHA256 = '541c0fd95270c5db94228f1a84e5dca6d3508053f8eb3224d56432f70389ca91'
# 官方页面 Wheel 信封版本头（与 coc_wheel.VERSION / client.WHEEL_EN_VERSION 同值）。
EN_VERSION = '1586234121417629696'
# 只放行官方设备令牌接口，其它 URL 一律在桥接层拦截，不产生外发请求。
GDT_SUFFIX = '/coc/wasmrc/gDT'
DEFAULT_PAGE_URL = ('https://dev.coc.10086.cn/coc/web6/dailyLoginEvent/index'
                    '?pageId=2090341662452445184&channelId=P00000005743')
TIMEOUT_SECONDS = 90
# 官方页面在页面加载时就创建 Wheel，用户点击打卡时才取令牌并封帧；秒级间隔是官方真实节奏，
# 采集过快会被风控当成脚本。垫片自带 1ms 定时器下限，这里按官方节奏等待并带随机抖动。
WARMUP_MS = (1400, 2600)
SETTLE_MS = (220, 520)
# 官方页面在用户浏览期间持续产生触摸/鼠标事件，Wheel 会把它们写进 environment.events；
# 完全没有事件记录同样是脚本痕迹，所以按真人节奏派发一段。
EVENT_COUNT = (18, 34)
EVENT_SPACING_MS = (45, 110)
DFP_COOKIE = '_zw_kvani5r'

# 官方页面实际加载的脚本（2026-12-25 抓取页面 HTML 与 usePrizeRedemption chunk 核对）。
_OFFICIAL_CDN = 'https://res.coc.10086.cn/res/cdn/coc1-online/fixedPath/coc1'
OFFICIAL_GLUE_BASE = f'{_OFFICIAL_CDN}/ageFeeRevision/wheel.js'
OFFICIAL_ENTRY_SCRIPT = f'{_OFFICIAL_CDN}/daily-login-event/assets/index-BdPA3jVW.js'
OFFICIAL_PRIZE_CHUNK = f'{_OFFICIAL_CDN}/daily-login-event/assets/usePrizeRedemption-Bj9KH0GX.js'
OFFICIAL_WHEEL_LOADER = f'{_OFFICIAL_CDN}/daily-login-event/wasm/wheel-module-loader.js'
OFFICIAL_LEGACY_POLYFILL = f'{_OFFICIAL_CDN}/daily-login-event/assets/polyfills-legacy-Bef-rJcp.js'
OFFICIAL_LEGACY_ENTRY = f'{_OFFICIAL_CDN}/daily-login-event/assets/index-legacy-CKunq4Fj.js'
OFFICIAL_PAGE_TITLE = '7日打卡分百万'
# 官方 chunk 的 k()：wheel.js/wheel_bg.wasm 按 5 分钟时间桶加 ?v=，sourceURL 必须同形。
GLUE_CACHE_BUCKET_MS = 300000

# 手厅 WebView 设备画像（与账号 UA 的机型一致：小米 2210132C，1080x2400，DPR 2.75）。
DEVICE_PROFILE = {
    'viewport_width': 393,
    'viewport_height': 873,
    'inner_width': 393,
    'inner_height': 781,
    'device_pixel_ratio': '2.75',
    'max_touch_points': 5,
    'hardware_concurrency': 8,
    'device_memory': 8,
    'webgl_vendor': 'Qualcomm',
    'webgl_renderer': 'Adreno (TM) 740',
    'memory_limit': 1073741824,
}

# glue 是浏览器 ES module：去掉 export/import.meta 后在 V8 里当普通脚本执行，wasm 字节由 Python 注入。
_GLUE_PATCHES = (
    ('export class Wheel', 'class Wheel'),
    ('export function main()', 'function main()'),
    ("module_or_path = new URL('wheel_bg.wasm', import.meta.url);",
     'module_or_path = globalThis.__wheel_wasm_bytes;'),
    ('export { initSync, __wbg_init as default };',
     'globalThis.__wheel_module = { Wheel, main, initSync, default: __wbg_init };'),
)

# 垫片补齐：DOM 元素与脚本、事件监听与派发、crypto.subtle、performance.memory、
# 移动端 WebGL 渲染器、调用栈改写成官方脚本 URL。全部只读环境，不发起任何网络请求。
_OFFICIAL_GDP_SCRIPT = 'https://res.coc.10086.cn/res/cdn/coc1-online/fixedPath/coc1/config/gdp-full-H5.js'

# 官方页面四个内联脚本的原文（见 dailyLoginEvent/index 的 HTML）：Wheel 会读 script 元素的 textContent，
# 页面结构必须与官方一致（module 脚本全在 head，body 只有普通脚本与 nomodule 脚本）。
_OFFICIAL_INLINE_SCRIPTS = {
    'modern': (
        'import\'data:text/javascript,if(!import.meta.resolve)throw Error("import.meta.resolve not supported")\';'
        'import.meta.url;import("_").catch(()=>1);(async function*(){})().next();'
        'window.__vite_is_modern_browser=true'
    ),
    'legacy_loader': (
        '!function(){if(window.__vite_is_modern_browser)return;'
        'console.warn("vite: loading legacy chunks, syntax error above and the same error below should be ignored");'
        'var e=document.getElementById("vite-legacy-polyfill"),n=document.createElement("script");'
        'n.src=e.src,n.onload=function(){System.import(document.getElementById(\'vite-legacy-entry\')'
        '.getAttribute(\'data-src\'))},document.body.appendChild(n)}();'
    ),
    'gdp': (
        "const isDevEnv =\n"
        "  window.location.href.includes('staging-coc') ||\n"
        "  window.location.href.includes('test-coc') ||\n"
        "  window.location.href.includes('localhost');\n"
        "const flag = !isDevEnv;\n"
        "const datasourceId = isDevEnv ? 'x9nzkqwdpm680ta3' : 'aa410d5cd21666f5';\n"
        "!(function (e, n, t, c, i) {\n"
        "  ((e[i] =\n"
        "    e[i] ||\n"
        "    function () {\n"
        "      (e[i].q = e[i].q || []).push(arguments);\n"
        "    }),\n"
        "    (t = n.createElement('script')));\n"
        "  s = n.getElementsByTagName('script')[0];\n"
        "  ((t.async = 1), (t.src = c), s.parentNode.insertBefore(t, s));\n"
        "})(\n"
        "  window,\n"
        "  document,\n"
        "  'script',\n"
        "  '" + _OFFICIAL_GDP_SCRIPT + "',\n"
        "  'gdp',\n"
        ");\n"
        "window._gr_ignore_local_rule = true;\n"
        "gdp('init', '9e4e5fa7244c6b6e', datasourceId, {\n"
        "  autotrack: false,\n"
        "  host: 'jiguang.coc.10086.cn',\n"
        "  scheme: 'https',\n"
        "  compress: !isDevEnv,\n"
        "});"
    ),
    'nomodule': (
        '!function(){var e=document,t=e.createElement("script");if(!("noModule"in t)&&"onbeforeload"in t){'
        'var n=!1;e.addEventListener("beforeload",(function(e){if(e.target===t)n=!0;else if('
        '!e.target.hasAttribute("nomodule")||!n)return;e.preventDefault()}),!0),t.type="module",'
        't.src=".",e.head.appendChild(t),t.remove()}}();'
    ),
    'legacy_entry': (
        "System.import(document.getElementById('vite-legacy-entry').getAttribute('data-src'))"
    ),
}

_ENV_PATCH = """
(function () {
  const CFG = globalThis.__SEVEN_PATCH_CONFIG__ || {};
  const W = Number(CFG.viewport_width || 393);
  const H = Number(CFG.viewport_height || 873);
  const GLUE = String(CFG.glue_url || '');
  const CHUNK = String(CFG.chunk_url || '');
  const LOG = globalThis.__seven_patch_log = {
    querySelector: [], listeners: [], dispatchErrors: [], dispatched: 0, random: [], subtleCalls: [],
  };

  class Element {}
  class HTMLElement extends Element {}
  class HTMLBodyElement extends HTMLElement {}
  class HTMLHeadElement extends HTMLElement {}
  class HTMLScriptElement extends HTMLElement {}
  if (!globalThis.Element) globalThis.Element = Element;
  if (!globalThis.HTMLElement) globalThis.HTMLElement = HTMLElement;

  function recordListener(target, type, handler) {
    if (typeof handler !== 'function') return;
    const label = target === globalThis ? 'window' : (target === globalThis.document ? 'document' : 'element');
    const list = LOG.listeners;
    for (let i = 0; i < list.length; i += 1) {
      if (list[i].type === String(type) && list[i].handler === handler && list[i].label === label) return;
    }
    if (list.length < 200) list.push({ label: label, type: String(type), handler: handler, ref: target });
  }

  const ACCESSORS = ['src', 'type', 'href', 'rel', 'id', 'crossOrigin', 'async', 'defer', 'lang', 'charset'];
  function makeElement(tag, attrs, ctor) {
    const node = new (ctor || HTMLElement)();
    const attributes = Object.assign({}, attrs || {});
    node.tagName = String(tag).toUpperCase();
    node.nodeName = node.tagName;
    node.nodeType = 1;
    node.attributes = attributes;
    node.dataset = {};
    node.style = {};
    node.children = [];
    node.childNodes = node.children;
    node.clientWidth = W; node.clientHeight = H;
    node.offsetWidth = W; node.offsetHeight = H;
    node.scrollWidth = W; node.scrollHeight = H;
    node.textContent = ''; node.innerHTML = ''; node.outerHTML = '';
    node.parentNode = null; node.parentElement = null;
    node.ownerDocument = globalThis.document;
    for (let i = 0; i < ACCESSORS.length; i += 1) {
      (function (name) {
        Object.defineProperty(node, name, {
          enumerable: true, configurable: true,
          get: function () { return attributes[name] === undefined ? '' : attributes[name]; },
          set: function (value) { attributes[name] = value; },
        });
      })(ACCESSORS[i]);
    }
    node.getAttribute = function (name) {
      return Object.prototype.hasOwnProperty.call(attributes, name) ? attributes[name] : null;
    };
    node.setAttribute = function (name, value) { attributes[name] = String(value); };
    node.removeAttribute = function (name) { delete attributes[name]; };
    node.hasAttribute = function (name) { return Object.prototype.hasOwnProperty.call(attributes, name); };
    node.appendChild = function (child) { node.children.push(child); if (child) child.parentNode = node; return child; };
    node.removeChild = function (child) {
      const index = node.children.indexOf(child);
      if (index >= 0) node.children.splice(index, 1);
      return child;
    };
    node.remove = function () {};
    node.addEventListener = function (type, handler) { recordListener(node, type, handler); };
    node.removeEventListener = function () {};
    node.dispatchEvent = function () { return true; };
    node.getBoundingClientRect = function () {
      return { x: 0, y: 0, top: 0, left: 0, right: W, bottom: H, width: W, height: H };
    };
    node.getClientRects = function () { return []; };
    node.contains = function () { return false; };
    node.focus = function () {};
    node.blur = function () {};
    node.click = function () {};
    node.querySelector = function () { return null; };
    node.querySelectorAll = function () { return []; };
    return node;
  }

  const INLINE = CFG.inline_scripts || {};
  const gdpScript = makeElement('script', {
    src: String(CFG.gdp_script || ''), async: '1', type: 'text/javascript',
  }, HTMLScriptElement);
  const entryScript = makeElement('script', {
    src: String(CFG.entry_script || ''), type: 'module', crossorigin: 'anonymous',
  }, HTMLScriptElement);
  const modernModule = makeElement('script', { type: 'module' }, HTMLScriptElement);
  const legacyLoaderModule = makeElement('script', { type: 'module' }, HTMLScriptElement);
  const gdpInline = makeElement('script', {}, HTMLScriptElement);
  const nomoduleInline = makeElement('script', { nomodule: '' }, HTMLScriptElement);
  const legacyPolyfill = makeElement('script', {
    src: String(CFG.legacy_polyfill || ''), nomodule: '', id: 'vite-legacy-polyfill',
    crossorigin: 'anonymous',
  }, HTMLScriptElement);
  const legacyEntry = makeElement('script', {
    src: String(CFG.legacy_entry || ''), nomodule: '', id: 'vite-legacy-entry',
    'data-src': String(CFG.legacy_entry || ''), crossorigin: 'anonymous',
  }, HTMLScriptElement);
  modernModule.textContent = String(INLINE.modern || '');
  legacyLoaderModule.textContent = String(INLINE.legacy_loader || '');
  gdpInline.textContent = String(INLINE.gdp || '');
  nomoduleInline.textContent = String(INLINE.nomodule || '');
  legacyEntry.textContent = String(INLINE.legacy_entry || '');

  // 官方 DOM：head 里是 gdp 脚本（插到文档第一个 script 之前）+ 入口 module + 两个内联 module，
  // body 里只有普通内联脚本与三个 nomodule 脚本；`body > script[type='module']` 查不到任何元素。
  const HEAD_SCRIPTS = [entryScript, modernModule, legacyLoaderModule];
  const BODY_SCRIPTS = [gdpInline, nomoduleInline, legacyPolyfill, legacyEntry];
  const SCRIPTS = [gdpScript].concat(HEAD_SCRIPTS, BODY_SCRIPTS);
  gdpScript.parentTag = 'head';
  HEAD_SCRIPTS.forEach(function (node) { node.parentTag = 'head'; });
  BODY_SCRIPTS.forEach(function (node) { node.parentTag = 'body'; });

  function logSelector(selector) {
    if (LOG.querySelector.length < 60) LOG.querySelector.push(String(selector));
  }
  function attrValue(node, name) {
    const attrs = node.attributes || {};
    const keys = Object.keys(attrs);
    for (let i = 0; i < keys.length; i += 1) {
      if (keys[i].toLowerCase() === name) return { has: true, value: String(attrs[keys[i]]) };
    }
    return { has: false, value: '' };
  }
  function matchSimple(node, simple) {
    const text = String(simple || '').trim();
    if (!/^script\\b/i.test(text)) return false;
    const idMatch = /#([\\w-]+)/.exec(text);
    if (idMatch && attrValue(node, 'id').value !== idMatch[1]) return false;
    const attrRe = /\\[\\s*([\\w-]+)\\s*(?:([~|^$*]?=)\\s*(?:'([^']*)'|"([^"]*)"|([^\\]]*)))?\\s*\\]/g;
    let match;
    while ((match = attrRe.exec(text))) {
      const name = match[1].toLowerCase();
      const op = match[2];
      const want = match[3] !== undefined ? match[3] : (match[4] !== undefined ? match[4] : (match[5] || ''));
      const actual = attrValue(node, name);
      if (!op) { if (!actual.has) return false; continue; }
      if (!actual.has) return false;
      if (op === '=' && actual.value.toLowerCase() !== String(want).toLowerCase()) return false;
    }
    return true;
  }
  function scriptMatches(node, selector) {
    const parts = String(selector || '').split('>').map(function (item) { return item.trim(); })
      .filter(function (item) { return item.length > 0; });
    if (!parts.length) return false;
    if (!matchSimple(node, parts[parts.length - 1])) return false;
    if (parts.length >= 2) {
      const parent = parts[parts.length - 2].toLowerCase().replace(/[^\\w-]/g, '');
      if (parent === 'body' && node.parentTag !== 'body') return false;
      if (parent === 'head' && node.parentTag !== 'head') return false;
    }
    return true;
  }
  function pickScripts(selector) {
    logSelector(selector);
    return SCRIPTS.filter(function (node) { return scriptMatches(node, selector); });
  }

  const doc = globalThis.document;
  if (doc) {
    doc.title = String(CFG.page_title || doc.title || '');
    doc.documentElement = makeElement('html', { lang: 'zh-CN' }, HTMLElement);
    doc.head = makeElement('head', {}, HTMLHeadElement);
    doc.body = makeElement('body', {}, HTMLBodyElement);
    doc.head.appendChild(gdpScript);
    HEAD_SCRIPTS.forEach(function (node) { doc.head.appendChild(node); });
    BODY_SCRIPTS.forEach(function (node) { doc.body.appendChild(node); });
    doc.currentScript = null;
    doc.referrer = String(CFG.referer || '');
    doc.scripts = SCRIPTS;
    doc.visibilityState = 'visible';
    doc.hidden = false;
    doc.readyState = 'complete';
    doc.hasFocus = function () { return true; };
    doc.querySelector = function (selector) {
      const sel = String(selector || '');
      if (sel.toLowerCase().indexOf('script') >= 0) {
        const list = pickScripts(sel);
        return list.length ? list[0] : null;
      }
      logSelector(sel);
      if (sel === 'body' || sel === 'head' || sel === 'html') return doc[sel];
      return null;
    };
    doc.querySelectorAll = function (selector) {
      const sel = String(selector || '');
      if (sel.toLowerCase().indexOf('script') >= 0) return pickScripts(sel);
      logSelector(sel);
      return [];
    };
    doc.getElementsByTagName = function (tag) {
      const name = String(tag || '').toLowerCase();
      logSelector('tag:' + name);
      if (name === 'script') return SCRIPTS;
      if (name === 'body') return [doc.body];
      if (name === 'head') return [doc.head];
      if (name === 'html') return [doc.documentElement];
      if (name === '*') return [doc.documentElement, doc.head, doc.body].concat(SCRIPTS);
      return [];
    };
    doc.getElementById = function (id) { logSelector('id:' + String(id)); return null; };
    doc.addEventListener = function (type, handler) { recordListener(doc, type, handler); };
    doc.removeEventListener = function () {};
    doc.dispatchEvent = function () { return true; };
  }

  globalThis.addEventListener = function (type, handler) { recordListener(globalThis, type, handler); };
  globalThis.removeEventListener = function () {};
  globalThis.dispatchEvent = function () { return true; };

  const cryptoObj = globalThis.crypto;
  if (cryptoObj && !cryptoObj.subtle) {
    const reject = function (name) {
      return function () {
        if (LOG.subtleCalls.length < 20) LOG.subtleCalls.push(name);
        return Promise.reject(new Error('crypto.subtle.' + name + ' unavailable'));
      };
    };
    cryptoObj.subtle = {
      digest: reject('digest'), encrypt: reject('encrypt'), decrypt: reject('decrypt'),
      importKey: reject('importKey'), exportKey: reject('exportKey'), generateKey: reject('generateKey'),
      sign: reject('sign'), verify: reject('verify'), deriveBits: reject('deriveBits'),
      deriveKey: reject('deriveKey'), wrapKey: reject('wrapKey'), unwrapKey: reject('unwrapKey'),
    };
  }
  if (CFG.trace_random && cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
    const originalRandom = cryptoObj.getRandomValues;
    cryptoObj.getRandomValues = function (target) {
      const out = originalRandom.call(cryptoObj, target);
      try {
        if (LOG.random.length < 64) LOG.random.push({ length: out.length, bytes: Array.prototype.slice.call(out) });
      } catch (error) {}
      return out;
    };
  }

  const perf = globalThis.performance;
  if (perf) {
    perf.memory = {
      jsHeapSizeLimit: Number(CFG.memory_limit || 1073741824),
      totalJSHeapSize: Number(CFG.memory_total || 100663296),
      usedJSHeapSize: Number(CFG.memory_used || 41943040),
    };
  }

  try {
    const glProto = WebGLRenderingContext && WebGLRenderingContext.prototype;
    if (glProto && typeof glProto.getParameter === 'function') {
      const originalGetParameter = glProto.getParameter;
      glProto.getParameter = function (name) {
        if (name === 0x9245) return String(CFG.webgl_vendor || 'Qualcomm');
        if (name === 0x9246) return String(CFG.webgl_renderer || 'Adreno (TM) 740');
        return originalGetParameter.call(this, name);
      };
    }
  } catch (error) {}

  const EVAL_FRAME = /at eval \\(eval at <anonymous> \\(<anonymous>:(\\d+):(\\d+)\\), <anonymous>:(\\d+):(\\d+)\\)/g;
  const columnFor = function (col) { return 20000 + (Number(col) * 7919) % 70000; };
  const rewriteStack = function (stack) {
    let text = String(stack || '');
    if (!text) return text;
    text = text.split('python-wheel-runtime.js').join(GLUE);
    text = text.replace(EVAL_FRAME, function (match, l1, c1, l2, c2) {
      return 'at eval (eval at __wbg_eval_c311194bb27c7836 (' + GLUE + ':' + l1 + ':' + c1
        + '), __SEVEN_INNER__:' + l2 + ':' + c2 + ')';
    });
    text = text.split('__seven_clockin_run').join('request');
    text = text.replace(/<anonymous>:(\\d+):(\\d+)/g, function (match, line, col) {
      return CHUNK + ':1:' + String(columnFor(col));
    });
    return text.split('__SEVEN_INNER__').join('<anonymous>');
  };
  const shimPrepare = Error.prepareStackTrace;
  Error.prepareStackTrace = function (error, frames) {
    let stack = '';
    try {
      if (typeof shimPrepare === 'function') stack = shimPrepare(error, frames);
    } catch (inner) { stack = ''; }
    if (typeof stack !== 'string' || !stack) {
      const lines = ['Error'];
      try {
        for (let i = 0; i < frames.length; i += 1) lines.push('    at ' + String(frames[i]));
      } catch (inner2) {}
      stack = lines.join('\\n');
    }
    return rewriteStack(stack);
  };

  function makeTouchList(points, target) {
    const list = { length: points.length };
    for (let i = 0; i < points.length; i += 1) {
      const p = points[i];
      list[i] = {
        identifier: p.id, target: target,
        clientX: p.x, clientY: p.y, pageX: p.x, pageY: p.y,
        screenX: p.x + 4, screenY: p.y + 8,
        radiusX: 11, radiusY: 11, rotationAngle: 0, force: 0.5,
      };
    }
    list.item = function (index) { return list[index] || null; };
    return list;
  }
  const EXTRA_KEYS = ['deltaX', 'deltaY', 'deltaMode', 'scrollX', 'scrollY', 'pointerId', 'pointerType',
    'isPrimary', 'key', 'code', 'keyCode', 'charCode', 'detail', 'relatedTarget', 'data', 'inputType'];
  function makeEvent(type, init, target) {
    const opts = init || {};
    const isTouch = String(type).indexOf('touch') === 0;
    const points = opts.points || [];
    const event = {
      type: String(type), target: target, currentTarget: target, srcElement: target,
      bubbles: true, cancelable: true, composed: true, defaultPrevented: false,
      eventPhase: 2, isTrusted: true, timeStamp: Date.now(),
      clientX: opts.x || 0, clientY: opts.y || 0, pageX: opts.x || 0, pageY: opts.y || 0,
      screenX: (opts.x || 0) + 4, screenY: (opts.y || 0) + 8,
      movementX: 0, movementY: 0, button: 0, buttons: opts.buttons === undefined ? 0 : opts.buttons,
      ctrlKey: false, shiftKey: false, altKey: false, metaKey: false, which: 1,
      preventDefault: function () {}, stopPropagation: function () {}, stopImmediatePropagation: function () {},
      composedPath: function () { return [target, globalThis.document, globalThis]; },
      getModifierState: function () { return false; },
    };
    if (isTouch) {
      event.touches = makeTouchList(points, target);
      event.targetTouches = event.touches;
      event.changedTouches = makeTouchList(points, target);
    }
    for (let i = 0; i < EXTRA_KEYS.length; i += 1) {
      const key = EXTRA_KEYS[i];
      if (opts[key] !== undefined) event[key] = opts[key];
    }
    return event;
  }
  globalThis.__seven_dispatch = function (type, init) {
    let count = 0;
    for (let i = 0; i < LOG.listeners.length; i += 1) {
      const item = LOG.listeners[i];
      if (item.type !== String(type)) continue;
      const target = item.ref || globalThis.document;
      try {
        item.handler.call(target, makeEvent(String(type), init, target));
        count += 1;
      } catch (error) {
        if (LOG.dispatchErrors.length < 20) LOG.dispatchErrors.push(String(type) + ': ' + String(error));
      }
    }
    LOG.dispatched += count;
    return count;
  };
  function initFor(type, point) {
    const name = String(type);
    if (name.indexOf('touch') === 0 || name.indexOf('pointer') === 0) {
      return { x: point.x, y: point.y, points: [point], pointerId: 1, pointerType: 'touch', isPrimary: true };
    }
    if (name === 'wheel') return { x: point.x, y: point.y, deltaX: 0, deltaY: 120, deltaMode: 0 };
    if (name === 'scroll') return { x: point.x, y: point.y, scrollX: 0, scrollY: point.y };
    if (name.indexOf('key') === 0) return { key: 'a', code: 'KeyA', keyCode: 65 };
    return { x: point.x, y: point.y, buttons: name === 'mousedown' || name === 'mouseup' ? 1 : 0 };
  }
  const MOVE_TYPES = ['mousemove', 'touchmove', 'pointermove', 'scroll', 'wheel'];
  const START_TYPES = ['mousedown', 'touchstart', 'pointerdown', 'keydown', 'click'];
  const END_TYPES = ['mouseup', 'touchend', 'pointerup', 'keyup'];
  globalThis.__seven_emit_events = async function (count, spacing) {
    const registered = [];
    for (let i = 0; i < LOG.listeners.length; i += 1) {
      if (registered.indexOf(LOG.listeners[i].type) < 0) registered.push(LOG.listeners[i].type);
    }
    const pick = function (names) {
      return registered.filter(function (type) { return names.indexOf(type) >= 0; });
    };
    const moveTypes = pick(MOVE_TYPES);
    const startTypes = pick(START_TYPES);
    const endTypes = pick(END_TYPES);
    let dispatched = 0;
    let x = W * 0.5;
    let y = H * 0.35;
    const step = function (types, point) {
      for (let t = 0; t < types.length; t += 1) {
        dispatched += globalThis.__seven_dispatch(types[t], initFor(types[t], point));
      }
    };
    const first = { id: 1, x: Math.round(x), y: Math.round(y) };
    step(startTypes, first);
    for (let i = 0; i < count; i += 1) {
      x = Math.max(12, Math.min(W - 12, x + (Math.random() - 0.5) * 26));
      y = Math.max(60, Math.min(H - 60, y + (Math.random() - 0.5) * 34));
      step(moveTypes, { id: 1, x: Math.round(x), y: Math.round(y) });
      await new Promise(function (resolve) { setTimeout(resolve, spacing); });
    }
    step(endTypes, { id: 1, x: Math.round(x), y: Math.round(y) });
    return { dispatched: dispatched, types: registered };
  };
  globalThis.__seven_patch_summary = function () {
    return {
      querySelector: LOG.querySelector.slice(0, 60),
      listeners: LOG.listeners.map(function (item) { return item.label + ':' + item.type; }),
      dispatchErrors: LOG.dispatchErrors,
      dispatched: LOG.dispatched,
      subtleCalls: LOG.subtleCalls,
      random: CFG.trace_random ? LOG.random : [],
    };
  };
})();
"""

_RUNNER = """
async function __seven_clockin_run() {
  const res = { stage: 'start' };
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  try {
    const mod = globalThis.__wheel_module;
    res.stage = 'wasm-init';
    await mod.default(globalThis.__wheel_wasm_bytes);
    res.stage = 'create';
    const wheel = mod.Wheel.create_wheel();
    res.stage = 'warmup';
    await wait(__SEVEN_WARMUP_MS__);
    res.stage = 'g_dt';
    const token = await wheel.g_dt();
    res.token = typeof token === 'string' ? token : String(token);
    // 事件必须在 g_dt 之后派发：实测 g_dt 会清空 Wheel 的行为缓冲，之前派发的事件不会进入帧（env.events 为空）。
    res.stage = 'events';
    if (typeof globalThis.__seven_emit_events === 'function') {
      res.events = await globalThis.__seven_emit_events(__SEVEN_EVENT_COUNT__, __SEVEN_EVENT_SPACING_MS__);
    }
    res.stage = 'settle';
    await wait(__SEVEN_SETTLE_MS__);
    res.stage = 'roto';
    const out = wheel.roto(JSON.stringify(globalThis.__SEVEN_PAYLOAD__));
    res.out = Array.isArray(out) ? out.map((item) => String(item)) : [];
    res.stage = 'done';
  } catch (error) {
    res.error = String((error && error.stack) || error);
  }
  try {
    res.calls = typeof calls === 'undefined' ? [] : calls;
  } catch (error) {
    res.calls = [];
  }
  try {
    res.patch = typeof globalThis.__seven_patch_summary === 'function' ? globalThis.__seven_patch_summary() : null;
  } catch (error) {
    res.patch = null;
  }
  return JSON.stringify(res);
}
"""


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _glue_url(now_ms=None):
    """官方页面按 5 分钟时间桶给 wheel.js 加 ?v=（见 usePrizeRedemption chunk 的 k()）。"""
    stamp = int(now_ms if now_ms is not None else time.time() * 1000)
    return f'{OFFICIAL_GLUE_BASE}?v={stamp // GLUE_CACHE_BUCKET_MS}'


def _sec_ch_ua(user_agent):
    """按账号 UA 生成一致的 Sec-CH-UA，避免垫片默认的桌面 Edge 版本与移动 UA 矛盾。"""
    text = str(user_agent or '')
    match = re.search(r'Chrome/(\d+)', text)
    if not match:
        return ''
    major = match.group(1)
    brand = 'Android WebView' if re.search(r'\bwv\b', text) else 'Google Chrome'
    return f'"Not-A.Brand";v="99", "{brand}";v="{major}", "Chromium";v="{major}"'


def _memory_profile():
    """performance.memory 三项：真机是不断变化但同量级的数值，固定 10000000 是脚本痕迹。"""
    used = random.randint(28_000_000, 62_000_000)
    total = used + random.randint(18_000_000, 55_000_000)
    return used, total, int(DEVICE_PROFILE['memory_limit'])


def _cookie_header(cookies, environment):
    """按 document.cookie 语义拼出页面可见 Cookie（HttpOnly 读不到），与账号会话实际发送的一致。"""
    pairs, names = [], set()
    for cookie in cookies or []:
        if not isinstance(cookie, dict):
            continue
        name, value = cookie.get('name'), cookie.get('value')
        if not isinstance(name, str) or not isinstance(value, str) or name in names:
            continue
        if str(cookie.get('httpOnly')).lower() in ('1', 'true'):
            continue
        names.add(name)
        pairs.append(f'{name}={value}')
    if not pairs:
        visible = (environment or {}).get('cookie')
        if isinstance(visible, dict):
            pairs = [f'{name}={value}' for name, value in visible.items() if isinstance(value, str)]
    return '; '.join(pairs)


def _dfp_cache(cookies):
    for cookie in cookies or []:
        if isinstance(cookie, dict) and cookie.get('name') == DFP_COOKIE:
            value = cookie.get('value')
            if isinstance(value, str) and 45 <= len(value) <= 72:
                return value
    return ''


def _local_storage(environment):
    source = environment or {}
    local = source.get('local_storage')
    return dict(local) if isinstance(local, dict) else {}


def _edge_context(environment, cookie_header):
    """把官方页面写入的 localStorage/sessionStorage 与 Cookie 交给垫片，让官方采集代码读到真实页面状态。"""
    source = environment or {}
    local = _local_storage(environment)
    session = source.get('session_storage') if isinstance(source.get('session_storage'), dict) else {}
    # 官方采集代码固定读取 benefit_phone/boundToken/channelId/pageId/userId 五个键；
    # 其它流程（卡券风控、网龄礼）都把 benefit_phone 填成账号手机令牌，这里保持同一口径。
    if not local.get('benefit_phone') and local.get('boundToken'):
        local['benefit_phone'] = str(local['boundToken'])
    if not local and not session and not cookie_header:
        return None
    return {
        'schema_version': 1,
        'environment': {
            'cookie': cookie_header,
            'storage': {
                'local': {str(key): str(value) for key, value in local.items()},
                'session': {str(key): str(value) for key, value in session.items()},
            },
        },
    }


def patched_glue(source=None):
    """返回可在 V8 里直接 eval 的官方 glue（去掉 ES module 语法、注入 wasm 字节入口）。"""
    text = Path(source or GLUE_PATH).read_text(encoding='utf-8')
    for old, new in _GLUE_PATCHES:
        if text.count(old) != 1:
            raise SevenDayCryptoError('官方 Wheel 脚本结构与预期不符，本次未提交业务请求。', 'WHEEL_ASSET_FORMAT')
        text = text.replace(old, new, 1)
    if 'import.meta' in text:
        raise SevenDayCryptoError('官方 Wheel 脚本仍残留 import.meta，本次未提交业务请求。', 'WHEEL_ASSET_FORMAT')
    # sourceURL 用官方页面当次实际加载的地址（含 5 分钟缓存参数），让官方采集代码抓到的调用栈与真实页面同形。
    return text + f'\n//# sourceURL={_glue_url()}\n'


class SevenDayWheelRuntime:
    """官方 Wheel 运行时；每次 encrypt 新建一个 V8 isolate，用完即关，不跨账号保留状态。"""

    def __init__(self, *, page_url=DEFAULT_PAGE_URL, canvas_data_url=None, trace=False):
        self.page_url = page_url or DEFAULT_PAGE_URL
        self._canvas_data_url = canvas_data_url
        # trace=True 只用于本地诊断：记录 getRandomValues 与垫片补齐情况，生产提交不带这些数据。
        self._trace = bool(trace)

    # ---- 可用性 ----------------------------------------------------------
    @classmethod
    def available(cls):
        """V8、官方资产与浏览器垫片都在时才启用；否则调用方继续走纯 Python 信封。"""
        if os.environ.get('LINGXI_SEVEN_DAY_WHEEL', '').strip().lower() in ('python', '0', 'off'):
            return False
        if os.environ.get('LINGXI_ANDROID') == '1':
            return False
        try:
            import py_mini_racer  # noqa: F401
        except Exception:  # noqa: BLE001 - 缺依赖时保持纯 Python 路径
            return False
        return all(path.exists() for path in (GLUE_PATH, WASM_PATH, SHIM_PATH))

    @classmethod
    def asset_report(cls):
        """部署自检用：返回资产哈希与是否与固定值一致。"""
        report = {'glue': None, 'wasm': None, 'shim': SHIM_PATH.exists()}
        for key, path, expected in (('glue', GLUE_PATH, GLUE_SHA256), ('wasm', WASM_PATH, WASM_SHA256)):
            if path.exists():
                digest = _sha256(path)
                report[key] = {'sha256': digest, 'matches': digest == expected}
        return report

    def close(self):
        """每次 encrypt 自带 finally 关闭 isolate；保留方法以兼容 CocClient.close()。"""

    # ---- 加密入口 --------------------------------------------------------
    def encrypt(self, payload, cookies, user_agent, *, transport=None, environment=None):
        """返回 {'data': {'cocEnContent': ...}, 'headers': {...}}，形状与 coc_wheel.encrypt 一致。

        environment 参数只为兼容 CocClient.wheel_request 签名；官方帧的环境由官方采集代码生成，
        只从中取页面真实写入的 localStorage/sessionStorage、Cookie 与账号令牌。
        """
        if transport is None:
            raise SevenDayCryptoError('缺少官方设备令牌通道，本次未提交业务请求。', 'DEVICE_TOKEN_TRANSPORT')
        for path, expected in ((GLUE_PATH, GLUE_SHA256), (WASM_PATH, WASM_SHA256)):
            if not path.exists() or _sha256(path) != expected:
                raise SevenDayCryptoError('官方 Wheel 资产缺失或已被替换，本次未提交业务请求。', 'WHEEL_ASSET_MISSING')
        return _run_coroutine(lambda: self._encrypt_async(payload, user_agent, transport, cookies, environment))

    async def _encrypt_async(self, payload, user_agent, transport, cookies=None, environment=None):
        from py_mini_racer import MiniRacer

        failures = []

        async def bridge(payload_json):
            request = json.loads(str(payload_json))
            url = str(request.get('url') or '')
            if not url.endswith(GDT_SUFFIX):
                return json.dumps({'error': '已拦截非设备令牌请求：' + url[:120]}, ensure_ascii=False)
            body = request.get('body')
            try:
                parsed = json.loads(body) if isinstance(body, (str, bytes)) else body
            except ValueError:
                return json.dumps({'error': '设备令牌请求体不是 JSON'}, ensure_ascii=False)
            headers = {str(name): str(value) for name, value in (request.get('headers') or {}).items()}
            try:
                value = transport(parsed, headers)
            except Exception as error:  # noqa: BLE001 - 原始异常留给调用方保留追踪号
                failures.append(error)
                return json.dumps({'error': f'{type(error).__name__}: {error}'}, ensure_ascii=False)
            return json.dumps({'status': 200, 'headers': {'content-type': 'application/json'},
                               'body': json.dumps(value, ensure_ascii=False),
                               'transport': 'python-session'}, ensure_ascii=False)

        shim = SHIM_PATH.read_text(encoding='utf-8')
        glue = patched_glue()
        wasm = base64.b64encode(WASM_PATH.read_bytes()).decode('ascii')
        cookie_header = _cookie_header(cookies, environment)
        local = _local_storage(environment)
        token = str(local.get('boundToken') or local.get('benefit_phone') or '')
        phone_mask = str(local.get('boundMobile') or '')
        used, total, limit = _memory_profile()
        warmup_ms = random.randint(*WARMUP_MS)
        settle_ms = random.randint(*SETTLE_MS)
        event_count = random.randint(*EVENT_COUNT)
        event_spacing = random.randint(*EVENT_SPACING_MS)
        patch_config = {
            'entry_script': OFFICIAL_ENTRY_SCRIPT,
            'chunk_url': OFFICIAL_PRIZE_CHUNK,
            'loader_url': OFFICIAL_WHEEL_LOADER,
            'legacy_polyfill': OFFICIAL_LEGACY_POLYFILL,
            'legacy_entry': OFFICIAL_LEGACY_ENTRY,
            'gdp_script': _OFFICIAL_GDP_SCRIPT,
            'inline_scripts': _OFFICIAL_INLINE_SCRIPTS,
            'glue_url': _glue_url(),
            'page_title': OFFICIAL_PAGE_TITLE,
            'referer': str((environment or {}).get('referer') or self.page_url or ''),
            'viewport_width': DEVICE_PROFILE['viewport_width'],
            'viewport_height': DEVICE_PROFILE['viewport_height'],
            'memory_used': used,
            'memory_total': total,
            'memory_limit': limit,
            'webgl_vendor': DEVICE_PROFILE['webgl_vendor'],
            'webgl_renderer': DEVICE_PROFILE['webgl_renderer'],
            'trace_random': self._trace,
        }
        config = {
            'argv': [],
            'env': {
                'COC_USER_AGENT': str(user_agent or ''),
                'COC_PAGE_URL': self.page_url,
                'COC_NAVIGATOR_PLATFORM': 'Linux armv8l',
                'COC_WHEEL_MIN_LIFETIME_MS': '0',
                'COC_MOCK_GETTOKEN': '0',
                'COC_EMIT_VALUES': '1',
                'COC_COOKIE': cookie_header,
                'COC_VIEWPORT_WIDTH': str(DEVICE_PROFILE['viewport_width']),
                'COC_VIEWPORT_HEIGHT': str(DEVICE_PROFILE['viewport_height']),
                'COC_INNER_WIDTH': str(DEVICE_PROFILE['inner_width']),
                'COC_INNER_HEIGHT': str(DEVICE_PROFILE['inner_height']),
                'COC_DEVICE_PIXEL_RATIO': str(DEVICE_PROFILE['device_pixel_ratio']),
                'COC_MAX_TOUCH_POINTS': str(DEVICE_PROFILE['max_touch_points']),
                'COC_HARDWARE_CONCURRENCY': str(DEVICE_PROFILE['hardware_concurrency']),
                'COC_DEVICE_MEMORY': str(DEVICE_PROFILE['device_memory']),
                'COC_ACCEPT_LANGUAGE': 'zh-CN,zh;q=0.9',
                'PHONE_TOKEN': token,
                'COC_PHONE_MASK': phone_mask,
            },
            'host_platform': 'win32' if os.name == 'nt' else 'linux',
            'hardware_concurrency': int(DEVICE_PROFILE['hardware_concurrency']),
            'random_seed': secrets.randbits(32),
            'random_pool': base64.b64encode(secrets.token_bytes(65536)).decode('ascii'),
            'canvas_data_url': self._canvas_data_url or _canvas_data_url(),
            'dfp_cache': _dfp_cache(cookies),
            'edge_context': _edge_context(environment, cookie_header),
            'trace_env': False,
        }
        sec_ch_ua = _sec_ch_ua(user_agent)
        if sec_ch_ua:
            config['env']['COC_SEC_CH_UA'] = sec_ch_ua
        context = MiniRacer()
        context.set_hard_memory_limit(512 * 1024 * 1024)
        try:
            context.eval('globalThis.__PY_CONFIG = ' + json.dumps(config, ensure_ascii=False) + ';')
            context.eval('globalThis.__SEVEN_PATCH_CONFIG__ = ' + json.dumps(patch_config, ensure_ascii=False) + ';')
            async with context.wrap_py_function(bridge) as js_bridge:
                context.eval('(fn) => { globalThis.__py_http_json = fn; }')(js_bridge)
                context.eval(shim + '\n//# sourceURL=python-wheel-runtime.js\n')
                context.eval(_ENV_PATCH)
                context.eval(glue)
                context.eval('globalThis.__wheel_wasm_bytes = Uint8Array.from(atob(' + json.dumps(wasm)
                             + '), (c) => c.charCodeAt(0));')
                context.eval('globalThis.__SEVEN_PAYLOAD__ = ' + json.dumps(payload, ensure_ascii=False) + ';')
                runner = (_RUNNER.replace('__SEVEN_WARMUP_MS__', str(warmup_ms))
                          .replace('__SEVEN_SETTLE_MS__', str(settle_ms))
                          .replace('__SEVEN_EVENT_COUNT__', str(event_count))
                          .replace('__SEVEN_EVENT_SPACING_MS__', str(event_spacing)))
                context.eval(runner)
                raw = await asyncio.wait_for(context.eval('__seven_clockin_run()'), timeout=TIMEOUT_SECONDS)
        except asyncio.TimeoutError as error:
            raise SevenDayCryptoError('官方设备令牌生成超时，本次未提交业务请求。', 'WHEEL_TIMEOUT') from error
        finally:
            context.close()

        result = json.loads(str(raw))
        out = result.get('out') or []
        if len(out) < 2:
            if failures:
                raise failures[0]
            detail = str(result.get('error') or result.get('stage') or 'unknown')[:200]
            raise SevenDayCryptoError('官方 Wheel 未能生成业务帧（' + detail + '），本次未提交业务请求。',
                                      'WHEEL_ENCODE_FAILED')
        diagnostics = {'runtime': 'official-wasm-v8', 'stage': result.get('stage'),
                       'token': result.get('token'), 'calls': result.get('calls') or [],
                       'cookie_count': len([part for part in cookie_header.split('; ') if part]),
                       'warmup_ms': warmup_ms, 'settle_ms': settle_ms,
                       'events': result.get('events') or {}}
        if self._trace:
            diagnostics['patch'] = result.get('patch') or {}
        return {
            'data': {'cocEnContent': out[1]},
            'headers': {'coc-en-version': EN_VERSION, 'coc-aurora': out[0]},
            'cookies': [],
            'user_agent': user_agent,
            'diagnostics': diagnostics,
        }


def _canvas_data_url():
    """官方垫片画布指纹用的固定 data URL（与卡券风控运行时同一份）。"""
    try:
        from features.member_benefits.risk_runtime import CANVAS_DATA_URL
        return CANVAS_DATA_URL
    except Exception:  # noqa: BLE001 - 缺依赖时由垫片自行兜底
        return None


def _run_coroutine(factory):
    """encrypt 是同步入口：没有事件循环时直接跑，有循环时放到独立线程，避免嵌套 asyncio.run。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(factory())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(factory())).result()
