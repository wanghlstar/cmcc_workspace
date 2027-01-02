"""灵犀福利官每日任务：自动完成当日打卡并按周累计 3/5/7 次领取话费兑换券。

写入采用“先落盘、再发送、只读复核”的账本：
- 每次打卡/领取前把待核实动作写入活动存储的 pending；
- 明确业务拒绝清除 pending，结果不确定则保留并终止本轮（不自动重放）；
- 下一轮先只读查询官方记录，确认完成或确认未做后才继续当日流程。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta
import inspect
import logging
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import ENTRY, WelfareOfficerClient, WelfareOfficerError
from .diy import DiyError

SCOPE = 'welfare-officer'
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '10:30'}
RETRY_DELAY = 900
log = logging.getLogger('activity.welfare_officer')


class _AlwaysEnabled:
    @staticmethod
    def enabled(scope, login_id):
        return True


class WriteGuard:
    """一次运行内共用的写入账本句柄；持久化由调度器在锁内完成。"""

    def __init__(self, scheduler, login_id):
        self.scheduler, self.login_id = scheduler, login_id

    def _entry(self, data=None):
        data = self.scheduler.data if data is None else data
        return (data.get('pending') or {}).get(self.login_id)

    def pending_action(self):
        with self.scheduler.lock:
            entry = self._entry()
            return str(entry.get('action') or '') if isinstance(entry, dict) else ''

    def blocked_levels(self):
        with self.scheduler.lock:
            return self.scheduler._blocked_levels(self.login_id)

    def begin(self, action, detail=None):
        now = self.scheduler.now()
        with self.scheduler.lock:
            changed = deepcopy(self.scheduler.data)
            pending = changed.setdefault('pending', {})
            if pending.get(self.login_id):
                raise WelfareOfficerError('上一次提交结果仍待核实，请先只读核对官方记录。',
                                          'WRITE_PENDING', 409, uncertain=True)
            pending[self.login_id] = {'action': action, 'detail': detail or {},
                                      'at': now.isoformat(), 'day': now.date().isoformat(),
                                      'state': 'pending', 'error': ''}
            self.scheduler._commit(changed)
        log.info('福利官写入前已记录待核实动作：%s', action)

    def _finish(self, action, state, error=''):
        with self.scheduler.lock:
            changed = deepcopy(self.scheduler.data)
            pending = changed.get('pending') or {}
            entry = pending.get(self.login_id)
            if not isinstance(entry, dict) or entry.get('action') != action:
                if entry is None and state == 'uncertain':
                    now = self.scheduler.now()
                    pending[self.login_id] = {'action': action, 'detail': {}, 'at': now.isoformat(),
                                              'day': now.date().isoformat(), 'state': 'uncertain',
                                              'error': str(error or '')[:240]}
                    self.scheduler._commit(changed)
                return
            if state in ('confirmed', 'rejected'):
                pending.pop(self.login_id, None)
            else:
                entry['state'] = 'uncertain'
                entry['error'] = str(error or '')[:240]
            self.scheduler._commit(changed)

    def confirm(self, action):
        self._finish(action, 'confirmed')

    def reject(self, action):
        self._finish(action, 'rejected')

    def uncertain(self, action, error=''):
        self._finish(action, 'uncertain', error)


class WelfareOfficerScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=WelfareOfficerClient,
                 automation=None, now=None, wait=None, lingxi_token_for=None, credential_cache=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory
        self.credential_cache = credential_cache
        self.lingxi_token_for = lingxi_token_for
        self.automation = automation or _AlwaysEnabled()
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running = set()
        self.auth_restored = set()
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'records': {}, 'pending': {}, 'unresolved': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if (not isinstance(saved, dict)
                            or not isinstance(saved.get('settings'), dict)
                            or not isinstance(saved.get('records'), dict)
                            or not isinstance(saved.get('pending', {}), dict)
                            or not isinstance(saved.get('unresolved', {}), dict)):
                        raise LoginStorageError('灵犀福利官数据格式无效，已保留原数据库。')
                    saved.setdefault('pending', {})
                    saved.setdefault('unresolved', {})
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
        clock = self._clock(start)
        if (type(enabled) is not bool or not isinstance(start, str) or clock is None
                or not (0 <= clock[0] < 24 and 0 <= clock[1] < 60)):
            raise WelfareOfficerError('请设置自动任务开关和正确的开始时间。', 'INVALID_SETTINGS', 400)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'start_time': start}
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}

    def _record(self, login_id, day):
        return (self.data['records'].get(login_id) or {}).get(day) or {}

    def _pending(self, login_id):
        entry = (self.data.get('pending') or {}).get(login_id)
        return deepcopy(entry) if isinstance(entry, dict) and entry else None

    @staticmethod
    def _week_key(day):
        value = date.fromisoformat(str(day))
        iso = value.isocalendar()
        return '%d-W%02d' % (iso[0], iso[1])

    def _blocked_levels(self, login_id, day=None):
        day = day or self.now().date().isoformat()
        entry = (self.data.get('unresolved') or {}).get(login_id)
        if not isinstance(entry, dict) or entry.get('week') != self._week_key(day):
            return ()
        return tuple(level for level in entry.get('levels') or [] if isinstance(level, int))

    def _day_settled(self, login_id, day, now=None, ignore_login_required=False):
        record = self._record(login_id, day)
        if not record:
            return False
        if record.get('state') == 'done':
            return True
        if record.get('state') == 'login_required':
            # 认证失效不是已完成：后台不轮询重试认证，但该账号恢复登录后必须接续执行。
            return not ignore_login_required
        try:
            at = datetime.fromisoformat(str(record.get('at')))
            if at.tzinfo is None:
                at = at.replace(tzinfo=SHANGHAI)
            return ((now or self.now()) - at).total_seconds() < RETRY_DELAY
        except (TypeError, ValueError):
            return False

    def _client(self, login_id, guard=None):
        provider = lambda: self.credentials(login_id)
        kwargs = {}
        try:
            params = inspect.signature(self.client_factory).parameters
        except (TypeError, ValueError):
            params = {}
        accepts_kwargs = any(item.kind == item.VAR_KEYWORD for item in params.values())
        if accepts_kwargs or 'write_guard' in params:
            kwargs['write_guard'] = guard
        if self.credential_cache is not None and (accepts_kwargs or 'credential_cache' in params):
            kwargs['credential_cache'] = self.credential_cache
        if self.lingxi_token_for is not None:
            kwargs.update(lingxi_token=lambda: self.lingxi_token_for(login_id), now=self.now)
        return self.client_factory(provider, **kwargs)

    def run(self, login_id, *, manual=False):
        account = next((item for item in self.accounts() if item['id'] == login_id), None)
        if account is None:
            raise WelfareOfficerError('请选择账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if not manual and account.get('status') != 'active':
            raise WelfareOfficerError('该账号需要重新登录后才能执行。', 'APP_LOGIN_REQUIRED', 401)
        day = self.now().date().isoformat()
        if not manual and self._day_settled(login_id, day):
            return self._record(login_id, day)
        with self.lock:
            if login_id in self.running:
                raise WelfareOfficerError('该账号正在执行，请稍候。', 'ACCOUNT_BUSY', 409)
            self.running.add(login_id)
            pending = self._pending(login_id)
        try:
            if pending:
                try:
                    verdict = self._client(login_id).reconcile_pending(deepcopy(pending))
                except DiyError as error:
                    result = {'state': 'login_required' if error.code == 'APP_LOGIN_REQUIRED' else 'uncertain',
                              'message': '上次提交结果仍待核实：' + str(error), 'uncertain': True,
                              'code': error.code or 'WRITE_PENDING'}
                else:
                    verdict = verdict if isinstance(verdict, dict) else {}
                    decision = str(verdict.get('verdict') or 'unknown')
                    note = str(verdict.get('message') or '')
                    log.info('福利官只读核对待核实动作：%s -> %s %s', pending.get('action'), decision, note)
                    if decision in ('done', 'not_done', 'expired'):
                        with self.lock:
                            changed = deepcopy(self.data)
                            if decision == 'expired' and pending.get('action') == 'claim':
                                level = (pending.get('detail') or {}).get('level')
                                if isinstance(level, int):
                                    week = self._week_key(day)
                                    held = changed.setdefault('unresolved', {}).get(login_id) or {}
                                    levels = set(held.get('levels') or []) if held.get('week') == week else set()
                                    levels.add(level)
                                    changed['unresolved'][login_id] = {
                                        'week': week, 'levels': sorted(levels), 'day': day,
                                        'detail': deepcopy(pending.get('detail') or {})}
                                    log.warning('福利官上一日领取未被官方记录确认，本周暂不重试等级 %s', level)
                            (changed.get('pending') or {}).pop(login_id, None)
                            self._commit(changed)
                        result = None
                    else:
                        result = {'state': 'uncertain', 'uncertain': True, 'code': 'WRITE_PENDING',
                                  'message': ('上次提交结果待核实：' + (note or '官方记录暂未确认'))}
            else:
                result = None
            if result is None:
                guard = WriteGuard(self, login_id)
                result = self._client(login_id, guard=guard).run(ENTRY)
                if not isinstance(result, dict):
                    result = {'state': 'uncertain', 'message': '活动返回格式异常，结果待核实。',
                              'uncertain': True, 'code': 'UPSTREAM_FORMAT'}
        except DiyError as error:
            if self._pending(login_id):
                result = {'state': 'uncertain', 'message': '提交结果待核实：' + str(error),
                          'uncertain': True, 'code': 'WRITE_PENDING'}
            else:
                result = {'state': 'login_required' if error.code == 'APP_LOGIN_REQUIRED' else
                                   ('uncertain' if error.uncertain else 'failed'),
                          'message': str(error), 'uncertain': error.uncertain, 'code': error.code}
        except Exception as error:
            log.exception('福利官执行异常')
            if self._pending(login_id):
                result = {'state': 'uncertain', 'message': '提交结果待核实：' + str(error)[:200],
                          'uncertain': True, 'code': 'WRITE_PENDING'}
            else:
                result = {'state': 'failed', 'message': str(error)[:240], 'code': 'UNEXPECTED'}
        finally:
            with self.lock:
                self.running.discard(login_id)
        result['at'] = self.now().isoformat()
        log.info('福利官账号 %s 执行结果：%s %s', login_id, result.get('state'), result.get('message', '')[:160])
        with self.lock:
            changed = deepcopy(self.data)
            unresolved = changed.setdefault('unresolved', {})
            held = unresolved.get(login_id)
            if isinstance(held, dict):
                if held.get('week') != self._week_key(day):
                    unresolved.pop(login_id, None)
                else:
                    confirmed = set(result.get('claimed_levels') or [])
                    left = sorted(set(held.get('levels') or []) - confirmed)
                    if left:
                        held['levels'] = left
                    else:
                        unresolved.pop(login_id, None)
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
            pending = self._pending(login_id)
            state = record.get('state', 'pending')
            message = record.get('message', '今日待检查')
            if pending:
                state = 'uncertain'
                if not record:
                    message = '上次提交结果待核实，将先只读核对官方记录'
            next_run = None
            if self.data['settings'].get('enabled') and self.automation.enabled(SCOPE, login_id):
                next_run = self._next(now, login_id).isoformat()
            rows.append({**{key: account.get(key, '') for key in ('id', 'name', 'phone_masked', 'status')},
                         'state': state, 'message': message,
                         'uncertain': bool(record.get('uncertain')) or bool(pending),
                         'pending': ({'action': pending.get('action'), 'at': pending.get('at')}
                                     if pending else None),
                         'running': login_id in self.running, 'next_run_at': next_run})
        return {'settings': deepcopy(self.data['settings']), 'accounts': rows,
                'server_time': now.isoformat(), 'warning': self.warning}

    def _next(self, now, login_id=None):
        hour, minute = self._clock(self.data['settings']['start_time']) or (10, 30)
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if login_id:
            record = self._record(login_id, now.date().isoformat())
            if record:
                if record.get('state') in ('done', 'login_required'):
                    return start + timedelta(days=1)
                try:
                    at = datetime.fromisoformat(str(record.get('at')))
                    if at.tzinfo is None:
                        at = at.replace(tzinfo=SHANGHAI)
                    return max(start, at + timedelta(seconds=RETRY_DELAY))
                except (TypeError, ValueError):
                    return start + timedelta(days=1)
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
            with self.lock:
                retry_auth = login_id in self.auth_restored
                self.auth_restored.discard(login_id)
            if (account.get('status') != 'active' or login_id in self.running
                    or not self.automation.enabled(SCOPE, login_id)
                    or self._day_settled(login_id, day, now, retry_auth)):
                continue
            try:
                self.run(login_id, manual=retry_auth)
            except WelfareOfficerError as error:
                self.warning = str(error)
                log.warning('福利官自动执行跳过 %s：%s', login_id, error)

    def busy_login(self, login_id):
        return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise WelfareOfficerError('该账号正在执行，请完成后再退出。', 'ACCOUNT_BUSY', 409)
            changed = deepcopy(self.data)
            changed['records'].pop(login_id, None)
            (changed.get('pending') or {}).pop(login_id, None)
            (changed.get('unresolved') or {}).pop(login_id, None)
            self._commit(changed)

    def login_restored(self, login_id=None):
        with self.lock:
            if login_id is None:
                self.auth_restored = {account['id'] for account in self.accounts()}
            else:
                self.auth_restored.add(login_id)
        self.tick()

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='welfare-officer-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (WelfareOfficerError, LoginStorageError) as error:
                self.warning = str(error)
            except Exception:
                self.warning = '灵犀福利官后台调度异常，请查看日志。'
                log.exception('福利官后台调度异常')
            self.wait(30)

    def shutdown(self, wait=False):
        self.quit.set()
        self.wait(0.1)
        if self.thread is not None:
            self.thread.join(timeout=2)
            self.thread = None
