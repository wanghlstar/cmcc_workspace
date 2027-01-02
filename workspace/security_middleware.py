"""HTTP security middleware: workspace CSRF, exact-scheme Origin, JSON guard, and CSP headers."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
from pathlib import Path

from flask import jsonify, request, session

from workspace.platform_manager import PACKAGE_UPLOAD_PATH
from workspace.sms_forwarder import is_public_path
from workspace.ui_assets import apply_ui_response_headers

CSRF_EXEMPT_DESKTOP_PATHS = frozenset(('/_desktop/open', '/_desktop/quit'))
CSRF_EXEMPT_PREFIXES = ('/coupon-verification/', '/login-verification/')
CSRF_EXEMPT_PATHS = frozenset(('/api/coupons/sms-hook',))

EMBEDDABLE_ACTIVITY_PATHS = frozenset((
    '/bill26',
    '/canvas-lottery',
    '/cloud-play',
    '/cmread-yuekan',
    '/guandan',
    '/hebao',
    '/hotline-week',
    '/migu-video',
    '/qwhd-gifts',
))


def _inline_script_digest(app, filename: str) -> str:
    """CSP hash of the page's inline script; computed from the served file instead of hard-coded."""
    try:
        raw = (Path(app.static_folder) / filename).read_bytes()
    except (OSError, TypeError):
        return ''
    match = re.search(rb'<script>(.*?)</script>', raw, re.S)
    if not match:
        return ''
    return base64.b64encode(hashlib.sha256(match.group(1)).digest()).decode('ascii')


def workspace_csrf_token() -> str:
    token = session.get('workspace_csrf_token')
    if not isinstance(token, str) or not token:
        token = secrets.token_urlsafe(32)
        session['workspace_csrf_token'] = token
    return token


def register_security_middleware(app) -> None:
    """Register CSRF/Origin/JSON before_request guard and CSP after_request headers.

    Must be called AFTER FeatureControl(app, database) installs its gate so disabled
    features return 423 / 410 before CSRF or JSON validation runs.
    """
    app.add_template_global(workspace_csrf_token, name='workspace_csrf_token')
    app.add_template_global(workspace_csrf_token, name='csrf_token')

    @app.get('/api/csrf')
    def workspace_csrf():
        response = jsonify(csrf_token=workspace_csrf_token())
        response.headers['Cache-Control'] = 'no-store'
        return response

    @app.before_request
    def local_network_access():
        if is_public_path(request.path):
            return None
        origin = request.headers.get('Origin')
        expected_origin = request.host_url.rstrip('/')
        if origin and origin.rstrip('/') != expected_origin and request.path not in CSRF_EXEMPT_PATHS:
            return jsonify(error='请求来源不正确。'), 403
        if request.method not in ('GET', 'HEAD', 'OPTIONS'):
            csrf_exempt = (
                (request.method == 'POST' and request.path in CSRF_EXEMPT_DESKTOP_PATHS)
                or request.path in CSRF_EXEMPT_PATHS
                or request.path.startswith(CSRF_EXEMPT_PREFIXES)
            )
            if not csrf_exempt:
                expected_csrf = session.get('workspace_csrf_token', '')
                provided_csrf = request.headers.get('X-CSRF-Token', '')
                if (
                    not isinstance(expected_csrf, str)
                    or not expected_csrf
                    or not provided_csrf
                    or not hmac.compare_digest(expected_csrf, provided_csrf)
                ):
                    return jsonify(error='页面安全校验已过期，请重试。', code='CSRF_REJECTED'), 403
        if request.method == 'POST':
            if request.path == PACKAGE_UPLOAD_PATH:
                if not origin or origin.rstrip('/') != expected_origin:
                    return jsonify(error='请求来源不正确。'), 403
                return None  # The local package endpoint accepts a bounded ZIP body.
            if request.path in CSRF_EXEMPT_PATHS or request.path.startswith(CSRF_EXEMPT_PREFIXES):
                return None  # These endpoints validate their own token or SDK form bodies.
            if not request.is_json:
                return jsonify(error='请使用 JSON 请求。'), 415
            if not isinstance(request.get_json(silent=True), dict):
                return jsonify(error='请使用 JSON 对象。'), 400

    @app.after_request
    def headers(response):
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['Referrer-Policy'] = 'no-referrer'
        frame_ancestors = (
            "'self'"
            if request.args.get('embed') == '1'
            and request.path in EMBEDDABLE_ACTIVITY_PATHS
            else "'none'"
        )
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            f"connect-src 'self'; img-src 'self' data: https:; frame-ancestors {frame_ancestors}"
        )
        if request.path.startswith(CSRF_EXEMPT_PREFIXES):
            response.headers['Content-Security-Policy'] = (
                "default-src 'none'; sandbox; frame-ancestors 'none'"
            )
        elif request.path in ('/static/coupon-captcha.html', '/static/login-captcha.html'):
            response.headers['Content-Security-Policy'] = (
                "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "connect-src 'self'; img-src 'self' data: blob:; frame-ancestors 'self'"
            )
        elif request.path == '/static/coupon-risk.html':
            digest = _inline_script_digest(app, 'coupon-risk.html')
            script_src = f"script-src 'self' 'sha256-{digest}'" if digest else "script-src 'self'"
            response.headers['Content-Security-Policy'] = (
                f"default-src 'none'; {script_src}; "
                "connect-src 'self'; frame-ancestors 'self'; base-uri 'none'; object-src 'none'"
            )
        apply_ui_response_headers(response)
        return response
