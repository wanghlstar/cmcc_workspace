"""Encrypted settings and daily state storage for coupon auto-redemption."""
from copy import deepcopy
from datetime import datetime, timedelta
from decimal import Decimal
from threading import Event, RLock, Thread
from urllib.parse import parse_qsl, urlsplit
import logging
import random
import re
import time

from features.coupons._common import CouponError, CouponUseError
from features.coupons.auto import (
    DEFAULT_SETTINGS, fee_coupons, flow_amount_mb, flow_remaining,
    pick_flow_coupon,
)
from features.coupons.auto_notify import valid_wecom_url
from recharge.cmcc import SHANGHAI

SCOPE = 'coupon-auto'
SKIP_ERROR_CODES = frozenset((
    'TYPE_UNSUPPORTED', 'CHANNEL_UNSUPPORTED', 'RULE_UNSUPPORTED',
    'VERIFICATION_REQUIRED', 'RULE_MISSING', 'SMS_NOT_REQUIRED',
    'ALREADY_SUBMITTED', 'FINGERPRINT_REQUIRED', 'RISK_TRANSPORT_REQUIRED',
))
STOP_ERROR_CODES = frozenset((
    'APP_LOGIN_REQUIRED', 'APP_SESSION_EXPIRED', 'COUPON_LOGIN_REQUIRED',
    'ACCOUNT_BUSY', 'RATE_LIMITED', '-800', '531022', 'UPSTREAM_NETWORK',
    'UPSTREAM_HTTP', 'SMS_OPERATION_MISSING', 'RESULT_UNKNOWN',
))
STATE_DEFAULTS = {
    'date': '', 'flow_used_mb': 0, 'small_count': 0, 'large_count': 0,
    'last_run_at': None, 'last_source': '', 'status': 'idle', 'message': '',
    'last_failure': None, 'progress': [], 'history': [], 'unknown': [], 'in_flight': '', 'schedule_date': '',
    'schedule_retry_at': '', 'low_flow_date': '', 'low_flow_done': [],
    'low_flow_pending_at': '', 'low_flow_pending_clock': '',
}
SCHEDULE_RETRY_SECONDS = 300
LOW_FLOW_JITTER_SECONDS = 300
SMS_COOLDOWN_SECONDS = 61
HALT_SKIP_CODES = frozenset(('FINGERPRINT_REQUIRED', 'RISK_TRANSPORT_REQUIRED'))


class CouponAutoError(Exception):
    pass


def _validate_login_id(login_id):
    if not isinstance(login_id, str) or not login_id.strip():
        raise CouponAutoError('账号标识无效')


def _valid_clock(value):
    return isinstance(value, str) and re.fullmatch(
        r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', value)


def _validate_settings(settings):
    for key in ('enabled', 'flow_enabled', 'fee_enabled', 'low_flow_enabled'):
        if not isinstance(settings[key], bool):
            raise CouponAutoError(f'{key} 开关格式无效')
    if not _valid_clock(settings['clock']):
        raise CouponAutoError('执行时间格式无效')
    for key in ('low_flow_clock_1', 'low_flow_clock_2'):
        if not _valid_clock(settings[key]):
            raise CouponAutoError('低余量检查时间格式无效')
    for key, low, high in (
        ('flow_cap_mb', 1, 10240), ('small_max_mb', 1, 10240),
        ('small_limit', 0, 20), ('large_limit', 0, 20),
        ('sms_timeout_seconds', 30, 900),
        ('low_flow_threshold_mb', 1, 10240),
        ('low_flow_max_coupons', 1, 2),
    ):
        value = settings[key]
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise CouponAutoError(f'{key} 超出范围')
    if settings['small_max_mb'] > settings['flow_cap_mb']:
        raise CouponAutoError('小流量阈值不能大于每日上限')
    fee = settings['fee_amount']
    if fee and (not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', fee) or Decimal(fee) <= 0):
        raise CouponAutoError('话费券面额格式无效')


class CouponAutoScheduler:
    def __init__(self, coupon_uses, *, storage=None, notifier=None, now=None, sleep=None,
                 usage_query=None, low_flow_jitter=None):
        self.coupon_uses, self.storage, self.notifier = coupon_uses, storage, notifier
        self.usage_query = usage_query
        self.low_flow_jitter = low_flow_jitter or (
            lambda: random.randint(0, LOW_FLOW_JITTER_SECONDS))
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.sleep = sleep if sleep is not None else time.sleep
        self.lock, self.quit = RLock(), Event()
        self.thread = None
        self.current, self.queue, self.load_error = None, [], ''
        self._confirmed = False
        self.last_sms_at = 0.0
        self.data = {'accounts': {}, 'wecom_url': ''}
        if storage is not None:
            try:
                with self.lock:
                    loaded = storage.load_activity_data(SCOPE)
                    if loaded is not None and not isinstance(loaded, dict):
                        raise ValueError('自动兑换数据格式无效')
                    loaded = loaded or {}
                    accounts = loaded.get('accounts', {})
                    if not isinstance(accounts, dict):
                        raise ValueError('自动兑换账号数据格式无效')
                    if not isinstance(loaded.get('wecom_url', ''), str):
                        raise ValueError('自动兑换微信推送地址格式无效')
                    for record in accounts.values():
                        if not isinstance(record, dict):
                            raise ValueError('自动兑换账号记录格式无效')
                        for key in ('settings', 'state'):
                            if key in record and not isinstance(record[key], dict):
                                raise ValueError('自动兑换账号记录格式无效')
                        _validate_settings({**DEFAULT_SETTINGS, **record.get('settings', {})})
                    self.data.update(loaded)
            except Exception as error:
                self.load_error = str(error) or '自动兑换数据读取失败'
        if self._recover_interrupted() and not self.load_error:
            self._save()

    def _recover_interrupted(self):
        with self.lock:
            recovered = False
            for record in self.data['accounts'].values():
                state = record.setdefault('state', deepcopy(STATE_DEFAULTS))
                if state.get('in_flight'):
                    state.setdefault('unknown', []).append(state['in_flight'])
                    state['in_flight'] = ''
                    state['status'] = 'interrupted'
                    recovered = True
            return recovered

    def _record(self, login_id, data=None):
        accounts = (self.data if data is None else data)['accounts']
        record = accounts.setdefault(login_id, {})
        record.setdefault('settings', deepcopy(DEFAULT_SETTINGS))
        record.setdefault('state', deepcopy(STATE_DEFAULTS))
        return record

    def settings(self, login_id):
        _validate_login_id(login_id)
        with self.lock:
            record = self.data['accounts'].get(login_id) or {}
            return {**DEFAULT_SETTINGS, **record.get('settings', {})}

    def save_settings(self, login_id, patch):
        _validate_login_id(login_id)
        if not isinstance(patch, dict):
            raise CouponAutoError('设置格式无效')
        with self.lock:
            data = deepcopy(self.data)
            record = self._record(login_id, data)
            settings = {**DEFAULT_SETTINGS, **record['settings']}
            allowed = set(DEFAULT_SETTINGS)
            settings.update({key: value for key, value in patch.items() if key in allowed})
            settings['fee_amount'] = str(settings['fee_amount']).strip()
            _validate_settings(settings)
            record['settings'] = settings
            self._save(data)
            self._record(login_id)['settings'] = settings
        return settings

    def _state(self, login_id, *, reset=True):
        _validate_login_id(login_id)
        with self.lock:
            state = self._record(login_id)['state']
            for key, value in STATE_DEFAULTS.items():
                state.setdefault(key, deepcopy(value))
            if not isinstance(state.get('low_flow_done'), list):
                state['low_flow_done'] = []
            today = self.now().strftime('%Y-%m-%d')
            if reset and state.get('date') != today:
                state.update(
                    date=today, flow_used_mb=0, small_count=0, large_count=0,
                    low_flow_date=today, low_flow_done=[],
                    low_flow_pending_at='', low_flow_pending_clock='',
                )
            return state

    def _progress(self, login_id, text, tone='info'):
        state = self._state(login_id, reset=False)
        events = state.setdefault('progress', [])
        events.append({'at': self.now().isoformat(), 'text': text, 'tone': tone})
        del events[:-50]
        self._save()

    def _save(self, data=None, *, force=False):
        with self.lock:
            if self.quit.is_set() and not force:
                return False
            if self.load_error:
                raise CouponAutoError(self.load_error)
            if self.storage is not None:
                self.storage.save_activity_data(SCOPE, deepcopy(self.data if data is None else data))
            return True

    @staticmethod
    def _masked_wecom_url(url):
        if not valid_wecom_url(url):
            return ''
        key = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True)).get('key', '')
        if len(key) <= 4:
            return '****'
        return 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=****' + key[-4:]

    def _wecom_config_locked(self):
        url = self.data.get('wecom_url', '')
        masked = self._masked_wecom_url(url)
        return {'configured': bool(masked), 'masked': masked}

    def wecom_config(self):
        with self.lock:
            return self._wecom_config_locked()

    def save_wecom_url(self, url):
        if not valid_wecom_url(url):
            raise CouponAutoError('企业微信机器人地址格式无效')
        with self.lock:
            data = deepcopy(self.data)
            data['wecom_url'] = url
            self._save(data)
            self.data['wecom_url'] = url
            return self._wecom_config_locked()

    def test_wecom(self):
        with self.lock:
            url = self.data.get('wecom_url', '')
        if self.notifier is None or not valid_wecom_url(url):
            return {'ok': False, 'error': '企业微信机器人地址未配置或格式无效'}
        text = '**卡券自动兑换测试**\n> 企业微信机器人推送配置成功。'
        try:
            return self.notifier.send(url, text)
        except Exception:
            logging.getLogger(__name__).warning('卡券自动兑换测试推送失败')
            return {'ok': False, 'error': '企业微信推送请求失败'}

    def snapshot(self, login_ids):
        accounts = {}
        with self.lock:
            for login_id in login_ids:
                _validate_login_id(login_id)
                record = self.data['accounts'].get(login_id) or {}
                settings = {**deepcopy(DEFAULT_SETTINGS), **deepcopy(record.get('settings', {}))}
                state = deepcopy(STATE_DEFAULTS)
                state.update(deepcopy(record.get('state', {})))
                accounts[login_id] = {'settings': settings, 'state': state}
            wecom = self._wecom_config_locked()
        return {'accounts': accounts, 'wecom': wecom}

    def run_now(self, login_id):
        _validate_login_id(login_id)
        with self.lock:
            data = deepcopy(self.data)
            record_state = self._record(login_id, data)['state']
            for key, value in STATE_DEFAULTS.items():
                record_state.setdefault(key, deepcopy(value))
            record_state['status'] = 'queued'
            record_state['message'] = '等待执行'
            queued_progress = [{
                'at': self.now().isoformat(),
                'text': '已提交执行，等待调度…',
                'tone': 'info',
            }]
            record_state['progress'] = queued_progress
            if not self._save(data):
                return {'state': 'stopped'}
            if login_id not in self.queue:
                self.queue.append(login_id)
            live_state = self._state(login_id, reset=False)
            live_state['status'] = 'queued'
            live_state['message'] = '等待执行'
            live_state['progress'] = queued_progress
        return {'state': 'queued'}

    def tick(self):
        if self.quit.is_set():
            return None
        with self.lock:
            if self.load_error:
                return None
            queued = self.queue.pop(0) if self.queue else None
        if queued is not None:
            return self.run_account(queued, source='manual')
        now = self.now()
        today = now.strftime('%Y-%m-%d')
        due = None
        with self.lock:
            if self.quit.is_set():
                return None
            for login_id, record in self.data['accounts'].items():
                settings = {**DEFAULT_SETTINGS, **record.get('settings', {})}
                if not settings.get('enabled'):
                    continue
                hour, minute = map(int, settings.get('clock', '08:05').split(':'))
                start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if now < start:
                    continue
                state = {**deepcopy(STATE_DEFAULTS), **record.get('state', {})}
                if state.get('schedule_date') == today:
                    continue
                retry_at = state.get('schedule_retry_at')
                if retry_at:
                    try:
                        if now < datetime.fromisoformat(retry_at):
                            continue
                    except (TypeError, ValueError):
                        pass
                due = login_id
                break
        if self.quit.is_set():
            return None
        if due is not None:
            return self.run_account(due, source='schedule')
        low_flow = self._low_flow_due(now)
        if low_flow is None:
            return None
        login_id, clock = low_flow
        return self.run_account(login_id, source='low_flow', low_flow_clock=clock)

    def _low_flow_due(self, now):
        today = now.strftime('%Y-%m-%d')
        with self.lock:
            if self.quit.is_set() or self.load_error:
                return None
            dirty = False
            for login_id, record in self.data['accounts'].items():
                settings = {**DEFAULT_SETTINGS, **record.get('settings', {})}
                state = record.get('state')
                if not (settings.get('enabled') and settings.get('flow_enabled')
                        and settings.get('low_flow_enabled')):
                    if isinstance(state, dict) and (
                            state.get('low_flow_pending_at')
                            or state.get('low_flow_pending_clock')):
                        state['low_flow_pending_at'] = ''
                        state['low_flow_pending_clock'] = ''
                        dirty = True
                    continue
                state = record.setdefault('state', deepcopy(STATE_DEFAULTS))
                for key, value in STATE_DEFAULTS.items():
                    state.setdefault(key, deepcopy(value))
                if not isinstance(state.get('low_flow_done'), list):
                    state['low_flow_done'] = []
                    dirty = True
                if state.get('date') != today:
                    state.update(
                        date=today, flow_used_mb=0, small_count=0, large_count=0,
                        low_flow_date=today, low_flow_done=[],
                        low_flow_pending_at='', low_flow_pending_clock='',
                    )
                    dirty = True
                elif state.get('low_flow_date') != today:
                    state.update(
                        low_flow_date=today, low_flow_done=[],
                        low_flow_pending_at='', low_flow_pending_clock='',
                    )
                    dirty = True
                clocks = (settings['low_flow_clock_1'], settings['low_flow_clock_2'])
                pending_at, pending_clock = (
                    state.get('low_flow_pending_at'), state.get('low_flow_pending_clock'))
                if pending_at:
                    if pending_clock not in clocks:
                        state['low_flow_pending_at'] = ''
                        state['low_flow_pending_clock'] = ''
                        dirty = True
                    else:
                        try:
                            pending = datetime.fromisoformat(pending_at)
                        except (TypeError, ValueError):
                            state['low_flow_pending_at'] = ''
                            state['low_flow_pending_clock'] = ''
                            dirty = True
                        else:
                            if now >= pending:
                                if dirty:
                                    self._save()
                                return login_id, pending_clock
                            continue
                done = set(state.get('low_flow_done') or [])
                for clock in clocks:
                    if clock in done:
                        continue
                    hour, minute = map(int, clock.split(':'))
                    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                    if now < start:
                        continue
                    try:
                        delay = int(self.low_flow_jitter())
                    except (TypeError, ValueError):
                        delay = 0
                    state['low_flow_pending_at'] = (
                        now + timedelta(seconds=max(0, min(LOW_FLOW_JITTER_SECONDS, delay)))
                    ).isoformat()
                    state['low_flow_pending_clock'] = clock
                    self._save()
                    return None
            if dirty:
                self._save()
        return None

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except CouponAutoError as error:
                logging.getLogger(__name__).warning('卡券自动兑换调度异常: %s', error)
            except Exception:
                logging.getLogger(__name__).exception('卡券自动兑换调度循环异常')
            if self.quit.wait(1):
                break

    def start(self):
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return
            self.quit.clear()
            self.thread = Thread(target=self._loop, daemon=True, name='coupon-auto')
            self.thread.start()

    def shutdown(self):
        with self.lock:
            self.quit.set()
            thread = self.thread
        if thread is not None:
            thread.join(timeout=2)

    def run_account(self, login_id, source='manual', *, low_flow_clock=''):
        if self.quit.is_set():
            return {'state': 'stopped'}
        with self.lock:
            if self.current is not None:
                return {'state': 'busy'}
            self.current = login_id
            self._confirmed = False
        try:
            settings = self.settings(login_id)
            if source == 'schedule' and not settings['enabled']:
                return {'state': 'disabled'}
            if source == 'low_flow':
                if not (settings['enabled'] and settings['flow_enabled']
                        and settings['low_flow_enabled']):
                    return {'state': 'disabled'}
                if low_flow_clock not in (
                        settings['low_flow_clock_1'], settings['low_flow_clock_2']):
                    return {'state': 'failed', 'message': '低余量检查时间无效'}
            if self.quit.is_set():
                return {'state': 'stopped'}
            message = '账号正在其他用券流程中'
            if self.coupon_uses.busy_login(login_id):
                with self.lock:
                    if self.quit.is_set():
                        return {'state': 'stopped'}
                    data = deepcopy(self.data)
                    record_state = self._record(login_id, data)['state']
                    for key, value in STATE_DEFAULTS.items():
                        record_state.setdefault(key, deepcopy(value))
                    if source == 'schedule':
                        record_state['schedule_retry_at'] = (
                            self.now() + timedelta(seconds=SCHEDULE_RETRY_SECONDS)).isoformat()
                        record_state['message'] = message
                    elif source == 'low_flow':
                        record_state['low_flow_pending_at'] = (
                            self.now() + timedelta(seconds=SCHEDULE_RETRY_SECONDS)).isoformat()
                        record_state['low_flow_pending_clock'] = low_flow_clock
                        record_state['message'] = message
                    else:
                        record_state['status'] = 'failed'
                        record_state['message'] = message
                    if not self._save(data):
                        return {'state': 'stopped'}
                    live_state = self._state(login_id, reset=False)
                    live_state['schedule_retry_at'] = record_state['schedule_retry_at']
                    live_state['low_flow_pending_at'] = record_state['low_flow_pending_at']
                    live_state['low_flow_pending_clock'] = record_state['low_flow_pending_clock']
                    live_state['message'] = message
                    if source not in ('schedule', 'low_flow'):
                        live_state['status'] = 'failed'
                return {'state': 'busy', 'message': message}
            if source == 'schedule':
                with self.lock:
                    if self.quit.is_set():
                        return {'state': 'stopped'}
                    state = self._state(login_id, reset=False)
                    today = self.now().strftime('%Y-%m-%d')
                    data = deepcopy(self.data)
                    record_state = self._record(login_id, data)['state']
                    for key, value in STATE_DEFAULTS.items():
                        record_state.setdefault(key, deepcopy(value))
                    record_state['schedule_date'] = today
                    record_state['schedule_retry_at'] = ''
                    if not self._save(data):
                        return {'state': 'stopped'}
                    state['schedule_date'] = today
                    state['schedule_retry_at'] = ''
            if self.quit.is_set():
                return {'state': 'stopped'}
            state = self._state(login_id)
            if source == 'low_flow':
                today = self.now().strftime('%Y-%m-%d')
                if state.get('low_flow_date') != today:
                    state.update(
                        low_flow_date=today, low_flow_done=[],
                        low_flow_pending_at='', low_flow_pending_clock='',
                    )
                if low_flow_clock not in state['low_flow_done']:
                    state['low_flow_done'].append(low_flow_clock)
                state['low_flow_pending_at'] = ''
                state['low_flow_pending_clock'] = ''
            state['last_run_at'] = self.now().isoformat()
            state['last_source'] = source
            state['status'] = 'running'
            state['message'] = ''
            state['last_failure'] = None
            state['progress'] = []
            source_label = {'manual': '手动', 'schedule': '定时', 'low_flow': '低余量'}.get(source, source)
            state['progress'].append({
                'at': self.now().isoformat(),
                'text': f'开始执行自动兑换（{source_label}）',
                'tone': 'info',
            })
            self._save()
            if self.quit.is_set():
                return {'state': 'stopped'}
            low_flow_active = bool(
                settings['flow_enabled'] and settings['low_flow_enabled']
                and source in ('low_flow', 'manual'))
            low_flow_budget = settings['low_flow_max_coupons'] if low_flow_active else None
            flow_blocked, flow_block_message, remaining = False, '', None
            if low_flow_active:
                read_error = ''
                try:
                    remaining_status, remaining = self._read_remaining(login_id)
                except Exception:
                    logging.getLogger(__name__).exception('卡券自动兑换余量查询失败')
                    remaining_status, remaining = 'unknown', None
                    read_error = '查询套餐余量失败'
                if remaining_status == 'unlimited':
                    message = '流量不限量，跳过低余量兑换'
                    if source == 'low_flow':
                        state['status'] = 'idle'
                        state['message'] = message
                        self._progress(login_id, message, 'info')
                        return {'state': 'idle'}
                    flow_blocked = True
                    flow_block_message = message
                elif remaining_status != 'ok' or remaining is None:
                    remaining = Decimal(0)
                    message = (f'{read_error}，按剩余 0 MB 处理，准备低余量兑换'
                               if read_error else
                               '未读取到国内通用流量余量，按剩余 0 MB 处理，准备低余量兑换')
                    state['message'] = message
                    self._progress(login_id, message, 'warning')
                elif remaining > settings['low_flow_threshold_mb']:
                    message = (f'国内通用流量剩余 {remaining:g} MB，'
                               f'高于阈值 {settings["low_flow_threshold_mb"]} MB')
                    if source == 'low_flow':
                        state['status'] = 'idle'
                        state['message'] = message
                        self._progress(login_id, message, 'info')
                        return {'state': 'idle'}
                    flow_blocked = True
                    flow_block_message = message
                else:
                    message = (f'国内通用流量剩余 {remaining:g} MB，'
                               f'准备低余量兑换')
                    state['message'] = message
            if flow_blocked and flow_block_message:
                state['message'] = flow_block_message
            reconciled_success = set()
            reconcile = getattr(self.coupon_uses, 'reconcile_unknown', None)
            if callable(reconcile):
                for coupon_id in list(state.get('unknown', [])):
                    if self.quit.is_set():
                        return {'state': 'stopped'}
                    try:
                        outcome = reconcile(login_id, coupon_id)
                    except CouponError as error:
                        message = (f'{error} ({error.code})'
                                   if error.code in STOP_ERROR_CODES else str(error))
                        self._query_failed(login_id, source, message)
                        return {'state': 'failed'}
                    except Exception:
                        logging.getLogger(__name__).exception('卡券自动兑换未知结果核实失败')
                        self._query_failed(login_id, source, '核实卡券结果失败，请稍后重试')
                        return {'state': 'failed'}
                    if self.quit.is_set():
                        return {'state': 'stopped'}
                    if not isinstance(outcome, dict) or outcome.get('state') != 'accepted':
                        continue
                    coupon = outcome.get('coupon')
                    if not isinstance(coupon, dict):
                        coupon = {'id': coupon_id, 'name': '结果未知卡券',
                                  'category': '', 'amount': '', 'unit': ''}
                    state['unknown'] = [value for value in state.get('unknown', [])
                                        if value != coupon_id]
                    reconciled_success.add(coupon_id)
                    if coupon.get('category') == 'flow' or coupon.get('use_kind') in ('flow', 'rights'):
                        amount = flow_amount_mb(coupon)
                        if amount is not None:
                            state['flow_used_mb'] += amount
                            if amount <= settings['small_max_mb']:
                                state['small_count'] += 1
                            else:
                                state['large_count'] += 1
                        self._record_success(login_id, coupon, amount)
                    else:
                        self._record_success(login_id, coupon, None)
            try:
                items = self._query_all(login_id)
            except CouponError as error:
                message = (f'{error} ({error.code})'
                           if error.code in STOP_ERROR_CODES else str(error))
                self._query_failed(login_id, source, message)
                return {'state': 'failed'}
            except Exception:
                logging.getLogger(__name__).exception('卡券自动兑换查询失败')
                self._query_failed(login_id, source, '查询卡券失败，请稍后重试')
                return {'state': 'failed'}
            if self.quit.is_set():
                return {'state': 'stopped'}
            stopped = False
            attempted = set(reconciled_success)
            flow_allowed = bool(settings['flow_enabled'])
            if source == 'schedule' and settings['low_flow_enabled']:
                flow_allowed = False
            if low_flow_active and flow_blocked:
                flow_allowed = False
            if source == 'low_flow':
                flow_allowed = True
            halted, halt_reason = False, ''
            flow_bought = 0
            while flow_allowed and not stopped:
                if self.quit.is_set():
                    return {'state': 'stopped'}
                if low_flow_budget is not None and flow_bought >= low_flow_budget:
                    break
                item = pick_flow_coupon(
                    items, settings, state, attempted | set(state['unknown']))
                if item is None:
                    break
                attempted.add(item['id'])
                outcome = self._process_coupon(login_id, item)
                detail = ''
                if isinstance(outcome, tuple):
                    outcome, detail = outcome
                if outcome == 'success':
                    amount = flow_amount_mb(item)
                    state['flow_used_mb'] += amount
                    if amount <= settings['small_max_mb']:
                        state['small_count'] += 1
                    else:
                        state['large_count'] += 1
                    self._record_success(login_id, item, amount)
                    flow_bought += 1
                    if low_flow_active and remaining is not None:
                        remaining += amount
                        if remaining > settings['low_flow_threshold_mb']:
                            break
                elif outcome in ('skip', 'skip-halt'):
                    reason = f'需人工处理（{detail}）' if detail else '需人工处理'
                    self._record_skip(login_id, item, reason)
                    if outcome == 'skip-halt':
                        halted, halt_reason = True, detail
                        break
                else:
                    stopped = True
            if (not stopped and not halted and source != 'low_flow'
                    and settings['fee_enabled']):
                for item in fee_coupons(items, settings['fee_amount']):
                    if self.quit.is_set():
                        return {'state': 'stopped'}
                    if item['id'] in state['unknown'] or item['id'] in reconciled_success:
                        continue
                    outcome = self._process_coupon(login_id, item)
                    detail = ''
                    if isinstance(outcome, tuple):
                        outcome, detail = outcome
                    if outcome == 'success':
                        self._record_success(login_id, item, None)
                    elif outcome in ('skip', 'skip-halt'):
                        reason = f'需人工处理（{detail}）' if detail else '需人工处理'
                        self._record_skip(login_id, item, reason)
                        if outcome == 'skip-halt':
                            halted, halt_reason = True, detail
                            break
                    else:
                        stopped = True
                        break
            if stopped:
                state['status'] = 'failed'
            elif halted:
                state['status'] = 'idle'
                state['message'] = f'已停止本次：{halt_reason}' if halt_reason else '已停止本次'
                self._progress(login_id, state['message'], 'warning')
            else:
                state['status'] = 'idle'
                if not state.get('message'):
                    state['message'] = '本次执行完成'
            return {'state': state['status']}
        finally:
            with self.lock:
                self.current = None
            confirmed = self._confirmed
            try:
                self._save(force=confirmed)
            finally:
                self._confirmed = False

    def _query_failed(self, login_id, source, message):
        with self.lock:
            state = self._state(login_id, reset=False)
            if source == 'schedule':
                state['schedule_date'] = ''
                state['schedule_retry_at'] = (
                    self.now() + timedelta(seconds=SCHEDULE_RETRY_SECONDS)).isoformat()
            self._stop(login_id, None, message, stage='query')

    def _read_remaining(self, login_id):
        if not callable(self.usage_query):
            raise CouponAutoError('余量查询服务未就绪')
        return flow_remaining(self.usage_query(login_id))

    def _query_all(self, login_id):
        items = []
        for page in range(1, 1001):
            if self.quit.is_set():
                break
            result = self.coupon_uses.query(
                login_id, state='available', page=page, sort='default')
            items.extend(result.get('items', []))
            if not result.get('has_more'):
                break
        return items

    def _process_coupon(self, login_id, item):
        if self.quit.is_set():
            return 'stop'
        state = self._state(login_id, reset=False)
        state['in_flight'] = item['id']
        if not self._save():
            state['in_flight'] = ''
            return 'stop'
        self._progress(login_id, f'核对卡券与用券条件：{item.get("name", "")}')
        operation_id = None
        confirmed = False
        stage = 'prepare'
        try:
            if self.quit.is_set():
                return 'stop'
            try:
                prepared = self.coupon_uses.prepare(login_id, item['id'])
            except CouponUseError as error:
                if error.code in SKIP_ERROR_CODES:
                    outcome = 'skip-halt' if error.code in HALT_SKIP_CODES else 'skip'
                    return outcome, f'prepare:{error.code}'
                if error.code == 'RESULT_UNKNOWN':
                    state.setdefault('unknown', []).append(item['id'])
                message = (f'{error} ({error.code})'
                           if error.code in STOP_ERROR_CODES else str(error))
                self._stop(login_id, item, message, stage='prepare', code=error.code)
                return 'stop'
            operation_id = prepared.get('operation_id')
            if not operation_id:
                if prepared.get('state') == 'accepted':
                    return 'skip', 'prepare:accepted'
                if prepared.get('state') in ('unknown', 'unconfirmed'):
                    state.setdefault('unknown', []).append(item['id'])
                    self._stop(login_id, item, prepared.get('message', '结果待核实'),
                               stage='prepare', code=prepared.get('state') or 'unknown')
                    return 'stop'
                self._stop(login_id, item, prepared.get('message', ''),
                           stage='prepare', code=prepared.get('state') or 'rejected')
                return 'stop'
            if prepared.get('state') in ('risk_required', 'verification_required'):
                self.coupon_uses.abandon(operation_id)
                return 'skip', f'prepare:{prepared.get("state")}'
            try:
                result = prepared
                requires_sms = prepared.get('requires_sms')
                code = ''
                if requires_sms:
                    self._progress(login_id, '正在发送短信验证码…')
                    self._wait_sms_cooldown()
                    stage = 'sms'
                    self.coupon_uses.sms(operation_id)
                    self.last_sms_at = time.monotonic()
                    self._progress(login_id, '验证码已发送，正在等待短信转发…')
                    code = self._wait_for_sms(
                        operation_id, self.settings(login_id)['sms_timeout_seconds'])
                    if code is None:
                        self.coupon_uses.abandon(operation_id)
                        if self.quit.is_set():
                            return 'stop'
                        self._stop(login_id, item, '等待短信超时',
                                   stage='sms-wait', code='SMS_TIMEOUT')
                        return 'stop'
                if self.quit.is_set():
                    self.coupon_uses.abandon(operation_id)
                    return 'stop'
                if requires_sms:
                    self._progress(login_id, '已收到短信验证码，开始自动提交…')
                stage = 'confirm'
                self._progress(login_id, '正在完成官方风控校验并提交兑换…')
                confirm = (getattr(self.coupon_uses, 'auto_confirm', None)
                           or self.coupon_uses.confirm)
                confirmed = True
                self._confirmed = True
                if requires_sms:
                    result = confirm(operation_id, sms_code=code)
                else:
                    result = confirm(operation_id)
            except CouponUseError as error:
                self.coupon_uses.abandon(operation_id)
                if error.code in SKIP_ERROR_CODES:
                    outcome = 'skip-halt' if error.code in HALT_SKIP_CODES else 'skip'
                    return outcome, f'{stage}:{error.code}'
                if error.code == 'RESULT_UNKNOWN':
                    state.setdefault('unknown', []).append(item['id'])
                message = (f'{error} ({error.code})'
                           if error.code in STOP_ERROR_CODES else str(error))
                self._stop(login_id, item, message, stage=stage, code=error.code)
                return 'stop'
            state_value = result.get('state')
            if state_value == 'accepted':
                return 'success'
            if state_value in ('risk_required', 'verification_required'):
                self.coupon_uses.abandon(operation_id)
                return 'skip', f'confirm:{state_value}'
            if state_value in ('unknown', 'unconfirmed'):
                self.coupon_uses.abandon(operation_id)
                state.setdefault('unknown', []).append(item['id'])
                self._stop(login_id, item, result.get('message', ''),
                           stage='confirm', code=state_value)
                return 'stop'
            self.coupon_uses.abandon(operation_id)
            self._stop(login_id, item, result.get('message', ''),
                       stage='confirm', code=state_value or 'rejected')
            return 'stop'
        finally:
            state['in_flight'] = ''
            self._save(force=confirmed)

    def _wait_sms_cooldown(self):
        last = self.last_sms_at
        if not last:
            return
        remaining = SMS_COOLDOWN_SECONDS - (time.monotonic() - last)
        if remaining > 0:
            self.sleep(remaining)

    def _wait_for_sms(self, operation_id, timeout):
        deadline = time.monotonic() + timeout
        while True:
            if self.quit.is_set():
                return None
            result = self.coupon_uses.sms_status(operation_id)
            if result.get('received'):
                return result.get('sms_code', '')
            if time.monotonic() >= deadline:
                return None
            self.sleep(1)
            if self.quit.is_set():
                return None

    def _notification_account(self, login_id):
        getter = getattr(self.coupon_uses, 'masked_phone', None)
        try:
            account = getter(login_id) if callable(getter) else ''
        except Exception:
            account = ''
        return account if isinstance(account, str) and account else '未知账号'

    def _record_success(self, login_id, item, amount):
        settings = self.settings(login_id)
        state = self._state(login_id, reset=False)
        state.setdefault('history', []).append({
            'coupon_id': item['id'], 'name': item.get('name', ''),
            'amount': amount, 'status': 'success',
            'at': self.now().isoformat(),
        })
        self._progress(login_id, f'兑换成功：{item.get("name", "")}', 'success')
        with self.lock:
            wecom_url = self.data.get('wecom_url')
        if self.notifier and wecom_url and not self.quit.is_set():
            try:
                amount_text = f'{amount}MB' if amount is not None else str(item.get('amount', ''))
                text = self.notifier.success_text(
                    account=self._notification_account(login_id), name=item.get('name', ''),
                    amount_text=amount_text, used_mb=state['flow_used_mb'],
                    cap_mb=settings['flow_cap_mb'],
                    at=self.now().strftime('%Y-%m-%d %H:%M:%S'),
                )
                result = self.notifier.send(wecom_url, text)
                if isinstance(result, dict) and result.get('ok') is False:
                    logging.getLogger(__name__).warning(
                        '卡券自动兑换推送失败: %s', result.get('error', ''))
            except Exception:
                logging.getLogger(__name__).exception('卡券自动兑换推送失败')

    def _record_skip(self, login_id, item, reason):
        state = self._state(login_id, reset=False)
        state.setdefault('history', []).append({
            'coupon_id': item['id'], 'name': item.get('name', ''),
            'status': 'skipped', 'reason': reason, 'at': self.now().isoformat(),
        })
        self._progress(login_id, f'已跳过：{item.get("name", "")}（{reason}）', 'warning')

    def _stop(self, login_id, item, message, *, stage='', code=''):
        state = self._state(login_id, reset=False)
        item = item if isinstance(item, dict) else {}
        name = item.get('name', '')
        state['last_failure'] = {
            'coupon_id': item.get('id', ''), 'name': name,
            'stage': stage, 'code': str(code or ''),
            'at': self.now().isoformat(),
        }
        if name:
            message = f'{message}（{" · ".join(value for value in (stage, name) if value)}）'
        state['status'] = 'failed'
        state['message'] = message
        self._progress(login_id, f'执行失败：{message}', 'error')
