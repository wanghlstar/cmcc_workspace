"""Encrypted settings and daily state storage for coupon auto-redemption."""
from copy import deepcopy
from datetime import datetime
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


class CouponAutoScheduler:
    def __init__(self, coupon_uses, *, storage=None, notifier=None, now=None):
        self.coupon_uses, self.storage, self.notifier = coupon_uses, storage, notifier
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock, self.quit = RLock(), Event()
        self.thread = None
        self.current, self.queue, self.load_error = None, [], ''
        self.load_failed = False
        self.data = {'accounts': {}, 'wecom_url': ''}
        if storage is not None:
            try:
                loaded = storage.load_activity_data(SCOPE)
                if loaded is not None and not isinstance(loaded, dict):
                    raise ValueError('自动兑换数据格式无效')
                self.data.update(loaded or {})
            except Exception as error:
                self.load_failed = True
                self.load_error = str(error) or '自动兑换数据读取失败'
        self._recover_interrupted()

    def _recover_interrupted(self):
        for record in self.data['accounts'].values():
            state = record.setdefault('state', deepcopy(STATE_DEFAULTS))
            if state.get('in_flight'):
                state.setdefault('unknown', []).append(state['in_flight'])
                state['in_flight'] = ''
                state['status'] = 'interrupted'

    def _record(self, login_id, data=None):
        return (self.data if data is None else data)['accounts'].setdefault(login_id, {
            'settings': deepcopy(DEFAULT_SETTINGS), 'state': deepcopy(STATE_DEFAULTS),
        })

    def settings(self, login_id):
        return {**DEFAULT_SETTINGS, **self._record(login_id)['settings']}

    def save_settings(self, login_id, patch):
        if not isinstance(patch, dict):
            raise CouponAutoError('设置格式无效')
        data = deepcopy(self.data)
        record = self._record(login_id, data)
        settings = {**DEFAULT_SETTINGS, **record['settings']}
        allowed = set(DEFAULT_SETTINGS)
        settings.update({key: value for key, value in patch.items() if key in allowed})
        _validate_settings(settings)
        record['settings'] = settings
        self._save(data)
        self.data = data
        return settings

    def _state(self, login_id, *, reset=True):
        state = self._record(login_id).setdefault('state', deepcopy(STATE_DEFAULTS))
        today = self.now().strftime('%Y-%m-%d')
        if reset and state.get('date') != today:
            state.update(date=today, flow_used_mb=0, small_count=0, large_count=0)
        return state

    def _save(self, data=None):
        if self.load_failed:
            raise CouponAutoError(self.load_error)
        if self.storage is not None:
            self.storage.save_activity_data(SCOPE, deepcopy(self.data if data is None else data))
