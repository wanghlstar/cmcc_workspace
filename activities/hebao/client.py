"""和包（ump.cmpay.com）活动协议客户端（纯 Python，无浏览器自动化）。

协议来源：探针实测（只读）与活动 bundle `static/js/app.1c0f2381.js`。

要点
----
* 基址是站点根 ``https://ump.cmpay.com/activities/v1/...``，不是 ``/front-msa``。
* 每个请求带 ``random``（0–99999），请求头 ``x-lemon-sign = md5(参数串 + 盐)``；
  GET 用排序后的 ``key=value&`` 串，POST 用 ``JSON.stringify(body)``（紧凑 JSON）。
  盐 ``w8xYidyt2DjT3dLV`` 是页面公开的协议常量。
* 登录失效码 ``MKM50251`` 只允许用户主动恢复，本客户端**不会**自动换票或重登。
* 和包是新的凭据域：没有授权（cookie）时，本客户端不发出任何请求。

未核实的部分（保守处理）
------------------------
* ``x-gry-type`` 的具体取值未核实，按 ``1`` 发送。
* 成功业务码集合未核实；无法识别的返回码一律按“官方拒绝”处理，绝不当作成功。
* 响应缺结果码字段（或结果码为空）时既不能判成功也不能判拒绝，一律按“结果不确定”处理。
* 每日 21 点抽奖接口未核实，本包不实现抽奖。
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
# 探针未核实成功码集合：只有下列取值才当作成功，其余按官方拒绝处理。
# 空/缺失结果码**不在**成功集合内：无法确认官方是否受理，必须按「结果不确定」处理。
SUCCESS_CODES = frozenset({'0', '0000', '000000', '200', 'SUCCESS', 'MKM0000', 'MKM00000'})
BASE_HEADERS = {
    'X-Requested-With': 'XMLHttpRequest',
    'x-gry-type': '1',
    'Accept': 'application/json',
    'Referer': ORIGIN + '/',
}
AUTHORIZATION_MISSING = '和包授权尚未接通，暂不能提交。'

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
    """取官方结果码；缺失或空值返回 ``''``（调用方必须按「结果不确定」处理，不得判成功）。"""
    for key in ('code', 'retCode', 'status'):
        raw = value.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (str, int)):
            continue
        text = str(raw).strip()
        if text:
            return text
    return ''


# ------------------------------------------------------------------ 签名

def sign_text(text):
    """x-lemon-sign = md5(参数串 + 盐)。"""
    return md5((text + SIGN_SALT).encode('utf-8')).hexdigest()


def query_string(params):
    """GET 签名串：按键名排序后的 ``key=value&`` 串。"""
    return ''.join(f'{key}={params[key]}&' for key in sorted(params))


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
        if self.authorization is not None:
            cookie = self.authorization.get('cookie')
            self.cookie = cookie.strip() if isinstance(cookie, str) else ''
        self.session = session
        self.session_factory = session_factory or _default_session
        self.randint = randint or _random.randint

    @property
    def authorized(self):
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

    def _params(self, activity, extra=None):
        params = {'jrnNo': activity['jrn_no'], activity['rule_key']: activity['rule_id'],
                  'random': str(self.randint(0, 99999))}
        if extra:
            params.update({key: str(value) for key, value in extra.items()})
        return params

    def _call(self, activity_key, path, *, method='GET', params=None, body=None,
              writing=False, before_submit=None):
        activity = self._activity(activity_key)
        if not self.authorized:
            raise HebaoError(AUTHORIZATION_MISSING, 'HEBAO_AUTHORIZATION_MISSING', 409)
        if writing and path not in WRITE_PATHS[activity_key]:
            raise HebaoError('该接口不是已核实的提交接口。', 'UNVERIFIED_WRITE_PATH', 409)
        if not writing and path not in READ_PATHS[activity_key]:
            raise HebaoError('该接口不是已核实的只读接口。', 'UNVERIFIED_READ_PATH', 409)
        if self.session is None:
            raise HebaoError('和包会话尚未建立。', 'SESSION_MISSING', 409)
        url = f"{BASE}/{activity['group']}/{path}"
        headers = dict(BASE_HEADERS)
        if method == 'GET':
            query = self._params(activity, params)
            headers[SIGN_HEADER] = get_sign(query)
            request_kwargs = {'params': query}
        else:
            payload = dict(body or {})
            payload.setdefault('jrnNo', activity['jrn_no'])
            payload.setdefault(activity['rule_key'], activity['rule_id'])
            payload['random'] = self.randint(0, 99999)
            headers[SIGN_HEADER] = post_sign(payload)
            headers['Content-Type'] = 'application/json'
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
        if not isinstance(value, dict):
            raise HebaoError('官方响应格式异常，未确认操作结果。', 'UPSTREAM_FORMAT', uncertain=writing)
        code = result_code(value)
        payload = value.get('body') if isinstance(value.get('body'), dict) else (
            value.get('data') if isinstance(value.get('data'), dict) else {})
        if code == LOGIN_INVALID_CODE or response.status_code in (401, 403) or payload.get('loginFlag') is False:
            # 只允许用户主动恢复：这里不换票、不重登、不重放。
            raise HebaoError('和包登录态已失效，需要用户主动完成一次性授权；不会自动换票。',
                             'HEBAO_AUTH_REQUIRED', 401)
        if response.status_code != 200:
            raise HebaoError('官方响应异常，未确认操作结果。', 'UPSTREAM_FORMAT', uncertain=writing)
        if not code:
            # 缺结果码：既不能判成功也不能判拒绝，一律按结果不确定处理（保留待核实，不伪造成功）。
            raise HebaoError('官方未返回结果码，结果暂未核实，请刷新查询。', 'RESULT_UNCERTAIN', 502,
                             uncertain=True)
        if code not in SUCCESS_CODES:
            error = HebaoError(clean_message(value.get('msg') or value.get('message') or '官方暂未允许此操作'),
                               code or 'UPSTREAM_REJECTED', 409)
            error.definitive_rejection = writing
            raise error
        return payload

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
