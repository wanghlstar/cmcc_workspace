"""Hebei Mobile Wednesday evaluator benefit client (ported from hb_mobile.py).

The Hebei H5 activity authenticates with three cookies captured from the
`h5.he.10086.cn` page (USERID / SESSIONTKEN / SmsNoPwdLoginCookie).  It is a
separate session from the CMCC app login used by the rest of the workspace, so
the activity keeps its own credential list.
"""
from __future__ import annotations

import os
import re
import time
import uuid

from workspace.http_transport import RequestException, requests

BASE_URL = 'https://h5.he.10086.cn'
ACT_URL = BASE_URL + '/app/act/actAction.do'

VR_STR = os.getenv('HE_VR_STR', '59B2CD5716B2FDDCF86ED974E7F075C184564DF9DF47FBACC985C1EC7AFFF637')
ACT_FINGER = os.getenv('HE_ACT_FINGER', 'f97ed5018a6a24861f0e22dd838ae228')
APP_USER_AGENT = ('Mozilla/5.0 (iPhone; CPU iPhone OS 15_5 like Mac OS X) '
                  'AppleWebKit/605.1.15 (KHTML, like Gecko) '
                  'Mobile/15E148/wkwebview leadeon/12.5.2/CMCCIT')
TIMEOUT = 30
CLAIM_RETRY = 3

LEVELS = {
    '1': {'name': '白银', 'amount': 5, 'group': 'level1Prizes'},
    '2': {'name': '黄金', 'amount': 10, 'group': 'level2Prizes'},
    '3': {'name': '钻石', 'amount': 20, 'group': 'level3Prizes'},
}
BUTTON_STATES = {
    '-1': ('ineligible', '非服务评价官'),
    '0': ('claimed', '本月已参与'),
    '1': ('available', '可领取'),
    '2': ('soldout', '已领完'),
    '3': ('soldout', '已领完'),
    '4': ('claimed', '本月已参与'),
    '5': ('claimed', '已领取'),
}


class HeEquityError(Exception):
    def __init__(self, message, code='FAILED', status=400, uncertain=False):
        super().__init__(message)
        self.code = code
        self.status = status
        self.uncertain = uncertain


def mask_phone(phone):
    text = str(phone or '')
    return text[:3] + '****' + text[-4:] if len(text) >= 7 else text


def parse_cookie_line(line):
    """Extract the three cookies from one captured Cookie line."""
    values = {}
    for part in str(line or '').split(';'):
        part = part.strip()
        if not part or '=' not in part:
            continue
        key, value = part.split('=', 1)
        key, value = key.strip(), value.strip()
        if key in ('USERID', 'SESSIONTKEN', 'SmsNoPwdLoginCookie') and value:
            values[key] = value
    return {
        'phone': values.get('USERID', ''),
        'session_token': values.get('SESSIONTKEN', ''),
        'sms_cookie': values.get('SmsNoPwdLoginCookie', ''),
    }


def parse_cookie_lines(raw):
    """Parse one Cookie per line; returns (accounts, [(line_no, missing)])."""
    accounts, errors, seen = [], [], set()
    for line_no, raw_line in enumerate(str(raw or '').splitlines(), 1):
        line = raw_line.strip()
        if line.lower().startswith('cookie:'):
            line = line.split(':', 1)[1].strip()
        if not line:
            continue
        info = parse_cookie_line(line)
        missing = [key for key in ('phone', 'session_token', 'sms_cookie') if not info[key]]
        if missing:
            errors.append((line_no, missing))
            continue
        if info['phone'] in seen:
            continue
        seen.add(info['phone'])
        accounts.append(info)
    return accounts, errors


def describe_session(session):
    try:
        number = int(session)
    except (TypeError, ValueError):
        number = 0
    if number <= 0:
        return '当前尚未开场', '下一场：凌晨 00:00'
    if number == 1:
        return '当前场次：凌晨 00:00', '下一场：上午 10:00'
    if number == 2:
        return '当前场次：上午 10:00', '下一场：下午 15:00'
    return '当前场次：下午 15:00', '下午 15:00 为本周最后一场'


def _walk_objects(value):
    if isinstance(value, dict):
        yield value
        for item in value.values():
            yield from _walk_objects(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_objects(item)


def collect_prizes(value):
    prizes, seen = [], set()
    for item in _walk_objects(value):
        if not isinstance(item, dict):
            continue
        code = item.get('F_ID') or item.get('F_NCODE') or item.get('ncode') or item.get('NCode')
        name = item.get('F_NAME') or item.get('F_BUSINAME') or item.get('prizeName') or item.get('name')
        if not code or not name:
            continue
        key = (str(code), str(name))
        if key in seen:
            continue
        seen.add(key)
        prizes.append(item)
    return prizes


def prize_name(prize):
    return str(prize.get('F_NAME') or prize.get('F_BUSINAME') or prize.get('prizeName')
               or prize.get('name') or '')


def prize_code(prize):
    return str(prize.get('F_ID') or prize.get('F_NCODE') or prize.get('ncode')
               or prize.get('NCode') or '')


def normalize_prize_status(prize):
    state = str(prize.get('btn_state', '')).strip()
    if state in BUTTON_STATES:
        status, label = BUTTON_STATES[state]
        return status, label, state
    text = ' | '.join(str(value) for key, value in prize.items()
                       if value is not None
                       and any(word in str(key).lower()
                               for word in ('state', 'status', 'btn', 'receive', 'claim')))
    if '已领取' in text:
        return 'claimed', '已领取', state
    if any(word in text for word in ('已领完', '售罄', '抢光')):
        return 'soldout', '已领完', state
    if any(word in text for word in ('可领取', '立即领取', '领取')):
        return 'available', '领取', state
    if '未开始' in text:
        return 'not_started', '未开始', state
    if '已结束' in text:
        return 'ended', '已结束', state
    return 'unknown', '未知状态(%s)' % (state or '空'), state


def find_target_prize(result_obj, level_code, amount):
    info = LEVELS.get(str(level_code)) or {}
    scopes = []
    group = result_obj.get(info.get('group')) if info.get('group') else None
    if isinstance(group, dict):
        scopes.append(group)
    scopes.append(result_obj)
    pattern = re.compile(r'(?<!\d)%s(?:\.0+)?\s*元' % amount)
    for scope in scopes:
        for prize in collect_prizes(scope):
            name = prize_name(prize)
            if '话费' in name and pattern.search(name):
                return prize
    return None


class HeEquityClient:
    def __init__(self, phone, session_token, sms_cookie, *, session_factory=requests.Session,
                 sleep=time.sleep, single_id=None):
        if not phone or not session_token or not sms_cookie:
            raise HeEquityError('河北移动登录信息不完整，请重新导入 Cookie。', 'AUTH_EXPIRED', 401)
        self.phone = str(phone)
        self.session_token = str(session_token)
        self.sms_cookie = str(sms_cookie)
        self.single_id = single_id or uuid.uuid4().hex
        self.session = session_factory()
        self.sleep = sleep
        self.login_cookie_header = (
            'SESSIONTKEN=%s; SmsNoPwdLoginCookie=%s; USERID=%s; cellNum=%s'
            % (self.session_token, self.sms_cookie, self.phone, self.phone)
        )
        self.headers = {
            'User-Agent': APP_USER_AGENT,
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Accept-Language': 'zh-CN,zh-Hans;q=0.9',
            'Content-Type': 'application/x-www-form-urlencoded; charset=UTF-8',
            'X-Requested-With': 'XMLHttpRequest',
            'Origin': BASE_URL,
            'Referer': '%s/app/act/resource/2114/html/equityDay.html?vrStr=%s' % (BASE_URL, VR_STR),
            'Connection': 'keep-alive',
        }
        if hasattr(self.session, 'headers'):
            self.session.headers.update(self.headers)

    def _extend_params(self):
        return (
            'vrStr=%s&&EnMobile=&session_sTSSOPHONE=null&session_wTSSOPHONE=null'
            '&session_mdl_PHONE=null&pageNum=null&vrStr=%s'
            '&public_path=/app/act/resource/2114/html/equityDay.html&&EnMobile='
            '&session_sTSSOPHONE=null&session_wTSSOPHONE=null&session_mdl_PHONE=null'
            '&pageNum=null&singleid=%s'
        ) % (VR_STR, VR_STR, self.single_id)

    def _headers_for(self, interface):
        headers = dict(self.headers)
        headers.update({
            'lc-act-actcode': '2114',
            'lc-act-finger': ACT_FINGER,
            'lc-act-ifs': interface,
            'Cookie': self.login_cookie_header,
        })
        return headers

    @staticmethod
    def _ok(payload):
        return bool(payload.get('success')) or str(payload.get('resultCode')) == '1'

    @staticmethod
    def _message(payload, fallback='服务端未返回错误说明'):
        return str(payload.get('resultMsg') or payload.get('errorMsg') or fallback)

    def _post(self, req_url, method, *, extra=None, interface=None):
        data = {'reqUrl': req_url, 'method': method, 'u': '', 'extendParams': self._extend_params()}
        if extra:
            data.update(extra)
        try:
            response = self.session.post(ACT_URL, data=data, timeout=TIMEOUT,
                                         headers=self._headers_for(interface or '%s_%s' % (req_url, method)))
        except RequestException as error:
            raise HeEquityError('河北移动接口网络异常：%s' % error, 'TRANSIENT', 502, uncertain=True) from error
        if response.status_code != 200:
            raise HeEquityError('河北移动接口返回 HTTP %s。' % response.status_code, 'TRANSIENT', 502)
        try:
            payload = response.json()
        except (ValueError, TypeError) as error:
            raise HeEquityError('河北移动接口返回非 JSON 内容。', 'TRANSIENT', 502) from error
        if not isinstance(payload, dict):
            raise HeEquityError('河北移动接口返回格式异常。', 'TRANSIENT', 502)
        return payload

    def login(self):
        checked = self._post('SSOLogin', 'isLogin', interface='SSOLogin_isLogin')
        if not self._ok(checked):
            code = str(checked.get('errorCode') or '')
            if code == '-900062':
                raise HeEquityError('河北移动登录凭证已失效，请重新导入 Cookie。', 'AUTH_EXPIRED', 401)
            raise HeEquityError('河北移动登录状态校验失败：' + self._message(checked), 'TRANSIENT', 502)
        logged = self._post('loginUtil', 'loginMobile', extra={'isCommon': '1'},
                            interface='loginUtil_loginMobile')
        if not self._ok(logged):
            code = str(logged.get('errorCode') or '')
            if code == '-900062':
                raise HeEquityError('河北移动登录凭证已失效，请重新导入 Cookie。', 'AUTH_EXPIRED', 401)
            raise HeEquityError('河北移动活动登录失败：' + self._message(logged), 'TRANSIENT', 502)
        return True

    def page_init(self):
        payload = self._post('act2114', 'pageInit', interface='act2114_pageInit')
        if self._ok(payload):
            result = payload.get('resultObj')
            if isinstance(result, dict):
                return result
            raise HeEquityError('河北移动权益数据为空。', 'TRANSIENT', 502)
        code = str(payload.get('errorCode') or '')
        if code == '-40014':
            raise HeEquityError('当前暂时无法读取权益状态，请稍后再试。', 'TRANSIENT', 502)
        raise HeEquityError('河北移动权益读取失败：' + self._message(payload), 'FAILED', 502)

    def claim(self, code, name):
        attempts = max(1, int(CLAIM_RETRY))
        last_message = ''
        for attempt in range(1, attempts + 1):
            try:
                payload = self._post('act2114', 'lotteryDraw', extra={'code': code},
                                     interface='act2114_lotteryDraw')
            except HeEquityError as error:
                if error.code == 'AUTH_EXPIRED':
                    raise
                last_message = str(error)
                if attempt < attempts:
                    self.sleep(1)
                    continue
                return {'state': 'failed', 'message': '%s：%s' % (name, last_message),
                        'prize': name, 'uncertain': True}
            result = payload.get('resultObj') if isinstance(payload.get('resultObj'), dict) else {}
            if self._ok(payload) and result:
                received = str(result.get('F_NAME') or name)
                return {'state': 'success', 'message': '%s：领取成功' % received, 'prize': received}
            error_code = str(payload.get('errorCode') or '')
            combined = '%s %s' % (self._message(payload, ''), payload)
            if error_code in ('211402', '211404') or any(word in combined for word in ('已领取', '本月已参与')):
                return {'state': 'claimed', 'message': '%s：已领取' % name, 'prize': name}
            if error_code == '211406' or any(word in combined for word in ('已领完', '售罄', '抢光')):
                return {'state': 'soldout', 'message': '%s：已领完' % name, 'prize': name}
            if error_code == '211409' or any(word in combined for word in ('尚未开启', '未开始')):
                last_message = '当前场次尚未开始'
                if attempt < attempts:
                    self.sleep(1)
                    continue
                return {'state': 'not_started', 'message': last_message, 'prize': name}
            if error_code == '211405':
                return {'state': 'failed', 'message': '当前权益与账号等级不匹配', 'prize': name}
            if error_code in ('211401', '211403'):
                return {'state': 'failed', 'message': '权益状态已变化，本次未重复提交',
                        'prize': name, 'uncertain': True}
            last_message = self._message(payload, '领取未成功')
            if attempt < attempts:
                self.sleep(1)
        return {'state': 'failed', 'message': '%s：%s' % (name, last_message or '领取失败'), 'prize': name}

    def _evaluate(self, result_obj):
        if result_obj.get('isEvaluator') is False:
            return {'state': 'failed', 'message': '当前账号不是服务评价官'}
        if result_obj.get('isOpen') is False:
            return {'state': 'not_started', 'message': '活动未开放'}
        current, following = describe_session(result_obj.get('session'))
        if result_obj.get('isYG') is True:
            return {'state': 'failed', 'message': '内部员工账号暂时无法参与'}
        level_code = str(result_obj.get('level') or '').strip()
        level = LEVELS.get(level_code)
        if not level:
            return {'state': 'failed', 'message': '无法识别当前服务评价官等级'}
        target = find_target_prize(result_obj, level_code, level['amount'])
        if target is None:
            return {'state': 'failed',
                    'message': '没有找到%s对应的%s元话费券' % (level['name'], level['amount'])}
        name = prize_name(target) or '%s元话费券' % level['amount']
        status, label, button = normalize_prize_status(target)
        base = {'level': level['name'], 'amount': level['amount'], 'session': current,
                'next_session': following, 'prize': name, 'button_state': button}
        if status == 'claimed':
            return {**base, 'state': 'claimed', 'message': '%s：%s，本次不重复提交' % (name, label)}
        if status == 'ineligible':
            return {**base, 'state': 'failed', 'message': '%s：当前账号不可领取' % name}
        if status in ('soldout', 'available'):
            code = prize_code(target)
            if not code:
                return {**base, 'state': 'failed', 'message': '目标权益信息不完整，无法领取'}
            return {**base, 'ready': True, 'code': code, 'name': name}
        if status == 'not_started':
            return {**base, 'state': 'not_started', 'message': '%s：未开始' % name}
        if status == 'ended':
            return {**base, 'state': 'ended', 'message': '%s：本场已结束' % name}
        return {**base, 'state': 'failed', 'message': '权益状态无法识别，为避免误操作未领取'}

    def prepare(self):
        """Log in and read the current prize state without submitting a claim."""
        self.login()
        return self.evaluate_page()

    def evaluate_page(self):
        return self._evaluate(self.page_init())

    def claim_ready(self, prepared):
        return {**prepared.get('base', {}),
                **self.claim(prepared['code'], prepared.get('name') or '话费券')}

    def run(self):
        last = '河北移动执行失败'
        for attempt in range(2):
            try:
                prepared = self.prepare()
                return self.claim_ready(prepared) if prepared.get('ready') else prepared
            except HeEquityError as error:
                if error.code == 'AUTH_EXPIRED':
                    return {'state': 'login_required', 'message': str(error)}
                last = str(error)
                if error.code == 'TRANSIENT' and attempt == 0:
                    self.sleep(1)
                    continue
                return {'state': 'failed', 'message': str(error), 'uncertain': error.uncertain}
        return {'state': 'failed', 'message': last}
