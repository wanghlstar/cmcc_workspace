"""通用代币任务与抽奖的每日自动执行。

活动由本地配置驱动：入口页决定用哪张活动会话，componentId 决定任务/奖池。
每个活动、每个账号每天只跑一次；已完成的 taskId 记在当日记录里，重跑不会二次提交。
抽奖先只读预检余额，再按配置的开放窗口与「未中即停/抽满」策略消耗。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import DiyClient, DiyError, parse_entry

SCOPE = 'diy-activity'
CAMPAIGN = {'title': '通用活动任务',
            'rules_text': '按配置的活动页完成每日代币任务并抽奖：任务完成即领取代币；'
                          '抽奖只在余额够、且处于配置的开放窗口时消耗。'}
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:40'}
DEFAULT_ACTIVITIES = [
    {'name': '周六游戏中心',
     'entry': 'https://wx.10086.cn/qwhdhub/diy-client/1126086939?A_C_CODE=pXMkQhEmZ7&channelId=P00000119581',
     'task_component': '50HQAg0-9YaSW4St7MDT',
     'lottery': {'component': '50HQAg0-9YaSW4St7MDT', 'wallet_key': 'remainGameVal', 'cost': 10,
                 'count_key': 'remain', 'weekday': 6, 'start_hour': 12, 'label': '游戏币',
                 'stop_on_miss': True}},
    {'name': '玩游戏抽话费',
     'entry': 'https://wx.10086.cn/qwhdhub/diy-client/1126090514?A_C_CODE=aEvxYYAV3C&channelId=P00000119581',
     'task_component': '7M6vIq0-TFMj5T-ZGjks', 'lottery': None},
]


def normalize_activities(raw):
    if not isinstance(raw, list) or not raw:
        raise DiyError('请至少配置一个活动。', 'INVALID_SETTINGS', 400)
    activities = []
    for item in raw:
        if not isinstance(item, dict):
            raise DiyError('活动配置格式无效。', 'INVALID_SETTINGS', 400)
        name = str(item.get('name') or '').strip()
        entry = str(item.get('entry') or '').strip()
        component = str(item.get('task_component') or '').strip()
        if not name or not entry or not component:
            raise DiyError('每个活动都需要名称、入口地址和任务 componentId。', 'INVALID_SETTINGS', 400)
        parse_entry(entry)
        activity = {'name': name[:40], 'entry': entry, 'task_component': component}
        lottery = item.get('lottery')
        if lottery:
            if not isinstance(lottery, dict) or not str(lottery.get('component') or '').strip():
                raise DiyError('抽奖配置缺少 componentId。', 'INVALID_SETTINGS', 400)
            cost = lottery.get('cost', 1)
            if type(cost) is not int or cost <= 0:
                raise DiyError('抽奖单次消耗必须是正整数。', 'INVALID_SETTINGS', 400)
            activity['lottery'] = {'component': str(lottery['component']),
                                   'wallet_key': str(lottery.get('wallet_key') or 'remain'),
                                   'cost': cost, 'count_key': lottery.get('count_key'),
                                   'weekday': lottery.get('weekday'), 'start_hour': lottery.get('start_hour'),
                                   'label': str(lottery.get('label') or '次数'),
                                   'stop_on_miss': lottery.get('stop_on_miss', True) is not False}
        activities.append(activity)
    return activities


class DiyScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=DiyClient,
                 now=None, wait=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running = set()
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'activities': deepcopy(DEFAULT_ACTIVITIES),
                     'records': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if (not isinstance(saved, dict)
                            or any(not isinstance(saved.get(key), dict) for key in ('settings', 'records'))
                            or not isinstance(saved.get('activities'), list)):
                        raise LoginStorageError('通用活动任务数据格式无效，已保留原数据库。')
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
            raise DiyError('请设置自动任务开关和正确的开始时间。', 'INVALID_SETTINGS', 400)
        activities = normalize_activities(payload.get('activities'))
        entries = {item['name'] for item in activities}
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'start_time': start}
            changed['activities'] = activities
            changed['records'] = {name: value for name, value in changed['records'].items() if name in entries}
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings']),
                'activities': deepcopy(self.data['activities'])}

    def _record(self, activity, login_id, day):
        return ((self.data['records'].get(activity) or {}).get(login_id) or {}).get(day) or {}

    def run(self, activity_name, login_id, *, manual=False):
        activity = next((item for item in self.data['activities'] if item['name'] == activity_name), None)
        if activity is None:
            raise DiyError('活动配置不存在，请刷新后重试。', 'ACTIVITY_MISSING', 404)
        account = next((item for item in self.accounts() if item['id'] == login_id), None)
        if account is None:
            raise DiyError('请选择共享账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if not manual and account.get('status') != 'active':
            raise DiyError('该账号需要重新登录后才能执行。', 'APP_LOGIN_REQUIRED', 401)
        day = self.now().date().isoformat()
        if not manual and self._record(activity_name, login_id, day).get('state') == 'done':
            return self._record(activity_name, login_id, day)
        key = activity_name + ':' + login_id
        with self.lock:
            self.running.add(key)
        try:
            result = self._execute(activity, login_id)
        finally:
            with self.lock:
                self.running.discard(key)
        with self.lock:
            changed = deepcopy(self.data)
            per_activity = changed['records'].setdefault(activity_name, {})
            days = per_activity.setdefault(login_id, {})
            days[day] = result
            for old in sorted(days)[:-30]:
                days.pop(old, None)
            self._commit(changed)
        return result

    def _execute(self, activity, login_id):
        client = self.client_factory(lambda: self.credentials(login_id))
        try:
            lines, accepted = [], set()
            for task in client.tasks(activity['entry'], activity['task_component']):
                if task.get('taskStage') != 'UNDO':
                    continue
                task_id = task.get('taskId')
                if not task_id or str(task_id) in accepted:
                    continue
                remaining = client.finish(activity['entry'], activity['task_component'], task_id)
                accepted.add(str(task_id))
                lines.append(('✓ ' if remaining is None or remaining.get('taskStage') == 'DONE' else '· ')
                             + '任务 %s %s' % (task_id, '已完成' if remaining is None else '待复查'))
            head = '任务完成 %d 个' % len(accepted)
            lines.insert(0, head)
            lottery = activity.get('lottery')
            if lottery:
                wallet = client.remain(activity['entry'], lottery['component'])
                balance = wallet.get(lottery['wallet_key']) or 0
                limit = wallet.get(lottery['count_key']) if lottery.get('count_key') else None
                times = balance // lottery['cost']
                if limit is not None:
                    times = min(times, int(limit))
                now = self.now()
                window_open = (not lottery.get('weekday') or now.isoweekday() == lottery['weekday']) and \
                              (not lottery.get('start_hour') or now.hour >= lottery['start_hour'])
                if times <= 0:
                    lines.append('抽奖[%s] 余额 %s，暂无可抽次数' % (lottery['label'], balance))
                elif not window_open:
                    lines.append('抽奖[%s] 余额 %s，未到开放窗口' % (lottery['label'], balance))
                else:
                    results = []
                    for _ in range(times):
                        prize = client.lottery(activity['entry'], lottery['component'])
                        if prize:
                            results.append(str(prize.get('prizeName') or '奖品'))
                        else:
                            results.append('未中奖')
                            if lottery.get('stop_on_miss'):
                                break
                    lines.append('抽奖[%s] 已抽 %d 次：%s'
                                 % (lottery['label'], len(results), ' / '.join(results)))
            return {'state': 'done', 'message': '；'.join(lines), 'accepted': sorted(accepted)}
        except DiyError as error:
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
        day = now.date().isoformat()
        for activity in self.data['activities']:
            for account in self.accounts():
                if account.get('status') != 'active' or activity['name'] + ':' + account['id'] in self.running:
                    continue
                if self._record(activity['name'], account['id'], day):
                    continue
                self.run(activity['name'], account['id'])

    def metadata(self):
        return {**CAMPAIGN, 'active': True, 'server_time': self.now().isoformat()}

    def busy_login(self, login_id):
        with self.lock:
            return any(key.endswith(':' + login_id) for key in self.running)

    def status(self):
        now, day = self.now(), self.now().date().isoformat()
        rows = []
        for activity in self.data['activities']:
            for account in self.accounts():
                record = self._record(activity['name'], account['id'], day)
                rows.append({'activity': activity['name'],
                             **{key: account.get(key, '') for key in ('id', 'name', 'phone_masked', 'status')},
                             'state': record.get('state', 'pending'), 'message': record.get('message', ''),
                             'running': activity['name'] + ':' + account['id'] in self.running})
        return {'settings': dict(self.data['settings']), 'activities': deepcopy(self.data['activities']),
                'accounts': rows, 'server_time': now.isoformat(), 'warning': self.warning or self.load_error}

    def forget(self, login_id):
        with self.lock:
            changed = deepcopy(self.data)
            for value in changed['records'].values():
                value.pop(login_id, None)
            self._commit(changed)

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='diy-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (DiyError, LoginStorageError) as error:
                self.warning = str(error)
            self.wait(60)

    def shutdown(self, wait=True):
        self.quit.set()
        if self.thread is not None:
            self.thread.join(timeout=1 if wait else 0)
