"""本活动包自包含的 QWHD DIY 会话基类（不依赖上游仓库或共享活动包）。

保留上游的 appTokenLogin 换票协议；会话复用本项目 CredentialCache 的按账号、按活动域缓存。
只有官方明确拒绝的只读请求才允许恢复一次；写入请求永不自动重放。
"""
from __future__ import annotations

from contextlib import contextmanager
import re
from urllib.parse import urlsplit

from recharge.cmcc import APP_UA
from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException, requests

ORIGIN = 'https://wx.10086.cn'
OFFICIAL_HOSTS = frozenset({'wx.10086.cn', 'clientaccess.10086.cn'})
LOGIN_TEXTS = ('请登录', '登录已失效', '登录失效')
LOGIN_PATH = re.compile(r"var\s+loginPath\s*=\s*['\"]([^'\"]+)['\"]")
PHONE = re.compile(r'^1[3-9]\d{9}$')
SESSION_COOKIE = re.compile(r'(?i)(?:^|;)\s*JSESSIONID=')


from activities.diy.client import DiyError


def official_url(value, source='活动'):
    text = str(value or '')
    parts = urlsplit(text)
    if parts.scheme:
        if (parts.scheme != 'https' or parts.username or parts.password
                or parts.hostname not in OFFICIAL_HOSTS):
            raise DiyError(source + '地址不是官方 HTTPS 页面', 'UNSAFE_URL', 502)
        return text
    return ORIGIN + text


def parse_entry(entry):
    return official_url(entry, '活动入口')


def login_rejected(value):
    if not isinstance(value, dict):
        return False
    code = str(value.get('code'))
    message = str(value.get('msg') or value.get('message') or '')
    return code in ('401', '403') or any(text in message for text in LOGIN_TEXTS)


def read_code(value, *, stage, writing=False):
    if not isinstance(value, dict):
        raise DiyError(stage + '响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=writing)
    code = value.get('code')
    if code in (None, 'SUCCESS', 200):
        return value.get('data')
    message = str(value.get('msg') or value.get('message') or code)
    if login_rejected(value):
        raise DiyError('共享 APP 活动会话已失效，请在账号管理重新登录。',
                       'APP_LOGIN_REQUIRED', 401, uncertain=writing)
    raise DiyError(stage + '未完成：' + message[:80], str(code), 502, uncertain=writing)


class DiyClient:
    """QWHD DIY 公共协议；子类各自声明 scope 并实现业务方法。"""

    scope = 'diy'
    entry = ''
    READ_PREFIXES = ()
    WRITE_PREFIXES = ()

    def __init__(self, credentials_provider, *, session_factory=None, credential_cache=None,
                 write_guard=None):
        self.credentials_provider = credentials_provider
        self.session_factory = session_factory or (lambda: requests.Session(impersonate='chrome'))
        self.credential_cache = credential_cache
        self.write_guard = write_guard

    # ------------------------------------------------------------ 凭据与会话
    def _snapshot(self):
        value = self.credentials_provider() if callable(self.credentials_provider) else None
        cookie = value.get('cookie') if isinstance(value, dict) else None
        phone = value.get('phone') if isinstance(value, dict) else None
        if (not isinstance(cookie, str) or not SESSION_COOKIE.search(cookie)
                or not isinstance(phone, str) or not PHONE.match(phone)):
            raise DiyError('共享 APP 登录不可用，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
        return value

    def _has_pending(self, action):
        return bool(self.write_guard is not None and self.write_guard.pending_action() == action)

    def _follow(self, client, url, source):
        url = official_url(url, source)
        for _ in range(10):
            try:
                response = client.get(url, timeout=(10, 20), allow_redirects=False)
            except RequestException as error:
                raise DiyError('连接' + source + '失败，本次没有自动重试。', 'NETWORK_ERROR', 502) from error
            status = response.status_code
            if status in (301, 302, 303, 307, 308):
                location = response.headers.get('location') if getattr(response, 'headers', None) else ''
                if not location:
                    raise DiyError(source + '跳转缺少地址', 'SSO_REDIRECT', 502)
                url = official_url(location, source)
                continue
            if status != 200:
                raise DiyError(source + '入口 HTTP ' + str(status), 'UPSTREAM_HTTP', 502)
            return response
        raise DiyError(source + '跳转次数过多', 'SSO_REDIRECT', 502)

    def _authenticate(self, client, snapshot, entry):
        entry = parse_entry(entry)
        page = self._follow(client, entry, '活动')
        match = LOGIN_PATH.search(str(getattr(page, 'text', '')))
        if match is None or not match.group(1).startswith('/appTokenLogin?sid='):
            raise DiyError('活动页未返回 APP 登录入口', 'APP_SSO_ENTRY', 502)
        profile = snapshot.get('profile') or {}
        body = {
            'jwtToken': None, 'token': snapshot['cookie'],
            'provinceCode': str(profile.get('provinceCode', '')),
            'cityCode': str(profile.get('cityCode', '')),
            'userCheckId': format(int(snapshot['phone']), 'x'),
            'carrierOperator': str(profile.get('carrierOperator') or '002'),
            'appVersionCode': '12.5.6', 'took': 0,
        }
        try:
            response = client.post(ORIGIN + '/qwhdsso' + match.group(1), json=body,
                                   headers={'Referer': str(getattr(page, 'url', entry))},
                                   timeout=(10, 25), allow_redirects=False)
        except RequestException as error:
            raise DiyError('连接 APP 活动认证服务失败，本次没有自动重试。', 'APP_SSO_NETWORK', 502) from error
        if response.status_code != 200:
            raise DiyError('活动认证 HTTP ' + str(response.status_code), 'APP_SSO_HTTP', 502)
        try:
            payload = response.json()
        except ValueError as error:
            raise DiyError('活动认证响应格式无效', 'APP_SSO_FORMAT', 502) from error
        data = read_code(payload, stage='活动认证')
        url = data.get('url') if isinstance(data, dict) else None
        if not isinstance(url, str) or not url:
            raise DiyError('活动认证响应格式无效', 'APP_SSO_FORMAT', 502)
        self._follow(client, url, '活动换票回调')
        return str(getattr(page, 'url', entry))

    @contextmanager
    def session(self, entry=None):
        entry = parse_entry(entry or self.entry)
        if not feature_running():
            raise DiyError('活动已停止，本次不再执行。', 'STOPPED', 409)
        snapshot = self._snapshot()
        client = self.session_factory()
        client.headers.update({'User-Agent': APP_UA, 'Origin': ORIGIN, 'Referer': entry})
        try:
            if self.credential_cache is None:
                referer = self._authenticate(client, snapshot, entry)
            else:
                self.credential_cache.connect(
                    self.scope, snapshot, client, lambda: self._authenticate(client, snapshot, entry))
                # 复用缓存时只访问一次活动入口以绑定服务端会话，不重新换票。
                page = self._follow(client, entry, '活动')
                referer = str(getattr(page, 'url', entry))
                self.credential_cache.sync(client)
            yield client, referer
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    # ------------------------------------------------------------ 写入账本钩子
    def _begin_write(self, action, detail=None):
        if self.write_guard is not None:
            self.write_guard.begin(action, dict(detail or {}))

    def _confirm_write(self, action):
        if self.write_guard is not None:
            self.write_guard.confirm(action)

    def _reject_write(self, action):
        if self.write_guard is not None:
            self.write_guard.reject(action)

    def _uncertain_write(self, action, error=None):
        if self.write_guard is not None:
            self.write_guard.uncertain(action, str(error or ''))

    def _mark_cache_attempt(self):
        if self.write_guard is not None:
            note = getattr(self.write_guard, 'note_cache_attempt', None)
            if callable(note):
                note()

    def _headers(self, referer):
        return {'accept': '*/*', 'content-type': 'application/json;charset=UTF-8',
                'origin': ORIGIN, 'referer': referer, 'login-check': '1',
                'x-requested-with': 'XMLHttpRequest'}

    def _retry_read(self, client, call, *, writing, recovered):
        """会话被官方明确拒绝时的有界恢复：只对只读请求生效，且只重发一次。"""
        error = DiyError('共享 APP 活动会话已失效，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401,
                         uncertain=writing)
        if (writing or recovered or self.credential_cache is None
                or not getattr(client, '_credential_binding', None)):
            raise error
        if not self.credential_cache.recover(client):
            raise error
        return call(True)

    # ------------------------------------------------------------ 通用请求（福利官 API 使用）
    def _call(self, client, referer, path, *, method='GET', body=None, writing=False, _recovered=False):
        allowed = self.READ_PREFIXES + self.WRITE_PREFIXES
        if not path.startswith(allowed):
            raise ValueError('Unsupported activity endpoint')
        url = ORIGIN + path
        headers = self._headers(referer)
        try:
            if method == 'GET':
                response = client.get(url, headers=headers, timeout=(10, 25))
            else:
                response = client.post(url, json=body or {}, headers=headers, timeout=(10, 25))
        except RequestException as error:
            raise DiyError('连接活动接口失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                           uncertain=writing) from error
        if response.status_code in (401, 403):
            return self._retry_read(
                client,
                lambda flag: self._call(client, referer, path, method=method, body=body,
                                        writing=writing, _recovered=flag),
                writing=writing, recovered=_recovered)
        try:
            value = response.json()
        except ValueError as error:
            raise DiyError('活动接口响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                           uncertain=writing) from error
        if login_rejected(value):
            return self._retry_read(
                client,
                lambda flag: self._call(client, referer, path, method=method, body=body,
                                        writing=writing, _recovered=flag),
                writing=writing, recovered=_recovered)
        return value
