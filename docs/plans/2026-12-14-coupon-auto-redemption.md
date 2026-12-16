# 卡券自动兑换 Implementation Plan

> **2026-12-15 更新：** 默认配置、话费兑换券筛选、短信冷却/风控停止策略、设备指纹配置和自动兑换前端进度窗已变更。本文件保留原始实施步骤；当前行为以 `2026-12-14-coupon-auto-redemption-design.md` 为准，详见文末“2026-12-15 变更记录”。

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 为每个账号增加可配置的卡券自动兑换：流量券按到期和大小排序、受每日总量与尺寸配额限制，话费券只兑换指定面额，成功后企业微信推送。

**Architecture:** 新增纯规则模块、独立后台调度器、企业微信通知器和自动兑换路由；复用现有 `CouponUseManager` 的 `query/prepare/sms_status/confirm`，状态通过现有加密 activity storage 持久化。UI 在卡券页增加按账号设置面板和手动执行按钮。

**Tech Stack:** Python 3.13、Flask、Waitress、unittest、React 19、Ant Design 6、Vitest。

---

## 实现前置

- 工作目录：`/Users/wanghlstar/Mytools/aiwork/cmcc_workspace`
- 设计文档：`docs/plans/2026-12-14-coupon-auto-redemption-design.md`
- 不要自动部署；每个任务先跑测试再提交。
- 不记录验证码、完整手机号、企业微信完整 webhook。
- 自动兑换永远不重试结果未知的提交。

---

### Task 1: 自动兑换纯规则与默认配置

**Files:**
- Create: `features/coupons/auto.py`
- Test: `tests/test_coupon_auto_rules.py`

**Step 1: 写失败测试**

```python
import unittest
from decimal import Decimal

from features.coupons.auto import (
    DEFAULT_SETTINGS,
    fee_coupons,
    flow_amount_mb,
    pick_flow_coupon,
)


def item(**overrides):
    base = {
        'id': 'a' * 24,
        'name': '100MB流量日包券',
        'category': 'flow',
        'use_kind': 'flow',
        'status': 'available',
        'amount': '100',
        'unit': 'MB',
        'expires_at': '2026-12-20T10:00:00+08:00',
    }
    base.update(overrides)
    return base


class CouponAutoRulesTests(unittest.TestCase):
    def test_flow_amount_supports_mb_gb_and_unknown(self):
        self.assertEqual(flow_amount_mb(item(amount='100', unit='MB')), 100)
        self.assertEqual(flow_amount_mb(item(amount='1.5', unit='GB')), 1536)
        self.assertIsNone(flow_amount_mb(item(amount='', unit='')))

    def test_flow_order_is_expiry_then_smallest(self):
        items = [
            item(id='b' * 24, amount='200', expires_at='2026-12-21T10:00:00+08:00'),
            item(id='a' * 24, amount='100', expires_at='2026-12-20T10:00:00+08:00'),
            item(id='c' * 24, amount='50', expires_at='2026-12-20T10:00:00+08:00'),
        ]
        state = {'flow_used_mb': 0, 'small_count': 0, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, DEFAULT_SETTINGS, state)['id'], 'c' * 24)

    def test_flow_respects_total_cap_and_size_quotas_without_going_over(self):
        items = [
            item(id='a' * 24, amount='200', expires_at='2026-12-20T10:00:00+08:00'),
            item(id='b' * 24, amount='100', expires_at='2026-12-21T10:00:00+08:00'),
        ]
        state = {'flow_used_mb': 900, 'small_count': 0, 'large_count': 0}
        self.assertIsNone(pick_flow_coupon(items, DEFAULT_SETTINGS, state))
        state = {'flow_used_mb': 800, 'small_count': 2, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, DEFAULT_SETTINGS, state)['id'], 'a' * 24)

    def test_fee_only_matches_exact_exchange_face_value(self):
        items = [
            item(id='a' * 24, category='fee', use_kind='exchange', amount='2', unit='元'),
            item(id='b' * 24, category='fee', use_kind='exchange', amount='3', unit='元'),
            item(id='c' * 24, category='fee', use_kind='recharge', amount='2', unit='元'),
        ]
        self.assertEqual([row['id'] for row in fee_coupons(items, Decimal('2'))], ['a' * 24])
```

**Step 2: 运行测试确认失败**

Run:

```bash
PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_rules -v
```

Expected: FAIL，`ModuleNotFoundError: features.coupons.auto`。

**Step 3: 最小实现**

`features/coupons/auto.py`：

```python
from decimal import Decimal, InvalidOperation
import re

DEFAULT_SETTINGS = {
    'enabled': False,
    'clock': '08:05',
    'flow_cap_mb': 1024,
    'small_max_mb': 100,
    'small_limit': 2,
    'large_limit': 1,
    'fee_amount': '',
    'sms_timeout_seconds': 480,
}

FLOW_KINDS = frozenset(('flow', 'rights'))


def flow_amount_mb(item):
    raw = str(item.get('amount') or '').strip()
    unit = str(item.get('unit') or '').strip().upper()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        match = re.search(r'(\d+(?:\.\d+)?)\s*(GB|MB|G|M)', str(item.get('name') or ''), re.I)
        if not match:
            return None
        value, unit = Decimal(match.group(1)), match.group(2).upper()
    if not value.is_finite() or value <= 0:
        return None
    if unit in ('GB', 'G'):
        value *= 1024
    elif unit not in ('MB', 'M'):
        return None
    return int(value)


def _expiry(item):
    return str(item.get('expires_at') or '9999')


def pick_flow_coupon(items, settings, state, excluded=None):
    excluded = excluded or set()
    rows = []
    for item in items:
        if item.get('id') in excluded or item.get('status') != 'available':
            continue
        if item.get('use_kind') not in FLOW_KINDS:
            continue
        amount = flow_amount_mb(item)
        if amount is not None:
            rows.append((_expiry(item), amount, item))
    rows.sort(key=lambda row: (row[0], row[1]))
    for _, amount, item in rows:
        small = amount <= int(settings['small_max_mb'])
        if state['flow_used_mb'] + amount > int(settings['flow_cap_mb']):
            continue
        if small and state['small_count'] >= int(settings['small_limit']):
            continue
        if not small and state['large_count'] >= int(settings['large_limit']):
            continue
        return item
    return None


def fee_coupons(items, target):
    target = Decimal(str(target))
    rows = [
        item for item in items
        if item.get('status') == 'available'
        and item.get('category') == 'fee'
        and item.get('use_kind') == 'exchange'
        and _fee_amount(item) == target
    ]
    return sorted(rows, key=_expiry)


def _fee_amount(item):
    try:
        return Decimal(str(item.get('amount') or ''))
    except InvalidOperation:
        return None
```

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_rules -v`

Expected: PASS。

**Step 5: 提交**

```bash
git add features/coupons/auto.py tests/test_coupon_auto_rules.py
git commit -m "Add coupon auto redemption rules"
```

---

### Task 2: 自动兑换配置与每日状态存储

**Files:**
- Create: `features/coupons/auto_scheduler.py`
- Test: `tests/test_coupon_auto_scheduler.py`

**Step 1: 写失败测试**

测试必须覆盖：

- 没保存过的账号返回默认设置
- 保存设置后重启调度器仍能读到
- 当天流量使用与大小张数在跨日后重置
- `load_activity_data` 抛错时 `load_error` 保留且不覆盖原数据

```python
from datetime import datetime
import unittest

from features.coupons.auto import DEFAULT_SETTINGS
from features.coupons.auto_scheduler import CouponAutoError, CouponAutoScheduler
from recharge.cmcc import SHANGHAI
from tests.test_coupon_reminders import Storage


class Scheduler(Storage):
    def load_activity_data(self, scope):
        return super().load_activity_data(scope)

    def save_activity_data(self, scope, data):
        super().save_activity_data(scope, data)


class CouponAutoSchedulerStoreTests(unittest.TestCase):
    def test_defaults_save_reload_and_daily_reset(self):
        storage = Storage()
        now = [datetime(2026, 12, 14, 8, 0, tzinfo=SHANGHAI)]
        scheduler = CouponAutoScheduler(None, storage=storage, now=lambda: now[0])
        self.assertEqual(scheduler.settings('acc-1'), DEFAULT_SETTINGS)
        scheduler.save_settings('acc-1', {'enabled': True, 'flow_cap_mb': 512})
        reloaded = CouponAutoScheduler(None, storage=storage, now=lambda: now[0])
        self.assertEqual(reloaded.settings('acc-1')['flow_cap_mb'], 512)
        reloaded._state('acc-1').update(flow_used_mb=300, small_count=1, date='2026-12-14')
        reloaded._save()
        now[0] = datetime(2026, 12, 15, 8, 0, tzinfo=SHANGHAI)
        self.assertEqual(reloaded._state('acc-1')['flow_used_mb'], 0)
        self.assertEqual(reloaded._state('acc-1')['small_count'], 0)
```

**Step 2: 运行测试确认失败**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_scheduler -v`

Expected: FAIL，模块不存在。

**Step 3: 实现配置/状态部分**

`features/coupons/auto_scheduler.py` 先包含：

```python
from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread
import re

from features.coupons.auto import DEFAULT_SETTINGS
from recharge.cmcc import SHANGHAI

SCOPE = 'coupon-auto'
STATE_DEFAULTS = {
    'date': '', 'flow_used_mb': 0, 'small_count': 0, 'large_count': 0,
    'last_run_at': None, 'last_source': '', 'status': 'idle', 'message': '',
    'history': [], 'unknown': [], 'in_flight': '',
}

class CouponAutoError(Exception):
    pass

class CouponAutoScheduler:
    def __init__(self, coupon_uses, *, storage=None, notifier=None, now=None):
        self.coupon_uses, self.storage, self.notifier = coupon_uses, storage, notifier
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.current, self.queue, self.load_error = None, [], ''
        self.data = {'accounts': {}, 'wecom_url': ''}
        if storage is not None:
            try:
                loaded = storage.load_activity_data(SCOPE)
                if loaded is not None and not isinstance(loaded, dict):
                    raise ValueError('自动兑换数据格式无效')
                self.data.update(loaded or {})
            except Exception as error:
                self.load_error = str(error)
        self._recover_interrupted()

    def _recover_interrupted(self):
        for record in self.data['accounts'].values():
            state = record.setdefault('state', deepcopy(STATE_DEFAULTS))
            if state.get('in_flight'):
                state.setdefault('unknown', []).append(state['in_flight'])
                state['in_flight'] = ''
                state['status'] = 'interrupted'

    def _record(self, login_id):
        return self.data['accounts'].setdefault(login_id, {
            'settings': deepcopy(DEFAULT_SETTINGS), 'state': deepcopy(STATE_DEFAULTS),
        })

    def settings(self, login_id):
        return {**DEFAULT_SETTINGS, **self._record(login_id)['settings']}

    def save_settings(self, login_id, patch):
        if not isinstance(patch, dict):
            raise CouponAutoError('设置格式无效')
        settings = self.settings(login_id)
        allowed = set(DEFAULT_SETTINGS)
        settings.update({key: value for key, value in patch.items() if key in allowed})
        _validate_settings(settings)
        self._record(login_id)['settings'] = settings
        self._save()
        return settings

    def _state(self, login_id, *, reset=True):
        state = self._record(login_id).setdefault('state', deepcopy(STATE_DEFAULTS))
        today = self.now().strftime('%Y-%m-%d')
        if reset and state.get('date') != today:
            state.update(date=today, flow_used_mb=0, small_count=0, large_count=0)
        return state

    def _save(self):
        if self.load_error:
            raise CouponAutoError(self.load_error)
        if self.storage is not None:
            self.storage.save_activity_data(SCOPE, deepcopy(self.data))
```

`_validate_settings` 校验：

```python
def _validate_settings(settings):
    if not isinstance(settings['enabled'], bool):
        raise CouponAutoError('自动开关格式无效')
    if not isinstance(settings['clock'], str) or not re.fullmatch(
            r'(?:[01]\d|2[0-3]):[0-5]\d', settings['clock']):
        raise CouponAutoError('执行时间格式无效')
    for key, low, high in (
        ('flow_cap_mb', 1, 10240), ('small_max_mb', 1, 10240),
        ('small_limit', 0, 20), ('large_limit', 0, 20),
        ('sms_timeout_seconds', 30, 900),
    ):
        value = settings[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise CouponAutoError(f'{key} 超出范围')
    if settings['small_max_mb'] > settings['flow_cap_mb']:
        raise CouponAutoError('小流量阈值不能大于每日上限')
    if settings['fee_amount'] not in ('',) and not re.fullmatch(r'\d+(?:\.\d+)?', str(settings['fee_amount'])):
        raise CouponAutoError('话费券面额格式无效')
```

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_scheduler -v`

Expected: PASS。

**Step 5: 提交**

```bash
git add features/coupons/auto_scheduler.py tests/test_coupon_auto_scheduler.py
git commit -m "Add coupon auto settings and daily state"
```

---

### Task 3: 允许自动任务安全放弃内存操作

**Files:**
- Modify: `features/coupons/use.py`（在 `_prune` 附近增加公开方法）
- Test: `tests/test_coupon_use.py`

**Step 1: 写失败测试**

在 `tests/test_coupon_use.py` 增加一个测试类/方法：创建一个 live operation，调用 `manager.abandon(operation.id)`，断言：

- `operation.id not in manager.operations`
- `operation.context is None`
- `operation.verdict` 不存在也无异常（兼容测试 fixture）
- 再次调用不抛异常

测试 fixture 可复用 `tests.test_coupon_sms_webhook.live_operation`。

**Step 2: 运行测试确认失败**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_use -v`

Expected: FAIL，`CouponUseManager` 没有 `abandon`。

**Step 3: 实现**

在 `CouponUseManager` 中增加：

```python
def abandon(self, operation_id):
    """Close one live operation without submitting it."""
    if not isinstance(operation_id, str) or not operation_id:
        return False
    with self.lock:
        operation = self.operations.pop(operation_id, None)
    if operation is None:
        return False
    with operation.lock:
        self._close(operation)
        operation.expires = 0
    return True
```

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_use tests.test_coupon_sms_webhook -v`

Expected: PASS。

**Step 5: 提交**

```bash
git add features/coupons/use.py tests/test_coupon_use.py
git commit -m "Allow auto redemption to abandon coupon operations"
```

---

### Task 4: 调度器执行一张券并等待短信

**Files:**
- Modify: `features/coupons/auto_scheduler.py`
- Test: `tests/test_coupon_auto_scheduler.py`

**Step 1: 写失败测试**

用 fake `CouponUseManager`：

```python
class FakeUses:
    def __init__(self):
        self.calls = []
        self.sms = []
    def busy_login(self, login_id):
        return False
    def query(self, login_id, *, state='available', page=1, sort='default'):
        return {'items': [
            {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
             'use_kind': 'flow', 'status': 'available', 'amount': '100', 'unit': 'MB',
             'expires_at': '2026-12-20T10:00:00+08:00'},
        ], 'has_more': False}
    def prepare(self, login_id, coupon_id):
        self.calls.append(('prepare', coupon_id))
        return {'operation_id': 'op-1', 'requires_sms': True, 'coupon_name': '100MB流量日包券'}
    def sms_status(self, operation_id):
        self.sms.append(operation_id)
        return {'received': len(self.sms) >= 2, 'sms_code': '123456' if len(self.sms) >= 2 else ''}
    def confirm(self, operation_id, sms_code=''):
        self.calls.append(('confirm', operation_id, sms_code))
        return {'state': 'accepted', 'message': '兑换成功'}
```

断言：

- `prepare` 一次，`confirm` 收到 `123456`
- 状态 `flow_used_mb == 100`、`small_count == 1`
- history 有成功记录
- notifier 收到一次成功推送

**Step 2: 运行测试确认失败**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_scheduler -v`

Expected: FAIL，`run_account` 不存在。

**Step 3: 实现执行方法**

在 `CouponAutoScheduler` 增加：

- `run_account(login_id, source='manual')`
- `_query_all(login_id)`
- `_process_coupon(login_id, item)`
- `_wait_for_sms(operation_id)`
- `_record_success(...)`
- `_record_skip(...)`
- `_stop(...)`

伪代码要求：

```python
def run_account(self, login_id, source='manual'):
    with self.lock:
        if self.current is not None:
            return {'state': 'busy'}
        self.current = login_id
    try:
        settings = self.settings(login_id)
        if source == 'schedule' and not settings['enabled']:
            return {'state': 'disabled'}
        if self.coupon_uses.busy_login(login_id):
            return {'state': 'busy', 'message': '账号正在其他用券流程中'}
        state = self._state(login_id)
        state['last_run_at'] = self.now().isoformat()
        state['last_source'] = source
        state['status'] = 'running'
        self._save()
        items = self._query_all(login_id)
        stopped = False
        attempted = set()
        while not stopped:
            item = pick_flow_coupon(items, settings, state, attempted | set(state['unknown']))
            if item is None:
                break
            attempted.add(item['id'])
            outcome = self._process_coupon(login_id, item)
            if outcome == 'success':
                amount = flow_amount_mb(item)
                state['flow_used_mb'] += amount
                if amount <= settings['small_max_mb']:
                    state['small_count'] += 1
                else:
                    state['large_count'] += 1
                self._record_success(login_id, item, amount)
            elif outcome == 'skip':
                self._record_skip(login_id, item, '需人工处理')
            else:
                stopped = True
        if not stopped and settings['fee_amount']:
            for item in fee_coupons(items, settings['fee_amount']):
                if item['id'] in state['unknown']:
                    continue
                outcome = self._process_coupon(login_id, item)
                if outcome == 'success':
                    self._record_success(login_id, item, None)
                elif outcome == 'skip':
                    self._record_skip(login_id, item, '需人工处理')
                else:
                    stopped = True
                    break
        state['status'] = 'failed' if stopped else 'idle'
        return {'state': state['status']}
    finally:
        with self.lock:
            self.current = None
        self._save()
```

`_process_coupon` 必须：

- 调用 `prepare`；没有 `operation_id` 时只接受 `state == 'accepted'` 作为 skip
- `requires_sms` 时轮询 `sms_status`，默认每 1 秒，最多 `sms_timeout_seconds`；超时调用 `abandon` 并返回 stop
- 收到短信后传 `sms_code`
- `confirm` 返回 `accepted` -> success
- `risk_required`/`verification_required` -> `abandon` 后 skip
- `unknown`/`unconfirmed` -> 加入 `state['unknown']` 后 stop
- 出现 `CouponUseError`：可跳过错误 -> skip；登录/限流/网络/未知结果 -> stop
- `finally` 清空 `state['in_flight']` 并保存

`_wait_for_sms` 用可注入的 `time.sleep`；测试不要真实等待。

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_scheduler -v`

Expected: PASS，且测试耗时 < 2 秒。

**Step 5: 提交**

```bash
git add features/coupons/auto_scheduler.py tests/test_coupon_auto_scheduler.py
git commit -m "Execute automatic coupon redemption"
```

---

### Task 5: 失败、风控、额度和并发边界

**Files:**
- Modify: `features/coupons/auto_scheduler.py`
- Test: `tests/test_coupon_auto_scheduler.py`

**Step 1: 写失败测试**

新增用例：

- 已有 `busy_login=True` -> 不调用 `query`，返回 busy
- `prepare` 抛 `VERIFICATION_REQUIRED` -> 该券跳过，继续下一张
- `confirm` 返回 `risk_required` -> `abandon` 被调用
- 短信超时 -> `abandon` 被调用，后续券不再处理
- `confirm` 抛 `RESULT_UNKNOWN` -> 券进入 `unknown`，状态停止，后续不再自动提交
- 已进入 `unknown` 的券在下一次执行中仍被跳过，流量和话费都适用
- 当天 `flow_used_mb=960`，下一张 100MB -> 不发短信/不提交
- `small_count=2` 后只允许大流量；`large_count=1` 后只允许小流量
- 手动和 schedule 共享 state

**Step 2: 运行测试确认失败**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_scheduler -v`

Expected: FAIL。

**Step 3: 实现分类与边界**

增加常量：

```python
SKIP_ERROR_CODES = {
    'TYPE_UNSUPPORTED', 'CHANNEL_UNSUPPORTED', 'RULE_UNSUPPORTED',
    'VERIFICATION_REQUIRED', 'RULE_MISSING', 'SMS_NOT_REQUIRED',
    'ALREADY_SUBMITTED',
}
STOP_ERROR_CODES = {
    'APP_LOGIN_REQUIRED', 'APP_SESSION_EXPIRED', 'COUPON_LOGIN_REQUIRED',
    'ACCOUNT_BUSY', 'RATE_LIMITED', '-800', '531022', 'UPSTREAM_NETWORK',
    'UPSTREAM_HTTP', 'SMS_OPERATION_MISSING', 'RESULT_UNKNOWN',
}
```

任何未知结果：

- `state['unknown']` 追加 coupon id
- `state['status'] = 'failed'`
- 不入 history 的 success，不推送成功
- 不自动重试

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_scheduler -v`

Expected: PASS。

**Step 5: 提交**

```bash
git add features/coupons/auto_scheduler.py tests/test_coupon_auto_scheduler.py
git commit -m "Harden automatic coupon redemption boundaries"
```

---

### Task 6: 企业微信成功推送

**Files:**
- Create: `features/coupons/auto_notify.py`
- Test: `tests/test_coupon_auto_notify.py`

**Step 1: 写失败测试**

测试：

- 已配置 URL 时 POST `msgtype=markdown_v2`
- 返回 `errcode=0` 视为成功
- HTTP 非 200 / `errcode != 0` 返回错误字符串
- 消息不含验证码、完整手机号、webhook key
- URL 校验只接受 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...`

**Step 2: 运行测试确认失败**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_notify -v`

Expected: FAIL。

**Step 3: 实现**

```python
class WeComNotifier:
    def __init__(self, session_factory=None):
        self.session_factory = session_factory or (lambda: requests.Session())

    def send(self, url, content):
        if not valid_wecom_url(url):
            return {'ok': False, 'error': '企业微信机器人地址未配置或格式无效'}
        with self.session_factory() as session:
            response = session.post(url, json={
                'msgtype': 'markdown_v2',
                'markdown_v2': {'content': content},
            }, timeout=10)
        try:
            result = response.json()
            ok = response.status_code == 200 and result.get('errcode') == 0
        except Exception:
            ok = False
        return {'ok': ok, 'error': '' if ok else '企业微信推送失败'}

    def success_text(self, *, account, name, amount_text, used_mb, cap_mb, at):
        return (f'**卡券自动兑换成功**\\n'
                f'> 账号：{account}\\n'
                f'> 卡券：{name}\\n'
                f'> 额度：{amount_text}\\n'
                f'> 今日流量：{used_mb}/{cap_mb}MB\\n'
                f'> 时间：{at}')
```

`valid_wecom_url` 同时限制长度 ≤ 2048。

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_notify -v`

Expected: PASS。

**Step 5: 提交**

```bash
git add features/coupons/auto_notify.py tests/test_coupon_auto_notify.py
git commit -m "Add WeCom success notifications"
```

---

### Task 7: 自动兑换 API、注册和生命周期

**Files:**
- Create: `features/coupons/auto_routes.py`
- Modify: `features/coupons/routes.py`
- Modify: `workspace/lifecycle.py`
- Test: `tests/test_coupon_auto_routes.py`

**Step 1: 写失败测试**

测试：

- `GET /api/coupons/auto` 返回每个账号的设置/状态，以及 `wecom.configured`，但不返回完整 webhook
- `POST /api/coupons/auto/settings` 保存并回显
- `POST /api/coupons/auto/run` 只入队，不阻塞请求
- 未知 `login_id` 返回 404
- `POST /api/coupons/auto/wecom` 保存后只返回脱敏地址
- 创建 app 不启动后台线程

**Step 2: 运行测试确认失败**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_routes -v`

Expected: FAIL，路由 404。

**Step 3: 实现**

`features/coupons/auto_routes.py`：

```python
def register_coupon_auto(app, coordinator, coupon_uses, *, database):
    unified = coordinator.unified
    scheduler = CouponAutoScheduler(coupon_uses, storage=database, notifier=WeComNotifier())
    app.extensions['coupon_auto_scheduler'] = scheduler

    @app.get('/api/coupons/auto')
    def coupon_auto_snapshot():
        return jsonify(scheduler.snapshot([row['id'] for row in unified.public()]))

    @app.post('/api/coupons/auto/settings')
    def coupon_auto_settings():
        payload = request.get_json()
        login_id = payload.get('login_id', '')
        if unified.get_id(login_id) is None:
            raise CouponUseError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        scheduler.save_settings(login_id, payload)
        return jsonify(scheduler.snapshot([login_id]))

    @app.post('/api/coupons/auto/run')
    def coupon_auto_run():
        payload = request.get_json()
        login_id = payload.get('login_id', '')
        if unified.get_id(login_id) is None:
            raise CouponUseError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        scheduler.run_now(login_id)
        return jsonify(state='queued')

    @app.post('/api/coupons/auto/wecom')
    def coupon_auto_wecom():
        payload = request.get_json()
        if payload.get('url'):
            scheduler.save_wecom_url(payload['url'])
        if payload.get('test'):
            return jsonify(scheduler.test_wecom())
        return jsonify(scheduler.wecom_config())
```

在 `register_coupons` 中，创建 `coupon_uses` 后调用：

```python
from features.coupons.auto_routes import register_coupon_auto
register_coupon_auto(app, coordinator, coupon_uses, database=database)
```

`workspace/lifecycle.py`：

- `START_COMPONENT_KEYS` 增加 `'coupon_auto_scheduler'`
- `SHUTDOWN_COMPONENTS` 增加 `('coupon_auto_scheduler', 'shutdown')`

`CouponAutoScheduler` 补：

- `snapshot(login_ids)`
- `wecom_config()`（`configured`、`masked`）
- `save_wecom_url(url)`
- `test_wecom()`
- `run_now(login_id)`：去重入队
- `start()`：每秒 tick，执行一个账号
- `shutdown()`：停止线程

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_auto_routes -v`

Expected: PASS。

**Step 5: 提交**

```bash
git add features/coupons/auto_routes.py features/coupons/routes.py workspace/lifecycle.py tests/test_coupon_auto_routes.py
git commit -m "Expose coupon auto redemption settings and runs"
```

---

### Task 8: 短信正文脱敏手机号匹配

**Files:**
- Modify: `features/coupons/sms_webhook.py`
- Modify: `features/coupons/routes.py`
- Test: `tests/test_coupon_sms_webhook.py`

**Step 1: 写失败测试**

新增：

- `masked_phone_from_text('号码136****8927兑换') == '136****8927'`
- 多个号码返回空
- 普通 11 位号码不误匹配
- title 错误/不匹配时，正文带 `136****8927` 仍能匹配到该账号的 waiting operation

**Step 2: 运行测试确认失败**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_sms_webhook -v`

Expected: FAIL。

**Step 3: 实现**

在 `sms_webhook.py` 增加：

```python
_MASKED_PHONE_RE = re.compile(r'(?<!\\d)(1[3-9]\\d\\*{2,6}\\d{4})(?!\\d)')

def masked_phone_from_text(content):
    found = sorted(set(_MASKED_PHONE_RE.findall(str(content or ''))))
    return found[0] if len(found) == 1 else ''
```

在 `coupon_sms_hook` 中：

- 先按现有 remark/title 逻辑匹配
- 第一次 `receive_sms` 失败且在 `SMS_OPERATION_MISSING`/`SMS_OPERATION_AMBIGUOUS` 时，解析正文脱敏号码
- 若正文号码与已用号码不同，重新调用 `receive_sms`，参数 `phone=body_phone`、`login_id=None`
- 仍失败则抛原错误

**Step 4: 运行测试确认通过**

Run: `PYTHONPATH=.:tests .venv/bin/python -m unittest tests.test_coupon_sms_webhook -v`

Expected: PASS。

**Step 5: 提交**

```bash
git add features/coupons/sms_webhook.py features/coupons/routes.py tests/test_coupon_sms_webhook.py
git commit -m "Match forwarded SMS by masked phone in body"
```

---

### Task 9: 前端 API 与自动兑换面板

**Files:**
- Modify: `web/src/api/coupons.ts`
- Create: `web/src/pages/coupons/CouponAutoPanel.tsx`
- Test: `web/src/test/couponAuto.test.tsx`

**Step 1: 写失败测试**

测试：

- 打开面板显示“自动兑换”
- 选择账号后回显设置
- 修改流量上限并保存，发出 `POST /api/coupons/auto/settings`
- 点击“立即执行”，发出 `POST /api/coupons/auto/run`
- 保存企业微信地址时显示脱敏值，不显示完整 key
- 状态/最近结果显示

**Step 2: 运行测试确认失败**

Run:

```bash
cd web && npm test -- src/test/couponAuto.test.tsx
```

Expected: FAIL，模块不存在。

**Step 3: 实现 API 类型**

在 `web/src/api/coupons.ts` 增加：

```ts
export interface CouponAutoSettings {
  enabled: boolean;
  clock: string;
  flow_cap_mb: number;
  small_max_mb: number;
  small_limit: number;
  large_limit: number;
  fee_amount: string;
  sms_timeout_seconds: number;
}

export interface CouponAutoState {
  date: string;
  flow_used_mb: number;
  small_count: number;
  large_count: number;
  status: string;
  message: string;
  last_run_at?: string | null;
  history: Array<Record<string, unknown>>;
}

export interface CouponAutoResponse {
  accounts: Record<string, { settings: CouponAutoSettings; state: CouponAutoState }>;
  wecom: { configured: boolean; masked: string };
}
```

增加：

```ts
export function fetchCouponAuto(): Promise<CouponAutoResponse>
export function saveCouponAutoSettings(payload: Record<string, unknown>): Promise<CouponAutoResponse>
export function runCouponAuto(login_id: string): Promise<{ state: string }>
export function saveCouponAutoWecom(payload: { url?: string; test?: boolean }): Promise<unknown>
```

**Step 4: 实现面板**

`CouponAutoPanel.tsx` 使用 Ant Design `Modal`、`Select`、`Switch`、`InputNumber`、`Input`、`Button`、`Alert`。只做必要字段：

- 账号选择
- 开关/时间
- 流量上限/小流量阈值/小流量张数/大流量张数
- 话费面额
- 企业微信地址
- 立即执行
- 当天用量和最近状态

保存后重新拉取 `fetchCouponAuto`；运行后轮询 3 秒直到状态不是 `running`，组件卸载时清理 timer。

**Step 5: 运行测试确认通过**

Run:

```bash
cd web && npm test -- src/test/couponAuto.test.tsx
```

Expected: PASS。

**Step 6: 提交**

```bash
git add web/src/api/coupons.ts web/src/pages/coupons/CouponAutoPanel.tsx web/src/test/couponAuto.test.tsx
git commit -m "Add coupon auto redemption panel"
```

---

### Task 10: 卡券页接入自动兑换入口

**Files:**
- Modify: `web/src/pages/coupons/CouponsPage.tsx`
- Test: `web/src/test/couponsRendering.test.tsx` 或 `web/src/test/couponAuto.test.tsx`

**Step 1: 写失败测试**

在 `couponsRendering.test.tsx` 的 fetch mock 中补 `/api/coupons/auto`，断言：

- 卡券页顶部有“自动兑换”按钮
- 点击后出现面板
- 关闭后回到卡券页

**Step 2: 运行测试确认失败**

Run:

```bash
cd web && npm test -- src/test/couponsRendering.test.tsx
```

Expected: FAIL。

**Step 3: 实现**

- `CouponsPage.tsx` 增加 `const [autoOpen, setAutoOpen] = useState(false);`
- 顶部按钮组增加：

```tsx
<Button onClick={() => setAutoOpen(true)}>自动兑换</Button>
```

- 页面底部渲染：

```tsx
<CouponAutoPanel open={autoOpen} accounts={accounts} onClose={() => setAutoOpen(false)} />
```

- 保持现有“短信自动接收”按钮位置和样式。

**Step 4: 运行类型检查和测试**

Run:

```bash
cd web && npm run typecheck
cd web && npm test -- src/test/couponsRendering.test.tsx src/test/couponAuto.test.tsx
```

Expected: PASS。

**Step 5: 提交**

```bash
git add web/src/pages/coupons/CouponsPage.tsx web/src/test/couponsRendering.test.tsx
git commit -m "Wire coupon auto panel into coupons page"
```

---

### Task 11: 全量验证与手动联调

**Files:**
- Modify: `docs/plans/2026-12-14-coupon-auto-redemption-design.md`（仅记录验证结果，如需要）
- No production code expected.

**Step 1: 运行所有后端卡券测试**

```bash
PYTHONPATH=.:tests .venv/bin/python -m unittest \
  tests.test_coupon_auto_rules \
  tests.test_coupon_auto_scheduler \
  tests.test_coupon_auto_notify \
  tests.test_coupon_auto_routes \
  tests.test_coupon_sms_webhook \
  tests.test_coupon_use \
  tests.test_coupon_reminders -v
```

Expected: 全部 PASS。

**Step 2: 运行全量后端测试**

```bash
PYTHONPATH=.:tests .venv/bin/python -m unittest discover -s tests -v
```

Expected: 全部 PASS；若有既有失败，记录与本功能无关。

**Step 3: 前端测试、类型检查和构建**

```bash
cd web && npm test
cd web && npm run typecheck
cd web && npm run build
```

Expected: 全部 PASS。

**Step 4: 手动联调（不自动部署）**

1. 启动本地应用，进入卡券页
2. 打开“自动兑换”，为一个测试账号设置较小流量上限（例如 `200MB`）
3. 关闭自动开关，点“立即执行”，确认只入队且状态变为 running
4. 确认 SmsForwarder 能按 title 或正文脱敏手机号匹配验证码
5. 确认成功后企业微信收到一条消息，内容不含敏感信息
6. 确认当天额度、最近结果和状态正确
7. 模拟风控/短信超时，确认该券标为需人工且不重复提交
8. 重启应用，确认配置、额度和 unknown 券状态保留

**Step 5: 提交验证记录（如有）并总结**

```bash
git status --short
git log --oneline -8
```

不要自动部署到 NAS；部署按现有 rsync + `docker compose up -d --build` 流程单独确认。

## 2026-12-15 变更记录

- **默认配置**：`clock` `07:30`、`flow_cap_mb` `500`、`sms_timeout_seconds` `280`、`low_flow_clock_1/2` `09:10`/`13:10`、`low_flow_max_coupons` `1`；低余量开关默认仍关闭。
- **话费券**：改为 `category=fee` 且名称含“话费兑换券”；`fee_amount` 留空兑换全部，填数字按面额筛选；满减/加赠不处理。
- **短信**：自动流程两次发码至少间隔 `61` 秒；官方 `500021`（同一分钟不能发送多条短信）保留 `retMsg` 并停止本次；`FINGERPRINT_REQUIRED`/`RISK_TRANSPORT_REQUIRED` 跳过后停止本次。
- **进度与诊断**：状态增加 `progress`（最多 50 条）和 `last_failure`（券、阶段、错误码、时间）；跳过原因写成“需人工处理（阶段:错误码）”；状态消息附带阶段与券名。
- **设备风控**：增加用户授权的一次性设备指纹配置 `coupon-device-fingerprint.json`（按账号、权限 600、不入仓库），由 Python `CouponDevice` 读取；不使用浏览器/WebView 执行业务逻辑。指纹缺失/被拒时按需人工跳过并停止。多账号需按账号/设备分别同步验证。
- **前端**：自动兑换面板增加右下角进度小窗；状态中文（空闲/排队中/执行中/失败等）；最近结果倒序保留 5 条；话费兑换券面额留空提示。
- **验证**：后端券相关测试 238 通过、1 跳过；前端 `couponAuto` 测试、类型检查和构建通过；NAS 已部署并验证 500MB 流量券自动兑换成功。
