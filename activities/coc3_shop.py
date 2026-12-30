"""Shared COC3 activity client: reuse the member-benefits RIGHTS_MARKET session.

The official ``userLoginV2`` gateway exchanges the shared APP cookie for a
short-lived ``phone`` token.  ``features.member_benefits`` already caches that
session under ``national-rights-market:member-benefits``; all COC3 activities
use the same scope so a single exchange is shared and concurrent entry merges.
"""
from __future__ import annotations

from contextlib import contextmanager
import re
import time
import uuid

from recharge.cmcc import APP_UA
from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException, requests

ORIGIN = 'https://dev.coc.10086.cn'
AUTH_URL = ORIGIN + '/coc3/gr/login/ssoRights/userLoginV2'
MANAGE_BASE = ORIGIN + '/coc3/coc3-market-activity/cmpp-manage'
SESSION_SCOPE = 'national-rights-market:member-benefits'
# Same account, same dev.coc.10086.cn realm: these scopes already hold the
# COC activity JSESSIONID required by cmpp-manage write endpoints.
COOKIE_SCOPES = (
    'national-rights-market:dou-miao',
    'rights-market:canvas-lottery',
    'rights-market:net-age-surprise',
)
COOKIE_NAME = 'JSESSIONID'
COOKIE_DOMAIN = 'dev.coc.10086.cn'
TOKEN_HEADER = 'phone'
SUCCESS_CODES = frozenset(('0', '200', '60000'))
SESSION_EXPIRED_CODES = frozenset(('401', '403', 'GOTO_LOGIN', '-516', '40006', '926'))
RATE_LIMIT_CODES = frozenset(('-800', '999', '429'))
MANAGE_PATHS = frozenset((
    '/lottery/currentLottery',
    '/lottery/residueLotteryCount',
    '/lottery/lottery',
    '/lottery/receivePrize',
    '/lottery/draw',
    '/task/getTaskList',
    '/task/visit',
))
RATE_WAIT = 15
USER_AGENT = APP_UA


class Coc3Error(Exception):
    def __init__(self, message, code='COC3_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.code, self.status, self.uncertain = str(code), status, uncertain


def clean_message(value):
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:],
                  str(value))[:500]


def _raw_code(value, field):
    raw = value.get(field)
    if raw is None or isinstance(raw, bool):
        return ''
    return str(raw)


def _codes(value):
    return {code for code in (_raw_code(value, 'code'), _raw_code(value, 'resultCode')) if code}


def _message(value):
    return str(value.get('msg') or value.get('message') or '')


def _is_ok(value):
    if not isinstance(value, dict):
        return False
    if _codes(value) & SUCCESS_CODES:
        return True
    return value.get('success') is True


def _is_auth_failure(value):
    if _codes(value) & SESSION_EXPIRED_CODES:
        return True
    message = _message(value)
    return any(text in message for text in ('请登录', '登录已失效', '登录失效', '票据已失效'))


def _is_rate_limited(value):
    if _codes(value) & RATE_LIMIT_CODES:
        return True
    message = _message(value)
    return '频繁' in message or '限流' in message


class Coc3ShopClient:
    """One COC3 activity session bound to the account's shared credential cache."""

    page_url = ORIGIN + '/coc3/canvas/rightsmarket-h5-canvas/online/wdqy'

    def __init__(self, credentials_provider, *, credential_cache=None, session_factory=None,
                 sleep=None):
        self.credentials_provider = credentials_provider
        self.cache = credential_cache
        self.session_factory = session_factory or (
            lambda: requests.Session(impersonate='chrome', trust_env=False))
        self.sleep = sleep or time.sleep

    # ------------------------------------------------------------ session

    @staticmethod
    def _has_cookie(session):
        try:
            return any(
                cookie.name == COOKIE_NAME
                and 'coc.10086.cn' in (cookie.domain or '')
                and not cookie.is_expired()
                for cookie in session.cookies.jar
            )
        except (AttributeError, TypeError):
            return False

    def _copy_cached_cookie(self, session, snapshot):
        if self.cache is None or not hasattr(self.cache, 'peek'):
            return False
        if not hasattr(session, 'cookies'):
            return False
        for scope in COOKIE_SCOPES:
            saved = self.cache.peek(scope, snapshot)
            if not isinstance(saved, dict):
                continue
            for cookie in saved.get('cookies') or ():
                if not isinstance(cookie, dict) or cookie.get('name') != COOKIE_NAME:
                    continue
                value = cookie.get('value')
                if not isinstance(value, str) or not value:
                    continue
                expires = cookie.get('expires')
                if isinstance(expires, (int, float)) and not isinstance(expires, bool) \
                        and expires <= self.cache.now():
                    continue
                session.cookies.set(COOKIE_NAME, value, domain=COOKIE_DOMAIN, path='/')
                return True
        return False

    def _passport_login(self, session, snapshot):
        from activities.coc_client import COC_SCOPE, CocClient, CocError

        phone = snapshot['phone']
        mask = phone[:3] + '****' + phone[-4:]
        coc = CocClient(self.credentials_provider, entry=self.page_url,
                        credential_cache=self.cache, credential_scope=COC_SCOPE)
        try:
            coc.connect()
            user = coc.user if isinstance(coc.user, dict) else {}
            if user.get('maskedMobile') != mask:
                raise Coc3Error('官方认证未确认当前账号身份。', 'ACCOUNT_MISMATCH', 409)
            token = user.get('token')
            if not isinstance(token, str) or not token:
                raise Coc3Error('官方未发放活动授权。', 'AUTH_REQUIRED', 401)
            coc.post('user/authenticationLogin', {'token': token}, mutation=True)
            granted = coc.post('user/getCmPassPortTokenByUid',
                               {'token': token, 'targetSourceId': '056002'}, mutation=True)
        except CocError as error:
            code = 'APP_LOGIN_REQUIRED' if error.code in (
                'APP_LOGIN_REQUIRED', 'APP_UID_FAILED', 'APP_TOKEN_FORMAT',
                'APP_REFRESH_FAILED', 'APP_CREDENTIALS_CHANGED') else 'AUTH_REQUIRED'
            raise Coc3Error('活动会话建立失败：' + clean_message(str(error)),
                            code, 401) from error
        finally:
            coc.close()
        ticket = granted.get('cmPassPortToken') if isinstance(granted, dict) else None
        if not isinstance(ticket, str) or not ticket:
            raise Coc3Error('官方未发放活动授权票据。', 'AUTH_REQUIRED', 401)
        try:
            response = session.post(AUTH_URL, json={
                'ticket': ticket, 'ticketType': 8, 'businessType': 'RIGHTS_MARKET',
                'wxoaType': '', 'm1': '', 'm2': '', 's1': '', 's2': '', 'from': '',
            }, timeout=(10, 25), allow_redirects=False)
        except RequestException as error:
            raise Coc3Error('连接活动登录失败，请稍后再试。', 'NETWORK_ERROR', 502) from error
        if response.status_code != 200:
            raise Coc3Error('活动登录 HTTP %s' % response.status_code, 'AUTH_HTTP', 502)
        try:
            value = response.json()
        except ValueError as error:
            raise Coc3Error('活动登录响应无法解析。', 'UPSTREAM_FORMAT', 502) from error
        if not isinstance(value, dict):
            raise Coc3Error('活动登录响应格式异常。', 'UPSTREAM_FORMAT', 502)
        if _is_auth_failure(value):
            raise Coc3Error('共享 APP 登录已失效，请在账号管理重新登录。',
                            'APP_LOGIN_REQUIRED', 401)
        if not _is_ok(value):
            message = _message(value) or '未返回有效结果'
            raise Coc3Error('活动登录未完成：' + clean_message(message)[:60],
                            'AUTH_REQUIRED', 401)
        data = value.get('data')
        if (not isinstance(data, dict) or data.get('mobileMask') != mask
                or not isinstance(data.get('token'), str) or not data['token']
                or any(c in data['token'] for c in '\r\n;')):
            raise Coc3Error('官方认证未确认当前账号身份。', 'ACCOUNT_MISMATCH', 409)
        session.headers[TOKEN_HEADER] = data['token']
        if not self._has_cookie(session):
            raise Coc3Error('官方未返回活动会话 Cookie，请在账号管理重新登录后重试。',
                            'AUTH_REQUIRED', 401)

    def _ensure_cookie(self, session, snapshot):
        if not hasattr(session, 'cookies') or self._has_cookie(session):
            return
        if self._copy_cached_cookie(session, snapshot):
            return
        self._passport_login(session, snapshot)

    def _snapshot(self):
        value = self.credentials_provider()
        if (not isinstance(value, dict) or not isinstance(value.get('cookie'), str)
                or not re.search(r'(?i)(?:^|;)\s*JSESSIONID=', value['cookie'])
                or not re.fullmatch(r'1[3-9]\d{9}', str(value.get('phone', '')))):
            raise Coc3Error('共享 APP 登录不可用，请在账号管理重新登录。',
                            'APP_LOGIN_REQUIRED', 401)
        if value.get('primary_status') == 'login_required':
            raise Coc3Error('共享 APP 登录已失效，请在账号管理恢复登录。',
                            'APP_LOGIN_REQUIRED', 401)
        return value

    def _login(self, session, snapshot):
        phone = snapshot['phone']
        cookie = snapshot['cookie']
        try:
            response = session.post(AUTH_URL, json={
                'ticket': cookie, 'ticketType': 11, 'businessType': 'RIGHTS_MARKET',
                'wxoaType': '', 'm1': '', 'm2': '', 's1': '', 's2': '', 'from': '',
                'jsid': cookie,
            }, timeout=(10, 25), allow_redirects=False)
        except RequestException as error:
            raise Coc3Error('连接活动登录失败，请稍后再试。', 'NETWORK_ERROR', 502) from error
        if response.status_code != 200:
            raise Coc3Error('活动登录 HTTP %s' % response.status_code, 'AUTH_HTTP', 502)
        try:
            value = response.json()
        except ValueError as error:
            raise Coc3Error('活动登录响应无法解析。', 'UPSTREAM_FORMAT', 502) from error
        if not isinstance(value, dict):
            raise Coc3Error('活动登录响应格式异常。', 'UPSTREAM_FORMAT', 502)
        codes = _codes(value)
        if '10' in codes:
            raise Coc3Error('官方要求在 App 完成活动风控验证。', 'VERIFICATION_REQUIRED', 409)
        if _is_auth_failure(value):
            raise Coc3Error('共享 APP 登录已失效，请在账号管理重新登录。',
                            'APP_LOGIN_REQUIRED', 401)
        if not _is_ok(value):
            message = _message(value) or '未返回有效结果'
            raise Coc3Error('活动登录未完成：' + clean_message(message)[:60],
                            'AUTH_REQUIRED', 401)
        data = value.get('data')
        if not isinstance(data, dict):
            raise Coc3Error('活动登录响应格式异常。', 'UPSTREAM_FORMAT', 502)
        mask = phone[:3] + '****' + phone[-4:]
        if data.get('mobileMask') != mask:
            raise Coc3Error('官方认证未确认当前账号身份。', 'ACCOUNT_MISMATCH', 409)
        token = data.get('token')
        if (not isinstance(token, str) or not token or any(c in token for c in '\r\n;')):
            raise Coc3Error('官方未发放活动授权。', 'AUTH_REQUIRED', 401)
        session.headers[TOKEN_HEADER] = token
        self._ensure_cookie(session, snapshot)
        return {}

    @contextmanager
    def connect(self):
        if not feature_running():
            raise Coc3Error('活动已关闭，本次不再执行。', 'STOPPED', 409)
        snapshot = self._snapshot()
        session = self.session_factory()
        session.headers.update({
            'User-Agent': USER_AGENT,
            'Accept': 'application/json, text/plain, */*',
            'Content-Type': 'application/json;charset=UTF-8',
            'Origin': ORIGIN,
            'Referer': self.page_url,
            'Accept-Language': 'zh-CN,zh;q=0.9',
            'X-Requested-With': 'com.cqmc.client',
        })
        try:
            if self.cache is None:
                self._login(session, snapshot)
            else:
                self.cache.connect(SESSION_SCOPE, snapshot, session,
                                   lambda: self._login(session, snapshot), headers=(TOKEN_HEADER,))
                if saved := self.cache.load(SESSION_SCOPE, snapshot):
                    if not self._has_cookie(session):
                        # Older cached entries predate the JSESSIONID binding.
                        self._ensure_cookie(session, snapshot)
                session._credential_recovered = False
            try:
                yield session
            finally:
                if self.cache is not None:
                    self.cache.sync(session)
        finally:
            close = getattr(session, 'close', None)
            if callable(close):
                close()

    # ------------------------------------------------------------ transport

    def _post(self, session, path, body=None, *, stage, writing=False, recover=True):
        if path not in MANAGE_PATHS:
            raise ValueError('Unsupported COC3 endpoint')
        try:
            response = session.post(MANAGE_BASE + path, json=body or {}, timeout=(10, 25),
                                    allow_redirects=False)
        except RequestException as error:
            raise Coc3Error('连接活动接口失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                            uncertain=writing) from error
        if response.status_code in (401, 403):
            if writing:
                raise Coc3Error('活动会话已失效，本次提交结果不确定，请先核对官方记录。',
                                'SESSION_EXPIRED', 401, uncertain=True)
            if recover and self.cache is not None and self.cache.recover(session):
                return self._post(session, path, body, stage=stage, writing=writing, recover=False)
            raise Coc3Error('活动会话已失效，请在账号管理刷新共享登录后重试。',
                            'APP_LOGIN_REQUIRED', 401)
        if response.status_code != 200:
            raise Coc3Error('活动接口 HTTP %s' % response.status_code, 'UPSTREAM_HTTP', 502,
                            uncertain=writing)
        try:
            value = response.json()
        except ValueError as error:
            raise Coc3Error('活动接口响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                            uncertain=writing) from error
        if not isinstance(value, dict):
            raise Coc3Error('活动接口响应格式异常，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                            uncertain=writing)
        if _is_auth_failure(value):
            if writing:
                raise Coc3Error('活动会话已失效，本次提交结果不确定，请先核对官方记录。',
                                'SESSION_EXPIRED', 401, uncertain=True)
            if recover and self.cache is not None and self.cache.recover(session):
                return self._post(session, path, body, stage=stage, writing=writing, recover=False)
            raise Coc3Error('活动会话已失效，请在账号管理刷新共享登录后重试。',
                            'APP_LOGIN_REQUIRED', 401)
        if _is_rate_limited(value):
            raise Coc3Error('官方请求频繁，本次未继续。', 'RATE_LIMIT', 429)
        return value

    @staticmethod
    def _failure(value, stage, *, writing=False):
        code = next(iter(_codes(value)), 'UPSTREAM')
        message = _message(value) or code
        return Coc3Error(stage + '未完成：' + clean_message(message)[:80], code, 502,
                         uncertain=writing)

    @staticmethod
    def _data(value, stage, *, writing=False):
        if not _is_ok(value):
            raise Coc3ShopClient._failure(value, stage, writing=writing)
        return value.get('data')

    # ------------------------------------------------------------ API

    def remain(self, session, activity_id):
        value = self._post(session, '/lottery/residueLotteryCount',
                           {'activityId': activity_id}, stage='抽奖次数')
        data = self._data(value, '抽奖次数')
        if isinstance(data, dict):
            for key in ('remainNum', 'residueCount', 'residueLotteryCount', 'count', 'num'):
                if key in data:
                    data = data.get(key)
                    break
            else:
                data = 0
        try:
            count = int(data or 0)
        except (TypeError, ValueError) as error:
            raise Coc3Error('抽奖次数格式异常', 'UPSTREAM_FORMAT') from error
        if isinstance(data, bool) or count < 0:
            raise Coc3Error('抽奖次数格式异常', 'UPSTREAM_FORMAT')
        return count

    def current_lottery(self, session, activity_id):
        value = self._post(session, '/lottery/currentLottery',
                           {'activityId': activity_id, 'scene': 1}, stage='活动资格')
        data = self._data(value, '活动资格')
        if not isinstance(data, dict):
            raise Coc3Error('活动资格响应格式异常', 'UPSTREAM_FORMAT')
        return data

    def tasks(self, session, task_ids, *, scene=0):
        value = self._post(session, '/task/getTaskList', {
            'taskIdList': list(task_ids), 'scene': scene, 'moduleSource': 0, 'queryType': 0,
        }, stage='任务清单')
        data = self._data(value, '任务清单')
        rows = (data or {}).get('taskQueryTimeVOS') if isinstance(data, dict) else None
        if rows is None:
            return []
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise Coc3Error('任务清单格式异常', 'UPSTREAM_FORMAT')
        return rows

    def visit_task(self, session, payload, *, stage='任务访问', tries=1):
        for attempt in range(tries):
            try:
                value = self._post(session, '/task/visit', payload, stage=stage, writing=True)
            except Coc3Error as error:
                if error.code == 'RATE_LIMIT' and attempt + 1 < tries:
                    self.sleep(RATE_WAIT)
                    continue
                raise
            data = value.get('data')
            if isinstance(data, str) and '频繁' in data:
                if attempt + 1 < tries:
                    self.sleep(RATE_WAIT)
                    continue
                return False, '访问过于频繁'
            if _is_ok(value) and not isinstance(data, str):
                return True, ''
            message = data if isinstance(data, str) and data else (_message(value) or next(iter(_codes(value)), ''))
            return False, clean_message(message or '未完成')
        return False, '访问过于频繁'

    def draw_once(self, session, *, activity_id, channel_no, referer, wt_ac,
                  manual_receive=True, stage='抽奖'):
        payload = {
            'activityId': activity_id, 'channelNo': channel_no, 'referer': referer,
            'wtAc': wt_ac, 'wtAcId': str(uuid.uuid4()),
        }
        if manual_receive:
            payload['manualReceive'] = True
        value = self._post(session, '/lottery/lottery', payload, stage=stage, writing=True)
        if '-61004' in _codes(value):
            return {'no_chance': True, 'won': False, 'name': '', 'unit': '', 'record': '',
                    'raw': value}
        if not _is_ok(value):
            raise self._failure(value, stage, writing=True)
        data = value.get('data')
        if not isinstance(data, dict):
            raise Coc3Error(stage + '结果格式异常，请稍后核对官方记录。', 'LOTTERY_UNCONFIRMED',
                            502, uncertain=True)
        sale = data.get('activitySales') if isinstance(data.get('activitySales'), dict) else {}
        name = str(sale.get('showName') or sale.get('salesUnitName') or '')
        unit = _raw_code(sale, 'salesUnitId')
        won = bool(sale) and unit not in ('-1', '-2', '-3') and bool(name) and name != '未中奖'
        record = data.get('lotteryRecord')
        if isinstance(record, dict):
            record = record.get('id') or record.get('serialNumber') or ''
        elif isinstance(record, bool) or not isinstance(record, (str, int)):
            record = ''
        return {'no_chance': False, 'won': won, 'name': name if won else '',
                'unit': unit, 'record': str(record or ''), 'raw': value}

    def receive_prize(self, session, *, activity_type, channel_no, referer, serial_numbers,
                      wt_ac, stage='奖品领取'):
        payload = {
            'activityType': activity_type, 'channelNo': channel_no, 'referer': referer,
            'serialNumbers': [str(item) for item in serial_numbers],
            'wtAc': wt_ac, 'wtAcId': str(uuid.uuid4()),
        }
        value = self._post(session, '/lottery/receivePrize', payload, stage=stage, writing=True)
        if not _is_ok(value):
            raise self._failure(value, stage, writing=True)
        return value

    def draw_lucky_three(self, session, *, activity_id, sku_id, stage='幸运三日签抽奖'):
        value = self._post(session, '/lottery/draw', {
            'activityId': activity_id, 'skuId': sku_id,
        }, stage=stage, writing=True)
        data = self._data(value, stage, writing=True)
        if not isinstance(data, dict):
            return ''
        for field in ('prizeName', 'awardName'):
            name = data.get(field)
            if isinstance(name, str) and name.strip() and not any(c in name for c in '\r\n'):
                return name.strip()
        return ''
