"""One access boundary for the workspace and all mounted business apps."""
from __future__ import annotations

import json
import math
import secrets
import time
from threading import RLock
from urllib.parse import urlencode

from flask import jsonify, make_response, render_template, request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import redirect
from werkzeug.wrappers import Request, Response

from workspace.accounts.storage import LoginStorageError
from workspace.network_access import classify_access_host, is_loopback_peer
from workspace.sms_forwarder import is_public_path
from workspace.ui_assets import access_public_assets, render_ui_page

COOKIE_NAME = 'workspace_access'
SESSION_SECONDS = 7 * 24 * 3600
RETRY_SECONDS = (5, 10, 30, 60, 120, 180, 300)


class AccessError(Exception):
    def __init__(self, message, *, status=400, code='ACCESS_INVALID', retry_after=0):
        super().__init__(message)
        self.status, self.code, self.retry_after = status, code, retry_after


class AccessSecurity:
    def __init__(self, storage=None, *, now=None):
        self.storage, self.now, self.lock = storage, now or time.time, RLock()
        self.load_error = ''
        saved = None
        if storage is not None:
            try:
                loaded = storage.load_access_security()
                if loaded is not None:
                    if (not isinstance(loaded, dict)
                            or not isinstance(loaded.get('password_hash'), str)
                            or not isinstance(loaded.get('secret'), str) or not loaded['secret']
                            or not isinstance(loaded.get('revision'), str) or not loaded['revision']
                            or type(loaded.get('failures')) is not int
                            or isinstance(loaded.get('next_attempt_at'), bool)
                            or not isinstance(loaded.get('next_attempt_at'), (int, float))):
                        raise ValueError('访问安全配置格式无效，已保留原数据库。')
                    saved = loaded
            except (LoginStorageError, ValueError) as error:
                self.load_error = str(error)
        if self.load_error:
            self.data = None
            self.signer = None
            return
        self.data = saved or {
            'password_hash': '', 'secret': secrets.token_hex(32),
            'revision': secrets.token_hex(16), 'failures': 0, 'next_attempt_at': 0,
        }
        self.signer = URLSafeTimedSerializer(self.data['secret'], salt='workspace-access-v1')
        try:
            self._save()
        except LoginStorageError as error:
            self.load_error = str(error)
            self.data = None
            self.signer = None

    def _storage_unavailable(self):
        return AccessError(
            f'{self.load_error} 请检查或修复数据目录与本机加密密钥后重启服务，原访问安全数据已保留。',
            status=503,
            code='ACCESS_STORAGE_ERROR',
        )

    def _save(self, data=None):
        if self.load_error:
            raise LoginStorageError(self.load_error)
        target = self.data if data is None else data
        if self.storage is not None:
            self.storage.save_access_security(target)
        if data is not None:
            self.data = target

    def retry_after(self):
        if self.load_error or self.data is None:
            return 0
        return max(0, math.ceil(self.data['next_attempt_at'] - self.now()))

    def authenticated(self, token):
        if self.load_error or self.data is None or self.signer is None or not token or not self.data['password_hash']:
            return False
        try:
            payload = self.signer.loads(token, max_age=SESSION_SECONDS)
        except BadSignature:
            return False
        return isinstance(payload, dict) and payload.get('revision') == self.data['revision']

    def status(self, local, token):
        with self.lock:
            if self.load_error:
                raise self._storage_unavailable()
            return {'configured': bool(self.data['password_hash']), 'local': local,
                    'authenticated': self.authenticated(token), 'retry_after': self.retry_after()}

    def _verify(self, password):
        # A single shared password has one cooldown, regardless of IP or cookie.
        remaining = self.retry_after()
        if remaining:
            raise AccessError(f'请等待 {remaining} 秒后再试。', status=429,
                              code='ACCESS_RATE_LIMITED', retry_after=remaining)
        if not check_password_hash(self.data['password_hash'], password):
            failures = self.data['failures'] + 1
            delay = RETRY_SECONDS[min(failures, len(RETRY_SECONDS)) - 1]
            updated = {**self.data, 'failures': failures, 'next_attempt_at': self.now() + delay}
            self._save(updated)
            raise AccessError(f'访问密码错误，请等待 {delay} 秒后再试。', status=401,
                              code='ACCESS_PASSWORD_INCORRECT', retry_after=delay)

    def login(self, password):
        with self.lock:
            if self.load_error:
                raise self._storage_unavailable()
            if not self.data['password_hash']:
                raise AccessError('首次访问需要先设置访问密码。', status=428, code='ACCESS_SETUP_REQUIRED')
            self._verify(password)
            updated = {**self.data, 'failures': 0, 'next_attempt_at': 0}
            self._save(updated)
            return self.signer.dumps({'revision': self.data['revision'], 'nonce': secrets.token_hex(16)})

    def set_password(self, password, current_password):
        with self.lock:
            if self.load_error:
                raise self._storage_unavailable()
            if self.data['password_hash']:
                self._verify(current_password)
            updated = {
                **self.data,
                'password_hash': generate_password_hash(password),
                'revision': secrets.token_hex(16),
                'failures': 0,
                'next_attempt_at': 0,
            }
            self._save(updated)
            return self.signer.dumps({'revision': self.data['revision'], 'nonce': secrets.token_hex(16)})


class AccessGate:
    PUBLIC = frozenset(('/access', '/api/csrf', '/api/access/status', '/api/access/login',
                        '/api/coupons/sms-hook',
                        '/api/access/logout', '/static/access.js', '/static/access.css',
                        '/static/mobile.js', '/static/mobile.css',
                        '/static/theme.js', '/static/theme.css', '/favicon.ico'))
    DESKTOP_COMMANDS = frozenset(('/_desktop/open', '/_desktop/quit'))

    def __init__(self, application, security, *, manifest_path_getter=None):
        self.application, self.security = application, security
        self.manifest_path_getter = manifest_path_getter

    def _public_ui_assets(self):
        manifest_path = self.manifest_path_getter() if self.manifest_path_getter else None
        return access_public_assets(manifest_path)

    def __call__(self, environ, start_response):
        incoming = Request(environ)
        allowed, local_name = classify_access_host(incoming.host)
        local = local_name and is_loopback_peer(incoming.remote_addr)
        environ['workspace.local_access'] = local
        is_desktop = incoming.path.startswith('/_desktop/')
        is_api = incoming.method not in ('GET', 'HEAD') or '/api/' in incoming.path or is_desktop
        error = None
        if not allowed:
            error = Response('不支持此访问地址。', status=403)
        elif is_desktop and not local:
            error = Response('客户端控制接口仅限本机访问。', status=403)
        elif is_desktop and incoming.method == 'POST' and incoming.path in self.DESKTOP_COMMANDS:
            # Native open/quit commands have their own bearer credential;
            # they must still work before a browser signs in.
            return self.application(environ, start_response)
        elif self.security.load_error:
            detail = f'{self.security.load_error} 请检查或修复数据目录与本机加密密钥后重启服务，原访问安全数据已保留。'
            if is_api:
                error = Response(json.dumps({
                    'error': detail,
                    'code': 'ACCESS_STORAGE_ERROR',
                }, ensure_ascii=False), status=503, mimetype='application/json')
            else:
                error = Response(detail, status=503, mimetype='text/plain; charset=utf-8')
        elif (incoming.path in self.PUBLIC or incoming.path in self._public_ui_assets()
              or is_public_path(incoming.path)):
            return self.application(environ, start_response)
        else:
            state = self.security.status(local, incoming.cookies.get(COOKIE_NAME))
            if incoming.path == '/api/access/password' and not state['configured']:
                return self.application(environ, start_response)
            if state['authenticated']:
                return self.application(environ, start_response)
            mode = 'login' if state['configured'] else 'setup'
            target = '/access?' + urlencode({'next': incoming.full_path.rstrip('?')})
            if is_api:
                error = Response(json.dumps({
                    'error': '请输入访问密码。' if mode == 'login' else '首次访问需要先设置访问密码。',
                    'code': 'ACCESS_LOGIN_REQUIRED' if mode == 'login' else 'ACCESS_SETUP_REQUIRED',
                    'redirect': target,
                }, ensure_ascii=False), status=401 if mode == 'login' else 428, mimetype='application/json')
            else:
                error = redirect(target, code=303)
            error.headers['X-Workspace-Access'] = mode
        error.headers['Cache-Control'] = 'no-store'
        error.headers['X-Content-Type-Options'] = 'nosniff'
        error.headers['Content-Security-Policy'] = "default-src 'none'; frame-ancestors 'none'"
        return error(environ, start_response)


def register_access(app, storage):
    security = AccessSecurity(storage)
    app.extensions['access_security'] = security

    def signed_in(token, message):
        response = make_response(jsonify(message=message))
        response.set_cookie(COOKIE_NAME, token, max_age=SESSION_SECONDS, httponly=True,
                            secure=request.is_secure, samesite='Strict', path='/')
        return response

    @app.errorhandler(AccessError)
    def access_error(error):
        response = jsonify(error=str(error), code=error.code, retry_after=error.retry_after)
        response.status_code = error.status
        if error.retry_after:
            response.headers['Retry-After'] = str(error.retry_after)
        return response

    @app.get('/access')
    def access_page():
        return render_ui_page(
            'access',
            'access.html',
            title='后台登录 · 本地工具台',
            workspace='access',
        )

    @app.get('/api/access/status')
    def access_status():
        return jsonify(security.status(request.environ['workspace.local_access'], request.cookies.get(COOKIE_NAME)))

    @app.post('/api/access/login')
    def access_login():
        password = request.get_json().get('password')
        if not isinstance(password, str) or not 1 <= len(password) <= 128:
            raise AccessError('请输入访问密码（不超过 128 位）。')
        return signed_in(security.login(password), '登录成功。')

    @app.post('/api/access/password')
    def access_password():
        payload = request.get_json()
        password, confirmation, current = payload.get('password'), payload.get('confirmation'), payload.get('current_password', '')
        if not isinstance(password, str) or not 8 <= len(password) <= 128:
            raise AccessError('访问密码需要 8～128 位。')
        if password != confirmation:
            raise AccessError('两次输入的密码不一致。')
        if not isinstance(current, str) or len(current) > 128:
            raise AccessError('请输入当前访问密码。')
        return signed_in(security.set_password(password, current), '访问密码已保存，其他设备需使用新密码重新登录。')

    @app.post('/api/access/logout')
    def access_logout():
        response = jsonify(message='已退出后台登录，定时任务继续运行。')
        response.delete_cookie(COOKIE_NAME, path='/', samesite='Strict')
        return response

    return security
