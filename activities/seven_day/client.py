"""本期「七日打卡分百万（含天天来夺宝）」官方协议实现（纯 Python，不使用浏览器）。

本期依据（探针只读实测 + 页面 bundle）：
- 页面 pageId 2090341662452445184，入口 dailyLoginEvent/index?channelId=P00000005743；
  时间闸门来自官方 CDN 配置（2026/11/27 09:00:00 → 2026/12/31 23:59:59）。
- 打卡 activityId 按 activities/growth/query 的**顶层** level 二选一：
  V4-V5 → 2125475757811294208，其余（含空）→ 2125483965567111168。
- 打卡写接口 activities/prize/clockIn（Wheel 信封，页面写死 touchCode P00000001090），
  节点红包由服务端自动下发到「我的卡券」，无需短信、无需单独领取。
- 夺宝 activityId 2125485811118845952、分享 taskId 2125493622409601024、每日上限 2；
  抽奖写接口 activities/prize/templatePrize/new（Wheel 信封），分享 activities/task/task（明文）。
- 上一期常量保留在 LEGACY 里，仅作历史对照，本期实现不使用。
"""
from datetime import datetime
import json
from pathlib import Path
import re
import time

from activities.coc_client import API, ORIGIN, CocClient, CocError as SevenDayError
from activities.coc_environment import collect_mobile
from recharge.cmcc import SHANGHAI
from workspace.http_transport import requests
from .gdp_state import PREFIX, SevenDayPageState
from .wheel_runtime import SevenDayWheelRuntime

PAGE_ID = '2090341662452445184'
CHANNEL = 'P00000005743'
CLOCK_TOUCH_CODE = 'P00000001090'
ENTRY = ORIGIN + '/coc/web6/dailyLoginEvent/index?pageId=' + PAGE_ID + '&channelId=' + CHANNEL
CONFIG_URL = 'https://res.coc.10086.cn/res/cdn/coc1/fixedPath/' + PAGE_ID + '.js'
RULES_URL = 'grocer/copyWriting/page/query'
# 本期页面写死的 Wheel 信封版本头（上一期为 1486234121417629696）。
WHEEL_EN_VERSION = '1586234121417629696'

CLOCK_IDS = {'v4v5': '2125475757811294208', 'other': '2125483965567111168'}
CLOCK_NAMES = {'v4v5': '7日打卡三期签到活动-V4-V5', 'other': '7日打卡三期签到活动-V0-V3'}
V4V5_LEVELS = frozenset({'V4', 'V5'})
DRAW_ID = '2125485811118845952'
DRAW_NAME = '7日打卡三期天天抽奖'
SHARE_TASK_ID = '2125493622409601024'
DRAW_DAILY_LIMIT = 2
# 页面把 0 / 1000007038 / 1000006006 都当作非致命返回。
CLOCK_TOLERANT_CODES = frozenset({'0', '1000007038', '1000006006'})


def _wheel_envelope(payload):
    """Wheel 明文帧的业务字段直接平铺在 frame.data 下，由 coc_wheel.prepare 追加 deviceToken。

    依据官方 wasm 解密出的真实帧（2026-12-23 捕获）：frame.data 为
    {lotteryId, mobile, provinceCode, jsonExtParam, deviceToken}，没有 data.data 字符串。
    官方页面 roto(JSON.stringify(payload)) 的字符串入参只是 wasm 调用约定，帧里仍是平铺对象；
    早期实现把业务 JSON 再包一层 data.data，官方校验失败（10 领取失败 / 50 参数不合法）。
    """
    if isinstance(payload, str):
        return json.loads(payload)
    return dict(payload)

# 上一期常量（2026-10-31 → 2026-11-30），仅保留作历史对照，本期不调用。
LEGACY = {
    'channel': 'P00000129418',
    'sign_id': '2110926553960751104',
    'draw_id': '2110928691993350144',
    'reward_id': '2110923957812281344',
    'reward_sku': '2110933605165395968',
    'reward_code': '130000010667',
    'reward_right': '67425',
    'period': '2026-10-31T09:00:00+08:00 ~ 2026-11-30T23:59:59+08:00',
    'note': '上一期用 activities/prize/templatePrize 明文打卡 + 第7天短信领奖；本期页面已改为 clockIn（Wheel）且无需短信。',
}


def _node(day, amount, right_sku, product_code, prize_ids):
    return {'day': day, 'amount': amount, 'right_sku': right_sku,
            'product_code': product_code, 'prize_ids': tuple(prize_ids)}


# 节点奖励：每节点 3 个 prizeId（页面用整组匹配打卡返回的 prizeIdentifiers），库存必须带对应档位 activityId。
NODES = {
    'v4v5': (
        _node(3, .5, '67769', '130000011344',
              ('2125476451177877504', '2125516995803582464', '2125516924612341760')),
        _node(5, 2, '67829', '130000011345',
              ('2125483551290654720', '2125516665166598144', '2125516593422831616')),
        _node(7, 3, '67830', '130000011346',
              ('2125483706375065600', '2125516502010273792', '2125516385416519680')),
    ),
    'other': (
        _node(3, .5, '67769', '130000011344',
              ('2125483965684551680', '2125516162378567680', '2125516078837075968')),
        _node(5, 1, '67828', '130000011347',
              ('2125483965709717505', '2125514287309484032', '2125511935090651136')),
        _node(7, 2, '67829', '130000011345',
              ('2125483965709717504', '2125515933180628992', '2125515824294633472')),
    ),
}

DEFAULT_CAMPAIGN = {
    'title': '七日打卡分百万（含天天来夺宝）',
    'start_at': '2026-11-27T09:00:00+08:00',
    'end_at': '2026-12-31T23:59:59+08:00',
    'rules_text': '第3/5/7天阶梯红包：V4-V5 0.5/2/3 元，非 V4-V5 0.5/1/2 元；节点红包打卡时自动下发到「我的卡券」，'
                  '无需短信领取。断卡清零、不补卡；某节点资源提前耗尽则该节点资格作废，其他节点可继续打卡。',
    'notice': '活动时间跟随官方页面 CDN 配置；天天来夺宝与分享任务的写接口本期未接通，页面只展示官方进度。',
}
_RULES_FILE = Path(__file__).resolve().parent / 'static' / 'seven-day-rules.txt'
if _RULES_FILE.exists():
    DEFAULT_CAMPAIGN['rules_text'] = _RULES_FILE.read_text('utf-8')

# 订单里可能出现的标识字段（不同接口返回的键名不一致，整组收集后再匹配节点）。
_ORDER_ID_KEYS = ('prizeId', 'prizeIds', 'prizeIdentifiers', 'activityPrizeId', 'skuId',
                  'activitySkuId', 'rightSkuId', 'productCode', 'skuCode')


def tier_for_level(level):
    """页面判定：level ∈ {V4,V5} → V4-V5 档，其余（含空）→ 非 V4-V5 档。"""
    return 'v4v5' if str(level or '').strip().upper() in V4V5_LEVELS else 'other'


def campaign_config(*, session=None):
    """读取官方页面同一份 CDN 时间闸门，不登录。"""
    own = session is None
    client = session or requests.Session(impersonate='chrome')
    try:
        response = client.get(CONFIG_URL, params={'v': int(time.time() // 300)}, timeout=(5, 15))
        response.raise_for_status()
        match = re.search(r'var configData\s*=\s*(\{.*\})\s*\n', response.text)
        if not match:
            raise SevenDayError('官方活动时间配置格式异常', 'CONFIG_FORMAT')
        items = json.loads(match[1])['configItemList']
        fields = {key: value for item in items for key, value in item.items() if key.startswith('configContent_')}
        start, end = (datetime.strptime(fields['configContent_' + str(i)], '%Y/%m/%d %H:%M:%S').replace(tzinfo=SHANGHAI)
                      for i in (0, 1))
        return {**DEFAULT_CAMPAIGN, 'start_at': start.isoformat(), 'end_at': end.isoformat()}
    except (requests.RequestsError, ValueError, KeyError) as error:
        raise SevenDayError('暂时无法更新官方活动时间，沿用已确认的期限', 'CONFIG_FAILED') from error
    finally:
        if own:
            client.close()


def _flatten(value):
    if isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _flatten(item)
    elif value is not None and not isinstance(value, (dict, bool)):
        yield str(value)


def _order_groups(raw):
    """activityOrderListNew 的 activityOrderDTO 可能是 {activityId: [订单]} 或 [订单]，统一成按活动分组的列表。"""
    groups = raw.get('activityOrderDTO') if isinstance(raw, dict) else None
    result = {}
    if isinstance(groups, dict):
        for key, value in groups.items():
            items = value if isinstance(value, list) else [value]
            result[str(key)] = [item for item in items if isinstance(item, dict)]
    elif isinstance(groups, list):
        for item in groups:
            if isinstance(item, dict):
                result.setdefault(str(item.get('activityId') or ''), []).append(item)
    return result


def _order_summary(order):
    return {'id': str(order.get('activityOrderId') or order.get('orderId') or order.get('id') or ''),
            'name': str(order.get('skuName') or order.get('prizeName') or order.get('productName') or ''),
            'time': str(order.get('createTime') or order.get('orderTime') or ''),
            'status': str(order.get('orderStatus') or order.get('status') or '')}


def _order_identifiers(order):
    found = set()
    for key in _ORDER_ID_KEYS:
        found.update(_flatten(order.get(key)))
    return found


class SevenDayClient(CocClient):
    """本期活动的读写入口；鉴权链完全复用 CocClient，不另建登录或换票。"""

    def __init__(self, credentials_provider, *, session_factory=None, sdk_encrypt=None, credential_cache=None,
                 app_session_recover=None):
        super().__init__(credentials_provider, entry=ENTRY, session_factory=session_factory,
                         credential_cache=credential_cache, app_session_recover=app_session_recover,
                         sdk_encrypt=sdk_encrypt)
        self.level = ''
        self.tier = 'other'
        self.page_state = None
        # 写接口（clockIn / templatePrize/new）用官方 ageFeeRevision glue+wasm 在 V8 里生成信封：
        # 手写环境（coc_environment.collect_mobile）与官方采集结果差 8 类字段，写接口风控稳定判 code 10。
        # 缺 V8 或资产时保持纯 Python 信封（coc_wheel.encrypt），行为与之前一致。
        self.wheel_runtime = SevenDayWheelRuntime(page_url=ENTRY) if SevenDayWheelRuntime.available() else None

    def _ensure_page_cookies(self):
        """按官方 gdp SDK 语义重建页面埋点 Cookie（登录 Cookie 与 User-Token 不动）。

        官方页面在提交打卡前已由 gdp 写入 gdp_user_id / <pid>_gdp_session_id /
        <pid>_gdp_session_id_<sid> / <pid>_gdp_sequence_ids / <pid>_gdp_cs1 / <pid>_gdp_gio_id，
        官方采集代码读到的 document.cookie 必须与之一致；早先伪造的明文 Cookie 与官方键值规则不符。
        """
        collected = collect_mobile(self.client.headers['User-Agent'])
        self.page_state = SevenDayPageState(
            [{'name': cookie.name, 'value': cookie.value, 'expires': cookie.expires}
             for cookie in self.client.cookies.jar],
            path='/coc/web6/dailyLoginEvent/index',
            query='pageId=' + PAGE_ID + '&channelId=' + CHANNEL,
            title='7日打卡分百万',
            encrypted_data=str(self.user.get('encryptedData') or ''),
            screen=(collected.get('screen_width', 390), collected.get('screen_height', 844)))
        for cookie in [item for item in self.client.cookies.jar
                       if item.name == 'gdp_user_id' or item.name.startswith(PREFIX)]:
            self.client.cookies.jar.clear(cookie.domain, cookie.path, cookie.name)
        self._apply_wheel_result({'cookies': self.page_state.cookies()})

    def environment(self, profile='mobile'):
        environment = super().environment(profile)
        if self.page_state is not None:
            environment['local_storage'].update(self.page_state.local_storage)
        return environment

    def growth_level(self):
        """成长值等级只读查询；档位由它决定，登录链不额外多发请求。"""
        data = self.post('activities/growth/query', {'touchCode': CLOCK_TOUCH_CODE,
                                                     'provinceCode': self.user.get('provinceCode', '')})
        level = data.get('level') if isinstance(data, dict) else ''
        if not level and isinstance(data, dict) and isinstance(data.get('growthInfo'), dict):
            level = data['growthInfo'].get('level')
        self.level = str(level or '')
        self.tier = tier_for_level(self.level)
        return self.level

    @property
    def clock_activity_id(self):
        return CLOCK_IDS[self.tier]

    def stock(self, activity_id, right_sku):
        data = self.post('activities/prize/stock', {'activityId': activity_id, 'rightSkuId': right_sku})
        if not isinstance(data, dict) or data.get('stock') is None:
            raise SevenDayError('官方未返回节点库存', 'STOCK_FORMAT')
        return int(data['stock'])

    def inspect(self, now=None):
        now = now or datetime.now(SHANGHAI)
        level = self.growth_level()
        tier = self.tier
        activity_id = CLOCK_IDS[tier]
        marks = self.post('activities/prize/consecutiveClockInQuery', {'activityId': activity_id})
        if not isinstance(marks, dict) or not isinstance(marks.get('clockInDateList'), list):
            raise SevenDayError('官方未返回完整打卡进度', 'PROGRESS_FORMAT')
        dates = [str(day) for day in marks['clockInDateList']]
        chances = self.post('activities/prize/drawDayNum', {'activityId': DRAW_ID})
        chances = chances if isinstance(chances, dict) else {}
        orders = self.post('activities/prize/activityOrderListNew', {'activityIds': [DRAW_ID, activity_id]})
        groups = _order_groups(orders if isinstance(orders, dict) else {})
        clock_orders = groups.get(activity_id, [])
        draw_orders = groups.get(DRAW_ID, [])
        identifiers = set()
        for order in clock_orders:
            identifiers |= _order_identifiers(order)
        nodes = []
        for node in NODES[tier]:
            stock = self.stock(activity_id, node['right_sku'])
            claimed = bool(identifiers & set(node['prize_ids'])
                           or node['product_code'] in identifiers or node['right_sku'] in identifiers)
            nodes.append({**node, 'prize_ids': list(node['prize_ids']), 'stock': stock,
                          'sold_out': stock <= 0, 'claimed': claimed})
        today = now.strftime('%Y%m%d')
        completed_days = min(len(dates), 7)
        claimed_days = [node['day'] for node in nodes if node['claimed']]
        return {
            'date': now.date().isoformat(),
            'level': level, 'tier': tier, 'tier_label': 'V4-V5' if tier == 'v4v5' else 'V0-V3',
            'activity_id': activity_id, 'activity_name': CLOCK_NAMES[tier],
            'dates': dates, 'days': completed_days,
            'checked_today': today in dates,
            'task_completed': str(marks.get('taskCompleted') or ''),
            'completed': str(marks.get('taskCompleted')) == '0' or completed_days >= 7,
            'nodes': nodes, 'claimed_days': claimed_days,
            'claimed_amount': round(sum(node['amount'] for node in nodes if node['claimed']), 1),
            'claimed': bool(claimed_days),
            'orders': [_order_summary(order) for order in clock_orders],
            'draw_orders': [_order_summary(order) for order in draw_orders],
            'chances': max(0, int(chances.get('dayRemainNum') or 0)),
            'share_done': bool(chances.get('shareTaskDone')),
            'draw_limit': DRAW_DAILY_LIMIT,
            'sold_out': all(node['sold_out'] for node in nodes),
            'eligible': bool(str(level).strip()),
            'message': '已查询官方最新进度' if str(level).strip() else '官方未返回成长值信息，暂无法参与活动',
        }

    def _wheel_post(self, path, payload, *, tolerant=frozenset({'0'}), before_submit=None):
        """Wheel 信封写请求：提交前落 pending，结果不确定或被拒一律不重放。"""
        body, headers = self.wheel_request(_wheel_envelope(payload), 'mobile')
        # 官方页面用 axios 提交 JSON：必须带 Content-Type/Accept，缺了网关会按非 JSON 处理并返回泛化错误。
        headers = {**headers, 'coc-en-version': WHEEL_EN_VERSION,
                   'Content-Type': 'application/json', 'Accept': 'application/json, text/plain, */*'}
        self.current()
        if before_submit is not None:
            before_submit()
        wire = {'data': self.wheel_wire_body} if self.wheel_wire_body is not None else {'json': body}
        try:
            response = self.client.post(API + path, **wire, headers=headers,
                                        timeout=(8, 20), allow_redirects=False)
        except requests.RequestsError as error:
            raise SevenDayError('官方连接中断，将先核实结果后再决定后续操作', 'UPSTREAM_NETWORK', uncertain=True) from error
        if response.status_code not in (200, 401):
            raise SevenDayError('官方接口 HTTP ' + str(response.status_code), 'UPSTREAM_HTTP', uncertain=True)
        try:
            value = {'code': '40'} if response.status_code == 401 else response.json()
        except ValueError as error:
            raise SevenDayError('官方返回了非预期内容，将先查询结果', 'UPSTREAM_FORMAT', uncertain=True) from error
        if not isinstance(value, dict):
            raise SevenDayError('官方返回了非预期内容，将先查询结果', 'UPSTREAM_FORMAT', uncertain=True)
        code = str(value.get('code', 'UNKNOWN'))[:60]
        if code not in tolerant:
            if code in ('40', '1000004000') and self.credential_cache is not None \
                    and getattr(self.client, '_credential_binding', None):
                self.credential_cache.invalidate(self.client)
            error = SevenDayError(str(value.get('message') or '官方暂未完成此操作')[:300] + '（' + code + '）', code,
                                  401 if code == '40' else 502)
            error.trace_id = getattr(response, 'headers', {}).get('trace-id', '')
            raise error
        data = value.get('data')
        return {'code': code, 'data': data if isinstance(data, dict) else {},
                'message': str(value.get('message') or '')[:300]}

    def clock_in(self, before_submit=None):
        """每日打卡：activities/prize/clockIn（Wheel 信封）。mobile 只入请求体，不落日志。"""
        # 提交前按官方顶层 level 重新确认档位，档位变了就不能按旧 activityId 提交。
        self.growth_level()
        # 实测（2026-12-24）：loginCheck 不返回 mobile 字段，只返回 maskedMobile；
        # 官方页面把 loginCheck 的 maskedMobile 作为 mobile 提交，故优先 maskedMobile，
        # 缺失时才退回 mobile，避免写请求发出空字符串。
        payload = {'lotteryId': self.clock_activity_id,
                   'mobile': str(self.user.get('maskedMobile') or self.user.get('mobile') or ''),
                   'provinceCode': str(self.user.get('provinceCode') or ''),
                   'jsonExtParam': json.dumps({'touchCode': CLOCK_TOUCH_CODE}, separators=(',', ':'))}
        return self._wheel_post('activities/prize/clockIn', payload, tolerant=CLOCK_TOLERANT_CODES,
                                before_submit=before_submit)

    # 兼容既有调用名（上一期 signin 走明文 templatePrize，本期改为 clockIn + Wheel 信封）。
    signin = clock_in

    def draw(self, before_submit=None):
        """天天来夺宝抽奖：activities/prize/templatePrize/new（Wheel 信封），要求 code === "0"。"""
        payload = {'lotteryId': DRAW_ID,
                   'jsonExtParam': json.dumps({'touchCode': CHANNEL}, separators=(',', ':'))}
        return self._wheel_post('activities/prize/templatePrize/new', payload, before_submit=before_submit)

    def share_task(self, before_submit=None):
        """分享任务（+1 次抽奖机会）：activities/task/task（明文）。"""
        return self.post('activities/task/task', {'activityId': DRAW_ID, 'taskId': SHARE_TASK_ID,
                                                  'extParam': {'touchCode': CHANNEL}},
                         mutation=True, before_submit=before_submit)

    def rules(self):
        return self.post(RULES_URL, {'configType': '2', 'pageId': PAGE_ID,
                                     'productCode': '100000096245', 'provinceCode': '100'},
                         encryption='meteor')
