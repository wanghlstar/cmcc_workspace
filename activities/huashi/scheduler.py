"""花式宠你季每日自动任务：签到、任务、抽奖与周六 10/12/14 点秒杀。

写入安全：签到/任务上报/领取奖励/每日抽奖在发送前把 pending 落盘，
成功后才清除；结果不确定则保留并在下一轮先只读核对官方记录，绝不盲目重放。
周六秒杀沿用每账号每场只触发一次并保留记录的约定。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import inspect
import logging
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import DiyError, HuashiClient

SCOPE = 'huashi'
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:05'}
SECKILL_SLOTS = ((10, 0), (12, 0), (14, 0))
SECKILL_LEAD = 180
SECKILL_GRACE = 90
RETRY_DELAY = 900
log = logging.getLogger('activity.huashi')


class _AlwaysEnabled:
    @staticmethod
    def enabled(scope, login_id):
        return True


class WriteGuard:
    def __init__(self, scheduler, login_id):
        self.scheduler, self.login_id = scheduler, login_id

    def _entry(self, data=None):
        data = self.scheduler.data if data is None else data
        return (data.get('pending') or {}).get(self.login_id)

    def pending_action(self):
        with self.scheduler.lock:
            entry = self._entry()
            return str(entry.get('action') or '') if isinstance(entry, dict) else ''

    def blocked_tasks(self):
        with self.scheduler.lock:
            return self.scheduler._blocked_tasks(self.login_id)

    def blocked_draw(self):
        with self.scheduler.lock:
            return bool(self.scheduler._blocked(self.login_id).get('no_draw'))

    def note_cache_attempt(self):
        self.scheduler._note_cache_attempt(self.login_id)

    def begin(self, action, detail=None):
        now = self.scheduler.now()
        with self.scheduler.lock:
            changed = deepcopy(self.scheduler.data)
            pending = changed.setdefault('pending', {})
            if pending.get(self.login_id):
                raise DiyError('上一次提交结果仍待核实，请先只读核对官方记录。',
                               'WRITE_PENDING', 409, uncertain=True)
            pending[self.login_id] = {'action': action, 'detail': detail or {},
                                      'at': now.isoformat(), 'day': now.date().isoformat(),
                                      'state': 'pending', 'error': ''}
            self.scheduler._commit(changed)
        log.info('花式宠你季写入前已记录待核实动作：%s', action)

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


class HuashiScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=HuashiClient,
                 automation=None, now=None, wait=None, credential_cache=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory
        self.credential_cache = credential_cache
        self.automation = automation or _AlwaysEnabled()
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running = set()
        self.auth_restored = set()
        self.seckill_threads = []
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'records': {}, 'seckill_records': {},
                     'dead': {}, 'pending': {}, 'cache_attempted': {}, 'blocked': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if (not isinstance(saved, dict)
                            or not isinstance(saved.get('settings'), dict)
                            or not isinstance(saved.get('records'), dict)
                            or any(key in saved and not isinstance(saved[key], dict)
                                   for key in ('seckill_records', 'dead', 'pending', 'cache_attempted',
                                               'blocked'))):
                        raise LoginStorageError('花式宠你季数据格式无效，已保留原数据库。')
                    for key in ('seckill_records', 'dead', 'pending', 'cache_attempted', 'blocked'):
                        saved.setdefault(key, {})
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
            raise DiyError('请设置自动任务开关和正确的开始时间。', 'INVALID_SETTINGS', 400)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'start_time': start}
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}

    def _record(self, login_id, day):
        return (self.data['records'].get(login_id) or {}).get(day) or {}

    def _seckill_record(self, login_id, key):
        return (self.data['seckill_records'].get(login_id) or {}).get(key) or {}

    def _pending(self, login_id):
        entry = (self.data.get('pending') or {}).get(login_id)
        return deepcopy(entry) if isinstance(entry, dict) and entry else None

    def _blocked(self, login_id, day=None):
        day = day or self.now().date().isoformat()
        entry = (self.data.get('blocked') or {}).get(login_id)
        return entry if isinstance(entry, dict) and entry.get('day') == day else {}

    def _blocked_tasks(self, login_id):
        return tuple(str(item) for item in self._blocked(login_id).get('tasks') or [])

    def _note_cache_attempt(self, login_id):
        day = self.now().date().isoformat()
        with self.lock:
            changed = deepcopy(self.data)
            history = changed.setdefault('cache_attempted', {}).setdefault(login_id, [])
            if day not in history:
                history.append(day)
            history[:] = sorted(history)[-30:]
            self._commit(changed)

    def _day_settled(self, login_id, day, now, ignore_login_required=False):
        record = self._record(login_id, day)
        if not record:
            return False
        if record.get('state') == 'done':
            return True
        if record.get('state') == 'login_required':
            # 认证失效不是已完成：后台不轮询重试，但该账号恢复登录后必须接续执行。
            return not ignore_login_required
        try:
            at = datetime.fromisoformat(str(record.get('at') or ''))
        except (TypeError, ValueError):
            return False
        if at.tzinfo is None:
            at = at.replace(tzinfo=SHANGHAI)
        return (now - at).total_seconds() < RETRY_DELAY

    def _client(self, login_id, guard=None):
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
        return self.client_factory(lambda: self.credentials(login_id), **kwargs)

    def run(self, login_id, *, manual=False):
        account = next((item for item in self.accounts() if item['id'] == login_id), None)
        if account is None:
            raise DiyError('请选择账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if not manual and account.get('status') != 'active':
            raise DiyError('该账号需要重新登录后才能执行。', 'APP_LOGIN_REQUIRED', 401)
        now = self.now()
        day = now.date().isoformat()
        if not manual and self._day_settled(login_id, day, now):
            return self._record(login_id, day)
        with self.lock:
            if login_id in self.running:
                raise DiyError('该账号正在执行，请等待完成。', 'ACCOUNT_BUSY', 409)
            self.running.add(login_id)
            pending = self._pending(login_id)
        dead_state = None
        cache_attempted = False
        try:
            result = None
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
                    log.info('花式宠你季只读核对待核实动作：%s -> %s %s', pending.get('action'), decision, note)
                    if decision in ('done', 'not_done', 'expired'):
                        with self.lock:
                            changed = deepcopy(self.data)
                            if decision == 'expired':
                                action = pending.get('action')
                                detail = pending.get('detail') or {}
                                current = changed.setdefault('blocked', {}).get(login_id) or {}
                                held = current if current.get('day') == day else {'day': day, 'tasks': []}
                                if action in ('task_reward', 'pub_task'):
                                    task_id = str(detail.get('task_id') or '')
                                    if task_id:
                                        tasks = set(held.get('tasks') or [])
                                        tasks.add(task_id)
                                        held['tasks'] = sorted(tasks)
                                elif action == 'daily_draw':
                                    held['no_draw'] = True
                                if held.get('tasks') or held.get('no_draw'):
                                    changed.setdefault('blocked', {})[login_id] = held
                                    log.warning('花式宠你季 %s 上一日结果未确认，今日不自动重试该动作', action)
                            (changed.get('pending') or {}).pop(login_id, None)
                            self._commit(changed)
                    else:
                        result = {'state': 'uncertain', 'uncertain': True, 'code': 'WRITE_PENDING',
                                  'message': '上次提交结果待核实：' + (note or '官方记录暂未确认，不会自动重复提交')}
            if result is None:
                guard = WriteGuard(self, login_id)
                dead = deepcopy((self.data.get('dead') or {}).get(login_id) or {})
                attempted = (self.data.get('cache_attempted') or {}).get(login_id) or []
                result = self._client(login_id, guard=guard).run(
                    dead=dead, pending=deepcopy(pending), skip_cache=day in attempted)
                if not isinstance(result, dict):
                    result = {'state': 'uncertain', 'message': '活动返回格式异常，结果待核实。',
                              'uncertain': True, 'code': 'UPSTREAM_FORMAT'}
                dead_state = result.pop('dead', None)
                cache_attempted = bool(result.get('cache_attempted'))
        except DiyError as error:
            if self._pending(login_id):
                result = {'state': 'uncertain', 'message': '提交结果待核实：' + str(error),
                          'uncertain': True, 'code': 'WRITE_PENDING'}
            else:
                result = {'state': 'login_required' if error.code == 'APP_LOGIN_REQUIRED' else
                                   ('uncertain' if error.uncertain else 'failed'),
                          'message': str(error), 'uncertain': error.uncertain, 'code': error.code}
        except Exception as error:
            log.exception('花式宠你季执行异常')
            if self._pending(login_id):
                result = {'state': 'uncertain', 'message': '提交结果待核实：' + str(error)[:200],
                          'uncertain': True, 'code': 'WRITE_PENDING'}
            else:
                result = {'state': 'failed', 'message': str(error)[:240], 'code': 'UNEXPECTED'}
        finally:
            with self.lock:
                self.running.discard(login_id)
        result['at'] = self.now().isoformat()
        log.info('花式宠你季账号 %s 执行结果：%s %s', login_id, result.get('state'),
                 str(result.get('message') or '')[:160])
        with self.lock:
            changed = deepcopy(self.data)
            held = changed.setdefault('blocked', {}).get(login_id)
            if isinstance(held, dict) and held.get('day') != day:
                changed['blocked'].pop(login_id, None)
            days = changed['records'].setdefault(login_id, {})
            days[day] = result
            for old in sorted(days)[:-30]:
                days.pop(old, None)
            if isinstance(dead_state, dict):
                changed['dead'][login_id] = dead_state
            if cache_attempted:
                history = changed.setdefault('cache_attempted', {}).setdefault(login_id, [])
                if day not in history:
                    history.append(day)
                history[:] = sorted(history)[-30:]
            self._commit(changed)
        return result

    def _seckill_job(self, login_id, key, target_ts):
        try:
            try:
                result = self._client(login_id).run_seckill(target_ts=target_ts)
            except DiyError as error:
                result = {'state': 'login_required' if error.code == 'APP_LOGIN_REQUIRED' else
                                   ('uncertain' if error.uncertain else 'failed'),
                          'message': str(error), 'uncertain': error.uncertain, 'code': error.code}
            except Exception as error:
                result = {'state': 'failed', 'message': str(error)[:240], 'code': 'UNEXPECTED'}
            result['at'] = self.now().isoformat()
            log.info('花式宠你季秒杀 %s %s：%s %s', login_id, key, result.get('state'),
                     str(result.get('message') or '')[:120])
            with self.lock:
                changed = deepcopy(self.data)
                records = changed['seckill_records'].setdefault(login_id, {})
                records[key] = result
                for old in sorted(records)[:-30]:
                    records.pop(old, None)
                self._commit(changed)
        finally:
            with self.lock:
                self.running.discard(login_id)

    def _tick_seckill(self, now):
        if now.isoweekday() != 6:
            return
        for hour, minute in SECKILL_SLOTS:
            target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
            delta = (target - now).total_seconds()
            if delta > SECKILL_LEAD or delta < -SECKILL_GRACE:
                continue
            key = '%s %02d:%02d' % (now.date().isoformat(), hour, minute)
            for account in self.accounts():
                login_id = account['id']
                if (account.get('status') != 'active'
                        or not self.automation.enabled(SCOPE, login_id)
                        or self._seckill_record(login_id, key)):
                    continue
                with self.lock:
                    if login_id in self.running:
                        continue
                    self.running.add(login_id)
                    worker = Thread(target=self._seckill_job,
                                    args=(login_id, key, target.timestamp()), daemon=True,
                                    name='huashi-seckill-%s' % login_id[:6])
                    self.seckill_threads = [item for item in self.seckill_threads if item.is_alive()]
                    self.seckill_threads.append(worker)
                worker.start()

    def status(self):
        now, accounts = self.now(), self.accounts()
        day = now.date().isoformat()
        rows = []
        for account in accounts:
            login_id = account['id']
            record = self._record(login_id, day)
            pending = self._pending(login_id)
            state = record.get('state', 'pending')
            message = record.get('message', '今日待执行')
            if pending:
                state = 'uncertain'
                if not record:
                    message = '上次提交结果待核实，将先只读核对官方记录'
                elif record.get('state') == 'done':
                    message = '上次提交结果待核实；' + message
            todays = [(key, value) for key, value in
                      (self.data['seckill_records'].get(login_id) or {}).items()
                      if key.startswith(day + ' ')]
            if todays:
                key, latest = sorted(todays)[-1]
                message += '；秒杀 %s：%s' % (key.split(' ', 1)[1], latest.get('message', ''))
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
        hour, minute = self._clock(self.data['settings']['start_time']) or (9, 5)
        start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if login_id:
            record = self._record(login_id, now.date().isoformat())
            if record:
                if record.get('state') in ('done', 'login_required'):
                    return start + timedelta(days=1)
                try:
                    at = datetime.fromisoformat(str(record.get('at') or ''))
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
        if not settings.get('enabled'):
            return
        try:
            self._tick_seckill(now)
        except DiyError as error:
            self.warning = str(error)
            log.warning('花式宠你季秒杀调度跳过：%s', error)
        start = self._next(now)
        if now < start:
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
            except DiyError as error:
                self.warning = str(error)
                log.warning('花式宠你季自动执行跳过 %s：%s', login_id, error)

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise DiyError('该账号正在执行，请完成后再退出。', 'ACCOUNT_BUSY', 409)
            changed = deepcopy(self.data)
            changed['records'].pop(login_id, None)
            changed['seckill_records'].pop(login_id, None)
            changed['dead'].pop(login_id, None)
            (changed.get('pending') or {}).pop(login_id, None)
            (changed.get('cache_attempted') or {}).pop(login_id, None)
            (changed.get('blocked') or {}).pop(login_id, None)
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
            self.thread = Thread(target=self._loop, daemon=True, name='huashi-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (DiyError, LoginStorageError) as error:
                self.warning = str(error)
            except Exception:
                self.warning = '花式宠你季后台调度异常，请查看日志。'
                log.exception('花式宠你季后台调度异常')
            self.wait(30)

    def shutdown(self, wait=False):
        self.quit.set()
        if self.thread is not None:
            self.thread.join(timeout=3 if wait else 0)
            self.thread = None
        if wait:
            for worker in list(self.seckill_threads):
                worker.join(timeout=0.2)
