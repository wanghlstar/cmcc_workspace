"""Official 热线七日礼 DIY client (pure Python, shared QWHD session).

The activity page's ``giftDelivery`` component calls
``GET /qwhdhub/diyLottery/lotterySafely/{componentId}`` on open. That GET
is the actual gift delivery, not a read-only lookup: it creates the coupon
pack and consumes the account's monthly chance. Callers must journal the
intent before calling :meth:`HotlineWeekClient.claim` and must not replay
when the result is uncertain.
"""
from contextlib import contextmanager
from datetime import datetime
import re

from features.checkin.client import CheckinClient, CheckinError
from recharge.cmcc import SHANGHAI
from workspace.feature_runtime import feature_running
from workspace.http_transport import requests

ORIGIN = 'https://wx.10086.cn'
BASE = ORIGIN + '/qwhdhub'
ACTIVITY = '1126123185'
COMPONENT = 'YhBAT90-0CdD6RFzzk5E'
ENTRY = BASE + '/diy-client/' + ACTIVITY + '?A_C_CODE=13utYoIh1q'

DEFAULT_CAMPAIGN = {
    'title': '热线七日礼',
    'state': 'RUNNING',
    'start_at': '2026-12-10T00:00:00+08:00',
    'end_at': '2027-01-31T23:59:59+08:00',
    'component_id': COMPONENT,
    'play_method': '好礼直送',
    'prizes': [],
}


def clean_message(value):
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


def _iso(value, fallback):
    if not isinstance(value, str):
        return fallback
    match = re.fullmatch(r'(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})', value.strip())
    if match is None:
        return fallback
    return datetime(*map(int, match.groups()), tzinfo=SHANGHAI).isoformat()


def _int(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def configuration(data):
    """Normalise the official activity info response for the gift-delivery component."""
    template = data.get('templateActivity') if isinstance(data, dict) else None
    if not isinstance(template, dict) or template.get('code') != ACTIVITY:
        raise CheckinError('官方活动标识已变化，未提交任何操作。', 'ACTIVITY_CHANGED', 409)
    method = None
    prizes = []
    for item in data.get('playMethodInfos') or []:
        play = item.get('actPlayMethod') if isinstance(item, dict) else None
        if not isinstance(play, dict) or play.get('componentId') != COMPONENT:
            continue
        method = play
        for prize in (item.get('actLotteryLogicInfo') or {}).get('prizes') or []:
            if not isinstance(prize, dict):
                continue
            prizes.append({
                'stock_id': str(prize.get('stockId') or ''),
                'name': str(prize.get('name') or ''),
                'level': prize.get('level'),
                'pool': str(prize.get('pool') or ''),
                'use_url': str(prize.get('useUrl') or ''),
            })
    if method is None:
        raise CheckinError('官方未返回已确认的直送组件。', 'CONFIG_CHANGED', 409)
    return {
        **DEFAULT_CAMPAIGN,
        'title': str(template.get('activityName') or DEFAULT_CAMPAIGN['title']),
        'state': str(template.get('state') or DEFAULT_CAMPAIGN['state']),
        'start_at': _iso(template.get('startAt'), DEFAULT_CAMPAIGN['start_at']),
        'end_at': _iso(template.get('finishAt'), DEFAULT_CAMPAIGN['end_at']),
        'play_method': str(method.get('name') or DEFAULT_CAMPAIGN['play_method']),
        'prizes': prizes,
    }


class HotlineWeekClient:
    """Official wx.10086.cn DIY 活动客户端，复用签到域的共享 QWHD 会话。"""

    def __init__(self, credentials_provider, *, credential_cache=None, auth=None):
        self.auth = auth or CheckinClient(credentials_provider, credential_cache=credential_cache)
        self.session = self.snapshot = None

    def _token(self):
        return next((cookie.value for cookie in self.session.cookies.jar
                     if cookie.name == 'QWHD_SESSION_TOKEN'), '')

    def _ensure_entry(self):
        if not self._token():
            raise CheckinError('活动会话缺少登录凭据，请重新查询或恢复共享账号登录。',
                               'ACTIVITY_LOGIN_REQUIRED', 401)
        page = self.auth._follow(self.session, ENTRY, source='热线七日礼入口')
        if not page.url.startswith(BASE + '/diy-client/' + ACTIVITY):
            raise CheckinError('官方活动入口暂不可用，请稍后重新查询。', 'ENTRY_UNAVAILABLE', 409)
        if not self._token():
            raise CheckinError('活动会话缺少登录凭据，请重新查询或恢复共享账号登录。',
                               'ACTIVITY_LOGIN_REQUIRED', 401)

    @contextmanager
    def connect(self):
        with self.auth._session() as (session, snapshot):
            self.session, self.snapshot = session, snapshot
            session.headers['Referer'] = ENTRY
            try:
                self._ensure_entry()
                yield self
            finally:
                self.session = self.snapshot = None

    def _call(self, path, body=None, *, method='GET', writing=False, before_submit=None, recover=True):
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        if writing:
            self.auth._current(self.snapshot)
            if before_submit is not None:
                before_submit()
        try:
            response = self.session.request(
                method, BASE + path,
                headers={'Content-Type': 'application/json', 'login-check': '1'},
                **({'json': body or {}} if method == 'POST' else {'params': body or {}}),
                timeout=(10, 25), allow_redirects=False)
            value = response.json()
        except (requests.RequestsError, ValueError) as error:
            raise CheckinError('官方结果暂未核实，请刷新查询。' if writing else '连接活动服务失败，请稍后刷新。',
                               'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK',
                               uncertain=writing) from error
        if response.status_code == 401 or (isinstance(value, dict) and value.get('code') == 'GOTO_LOGIN'):
            if (not writing and recover and getattr(self.auth, 'credential_cache', None)
                    and self.auth.credential_cache.recover(self.session)):
                self.session.headers['Referer'] = ENTRY
                self._ensure_entry()
                return self._call(path, body, method=method, writing=writing,
                                  before_submit=before_submit, recover=False)
            error = CheckinError('活动身份需要恢复，请重新查询或恢复共享账号登录。',
                                 'ACTIVITY_LOGIN_REQUIRED', 401)
            error.definitive_rejection = writing
            raise error
        if response.status_code != 200 or not isinstance(value, dict):
            raise CheckinError('官方响应格式异常，未确认操作结果。', 'UPSTREAM_FORMAT', uncertain=writing)
        if value.get('code') != 'SUCCESS':
            code = str(value.get('status') or value.get('code') or 'UPSTREAM_REJECTED')
            message = clean_message(value.get('msg') or '官方暂未允许此操作')
            error = CheckinError(message, code, 409)
            error.definitive_rejection = writing
            error.operation = path
            raise error
        return value.get('data')

    def config(self):
        return configuration(self._call('/diyActivity/info/' + ACTIVITY))

    def remaining(self):
        value = self._call('/diyLottery/period/remain/' + COMPONENT, method='POST', body={})
        if not isinstance(value, dict):
            raise CheckinError('官方剩余次数响应格式异常。', 'UPSTREAM_FORMAT', 409)
        return {
            'remain': _int(value.get('remain')),
            'win_remain': _int(value.get('winRemain')),
            'limited_period': value.get('limitedPeriod'),
        }

    def claim(self, *, before_submit):
        """领取「好礼直送」券包。GET 领奖接口，结果不确定时不要重放。"""
        value = self._call('/diyLottery/lotterySafely/' + COMPONENT,
                           writing=True, before_submit=before_submit)
        if not isinstance(value, list):
            raise CheckinError('官方领取响应格式异常，请刷新核对。', 'UPSTREAM_FORMAT', uncertain=True)
        rows = []
        for row in value:
            if not isinstance(row, dict):
                continue
            rows.append({
                'prize_name': str(row.get('prizeName') or ''),
                'order_number': str(row.get('orderNumber') or ''),
                'activity_name': str(row.get('activityName') or ''),
                'activity_id': row.get('activityId'),
                'prize_id': row.get('prizeId'),
                'win_at': str(row.get('winAt') or ''),
                'use_url': str(row.get('useUrl') or ''),
            })
        return rows
