"""咪咕阅读「悦看随行」纯 Python 协议客户端。

只读：GET https://sx.cmread.com/nap/p/yksxlhl.jsp?z=1&vt=9&t=<毫秒>
写（受控）：GET https://sx.cmread.com + 服务端下发的 raffleUrl + "&acId=8"

会话链（实测）：APP getBigNetToken(sourceId=012032) → sx.cmread.com loginCallback（不跟随跳转）
→ POST sx.cmread.com isLogin 校验。n.cmread.com 的 loginCallback 不校验 token，禁止使用。

本模块不发送短信、不调用 refresh()/refreshSession、不做任何浏览器自动化。
"""
from __future__ import annotations

import base64
import json
import re
import time
from datetime import datetime, timedelta, timezone
from threading import Lock
from urllib.parse import quote, urlsplit, parse_qsl

SHANGHAI = timezone(timedelta(hours=8))

SX = 'https://sx.cmread.com'
ENTRY = 'https://n.cmread.com/nap/p/yksxlhl.jsp?z=1&cm=D0022782'
PLUGIN_PATH = '/nap/p/yksxlhl.jsp'
LOGIN_CALLBACK = SX + '/migu-bportal/book/pcenter/loginCallback'
IS_LOGIN = SX + '/migu-bportal/book/pcenter/isLogin'
SOURCE_ID = '012032'
MOBILE_UA = ('Mozilla/5.0 (Linux; Android 13; 2210132C) AppleWebKit/537.36 (KHTML, like Gecko) '
             'Chrome/120.0.0.0 Mobile Safari/537.36')
XHR = {'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json, text/plain, */*'}
CLIENT_HEADER_COOKIES = ('cltk', 'x-user-id', 'UserId', 'x-tokenid', 'x-random', 'x-timestamp')

PLUGINS = {
    '1026687': {'title': '领 2GB 流量', 'cycle': 'weekly', 'needs_draw_left': True,
                'period_label': '每周一次（0 点更新库存）'},
    '1026688': {'title': '每日抽话费好礼', 'cycle': 'daily', 'needs_draw_left': False,
                'period_label': '每日一次'},
}
TEXT_KEYS = ('received', 'readSuccess', 'noPrize', 'readtimeText', 'otherText', 'noLotteryDesc',
             'cardBtn', 'noBookBtn')
PRIZE_TYPES = {36: '流量券', 37: '话费券'}
SERVICE_UNAVAILABLE = '1001000001'
RESULT_OK = '200'
RESULT_IDEMPOTENT = '1014000014'
RESULT_NOT_LOGIN = '1004030002'
# 官方明确拒绝：顶层 messageDesc 为「今日奖品已抽完，下次再来吧」，本次提交未生效
# （2026-12-23 实测 1026687，写后只读复查次数未变化）。
RESULT_SOLD_OUT = '12'
COUPON_ARRIVAL_NOTE = '预计 15 分钟内到账，请在中国移动客户端-我的-卡券查看。'
MANUAL_VERIFICATION_NOTE = '官方要求先完成短信验证，纯协议不会发送验证码；请在官方页面人工完成后再来查询。'
RULES = [
    '活动时间：2025年11月28日 - 2027年02月28日。',
    '【2026年12月1日起】登录活动页可领 2GB 流量日包券，每用户每周一次，0 点更新库存；当日领完提示「今日奖品已抽完，下次再来吧」，用过机会显示「本周已参与」。',
    '抽奖：100 元话费兑换券 / 6 元话费兑换券 / 100MB 通用流量券，同一用户每日一次。',
    '卡券 48 小时内到账，在中国移动客户端-我的-卡券查看；有效期 3 天（旧规则）/ 7 天（新规则）；话费加赠券需充值满 10 元；流量日包券兑换后 24 小时内有效。',
    '仅限中国移动客户（不含港澳台）；机器卡、行业卡、互联网账号、异网号码不可参加；号码需状态正常；30 天内两类券最多使用 30 次。',
]

_SESSION_LOCKS: dict[str, Lock] = {}
_SESSION_LOCKS_GUARD = Lock()


class CmreadError(Exception):
    def __init__(self, message, code='', status=400, *, uncertain=False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.uncertain = uncertain


def clean_message(value):
    """脱敏：手机号前 3 后 4，URL 里的令牌只留字段名。"""
    text = str(value)
    text = re.sub(r'(?<!\d)1[3-9]\d{9}(?!\d)',
                  lambda match: match.group()[:3] + '****' + match.group()[-4:], text)
    text = re.sub(r'([?&](?:t|token|ticket|targetUrl|_at|_ts)=)[^&\s"\']+', r'\1<TOKEN>', text)
    return text[:500]


def mask_phone(phone):
    phone = str(phone or '')
    return phone[:3] + '****' + phone[-4:] if len(phone) == 11 else ''


def _int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _text(value):
    return '' if value is None else str(value)


def _json(response):
    text = getattr(response, 'text', '') or ''
    try:
        payload = json.loads(text)
    except ValueError:
        try:
            payload = response.json()
        except Exception as error:  # noqa: BLE001 - 响应不可解析时按未知处理
            raise CmreadError('官方响应不是可解析的 JSON。', 'BAD_RESPONSE', 502) from error
    if isinstance(payload, dict) and isinstance(payload.get('wpnrt'), str):
        try:
            payload = json.loads(base64.b64decode(payload['wpnrt']).decode('utf-8'))
        except Exception as error:  # noqa: BLE001
            raise CmreadError('官方响应中的 wpnrt 无法解析。', 'BAD_RESPONSE', 502) from error
    if not isinstance(payload, dict):
        raise CmreadError('官方响应格式不正确。', 'BAD_RESPONSE', 502)
    return payload


def parse_plugin(raw, plugin_id):
    """把 vt=9 响应里某个插件的原始节点整理成页面/门禁使用的结构。"""
    node = (raw or {}).get(plugin_id) or {}
    data = node.get('data') if isinstance(node.get('data'), dict) else {}
    activities = data.get('activityList') if isinstance(data.get('activityList'), list) else []
    activity = activities[0] if activities and isinstance(activities[0], dict) else {}
    extend = data.get('extend_parm') if isinstance(data.get('extend_parm'), dict) else {}
    prizes = []
    for prize in (activity.get('prizeList') or []) if isinstance(activity.get('prizeList'), list) else []:
        if not isinstance(prize, dict):
            continue
        prize_type = _int(prize.get('type'))
        prizes.append({
            'name': _text(prize.get('prizeName')),
            'type': prize_type,
            'type_label': PRIZE_TYPES.get(prize_type, ''),
            'level_id': _text(prize.get('levelId')),
            'value': _text(prize.get('prizeValue')),
            'left': _int(prize.get('prizeLeftNumber')),
            'total': _int(prize.get('prizeNumber')),
        })
    texts = {}
    for source in (data, data.get('texts') if isinstance(data.get('texts'), dict) else {}):
        for key in TEXT_KEYS:
            if source.get(key):
                texts[key] = clean_message(source[key])
    service_status = _text(node.get('status'))
    return {
        'plugin': plugin_id,
        'title': PLUGINS.get(plugin_id, {}).get('title', plugin_id),
        'service_status': service_status,
        'service_message': clean_message(node.get('messageDesc') or ''),
        'service_available': service_status == RESULT_OK,
        'lottory_id': _text(data.get('lottoryId') or activity.get('lottoryId') or activity.get('activityId')),
        'activity_name': _text(activity.get('name')),
        'activity_status': _text(activity.get('status')),
        'draw_left': _int(activity.get('drawLeft')),
        'drawed_times': _int(activity.get('drawedTimes')),
        'daily_left': _int(data.get('dailyLeftCounts')),
        'check_rule_type': _int(data.get('checkRuleType')),
        'check_result': _text(data.get('checkResult')),
        'read_time_condition': _text(data.get('readTimeCondition')),
        'need_read_time': _text(data.get('needReadTime')),
        'is_verify': _text(extend.get('isVerify')),
        'verify_business': clean_message(extend.get('businessName') or ''),
        'verify_desc': clean_message(extend.get('businessDesc') or ''),
        'start_time': _text(activity.get('startTime')),
        'end_time': _text(activity.get('endTime')),
        'raffle_url': _text(data.get('raffleUrl')),
        'prizes': prizes,
        'texts': texts,
    }


def _aware(value):
    """官方时间可能是无时区字符串，按北京时间解释。"""
    moment = datetime.fromisoformat(str(value).strip())
    return moment if moment.tzinfo else moment.replace(tzinfo=SHANGHAI)


def evaluate(plugin_id, state, now):
    """写前置门禁：返回 {'ok', 'reasons', 'manual_verification'}。"""
    reasons = []
    if not state.get('service_available'):
        reasons.append('插件服务不可用（%s）。' % (state.get('service_status') or '未知'))
    if state.get('is_verify') == '1':
        return {'ok': False, 'reasons': [MANUAL_VERIFICATION_NOTE], 'manual_verification': True}
    if state.get('activity_status') != '1':
        reasons.append('活动状态不是进行中（status=%s）。' % (state.get('activity_status') or '空'))
    if state.get('check_rule_type') != 0:
        reasons.append('官方判定不符合参与条件（checkRuleType=%s）。' % state.get('check_rule_type'))
    if state.get('check_result') in ('1', '2', '3'):
        reasons.append('官方资格校验未通过（checkResult=%s）。' % state.get('check_result'))
    daily_left = state.get('daily_left')
    if daily_left is None or daily_left <= 0:
        reasons.append('官方剩余次数为 0 或未下发（dailyLeftCounts=%s）。' % state.get('daily_left'))
    if PLUGINS.get(plugin_id, {}).get('needs_draw_left'):
        draw_left = state.get('draw_left')
        if draw_left is None or draw_left <= 0:
            reasons.append('官方剩余抽奖次数为 0（drawLeft=%s）。' % state.get('draw_left'))
    try:
        start = _aware(state.get('start_time') or '')
        end = _aware(state.get('end_time') or '')
        if not start <= now <= end:
            reasons.append('当前时间不在活动期内（%s ~ %s）。' % (state.get('start_time'), state.get('end_time')))
    except (TypeError, ValueError):
        reasons.append('官方未下发可解析的活动时间。')
    if not state.get('raffle_url'):
        reasons.append('官方未下发抽奖地址（raffleUrl 为空）。')
    return {'ok': not reasons, 'reasons': reasons, 'manual_verification': False}


def build_claim_url(raffle_url):
    """服务端下发的 raffleUrl 原样透传（t 不改写），只追加 acId=8。"""
    if not raffle_url or not raffle_url.startswith('/'):
        raise CmreadError('官方未下发抽奖地址，已停止提交。', 'RAFFLE_URL_MISSING', 409)
    return SX + raffle_url + ('&' if '?' in raffle_url else '?') + 'acId=8'


def claim_url_token(url):
    """取回 URL 里的 t（仅用于测试断言与脱敏展示）。"""
    for key, value in parse_qsl(urlsplit(url).query, keep_blank_values=True):
        if key == 't':
            return value
    return ''


class Session:
    """按账号保存的 .cmread.com Cookie（只保存字段名到值，不外泄）。"""

    def __init__(self, cookies=None, expires=None, user_id='', saved_at=0):
        self.cookies = dict(cookies or {})
        self.expires = dict(expires or {})
        self.user_id = user_id
        self.saved_at = saved_at

    @classmethod
    def load(cls, data):
        if not isinstance(data, dict):
            return None
        cookies = data.get('cookies')
        if not isinstance(cookies, dict) or not cookies:
            return None
        expires = data.get('expires') if isinstance(data.get('expires'), dict) else {}
        return cls({str(k): str(v) for k, v in cookies.items()},
                   {str(k): float(v) for k, v in expires.items() if isinstance(v, (int, float))},
                   str(data.get('user_id') or ''), data.get('saved_at') or 0)

    def dump(self):
        return {'cookies': dict(self.cookies), 'expires': dict(self.expires),
                'user_id': self.user_id, 'saved_at': self.saved_at}

    def header(self):
        return '; '.join(f'{name}={value}' for name, value in self.cookies.items())

    def expired(self, now_ts):
        """以官方下发的 _at 过期时间为准；没有 _at 时不主动判过期，交给 isLogin 判定。"""
        at = self.expires.get('_at')
        return bool(at) and now_ts >= at


def _transport():
    from workspace.http_transport import requests  # 延迟导入：离线单测不依赖真实 HTTP 客户端
    try:
        return requests.Session(impersonate='chrome')
    except TypeError:
        return requests.Session()


def _mint_token(credentials, phone):
    from workspace.accounts.login import AppLoginSession
    from workspace.accounts.tokens import fetch_big_net_token
    flow = AppLoginSession.from_credentials(credentials)
    code, token, _ = fetch_big_net_token(flow, source_id=SOURCE_ID, url=ENTRY, phone=phone)
    if not token:
        raise CmreadError('APP 换票未通过（%s），未建立活动会话。' % clean_message(code),
                          'TOKEN_MINT_FAILED', 502)
    return token


class CmreadClient:
    """单账号客户端：会话复用、只读拉取、受控写。"""

    def __init__(self, login_id, *, credentials, storage=None, http=None, mint=None,
                 now=None, clock=None, session_scope='session'):
        self.login_id = login_id
        self.credentials = credentials
        self.storage = storage
        self.http = http
        self.mint = mint or _mint_token
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.clock = clock or time.time
        self.session_scope = session_scope
        self._memory = {}

    # ------------------------------------------------------------ 会话
    def _lock(self):
        with _SESSION_LOCKS_GUARD:
            return _SESSION_LOCKS.setdefault(self.login_id, Lock())

    def _load_session(self):
        if self.storage is None:
            return Session.load(self._memory.get(self.login_id))
        return Session.load(self.storage.load_credentials(self.session_scope, self.login_id))

    def _save_session(self, session):
        session.saved_at = self.clock()
        if self.storage is None:
            self._memory[self.login_id] = session.dump()
        else:
            self.storage.save_credentials(self.session_scope, self.login_id, session.dump())

    def _session(self):
        if self.http is None:
            self.http = _transport()
        return self.http

    def _absorb(self, response, session):
        headers = getattr(response, 'headers', None)
        raw = []
        if headers is not None:
            getter = getattr(headers, 'get_list', None)
            if callable(getter):
                raw = list(getter('set-cookie') or [])
            elif headers.get('set-cookie'):
                raw = [headers.get('set-cookie')]
        for line in raw:
            parts = [part.strip() for part in str(line).split(';')]
            if not parts or '=' not in parts[0]:
                continue
            name, _, value = parts[0].partition('=')
            session.cookies[name.strip()] = value.strip()
            for attribute in parts[1:]:
                key, _, attr_value = attribute.partition('=')
                if key.strip().lower() == 'expires' and attr_value.strip():
                    try:
                        session.expires[name.strip()] = datetime.strptime(
                            attr_value.strip(), '%a, %d %b %Y %H:%M:%S %Z').replace(
                                tzinfo=timezone.utc).timestamp()
                    except ValueError:
                        pass
        jar = getattr(response, 'cookies', None)
        if jar is not None:
            try:
                items = list(dict(jar).items())
            except (TypeError, ValueError):
                items = []
            for name, value in items:
                session.cookies[str(name)] = str(value)

    def _headers(self, session, extra=None):
        headers = {'User-Agent': MOBILE_UA, 'Referer': ENTRY, 'Cookie': session.header()}
        headers.update(extra or {})
        return headers

    def _verify(self, session):
        """POST sx.cmread.com isLogin；返回官方确认的登录信息，未登录返回 None。"""
        headers = dict(XHR)
        headers.update({'CpID': '1', 'Dev-Resolution': '393*873'})
        for name in CLIENT_HEADER_COOKIES:
            value = session.cookies.get(name)
            if value:
                headers[name] = value
        response = self._session().post(IS_LOGIN, data={}, allow_redirects=False,
                                        headers=self._headers(session, headers))
        self._absorb(response, session)
        if getattr(response, 'status_code', 0) != 200:
            return None
        try:
            payload = _json(response)
        except CmreadError:
            return None
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        info = data.get('userInfo') if isinstance(data.get('userInfo'), dict) else {}
        if _text(payload.get('code')) != '200' or not info.get('userId'):
            return None
        return {'user_id': _text(info.get('userId')), 'uid': _text(data.get('uid'))}

    def _establish(self):
        credentials = self.credentials(self.login_id) or {}
        phone = credentials.get('phone') or ''
        if not phone:
            raise CmreadError('账号缺少手机号，无法建立活动会话。', 'APP_LOGIN_REQUIRED', 401)
        token = self.mint(credentials, phone)
        session = Session()
        entry = self._session().get(ENTRY, allow_redirects=True, headers=self._headers(session))
        self._absorb(entry, session)
        url = (LOGIN_CALLBACK + '?token=ANDT' + quote(token, safe='')
               + '&callbackURL=' + quote(ENTRY, safe=''))
        callback = self._session().get(url, allow_redirects=False,
                                       headers=self._headers(session, XHR))
        self._absorb(callback, session)
        if getattr(callback, 'status_code', 0) not in (200, 302):
            raise CmreadError('活动登录回调未通过（HTTP %s）。' % getattr(callback, 'status_code', 0),
                              'SESSION_NOT_ESTABLISHED', 502)
        info = self._verify(session)
        if info is None:
            raise CmreadError('活动会话建立后官方未确认登录。', 'SESSION_NOT_ESTABLISHED', 502)
        session.user_id = info['user_id']
        self._save_session(session)
        return session

    def session(self, *, force=False):
        """复用有效会话；仅在缺失、_at 过期或 isLogin 明确失效时换票一次（并发合并）。"""
        with self._lock():
            saved = None if force else self._load_session()
            if saved is not None and not saved.expired(self.clock()):
                info = self._verify(saved)
                if info is not None:
                    saved.user_id = info['user_id']
                    self._save_session(saved)
                    return saved
            return self._establish()

    def drop_session(self):
        if self.storage is None:
            self._memory.pop(self.login_id, None)
            return
        self.storage.delete_credentials(login_id=self.login_id, scope=self.session_scope)

    # ------------------------------------------------------------ 只读
    def fetch(self):
        session = self.session()
        url = SX + PLUGIN_PATH + '?z=1&vt=9&t=' + str(int(self.clock() * 1000))
        response = self._session().get(url, allow_redirects=False, headers=self._headers(session))
        if getattr(response, 'status_code', 0) != 200:
            raise CmreadError('插件数据拉取失败（HTTP %s）。' % getattr(response, 'status_code', 0),
                              'PLUGIN_PAGE_FAILED', 502)
        return _json(response)

    def state(self, plugin_id):
        return parse_plugin(self.fetch(), plugin_id)

    # ------------------------------------------------------------ 写（受控）
    def claim(self, plugin_id, *, before_submit=None):
        """先重拉 vt=9 取最新 raffleUrl，再提交一次 GET。GET 即写，禁止重放。"""
        fresh = self.state(plugin_id)
        decision = evaluate(plugin_id, fresh, self.now())
        if decision['manual_verification']:
            raise CmreadError(MANUAL_VERIFICATION_NOTE, 'VERIFICATION_REQUIRED', 409)
        if not decision['ok']:
            raise CmreadError('；'.join(decision['reasons']), 'GATE_BLOCKED', 409)
        url = build_claim_url(fresh['raffle_url'])
        session = self.session()
        if before_submit is not None:
            before_submit()
        try:
            response = self._session().get(url, allow_redirects=False,
                                           headers=self._headers(session, XHR))
        except Exception as error:  # noqa: BLE001 - 请求已发出，结果不确定
            raise CmreadError('领取请求中断，结果不确定；不会自动重试。', 'SUBMISSION_UNKNOWN', 502,
                              uncertain=True) from error
        if getattr(response, 'status_code', 0) != 200:
            raise CmreadError('领取请求返回 HTTP %s，结果不确定；不会自动重试。'
                              % getattr(response, 'status_code', 0), 'SUBMISSION_UNKNOWN', 502,
                              uncertain=True)
        try:
            payload = _json(response)
        except CmreadError as error:
            error.uncertain = True
            raise
        data = payload.get('data') if isinstance(payload.get('data'), dict) else {}
        return {'before': fresh, 'url': url, 'status': _text(payload.get('status')),
                'message': clean_message(payload.get('messageDesc') or payload.get('message') or ''),
                'data': data}
