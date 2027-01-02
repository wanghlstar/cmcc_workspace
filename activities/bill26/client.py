"""2026 年度通信人设（act-bill26）纯协议客户端。

会话建立与 ``recharge.cmcc.ActivityClient._connect_app`` 同构（qwhdsso appTokenLogin），
但完全在本包内实现，不修改 ``recharge/cmcc.py``；只复用其 ``APP_UA``。

只读接口：userInfo / entry / matchList / rewardList / prizes
页面主数据装载：prepare（官方进入页面即与 entry / rewardList 并发调用，早于用户点「同意」）
写接口（结果不确定时绝不重放）：authReport / submit / draw / match / ackEvent
幂等头只有 draw 与 submit 带，且每题 / 每次抽奖现生成；prepare / match / ackEvent 官方不带。
authReport 是官方同意页在用户勾选同意后调用的授权确认，仅由本地页面的显式确认触发；
openReport 是打开报告埋点，本包不调用。
"""
from contextlib import contextmanager
import random
import re
import threading
import time

from recharge.cmcc import APP_UA
from workspace.feature_runtime import feature_running
from workspace.http_transport import requests

ORIGIN = 'https://wx.10086.cn'
ACTIVITY = '1026120226'
ENTRY = ORIGIN + '/hlwyxhdhub/act-bill26/' + ACTIVITY
PAGE = ORIGIN + '/hlwyxhdhub/act-bill26/index.html'
BASE = ORIGIN + '/hlwyxhdhub/api/bill26/'
SCOPE = 'bill26'

READ_ENDPOINTS = ('userInfo', 'entry', 'matchList', 'rewardList', 'prizes')
WRITE_ENDPOINTS = ('prepare', 'authReport', 'submit', 'draw', 'match', 'ackEvent')
# 官方前端一律 "0" === String(code)；SUCCESS 只出现在规则页 prelogin，200 不是本活动 API 的成功码。
SUCCESS_CODES = ('0',)
# 只有 draw 与 submit 带 Idempotency-Key；官方每题 / 每次抽奖都新生成，成功后清空。
IDEMPOTENT_ENDPOINTS = ('draw', 'submit')
# 官方对同一 URL 的在途请求直接 cancel，1.5 秒内的重复请求丢弃（resolve {code:"Cancel"}）。
SAME_ENDPOINT_INTERVAL = 1.5

LOGIN_PATH = re.compile(r"var\s+loginPath\s*=\s*['\"]([^'\"]+)['\"]")
PHONE = re.compile(r'1[3-9]\d{9}')
REPORT_ID = re.compile(r'^[A-Za-z0-9]{8}$')
INELIGIBLE_WORDS = ('不符合', '不满足', '无资格', '没有资格', '未满足', '不在活动', '非活动用户')
DRAW_EXHAUSTED_WORDS = ('NO_TICKET', '抽奖券不足', '次数不足', '次数已用完', '机会已用完',
                        '机会已用尽', '已抽过', '已参与', '无抽奖机会', '没有机会', '明天再来')
_KEY_ALPHABET = 'abcdefghijklmnopqrstuvwxyz0123456789'


def clean_message(value):
    return PHONE.sub(lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


class Bill26Error(Exception):
    def __init__(self, message, code='BILL26_ERROR', status=400, *, uncertain=False):
        super().__init__(message)
        self.message = str(message)
        self.code = code
        self.status = status
        self.uncertain = uncertain
        self.definitive_rejection = False
        self.operation = ''

    def __str__(self):
        return self.message


def _int(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return 0


def _first(source, *keys):
    if not isinstance(source, dict):
        return None
    for key in keys:
        if key in source and source[key] not in (None, ''):
            return source[key]
    return None


def _fresh_idempotency_key():
    """官方格式 ``Date.now() + "-" + 8 位随机``：每题 / 每次抽奖现生成，成功后清空。

    不用「账号 + 操作 + 目标 + 当天」的稳定键：官方按幂等键返回缓存结果，稳定键会拿到旧结果。
    """
    return f"{int(time.time() * 1000)}-{''.join(random.choices(_KEY_ALPHABET, k=8))}"


def parse_quiz(quiz):
    """归一化 ``prepare.data.quiz``：题目一次性下发、页面内翻页，不再每题请求一次。

    官方题目项：qid / sort（题号，1 起）/ title / options[{key,text}] / answerDesc。
    官方未返回的字段如实留空；``answered`` 只按官方续答口径（answeredCount 之前的题号）判断。
    """
    questions = quiz.get('questions') if isinstance(quiz, dict) else None
    raw_count = quiz.get('answeredCount') if isinstance(quiz, dict) else None
    answered_count = _int(raw_count) if raw_count is not None else None
    rows = []
    for item in questions if isinstance(questions, list) else []:
        if not isinstance(item, dict):
            continue
        qid, sort = item.get('qid'), item.get('sort')
        options = []
        for option in item.get('options') if isinstance(item.get('options'), list) else []:
            if isinstance(option, dict):
                key, text = option.get('key'), option.get('text')
                options.append({'value': '' if key is None else str(key),
                                'label': '' if text is None else str(text)})
        answered = None
        if sort is not None and answered_count is not None:
            answered = _int(sort) <= answered_count
        rows.append({
            'qid': str(qid) if qid is not None else '',
            'sort': _int(sort) if sort is not None else None,
            'question': str(item.get('title') or ''),
            'options': options,
            'analysis': str(item.get('answerDesc') or ''),
            'answered': answered,
        })
    return rows


def parse_prepare(data):
    """归一化 ``prepare`` 响应（报告 + 全部题目 + 券数）；字段缺失时如实留空，不猜字段。"""
    data = data if isinstance(data, dict) else {}
    report = data.get('report') if isinstance(data.get('report'), dict) else {}
    quiz = data.get('quiz') if isinstance(data.get('quiz'), dict) else {}
    fields = report.get('fields') if isinstance(report.get('fields'), dict) else {}
    tickets, answered, correct = data.get('ticketCount'), quiz.get('answeredCount'), quiz.get('correctCount')
    return {
        'report_id': str(report.get('reportId') or ''),
        'identity_tag': str(report.get('identityTag') or ''),
        'fields': {key: fields[key] for key in
                   ('dataTotal', 'years', 'roamCityNum', 'yearsDays', 'joinDate') if key in fields},
        'questions': parse_quiz(quiz),
        'answered_count': _int(answered) if answered is not None else None,
        'correct_count': _int(correct) if correct is not None else None,
        'tickets': _int(tickets) if tickets is not None else None,
        'raw_keys': sorted(str(key) for key in data)[:40],
    }


def parse_entry(data):
    """归一化 ``entry`` 响应；官方 entry 不含题目（题目在 prepare），未核实的字段不臆造。"""
    data = data if isinstance(data, dict) else {}
    flow = data.get('flow') if isinstance(data.get('flow'), dict) else {}
    events = data.get('newMatchEvents') if isinstance(data.get('newMatchEvents'), dict) else {}
    tickets = data.get('ticketCount')
    answered = flow.get('answeredCount')
    daily = data.get('dailyTicket') if isinstance(data.get('dailyTicket'), dict) else {}
    share = data.get('shareCommand') if isinstance(data.get('shareCommand'), dict) else {}
    can_draw = data.get('canDraw')
    return {
        # 官方实测 flow 为 {questionCount,total,nextQid,status}，没有 answeredCount；
        # 续答进度实际取 prepare.quiz.answeredCount，缺失时如实留空。
        'answered_count': _int(answered) if answered is not None else None,
        'flow_status': str(_first(flow, 'status') or ''),
        'flow_total': _int(_first(flow, 'total')),
        'next_qid': str(_first(flow, 'nextQid') or ''),
        'tickets': _int(tickets) if tickets is not None else None,
        'matched_today': bool(_first(data, 'matchedToday')),
        'new_match_events': _int(_first(events, 'count', 'size')) if events else 0,
        'new_match_tickets': _int(_first(events, 'ticketCount')) if events else 0,
        'can_draw': can_draw if isinstance(can_draw, bool) else None,
        'stock': _int(_first(data, 'stock')),
        'activity_state': str(_first(data, 'activityState') or ''),
        'report_ready': bool(data.get('reportReady')),
        'daily_ticket_granted': bool(daily.get('grantedToday')) if daily else None,
        'daily_ticket_eligible': bool(daily.get('eligible')) if daily else None,
        'share_command': str(clean_message(_first(share, 'commandText', 'copyText') or '')),
        'share_link': str(_first(share, 'activityLink') or ''),
        'raw_keys': sorted(str(key) for key in data)[:40],
    }


_MATCH_GROUPS = (('pending', 'pendItems'), ('success', 'successItems'), ('expired', 'expiredItems'))


def parse_match_list(data):
    """归一化 ``matchList`` 的三组记录；只读官方字段名，未返回的如实留空。"""
    data = data if isinstance(data, dict) else {}
    rows = []
    for group, key in _MATCH_GROUPS:
        items = data.get(key)
        for item in items if isinstance(items, list) else []:
            if not isinstance(item, dict):
                continue
            rows.append({
                'group': group,
                'report_id': str(item.get('reportId') or ''),
                'phone_masked': clean_message(item.get('phoneMask') or ''),
                'match_time': str(item.get('matchTime') or ''),
                'event_id': str(item.get('eventId') or ''),
                'ticket_granted': bool(item.get('ticketGranted')),
            })
    return rows


def parse_match_state(data):
    """归一化 ``matchList`` 的配额与本人暗号（官方实测字段）。"""
    data = data if isinstance(data, dict) else {}
    quota = data.get('quota') if isinstance(data.get('quota'), dict) else {}
    me = data.get('me') if isinstance(data.get('me'), dict) else {}
    counts = data.get('counts') if isinstance(data.get('counts'), dict) else {}
    return {
        'my_report_id': str(_first(me, 'reportId') or ''),
        'my_tag': str(_first(me, 'identityTag') or ''),
        'round_no': _int(_first(quota, 'roundNo')),
        'round_limit': _int(_first(quota, 'roundLimit')),
        'input_limit': _int(_first(quota, 'inputLimit')),
        'input_used': _int(_first(quota, 'inputUsed')),
        'matched_limit': _int(_first(quota, 'matchedLimit')),
        'round_matched': _int(_first(quota, 'roundMatched')),
        'matched_today': bool(quota.get('matchedToday')) if quota else None,
        'pending_count': _int(_first(counts, 'pending')),
        'success_count': _int(_first(counts, 'success')),
        'expired_count': _int(_first(counts, 'expired')),
        'ticket_count': _int(_first(data, 'ticketCount')) if 'ticketCount' in data else None,
    }


def parse_prizes(data):
    """官方 ``prizes`` 的 data 直接是数组；status 枚举未确认，原样返回不翻译。"""
    items = data if isinstance(data, list) else []
    rows = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rows.append({
            'name': str(_first(item, 'name', 'prizeName') or ''),
            'status': str(item.get('status') if item.get('status') is not None else ''),
            'amount': item.get('amount'),
            'won_at': str(item.get('getTime') if item.get('getTime') is not None else ''),
            'is_physical': bool(item.get('isPhysical')) if 'isPhysical' in item else None,
        })
    return rows


class Bill26Client:
    """官方 wx.10086.cn act-bill26 客户端（纯 Python 协议，无浏览器自动化）。"""

    def __init__(self, credentials_provider, *, credential_cache=None, session_factory=None):
        self.credentials_provider = credentials_provider
        self.credential_cache = credential_cache
        self.session_factory = session_factory or (lambda: requests.Session(impersonate='chrome'))
        self.session = None
        self.snapshot = None
        self.user = None
        self._endpoints = {}

    # ------------------------------------------------------------ 会话建立

    @staticmethod
    def _official_url(value, base=ENTRY):
        from urllib.parse import urljoin, urlsplit
        target = urljoin(base, value)
        parsed = urlsplit(target)
        if parsed.scheme != 'https' or parsed.netloc != 'wx.10086.cn' or parsed.username or parsed.password:
            raise Bill26Error('官方返回了不支持的跳转地址。', 'APP_SSO_REDIRECT', 502)
        return target

    @classmethod
    def _follow(cls, client, url):
        for _ in range(10):
            url = cls._official_url(url)
            response = client.get(url, timeout=(10, 20), allow_redirects=False)
            if response.status_code in {301, 302, 303, 307, 308}:
                url = cls._official_url(response.headers.get('location', ''), url)
                continue
            if response.status_code != 200:
                raise Bill26Error(f'活动入口 HTTP {response.status_code}。', 'APP_SSO_HTTP', 502)
            return response
        raise Bill26Error('活动登录跳转次数过多。', 'APP_SSO_REDIRECT', 502)

    def _snapshot(self):
        if self.credentials_provider is None:
            raise Bill26Error('没有可复用的 APP 凭据，请在账号管理登录。', 'APP_LOGIN_REQUIRED', 401)
        snapshot = self.credentials_provider()
        if not snapshot:
            raise Bill26Error('共享账号已退出或不存在，请重新选择账号。', 'APP_LOGIN_REQUIRED', 401)
        if not isinstance(snapshot, dict) or not isinstance(snapshot.get('profile') or {}, dict):
            raise Bill26Error('共享账号凭据格式无效，请稍后重试。', 'APP_CREDENTIALS_UNAVAILABLE', 503)
        cookie, phone = snapshot.get('cookie'), snapshot.get('phone')
        if not isinstance(cookie, str) or not re.search(r'(?i)(?:^|;)\s*JSESSIONID=', cookie):
            raise Bill26Error('缺少有效 APP 登录 Cookie，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
        if not isinstance(phone, str) or not PHONE.fullmatch(phone):
            raise Bill26Error('APP 登录手机号无效。', 'APP_LOGIN_REQUIRED', 401)
        return {**snapshot, 'profile': dict(snapshot.get('profile') or {})}

    def _establish(self, snapshot, candidate):
        """qwhdsso appTokenLogin：读活动页抓 loginPath → 换票 → 跟随回调 → 只读校验。"""
        page = self._follow(candidate, ENTRY)
        match = LOGIN_PATH.search(getattr(page, 'text', '') or '')
        if not match or not match[1].startswith('/appTokenLogin?sid='):
            raise Bill26Error('活动未返回 APP 登录入口，请稍后重试。', 'APP_SSO_ENTRY', 502)
        profile = snapshot.get('profile') or {}
        phone = snapshot['phone']
        result = candidate.post(
            self._official_url('/qwhdsso' + match[1]),
            json={'jwtToken': None, 'token': snapshot['cookie'],
                  'provinceCode': str(profile.get('provinceCode', '')),
                  'cityCode': str(profile.get('cityCode', '')),
                  'userCheckId': format(int(phone), 'x'),
                  'carrierOperator': str(profile.get('carrierOperator') or '002'),
                  'appVersionCode': '12.5.6', 'took': 0},
            headers={'Referer': str(getattr(page, 'url', ENTRY)),
                     'Content-Type': 'application/json;charset=UTF-8'},
            timeout=(10, 25), allow_redirects=False)
        if result.status_code != 200:
            raise Bill26Error(f'活动认证 HTTP {result.status_code}。', 'APP_SSO_HTTP', 502)
        try:
            data = result.json()
        except ValueError as error:
            raise Bill26Error('活动认证响应格式无效。', 'APP_SSO_FORMAT', 502) from error
        if not isinstance(data, dict) or data.get('code') != 'SUCCESS':
            raise Bill26Error('活动认证暂未完成，请稍后重试。', 'APP_SSO_FAILED', 502)
        payload = data.get('data')
        destination = payload.get('url') if isinstance(payload, dict) else None
        if not isinstance(destination, str):
            raise Bill26Error('活动认证缺少返回地址。', 'APP_SSO_FORMAT', 502)
        self._follow(candidate, self._official_url(destination))
        return self._verify(candidate)

    def _verify(self, candidate):
        response = candidate.post(BASE + 'userInfo', json={}, headers={
            'Content-Type': 'application/json;charset=UTF-8', 'login-check': '1',
            'Referer': PAGE, 'Origin': ORIGIN}, timeout=(10, 20), allow_redirects=False)
        if response.status_code != 200:
            raise Bill26Error('无法验证活动会话。', 'APP_SSO_HTTP', 502)
        try:
            value = response.json()
        except ValueError as error:
            raise Bill26Error('活动身份核对响应格式无效。', 'APP_SSO_FORMAT', 502) from error
        if not isinstance(value, dict) or str(value.get('code')) == 'GOTO_LOGIN' or not self._accepted(value):
            raise Bill26Error('活动会话暂未建立，请稍后重试。', 'APP_SSO_FAILED', 502)
        return value.get('data') if isinstance(value.get('data'), dict) else {}

    def _open(self, snapshot):
        candidate = self.session_factory()
        candidate.headers.update({'User-Agent': APP_UA, 'Origin': ORIGIN})
        if self.credential_cache is None:
            self.user = self._establish(snapshot, candidate)
            return candidate
        try:
            data = self.credential_cache.connect(
                SCOPE, snapshot, candidate,
                lambda: {'user': self._establish(snapshot, candidate), 'checked_at': time.time()})
        except Exception:
            candidate.close()
            raise
        self.user = data.get('user') if isinstance(data, dict) else None
        return candidate

    @contextmanager
    def connect(self):
        if not feature_running():
            raise Bill26Error('活动已停止。', 'STOPPED', 409)
        snapshot = self._snapshot()
        session = self._open(snapshot)
        self.session, self.snapshot = session, snapshot
        try:
            yield self
        finally:
            if session is not None:
                session.close()
            self.session = self.snapshot = None

    # ------------------------------------------------------------ 请求

    @staticmethod
    def _accepted(value):
        """官方前端一律 "0" === String(code)；success 字段与 SUCCESS / 200 都不作为成功依据。"""
        return isinstance(value, dict) and str(value.get('code')) in SUCCESS_CODES

    @staticmethod
    def _draw_exhausted(value):
        """官方无抽奖次数时可能回 41601 / NO_TICKET / 抽奖券不足，应按当日已完成处理。"""
        if not isinstance(value, dict):
            return False
        text = ' '.join(str(value.get(key) or '') for key in ('msg', 'message', 'reason'))
        return str(value.get('code') or '') == '41601' or any(word in text for word in DRAW_EXHAUSTED_WORDS)

    def _recover(self):
        """只读请求允许恢复一次会话；只复用同一份共享凭据，不刷新共享 APP 身份。"""
        if self.credential_cache is None or self.snapshot is None:
            return False
        try:
            if getattr(self.session, '_credential_binding', None):
                self.credential_cache.invalidate(self.session)
            old = self.session
            self.session = self._open(self.snapshot)
            if old is not None:
                old.close()
            return True
        except Bill26Error:
            return False

    @contextmanager
    def _serial(self, endpoint):
        """同一接口串行并留出间隔：官方会 cancel 在途的同 URL 请求、丢弃 1.5 秒内的重复请求。"""
        state = self._endpoints.setdefault(endpoint, {'lock': threading.Lock(), 'sent_at': 0.0})
        if not state['lock'].acquire(blocking=False):
            raise Bill26Error('同一接口的请求正在进行中，官方会取消重复请求，本次未发送。',
                              'CONCURRENT_REQUEST', 409)
        try:
            delay = SAME_ENDPOINT_INTERVAL - (time.monotonic() - state['sent_at'])
            if delay > 0:
                time.sleep(delay)
            yield
        finally:
            state['sent_at'] = time.monotonic()
            state['lock'].release()

    def _call(self, endpoint, body=None, *, writing=False, recover=True):
        if not feature_running():
            raise Bill26Error('活动已停止。', 'STOPPED', 409)
        if endpoint not in READ_ENDPOINTS + WRITE_ENDPOINTS:
            raise Bill26Error('不支持的接口。', 'INVALID_ENDPOINT', 400)
        headers = {'Content-Type': 'application/json;charset=UTF-8', 'login-check': '1',
                   'Referer': PAGE, 'Origin': ORIGIN}
        if endpoint in IDEMPOTENT_ENDPOINTS:
            headers['Idempotency-Key'] = _fresh_idempotency_key()
        url = BASE + endpoint + ('?limit=50' if endpoint == 'prizes' else '')
        with self._serial(endpoint):
            try:
                response = self.session.post(url, headers=headers, json=body or {},
                                             timeout=(10, 25), allow_redirects=False)
                value = response.json()
            except (requests.RequestsError, ValueError, OSError) as error:
                raise Bill26Error('官方结果暂未核实，请先刷新查询。' if writing else '连接活动服务失败，请稍后刷新。',
                                  'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK',
                                  409 if writing else 502, uncertain=writing) from error
        if response.status_code == 401 or (isinstance(value, dict) and str(value.get('code')) == 'GOTO_LOGIN'):
            if writing:
                # 提交请求绝不重放：只报告，交由上层回查官方状态。
                error = Bill26Error('活动身份需要恢复，请重新查询官方状态后再决定是否提交。',
                                    'ACTIVITY_LOGIN_REQUIRED', 401)
                error.definitive_rejection = True
                error.operation = endpoint
                raise error
            if recover and self._recover():
                return self._call(endpoint, body, writing=False, recover=False)
            raise Bill26Error('活动身份需要恢复，请重新查询或恢复共享账号登录。',
                              'ACTIVITY_LOGIN_REQUIRED', 401)
        if response.status_code in (403, 429):
            raise Bill26Error('官方接口限流或需要人工验证，已停止本次操作。',
                              'HTTP_ACCESS_LIMIT', response.status_code, uncertain=writing)
        if response.status_code != 200 or not isinstance(value, dict):
            raise Bill26Error('官方响应格式异常，未确认操作结果。', 'UPSTREAM_FORMAT', 502, uncertain=writing)
        if 'code' not in value:
            raise Bill26Error('官方响应缺少结果标识，未确认操作结果。', 'UPSTREAM_FORMAT', 502, uncertain=writing)
        if not self._accepted(value):
            message = clean_message(value.get('msg') or '官方暂未允许此操作')
            code = str(value.get('code') or 'UPSTREAM_REJECTED')
            status = 409
            if code == 'Cancel':
                message = '官方取消了重复请求（同一接口 1.5 秒内去重），未提交，请稍后重试。'
                code = 'REQUEST_CANCELLED'
            elif endpoint == 'draw' and self._draw_exhausted(value):
                error = Bill26Error('今日抽奖机会已用完或抽奖券不足，未消耗新的抽奖券。',
                                    'NO_TICKETS', 409)
                error.definitive_rejection = writing
                error.operation = endpoint
                raise error
            elif any(word in message for word in INELIGIBLE_WORDS):
                code, status = 'INELIGIBLE', 403
            error = Bill26Error(message, code, status)
            error.definitive_rejection = writing
            error.operation = endpoint
            raise error
        return value.get('data')

    # ------------------------------------------------------------ 只读

    def user_info(self):
        return self._call('userInfo')

    def entry(self):
        return self._call('entry')

    def match_list(self):
        return self._call('matchList')

    def reward_list(self):
        return self._call('rewardList')

    def prizes(self):
        return self._call('prizes')

    # ------------------------------------------------------------ 页面装载 / 写

    def prepare(self):
        """页面主数据装载：报告 + 全部题目 + 券数；官方进入页面即调用，早于「同意」，不带幂等头。"""
        return self._call('prepare', {'agree': 1}, writing=True)

    def authorize(self):
        """用户已在本地确认同意后提交官方 authReport：空 body，不带幂等头。"""
        return self._call('authReport', {}, writing=True)

    def submit(self, qid, answer, *, const_id=None):
        """官方 body 只有 qid / answer（answer = options[].key）；constId 非空才带。"""
        body = {'qid': qid, 'answer': answer}
        if const_id:
            body['constId'] = const_id
        return self._call('submit', body, writing=True)

    def draw(self):
        return self._call('draw', {}, writing=True)

    def match(self, report_id):
        """官方 body 只有 reportId（对方的 8 位暗号），不是 tagKey；不带幂等头。"""
        if not isinstance(report_id, str) or not REPORT_ID.fullmatch(report_id.strip()):
            raise Bill26Error('暗号格式不正确，请输入对方分享的 8 位字母数字暗号。', 'INVALID_REPORT_ID', 400)
        return self._call('match', {'reportId': report_id.strip()}, writing=True)

    def ack_event(self, event_id):
        return self._call('ackEvent', {'eventId': event_id}, writing=True)


__all__ = ['ACTIVITY', 'APP_UA', 'BASE', 'Bill26Client', 'Bill26Error', 'ENTRY', 'IDEMPOTENT_ENDPOINTS',
           'PAGE', 'REPORT_ID', 'SAME_ENDPOINT_INTERVAL', 'SCOPE', 'SUCCESS_CODES', 'clean_message',
           'parse_entry', 'parse_match_list', 'parse_match_state', 'parse_prepare', 'parse_prizes',
           'parse_quiz']
