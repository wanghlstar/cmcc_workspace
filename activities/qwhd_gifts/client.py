"""wx.10086.cn/qwhdhub 新活动客户端（纯 Python 协议，无浏览器自动化）。

实测要点（2026-12-23 只读探测，详见 docs/protocols/QWHD_GIFTS_PROTOCOL.md）：

* 接口 base 是 ``https://wx.10086.cn/qwhdhub``；``/qwhdhub/user/info`` 等接口
  只有在**先访问过某个活动入口页**之后才会返回 200，否则是 404 HTML。
* QWHD 会话不按活动隔离：用签到域的 ``qwhdmark`` 入口取 ``sid`` 换票得到的会话
  可以直接驱动 ``leadin`` 活动，但每次调用某活动接口前必须先 GET 该活动入口页，
  让服务端会话的 ``activityId`` 绑定到该活动。
* 换票只在自己的凭据 scope（``qwhd-gifts``）内按需建立一次，会话有效期内复用；
  只有只读请求被官方明确判定未登录时才用 ``CredentialCache.recover`` 恢复一次。
"""
from __future__ import annotations

from contextlib import contextmanager
import re
from urllib.parse import urljoin

from features.checkin.client import CheckinClient, CheckinError
from recharge.cmcc import APP_UA
from workspace.feature_runtime import feature_running
from workspace.http_transport import requests

from .aes import encrypt_text

ORIGIN = 'https://wx.10086.cn'
BASE = ORIGIN + '/qwhdhub'
# 取 sid 用的入口：实测该入口换票得到的会话可驱动其它模板的活动。
SSO_ENTRY = BASE + '/qwhdmark/1021122301'
SCOPE = 'qwhd-gifts'
HEADERS = {'Content-Type': 'application/json;charset=UTF-8',
           'x-requested-with': 'XMLHttpRequest', 'login-check': '1'}
TIMEOUT = (10, 25)

ACTIVITIES = {
    '1026091030': {
        'id': '1026091030', 'title': '金秋至·流量来', 'template': 'leadin', 'kind': 'leadin',
        'a_c_code': 'Y6PD20s0tS', 'claimable': True, 'prize_hint': '2GB 流量日包券',
        'start_at': '2026-09-10T00:00:00+08:00', 'end_at': '2026-12-31T23:59:59+08:00',
        'rule': '各渠道活动互斥，每用户每月至多参与一次；卡券 48 小时内到账、7 天有效。',
    },
    '1026010704': {
        'id': '1026010704', 'title': '12 月流量包', 'template': 'leadin', 'kind': 'leadin',
        'a_c_code': '1dDEYwxjQI', 'claimable': True, 'prize_hint': '流量日包 / 话费加赠券',
        'start_at': '2026-01-06T00:00:00+08:00', 'end_at': '2026-12-31T23:59:59+08:00',
        'rule': '官方活动名「京东物流用户享“豪”礼」（移动补给站系列），以官方页面为准。',
    },
    '1026112033': {
        'id': '1026112033', 'title': '暖冬相伴 好礼登场', 'template': 'giveprize', 'kind': 'sso',
        'a_c_code': 'SSO_YQS', 'claimable': False, 'prize_hint': '200MB/2GB 日包券 + 2 元/8 元话费加赠券',
        'start_at': '', 'end_at': '',
        'rule': '只读实测中官方对本次账号返回「访问受限」，真实页面与领取接口尚未确认。',
    },
    '1026111707': {
        'id': '1026111707', 'title': '广东限定 喜迎元旦开礼盒', 'template': 'giveprize', 'kind': 'sso',
        'a_c_code': '', 'claimable': False, 'prize_hint': '3 万份 5 元话费 + 47 万份流量（最多中 1 次）',
        'start_at': '', 'end_at': '',
        'rule': '只读实测中官方对本次账号返回「访问受限」，真实页面与领取接口尚未确认。',
    },
}
ACTIVITY_IDS = tuple(ACTIVITIES)

REJECTIONS = {
    'NET_NOT_SUPPORT': '该号码不是中国移动号码，无法参与本活动。',
    'ACTIVITY_PROV_NOT_SUPPORT': '本活动未在该号码归属地开展。',
    'IN_BLACKLIST': '该号码在官方活动黑名单内，无法参与。',
    'HLWYXHD_RISK_REJECT': '官方风控拒绝了本次参与，请在中国移动 App 核对后由用户主动重试。',
    'USER_LIMITED': '官方限制了该号码参与本活动。',
    'JUMP_H5': '官方返回访问受限。',
    'ACTIVITY_NOT_START': '活动尚未开始。',
    'ACTIVITY_END': '活动已结束。',
    'GOTO_LOGIN': '活动会话未登录。',
}
RISK_CODES = ('IN_BLACKLIST', 'HLWYXHD_RISK_REJECT')
USE_STATUS = {'EXPIRED': '已过期', 'USED': '已使用', 'UNUSED': '未使用', 'CHECK': '待核对'}


def clean_message(value):
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


def entry_url(activity):
    url = f"{BASE}/{activity['template']}/{activity['id']}"
    return f"{url}?A_C_CODE={activity['a_c_code']}" if activity.get('a_c_code') else url


def parse_login_path(text):
    """从活动壳页面解析 APP SSO 换票入口，返回 sid / 内嵌活动号 / 签发时间。"""
    match = re.search(r"var\s+loginPath\s*=\s*['\"](/appTokenLogin\?sid=[^'\"]+)['\"]", text or '')
    if match is None:
        return None
    login_path = match.group(1)
    detail = re.fullmatch(r'/appTokenLogin\?sid=QWHDSSOD(\d{8}T\d{9})DU(\d+)H([A-Za-z0-9]+)', login_path)
    if detail is None:
        return None
    return {'login_path': login_path, 'sid': login_path.split('sid=', 1)[1],
            'issued_at': detail.group(1), 'activity_id': detail.group(2)}


def parse_key_iv_pair(value):
    """``key:iv:tag`` → (key, iv, 原串)。key/iv 是 16 字符原文（AES-128-CBC）。"""
    parts = str(value or '').split(':')
    if len(parts) < 2 or len(parts[0]) != 16 or len(parts[1]) != 16:
        raise CheckinError('官方未返回可用的加密参数，未发送任何请求。', 'KEY_IV_PAIR', 409)
    return parts[0], parts[1], str(value)


def entry_state(activity_id, url):
    """按最终落地 URL 判断入口是否可用。"""
    url = str(url or '')
    if re.search(rf'{BASE}/[a-z-]+/{activity_id}', url):
        return 'ready'
    if '/notice/limited' in url:
        return 'limited'
    if '/notice/provNonsupport' in url:
        return 'prov_unsupported'
    if '/notice/' in url:
        return 'not_found'
    return 'unknown'


def rejection(value, *, writing=False):
    code = str(value.get('code') or value.get('status') or 'UPSTREAM_REJECTED')
    error = CheckinError(REJECTIONS.get(code) or clean_message(value.get('msg') or '官方暂未允许此操作'),
                         code, 409)
    error.definitive_rejection = writing
    error.risk = code in RISK_CODES
    return error


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _rules(data):
    for key in ('ruleList', 'rules', 'activityRules', 'ruleInfoList', 'ruleInfos'):
        rows = data.get(key) if isinstance(data, dict) else None
        if not isinstance(rows, list):
            continue
        texts = []
        for row in rows:
            if isinstance(row, str):
                texts.append(row)
            elif isinstance(row, dict):
                text = _text(row.get('content') or row.get('ruleContent') or row.get('text'))
                if text:
                    texts.append(text)
        if texts:
            return [clean_message(text)[:300] for text in texts[:10]]
    return []


def describe_prelogin(value):
    """``activity/prelogin`` 响应 → 页面可直接展示的活动状态。"""
    code = str(value.get('code') or value.get('status') or '')
    data = value.get('data')
    if code != 'SUCCESS':
        state = 'limited' if code == 'JUMP_H5' else 'rejected'
        return {'state': state, 'code': code, 'name': '', 'start_at': '', 'end_at': '', 'rules': [],
                'message': REJECTIONS.get(code) or clean_message(value.get('msg') or '官方未开放本活动'),
                'target': _text(data) if isinstance(data, str) else ''}
    info = data.get('activityInfo') if isinstance(data, dict) else None
    info = info if isinstance(info, dict) else {}
    return {
        'state': 'open', 'code': code,
        'name': _text(info.get('activityName') or info.get('name')),
        'start_at': _text(info.get('startAt')), 'end_at': _text(info.get('finishAt')),
        'rules': _rules(data if isinstance(data, dict) else {}),
        'message': '', 'target': '',
    }


def describe_user(value):
    data = value.get('data')
    data = data if isinstance(data, dict) else {}
    return {
        'activity_id': _text(data.get('activityId')),
        'province_code': _text(data.get('provinceCode')),
        'city_code': _text(data.get('cityCode')),
        'channel': _text(data.get('channel')),
        'nick_name': _text(data.get('nickName')),
        'is_black': bool(data.get('is10086Black')),
        'is_mobile': bool(data.get('isMobilePhone')),
    }


def describe_records(value):
    """``lottery/queryWinRecord`` → 历史记录条数与脱敏后的奖品行。"""
    data = value.get('data')
    data = data if isinstance(data, dict) else {}
    rows = data.get('data') if isinstance(data.get('data'), list) else []
    prizes = []
    for row in rows[:20]:
        if not isinstance(row, dict):
            continue
        prizes.append({
            'name': _text(row.get('prizeName') or row.get('name') or row.get('awardName')),
            'win_at': _text(row.get('winTime') or row.get('winAt') or row.get('createTime')),
            'use_status': _text(row.get('useStatus')),
            'activity_name': _text(row.get('activityName')),
        })
    total = data.get('total')
    return {'total': total if isinstance(total, int) else len(prizes), 'prizes': prizes}


def _prize(row):
    return {
        'name': _text(row.get('prizeName') or row.get('name') or row.get('awardName')),
        'use_status': _text(row.get('useStatus')),
        'use_status_text': USE_STATUS.get(_text(row.get('useStatus')), _text(row.get('useStatus'))),
    }


def award_result(value):
    """``leadin/award`` 响应 → 领取结果。``awardFlag=='1'`` 表示本次中奖。"""
    code = str(value.get('code') or value.get('status') or '')
    if code == 'NOT_WON':
        return {'outcome': 'not_won', 'awarded': False, 'flag': '', 'prizes': [],
                'message': '本次参与未中奖（官方返回 NOT_WON）。'}
    if code != 'SUCCESS':
        raise rejection(value, writing=True)
    data = value.get('data')
    data = data if isinstance(data, dict) else {}
    prizes = [_prize(row) for key in ('commonPrize', 'addPrize')
              for row in (data.get(key) if isinstance(data.get(key), list) else []) if isinstance(row, dict)]
    flag = _text(data.get('awardFlag'))
    if flag == '1':
        return {'outcome': 'claimed', 'awarded': True, 'flag': flag, 'prizes': prizes,
                'message': '已领取，官方返回本次中奖。'}
    return {'outcome': 'participated', 'awarded': False, 'flag': flag, 'prizes': prizes,
            'message': '官方已受理本次参与，但未标记本次中奖；请以官方记录为准。'}


class QwhdGiftsClient:
    """APP SSO 换票 + 活动入口绑定 + 只读查询 + leadin 领取。"""

    def __init__(self, credentials_provider, *, credential_cache=None, auth=None, session_factory=None):
        self.auth = auth or CheckinClient(credentials_provider, credential_cache=credential_cache)
        self.credential_cache = credential_cache if credential_cache is not None else getattr(
            self.auth, 'credential_cache', None)
        self.session_factory = session_factory or (lambda: requests.Session(impersonate='chrome'))
        self.session = self.snapshot = None
        self.bound = None

    # ------------------------------------------------------------ 会话

    def _authenticate(self, client, snapshot):
        if snapshot.get('primary_status') == 'login_required':
            raise CheckinError('共享 APP 登录需要恢复，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
        page = self.auth._follow(client, SSO_ENTRY, source='活动入口')
        entry = parse_login_path(page.text)
        if entry is None:
            raise CheckinError('活动未返回 APP 登录入口。', 'APP_SSO_ENTRY', 409)
        self.auth._current(snapshot)
        profile = snapshot['profile']
        response = client.post(ORIGIN + '/qwhdsso' + entry['login_path'], json={
            'jwtToken': None, 'token': snapshot['cookie'],
            'provinceCode': str(profile.get('provinceCode', '')),
            'cityCode': str(profile.get('cityCode', '')),
            'userCheckId': format(int(snapshot['phone']), 'x'),
            'carrierOperator': str(profile.get('carrierOperator') or '002'),
            'appVersionCode': '12.5.6', 'took': 0,
        }, timeout=TIMEOUT, allow_redirects=False)
        if response.status_code != 200:
            raise CheckinError('APP 活动换票 HTTP ' + str(response.status_code), 'APP_SSO_HTTP', 409)
        payload = response.json()
        if (not isinstance(payload, dict) or payload.get('code') != 'SUCCESS'
                or not isinstance((payload.get('data') or {}).get('url'), str)):
            raise CheckinError(clean_message((payload or {}).get('msg') or 'APP 活动换票失败')
                               if isinstance(payload, dict) else 'APP 活动换票响应格式无效',
                               'APP_SSO_REJECTED', 409)
        self.auth._follow(client, payload['data']['url'], source='APP 换票回调')
        return {'sid': entry['sid'], 'sso_activity': entry['activity_id']}

    @contextmanager
    def connect(self):
        snapshot = self.auth._snapshot()
        session = self.session_factory()
        session.headers.update({'User-Agent': APP_UA, 'Origin': ORIGIN, 'Referer': SSO_ENTRY})
        try:
            try:
                if self.credential_cache is None:
                    self._authenticate(session, snapshot)
                else:
                    self.credential_cache.connect(SCOPE, snapshot, session,
                                                  lambda: self._authenticate(session, snapshot))
            except requests.RequestsError as error:
                raise CheckinError('连接 APP 活动认证服务失败，请稍后重试。', 'UPSTREAM_NETWORK') from error
            except (ValueError, TypeError, KeyError) as error:
                raise CheckinError('活动响应格式无效，请稍后重试。', 'UPSTREAM_FORMAT') from error
            self.session, self.snapshot = session, snapshot
            try:
                yield self
            finally:
                self.session, self.snapshot, self.bound = None, None, None
        finally:
            session.close()

    def bind(self, activity_id):
        """GET 活动入口页，让服务端会话绑定该活动；返回落地状态。"""
        activity = ACTIVITIES[activity_id]
        page = self.auth._follow(self.session, entry_url(activity), source=activity['title'] + '入口')
        self.session.headers['Referer'] = entry_url(activity)
        self.bound = activity_id
        return {'activity_id': activity_id, 'url': page.url, 'state': entry_state(activity_id, page.url)}

    # ------------------------------------------------------------ 请求

    def _call(self, path, *, method='GET', body=None, params=None, writing=False,
              before_submit=None, recover=True):
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        if writing:
            self.auth._current(self.snapshot)
            if before_submit is not None:
                before_submit()
        try:
            response = self.session.request(
                method, BASE + path, headers=HEADERS, params=params or {},
                **({'json': body or {}} if method == 'POST' else {}),
                timeout=TIMEOUT, allow_redirects=False)
            value = response.json()
        except (requests.RequestsError, ValueError) as error:
            raise CheckinError('官方结果暂未核实，请刷新查询。' if writing else '连接活动服务失败，请稍后刷新。',
                               'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK',
                               uncertain=writing) from error
        if response.status_code == 401 or (isinstance(value, dict) and value.get('code') == 'GOTO_LOGIN'):
            if (not writing and recover and self.credential_cache is not None
                    and getattr(self.session, '_credential_binding', None)
                    and self.credential_cache.recover(self.session)):
                if self.bound:
                    self.bind(self.bound)
                return self._call(path, method=method, body=body, params=params,
                                  writing=writing, before_submit=before_submit, recover=False)
            error = CheckinError('活动身份需要恢复，请重新查询或恢复共享账号登录。',
                                 'ACTIVITY_LOGIN_REQUIRED', 401)
            error.definitive_rejection = writing
            raise error
        if response.status_code != 200 or not isinstance(value, dict):
            raise CheckinError('官方响应格式异常，未确认操作结果。', 'UPSTREAM_FORMAT', uncertain=writing)
        return value

    # ------------------------------------------------------------ 只读

    def prelogin(self, activity_id):
        return describe_prelogin(self._call('/activity/prelogin/' + activity_id,
                                            params={'A_C_CODE': ACTIVITIES[activity_id]['a_c_code']}))

    def user_info(self):
        return describe_user(self._call('/user/info'))

    def win_records(self):
        return describe_records(self._call('/lottery/queryWinRecord', method='POST', body={},
                                           params={'withStatus': ''}))

    # ------------------------------------------------------------ 领取

    def claim(self, *, before_submit):
        """leadin 领取：``POST leadin/award {withStatus:true}``，只提交一次，不重放。"""
        if self.bound is None:
            raise CheckinError('请先访问活动入口再提交。', 'ENTRY_NOT_BOUND', 409)
        return award_result(self._call('/leadin/award', method='POST', body={'withStatus': True},
                                       writing=True, before_submit=before_submit))


class SmsSession:
    """leadin 短信验证码登录会话。**只在用户主动点击后发码**，绝不自动发送或重发。"""

    def __init__(self, activity_id, phone, *, session_factory=None):
        self.activity_id, self.phone = activity_id, phone
        self.session = (session_factory or (lambda: requests.Session(impersonate='chrome')))()
        self.session.headers.update({'User-Agent': APP_UA, 'Origin': ORIGIN,
                                     'Referer': entry_url(ACTIVITIES[activity_id])})
        self.pair = self.key = self.iv = ''
        self.cipher = ''
        self.verified = False
        self.bound = None

    def close(self):
        self.session.close()

    def _request(self, path, *, method='POST', body=None, params=None, writing=False):
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        try:
            response = self.session.request(method, BASE + path, headers=HEADERS, params=params or {},
                                            **({'json': body or {}} if method == 'POST' else {}),
                                            timeout=TIMEOUT, allow_redirects=False)
            value = response.json()
        except (requests.RequestsError, ValueError) as error:
            raise CheckinError('连接活动服务失败，未发送验证码。', 'UPSTREAM_NETWORK',
                               uncertain=writing) from error
        if response.status_code != 200 or not isinstance(value, dict):
            raise CheckinError('官方响应格式异常，未发送验证码。', 'UPSTREAM_FORMAT',
                               uncertain=writing)
        return value

    def prepare(self):
        """取 AES key/iv（只读），并把手机号加密好。"""
        value = self._request('/smsCodeLogin/keyIvPair', method='GET')
        if value.get('code') != 'SUCCESS':
            raise rejection(value)
        self.key, self.iv, self.pair = parse_key_iv_pair(value.get('data'))
        self.cipher = encrypt_text(self.phone, self.key, self.iv)
        return {'key_iv_pair': self.pair, 'cipher': self.cipher}

    def send_code(self):
        if not self.cipher:
            raise CheckinError('请先准备加密参数。', 'SMS_NOT_READY', 409)
        value = self._request('/smsCodeLogin/sendCode', body={
            'activityId': self.activity_id, 'phone': self.cipher, 'keyIvPair': self.pair})
        if value.get('code') != 'SUCCESS':
            raise rejection(value)
        return {'message': '验证码已发送，请在官方短信中查收。'}

    def verify(self, code):
        code = str(code or '').strip()
        if not re.fullmatch(r'\d{4,8}', code):
            raise CheckinError('请输入 4–8 位数字验证码。', 'INVALID_CODE', 400)
        if not self.cipher:
            raise CheckinError('请先获取验证码。', 'SMS_NOT_READY', 409)
        value = self._request('/smsCodeLogin/codeCheck', body={
            'activityId': self.activity_id, 'code': code, 'phone': self.cipher, 'keyIvPair': self.pair})
        if value.get('code') != 'SUCCESS':
            raise rejection(value)
        self.verified = True
        return {'message': '短信登录成功，可以使用该会话提交领取。'}

    def bind(self, activity_id=None):
        """登录后重新访问活动入口页，让会话绑定该活动。"""
        if activity_id is not None and activity_id != self.activity_id:
            raise CheckinError('短信会话与活动不匹配，未提交。', 'SMS_ACTIVITY_MISMATCH', 409)
        url = entry_url(ACTIVITIES[self.activity_id])
        for _ in range(10):
            response = self.session.get(url, timeout=TIMEOUT, allow_redirects=False)
            if response.status_code not in (301, 302, 303, 307, 308):
                break
            url = urljoin(url, response.headers.get('location') or '')
            if not url.startswith(ORIGIN):
                raise CheckinError('活动入口跳转到了非官方域名，已停止。', 'UNOFFICIAL_REDIRECT', 409)
        else:
            raise CheckinError('活动入口跳转次数过多。', 'SSO_REDIRECT', 409)
        self.bound = entry_state(self.activity_id, response.url)
        return {'activity_id': self.activity_id, 'url': response.url, 'state': self.bound}

    def win_records(self):
        return describe_records(self._request('/lottery/queryWinRecord', body={}, params={'withStatus': ''}))

    def claim(self, *, before_submit):
        if not self.verified:
            raise CheckinError('短信登录未完成，不能提交领取。', 'SMS_NOT_VERIFIED', 409)
        if self.bound != 'ready':
            raise CheckinError('活动入口未就绪，未提交领取。', 'ENTRY_NOT_READY', 409)
        before_submit()
        return award_result(self._request('/leadin/award', body={'withStatus': True}, writing=True))
