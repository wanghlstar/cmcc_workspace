"""Encrypted settings and daily state storage for coupon auto-redemption."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
from threading import Event, RLock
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
    def __init__(self, coupon_uses, *, storage=None, notifier=None, now=None):
        self.coupon_uses, self.storage, self.notifier = coupon_uses, storage, notifier
        self.now = now or (lambda: datetime.now(SHANGHAI))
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
