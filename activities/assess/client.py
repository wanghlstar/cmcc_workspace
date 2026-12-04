"""评价有礼（qwhdhub assess 1024071116）官方协议，全部在 Python 里完成。

协议来源：cmcc-auto-checkin 的 cmcc_rate.py（2026-10-02 Proxyman 抓包 + 页面 JS）：

  GET  /qwhdhub/assess/markStatus                    本周评价机会与上次评分
  GET  /qwhdhub/assess/assess?score=10&time=<ms>     提交评价（满分 +10 评价币）
  POST /qwhdhub/account/query                        评价币余额/累计收支
  GET  /qwhdhub/activity/info                        档位表（名称/所需评价币）
  GET  /qwhdhub/assess/prizeStatus                   各档位库存、资格与剩余兑换次数
  GET  /qwhdhub/assess/redeem?prizeId=&time=<ms>     兑换

会话与共享 APP 登录共用 qwhdsso 换票（appTokenLogin），与签到/追剧同一套。
"""
from __future__ import annotations

from contextlib import contextmanager
import re
import time
from urllib.parse import urlsplit

from recharge.cmcc import APP_UA
from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException, requests

ORIGIN = 'https://wx.10086.cn'
BASE = ORIGIN + '/qwhdhub'
ACTIVITY = '1024071116'
ENTRY = BASE + '/assess/' + ACTIVITY + '?A_C_CODE=mbQ0p2z44K&channelId=P00000054182&yx=1182211444'
READ_PATHS = {'/assess/markStatus', '/account/query', '/activity/info', '/assess/prizeStatus'}
WRITE_PATHS = {'/assess/assess', '/assess/redeem'}
FULL_SCORE = 10


class AssessError(Exception):
    def __init__(self, message, code='ASSESS_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.code, self.status, self.uncertain = str(code), status, uncertain


def _official_url(value: str, source='评价活动') -> str:
    if isinstance(value, str) and value.startswith('/'):
        value = ORIGIN + value
    split = urlsplit(value)
    if split.scheme != 'https' or split.hostname not in {'wx.10086.cn', 'clientaccess.10086.cn'}:
        raise AssessError(source + '返回了非官方地址，本次已停止。', 'UNSAFE_URL', 502)
    return value


def read_code(value, *, stage):
    if not isinstance(value, dict):
        raise AssessError(stage + '响应格式异常', 'UPSTREAM_FORMAT')
    code = value.get('code')
    if code not in (None, 'SUCCESS', 200):
        message = str(value.get('msg') or value.get('message') or code)
        raise AssessError(stage + '未完成：' + message[:60], str(code), 502)
    return value.get('data')


def pick_phone_credit(prizes, status_map, balance):
    """按「2元话费券 → 任意话费券」顺序挑一个当前可兑且余额够的档位。"""
    usable = []
    for prize in prizes or []:
        prize_id = str(prize.get('id'))
        status = (status_map or {}).get(prize_id) or (status_map or {}).get(int(prize.get('id') or 0)) or {}
        price = prize.get('exchangePrice') or 0
        if not status.get('stockStatus') or not status.get('chanceStatus'):
            continue
        if not isinstance(balance, (int, float)) or not price or balance < price:
            continue
        usable.append((str(prize.get('name') or ''), int(price), prize))
    exact = next((item for item in usable if item[0].strip() == '2元话费券'), None)
    if exact:
        return exact[2]
    credits = [item for item in usable if '话费' in item[0]]
    return sorted(credits, key=lambda item: item[1])[0][2] if credits else None


class AssessClient:
    def __init__(self, credentials_provider, *, session_factory=None):
        self.credentials_provider = credentials_provider
        self.session_factory = session_factory or (lambda: requests.Session(impersonate='chrome'))

    def _snapshot(self):
        value = self.credentials_provider()
        if (not isinstance(value, dict) or not isinstance(value.get('cookie'), str)
                or not re.search(r'(?i)(?:^|;)\s*JSESSIONID=', value['cookie'])
                or not re.fullmatch(r'1[3-9]\d{9}', str(value.get('phone', '')))):
            raise AssessError('共享 APP 登录不可用，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
        return value

    @staticmethod
    def _follow(client, url, *, source):
        url = _official_url(url, source)
        for _ in range(10):
            response = client.get(url, timeout=(10, 20), allow_redirects=False)
            if response.status_code in {301, 302, 303, 307, 308}:
                url = _official_url(response.headers.get('location', ''), source)
                continue
            if response.status_code != 200:
                raise AssessError(source + '入口 HTTP ' + str(response.status_code), 'UPSTREAM_HTTP')
            return response
        raise AssessError(source + '跳转次数过多', 'SSO_REDIRECT')

    def _authenticate(self, client, snapshot):
        page = self._follow(client, ENTRY, source='评价活动')
        match = re.search(r"var\s+loginPath\s*=\s*['\"]([^'\"]+)['\"]", page.text)
        if not match or not match[1].startswith('/appTokenLogin?sid='):
            raise AssessError('评价活动未返回 APP 登录入口', 'APP_SSO_ENTRY')
        profile = snapshot.get('profile') or {}
        response = client.post(_official_url('/qwhdsso' + match[1]), json={
            'jwtToken': None, 'token': snapshot['cookie'],
            'provinceCode': str(profile.get('provinceCode', '')),
            'cityCode': str(profile.get('cityCode', '')),
            'userCheckId': format(int(snapshot['phone']), 'x'),
            'carrierOperator': str(profile.get('carrierOperator') or '002'),
            'appVersionCode': '12.5.6', 'took': 0,
        }, headers={'Referer': str(page.url)}, timeout=(10, 25), allow_redirects=False)
        if response.status_code != 200:
            raise AssessError('评价活动认证 HTTP ' + str(response.status_code), 'APP_SSO_HTTP')
        data = read_code(response.json(), stage='评价活动认证') or {}
        if not isinstance(data.get('url'), str):
            raise AssessError('评价活动认证响应格式无效', 'APP_SSO_FORMAT')
        self._follow(client, data['url'], source='评价活动换票回调')
        return str(page.url)

    @contextmanager
    def session(self):
        if not feature_running():
            raise AssessError('评价有礼已关闭，本次不再执行。', 'STOPPED', 409)
        snapshot = self._snapshot()
        client = self.session_factory()
        client.headers.update({'User-Agent': APP_UA, 'Origin': ORIGIN, 'Referer': ENTRY})
        try:
            referer = self._authenticate(client, snapshot)
            yield client, referer
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    def _call(self, client, referer, path, params=None, *, method='GET', writing=False):
        if path not in READ_PATHS | WRITE_PATHS:
            raise ValueError('Unsupported assess endpoint')
        headers = {'accept': '*/*', 'content-type': 'application/json;charset=UTF-8', 'origin': ORIGIN,
                   'referer': referer, 'login-check': '1', 'x-requested-with': 'XMLHttpRequest'}
        try:
            if method == 'GET':
                response = client.get(BASE + path, params=params, headers=headers, timeout=(10, 25))
            else:
                response = client.post(BASE + path, json=params or {}, headers=headers, timeout=(10, 25))
        except RequestException as error:
            raise AssessError('连接评价活动失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                              uncertain=writing) from error
        try:
            value = response.json()
        except ValueError as error:
            raise AssessError('评价活动响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                              uncertain=writing) from error
        return value

    def status(self):
        with self.session() as (client, referer):
            chance = read_code(self._call(client, referer, '/assess/markStatus'), stage='本周评价机会') or {}
            account = read_code(self._call(client, referer, '/account/query', {}, method='POST'),
                                stage='评价币余额') or {}
            info = read_code(self._call(client, referer, '/activity/info'), stage='档位表') or {}
            prize = read_code(self._call(client, referer, '/assess/prizeStatus'), stage='档位库存') or {}
            return {'score': chance.get('score'), 'chance': bool(chance.get('chance')),
                    'balance': account.get('balance'), 'income': account.get('income'),
                    'outcome': account.get('outcome'),
                    'remain': prize.get('remain'), 'convert_type': prize.get('convertType'),
                    'prizes': info.get('prizes') or [],
                    'prize_status': prize.get('prizeStatusHashMap') or {}}

    def evaluate(self):
        with self.session() as (client, referer):
            data = self._call(client, referer, '/assess/assess',
                              {'score': FULL_SCORE, 'time': int(time.time() * 1000)},
                              method='GET', writing=True)
            read_code(data, stage='提交评价')
            return '满分评价完成，+10 评价币'

    def redeem(self, prize_id):
        with self.session() as (client, referer):
            data = self._call(client, referer, '/assess/redeem',
                              {'prizeId': prize_id, 'time': int(time.time() * 1000)},
                              method='GET', writing=True)
            read_code(data, stage='兑换')
            return '兑换成功，券 48 小时内到账，请在 App「我的奖品」核对'
