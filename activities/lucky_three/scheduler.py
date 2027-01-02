"""幸运三日签每日自动任务：核对第二天/第三天资格并抽奖。

上游实现依赖 workspace.account_automation.AccountAutomation，本地平台没有该模块。
这里沿用本地每日任务约定：所有有效共享账号自动参与，新增或恢复登录后自动纳入，
由 settings.enabled 总开关控制；执行器、提交意图与恢复登录的处理与 daily_gold 对齐。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import logging
import re
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import bind_regular_executor, feature_running, shutdown_regular_executor
from workspace.http_transport import RequestException

from .client import Coc3Error, LuckyThreeClient

SCOPE = 'lucky-three'
RETRY_DELAY = 900
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:45'}
RETENTION_DAYS = 30
HISTORY_LIMIT = 120
_CLOCK = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d')


def message(value):
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


def _clock(value):
    if not isinstance(value, str) or not _CLOCK.fullmatch(value):
        return None
    hour, minute = value.split(':')
    return int(hour), int(minute)


def _settings_value(payload):
    payload = payload if isinstance(payload, dict) else {}
    enabled, start = payload.get('enabled'), payload.get('start_time')
    if type(enabled) is not bool or _clock(start) is None:
        raise Coc3Error('请设置自动任务开关和正确的开始时间（HH:MM）。', 'INVALID_SETTINGS', 400)
    return {'enabled': enabled, 'start_time': start}


class LuckyThreeScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=LuckyThreeClient,
                 credential_cache=None, now=None, executor=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory
        self.cache = credential_cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock, self.quit, self.wake, self.thread = RLock(), Event(), Event(), None
        self.executor, self._owns_executor = bind_regular_executor(
            executor, max_workers=8, thread_name_prefix=SCOPE)
        self.running, self.restored, self.readiness = set(), set(), {}
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'records': {}, 'observations': {}, 'history': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if (not isinstance(saved, dict)
                            or not isinstance(saved.get('settings'), dict)
                            or not isinstance(saved.get('records'), dict)):
                        raise LoginStorageError('幸运三日签数据格式无效，已保留原数据库。')
                    self.data = {
                        'settings': _settings_value(saved['settings']),
                        'records': saved['records'],
                        'observations': saved.get('observations') if isinstance(saved.get('observations'), dict) else {},
                        'history': saved.get('history') if isinstance(saved.get('history'), dict) else {},
                    }
                updated = deepcopy(self.data)
                for days in updated['records'].values():
                    if not isinstance(days, dict):
                        continue
                    for record in days.values():
                        if isinstance(record, dict) and record.get('state') == 'running':
                            record.update(state='uncertain', uncertain=True, submitted=True, code='INTERRUPTED',
                                          message='上次执行中断，结果待核对；本次仅查询官方状态，不自动重复提交。')
                self._commit(updated)
            except (LoginStorageError, Coc3Error) as error:
                self.warning = self.load_error = str(error)

    def _commit(self, changed):
        if self.load_error:
            raise Coc3Error(self.load_error, 'STORAGE_ERROR', 503)
        if self.storage is not None:
            try:
                self.storage.save_activity_data(SCOPE, changed)
            except LoginStorageError as error:
                self.warning = self.load_error = str(error)
                raise
        self.data = changed

    def _record(self, login_id, day):
        days = self.data['records'].get(login_id)
        return (days.get(day) if isinstance(days, dict) else None) or {}

    def _day_settled(self, login_id, day, now):
        record = self._record(login_id, day)
        if not record:
            return False
        if record.get('state') in ('done', 'login_required', 'rate_limited', 'verification_required', 'ineligible'):
            return True
        if record.get('uncertain') or record.get('state') == 'uncertain':
            return True
        try:
            at = datetime.fromisoformat(str(record.get('at') or ''))
        except ValueError:
            return False
        if at.tzinfo is None:
            at = at.replace(tzinfo=SHANGHAI)
        return (now - at).total_seconds() < RETRY_DELAY

    def update_settings(self, payload):
        settings = _settings_value(payload)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = settings
            self._commit(changed)
            result = {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}
        self.wake.set()
        return result

    def _available(self):
        if self.quit.is_set() or not feature_running():
            raise Coc3Error('功能已停止，本次不再执行。', 'STOPPED', 409)
        if self.load_error:
            raise Coc3Error(self.load_error, 'STORAGE_ERROR', 503)

    def _account(self, login_id):
        account = next((item for item in self.accounts() if item.get('id') == login_id), None)
        if account is None:
            raise Coc3Error('请选择账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _client(self, login_id):
        provider = lambda: self.credentials(login_id)
        if self.client_factory is LuckyThreeClient:
            return LuckyThreeClient(provider, credential_cache=self.cache, now=self.now)
        return self.client_factory(provider)

    def _enqueue(self, login_id, kind):
        with self.lock:
            if self.quit.is_set() or self.load_error or login_id in self.running:
                return False
            self.running.add(login_id)
        try:
            self.executor.submit(self._perform, login_id, kind, self.now().date().isoformat())
        except Exception as error:
            with self.lock:
                self.running.discard(login_id)
            raise Coc3Error('无法安排后台任务：' + message(error), 'STOPPED', 409) from error
        return True

    def run(self, login_id, *, manual=False):
        if not isinstance(login_id, str):
            raise Coc3Error('请选择要执行的账号。', 'INVALID_OPERATION', 400)
        self._available()
        account = self._account(login_id)
        if account.get('status') != 'active':
            raise Coc3Error('请先恢复该共享账号登录。', 'APP_LOGIN_REQUIRED', 401)
        now = self.now()
        day = now.date().isoformat()
        if not manual and self._day_settled(login_id, day, now):
            return {'message': '今日任务已完成或无需再次执行。', 'queued': False,
                    'state': self._record(login_id, day).get('state', 'done')}
        accepted = self._enqueue(login_id, 'manual' if manual else 'automatic')
        self.wake.set()
        return {'message': '已安排执行，请稍候查看结果。' if accepted else '该账号正在执行，请稍候。',
                'queued': accepted}

    def refresh(self, login_id=None):
        self._available()
        if login_id is not None:
            if not isinstance(login_id, str):
                raise Coc3Error('请选择要查询的账号。', 'INVALID_OPERATION', 400)
            account = self._account(login_id)
            if account.get('status') != 'active':
                raise Coc3Error('请先恢复该共享账号登录。', 'APP_LOGIN_REQUIRED', 401)
            accepted = self._enqueue(login_id, 'refresh')
            self.wake.set()
            return {'message': '已安排查询官方状态。' if accepted else '该账号正在处理，请稍候。',
                    'queued': accepted}
        queued = sum(self._enqueue(account['id'], 'refresh')
                     for account in self.accounts() if account.get('status') == 'active')
        self.wake.set()
        return {'message': f'已安排查询 {queued} 个有效账号。', 'queued': bool(queued)}

    def _perform(self, login_id, kind, day):
        try:
            self._available()
            account = self._account(login_id)
            if account.get('status') != 'active':
                raise Coc3Error('请先恢复该共享账号登录。', 'APP_LOGIN_REQUIRED', 401)
            with self.lock:
                old = deepcopy(self._record(login_id, day))
            if kind == 'refresh' or old.get('state') in ('done', 'uncertain') or old.get('uncertain'):
                self._probe(login_id, kind, old)
                return
            if kind == 'automatic' and old.get('state') in ('rate_limited', 'verification_required', 'ineligible'):
                return
            # 先落盘提交意图：若进程在请求发出后中断，重启后只做只读核对，不自动重放。
            self._store_record(login_id, day, {
                'state': 'running', 'message': '已开始执行，结果待核对。', 'uncertain': False,
                'submitted': True, 'wins': [], 'code': '', 'at': self.now().isoformat(),
            })
            try:
                client = self._client(login_id)
                result = client.run()
            except Coc3Error as error:
                result = self._error_result(error)
            except RequestException as error:
                result = {'state': 'failed', 'message': '网络请求失败，结果待核对：' + message(error),
                          'uncertain': True, 'wins': [], 'code': 'NETWORK_ERROR'}
            except Exception as error:
                result = {'state': 'failed', 'message': message(error) or '执行异常',
                          'uncertain': False, 'wins': [], 'code': 'UNEXPECTED'}
            self._store_record(login_id, day, result)
        except Coc3Error as error:
            if error.code in ('STOPPED', 'STORAGE_ERROR'):
                return
            if kind != 'refresh':
                try:
                    self._store_record(login_id, day, self._error_result(error))
                except LoginStorageError:
                    pass
        except LoginStorageError as error:
            self.warning = self.load_error = str(error)
        finally:
            with self.lock:
                self.running.discard(login_id)
            self.wake.set()

    def _probe(self, login_id, kind, old):
        """只读核对官方状态，不发送任何提交型请求。"""
        at = self.now().isoformat()
        entry = {'at': at, 'kind': 'refresh' if kind == 'refresh' else 'verify',
                 'state': 'observed', 'message': '已只读核对官方状态，未提交业务操作。', 'wins': []}
        try:
            observation = self._client(login_id).status()
        except (Coc3Error, RequestException, LoginStorageError) as error:
            entry.update(state='uncertain' if getattr(error, 'uncertain', False) else 'failed',
                         message=message(str(error)))
            if isinstance(error, LoginStorageError):
                self.warning = self.load_error = str(error)
                return None
            with self.lock:
                changed = deepcopy(self.data)
                history = changed['history'].setdefault(login_id, [])
                history.append(entry)
                changed['history'][login_id] = history[-HISTORY_LIMIT:]
                try:
                    self._commit(changed)
                except Coc3Error:
                    pass
            return None
        with self.lock:
            changed = deepcopy(self.data)
            changed['observations'][login_id] = {'at': at, 'data': deepcopy(observation)}
            history = changed['history'].setdefault(login_id, [])
            history.append(entry)
            changed['history'][login_id] = history[-HISTORY_LIMIT:]
            try:
                self._commit(changed)
            except Coc3Error:
                pass
        return observation

    @staticmethod
    def _error_result(error):
        if error.uncertain:
            state = 'failed'
        elif error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH'):
            state = 'login_required'
        elif error.code == 'RATE_LIMIT' or error.status == 429:
            state = 'rate_limited'
        elif error.code == 'VERIFICATION_REQUIRED':
            state = 'verification_required'
        else:
            state = 'failed'
        return {'state': state, 'message': message(str(error)), 'uncertain': bool(error.uncertain),
                'wins': [], 'code': error.code}

    def _store_record(self, login_id, day, result):
        wins = result.get('wins')
        record = {
            'state': str(result.get('state') or 'failed'),
            'message': message(result.get('message') or ''),
            'uncertain': bool(result.get('uncertain')),
            'wins': [str(item)[:120] for item in wins] if isinstance(wins, list) else [],
            'code': str(result.get('code') or ''),
            'at': self.now().isoformat(),
        }
        if result.get('submitted'):
            record['submitted'] = True
        if record['state'] == 'failed' and not record['uncertain'] and '请求频繁' in record['message']:
            record['state'] = 'rate_limited'
        with self.lock:
            changed = deepcopy(self.data)
            days = changed['records'].setdefault(login_id, {})
            days[day] = record
            for old_day in sorted(days)[:-RETENTION_DAYS]:
                days.pop(old_day, None)
            history = changed['history'].setdefault(login_id, [])
            history.append({**{key: record[key] for key in ('at', 'state', 'message', 'uncertain', 'wins', 'code')},
                            'kind': 'run'})
            changed['history'][login_id] = history[-HISTORY_LIMIT:]
            self._commit(changed)
        return record

    def status(self):
        now, accounts = self.now(), self.accounts()
        day = now.date().isoformat()
        with self.lock:
            settings = deepcopy(self.data['settings'])
            rows = []
            for account in accounts:
                login_id = account['id']
                record = deepcopy(self._record(login_id, day))
                running = login_id in self.running
                next_run = None
                if (settings.get('enabled') and account.get('status') == 'active' and not running
                        and record.get('state') != 'login_required'):
                    next_run = self._next(now, login_id).isoformat()
                rows.append({**{key: account.get(key, '') for key in ('id', 'name', 'phone_masked', 'status')},
                             'state': 'running' if running else record.get('state', 'pending'),
                             'message': '正在执行，结果待核对。' if running else record.get('message', '今日待执行'),
                             'wins': list(record.get('wins') or []),
                             'uncertain': bool(record.get('uncertain')),
                             'running': running,
                             'next_run_at': next_run,
                             'observation': deepcopy(self.data['observations'].get(login_id) or {}),
                             'history': deepcopy((self.data['history'].get(login_id) or [])[-12:])})
            warning = self.warning
        return {'settings': settings, 'accounts': rows, 'server_time': now.isoformat(), 'warning': warning}

    def _next(self, now, login_id=None):
        hour, minute = _clock(self.data['settings']['start_time']) or (9, 45)
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if not login_id:
            return max(start, now)
        record = self._record(login_id, now.date().isoformat())
        state = record.get('state')
        if state in ('done', 'uncertain') or record.get('uncertain'):
            return start + timedelta(days=1)
        if state in ('rate_limited', 'verification_required', 'ineligible'):
            return start + timedelta(days=1)
        try:
            at = datetime.fromisoformat(str(record.get('at') or ''))
        except ValueError:
            at = None
        if at is not None:
            if at.tzinfo is None:
                at = at.replace(tzinfo=SHANGHAI)
            return max(start, at + timedelta(seconds=RETRY_DELAY), now)
        return max(start, now)

    def tick(self):
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        accounts, now = self.accounts(), self.now()
        day = now.date().isoformat()
        with self.lock:
            settings = dict(self.data['settings'])
        start = self._next(now)
        with self.lock:
            previous, self.readiness = self.readiness, {account['id']: account.get('status') for account in accounts}
        for account in accounts:
            login_id = account['id']
            if account.get('status') != 'active':
                continue
            with self.lock:
                restored = login_id in self.restored or previous.get(login_id) not in (None, 'active')
                if login_id in self.running:
                    continue
                record = self._record(login_id, day)
                state = record.get('state')
                if state == 'done' or record.get('uncertain') or state == 'uncertain':
                    self.restored.discard(login_id)
                    continue
                if state in ('rate_limited', 'verification_required', 'ineligible'):
                    self.restored.discard(login_id)
                    continue
                # 未到开始时间或自动任务关闭时保留恢复标记，等到开始时间后再补做。
                if not settings.get('enabled') or now < start:
                    continue
                if restored:
                    self.restored.discard(login_id)
                    self._enqueue(login_id, 'restored')
                    continue
                self.restored.discard(login_id)
                if self._day_settled(login_id, day, now):
                    continue
                self._enqueue(login_id, 'automatic')

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise Coc3Error('该账号正在执行，请完成后再退出。', 'ACCOUNT_BUSY', 409)
            changed = deepcopy(self.data)
            changed['records'].pop(login_id, None)
            changed['observations'].pop(login_id, None)
            changed['history'].pop(login_id, None)
            self._commit(changed)
            self.restored.discard(login_id)
            self.readiness.pop(login_id, None)

    def login_restored(self, login_id=None):
        if self.quit.is_set():
            return
        if isinstance(login_id, str):
            with self.lock:
                self.restored.add(login_id)
        self.wake.set()

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='lucky-three-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            self.wake.clear()
            try:
                self.tick()
            except (Coc3Error, LoginStorageError, RequestException) as error:
                self.warning = message(error)
            except Exception:
                logging.getLogger(__name__).exception('幸运三日签后台调度异常')
                self.warning = '幸运三日签后台调度异常，请查看日志。'
            if self.quit.is_set():
                break
            self.wake.wait(30)

    def shutdown(self, wait=True):
        self.quit.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join(timeout=3 if wait else 0)
            self.thread = None
        shutdown_regular_executor(self.executor, owns_executor=self._owns_executor, wait=wait, cancel_futures=True)
