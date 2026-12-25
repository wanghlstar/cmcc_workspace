"""全民掼蛋挑战赛官方 DIY 协议客户端（复用签到域共享 APP 会话）。

只读接口（活动配置、剩余次数、券池、任务、中奖记录）与写接口（抽奖）都在
Python 里完成，不依赖任何页面引擎执行。

写操作口径：`/diyLottery/lotterySafely` 的调用形态来自官方引擎 bundle
（`clientServer.js` + `cordwood-engine.js`）：优惠券卡组件走 POST，body 为
`{componentId, prizeCode}`。本客户端只在调用方显式传入 `prize_code` 时才提交，
并且提交前先落盘意图，提交结果不确定时绝不重放。
"""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime
import base64
import hashlib
import html
import json
import re
import zlib

from features.checkin.client import CheckinClient, CheckinError
from recharge.cmcc import SHANGHAI
from workspace.feature_runtime import feature_running
from workspace.http_transport import requests

ORIGIN = 'https://wx.10086.cn'
BASE = ORIGIN + '/qwhdhub'
ACTIVITY = '1126090514'
ENTRY = BASE + '/diy-client/' + ACTIVITY + '?A_C_CODE=aEvxYYAV3C'

# 官方 playMethodInfos 里的两个抽奖组件（2026-12-12 实测）
WHEEL_COMPONENT = '7M6vIq0-TFMj5T-ZGjks'      # 大转盘
PERSONAL_COMPONENT = 'xIhzWA0-ZiqxEzNCcWOZ'   # 掼蛋个性化奖品
COMPONENTS = {
    WHEEL_COMPONENT: {'name': '大转盘', 'auto': False},
    PERSONAL_COMPONENT: {'name': '掼蛋个性化奖品', 'auto': False},
}

DEFAULT_CAMPAIGN = {
    'title': '中国移动APP全民掼蛋挑战赛',
    'start_at': '2026-09-18T00:00:00+08:00',
    'end_at': '2027-02-28T23:59:59+08:00',
    'rules': '',
    'components': {key: dict(value) for key, value in COMPONENTS.items()},
    'unsupported_tasks': {},
}


def clean_message(value):
    return re.sub(r'1[3-9]\d{9}', lambda m: m[0][:3] + '****' + m[0][-4:], str(value))[:500]


def _parse_rules(data):
    """从官方页面配置里取规则正文；失败返回空串，不影响其余字段。"""
    raw = data.get('activityPageConfigJson')
    if not isinstance(raw, str) or not raw.strip():
        return ''
    try:
        page = json.loads(zlib.decompress(base64.b64decode(raw)))
    except (ValueError, zlib.error, KeyError, TypeError):
        return ''
    elements = []

    def collect(value):
        if isinstance(value, dict):
            if value.get('elementId'):
                elements.append(value)
            for child in value.values():
                collect(child)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    try:
        collect(page['pages'])
    except (KeyError, TypeError):
        return ''
    for element in elements:
        if element.get('componentName') != 'activityRulesWindow':
            continue
        content = (element.get('pluginProps') or {}).get('content')
        if isinstance(content, str) and content.strip():
            text = html.unescape(re.sub(r'<[^>]+>', '\n', content))
            return re.sub(r'\n\s*\n+', '\n\n', text).strip()
    return ''


def configuration(data):
    """把 `/diyActivity/info/<id>` 的响应规整成活动包内部使用的活动描述。"""
    template = data.get('templateActivity')
    if not isinstance(template, dict) or template.get('code') != ACTIVITY:
        raise CheckinError('官方活动标识已变化，未提交任何操作。', 'ACTIVITY_CHANGED', 409)
    components = {}
    for item in data.get('playMethodInfos') or []:
        play = item.get('actPlayMethod') or {}
        component_id = play.get('componentId')
        if not isinstance(component_id, str) or component_id not in COMPONENTS:
            continue
        prizes = []
        for prize in (item.get('actLotteryLogicInfo') or {}).get('prizes') or []:
            if not isinstance(prize, dict):
                continue
            prizes.append({
                'stock_id': str(prize.get('stockId') or ''),
                'name': str(prize.get('name') or ''),
                'level': prize.get('level'),
                'pool': str(prize.get('pool') or ''),
                'use_url': str(prize.get('useUrl') or ''),
            })
        components[component_id] = {
            'name': str(play.get('name') or COMPONENTS[component_id]['name']),
            'activity_id': (item.get('activity') or {}).get('id'),
            'activity_code': (item.get('activity') or {}).get('code'),
            'prizes': prizes,
        }
    if not components:
        raise CheckinError('官方未返回已确认的抽奖组件。', 'CONFIG_CHANGED', 409)
    return {
        **deepcopy(DEFAULT_CAMPAIGN),
        'title': str(template.get('activityName') or DEFAULT_CAMPAIGN['title']),
        'start_at': _iso(template.get('startAt'), DEFAULT_CAMPAIGN['start_at']),
        'end_at': _iso(template.get('finishAt'), DEFAULT_CAMPAIGN['end_at']),
        'rules': _parse_rules(data),
        'components': components,
    }


def _iso(value, fallback):
    if not isinstance(value, str):
        return fallback
    match = re.fullmatch(r'(\d{4})-(\d{2})-(\d{2}) (\d{2}):(\d{2}):(\d{2})', value.strip())
    if match is None:
        return fallback
    return datetime(*map(int, match.groups()), tzinfo=SHANGHAI).isoformat()


class GuandanClient:
    """官方 `wx.10086.cn/qwhdhub` DIY 活动客户端。"""

    def __init__(self, provider, cache, *, auth=None, load_route=lambda: None,
                 save_route=lambda state: None, after_submit=lambda: None):
        self.auth = auth or CheckinClient(provider, credential_cache=cache)
        self.cache = cache
        self.load_route, self.save_route = load_route, save_route
        self.after_submit = after_submit
        self.session = self.snapshot = None
        self.campaign = deepcopy(DEFAULT_CAMPAIGN)

    def _token(self):
        return next((c.value for c in self.session.cookies.jar if c.name == 'QWHD_SESSION_TOKEN'), '')

    def _ensure_entry(self):
        session = self.session
        token = self._token()
        if not token:
            if self.cache is not None and getattr(session, '_credential_binding', None):
                self.cache.invalidate(session)
            raise CheckinError('活动会话缺少登录凭据，请重新查询或恢复共享账号登录。',
                               'ACTIVITY_LOGIN_REQUIRED', 401)
        tag = hashlib.sha256(token.encode()).hexdigest()
        previous = self.load_route() or {}
        if previous.get('auth_tag') == tag:
            return
        page = self.auth._follow(session, ENTRY, source='掼蛋活动入口')
        if not page.url.startswith(BASE + '/diy-client/' + ACTIVITY):
            raise CheckinError('官方活动入口暂不可用，请稍后重新查询。', 'ENTRY_UNAVAILABLE', 409)
        current = self._token()
        if not current:
            if self.cache is not None and getattr(session, '_credential_binding', None):
                self.cache.invalidate(session)
            raise CheckinError('活动会话缺少登录凭据，请重新查询或恢复共享账号登录。',
                               'ACTIVITY_LOGIN_REQUIRED', 401)
        if current != token and self.cache is not None and getattr(session, '_credential_binding', None):
            self.cache.sync(session)
        self.save_route({'auth_tag': hashlib.sha256(current.encode()).hexdigest()})

    @contextmanager
    def connect(self):
        # 与签到页共用同一套已确认的 APP 登录域和 Cookie，沿用其过期与单飞控制。
        with self.auth._session() as (session, snapshot):
            self.session, self.snapshot = session, snapshot
            session.headers['Referer'] = ENTRY
            try:
                self._ensure_entry()
                yield self
            finally:
                self.session = self.snapshot = None

    def _call(self, path, body=None, *, method='GET', writing=False, before_submit=None, recover=True):
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        if writing:
            self.auth._current(self.snapshot)
            before_submit()
        try:
            response = self.session.request(
                method, BASE + path,
                headers={'Content-Type': 'application/json', 'login-check': '1'},
                **({'json': body or {}} if method == 'POST' else {'params': body or {}}),
                timeout=(10, 25), allow_redirects=False)
            value = response.json()
        except (requests.RequestsError, ValueError) as error:
            raise CheckinError('官方结果暂未核实，请刷新查询。' if writing else '连接活动服务失败，请稍后刷新。',
                               'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK',
                               uncertain=writing) from error
        finally:
            if writing:
                self.after_submit()
        if response.status_code == 401 or isinstance(value, dict) and value.get('code') == 'GOTO_LOGIN':
            if not writing and recover and self.cache is not None and self.cache.recover(self.session):
                self.session.headers['Referer'] = ENTRY
                self._ensure_entry()
                return self._call(path, body, method=method, recover=False)
            error = CheckinError('活动身份需要恢复，请重新查询或恢复共享账号登录。',
                                 'ACTIVITY_LOGIN_REQUIRED', 401)
            error.definitive_rejection = writing
            raise error
        if response.status_code != 200 or not isinstance(value, dict):
            raise CheckinError('官方响应格式异常，未确认操作结果。', 'UPSTREAM_FORMAT', uncertain=writing)
        if value.get('code') != 'SUCCESS':
            code = str(value.get('status') or value.get('code') or 'UPSTREAM_REJECTED')
            message = clean_message(value.get('msg') or '官方暂未允许此操作')
            error = CheckinError(message, code, 409)
            error.definitive_rejection = writing
            error.operation = path
            raise error
        return value.get('data')

    # ---------------------------------------------------------------- 只读

    def config(self):
        self.campaign = configuration(self._call('/diyActivity/info/' + ACTIVITY))
        return self.campaign

    def remaining(self, component_id):
        value = self._call('/diyLottery/period/remain/' + component_id, method='POST')
        if not isinstance(value, dict):
            raise CheckinError('官方剩余次数响应格式异常。', 'UPSTREAM_FORMAT', 409)
        return {'remain': _int(value.get('remain')), 'win_remain': _int(value.get('winRemain')),
                'limited_period': value.get('limitedPeriod')}

    def coupons(self, component_id):
        """返回该组件当前可领取的券；`id` 才是抽奖要传的 prizeCode。"""
        rows = self._call('/diyLottery/queryCoupons', {'componentId': component_id}, method='POST')
        if not isinstance(rows, list):
            return []
        return [{'prize_code': str(row.get('id') or ''), 'name': str(row.get('name') or ''),
                 'pool': str(row.get('pool') or ''), 'use_status': str(row.get('useStatus') or ''),
                 'use_url': str(row.get('useUrl') or '')}
                for row in rows if isinstance(row, dict) and row.get('id')]

    def tasks(self, component_id):
        rows = self._call('/diyTask/list/' + component_id) or []
        if not isinstance(rows, list):
            return []
        return [{'task_id': str(row.get('taskId') or ''), 'name': str(row.get('name') or ''),
                 'description': str(row.get('description') or ''), 'type': str(row.get('type') or ''),
                 'stage': str(row.get('taskStage') or ''), 'max_per_day': _int(row.get('maxPerDay')),
                 'today_remain': _int(row.get('todayRemain')),
                 'earn_opportunity': _int(row.get('earnOpportunity'))}
                for row in rows if isinstance(row, dict) and row.get('taskId')]

    def records(self):
        value = self._call('/diyLottery/queryWinRecord', {'withStatus': 'true'}) or {}
        rows = value.get('data') if isinstance(value, dict) else None
        if not isinstance(rows, list):
            return []
        return [{'name': str(row.get('prizeName') or row.get('name') or ''),
                 'status': str(row.get('useStatus') or row.get('status') or ''),
                 'received_at': str(row.get('winTime') or row.get('createTime') or '')}
                for row in rows if isinstance(row, dict)]

    def observe(self, *, config=False):
        if config or not self.campaign['components']:
            self.config()
        components = {}
        for component_id in self.campaign['components']:
            components[component_id] = {
                'remaining': self.remaining(component_id),
                'coupons': self.coupons(component_id),
                'tasks': self.tasks(component_id),
            }
        return {'date': datetime.now(SHANGHAI).date().isoformat(),
                'components': components, 'records': self.records()}

    # ---------------------------------------------------------------- 写

    def draw(self, component_id, prize_code, *, before_submit):
        """提交一次抽奖。调用方必须已落盘意图，结果不确定时不得重放。"""
        if component_id not in COMPONENTS:
            raise CheckinError('未确认的抽奖组件。', 'INVALID_COMPONENT', 400)
        if not isinstance(prize_code, str) or not prize_code.strip():
            raise CheckinError('请先选择要抽取的奖品。', 'INVALID_PRIZE', 400)
        return self._call('/diyLottery/lotterySafely',
                          {'componentId': component_id, 'prizeCode': prize_code.strip()},
                          method='POST', writing=True, before_submit=before_submit)


def _int(value):
    return value if type(value) is int and value >= 0 else 0
