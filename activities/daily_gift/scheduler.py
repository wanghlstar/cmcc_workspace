"""日日领好礼每日任务：自动签到并领取可用抽奖机会。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import DailyGiftClient, DailyGiftError

SCOPE = 'daily-gift'
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:00'}


class DailyGiftScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=DailyGiftClient,
                 automation=None, now=None, wait=None):
        from workspace.account_automation import AccountAutomation
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory
        self.automation = automation or AccountAutomation()
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running = set()
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'records': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if (not isinstance(saved, dict)
                            or not isinstance(saved.get('settings'), dict)
                            or not isinstance(saved.get('records'), dict)):
                        raise LoginStorageError('日日领好礼数据格式无效，已保留原数据库。')
                    self.data = saved
            except LoginStorageError as error:
                self.load_error = str(error)

    def _commit(self, changed):
        if self.storage is not None:
            self.storage.save_activity_data(SCOPE, changed)
        self.data = changed

    @staticmethod
    def _clock(value):
        if not isinstance(value, str):
            return None
        try:
            hour, minute = value.split(':')
            return int(hour), int(minute)
        except (TypeError, ValueError):
            return None

    def update_settings(self, payload):
        payload = payload if isinstance(payload, dict) else {}
        enabled, start = payload.get('enabled'), payload.get('start_time')
        if type(enabled) is not bool or not isinstance(start, str) or not self._clock(start):
            raise DailyGiftError('请设置自动任务开关和正确的开始时间。', 'INVALID_SETTINGS', 400)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'start_time': start}
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}

    def _record(self, login_id, day):
        return (self.data['records'].get(login_id) or {}).get(day) or {}

    def run(self, login_id, *, manual=False):
        account = next((item for item in self.accounts() if item['id'] == login_id), None)
        if account is None:
            raise DailyGiftError('请选择账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if not manual and account.get('status') != 'active':
            raise DailyGiftError('该账号需要重新登录后才能执行。', 'APP_LOGIN_REQUIRED', 401)
        day = self.now().date().isoformat()
        if not manual and self._record(login_id, day):
            return self._record(login_id, day)
        with self.lock:
            self.running.add(login_id)
        try:
            result = self.client_factory(lambda: self.credentials(login_id),
                                         storage=self.storage, now=self.now).run()
        except DailyGiftError as error:
            result = {'state': 'login_required' if error.code == 'APP_LOGIN_REQUIRED' else 'failed',
                      'message': str(error), 'uncertain': error.uncertain, 'code': error.code}
        except Exception as error:
            result = {'state': 'failed', 'message': str(error)[:240], 'code': 'UNEXPECTED'}
        finally:
            with self.lock:
                self.running.discard(login_id)
        result['at'] = self.now().isoformat()
        with self.lock:
            changed = deepcopy(self.data)
            days = changed['records'].setdefault(login_id, {})
            days[day] = result
            for old in sorted(days)[:-30]:
                days.pop(old, None)
            self._commit(changed)
        return result

    def status(self):
        now, accounts = self.now(), self.accounts()
        day = now.date().isoformat()
        rows = []
        for account in accounts:
            login_id = account['id']
            record = self._record(login_id, day)
            rows.append({**{key: account.get(key, '') for key in ('id', 'name', 'phone_masked', 'status')},
                         'state': record.get('state', 'pending'),
                         'message': record.get('message', '今日待执行'),
                         'running': login_id in self.running,
                         'next_run_at': None if not self.data['settings'].get('enabled')
                         or not self.automation.enabled(SCOPE, login_id)
                         else self._next(now, login_id).isoformat()})
        return {'settings': deepcopy(self.data['settings']), 'accounts': rows,
                'server_time': now.isoformat(), 'warning': self.warning}

    def _next(self, now, login_id=None):
        hour, minute = self._clock(self.data['settings']['start_time']) or (9, 0)
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if login_id and self._record(login_id, now.date().isoformat()):
            return start + __import__('datetime').timedelta(days=1)
        return start

    def tick(self):
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        settings, now = self.data['settings'], self.now()
        start = self._next(now)
        if not settings.get('enabled') or now < start:
            return
        day = now.date().isoformat()
        for account in self.accounts():
            login_id = account['id']
            if (account.get('status') != 'active' or login_id in self.running
                    or not self.automation.enabled(SCOPE, login_id)
                    or self._record(login_id, day)):
                continue
            self.run(login_id)

    def busy_login(self, login_id):
        return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise DailyGiftError('该账号正在执行，请完成后再退出。', 'ACCOUNT_BUSY', 409)
            changed = deepcopy(self.data)
            changed['records'].pop(login_id, None)
            self._commit(changed)

    def login_restored(self, login_id=None):
        self.tick()

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='daily-gift-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (DailyGiftError, LoginStorageError) as error:
                self.warning = str(error)
            except Exception:
                self.warning = '日日领好礼后台调度异常，请查看日志。'
            self.wait(30)

    def shutdown(self, wait=False):
        self.quit.set()
        self.wait(0.1)
        if self.thread is not None:
            self.thread.join(timeout=2)
