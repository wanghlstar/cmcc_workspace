"""和包（ump.cmpay.com）活动协议客户端（纯 Python，无浏览器自动化）。

协议来源：真实抓包 HAR 与活动 bundle `static/js/app.b650296f.js`。

要点
----
* 基址是站点根 ``https://ump.cmpay.com/activities/v1/...``，不是 ``/front-msa``。
* 每个请求带 ``random``（0–99999），请求头 ``x-lemon-sign = md5(参数串 + 盐)``；
  GET 用排序后的 ``key=value&...`` 串（末尾无 ``&``、空值参数也必须参与），
  POST 用 ``JSON.stringify(body)``（紧凑 JSON）。盐 ``w8xYidyt2DjT3dLV`` 是页面公开常量。
* 认证由两部分组成：
  1. Cookie：``act_sid``（活动会话 ID）+ ``BSFIT_DEVICEID``（设备指纹）等；
     ``BSFIT_DEVICEID`` 同时作为 URL/JSON 参数 ``opDfp`` 发送。
  2. ``ssoToken``：从活动页 SSO 跳转 URL 获取，通过 ``login-common/ssoTokenLogin``
     登录并绑定当前活动会话；其中 ``jrnNo`` 是活动号（如 ACT6262）。
* 顶层返回码字段是 ``msgCd``，成功为 ``MKM00000``；业务状态在 ``body`` 中。
* 登录失效码 ``MKM50251`` 只允许用户主动恢复，本客户端**不会**自动换票或重登。
* 和包是新的凭据域：没有授权（cookie / ssoToken）时，本客户端不发出任何请求。

未核实的部分（保守处理）
------------------------
* ``x-gry-type`` 在抓包里为空字符串，按空发送。
* 除 ``MKM00000`` 外的结果码一律按“官方拒绝”处理，绝不当作成功。
* 响应缺结果码字段（或结果码为空）时既不能判成功也不能判拒绝，一律按“结果不确定”处理。
"""
from contextlib import contextmanager
from hashlib import md5
import json
import random as _random
import re

ORIGIN = 'https://ump.cmpay.com'
BASE = ORIGIN + '/activities/v1'
SIGN_SALT = 'w8xYidyt2DjT3dLV'
SIGN_HEADER = 'x-lemon-sign'
LOGIN_INVALID_CODE = 'MKM50251'
SUCCESS_CODES = frozenset({'MKM00000'})
BASE_HEADERS = {
    'X-Requested-With': 'XMLHttpRequest',
    'x-gry-type': '',
    'Accept': 'application/json, text/plain, */*',
    'Content-Type': 'application/json; charset=UTF-8',
    'Referer': ORIGIN + '/front-msa/maktcfgh5/signin/index',
}
AUTHORIZATION_MISSING = '和包授权尚未接通，暂不能提交。'
# Cookie 中必须包含的活动会话与设备指纹字段
AUTH_COOKIE_KEYS = ('act_sid', 'BSFIT_DEVICEID')

ACTIVITIES = {
    'sign-exchange': {
        'key': 'sign-exchange',
        'title': '签到攒话费',
        'group': 'signExchange',
        'jrn_no': 'ACT6262',
        'rule_key': 'ruleId',
        'rule_id': 'LUIH3037',
        'summary': '每日签到攒话费豆，兑换 1/2/3 元话费满减券。',
    },
    'lead-generation': {
        'key': 'lead-generation',
        'title': '话费狂欢季',
        'group': 'LeadGeneration',
        'jrn_no': 'ACT0690HFKH2025',
        'rule_key': 'ruleId',
        'rule_id': 'TQJN8921',
        'summary': '2 元 / 5 元话费券，满 20 元可用。',
    },
    'new-year-red-packet': {
        'key': 'new-year-red-packet',
        'title': '移动钱包焕新好礼',
        'group': 'newYearRedPacket',
        'jrn_no': 'ACT4764',
        # 官方参数名就是 rulerId（探针与页面一致），不是 ruleId。
        'rule_key': 'rulerId',
        'rule_id': 'PCXX0459',
        'summary': '1–5 元话费立减券，领取后 3 日内有效。',
    },
}

# 只读接口（可用于核对官方状态）。
READ_PATHS = {
    'sign-exchange': ('index', 'myPrize', 'prizeDetail', 'getCalendarInfo', 'couponBannerIndex', 'winnerInfo'),
    'lead-generation': ('index', 'queryMyPrizeInfo'),
    'new-year-red-packet': ('queryMyPrize', 'queryMyPrizeInfo'),
}
# 提交类接口（写入官方状态；结果不确定时不得重放）。
WRITE_PATHS = {
    'sign-exchange': ('sign', 'register', 'exchangeCoupon'),
    'lead-generation': ('checkLeadGenerationTargetUsers',),
    'new-year-red-packet': ('joinAndAward', 'verifyWithdraw'),
}


def clean_message(value):
    """脱敏：手机号中间四位打码，并截断长度。"""
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


class HebaoError(Exception):
    def __init__(self, message, code='HEBAO_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.code, self.status, self.uncertain = code, status, uncertain
        self.definitive_rejection = False


def result_code(value):
    """取官方结果码（顶层 ``msgCd``）；缺失或空值返回 ``''``（调用方必须按「结果不确定」处理）。"""
    raw = value.get('msgCd')
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        return ''
    return str(raw).strip()


def parse_authorization(cookie='', sso_token=''):
    """从用户粘贴的授权文本里提取和包活动会话所需的参数。

    支持粘贴整段 Cookie、含 ``Cookie: ...`` 的 Request Headers 或活动页 URL。
    ``act_sid`` 与 ``BSFIT_DEVICEID`` 缺一不可；``BSFIT_DEVICEID`` 即 ``opDfp``。
    ``sso_token`` 需单独提供（来自活动页 URL 的 ``ssoToken`` 参数）。
    """
    text = str(cookie or '').strip()
    pairs = {}
    # 尝试从 URL 查询串提取 ssoToken / opDfp
    if 'http' in text and '?' in text:
        from urllib.parse import urlparse, parse_qs
        query = parse_qs(urlparse(text).query, keep_blank_values=True)
        for key, values in query.items():
            if values:
                pairs[key] = values[0]
    # 逐段解析 Cookie 键值对（兼容多行 Request Headers）
    for line in text.splitlines():
        line = re.sub(r'^\s*cookie\s*:\s*', '', line, flags=re.I)
        for part in line.split(';'):
            if '=' in part:
                key, value = part.split('=', 1)
                key, value = key.strip(), value.strip()
                if key:
                    pairs[key] = value
    act_sid = pairs.get('act_sid', '')
    device_id = pairs.get('BSFIT_DEVICEID') or pairs.get('opDfp', '')
    token = str(sso_token or '').strip() or pairs.get('ssoToken', '')
    # 仅保留认证必需的 Cookie，避免粘贴进来的多余站点字段造成干扰
    cookie_parts = []
    if act_sid:
        cookie_parts.append(f'act_sid={act_sid}')
    if device_id:
        cookie_parts.append(f'BSFIT_DEVICEID={device_id}')
    for key in ('BSFIT_DFPUUID', 'BSFIT_EXPIRATION', 'BSFIT_COOKIE_CACHE',
                'sajssdk_2015_cross_new_user', 'sensorsdata2015jssdkcross'):
        if key in pairs:
            cookie_parts.append(f'{key}={pairs[key]}')
    missing = [name for name, value in (('act_sid', act_sid), ('BSFIT_DEVICEID', device_id)) if not value]
    return {
        'cookie': '; '.join(cookie_parts),
        'act_sid': act_sid,
        'op_dfp': device_id,
        'sso_token': token,
        'missing': missing,
    }


# ------------------------------------------------------------------ 签名

def sign_text(text):
    """x-lemon-sign = md5(参数串 + 盐)。"""
    return md5((text + SIGN_SALT).encode('utf-8')).hexdigest()


def query_string(params):
    """GET 签名串：按键名排序后的 ``key=value``，以 ``&`` 连接，末尾无 ``&``。"""
    return '&'.join(f'{key}={params[key]}' for key in sorted(params))


def get_sign(params):
    return sign_text(query_string(params))


def body_text(body):
    """POST 签名串：等价于 JSON.stringify(body)（紧凑、无空格、保留插入顺序）。"""
    return json.dumps(body, separators=(',', ':'), ensure_ascii=False)


def post_sign(body):
    return sign_text(body_text(body))


# ------------------------------------------------------------------ 客户端

def _default_session():
    from workspace.http_transport import requests
    return requests.Session(impersonate='chrome')


class HebaoClient:
    """一个账号一次操作一个客户端实例；``authorization`` 缺失时不发任何请求。"""

    def __init__(self, authorization=None, *, session=None, session_factory=None, randint=None):
        self.authorization = authorization if isinstance(authorization, dict) else None
        self.cookie = ''
        self.op_dfp = ''
        self.sso_token = ''
        self.login_jrn = 'ACT6262'
        if self.authorization is not None:
            parsed = parse_authorization(self.authorization.get('cookie'), self.authorization.get('sso_token'))
            self.cookie = parsed['cookie']
            self.op_dfp = parsed['op_dfp']
            self.sso_token = parsed['sso_token']
            self.login_jrn = self.authorization.get('login_jrn') or 'ACT6262'
        self.session = session
        self.session_factory = session_factory or _default_session
        self.randint = randint or _random.randint
        self._logged_in = False
        self._login_attempted = False

    @property
    def authorized(self):
        # 查询只需 Cookie 里的 act_sid + BSFIT_DEVICEID；ssoToken 仅用于失效时的一次性换票。
        return bool(self.cookie)

    @contextmanager
    def connect(self):
        if self.session is None:
            self.session = self.session_factory()
        if self.cookie:
            self.session.headers['Cookie'] = self.cookie
        try:
            yield self
        finally:
            close = getattr(self.session, 'close', None)
            if callable(close):
                close()
            self.session = None

    # -------------------------------------------------------------- 请求

    def _activity(self, key):
        activity = ACTIVITIES.get(key)
        if activity is None:
            raise HebaoError('未知的和包活动。', 'UNKNOWN_ACTIVITY', 400)
        return activity

    def _check(self, response, value, *, writing=False):
        if not isinstance(value, dict):
            raise HebaoError('官方响应格式异常，未确认操作结果。', 'UPSTREAM_FORMAT', uncertain=writing)
        code = result_code(value)
        # 登录响应把标志放在顶层 body 里，其余响应在 body 子对象里
        payload = value.get('body') if isinstance(value.get('body'), dict) else {}
        if code in ('MKM50251', 'PCD10001') or response.status_code in (401, 403) or payload.get('loginFlag') is False:
            # 登录失效只允许用户主动恢复：这里不换票、不自动重登、不重放。
            raise HebaoError('和包登录态已失效，需要用户主动完成一次性授权；不会自动换票。',
                             'HEBAO_AUTH_REQUIRED', 401)
        if response.status_code != 200:
            raise HebaoError('官方响应异常，未确认操作结果。', 'UPSTREAM_FORMAT', uncertain=writing)
        if not code:
            # 缺结果码：既不能判成功也不能判拒绝，一律按结果不确定处理（保留待核实，不伪造成功）。
            raise HebaoError('官方未返回结果码，结果暂未核实，请刷新查询。', 'RESULT_UNCERTAIN', 502,
                             uncertain=True)
        if code not in SUCCESS_CODES:
            error = HebaoError(clean_message(value.get('msgInfo') or value.get('msg') or '官方暂未允许此操作'),
                               code or 'UPSTREAM_REJECTED', 409)
            error.definitive_rejection = writing
            raise error
        return payload

    def _send(self, method, path, *, params=None, body=None, writing=False, before_submit=None):
        if not self.authorized:
            raise HebaoError(AUTHORIZATION_MISSING, 'HEBAO_AUTHORIZATION_MISSING', 409)
        if self.session is None:
            raise HebaoError('和包会话尚未建立。', 'SESSION_MISSING', 409)
        url = f'{BASE}/{path}'
        headers = dict(BASE_HEADERS)
        if method == 'GET':
            query = {key: str(value) for key, value in (params or {}).items()}
            query['random'] = str(self.randint(0, 99999))
            headers[SIGN_HEADER] = get_sign(query)
            request_kwargs = {'params': query}
        else:
            payload = dict(body or {})
            payload['random'] = self.randint(0, 99999)
            headers[SIGN_HEADER] = post_sign(payload)
            request_kwargs = {'json': payload}
        if writing and before_submit is not None:
            before_submit()
        try:
            response = self.session.request(method, url, headers=headers, timeout=(10, 25),
                                            allow_redirects=False, **request_kwargs)
            value = response.json()
        except Exception as error:  # 传输层异常类型随桌面/Android 传输实现而不同
            raise HebaoError('官方结果暂未核实，请刷新查询。' if writing else '连接和包服务失败，请稍后刷新。',
                             'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK',
                             uncertain=writing) from error
        return self._check(response, value, writing=writing)

    def login(self):
        """使用活动页 SSO 令牌登录并绑定当前活动会话（只读登录，不提交业务）。

        ssoToken 是一次性短期票据（CREDTENTIAL 校验窗口约 600 秒），只在 Cookie 失效时按需使用一次。
        """
        if not self.authorized:
            raise HebaoError(AUTHORIZATION_MISSING, 'HEBAO_AUTHORIZATION_MISSING', 409)
        if not self.sso_token:
            raise HebaoError('和包登录态已失效，缺少一次性 ssoToken，需要用户重新抓包授权；不会自动换票。',
                             'HEBAO_AUTH_REQUIRED', 401)
        self._login_attempted = True
        body = {
            'jrnNo': self.login_jrn,
            'needRegisterFlag': True,
            'ssoToken': self.sso_token,
            'ydrzToken': '',
            'scene': '1',
            'random': self.randint(0, 99999),
        }
        response = self._send('POST', 'login-common/ssoTokenLogin', body=body)
        if response.get('loginFlag') is not True:
            raise HebaoError('和包登录态未确认，需要用户主动完成一次性授权；不会自动换票。',
                             'HEBAO_AUTH_REQUIRED', 401)
        self._logged_in = True
        return response

    def _call(self, activity_key, path, *, method='GET', params=None, body=None,
              writing=False, before_submit=None):
        activity = self._activity(activity_key)
        if writing and path not in WRITE_PATHS[activity_key]:
            raise HebaoError('该接口不是已核实的提交接口。', 'UNVERIFIED_WRITE_PATH', 409)
        if not writing and path not in READ_PATHS[activity_key]:
            raise HebaoError('该接口不是已核实的只读接口。', 'UNVERIFIED_READ_PATH', 409)

        def send():
            if method == 'GET':
                query = {'jrnNo': activity['jrn_no']}
                if self.op_dfp:
                    query['opDfp'] = self.op_dfp
                if params:
                    query.update({key: str(value) for key, value in params.items()})
                payload = None
            else:
                query = None
                payload = dict(body or {})
                payload.setdefault('jrnNo', activity['jrn_no'])
                if self.op_dfp:
                    payload.setdefault('opDfp', self.op_dfp)
            return self._send(method, f"{activity['group']}/{path}", params=query, body=payload,
                              writing=writing, before_submit=before_submit)

        # Cookie 里的 act_sid + BSFIT_DEVICEID 才是查询凭据；仅当官方明确判定失效时
        # 才用一次性 ssoToken 做一次只读恢复，且整个客户端实例最多一次，绝不自动重放提交。
        try:
            return send()
        except HebaoError as error:
            if (error.code == 'HEBAO_AUTH_REQUIRED' and not writing
                    and self.sso_token and not self._login_attempted):
                self.login()
                return send()
            raise

    # -------------------------------------------------------------- 只读

    def index(self, activity_key):
        return self._call(activity_key, 'index')

    def my_prize(self, activity_key='sign-exchange'):
        return self._call(activity_key, 'myPrize')

    def prize_detail(self, activity_key='sign-exchange'):
        return self._call(activity_key, 'prizeDetail')

    def calendar(self, activity_key='sign-exchange'):
        return self._call(activity_key, 'getCalendarInfo')

    def query_my_prize_info(self, activity_key):
        return self._call(activity_key, 'queryMyPrizeInfo')

    # -------------------------------------------------------------- 提交（结果不确定时不得重放）

    def sign(self, *, before_submit=None):
        return self._call('sign-exchange', 'sign', method='POST', writing=True, before_submit=before_submit)

    def register(self, *, before_submit=None):
        return self._call('sign-exchange', 'register', method='POST', writing=True, before_submit=before_submit)

    def exchange_coupon(self, prize_id=None, *, before_submit=None):
        body = {'prizeId': prize_id} if prize_id is not None else {}
        return self._call('sign-exchange', 'exchangeCoupon', method='POST', body=body,
                          writing=True, before_submit=before_submit)

    def claim_lead(self, *, before_submit=None):
        return self._call('lead-generation', 'checkLeadGenerationTargetUsers', method='POST',
                          writing=True, before_submit=before_submit)

    def join_new_year(self, *, before_submit=None):
        return self._call('new-year-red-packet', 'joinAndAward', method='POST',
                          writing=True, before_submit=before_submit)

    def verify_withdraw(self, *, before_submit=None):
        return self._call('new-year-red-packet', 'verifyWithdraw', method='POST',
                          writing=True, before_submit=before_submit)


# ------------------------------------------------------------------ 官方状态判据

def sign_state(body):
    """签到攒话费的官方判据（探针核实字段）。"""
    body = body if isinstance(body, dict) else {}
    return {
        'login': body.get('loginFlag'),
        'day_signed': body.get('daySignFlag') is True,
        'monthly_awarded': body.get('monthlySignAwardFlag') is True,
    }


def prize_state(body):
    """领奖类活动的官方判据；无法判定时返回 ``known=False``，调用方不得提交。"""
    body = body if isinstance(body, dict) else {}
    for key in ('receiveFlag', 'prizeFlag', 'hasPrize', 'awardedFlag'):
        if isinstance(body.get(key), bool):
            return {'known': True, 'received': body[key]}
    for key in ('prizeList', 'prizes', 'myPrizeList'):
        if isinstance(body.get(key), list):
            return {'known': True, 'received': bool(body[key])}
    return {'known': False, 'received': False}
