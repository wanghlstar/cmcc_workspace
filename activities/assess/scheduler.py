"""评价有礼每日自动任务：每周满分评价一次，余额够就兑换话费券。

不做重放：每个账号每天只排一次，提交前先落盘意图；结果不确定时保留官方原话
并停止当日重试，等用户到 App 核对。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import AssessClient, AssessError, pick_phone_credit

SCOPE = 'assess'
END_AT = datetime(2026, 12, 31, 23, 59, 59, tzinfo=SHANGHAI)
CAMPAIGN = {'title': '评价有礼',
            'rules_text': '每周可评价一次，满分 10 分得 10 评价币；评价币可兑换流量/话费券，每月限兑 4 次，活动结束后清零。'}
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:20'}


class AssessScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=AssessClient,
                 now=None, wait=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running = set()
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'accounts': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if (not isinstance(saved, dict)
                            or any(not isinstance(saved.get(key), dict) for key in self.data)):
                        raise LoginStorageError('评价有礼数据格式无效，已保留原数据库。')
                    self.data = saved
            except LoginStorageError as error:
                self.load_error = str(error)

    def _commit(self, changed):
        if self.storage is not None:
            self.storage.save_activity_data(SCOPE, changed)
        self.data = changed

    def update_settings(self, payload):
        settings = payload if isinstance(payload, dict) else {}
        enabled, start = settings.get('enabled'), settings.get('start_time')
        if type(enabled) is not bool or not isinstance(start, str) or not self._clock(start):
            raise AssessError('请设置自动评价开关和正确的开始时间。', 'INVALID_SETTINGS', 400)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'start_time': start}
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}

    @staticmethod
    def _clock(value):
        if not isinstance(value, str):
            return None
        try:
            hour, minute = value.split(':')
            return int(hour), int(minute)
        except (TypeError, ValueError):
            return None

    def _record(self, login_id, day):
        return (self.data['accounts'].get(login_id) or {}).get(day) or {}

    def run(self, login_id, *, manual=False):
        account = next((item for item in self.accounts() if item['id'] == login_id), None)
        if account is None:
            raise AssessError('请选择共享账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if not manual and account.get('status') != 'active':
            raise AssessError('该账号需要重新登录后才能评价。', 'APP_LOGIN_REQUIRED', 401)
        day = self.now().date().isoformat()
        if not manual and self._record(login_id, day):
            return self._record(login_id, day)
        with self.lock:
            self.running.add(login_id)
        try:
            result = self._evaluate(login_id)
        finally:
            with self.lock:
                self.running.discard(login_id)
        with self.lock:
            changed = deepcopy(self.data)
            changed['accounts'].setdefault(login_id, {})[day] = result
            self._commit(changed)
        return result

    def _evaluate(self, login_id):
        client = self.client_factory(lambda: self.credentials(login_id))
        try:
            state = client.status()
            lines = []
            if not state['chance']:
                lines.append('本周已评过（上次 %s 分）' % (state.get('score') or '?'))
            else:
                lines.append(client.evaluate())
                state = client.status()
                lines.append('评价币余额 %s' % (state.get('balance') or 0))
            prize = pick_phone_credit(state['prizes'], state['prize_status'], state.get('balance'))
            if prize is None:
                lines.append('暂无可兑话费券（余额 %s，剩余 %s 次）'
                             % (state.get('balance') or 0, state.get('remain') or 0))
                return {'state': 'done', 'message': '；'.join(lines), 'balance': state.get('balance')}
            lines.append(client.redeem(prize.get('id')))
            return {'state': 'done', 'message': '；'.join(lines), 'balance': state.get('balance'),
                    'prize': str(prize.get('name') or '')}
        except AssessError as error:
            return {'state': 'login_required' if error.code == 'APP_LOGIN_REQUIRED' else 'failed',
                    'message': str(error), 'uncertain': error.uncertain, 'code': error.code}

    def tick(self):
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        settings, now = self.data['settings'], self.now()
        if now > END_AT:
            return
        clock = self._clock(settings.get('start_time'))
        if not settings.get('enabled') or clock is None or now < now.replace(hour=clock[0], minute=clock[1],
                                                                            second=0, microsecond=0):
            return
        for account in self.accounts():
            if account.get('status') != 'active' or account['id'] in self.running:
                continue
            if self._record(account['id'], now.date().isoformat()):
                continue
            self.run(account['id'])

    def metadata(self):
        now = self.now()
        return {**CAMPAIGN, 'active': now <= END_AT, 'end_at': END_AT.isoformat(),
                'server_time': now.isoformat()}

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def status(self):
        now = self.now()
        rows = []
        for account in self.accounts():
            record = self._record(account['id'], now.date().isoformat())
            rows.append({**{key: account.get(key, '') for key in ('id', 'name', 'phone_masked', 'status')},
                         'state': record.get('state', 'pending'), 'message': record.get('message', ''),
                         'balance': record.get('balance'), 'prize': record.get('prize', ''),
                         'running': account['id'] in self.running})
        return {'settings': dict(self.data['settings']), 'accounts': rows,
                'server_time': now.isoformat(), 'warning': self.warning or self.load_error}

    def forget(self, login_id):
        with self.lock:
            changed = deepcopy(self.data)
            changed['accounts'].pop(login_id, None)
            self._commit(changed)

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='assess-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (AssessError, LoginStorageError) as error:
                self.warning = str(error)
            self.wait(60)

    def shutdown(self, wait=True):
        self.quit.set()
        if self.thread is not None:
            self.thread.join(timeout=1 if wait else 0)
