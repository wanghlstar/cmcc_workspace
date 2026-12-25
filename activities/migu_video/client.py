"""咪咕视频「冰雪绽FUN」活动客户端（纯 Python 协议，复用签到域的咪咕网关会话）。

加解密、ensign/timestamp 签名与 SSO 换票全部复用 :mod:`features.checkin.migu`：
本模块只负责活动页已核实的活动接口路径、参数与结果解析，不重新登录、不另建
账号存储，也不自行实现 AES。

已核实（只读探查，未使用任何账号）：
* 活动页 ``https://m.miguvideo.com/m/provincevml/{PAGE_ID}``
* ``GET  /gateway/mactivity/v2/queryAction/userWares``（我的奖品，幂等判据）
* ``POST /gateway/mactivity/v2/queryAction/remainder/{intfId}``（剩余次数）
* ``GET  /gateway/mactivity/v2/validate/preCheck/{intfId}?from=cmvideo``（领取前置资格预检，只读）
* ``GET  /gateway/mactivity/v2/balance-info?accountTypes=CuHuoChouJiangJiHui``（雪球余额，只读）
* ``POST /gateway/mactivity/v3/login/action/{intfId}/{sign}``（领取；sign 是按 body+ts 现算的
  SHA256，页面 signVer=2，body 明文 JSON，不走网关加密）

未核实：上述查询/领取接口的**响应字段含义**未在真实账号上核对；打卡 7 天所需的
taskId/seriesId 未在活动页配置中出现，因此打卡未接通。
"""
from contextlib import contextmanager
import hashlib
import json
import re
import time

from features.checkin.client import CheckinClient, CheckinError
from features.checkin.migu import API, ORIGIN, CheckinMigu, decode_response, encode_request
from workspace.feature_runtime import feature_running
from workspace.http_transport import requests

PAGE_ID = 'e0fa9f12a77b471c9cdbb7a439b86679'
ENTRY = ORIGIN + '/m/provincevml/' + PAGE_ID + '?pwId=409025a21a8b4605adc7dfb9839e1634'
WAREGATE = '/gateway/mactivity/v2/queryAction'
ACTION = '/gateway/mactivity/v3/login/action'
WARES_PATH = WAREGATE + '/userWares'
REMAINDER_PATH = WAREGATE + '/remainder'
# 领取前置资格闸门（全部只读）：预检不过或雪球余额不足时不得提交 action。
PRECHECK_PATH = '/gateway/mactivity/v2/validate/preCheck'
# 雪球余额：实测 /gateway/mactivity/v2/balance-info 返回 404，真实路径为 account/v1（只读实测）。
BALANCE_PATH = '/gateway/account/v1/balance-info'
SNOWBALL_ACCOUNT = 'CuHuoChouJiangJiHui'
WARES_RANGE = ('2024-04-26 00:00:00', '2026-12-31 00:00:00')

# 活动页配置中已核实的静态 intfId / sign（组件 extraData）。
TRAFFIC_INTF = '17667341251697064602891395159903'
TRAFFIC_SIGN = '80dd789a-96b7-479b-8c0e-5e439f5344f3'
LOTTERY_INTF = '17956778954304115927881434828005'
LOTTERY_SIGN = '7f10c0a0-9583-4a5e-a104-28abcc92b848'
PRIZE_INTF = '17961000285429437734864893089100'

CLAIMS = {
    'traffic': {'intf_id': TRAFFIC_INTF, 'sign': TRAFFIC_SIGN, 'title': '0 元 50GB 定向流量',
                'keywords': ('50G', '50GB', '流量')},
    'lottery': {'intf_id': LOTTERY_INTF, 'sign': LOTTERY_SIGN, 'title': '10元咪咕电影积点券·雪人加速',
                'keywords': ('iPad', 'ipad', '话费', '流量', '券')},
}

# action 请求按官方页面补齐的四个头：只带账号凭据里真实存在的值，没有就不带，绝不伪造。
_ACTION_HEADER_KEYS = {
    'mobile': ('mobile', 'phone', 'phoneNumber'),
    'provinceCode': ('provinceCode', 'province_code'),
    'carrierCode': ('carrierCode', 'carrier_code'),
    'appVersion': ('appVersion', 'app_version'),
}

# 页面如实标注用：connected=False 的能力在页面上只显示说明，不提供提交按钮。
CAPABILITIES = (
    {'id': 'wares', 'title': '我的奖品查询（幂等判据）', 'connected': True,
     'note': '接口路径与参数已核实；响应字段含义未在真实账号核对。'},
    {'id': 'remainder', 'title': '剩余次数查询', 'connected': True,
     'note': '接口路径已核实；响应字段含义未在真实账号核对，解析不到时不做判断。'},
    {'id': 'claim-traffic', 'title': '0 元 50GB 定向流量领取', 'connected': False,
     'note': '签名口径已按官方页面修正（body+ts 的 SHA256，signVer=2）；真实账号提交后官方返回'
             '「Not in WhiteList」，该账号不在活动白名单，未接通；不猜参数、不实现假提交。'
             '提交前另有只读 preCheck 与雪球余额闸门：实测北京账号 preCheck 712（分省排除）、'
             '广东账号 754（复合规则未通过），当前账号均不符合资格。'},
    {'id': 'claim-lottery', 'title': '好礼上雪道抽奖', 'connected': False,
     'note': '签名口径已按官方页面修正（body+ts 的 SHA256，signVer=2）；真实账号提交后官方返回'
             '「payment error」，抽奖前置条件未核实，未接通；不猜参数、不实现假提交。'
             '提交前另有只读 preCheck 与雪球余额闸门：实测 preCheck 通过但雪球余额为 0，'
             '需先在咪咕视频 APP 内做任务获得雪球。'},
    {'id': 'checkin', 'title': '打卡 7 天最高 100 元话费券', 'connected': False,
     'note': '活动页配置未提供 taskId/seriesId，未接通；不猜参数、不实现假提交。'},
    {'id': 'lucky7', 'title': '幸运 7 日签领取', 'connected': False,
     'note': '页面按钮依赖官方 app_sign 签名接口，未核实，未接通。'},
)

_VERIFY_KEYS = ('imagecode', 'verifycode', 'captcha', 'smscode', 'recverifyid', 'needverify',
                'checkcode', 'validatecode', 'msgcode')
_VERIFY_WORDS = ('图形码', '图形验证码', '验证码', '短信', '人机', '安全验证')


def clean_message(value):
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


def _text(value):
    return value.strip() if isinstance(value, str) else ''


def _first_text(row, keys):
    for key in keys:
        text = _text(row.get(key))
        if text:
            return text
    return ''


def _int(value):
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _js_text(value):
    """对应官方页面模板字符串的 String(v)。"""
    if value is None:
        return 'null'
    if value is True:
        return 'true'
    if value is False:
        return 'false'
    return str(value)


def _flatten(body, prefix='', depth=0, parts=None):
    """对应官方 index.js 的展平规则：深度不足 2 的对象递归，数组与深层对象写 MIGUOBJECT。"""
    parts = [] if parts is None else parts
    depth += 1
    items = body.items() if isinstance(body, dict) else enumerate(body)
    for key, value in items:
        path = '%s.%s' % (prefix, key) if prefix else str(key)
        nested = isinstance(value, (dict, list))
        if depth < 2 and nested:
            _flatten(value, path, depth, parts)
        elif depth >= 2:
            parts.append('%s=MIGUOBJECT' % path)
        if isinstance(value, list):
            parts.append('%s=MIGUOBJECT' % path)
        if not nested:
            parts.append('%s=%s' % (path, _js_text(value)))
    return parts


def action_sign(body, sign_key):
    """领取接口的路径签名（signVer=2）：写入 ts，展平排序后接 signKey，取 SHA256 小写 hex。"""
    body['ts'] = int(time.time() * 1000)
    raw = '&'.join(sorted(_flatten(body))) + '&signKey=' + sign_key
    return hashlib.sha256(raw.encode()).hexdigest()


def parse_wares(result):
    """把 ``userWares`` 响应解析成 ``(rows, recognised)``。

    ``recognised`` 表示官方确实返回了可判断的奖品列表结构；为 False 时调用方
    不得据此判断「未领取」，只能按结果不确定处理。
    """
    if not isinstance(result, dict):
        return [], False
    container = result.get('body')
    if not isinstance(container, (dict, list)):
        container = result.get('data')
    if isinstance(container, dict):
        for key in ('list', 'rows', 'wares', 'wareList', 'userWares', 'records', 'data'):
            if isinstance(container.get(key), list):
                container = container[key]
                break
        else:
            return [], False
    if not isinstance(container, list):
        return [], False
    rows = []
    for item in container:
        if not isinstance(item, dict):
            continue
        name = _first_text(item, ('wareName', 'prizeName', 'waresName', 'goodsName', 'name', 'title'))
        if not name:
            continue
        rows.append({
            'name': name,
            'obtained_at': _first_text(item, ('obtainTime', 'winTime', 'getTime', 'createTime', 'time')),
            'order_number': _first_text(item, ('orderNumber', 'orderNo', 'wareId', 'id')),
            'status': _first_text(item, ('status', 'state', 'wareStatus')),
        })
    return rows, True


def parse_remainder(result):
    """把 ``remainder`` 响应解析成 ``(value, recognised)``，无法判断时 recognised=False。"""
    if not isinstance(result, dict):
        return None, False
    container = result.get('body')
    if not isinstance(container, dict):
        container = result.get('data') if isinstance(result.get('data'), dict) else result
    # 官方字段名是 remainder；旧实现只读 remain/remainCount 等，导致恒为 None。
    for key in ('remainder', 'remain', 'remainCount', 'leftCount', 'surplus', 'num', 'count'):
        if key in container:
            value = _int(container[key])
            if value is not None:
                return value, True
    return None, False


def _container(result):
    """取官方响应的业务体：body → data → 自身，取不到可判断结构时返回 None。"""
    if not isinstance(result, dict):
        return None
    found = False
    for key in ('body', 'data'):
        if key in result:
            found = True
            if isinstance(result[key], (dict, list)):
                return result[key]
    return None if found else result


def parse_precheck(result):
    """把 ``preCheck`` 响应解析成 ``{'passed', 'cost', 'reason'}``（只保留非敏感字段）。"""
    container = _container(result)
    if not isinstance(container, dict):
        return {'passed': False, 'cost': None, 'reason': '官方预检响应无法解析，未提交。'}
    cost = _int(container.get('cost'))
    if cost is None:
        for key in ('data', 'result', 'detail'):
            nested = container.get(key)
            if isinstance(nested, dict):
                cost = _int(nested.get('cost'))
                if cost is not None:
                    break
    # 官方 success=false 时即使 code 为 200 也不得提交（实测两者同步，此处只做防御）。
    for scope in (result, container):
        if isinstance(scope, dict) and scope.get('success') is False:
            return {'passed': False, 'cost': cost, 'reason': '官方预检未通过（success=false），未提交。'}
    return {'passed': True, 'cost': cost, 'reason': ''}


def parse_balance(result):
    """把 ``balance-info`` 响应解析成 ``(amount, recognised)``；取不到雪球余额时 recognised=False。"""
    container = _container(result)
    if isinstance(container, dict):
        for key in ('balances', 'list', 'rows', 'accounts', 'balanceList', 'data'):
            if isinstance(container.get(key), list):
                container = container[key]
                break
    rows = container if isinstance(container, list) else [container]
    fallback = None
    for row in rows:
        if not isinstance(row, dict) or 'amount' not in row:
            continue
        amount = _int(row.get('amount'))
        if amount is None:
            continue
        types = ' '.join(str(row.get(key) or '') for key in ('accountType', 'accountTypes', 'type'))
        if SNOWBALL_ACCOUNT in types:
            return amount, True
        fallback = amount if fallback is None else fallback
    if fallback is not None:
        return fallback, True
    return None, False


def has_ware(rows, keywords):
    return any(any(word in row.get('name', '') for word in keywords) for row in rows)


def verification_requirement(value):
    """官方要求图形码/短信/人机验证时返回说明文字，否则返回 None。"""
    if isinstance(value, dict):
        for key, item in value.items():
            if str(key).lower().replace('_', '') in _VERIFY_KEYS and item not in (None, '', False, 0):
                return '官方要求完成安全验证（%s）' % str(key)
            found = verification_requirement(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = verification_requirement(item)
            if found:
                return found
    elif isinstance(value, str):
        for word in _VERIFY_WORDS:
            if word in value:
                return '官方返回需要验证：%s' % clean_message(value)[:120]
    return None


def claim_receipt(result):
    """从领取响应里取出可展示的回执（字段未核实，取不到时返回空字典）。"""
    if not isinstance(result, dict):
        return {}
    body = result.get('body') if isinstance(result.get('body'), dict) else result
    return {
        'name': _first_text(body, ('wareName', 'prizeName', 'goodsName', 'name')),
        'order_number': _first_text(body, ('orderNumber', 'orderNo', 'wareId')),
        'obtained_at': _first_text(body, ('obtainTime', 'winTime', 'getTime', 'createTime')),
    }


class MiguVideoClient:
    """咪咕视频活动客户端；会话由 :class:`CheckinMigu` 复用，不重复换票。"""

    def __init__(self, credentials_provider, *, credential_cache=None, auth=None, migu=None):
        self.auth = auth or CheckinClient(credentials_provider, credential_cache=credential_cache)
        self.migu = migu or CheckinMigu(credentials_provider, credential_cache)
        self.client = self.snapshot = None

    @contextmanager
    def connect(self):
        with self.auth._session() as (parent_session, snapshot):
            with self.migu._session(self.auth, parent_session) as client:
                self.client, self.snapshot = client, snapshot
                client.headers['Referer'] = ENTRY
                try:
                    yield self
                finally:
                    self.client = self.snapshot = None

    def _call(self, method, path, *, params=None, body=None, writing=False, before_submit=None, recover=True):
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        if writing:
            self.auth._current(self.snapshot)
            if before_submit is not None:
                before_submit()
        kwargs = {'params': params} if params else {}
        if method == 'POST':
            data, headers = encode_request(body or {}, str(int(time.time() * 1000)))
            headers['signVer'] = '1'
            kwargs.update(data=data, headers=headers)
        try:
            response = self.client.request(method, API + path, timeout=(8, 20), allow_redirects=False, **kwargs)
        except requests.RequestsError as error:
            raise CheckinError('咪咕服务连接中断，请核对官方记录。' if writing else '连接活动服务失败，请稍后刷新。',
                               'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK', uncertain=writing) from error
        try:
            result = decode_response(response)
        except (ValueError, UnicodeError) as error:
            raise CheckinError('咪咕响应格式异常，请核对官方记录。', 'UPSTREAM_FORMAT', uncertain=writing) from error
        return self._interpret(response, result, writing=writing, recover=recover,
                               retry=lambda: self._call(method, path, params=params, body=body, writing=writing,
                                                        before_submit=before_submit, recover=False))

    def _interpret(self, response, result, *, writing, recover=False, retry=None):
        """把官方响应判成结果或错误；查询与领取共用这一处规则。"""
        code = str(result.get('code')) if isinstance(result, dict) else ''
        if response.status_code == 401 or code == '401':
            if not writing and recover and retry is not None and self.migu.cache is not None \
                    and self.migu.cache.recover(self.client):
                return retry()
            error = CheckinError('咪咕活动登录需要恢复，请重新查询。', 'MIGU_LOGIN_REQUIRED', 401)
            error.definitive_rejection = writing
            error.http_status = response.status_code
            raise error
        if response.status_code != 200 or (result is not None and code != '200'):
            message = ''
            if isinstance(result, dict):
                message = clean_message(result.get('message') or result.get('msg') or '')
            hint = verification_requirement(result) or verification_requirement(message)
            if hint:
                error = CheckinError(hint + '；本工具不会自动发送短信或重试，请到官方页面人工处理。',
                                     'MANUAL_VERIFY_REQUIRED', 409)
                error.manual_required = True
                error.definitive_rejection = writing
                error.http_status = response.status_code
                raise error
            # 官方已返回可解析的业务错误：请求被拒绝、未产生领取，调用方可以清掉待核实。
            # 只有官方服务端异常（5xx）才可能已经处理，按结果不确定保留待核实。
            uncertain = writing and response.status_code >= 500
            error = CheckinError(message or '咪咕尚未确认本次操作，请核对官方记录。',
                                 'MIGU_REJECTED', 409, uncertain=uncertain)
            error.definitive_rejection = writing and not uncertain
            error.http_status = response.status_code
            raise error
        if result is None:
            raise CheckinError('咪咕返回空数据，请核对官方记录。', 'UPSTREAM_FORMAT', uncertain=writing)
        return result

    # ------------------------------------------------------------ 只读

    def wares(self, intf_id):
        result = self._call('GET', WARES_PATH, params={
            'intfId': intf_id, 'startDate': WARES_RANGE[0], 'endDate': WARES_RANGE[1]})
        return parse_wares(result)

    def remainder(self, intf_id):
        result = self._call('POST', REMAINDER_PATH + '/' + intf_id, body={})
        return parse_remainder(result)

    def precheck(self, intf_id):
        """领取前置资格预检（只读）：官方业务拒绝时返回 passed=False 并保留官方原文。"""
        try:
            result = self._call('GET', PRECHECK_PATH + '/' + intf_id, params={'from': 'cmvideo'})
        except CheckinError as error:
            # 只有官方明确给出的业务拒绝才算「不符合资格」；服务端异常等不算，避免误判并占用当日检查次数。
            if error.code != 'MIGU_REJECTED' or getattr(error, 'http_status', 0) >= 500:
                raise
            return {'passed': False, 'cost': None, 'reason': clean_message(error),
                    'definitive': True}
        parsed = parse_precheck(result)
        parsed['definitive'] = True
        return parsed

    def snowball_balance(self):
        """雪球余额（只读）：返回 ``(amount, recognised)``。"""
        result = self._call('GET', BALANCE_PATH, params={'accountTypes': SNOWBALL_ACCOUNT})
        return parse_balance(result)

    # ------------------------------------------------------------ 提交

    def _action(self, intf_id, sign_key, *, before_submit):
        """领取/抽奖按官方页面口径发送：明文 JSON + ts，路径末段是现算的 SHA256（signVer=2）。"""
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        self.auth._current(self.snapshot)
        before_submit()
        body = {'from': 'CMVIDEO'}
        sign = action_sign(body, sign_key)
        headers = {'signVer': '2', 'Content-Type': 'application/json'}
        snapshot = self.snapshot if isinstance(self.snapshot, dict) else {}
        for header, keys in _ACTION_HEADER_KEYS.items():
            for key in keys:
                value = snapshot.get(key)
                if isinstance(value, str) and value.strip():
                    headers[header] = value.strip()
                    break
        try:
            response = self.client.request('POST', API + ACTION + '/' + intf_id + '/' + sign,
                                           data=json.dumps(body, separators=(',', ':')),
                                           headers=headers,
                                           timeout=(8, 20), allow_redirects=False)
        except requests.RequestsError as error:
            raise CheckinError('咪咕服务连接中断，请核对官方记录。', 'RESULT_UNCERTAIN', uncertain=True) from error
        try:
            result = decode_response(response)
        except (ValueError, UnicodeError) as error:
            raise CheckinError('咪咕响应格式异常，请核对官方记录。', 'UPSTREAM_FORMAT', uncertain=True) from error
        return self._interpret(response, result, writing=True)

    def claim(self, kind, *, before_submit):
        """提交领取；调用方必须先落盘意图，结果不确定时不得重放。"""
        target = CLAIMS[kind]
        return claim_receipt(self._action(target['intf_id'], target['sign'], before_submit=before_submit))
