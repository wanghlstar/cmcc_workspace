"""通用 QWHD 代币任务（diyTask）与抽奖（diyLottery）协议，纯 Python。

协议来源：cmcc-auto-checkin 的 cmcc_extra.py（Proxyman 抓包）：

  GET  /qwhdhub/diyTask/list/<componentId>             任务清单（taskStage UNDO/DONE）
  POST /qwhdhub/diyTask/finish/<taskId>                完成任务并领取代币
  POST /qwhdhub/diyLottery/period/remain/<componentId> 余额与剩余次数（只读预检）
  GET  /qwhdhub/diyLottery/lotterySafely/<componentId> 执行一次抽奖（无 body）

会话：进活动页拿 `var loginPath`，用共享 APP cookie 走 appTokenLogin 换票，
与评价有礼、签到、追剧同一套 qwhdsso，不额外消耗 app_token。
"""
from __future__ import annotations

from contextlib import contextmanager
import re
from urllib.parse import urlsplit

from recharge.cmcc import APP_UA
from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException, requests

ORIGIN = 'https://wx.10086.cn'
BASE = ORIGIN + '/qwhdhub'
READ_PREFIXES = ('/qwhdhub/diyTask/list/', '/qwhdhub/diyLottery/period/remain/',
                 '/qwhdhub/api/diyLxWelfareOfficer/diyQueryClockInRecordList',
                 '/qwhdhub/api/diyLxWelfareOfficer/diyQueryAllPrize',
                 '/qwhdhub/api/diyLxWelfareOfficer/diyQueryPrizeList')
WRITE_PREFIXES = ('/qwhdhub/diyTask/finish/', '/qwhdhub/diyLottery/lotterySafely/',
                  '/qwhdhub/api/diyLxWelfareOfficer/diyLotterySafely',
                  '/qwhdhub/api/diyLxWelfareOfficer/diyFinishClockIn')


class DiyError(Exception):
    def __init__(self, message, code='DIY_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.code, self.status, self.uncertain = str(code), status, uncertain


def _official_url(value, source='活动'):
    if isinstance(value, str) and value.startswith('/'):
        value = ORIGIN + value
    split = urlsplit(value if isinstance(value, str) else '')
    if split.scheme != 'https' or split.hostname not in {'wx.10086.cn', 'clientaccess.10086.cn'}:
        raise DiyError(source + '返回了非官方地址，本次已停止。', 'UNSAFE_URL', 502)
    return value


def read_code(value, *, stage, writing=False):
    if not isinstance(value, dict):
        raise DiyError(stage + '响应格式异常', 'UPSTREAM_FORMAT')
    code = value.get('code')
    if code not in (None, 'SUCCESS', 200):
        message = str(value.get('msg') or value.get('message') or code)
        raise DiyError(stage + '未完成：' + message[:60], str(code), 502, uncertain=writing)
    return value.get('data')


def parse_entry(entry):
    """活动入口只接受 wx.10086.cn 的 https 页面。"""
    return _official_url(entry, '活动入口')


class DiyClient:
    def __init__(self, credentials_provider, *, session_factory=None):
        self.credentials_provider = credentials_provider
        self.session_factory = session_factory or (lambda: requests.Session(impersonate='chrome'))

    def _snapshot(self):
        value = self.credentials_provider()
        if (not isinstance(value, dict) or not isinstance(value.get('cookie'), str)
                or not re.search(r'(?i)(?:^|;)\s*JSESSIONID=', value['cookie'])
                or not re.fullmatch(r'1[3-9]\d{9}', str(value.get('phone', '')))):
            raise DiyError('共享 APP 登录不可用，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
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
                raise DiyError(source + '入口 HTTP ' + str(response.status_code), 'UPSTREAM_HTTP')
            return response
        raise DiyError(source + '跳转次数过多', 'SSO_REDIRECT')

    def _authenticate(self, client, snapshot, entry):
        page = self._follow(client, entry, source='活动')
        match = re.search(r"var\s+loginPath\s*=\s*['\"]([^'\"]+)['\"]", page.text)
        if not match or not match[1].startswith('/appTokenLogin?sid='):
            raise DiyError('活动页未返回 APP 登录入口', 'APP_SSO_ENTRY')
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
            raise DiyError('活动认证 HTTP ' + str(response.status_code), 'APP_SSO_HTTP')
        data = read_code(response.json(), stage='活动认证') or {}
        if not isinstance(data.get('url'), str):
            raise DiyError('活动认证响应格式无效', 'APP_SSO_FORMAT')
        self._follow(client, data['url'], source='活动换票回调')
        return str(page.url)

    @contextmanager
    def session(self, entry):
        if not feature_running():
            raise DiyError('通用活动任务已关闭，本次不再执行。', 'STOPPED', 409)
        snapshot = self._snapshot()
        client = self.session_factory()
        client.headers.update({'User-Agent': APP_UA, 'Origin': ORIGIN, 'Referer': entry})
        try:
            referer = self._authenticate(client, snapshot, parse_entry(entry))
            yield client, referer
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    @staticmethod
    def _headers(referer):
        return {'accept': '*/*', 'content-type': 'application/json;charset=UTF-8', 'origin': ORIGIN,
                'referer': referer, 'login-check': '1', 'x-requested-with': 'XMLHttpRequest'}

    def _call(self, client, referer, path, *, method='GET', body=None, writing=False):
        if not path.startswith(READ_PREFIXES + WRITE_PREFIXES):
            raise ValueError('Unsupported diy endpoint')
        try:
            if method == 'GET':
                response = client.get(ORIGIN + path, headers=self._headers(referer), timeout=(10, 25))
            else:
                response = client.post(ORIGIN + path, json=body or {}, headers=self._headers(referer),
                                       timeout=(10, 25))
        except RequestException as error:
            raise DiyError('连接活动接口失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                           uncertain=writing) from error
        try:
            return response.json()
        except ValueError as error:
            raise DiyError('活动接口响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                           uncertain=writing) from error

    def tasks(self, entry, component):
        with self.session(entry) as (client, referer):
            data = read_code(self._call(client, referer, '/qwhdhub/diyTask/list/' + component),
                             stage='任务清单')
            return data if isinstance(data, list) else []

    def finish(self, entry, component, task_id):
        with self.session(entry) as (client, referer):
            read_code(self._call(client, referer, '/qwhdhub/diyTask/finish/' + str(task_id),
                                 method='POST', body={}, writing=True), stage='完成任务', writing=True)
            remaining = read_code(self._call(client, referer, '/qwhdhub/diyTask/list/' + component),
                                  stage='任务复查')
            return next((item for item in remaining or [] if item.get('taskId') == task_id), None)

    def remain(self, entry, component):
        with self.session(entry) as (client, referer):
            return read_code(self._call(client, referer, '/qwhdhub/diyLottery/period/remain/' + component,
                                        method='POST', body={}), stage='抽奖余额') or {}

    def lottery(self, entry, component):
        with self.session(entry) as (client, referer):
            result = self._call(client, referer, '/qwhdhub/diyLottery/lotterySafely/' + component,
                                writing=True)
            if isinstance(result, dict) and result.get('code') == 'NOT_WON':
                return None
            data = read_code(result, stage='抽奖')
            return (data or [{}])[0] if isinstance(data, list) else None


    def welfare_snapshot(self, entry):
        """Read welfare-officer weekly clock records, prize catalog, and claimed prizes."""
        with self.session(entry) as (client, referer):
            clock = read_code(self._call(client, referer,
                '/qwhdhub/api/diyLxWelfareOfficer/diyQueryClockInRecordList',
                method='POST', body={}), stage='福利官打卡记录')
            catalog = read_code(self._call(client, referer,
                '/qwhdhub/api/diyLxWelfareOfficer/diyQueryAllPrize'), stage='福利官奖品目录')
            mine = read_code(self._call(client, referer,
                '/qwhdhub/api/diyLxWelfareOfficer/diyQueryPrizeList',
                method='POST', body={}), stage='福利官已领奖品')
            return clock, catalog, mine

    def welfare_claim(self, entry, level):
        with self.session(entry) as (client, referer):
            return read_code(self._call(client, referer,
                '/qwhdhub/api/diyLxWelfareOfficer/diyLotterySafely',
                method='POST', body={'level': int(level), 'batchFlag': False}, writing=True),
                stage='领取福利官奖品', writing=True)
