"""Extract the phone device identity from a browser HAR capture."""
from __future__ import annotations

import base64
import json
import re
from urllib.parse import parse_qsl, urlsplit

from .login import IV, IV_14, REQUEST_KEY, REQUEST_KEY_14, aes_decrypt

_PHONE_RE = re.compile(r'1[3-9]\d{9}\Z')
_AUTO_LOGIN_SUFFIX = '/autologin'


def _request_body(post_data) -> dict:
    if not isinstance(post_data, dict):
        return {}
    text = post_data.get('text')
    if isinstance(text, str) and text:
        if str(post_data.get('encoding') or '').lower() == 'base64':
            try:
                text = base64.b64decode(text).decode('utf-8')
            except (ValueError, UnicodeDecodeError):
                return {}
        try:
            value = json.loads(text)
        except ValueError:
            value = None
        if isinstance(value, dict):
            return value
        if '=' in text:
            return dict(parse_qsl(text, keep_blank_values=True))
        return {}
    params = post_data.get('params')
    if isinstance(params, list):
        value = {}
        for item in params:
            if isinstance(item, dict) and item.get('name'):
                value[str(item['name'])] = '' if item.get('value') is None else str(item['value'])
        return value
    return {}


def _decrypt_body(post_data) -> dict:
    """Decrypt the x-qen=14 request envelope used by newer APP captures."""
    if not isinstance(post_data, dict):
        return {}
    text = post_data.get('text')
    if not isinstance(text, str) or not text.strip():
        return {}
    for key, iv in ((REQUEST_KEY_14, IV_14), (REQUEST_KEY, IV)):
        try:
            value = json.loads(aes_decrypt(text.strip(), key, iv))
        except Exception:
            continue
        if isinstance(value, dict):
            return value
    return {}


def _extract_candidate(body: dict):
    template = body.get('template')
    template = template if isinstance(template, dict) else body
    xk = body.get('xk') or template.get('xk')
    if not isinstance(xk, str) or not xk.strip():
        return None
    return template, xk.strip()


def _phone_from(value: dict) -> str:
    for key in ('phone', 'tel', 'cellNum'):
        candidate = value.get(key)
        if isinstance(candidate, str) and _PHONE_RE.match(candidate.strip()):
            return candidate.strip()
    return ''


def parse_har_device(har: dict) -> dict:
    """Return a device profile from the newest autoLogin request in a HAR."""
    log = har.get('log') if isinstance(har, dict) else None
    entries = log.get('entries') if isinstance(log, dict) else None
    if not isinstance(entries, list):
        raise ValueError('不是有效的 HAR 文件：缺少 log.entries。')
    auto_login = []
    encrypted = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        request = entry.get('request')
        if not isinstance(request, dict):
            continue
        if str(request.get('method') or 'GET').upper() != 'POST':
            continue
        url = str(request.get('url') or '')
        is_auto_login = urlsplit(url).path.rstrip('/').lower().endswith(_AUTO_LOGIN_SUFFIX)
        post_data = request.get('postData')
        body = _request_body(post_data)
        candidate = _extract_candidate(body) if body else None
        if candidate is None:
            body = _decrypt_body(post_data)
            candidate = _extract_candidate(body) if body else None
        if candidate is None:
            continue
        template, xk = candidate
        found = (str(entry.get('startedDateTime') or ''), url, template, xk)
        (auto_login if is_auto_login else encrypted).append(found)
    found = auto_login or encrypted
    if not found:
        raise ValueError('HAR 里没有找到含 xk 的登录或设备请求（autoLogin 或新版加密登录包），请抓手机 APP 的登录请求再导出。')
    found.sort(key=lambda item: item[0])
    _, url, template, xk = found[-1]
    phone = _phone_from(template)
    if not phone:
        for _, _, prior, _ in reversed(found):
            phone = _phone_from(prior)
            if phone:
                break
    return {'phone': phone, 'url': url, 'xk': xk, 'template': template}
