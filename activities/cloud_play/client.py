"""移动云盘「趣玩AI」与「会员宠爱礼 mCloudDay」官方接口客户端（纯 Python）。

复用 ``activities/cloud_tasks`` 的同域能力，不另建登录：

* 会话与凭据：``CloudActivityClient.connect()``（``cloud:activity`` 凭据域，sourceId=1389），
  本模块只借用其已建立的 session / jwtToken，不重复 thirdlogin、不重复换票。
* 趣玩AI / prizeApi 路径：沿用 ``activities.cloud_tasks.common.mcloud_sign`` 签名头。
* 会员宠爱礼（``/ycloud/mcloudday/*``）：按官方 bundle 口径（**静态提取，写接口未实测**）——
  ``activityId: National_MCloudDay``、``X-Requested-With: XMLHttpRequest``、``jwtToken``，
  **不带** ``mcloud-sign``；领取三步 ``gift/verify``（预检）→ ``gift/getSmsCode``（发验证码）
  → ``gift/receive``（提交），``receive`` 永远必须带 ``smsCode`` 与数美 ``deviceId``。

验证码编码（来自官方 bundle，来源见 ``docs/protocols/CLOUD_PLAY_PROTOCOL.md``）：

* 6 位验证码（有 ``smsSeq`` + ``orderId``）：``Pe["a"].encode(code)`` = js-base64 3.7.7 ``encode``
  = 标准 Base64（UTF-8、带填充、非 URL-safe）。
* 4 位验证码：``he.a.MD5(code).toString()`` = crypto-js MD5 十六进制串（**小写**）。

写入接口（``WRITE_PATHS``）中，网络中断、HTTP 非 200、非 JSON、401 一律标记 ``uncertain``
（由调度层保留 pending、绝不自动重放）；只有官方明确应答的业务错误码才按「明确拒绝」处理。
"""
from __future__ import annotations

import base64
import hashlib
from contextlib import contextmanager

from features.checkin.client import CheckinError
from workspace.accounts.login import AppCredentialError, AppLoginError
from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException

from activities.cloud_tasks.common import clean_message, mcloud_sign

BASE = 'https://m.mcloud.139.com'
REFERER = 'https://m.mcloud.139.com/portal/mobilecloud/index.html'

# ---- 会员宠爱礼官方活动页与市场名（bundle 静态提取） ----
MCLOUDDAY_MARKET = 'National_MCloudDay'
MCLOUDDAY_REFERER = 'https://m.mcloud.139.com/huiyuanri/index.html?path=mCloudDay&enableShare=1'
MCLOUDDAY_ENTRY = ('https://m.mcloud.139.com/huiyuanri/index.html'
                   '?assistCode=Jub5V5aW91&enableShare=1&path=mCloudDay')

# ---- 趣玩AI（/ycloud/funai） ----
FUNAI_MODULE = '/ycloud/funai/api/page/getmodule'
FUNAI_PRIZES = '/ycloud/funai/api/page/prizes'
FUNAI_PRIZE_LIST = '/ycloud/funai/api/page/prizeList'
FUNAI_REGISTER = '/ycloud/funai/api/page/register'
FUNAI_LOTTERY = '/ycloud/funai/api/page/lottery'
FUNAI_TIMED_LOTTERY = '/ycloud/funai/api/timed/lottery'

# ---- 会员宠爱礼（/ycloud/mcloudday） ----
ACTIVITY_INFO = '/ycloud/mcloudday/common/activityInfo'
GIFT_LIST = '/ycloud/mcloudday/gift/list'
GIFT_NATIONAL = '/ycloud/mcloudday/gift/nationalPrizeList'
GIFT_PROV = '/ycloud/mcloudday/gift/provPrizeList'
GIFT_VERIFY = '/ycloud/mcloudday/gift/verify'
GIFT_SMS_CODE = '/ycloud/mcloudday/gift/getSmsCode'
GIFT_RECEIVE = '/ycloud/mcloudday/gift/receive'
BLINDBOX_INFO = '/ycloud/mcloudday/blindbox/lotteryInfo'
BLINDBOX_LOTTERY = '/ycloud/mcloudday/blindbox/lottery'
BLINDBOX_RECORD = '/ycloud/mcloudday/blindbox/listCloudRecord'
PRIZE_LOG = '/ycloud/prizeApi/checkPrize/getUserPrizeLogPageV2'

READ_PATHS = frozenset({
    FUNAI_MODULE, FUNAI_PRIZES, FUNAI_PRIZE_LIST,
    ACTIVITY_INFO, GIFT_LIST, GIFT_NATIONAL, GIFT_PROV,
    BLINDBOX_INFO, BLINDBOX_RECORD, PRIZE_LOG,
})
WRITE_PATHS = frozenset({
    FUNAI_REGISTER, FUNAI_LOTTERY, FUNAI_TIMED_LOTTERY,
    GIFT_VERIFY, GIFT_SMS_CODE, GIFT_RECEIVE, BLINDBOX_LOTTERY,
})

# 官方结果码（bundle 静态提取；写接口未实测）
INELIGIBLE_CODES = frozenset({10001, 10006})        # 不符合活动资格
SOLD_OUT_CODES = frozenset({10015, 400, 415, 419})  # 奖品已售罄 / 已领完
SMS_CODE_INVALID = 10004                            # 验证码错误
SMS_TOO_FREQUENT = 509                              # 请勿重复点击，1 分钟后再试

# 官方 bundle 中存在、但本次未接通的能力（页面必须如实标注，不得伪造为已完成）。
NOT_CONNECTED = (
    {'key': 'funai_alipay', 'title': '支付宝话费红包领取',
     'reason': '官方 bundle 内未见支付宝授权/领取接口，领取方式未核实，未接通。'},
    {'key': 'funai_2gb', 'title': '趣玩AI 2GB 流量券（get2GbPrize）',
     'reason': '接口存在但请求参数与发放口径未核实，未接通。'},
    {'key': 'funai_zhangting', 'title': '趣玩AI 掌厅抽奖（zhangtingLottery）',
     'reason': '接口存在但参数与资格口径未核实，未接通。'},
    {'key': 'funai_timed_task', 'title': '趣玩AI 定时任务（timed/transcriptioncompleted）',
     'reason': '需上传真实转写结果，无可自动完成的业务接口，未接通。'},
    {'key': 'funai_invite', 'title': '趣玩AI 邀请好友（invite/getcode、accept）',
     'reason': '需要真实好友参与，属外部授权，未接通。'},
    {'key': 'mcloudday_invite', 'title': '会员宠爱礼 邀请（invite/generateInviteCode、acceptInvite）',
     'reason': '需要真实好友参与，属外部授权，未接通。'},
    {'key': 'mcloudday_cloudphone', 'title': '云手机卡领取（cloudphoneCard/receive）',
     'reason': '接口存在但参数与资格口径未核实，未接通。'},
    {'key': 'mcloudday_surprise', 'title': '盲盒惊喜奖品（blindbox/receiveSurprisePrize）',
     'reason': '接口存在但参数与资格口径未核实，未接通。'},
    {'key': 'mcloudday_validate', 'title': '活动校验（mcloudday/common/validate）',
     'reason': 'POST 且无请求体，是否改变账号状态未核实，未调用。'},
)

# 写接口按官方口径实现，但**尚未实测**（禁止真实提交验证）；实测通过后应移除对应条目。
UNVERIFIED_SUBMIT = (
    {'key': 'funai_lottery', 'title': '趣玩AI 抽奖',
     'note': '提交参数口径未核实；结果以官方 prizes/prizeList 回查为准。'},
    {'key': 'blindbox_lottery', 'title': '会员宠爱礼 盲盒抽奖',
     'note': '提交参数口径未核实；结果以 blindbox/listCloudRecord 回查为准。'},
)

# 已实测通过的写接口：真实提交后经官方只读回查命中本次操作，才移到这里。
VERIFIED_SUBMIT = (
    {'key': 'gift_receive', 'title': '会员宠爱礼 16 日多选一',
     'note': '已实测：预检 → 短信验证码 → 提交全链路打通，提交后经官方 gift/list 回查命中本次奖品；'
             '数美 deviceId 按账号生成并复用，验证码按官方口径编码（6 位 Base64 / 4 位 MD5）。'},
)

_AUTH_HINTS = ('登录', '失效', '过期', 'token', 'jwt', '未登录')
_RATE_HINTS = ('频繁', '限流', '稍后再试', '-800')
_VERIFY_HINTS = ('验证', '验证码', '风控', '风险', '安全校验', '设备')


def _first(row: dict, *keys):
    for key in keys:
        value = row.get(key)
        if value not in (None, ''):
            return value
    return None


def _rows(value) -> list[dict]:
    """官方返回可能是 list、{'list': [...]} 或 {'records': [...]}，统一成 list[dict]。"""
    if isinstance(value, list):
        return [row for row in value if isinstance(row, dict)]
    if isinstance(value, dict):
        for key in ('list', 'records', 'rows', 'data', 'resultList'):
            inner = value.get(key)
            if isinstance(inner, list):
                return [row for row in inner if isinstance(row, dict)]
    return []


def _code(envelope: dict):
    code = envelope.get('code')
    return code if type(code) is int else None


def _message(envelope: dict) -> str:
    """官方提示：手机号一律脱敏，截断长度。"""
    return clean_message(envelope.get('msg') or envelope.get('message') or '')


def _reject(message: str, code: str, status: int = 409) -> CheckinError:
    """官方已明确应答：按「明确拒绝」处理，调度层先回查官方状态，不自动重试。"""
    error = CheckinError(message, code, status)
    error.definitive_rejection = True
    return error


def encode_sms_code(code: str) -> str:
    """6 位验证码：官方 ``Pe["a"].encode`` = js-base64 3.7.7 ``encode``（标准 Base64，UTF-8）。"""
    return base64.b64encode(code.encode('utf-8')).decode('ascii')


def md5_sms_code(code: str) -> str:
    """4 位验证码：官方 ``he.a.MD5(code).toString()`` = crypto-js MD5 十六进制串（小写）。"""
    return hashlib.md5(code.encode('utf-8')).hexdigest()


def valid_device_id(value) -> bool:
    """数美 deviceId 校验：官方 SDK 产出 ``B`` 开头、长度 ≥32 的标识。"""
    return (isinstance(value, str) and value.startswith('B') and len(value) >= 32
            and not any(ch in value for ch in '\r\n'))


def _check_prize_id(prize_id) -> str:
    if not isinstance(prize_id, str) or not prize_id.strip() or any(ch in prize_id for ch in '\r\n'):
        raise CheckinError('请选择有效的奖品编号。', 'INVALID_OPERATION', 400)
    return prize_id


def build_receive_body(prize_id, sms_code, *, sms_seq=None, order_id=None, device_id=None) -> dict:
    """按官方口径组装 ``gift/receive`` 请求体；缺 deviceId / 验证码时**拒绝提交**（不发请求）。

    官方前端校验：有 ``orderId`` 时验证码必须是 6 位纯数字，否则必须是 4 位纯数字；
    ``receive`` 永远必须带 ``smsCode`` 与 ``deviceId``。
    """
    prize_id = _check_prize_id(prize_id)
    if not valid_device_id(device_id):
        raise CheckinError('缺少有效的数美设备标识，无法提交领取；请稍后重试。', 'DEVICE_ID_REQUIRED', 400)
    if not isinstance(sms_code, str) or not sms_code.strip():
        raise CheckinError('提交领取必须填写短信验证码。', 'SMS_CODE_REQUIRED', 400)
    code = sms_code.strip()
    if not code.isdigit():
        raise CheckinError('请输入正确的验证码。', 'INVALID_SMS_CODE', 400)
    seq = sms_seq.strip() if isinstance(sms_seq, str) else (str(sms_seq) if sms_seq not in (None, '') else '')
    order = order_id.strip() if isinstance(order_id, str) else (str(order_id) if order_id not in (None, '') else '')
    if any(ch in seq + order for ch in '\r\n'):
        raise CheckinError('短信会话标识无效。', 'INVALID_SMS_CONTEXT', 400)
    if order or seq:
        if not (seq and order):
            raise CheckinError('短信会话标识不完整（需同时提供 smsSeq 与 orderId）。',
                               'INVALID_SMS_CONTEXT', 400)
        if len(code) != 6:
            raise CheckinError('官方已下发短信会话，验证码必须是 6 位。', 'INVALID_SMS_CODE', 400)
        return {'prizeId': prize_id, 'smsSeq': seq, 'orderId': order,
                'smsCode': encode_sms_code(code), 'deviceId': device_id}
    if len(code) != 4:
        raise CheckinError('请输入正确的验证码（4 位）。', 'INVALID_SMS_CODE', 400)
    return {'prizeId': prize_id, 'smsCode': md5_sms_code(code), 'deviceId': device_id}


def normalize_module(result) -> dict:
    if not isinstance(result, dict):
        raise CheckinError('趣玩AI 活动配置格式异常。', 'UPSTREAM_FORMAT', 409)
    return {
        'module_id': str(result.get('moduleId') or ''),
        'title': str(result.get('title') or '趣玩AI赢好礼'),
        'start_time': str(result.get('startTime') or ''),
        'end_time': str(result.get('endTime') or ''),
    }


def normalize_prizes(result) -> list[dict]:
    """趣玩AI 奖品记录。字段口径未核实，只做保守映射，未知字段不臆造。"""
    rows = []
    for row in _rows(result):
        rows.append({
            'prize_id': str(_first(row, 'prizeId', 'id', 'prizeCode') or ''),
            'name': str(_first(row, 'prizeName', 'name', 'prizeTitle') or ''),
            'status': str(_first(row, 'status', 'state', 'receiveStatus') or ''),
            'won_at': str(_first(row, 'winTime', 'prizeTime', 'createTime', 'acceptDate') or ''),
        })
    return rows


def normalize_gifts(result) -> list[dict]:
    """会员宠爱礼奖品列表（官方已核实字段：prizeId/prizeName/hasStock/receiveFlag/provFlag/prov）。"""
    if not isinstance(result, dict):
        raise CheckinError('会员宠爱礼奖品列表格式异常。', 'UPSTREAM_FORMAT', 409)
    rows = []
    for key in ('nationalPrizeList', 'provPrizeList'):
        for row in _rows(result.get(key)):
            prize_id = _first(row, 'prizeId', 'id')
            if prize_id in (None, ''):
                continue
            rows.append({
                'prize_id': str(prize_id),
                'name': str(_first(row, 'prizeName', 'name') or ''),
                'has_stock': bool(row.get('hasStock')),
                'received': bool(row.get('receiveFlag')),
                'prov': str(row.get('prov') or ''),
                'prov_flag': str(row.get('provFlag') or ''),
                'scope': 'national' if key == 'nationalPrizeList' else 'prov',
            })
    return rows


def normalize_records(result) -> list[dict]:
    rows = []
    for row in _rows(result):
        rows.append({
            'prize_id': str(_first(row, 'prizeId', 'id') or ''),
            'name': str(_first(row, 'prizeName', 'name', 'prizeTitle') or ''),
            'won_at': str(_first(row, 'winTime', 'prizeTime', 'createTime', 'acceptDate', 'recordTime') or ''),
        })
    return rows


# activityInfo 只保留脱敏字段（白名单），任何未列出的字段（含手机号、cookie）一律不带出。
_ACTIVITY_INFO_FIELDS = (
    ('market_name', ('marketName',)),
    ('activity_name', ('activityName', 'title', 'name')),
    ('online', ('online', 'isOnline', 'activityOnline', 'activityStatus', 'status')),
    ('is_login', ('isLogin',)),
    ('member_level', ('memberLevel', 'memberLevelName', 'vipLevel')),
    ('start_time', ('startTime', 'activityStartTime', 'beginTime')),
    ('end_time', ('endTime', 'activityEndTime', 'overTime')),
)


def normalize_activity_info(result) -> dict:
    """活动信息（只读）：只保留脱敏白名单字段，未知字段不臆造、不带出。"""
    if not isinstance(result, dict):
        raise CheckinError('会员宠爱礼活动信息格式异常。', 'UPSTREAM_FORMAT', 409)
    info = {}
    for field, keys in _ACTIVITY_INFO_FIELDS:
        value = _first(result, *keys)
        if field in ('online', 'is_login'):
            info[field] = bool(value) if value not in (None, '') else None
        else:
            info[field] = str(value) if value not in (None, '') else ''
    return info


def _session_jwt(session) -> str:
    """取会话已有的 jwtToken（登录态），不重新换票。"""
    for holder in (getattr(session, 'headers', None), getattr(session, 'cookies', None)):
        getter = getattr(holder, 'get', None)
        value = getter('jwtToken') if callable(getter) else None
        if isinstance(value, str) and value.strip() and not any(ch in value for ch in '\r\n;'):
            return value
    return ''


class CloudPlayClient:
    """借用 ``CloudActivityClient`` 已建立的云盘会话调用活动接口。"""

    def __init__(self, activity, *, now=None):
        self.activity = activity
        self.now = now
        self.session = None

    @contextmanager
    def connect(self):
        try:
            with self.activity.connect():
                self.session = self.activity.session
                try:
                    yield self
                finally:
                    self.session = None
        except AppCredentialError as error:
            # 共享 APP 凭据失效/换票被官方拒绝：按登录失效给出结构化错误，绝不让它冒成 500。
            required = bool(getattr(error, 'login_required', False))
            raise CheckinError(str(error), 'APP_LOGIN_REQUIRED' if required else 'CLOUD_LOGIN_REQUIRED',
                               401 if required else 502) from error
        except AppLoginError as error:
            raise CheckinError(str(error), 'CLOUD_LOGIN_REQUIRED', 502) from error

    def set_device(self, profile) -> None:
        """把数美设备档案交给底层会话（影响 User-Agent）；deviceId 由调度层显式传入请求体。"""
        setter = getattr(self.activity, 'set_device', None)
        if setter is not None:
            setter(profile)

    # ------------------------------------------------------------------ 传输

    def _headers(self, session, path, body) -> dict:
        if path.startswith('/ycloud/mcloudday/'):
            # 官方 axios 实例口径：activityId 来自 marketName、带 X-Requested-With、**不带 mcloud-sign**。
            headers = {
                **self.activity._base_headers(referer=MCLOUDDAY_REFERER),
                'activityId': MCLOUDDAY_MARKET,
                'appVersion': '0.0.0.0',
                'Content-Type': 'application/json;charset=UTF-8',
                'X-Requested-With': 'XMLHttpRequest',
            }
            jwt = _session_jwt(session)
            if jwt:
                headers['jwtToken'] = jwt
            return headers
        return {
            **self.activity._base_headers(referer=REFERER),
            'mcloud-sign': mcloud_sign(body, now=self.now() if self.now is not None else None),
        }

    def _exchange(self, method, path, payload=None, *, writing=False, before_submit=None,
                  allow_recover=True) -> dict:
        """发一次请求并返回官方信封（``{code, msg, result}``）；业务码不在此处判定。"""
        if path not in (READ_PATHS | WRITE_PATHS):
            raise CheckinError('未核验的云盘活动接口，已拒绝请求。', 'UNVERIFIED_ENDPOINT', 409)
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        if writing and path not in WRITE_PATHS:
            raise CheckinError('该接口按只读处理，未提交。', 'UNVERIFIED_ENDPOINT', 409)
        session = self.session
        if session is None:
            raise CheckinError('云盘活动会话未建立，请重新查询。', 'CLOUD_LOGIN_REQUIRED', 401)
        if writing and before_submit is not None:
            before_submit()
        body = payload if isinstance(payload, dict) else {}
        options = {'headers': self._headers(session, path, body), 'timeout': (10, 25),
                   'allow_redirects': False}
        if method == 'GET':
            options['params'] = body
        else:
            options['json'] = body
        try:
            response = session.request(method, BASE + path, **options)
        except RequestException as error:
            raise CheckinError(
                '提交结果尚未核实，请先回查官方状态，不会自动重试。' if writing
                else '连接移动云盘活动服务失败，请稍后刷新。',
                'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK',
                502,
                uncertain=writing,
            ) from error

        if response.status_code == 401:
            if not writing and allow_recover and self._recover(session):
                return self._exchange(method, path, payload, writing=writing, allow_recover=False)
            raise CheckinError('云盘活动会话已失效，请重新查询。', 'CLOUD_LOGIN_REQUIRED', 401, uncertain=writing)

        if response.status_code != 200:
            raise CheckinError(
                f'云盘活动接口 HTTP {response.status_code}。', 'UPSTREAM_REJECTED', 409, uncertain=writing)

        try:
            envelope = response.json()
        except (ValueError, TypeError) as error:
            raise CheckinError('云盘活动返回非 JSON，协议可能已变化。', 'UPSTREAM_FORMAT', 409,
                               uncertain=writing) from error
        if not isinstance(envelope, dict):
            raise CheckinError('云盘活动响应必须为 JSON 对象。', 'UPSTREAM_FORMAT', 409, uncertain=writing)
        return envelope

    def _call(self, method, path, payload=None, *, writing=False, before_submit=None, allow_recover=True):
        """通用调用：官方业务码非 0 时按提示词分类抛错，成功返回 ``result``。"""
        envelope = self._exchange(method, path, payload, writing=writing,
                                  before_submit=before_submit, allow_recover=allow_recover)
        code = _code(envelope)
        if code != 0:
            message = _message(envelope)
            safe = str(code) if code is not None else '未知'
            if any(hint in message.lower() for hint in _VERIFY_HINTS):
                error = CheckinError(f'官方要求人工验证（code={safe}），已停止自动重试。',
                                     'VERIFICATION_REQUIRED', 409)
            elif any(hint in message.lower() for hint in _RATE_HINTS):
                error = CheckinError(f'官方限流（code={safe}），请稍后手动重试。',
                                     'RATE_LIMITED', 409)
            elif code in (-1, 401, 403, 1001, 2001, 40001, 40003) or any(
                    hint in message.lower() for hint in _AUTH_HINTS):
                error = CheckinError(f'云盘会话需要恢复（code={safe}）。', 'CLOUD_LOGIN_REQUIRED', 401)
            else:
                error = CheckinError(f'云盘活动请求未成功（code={safe}）。', 'UPSTREAM_REJECTED', 409)
            # 官方已明确应答（HTTP 200 + 业务码）：属明确拒绝，由调度层先回查官方状态再决定，不自动重试。
            error.definitive_rejection = writing
            raise error
        return envelope.get('result') if 'result' in envelope else envelope

    def _recover(self, session) -> bool:
        """只读请求遇到官方明确失效时，复用 cloud:activity 既有恢复通道一次。"""
        cache = getattr(self.activity, 'cache', None)
        if cache is None or not hasattr(session, '_credential_binding'):
            return False
        try:
            return bool(cache.recover(session))
        except Exception:
            return False

    # ------------------------------------------------------------------ 只读

    def funai_module(self) -> dict:
        return normalize_module(self._call('GET', FUNAI_MODULE))

    def funai_prizes(self) -> list[dict]:
        return normalize_prizes(self._call('GET', FUNAI_PRIZES))

    def funai_prize_list(self) -> list[dict]:
        return normalize_prizes(self._call('GET', FUNAI_PRIZE_LIST))

    def activity_info(self) -> dict:
        """活动信息（只读、脱敏白名单）：是否在线、会员等级、活动起止时间、marketName。"""
        return normalize_activity_info(
            self._call('GET', ACTIVITY_INFO, {'marketName': MCLOUDDAY_MARKET}))

    def gift_list(self) -> list[dict]:
        return normalize_gifts(self._call('GET', GIFT_LIST))

    # 注意：nationalPrizeList / provPrizeList 在该网关 nginx 404（接口不存在），仅保留旧签名，
    # 奖品列表一律走 gift/list（其响应内含 nationalPrizeList / provPrizeList 两个数组）。
    def gift_national(self) -> list[dict]:
        return normalize_gifts(self._call('GET', GIFT_NATIONAL))

    def gift_prov(self) -> list[dict]:
        return normalize_gifts(self._call('GET', GIFT_PROV))

    def blindbox_info(self):
        return self._call('GET', BLINDBOX_INFO)

    def blindbox_records(self) -> list[dict]:
        return normalize_records(self._call('GET', BLINDBOX_RECORD))

    def prize_log(self) -> list[dict]:
        return normalize_records(self._call('GET', PRIZE_LOG))

    # ------------------------------------------------------------------ 预检 / 验证码 / 提交

    def gift_verify(self, prize_id: str, *, before_submit=None) -> dict:
        """领取**预检**（只发 ``{"prizeId"}``，官方无 deviceId、不改状态、不落任何本地状态）。

        ``code === 0`` → 需要短信验证码；``[10001, 10006]`` → 不符合活动资格；
        其它码 → 按拒绝处理并原样带出官方 ``msg``（不重试）。
        ``before_submit`` 仅为兼容旧调用签名而保留：预检不改变任何状态，**不会**调用它。
        """
        prize_id = _check_prize_id(prize_id)
        envelope = self._exchange('POST', GIFT_VERIFY, {'prizeId': prize_id})
        code, message = _code(envelope), _message(envelope)
        if code == 0:
            return {'ok': True, 'code': 0, 'need_sms': True, 'eligible': True,
                    'message': message or '官方要求短信验证码，请获取并填写验证码后提交。'}
        if code in INELIGIBLE_CODES:
            return {'ok': False, 'code': code, 'need_sms': False, 'eligible': False,
                    'message': message or '该账号不符合本次活动资格。'}
        raise _reject(f'官方拒绝领取预检（code={code if code is not None else "未知"}）：'
                      f'{message or "未提供原因"}，已停止，不会重试。', 'UPSTREAM_REJECTED')

    def gift_sms_code(self, prize_id: str, *, before_submit=None) -> dict:
        """发短信验证码（写请求：不自动重试、不自动恢复会话、不自动重发）。"""
        prize_id = _check_prize_id(prize_id)
        envelope = self._exchange('POST', GIFT_SMS_CODE, {'prizeId': prize_id}, writing=True,
                                  before_submit=before_submit, allow_recover=False)
        code, message = _code(envelope), _message(envelope)
        if code == 0:
            result = envelope.get('result') if isinstance(envelope.get('result'), dict) else {}
            return {'ok': True, 'code': 0,
                    'sms_seq': str(result.get('smsSeq') or ''),
                    'order_id': str(result.get('orderId') or ''),
                    'message': message or '验证码已发送，请填写后提交领取。'}
        if code == SMS_TOO_FREQUENT:
            raise _reject('请勿重复点击，1 分钟后再试。', 'RATE_LIMITED')
        if code in SOLD_OUT_CODES:
            raise _reject('该奖品已售罄或已领完。', 'PRIZE_SOLD_OUT')
        raise _reject(f'验证码发送失败（code={code if code is not None else "未知"}）：'
                      f'{message or "未提供原因"}，已停止，不会重试。', 'UPSTREAM_REJECTED')

    def gift_receive(self, prize_id: str, *, sms_code, sms_seq=None, order_id=None,
                     device_id=None, before_submit=None) -> dict:
        """提交领取（写请求）：**必须**带 ``sms_code`` 与数美 ``device_id``，否则拒绝提交。"""
        body = build_receive_body(prize_id, sms_code, sms_seq=sms_seq, order_id=order_id,
                                  device_id=device_id)
        envelope = self._exchange('POST', GIFT_RECEIVE, body, writing=True,
                                  before_submit=before_submit, allow_recover=False)
        code, message = _code(envelope), _message(envelope)
        if code == 0:
            return {'ok': True, 'code': 0, 'message': message or '官方已受理领取。',
                    'result': envelope.get('result')}
        if code == SMS_CODE_INVALID:
            raise _reject('短信验证码错误，请核对后重新提交。', 'SMS_CODE_INVALID')
        if code in SOLD_OUT_CODES:
            raise _reject('该奖品已售罄或已领完。', 'PRIZE_SOLD_OUT')
        raise _reject(f'官方拒绝领取（code={code if code is not None else "未知"}）：'
                      f'{message or "未提供原因"}，已停止，不会重试。', 'UPSTREAM_REJECTED')

    def funai_register(self, *, before_submit=None):
        return self._call('POST', FUNAI_REGISTER, {}, writing=True, before_submit=before_submit)

    def funai_lottery(self, *, before_submit=None):
        return self._call('POST', FUNAI_LOTTERY, {}, writing=True, before_submit=before_submit)

    def blindbox_lottery(self, *, before_submit=None):
        return self._call('POST', BLINDBOX_LOTTERY, {}, writing=True, before_submit=before_submit)
