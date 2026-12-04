"""AI豆苗养成记每日自动任务：签到、浏览/分享任务、领取阳光值。

每天每号只排一次；上报过的任务记在当日记录里，重跑不会重复提交。
结果不确定时保留官方提示并停止当日重试，等用户到活动页核对。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.account_automation import AccountAutomation
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import SeedClient, SeedError

SCOPE = 'seed'
CAMPAIGN = {'title': 'AI豆苗养成记',
            'rules_text': '每日签到 +10 阳光值；浏览、直播、分享任务各 +10。'
                          '阳光值可兑换影音会员、外卖券等，订购与邀请好友需真实操作，不代做。'}
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:30'}


class SeedScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=SeedClient,
                 now=None, wait=None, automation=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.automation = automation or AccountAutomation()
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
                        raise LoginStorageError('AI豆苗养成记数据格式无效，已保留原数据库。')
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
        settings = payload if isinstance(payload, dict) else {}
        enabled, start = settings.get('enabled'), settings.get('start_time')
        if type(enabled) is not bool or not isinstance(start, str) or not self._clock(start):
            raise SeedError('请设置自动任务开关和正确的开始时间。', 'INVALID_SETTINGS', 400)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'start_time': start}
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}

    def _account_record(self, login_id):
        return self.data['accounts'].get(login_id) or {}

    def _record(self, login_id, day):
        return self._account_record(login_id).get('days', {}).get(day) or {}

    def _signed_before(self, login_id, count):
        previous = self._account_record(login_id).get('last_sign_count')
        return previous is not None and count is not None and int(count) > int(previous)

    def run(self, login_id, *, manual=False):
        account = next((item for item in self.accounts() if item['id'] == login_id), None)
        if account is None:
            raise SeedError('请选择共享账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if not manual and account.get('status') != 'active':
            raise SeedError('该账号需要重新登录后才能跑 AI豆苗。', 'APP_LOGIN_REQUIRED', 401)
        day = self.now().date().isoformat()
        if not manual and self._record(login_id, day).get('state') == 'done':
            return self._record(login_id, day)
        with self.lock:
            self.running.add(login_id)
        try:
            result = self._execute(login_id)
        finally:
            with self.lock:
                self.running.discard(login_id)
        with self.lock:
            changed = deepcopy(self.data)
            bucket = changed['accounts'].setdefault(login_id, {})
            days = bucket.setdefault('days', {})
            days[day] = result
            if isinstance(result.get('sign_count'), int):
                bucket['last_sign_count'] = result['sign_count']
            for old in sorted(days)[:-30]:
                days.pop(old, None)
            self._commit(changed)
        return result

    def _execute(self, login_id):
        client = self.client_factory(lambda: self.credentials(login_id))
        try:
            state = client.status()
            lines = []
            count = state.get('sign_count')
            if self._signed_before(login_id, count) or (count is not None and count > 0
                                                        and self._record(login_id, self.now().date().isoformat()).get('signed')):
                lines.append('今日已签到（累计 %s 天）' % count)
            else:
                try:
                    lines.append(client.sign())
                    count = (count or 0) + 1
                except SeedError as error:
                    if '已签' in str(error) or '重复' in str(error):
                        lines.append('今日已签到（官方记录）')
                        count = count or 0
                    else:
                        raise
            task_lines, accepted = client.finish_tasks()
            lines.extend(task_lines)
            claim_lines, got = client.claim()
            lines.extend(claim_lines)
            after = client.status()
            if got:
                lines.append('本次领取 +%d 阳光值' % got)
            return {'state': 'done', 'message': '；'.join(lines), 'signed': True,
                    'growth': after.get('growth'), 'sign_count': count, 'accepted': sorted(accepted)}
        except SeedError as error:
            return {'state': 'login_required' if error.code == 'APP_LOGIN_REQUIRED' else 'failed',
                    'message': str(error), 'uncertain': error.uncertain, 'code': error.code}

    def tick(self):
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        settings, now = self.data['settings'], self.now()
        clock = self._clock(settings.get('start_time'))
        if not settings.get('enabled') or clock is None or now < now.replace(hour=clock[0], minute=clock[1],
                                                                            second=0, microsecond=0):
            return
        for account in self.accounts():
            if (account.get('status') != 'active' or account['id'] in self.running
                    or not self.automation.enabled('seed', account['id'])):
                continue
            if self._record(account['id'], now.date().isoformat()):
                continue
            self.run(account['id'])

    def metadata(self):
        return {**CAMPAIGN, 'active': True, 'server_time': self.now().isoformat()}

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
                         'growth': record.get('growth'), 'running': account['id'] in self.running})
        return {'settings': dict(self.data['settings']), 'accounts': rows,
                'server_time': now.isoformat(), 'warning': self.warning or self.load_error}

    def forget(self, login_id):
        with self.lock:
            changed = deepcopy(self.data)
            changed['accounts'].pop(login_id, None)
            self._commit(changed)

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='seed-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (SeedError, LoginStorageError) as error:
                self.warning = str(error)
            self.wait(60)

    def shutdown(self, wait=True):
        self.quit.set()
        if self.thread is not None:
            self.thread.join(timeout=1 if wait else 0)
