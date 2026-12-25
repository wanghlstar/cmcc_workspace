"""AI豆苗养成记每日自动任务：官方核对签到、浏览/分享任务、领取阳光值。

每日以官方当天记录为准：已签到不重提；提交前先查待核实记录；写请求发出前才
记录 pending；结果不确定时保留 pending 且不自动重放，等用户回查官方记录。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread
import time

from recharge.cmcc import SHANGHAI
from workspace.account_automation import AccountAutomation
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import (ACTIVITY_ID, CHANNEL_CODE, EXCHANGE_ACTIVITY_ID, PAGE_ID, PAGE_PATH, SeedClient,
                     SeedError, SIGN_TASK_ID, SUBMIT_VERIFIED, clean_message)

SCOPE = 'seed'
DEFAULT_SETTINGS = {'enabled': True, 'start_time': '09:30'}
KINDS = ('query', 'overview', 'sign', 'run')
DEFAULT_DAILY_TIME = '08:05'
MAX_AUTO_ATTEMPTS = 3
RETRYABLE_CODES = frozenset({'SESSION_EXPIRED', 'RATE_LIMIT', 'UPSTREAM_NETWORK',
                             'UPSTREAM_FORMAT', 'ACTIVITY_AUTH_FAILED', 'AUTH_REQUIRED',
                             'APP_LOGIN_REQUIRED'})
CAMPAIGN = {'title': 'AI豆苗养成记',
            'rules_text': '每日签到 +10 阳光值；浏览、直播、分享任务各 +10。'
                          '阳光值可兑换影音会员、外卖券等，订购与邀请好友需真实操作，不代做。'}
CAPABILITIES = {'sign_query': True, 'sign_submit': SUBMIT_VERIFIED,
                'growth_query': True, 'task_visit': True, 'bubble_claim': True}


def _empty_state():
    return {'settings': dict(DEFAULT_SETTINGS), 'accounts': {}, 'pending': {},
            'observations': {}, 'auto_dates': {}, 'auto_errors': {}, 'updated_at': 0}


class SeedScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=SeedClient,
                 now=None, wait=None, automation=None, credential_cache=None,
                 fresh_client_factory=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.automation = automation or AccountAutomation()
        self.client_factory = client_factory
        self.fresh_client_factory = fresh_client_factory
        self.cache = credential_cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running = set()
        self.warning = self.load_error = ''
        self.data = _empty_state()
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict):
                        raise ValueError('AI豆苗养成记数据格式无效，已保留原数据库。')
                    state = _empty_state()
                    settings = saved.get('settings')
                    if isinstance(settings, dict):
                        if type(settings.get('enabled')) is bool:
                            state['settings']['enabled'] = settings['enabled']
                        if isinstance(settings.get('start_time'), str):
                            state['settings']['start_time'] = settings['start_time']
                    for key in ('accounts', 'pending', 'observations', 'auto_dates', 'auto_errors'):
                        if isinstance(saved.get(key), dict):
                            state[key] = deepcopy(saved[key])
                    # 兼容已写入的 2.4.0 records（按天记录）；迁移到 accounts[*].days。
                    records = saved.get('records')
                    if isinstance(records, dict):
                        for login_id, record in records.items():
                            if not isinstance(record, dict) or not isinstance(record.get('date'), str):
                                continue
                            bucket = state['accounts'].setdefault(login_id, {})
                            days = bucket.setdefault('days', {})
                            days[record['date']] = deepcopy(record)
                    state['updated_at'] = saved.get('updated_at') if isinstance(
                        saved.get('updated_at'), (int, float)) else 0
                    self.data = state
            except (LoginStorageError, ValueError) as error:
                self.load_error = self.warning = str(error)

    # ---------------------------------------------------------------- 存储

    def _commit(self, changed):
        with self.lock:
            if self.storage is not None:
                self.storage.save_activity_data(SCOPE, changed)
            self.data = changed

    def _change(self, edit):
        with self.lock:
            if self.load_error:
                raise LoginStorageError(self.load_error)
            changed = deepcopy(self.data)
            edit(changed)
            changed['updated_at'] = time.time()
            self._commit(changed)

    def _today(self):
        return self.now().date().isoformat()

    def _account_record(self, login_id):
        return self.data['accounts'].get(login_id) or {}

    def _record(self, login_id, day=None):
        return self._account_record(login_id).get('days', {}).get(day or self._today()) or None

    def _pending(self, login_id, day=None):
        pending = self.data['pending'].get(login_id)
        if not isinstance(pending, dict) or pending.get('date') != (day or self._today()):
            return None
        return pending

    def _store_record(self, login_id, day, record):
        def edit(data):
            bucket = data['accounts'].setdefault(login_id, {})
            days = bucket.setdefault('days', {})
            days[day] = deepcopy(record)
            if isinstance(record.get('sign_count'), int):
                bucket['last_sign_count'] = record['sign_count']
            for old in sorted(days)[:-30]:
                days.pop(old, None)
        self._change(edit)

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
            changed['updated_at'] = time.time()
            self._commit(changed)
        return {'message': '设置已保存，应用于所有有效账号。', 'settings': dict(self.data['settings'])}

    # ---------------------------------------------------------------- 对外

    def metadata(self):
        now = self.now()
        return {**CAMPAIGN, 'active': True, 'server_time': now.isoformat(),
                'capabilities': deepcopy(CAPABILITIES), 'page_path': PAGE_PATH,
                'page_id': PAGE_ID, 'activity_id': ACTIVITY_ID,
                'sign_task_id': SIGN_TASK_ID, 'channel_code': CHANNEL_CODE}

    def status(self):
        now = self.now()
        day = self._today()
        rows = []
        for account in self.accounts():
            login_id = account.get('id')
            record = self._record(login_id, day) or {}
            pending = self._pending(login_id, day)
            observation = self.data['observations'].get(login_id)
            rows.append({
                **{key: account.get(key, '') for key in ('id', 'name', 'phone_masked', 'status')},
                'state': record.get('state', 'pending'),
                'message': record.get('message', ''),
                'growth': record.get('growth'),
                'sign_count': record.get('sign_count'),
                'running': login_id in self.running,
                'record': record or None,
                'pending': pending,
                'observation': observation,
            })
        return {'settings': dict(self.data['settings']), 'accounts': rows,
                'config': {'enabled': self.data['settings']['enabled'],
                           'daily_time': self.data['settings']['start_time']},
                'campaign': self.metadata(), 'server_time': now.isoformat(),
                'warning': self.warning or self.load_error}

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise SeedError('该账号正在处理，请稍候再退出。', 'ACCOUNT_BUSY', 409)
            self._change(lambda data: [data['accounts'].pop(login_id, None),
                                       data['pending'].pop(login_id, None),
                                       data['observations'].pop(login_id, None),
                                       data['auto_dates'].pop(login_id, None),
                                       data['auto_errors'].pop(login_id, None)])

    def start(self):
        if self.thread is None:
            self.quit.clear()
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
            self.thread.join(timeout=5 if wait else 0)
        self.thread = None

    def _account(self, login_id):
        account = next((item for item in self.accounts() if item.get('id') == login_id), None)
        if account is None:
            raise SeedError('请选择共享账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
        if account.get('status') != 'active':
            raise SeedError('该账号需要重新登录后才能跑 AI豆苗。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _client(self, login_id):
        provider = lambda: self.credentials(login_id)
        if self.client_factory is SeedClient:
            return SeedClient(provider, credential_cache=self.cache)
        return self.client_factory(provider)

    def _fresh_client(self, login_id):
        if self.fresh_client_factory is not None:
            return self.fresh_client_factory(login_id)
        if self.client_factory is not SeedClient:
            return None
        return SeedClient(lambda: self.credentials(login_id), credential_cache=None)

    def _observe(self, login_id, state, account, growth=None, overview=None):
        day = self._today()
        observation = {
            'date': day, 'checked_at': time.time(),
            'signed_today': state.get('signed_today'),
            'accumulate_count': state.get('accumulate_count'),
            'phone_masked': account.get('phone_masked') or '',
        }
        if growth is not None:
            observation['growth'] = growth
        if overview is not None:
            observation['overview'] = overview
        self._change(lambda data: data['observations'].__setitem__(login_id, observation))
        return observation

    def _save_pending(self, login_id, day, account):
        now = time.time()
        self._change(lambda data: data['pending'].__setitem__(login_id, {
            'date': day, 'phone_masked': account.get('phone_masked') or '',
            'created_at': now}))
        return {'date': day, 'phone_masked': account.get('phone_masked') or '',
                'created_at': now}

    def _clear_pending(self, login_id):
        if login_id in self.data['pending']:
            self._change(lambda data: data['pending'].pop(login_id, None))

    def _signed_record(self, day, account, state, growth=None):
        return {'date': day, 'state': 'done', 'signed': True,
                'signed_today': True, 'sign_count': state.get('accumulate_count'),
                'growth': growth, 'checked_at': time.time(),
                'verified_by': 'official_query',
                'message': '今日已签到'}

    def _query_state(self, client, login_id):
        with client.connect(login_id) as connected:
            return connected.sign_state()

    def _sign_with_journal(self, login_id, account, day, state):
        """在官方确认未签到后提交一次；任何不确定结果都保留 pending，不自动重放。"""
        pending = self._pending(login_id, day)
        if pending is not None:
            return None, pending
        fresh = self._fresh_client(login_id)
        client = fresh or self._client(login_id)
        try:
            with client.connect(login_id) as connected:
                confirmed_state = connected.sign_state()
                if confirmed_state.get('signed_today'):
                    self._clear_pending(login_id)
                    return {'signed': True, 'state': confirmed_state, 'already': True}, None
                if self._pending(login_id, day) is not None:
                    return None, self._pending(login_id, day)
                if confirmed_state.get('need_sms_code'):
                    raise SeedError('官方要求短信验证，本次未提交。', 'VERIFICATION_REQUIRED', 409)
                outcome = connected.sign_today(
                    before_submit=lambda: self._save_pending(login_id, day, account))
                if outcome.get('confirmed'):
                    self._clear_pending(login_id)
                    return {'signed': True, 'state': outcome.get('state') or confirmed_state,
                            'already': False}, None
                record = {'date': day, 'state': 'unknown', 'signed': False,
                          'checked_at': time.time(), 'uncertain': True,
                          'phone_masked': account.get('phone_masked') or '',
                          'message': '签到结果不确定；请先查询官方记录，不会自动重试。'}
                self._store_record(login_id, day, record)
                return None, self._pending(login_id, day) or {'date': day}
        except SeedError as error:
            pending = self._pending(login_id, day)
            if pending is None:
                # 尚未发出写请求（前置校验/登录失败等），无需保留 pending。
                raise
            if error.definitive_rejection:
                self._clear_pending(login_id)
                raise
            record = {'date': day, 'state': 'unknown', 'signed': False,
                      'checked_at': time.time(), 'uncertain': True,
                      'code': error.code, 'message': clean_message(error)}
            self._store_record(login_id, day, record)
            return None, pending

    def _execute(self, login_id, kind):
        account = self._account(login_id)
        day = self._today()
        client = self._client(login_id)
        lines = []
        sign_count = None
        growth = None
        accepted = set()
        signed = False
        try:
            with client.connect(login_id) as connected:
                state = connected.sign_state()
                growth = None
                try:
                    overview = connected.growth_overview(ACTIVITY_ID)
                    growth = ((overview.get('growth') or {}).get('growthValue')
                              if isinstance(overview, dict) else None)
                except SeedError as error:
                    self.warning = clean_message(error)
                observation = self._observe(login_id, state, account, growth=growth)
                if kind == 'overview':
                    return {'state': 'done', 'observed': observation,
                            'message': '已查询官方签到与成长状态。', 'growth': growth,
                            'signed': state.get('signed_today')}
                if kind == 'query':
                    if state.get('signed_today'):
                        record = self._signed_record(day, account, state, growth)
                        self._clear_pending(login_id)
                        self._store_record(login_id, day, record)
                        return {**record, 'message': '官方记录显示今日已签到。'}
                    if self._pending(login_id, day) is not None:
                        return {'state': 'unknown', 'message': '上次提交结果尚未核实，请先核对官方记录，不会自动重放。',
                                'uncertain': True, 'pending': self._pending(login_id, day)}
                    return {'state': 'pending', 'message': '官方记录显示今日尚未签到。',
                            'signed': False, 'growth': growth}
                if state.get('signed_today'):
                    signed = True
                    lines.append('今日已签到（累计 %s 天）' % state.get('accumulate_count'))
                    sign_count = state.get('accumulate_count')
                else:
                    outcome, pending = self._sign_with_journal(login_id, account, day, state)
                    if outcome is None:
                        if pending is not None and self._record(login_id, day) is None:
                            return {'state': 'unknown', 'uncertain': True,
                                    'message': '提交结果尚未核实，请先查询官方记录，不会自动重试。',
                                    'pending': pending}
                        if self._record(login_id, day) is not None:
                            return self._record(login_id, day)
                        raise SeedError('签到结果尚未核实，请刷新查询。', 'RESULT_UNCERTAIN', 409,
                                        uncertain=True)
                    signed = True
                    state = outcome.get('state') or state
                    sign_count = state.get('accumulate_count')
                    lines.append('今日已签到' if outcome.get('already') else
                                 ('签到成功' + ('（累计 %s 天）' % sign_count if sign_count is not None else '')))
                if kind == 'sign':
                    record = self._signed_record(day, account, state, growth)
                    record['message'] = '；'.join(lines)
                    record['signed'] = True
                    self._store_record(login_id, day, record)
                    return record
            # 任务与阳光值：独立只读/幂等上报；单项失败不影响已确认的签到。
            try:
                task_lines, accepted = client.finish_tasks()
                lines.extend(task_lines)
            except SeedError as error:
                lines.append('任务处理失败：' + clean_message(error))
            try:
                claim_lines, got = client.claim()
                lines.extend(claim_lines)
                if got:
                    lines.append('本次领取 +%d 阳光值' % got)
            except SeedError as error:
                lines.append('阳光值领取失败：' + clean_message(error))
            try:
                with client.connect(login_id) as connected:
                    after = connected.sign_state()
                    sign_count = after.get('accumulate_count', sign_count)
            except SeedError as error:
                self.warning = clean_message(error)
            record = {'state': 'done', 'message': '；'.join(lines), 'signed': True,
                      'date': day, 'growth': growth, 'sign_count': sign_count,
                      'accepted': sorted(accepted), 'checked_at': time.time()}
            self._store_record(login_id, day, record)
            return record
        except SeedError as error:
            record = {'state': 'login_required' if error.code in (
                        'APP_LOGIN_REQUIRED', 'ACTIVITY_LOGIN_REQUIRED', 'AUTH_REQUIRED')
                      else 'failed',
                      'message': clean_message(error), 'uncertain': error.uncertain,
                      'code': error.code, 'date': day, 'signed': signed}
            self._store_record(login_id, day, record)
            return record

    def run(self, login_id, *, manual=False, kind='run', confirmed=False):
        if kind not in KINDS or (kind == 'sign' and confirmed is not True and manual):
            if kind not in KINDS:
                raise SeedError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        account = self._account(login_id)
        if not manual and account.get('status') != 'active':
            raise SeedError('该账号需要重新登录后才能跑 AI豆苗。', 'APP_LOGIN_REQUIRED', 401)
        day = self._today()
        if kind == 'sign' and confirmed is not True:
            raise SeedError('签到提交会消耗当日机会，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        if not manual and self._record(login_id, day) is not None and kind == 'run':
            record = self._record(login_id, day)
            if record.get('state') in ('done', 'unknown', 'login_required'):
                return record
        with self.lock:
            if login_id in self.running:
                raise SeedError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            self.running.add(login_id)
        try:
            result = self._execute(login_id, kind)
        finally:
            with self.lock:
                self.running.discard(login_id)
        return result

    def _note_auto_error(self, login_id, day, count):
        self._change(lambda data: data['auto_errors'].__setitem__(
            login_id, {'date': day, 'count': count}))

    def tick(self):
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        settings, now = self.data['settings'], self.now()
        clock = self._clock(settings.get('start_time'))
        if not settings.get('enabled') or clock is None:
            return
        if (now.hour, now.minute) < clock:
            return
        day = self._today()
        for account in self.accounts():
            login_id = account['id']
            if (account.get('status') != 'active' or login_id in self.running
                    or not self.automation.enabled('seed', login_id)):
                continue
            record = self._record(login_id, day)
            if record is not None and record.get('state') in ('done', 'unknown', 'login_required'):
                continue
            if self._pending(login_id, day) is not None:
                continue
            errors = self.data['auto_errors'].get(login_id)
            count = errors.get('count', 0) if isinstance(errors, dict) and errors.get('date') == day else 0
            if count >= MAX_AUTO_ATTEMPTS:
                continue
            try:
                result = self.run(login_id, manual=False)
                if result.get('state') == 'failed' and result.get('code') not in RETRYABLE_CODES:
                    self._note_auto_error(login_id, day, MAX_AUTO_ATTEMPTS)
                elif result.get('state') == 'failed':
                    self._note_auto_error(login_id, day, count + 1)
                else:
                    self._note_auto_error(login_id, day, 0)
            except SeedError as error:
                self.warning = clean_message(error)
                self._note_auto_error(login_id, day,
                                      count + 1 if error.code in RETRYABLE_CODES else MAX_AUTO_ATTEMPTS)
