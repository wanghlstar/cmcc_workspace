"""Encrypted settings and daily state storage for coupon auto-redemption."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from threading import Event, RLock
import logging
import re
import time

from features.coupons._common import CouponUseError
from features.coupons.auto import (
    DEFAULT_SETTINGS, fee_coupons, flow_amount_mb, pick_flow_coupon,
)
from recharge.cmcc import SHANGHAI

SCOPE = 'coupon-auto'
SKIP_ERROR_CODES = frozenset((
    'TYPE_UNSUPPORTED', 'CHANNEL_UNSUPPORTED', 'RULE_UNSUPPORTED',
    'VERIFICATION_REQUIRED', 'RULE_MISSING', 'SMS_NOT_REQUIRED',
    'ALREADY_SUBMITTED',
))
STOP_ERROR_CODES = frozenset((
    'APP_LOGIN_REQUIRED', 'APP_SESSION_EXPIRED', 'COUPON_LOGIN_REQUIRED',
    'ACCOUNT_BUSY', 'RATE_LIMITED', '-800', '531022', 'UPSTREAM_NETWORK',
    'UPSTREAM_HTTP', 'SMS_OPERATION_MISSING', 'RESULT_UNKNOWN',
))
STATE_DEFAULTS = {
    'date': '', 'flow_used_mb': 0, 'small_count': 0, 'large_count': 0,
    'last_run_at': None, 'last_source': '', 'status': 'idle', 'message': '',
    'history': [], 'unknown': [], 'in_flight': '',
}


class CouponAutoError(Exception):
    pass


def _validate_login_id(login_id):
    if not isinstance(login_id, str) or not login_id.strip():
        raise CouponAutoError('账号标识无效')


def _validate_settings(settings):
    if not isinstance(settings['enabled'], bool):
        raise CouponAutoError('自动开关格式无效')
    if not isinstance(settings['clock'], str) or not re.fullmatch(
            r'(?:[01][0-9]|2[0-3]):[0-5][0-9]', settings['clock']):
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
    fee = settings['fee_amount']
    if fee and (not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', fee) or Decimal(fee) <= 0):
        raise CouponAutoError('话费券面额格式无效')


class CouponAutoScheduler:
    def __init__(self, coupon_uses, *, storage=None, notifier=None, now=None, sleep=None):
        self.coupon_uses, self.storage, self.notifier = coupon_uses, storage, notifier
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.sleep = sleep if sleep is not None else time.sleep
        self.lock, self.quit = RLock(), Event()
        self.thread = None
        self.current, self.queue, self.load_error = None, [], ''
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
            today = self.now().strftime('%Y-%m-%d')
            if reset and state.get('date') != today:
                state.update(date=today, flow_used_mb=0, small_count=0, large_count=0)
            return state

    def _save(self, data=None):
        with self.lock:
            if self.load_error:
                raise CouponAutoError(self.load_error)
            if self.storage is not None:
                self.storage.save_activity_data(SCOPE, deepcopy(self.data if data is None else data))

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
                item = pick_flow_coupon(
                    items, settings, state, attempted | set(state['unknown']))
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

    def _query_all(self, login_id):
        items = []
        for page in range(1, 1001):
            result = self.coupon_uses.query(
                login_id, state='available', page=page, sort='default')
            items.extend(result.get('items', []))
            if not result.get('has_more'):
                break
        return items

    def _process_coupon(self, login_id, item):
        state = self._state(login_id, reset=False)
        state['in_flight'] = item['id']
        operation_id = None
        try:
            try:
                prepared = self.coupon_uses.prepare(login_id, item['id'])
            except CouponUseError as error:
                if error.code in SKIP_ERROR_CODES:
                    return 'skip'
                if error.code == 'RESULT_UNKNOWN':
                    state.setdefault('unknown', []).append(item['id'])
                message = (f'{error} ({error.code})'
                           if error.code in STOP_ERROR_CODES else str(error))
                self._stop(login_id, item, message)
                return 'stop'
            operation_id = prepared.get('operation_id')
            if not operation_id:
                if prepared.get('state') == 'accepted':
                    return 'skip'
                self._stop(login_id, item, prepared.get('message', ''))
                return 'stop'
            if prepared.get('state') in ('risk_required', 'verification_required'):
                self.coupon_uses.abandon(operation_id)
                return 'skip'
            try:
                result = prepared
                if prepared.get('requires_sms'):
                    code = self._wait_for_sms(
                        operation_id, self.settings(login_id)['sms_timeout_seconds'])
                    if code is None:
                        self.coupon_uses.abandon(operation_id)
                        self._stop(login_id, item, '等待短信超时')
                        return 'stop'
                    result = self.coupon_uses.confirm(operation_id, sms_code=code)
                else:
                    result = self.coupon_uses.confirm(operation_id)
            except CouponUseError as error:
                if error.code in SKIP_ERROR_CODES:
                    self.coupon_uses.abandon(operation_id)
                    return 'skip'
                if error.code == 'RESULT_UNKNOWN':
                    state.setdefault('unknown', []).append(item['id'])
                message = (f'{error} ({error.code})'
                           if error.code in STOP_ERROR_CODES else str(error))
                self._stop(login_id, item, message)
                return 'stop'
            state_value = result.get('state')
            if state_value == 'accepted':
                return 'success'
            if state_value in ('risk_required', 'verification_required'):
                self.coupon_uses.abandon(operation_id)
                return 'skip'
            if state_value in ('unknown', 'unconfirmed'):
                state.setdefault('unknown', []).append(item['id'])
                self._stop(login_id, item, result.get('message', ''))
                return 'stop'
            self._stop(login_id, item, result.get('message', ''))
            return 'stop'
        finally:
            state['in_flight'] = ''
            self._save()

    def _wait_for_sms(self, operation_id, timeout):
        deadline = time.monotonic() + timeout
        while True:
            result = self.coupon_uses.sms_status(operation_id)
            if result.get('received'):
                return result.get('sms_code', '')
            if time.monotonic() >= deadline:
                return None
            self.sleep(1)

    def _record_success(self, login_id, item, amount):
        settings = self.settings(login_id)
        state = self._state(login_id, reset=False)
        state.setdefault('history', []).append({
            'coupon_id': item['id'], 'name': item.get('name', ''),
            'amount': amount, 'status': 'success',
            'at': self.now().isoformat(),
        })
        self._save()
        with self.lock:
            wecom_url = self.data.get('wecom_url')
        if self.notifier and wecom_url:
            try:
                amount_text = f'{amount}MB' if amount is not None else str(item.get('amount', ''))
                text = self.notifier.success_text(
                    tail=login_id[-4:], name=item.get('name', ''),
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
        self._save()

    def _stop(self, login_id, item, message):
        state = self._state(login_id, reset=False)
        state['status'] = 'failed'
        state['message'] = message
        self._save()
