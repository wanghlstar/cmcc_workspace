"""Token and message helpers for the coupon SMS-forwarder webhook."""
from __future__ import annotations

import hmac
import re
import secrets
from threading import RLock

from workspace.accounts.storage import LoginStorageError

SCOPE = 'coupon-sms-webhook'
PATH = '/api/coupons/sms-hook'
_STRONG_CODE_RE = re.compile(
    r'(?:验证码|验证密码|短信密码|校验码|动态码|动态密码|确认码|code)[^\d]{0,20}(\d{4,8})',
    re.IGNORECASE,
)
_SIX_DIGIT_RE = re.compile(r'(?<!\d)(\d{6})(?!\d)')
_SENTENCE_END_RE = re.compile(r'[。！？!?\n；;]')


def extract_verification_code(content) -> str:
    """Return one unambiguous six-digit code, or an empty string."""
    text = str(content or '')
    six_digits = set(_SIX_DIGIT_RE.findall(text))
    strong_matches = [match for match in _STRONG_CODE_RE.finditer(text) if len(match.group(1)) == 6]
    strong = {match.group(1) for match in strong_matches}
    if len(strong) == 1:
        code = next(iter(strong))
        tail = text[strong_matches[0].end():strong_matches[0].end() + 40]
        tail = _SENTENCE_END_RE.split(tail, 1)[0]
        if any(other != code for other in _SIX_DIGIT_RE.findall(tail)):
            return ''
        return code
    if len(six_digits) != 1:
        return ''
    code = next(iter(six_digits))
    return code if not strong else ''


class CouponSmsWebhook:
    def __init__(self, storage=None):
        self.storage = storage
        self.lock = RLock()
        self.load_error = ''
        saved = None
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
            except LoginStorageError as error:
                self.load_error = str(error)
        token = saved.get('token') if isinstance(saved, dict) else ''
        if not isinstance(token, str) or len(token) < 32:
            token = secrets.token_urlsafe(32)
        self.token = token
        if storage is not None and not self.load_error and saved != {'token': token}:
            try:
                storage.save_activity_data(SCOPE, {'token': token})
            except LoginStorageError as error:
                self.load_error = str(error)

    def authenticated(self, authorization='', token='') -> bool:
        if self.load_error:
            return False
        candidate = ''
        if isinstance(authorization, str):
            scheme, _, value = authorization.partition(' ')
            if scheme.lower() == 'bearer':
                candidate = value.strip()
        if not candidate and isinstance(token, str):
            candidate = token.strip()
        if not candidate:
            return False
        return hmac.compare_digest(candidate.encode('utf-8'), self.token.encode('utf-8'))

    def config(self) -> dict:
        return {'path': PATH, 'token': self.token}
