"""追剧领福利每日自动任务：打卡、看视频任务（+抽奖次数）、周日抽奖。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.account_automation import AccountAutomation
from workspace.feature_runtime import feature_running

from .client import CmliveClient, CmliveError

SCOPE = 'cmlive'
CAMPAIGN = {'title': '追剧领福利',
            'rules_text': '每日打卡；完成「看精彩视频」任务各 +1 次抽奖机会（每周最多 8 次，周日可做 2 次）。'
                          '抽奖次数仅周日开放、过期作废，所以周日会抽到次数用完为止。'}
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:40'}


class CmliveScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=CmliveClient,
                 now=None, wait=None, automation=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.automation = automation or AccountAutomation()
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
                        raise LoginStorageError('追剧领福利数据格式无效，已保留原数据库。')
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
            hour, minute = int(hour), int(minute)
        except (TypeError, ValueError):
            return None
        return (hour, minute) if 0 <= hour <= 23 and 0 <= minute <= 59 else None

    def update_settings(self, payload):
        settings = payload if isinstance(payload, dict) else {}
        enabled, start = settings.get('enabled'), settings.get('start_time')
        if type(enabled) is not bool or not isinstance(start, str) or not self._clock(start):
            raise CmliveError('请设置自动任务开关和正确的开始时间。', 'INVALID_SETTINGS', 400)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'start_time': start}
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}

    def _record(self, login_id, day):
        return (self.data['accounts'].get(login_id) or {}).get(day) or {}

    def run(self, login_id, *, manual=False):
        account = next((item for item in self.accounts() if item['id'] == login_id), None)
        if account is None:
            raise CmliveError('请选择共享账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if not manual and account.get('status') != 'active':
            raise CmliveError('该账号需要重新登录后才能跑追剧领福利。', 'APP_LOGIN_REQUIRED', 401)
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
            days = changed['accounts'].setdefault(login_id, {})
            days[day] = result
            for old in sorted(days)[:-30]:
                days.pop(old, None)
            self._commit(changed)
        return result

    def _execute(self, login_id):
        client = self.client_factory(lambda: self.credentials(login_id))
        lines = []
        try:
            if client.sign_state():
                lines.append('今日已打卡')
            else:
                lines.append(client.sign())
            video_lines, done = client.run_video()
            lines.extend(video_lines)
            remain = client.remain()
            if self.now().isoweekday() == 7 and isinstance(remain, int) and remain > 0:
                results, remain = client.lottery(remain)
                for prize in results:
                    lines.append('抽奖：' + ('中奖 ' + str((prize or {}).get('prizeName') or '?')
                                           if prize else '未中奖'))
            lines.append('抽奖次数 %s（周日开放）' % ('—' if remain is None else remain))
            return {'state': 'done', 'message': '；'.join(lines), 'video': done, 'remain': remain}
        except CmliveError as error:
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
                    or not self.automation.enabled('cmlive', account['id'])):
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
                         'remain': record.get('remain'), 'running': account['id'] in self.running})
        return {'settings': dict(self.data['settings']), 'accounts': rows,
                'server_time': now.isoformat(), 'warning': self.warning or self.load_error}

    def forget(self, login_id):
        with self.lock:
            changed = deepcopy(self.data)
            changed['accounts'].pop(login_id, None)
            self._commit(changed)

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='cmlive-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (CmliveError, LoginStorageError) as error:
                self.warning = str(error)
            self.wait(60)

    def shutdown(self, wait=True):
        self.quit.set()
        if self.thread is not None:
            self.thread.join(timeout=1 if wait else 0)
