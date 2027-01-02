"""COC3 画布抽奖官方接口客户端（纯 Python，无浏览器）。

会话：共享 APP 凭据 → COC 域登录 → ``user/authenticationLogin`` +
``user/getCmPassPortTokenByUid`` → ``/coc3/gr/login/ssoRights/userLoginV2``
（businessType=RIGHTS_MARKET）→ 请求头 ``phone`` + Cookie ``User-Token``。

只读接口：currentLottery / residueLotteryCount / lotteryList /
getActLotteryRecord / getRemainLotteryRecord。
写接口：lottery（结果不确定时绝不重放）。
"""
from contextlib import contextmanager
import json
import re
import secrets

from activities.coc_client import CocClient, CocError, ORIGIN
from recharge.cmcc import mask_phone
from workspace.feature_runtime import feature_running
from workspace.http_transport import requests

COC3 = ORIGIN + '/coc3'
LOTTERY = COC3 + '/coc3-market-activity/cmpp-manage/lottery/'
# 画布组件 bundle 的 axios baseURL 取页面 origin 前两级（/coc3/），组件内路径为
# ``cmpp-manage/lottery/...``；``/coc3-market-activity`` 前缀已实测返回业务码而非 404。
# 只读请求遇到 404/405 时回退到该前缀一次，写请求不回退。
LOTTERY_ALT = COC3 + '/cmpp-manage/lottery/'
LOGIN = COC3 + '/gr/login/ssoRights/userLoginV2'
SCOPE = 'rights-market:canvas-lottery'
ALIASES = ('rights-market:net-age-surprise',)
TARGET_SOURCE_ID = '056002'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36')

ACTIVITIES = {
    'shake': {
        'key': 'shake',
        'title': '好运摇一摇',
        'page_path': 'ydagrdcjyyy',
        'page_id': '24882',
        'activity_id': 17956,
        'channel_code': 'P00000153130',
        'start_at': '2026-11-20T00:00:00+08:00',
        'end_at': '2027-02-28T23:59:59+08:00',
        'prizes': ['500MB 流量', '2GB 流量', '5 元话费券', '100 元话费券'],
        'tasks': [{'task_id': 3341, 'name': '邀请好友'},
                  {'task_id': 3292, 'name': '订购会员'},
                  {'task_id': 3290, 'name': '访问指定页'}],
        'external_chances': False,
        'chance_note': '每自然月访问活动页可获得抽奖次数；次数以官方查询为准。',
    },
    'newcomer': {
        'key': 'newcomer',
        'title': '新人有好礼',
        'page_path': '2026xryhl',
        'page_id': '18975',
        'activity_id': 17085,
        'channel_code': 'P00000112160',
        'touch_code': 'P00000104637',
        'start_at': '2026-04-20T00:00:00+08:00',
        'end_at': '2026-12-31T23:59:59+08:00',
        'prizes': ['2GB 流量', '500MB 流量', '2 元话费券', '10 元话费券'],
        'tasks': [{'task_id': 2808, 'name': '关注公众号'},
                  {'task_id': 2809, 'name': '关注微博'},
                  {'task_id': 2810, 'name': '小红书资格券'},
                  {'task_id': 2811, 'name': '抖音资格券'}],
        'external_chances': True,
        'chance_note': '抽奖次数需在 App/站外完成任务（关注公众号、微博，订购小红书/抖音资格券）获得，'
                       '纯协议无法获取；本页只能查询并消耗账号已有的次数。',
    },
    'weekly': {
        'key': 'weekly',
        'title': '周周有权益 · 周周好礼翻牌',
        'page_path': 'zzcj3',
        'page_id': '21183',
        'activity_id': 17765,
        'channel_code': 'P00000152630',
        'start_at': '2026-10-01T00:00:00+08:00',
        'end_at': '2027-03-31T23:59:59+08:00',
        'prizes': ['美团 188 元券包', '青桔 19.9 元出行券包', 'CoCo 5.5 元 2 选 1 券',
                   '一嗨租车 35 元无门槛券', '一嗨租车 30 元无门槛券', '美团出行省钱卡'],
        'tasks': [{'task_id': 3146, 'name': '访问移动爱购商城'},
                  {'task_id': 3144, 'name': '浏览我的权益页'},
                  {'task_id': 3152, 'name': '访问爱购直播间'},
                  {'task_id': 3145, 'name': '浏览签到有礼活动'},
                  {'task_id': 3151, 'name': '浏览铂金会员页面'},
                  {'task_id': 3148, 'name': '逛甄选专区'},
                  {'task_id': 3150, 'name': '逛 19.9 元特价专区'},
                  {'task_id': 3149, 'name': '逛九州好物专区'},
                  {'task_id': 3147, 'name': '浏览探索频道'}],
        'external_chances': False,
        'chance_note': '每月首次访问活动页可得 2 次翻牌机会，每周来访可额外获得 1 次，完成页面指定访问任务还可获得次数；'
                       '每个用户每月首次翻牌必得奖品，所有次数仅限当月使用，以官方查询为准。',
    },
    'daily2': {
        'key': 'daily2',
        'title': '日日领好礼 · 累签第 2 天抽奖',
        'page_path': '271rrlhlbld',
        'page_id': '25127',
        'activity_id': 17788,
        'channel_code': 'P00000133404',
        'start_at': '2026-10-10T00:00:00+08:00',
        'end_at': '2027-01-31T23:59:59+08:00',
        'prizes': ['100MB 流量日包券', '2 元话费兑换券'],
        'tasks': [{'task_id': 0, 'name': '单月累计签到 2 日'}],
        'external_chances': True,
        'chance_note': '新版规则按自然月累计签到 2 日可抽 100MB 流量日包券或 2 元话费兑换券，每档每自然月仅可参加一次。本页不代签、不代领，仅查询并消耗已有次数。',
    },
    'daily3': {
        'key': 'daily3',
        'title': '日日领好礼 · 累签第 3 天抽奖',
        'page_path': '271rrlhlbld',
        'page_id': '25127',
        'activity_id': 17789,
        'channel_code': 'P00000133404',
        'start_at': '2026-10-10T00:00:00+08:00',
        'end_at': '2027-01-31T23:59:59+08:00',
        'prizes': ['500MB 流量日包券', '5 元话费兑换券', '66 元话费兑换券'],
        'tasks': [{'task_id': 0, 'name': '单月累计签到 3 日'}],
        'external_chances': True,
        'chance_note': '新版规则按自然月累计签到 3 日可抽 500MB 流量日包券、5 元或 66 元话费兑换券，每档每自然月仅可参加一次。本页不代签、不代领，仅查询并消耗已有次数。',
    },
    'golden_egg': {
        'key': 'golden_egg',
        'title': '日日领好礼 · 砸金蛋每日抽奖',
        'page_path': '271rrlhlbld',
        'page_id': '25127',
        'activity_id': 18091,
        'channel_code': 'P00000133404',
        'start_at': '2026-12-18T00:00:00+08:00',
        'end_at': '2027-02-28T23:59:59+08:00',
        'prizes': ['大额话费券', '热门权益'],
        'tasks': [{'task_id': 0, 'name': '自然月累计互动满 3 日'}],
        'external_chances': True,
        'chance_note': '新版规则按自然月累计互动满 3 日后，自第 3 日起每日可参与 1 次砸金蛋，有机会获得大额话费券或热门权益；'
                       '机会需完成官方互动任务获得，本页不代互动，仅查询并消耗账号已有次数。',
    },
}

SESSION_EXPIRED = '-516'
# 只读请求里代表「业务会话失效」的官方码：-516 未登录、40006 用户信息已过期、926 会话失效。
# 只有只读路径会据此按需恢复一次会话；写请求永不自动恢复。
SESSION_EXPIRED_CODES = (SESSION_EXPIRED, '40006', '926')
NO_PRIZE_CODES = ('-70039', '-61014', '-61015', '-16')
# currentLottery 在「没有抽奖次数」时仍返回 200，但内层 resultCode 为 -61004
# （实测：新人有好礼 0 次时 resultMsg=「您已经没有抽奖次数，请分享指定链接或购买指定商品获得！」）。
# 这类码属于可展示的官方状态，不能当作查询失败。
NO_CHANCE_CODES = ('-61004',)

# 抽奖请求的风控头按官方页面实测形状发送：wasmParams 是 getroto 的 JSON 字符串，
# WASM 不可用时官方页面发 "[]"；gr-risk-p3 取 sessionStorage 的 risk-device-token，
# net_age 生产已验证的写法是发空串。纯 Python 环境跑官方 Wheel 0.0.8 gettoken
# （带 ConstID DFP 设备令牌）实测返回 code=0 且 data 为空，拿不到 roto，
# 所以这里不伪造任何风控值；服务端若要求风控参数会返回 data.risk，按风控分支停止。


def _receipt_hint(value):
    """回执无法确认时带上官方返回形状：只输出返回码、提示与字段名，不输出任何凭据。"""
    if not isinstance(value, dict):
        return ''
    code = value.get('code', value.get('resultCode'))
    note = str(value.get('msg') or value.get('message') or value.get('resultMsg') or '')[:60]
    data = value.get('data')
    keys = '、'.join(sorted(str(key) for key in data)[:5]) if isinstance(data, dict) else ''
    return '（官方返回码：%s；提示：%s；data字段：%s）' % (code, note or '无', keys or '无')


def _first(value):
    """官方回执里的活动商品与抽奖记录可能是对象或数组，统一取第一项。"""
    if isinstance(value, list):
        return value[0] if value and isinstance(value[0], dict) else None
    return value if isinstance(value, dict) else None


def _shape_hint(data):
    """回执字段形状（只输出类型与字段名），用于定位官方返回结构。"""
    if not isinstance(data, dict):
        return ''
    parts = []
    for name in ('activitySales', 'lotteryRecord'):
        value = data.get(name)
        if isinstance(value, list):
            parts.append('%s=数组[%d]' % (name, len(value)))
            value = value[0] if value else None
        if isinstance(value, dict):
            parts.append('%s={%s}' % (name, '、'.join(sorted(str(key) for key in value)[:6])))
        else:
            parts.append('%s=%s' % (name, type(value).__name__))
    return '（回执形状：%s）' % '；'.join(parts)


_PRIZE_NAME_KEYS = ('showName', 'salesUnitName', 'prizeName', 'goodsName', 'name')


def _prize_name(*sources):
    """从官方回执的若干候选结构里取奖品名；取不到就返回空串，由调用方标记待核对。"""
    for source in sources:
        if not isinstance(source, dict):
            continue
        for key in _PRIZE_NAME_KEYS:
            text = str(source.get(key) or '').strip()
            if text:
                return text[:120]
    return ''


def _receipt_without_unit(value, data, record_id, record):
    """新版回执没有 salesUnitId：按官方提示判定是否中奖，奖品名尽量取，取不到标记待核对。"""
    note = str(value.get('msg') or value.get('message') or value.get('resultMsg') or '')
    if '中奖' not in note:
        raise CanvasLotteryError('官方奖品类型暂无法确认，已停止后续抽奖。' + _shape_hint(data),
                                 'RESULT_UNCERTAIN', uncertain=True)
    won = '未中奖' not in note
    pools = data.get('multiPoolLotteryVOList')
    pool_items = [item for item in pools if isinstance(item, dict)] if isinstance(pools, list) else []
    name = _prize_name(record, data.get('activitySales'), *pool_items)
    result = {'record_id': record_id, 'won': won,
              'name': name or ('官方已确认中奖，奖品名称请在中国移动 App 核对' if won else '未中奖'),
              'date': str(record.get('createTime') or '')[:30] if isinstance(record, dict) else '',
              'needs_address': False}
    if won and not name:
        result['name_unverified'] = True
    return result


class CanvasLotteryError(Exception):
    def __init__(self, message, code='CANVAS_LOTTERY_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.code, self.status, self.uncertain = str(code), status, uncertain


def clean_message(value):
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


def entry_url(activity):
    return (f'{COC3}/canvas/rightsmarket-h5-canvas/online/{activity["page_path"]}'
            f'?channelCode={activity["channel_code"]}')


def _codes(value):
    """Return (outer code, inner resultCode, data, message) for a COC3 reply.

    已核实的两种外壳：``{"code":200,"data":{...,"resultCode":0}}`` 与网关直接返回的
    ``{"resultCode":-516,"msg":"用户未登录或登录已失效"}``。
    """
    outer = value.get('code')
    data = value.get('data')
    inner = data.get('resultCode') if isinstance(data, dict) else value.get('resultCode')
    if outer is None and isinstance(data, dict) and 'resultCode' in value:
        inner = value.get('resultCode')
    message = value.get('msg') or (data.get('msg') if isinstance(data, dict) else None)
    return (None if outer is None else str(outer),
            None if inner is None else str(inner),
            data,
            message)


def _detail(value):
    """官方内层提示（resultMsg 优先），用于把「没有次数」等状态如实展示出来。"""
    data = value.get('data')
    if isinstance(data, dict):
        for key in ('resultMsg', 'msg', 'message'):
            if data.get(key):
                return str(data[key])
    return None


class CanvasLotteryClient:
    """单个账号的 COC3 画布抽奖会话。"""

    def __init__(self, credentials_provider, *, credential_cache=None, session_factory=None,
                 coc_factory=None, risk_factory=None):
        self.credentials_provider = credentials_provider
        self.cache = credential_cache
        self.session_factory = session_factory or (
            lambda: requests.Session(impersonate='chrome150', default_headers=False))
        self.coc_factory = coc_factory
        self.risk_factory = risk_factory
        self.session = None
        self.snapshot = None

    # ------------------------------------------------------------ 会话

    def _coc(self, entry):
        if self.coc_factory is not None:
            return self.coc_factory(entry)
        return CocClient(self.credentials_provider, entry=entry, credential_cache=self.cache)

    def _authorize(self, snapshot, session, entry):
        phone = mask_phone(snapshot['phone'])
        coc = self._coc(entry)
        try:
            coc.connect()
            if coc.user.get('maskedMobile') != phone:
                raise CanvasLotteryError('画布会话账号与所选号码不一致。', 'ACCOUNT_MISMATCH', 409)
            token = coc.user.get('token')
            if not token:
                raise CanvasLotteryError('官方未提供画布活动授权。', 'ACTIVITY_AUTH_REQUIRED', 401)
            coc.post('user/authenticationLogin', {'token': token}, mutation=True)
            result = coc.post('user/getCmPassPortTokenByUid',
                              {'token': token, 'targetSourceId': TARGET_SOURCE_ID}, mutation=True)
        except CocError as error:
            raise CanvasLotteryError(clean_message(error), error.code, error.status) from error
        finally:
            coc.close()
        ticket = result.get('cmPassPortToken') if isinstance(result, dict) else None
        if not ticket:
            raise CanvasLotteryError('官方未发放画布活动授权凭据。', 'ACTIVITY_AUTH_REQUIRED', 401)
        value = self._post(LOGIN, {
            'ticket': ticket, 'ticketType': 8, 'businessType': 'RIGHTS_MARKET', 'wxoaType': '',
            'm1': '', 'm2': '', 's1': '', 's2': '', 'from': '',
        }, absolute=True, session=session)
        if str(value.get('code')) != '0':
            raise CanvasLotteryError(f'官方画布活动登录未通过（code={value.get("code")}），'
                                     '请在中国移动 App 核对登录。',
                                     'ACTIVITY_AUTH_REQUIRED', 401)
        user = value.get('data')
        if not isinstance(user, dict) or user.get('mobileMask') != phone or not user.get('token'):
            raise CanvasLotteryError('官方画布活动账号绑定未通过。', 'ACCOUNT_MISMATCH', 409)
        session.headers['phone'] = user['token']
        return {}

    @contextmanager
    def connect(self, activity=None):
        snapshot = self.credentials_provider()
        if snapshot is None:
            raise CanvasLotteryError('请先恢复该共享账号登录。', 'APP_LOGIN_REQUIRED', 401)
        self.snapshot = snapshot
        entry = entry_url(activity or ACTIVITIES['shake'])
        with self.session_factory() as session:
            session.headers.update({
                'Origin': ORIGIN, 'Referer': entry,
                'User-Agent': UA, 'Accept': 'application/json, text/plain, */*',
                'Content-Type': 'application/json;charset=UTF-8', 'Accept-Language': 'zh-CN,zh;q=0.9',
            })
            self.session = session
            try:
                if self.cache is None:
                    self._authorize(snapshot, session, entry)
                else:
                    self.cache.connect(SCOPE, snapshot, session,
                                       lambda: self._authorize(snapshot, session, entry),
                                       headers=('phone',), aliases=ALIASES)
                yield self
            finally:
                self.session = None
                if self.cache is not None:
                    self.cache.sync(session)

    # ------------------------------------------------------------ 传输

    def _post(self, path, payload, *, mutation=False, headers=None, absolute=False, session=None,
              prefix=None):
        if not feature_running():
            raise CanvasLotteryError('活动已停止。', 'STOPPED', 409)
        url = path if absolute else (prefix or LOTTERY) + path
        target = session or self.session
        try:
            response = target.post(url, json=payload, headers=headers or {},
                                   timeout=(5, 12), allow_redirects=False)
        except requests.RequestsError as error:
            raise CanvasLotteryError('连接官方画布活动失败，请稍后核对。', 'UPSTREAM_NETWORK',
                                     uncertain=mutation) from error
        if response.status_code == 401:
            raise CanvasLotteryError('画布活动会话已失效。', 'SESSION_EXPIRED', 401)
        if response.status_code == 429:
            raise CanvasLotteryError('官方请求频繁，已暂停本次操作。', 'RATE_LIMITED', 429)
        if response.status_code in (404, 405) and not absolute and not mutation and prefix is None:
            return self._post(path, payload, headers=headers, session=session, prefix=LOTTERY_ALT)
        if response.status_code != 200:
            try:
                body = response.json()
            except Exception:
                body = None
            raise CanvasLotteryError('官方接口 HTTP %d%s' % (response.status_code, _receipt_hint(body)),
                                     'UPSTREAM_HTTP',
                                     uncertain=mutation)
        try:
            value = response.json()
        except ValueError as error:
            raise CanvasLotteryError('官方响应格式异常。', 'UPSTREAM_FORMAT', uncertain=mutation) from error
        if not isinstance(value, dict):
            raise CanvasLotteryError('官方响应格式异常。', 'UPSTREAM_FORMAT', uncertain=mutation)
        return value

    def _read(self, path, payload, *, allow=()):
        def read():
            value = self._post(path, payload)
            outer, inner, data, message = _codes(value)
            text = str(message or '')
            if (outer in SESSION_EXPIRED_CODES or inner in SESSION_EXPIRED_CODES
                    or '未登录' in text or '已过期' in text):
                raise CanvasLotteryError('画布活动会话已失效。', 'SESSION_EXPIRED', 401)
            if outer not in (None, '200') or (inner not in (None, '0') and inner not in allow):
                raise CanvasLotteryError(clean_message(_detail(value) or message or '官方尚未返回查询结果。'),
                                         'QUERY_FAILED', 409)
            return data

        try:
            return read()
        except CanvasLotteryError as error:
            if error.code != 'SESSION_EXPIRED' or self.cache is None or not self.cache.recover(self.session):
                raise
        return read()

    # ------------------------------------------------------------ 只读

    def current(self, activity):
        data = self._read('currentLottery', {'activityId': activity['activity_id'], 'scene': 1},
                          allow=NO_CHANCE_CODES)
        return data if isinstance(data, dict) else {}

    def remaining(self, activity):
        data = self._read('residueLotteryCount', {'activityId': activity['activity_id']})
        if type(data) is not int or data < 0:
            raise CanvasLotteryError('官方抽奖次数格式异常。', 'UPSTREAM_FORMAT', 409)
        return data

    def records(self, activity):
        data = self._read('lotteryList', {'activityIds': [activity['activity_id']],
                                          'pageIndex': 1, 'pageSize': 10, 'lotteryFlag': False})
        if not isinstance(data, dict):
            raise CanvasLotteryError('官方奖品记录格式异常。', 'UPSTREAM_FORMAT', 409)
        rows = data.get('list')
        if rows is not None and not isinstance(rows, list):
            raise CanvasLotteryError('官方奖品记录格式异常。', 'UPSTREAM_FORMAT', 409)
        if rows is None and str(data.get('total') or '0') != '0':
            raise CanvasLotteryError('官方奖品记录格式异常。', 'UPSTREAM_FORMAT', 409)
        return rows or []

    def act_records(self, activity):
        """活动维度的中奖流水（实测含其他用户记录与手机号字段）。

        仅用于核对官方返回结构，不得当作本账号的奖品记录展示；本账号记录以 lotteryList 为准。
        """
        data = self._read('getActLotteryRecord', {'activityIds': [activity['activity_id']],
                                                  'salesUnitNames': [], 'limit': 10})
        return data if isinstance(data, (dict, list)) else {}

    def remain_records(self, activity):
        data = self._read('getRemainLotteryRecord', {'activityId': activity['activity_id']})
        if isinstance(data, dict):
            rows = data.get('orderIdList')
            return [str(item) for item in rows] if isinstance(rows, list) else []
        if isinstance(data, list):
            return [str(item) for item in data if item is not None]
        return []

    def state(self, activity):
        """查询所需的全部只读信息：活动状态、剩余次数、奖品记录、可抽奖单号。"""
        current = self.current(activity)
        remaining = self.remaining(activity)
        rows = self.records(activity)
        prizes, record_ids, record_map = [], set(), {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            name = str(item.get('showName') or item.get('salesUnitName') or '')[:120]
            date = str(item.get('createTime') or '')[:30]
            unit = str(item.get('salesUnitId'))
            if item.get('id') is not None:
                record_ids.add(str(item['id']))
                record_map[str(item['id'])] = {'name': name, 'date': date, 'unit': unit}
            if unit == '-1' or not name:
                continue
            prizes.append({'name': name, 'date': date})
        # orderId 只在「AI 豆支付抽奖」（currentLottery 返回 skuId 且 joinType=1）时使用；
        # 普通抽奖不带 orderId，也不调用 getRemainLotteryRecord。
        paid = bool(current.get('skuId')) and str(current.get('joinType')) == '1'
        order_ids = []
        if paid:
            try:
                order_ids = self.remain_records(activity)
            except CanvasLotteryError:
                order_ids = []
        return {'remaining': remaining, 'prizes': prizes, 'record_ids': record_ids,
                'records': record_map,
                'order_ids': order_ids, 'current': current, 'paid': paid,
                'need_sms': str(current.get('needSmsCode')) == '1',
                'lottery_check': bool(current.get('lotteryCheck')),
                'current_code': str(current.get('resultCode') or ''),
                'official_note': str(current.get('resultMsg') or '')[:200]}

    # ------------------------------------------------------------ 写

    def _sign(self, activity):
        """本次抽奖要带的风控头参数：默认按官方页面实测形状发空参数，不伪造风控值。"""
        if self.risk_factory is not None:
            return self.risk_factory(entry_url(activity), self.session.headers.get('phone', ''),
                                     self.snapshot)
        return {'wasm_params': [], 'device_token': ''}

    def draw(self, activity, *, before_submit, order_id=None, need_sms=False):
        """提交一次抽奖。返回官方回执；结果不确定时抛出 uncertain 错误，调用方不得重放。"""
        if need_sms:
            raise CanvasLotteryError('官方要求短信验证码后才能抽奖，纯协议不会发送验证码。',
                                     'VERIFICATION_REQUIRED', 409)
        signed = self._sign(activity)
        headers = {'wasmParams': json.dumps(signed['wasm_params'], ensure_ascii=False, separators=(',', ':')),
                   'gr-risk-p3': signed['device_token']}
        payload = {'activityId': activity['activity_id'], 'channelNo': activity['channel_code'],
                   'referer': activity['page_path'], 'manualReceive': True,
                   'orderId': order_id, 'uniqueKey': secrets.token_hex(16), 'operDfp': None}
        if not feature_running():
            raise CanvasLotteryError('活动已停止。', 'STOPPED', 409)
        before_submit()
        value = self._post('lottery', payload, mutation=True, headers=headers)
        code = str(value.get('code'))
        data = value.get('data')
        if code != '60000':
            if value.get('code') is None or code in ('0', '200'):
                raise CanvasLotteryError('官方抽奖回执无法确认，未重复提交。' + _receipt_hint(value),
                                         'RESULT_UNCERTAIN',
                                         uncertain=True)
            if code == SESSION_EXPIRED:
                if self.cache is not None:
                    self.cache.invalidate(self.session)
                raise CanvasLotteryError('画布活动登录已失效，本次未重放抽奖。', 'SESSION_EXPIRED', 401)
            if isinstance(data, dict) and data.get('risk'):
                raise CanvasLotteryError('官方要求进一步验证，已暂停抽奖。', 'VERIFICATION_REQUIRED', 409)
            if code == '-105':
                raise CanvasLotteryError('官方提示抽奖过于频繁，已暂停。', 'RATE_LIMITED', 429)
            if code == '-60001':
                raise CanvasLotteryError('官方活动未在进行中。', 'ACTIVITY_CLOSED', 409)
            if code in NO_PRIZE_CODES:
                raise CanvasLotteryError('官方确认当前暂无可抽取的奖品。', 'INELIGIBLE', 409)
            raise CanvasLotteryError('官方未接受本次抽奖（' + code[:32] + '）。', 'REJECTED', 409)
        sales = _first(data.get('activitySales')) if isinstance(data, dict) else None
        record = _first(data.get('lotteryRecord')) if isinstance(data, dict) else None
        raw_record = data.get('lotteryRecord') if isinstance(data, dict) else None
        record_id = None
        if isinstance(record, dict):
            record_id = record.get('id') or record.get('recordId') or record.get('lotteryRecordId')
        elif isinstance(raw_record, str) and raw_record.strip():
            # 新版回执把抽奖记录直接返回成字符串（记录标识），不再包成对象。
            record_id = raw_record.strip()
        if not isinstance(sales, dict) or record_id is None:
            raise CanvasLotteryError('官方未返回完整抽奖回执，已停止后续抽奖。' + _receipt_hint(value)
                                     + _shape_hint(data), 'RESULT_UNCERTAIN',
                                     uncertain=True)
        unit = str(sales.get('salesUnitId'))
        if unit not in ('-1', '-2', '-3') and not unit.isdigit():
            return _receipt_without_unit(value, data, str(record_id), record)
        return {'record_id': str(record_id), 'won': unit != '-1',
                'name': str(sales.get('showName') or sales.get('salesUnitName')
                            or ('未中奖' if unit == '-1' else '奖品信息待核对'))[:120],
                'date': str(record.get('createTime') or '')[:30], 'needs_address': unit == '-2'}
