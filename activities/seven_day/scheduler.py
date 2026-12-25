"""本期「七日打卡分百万（含天天来夺宝）」调度：只读查官方进度 → 满足条件才提交 → 提交后回查官方确认。

写路径只有一条：activities/prize/clockIn（Wheel 信封）。提交前先落 pending 记录，
提交后一律用 consecutiveClockInQuery + activityOrderListNew 回查官方确认；
结果不确定（网络中断 / 非预期返回 / 回查未确认）只记录、不重放。
天天来夺宝抽奖与分享任务的写接口本期未实测，调度器不提交，只展示官方进度。
"""
from copy import deepcopy
from datetime import datetime, timedelta
import logging
import re
from threading import Event, RLock, Thread
import time

from recharge.cmcc import SHANGHAI
from workspace.accounts.pool import accounts_load_error
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import bind_regular_executor, feature_running, shutdown_regular_executor
from .client import DEFAULT_CAMPAIGN, SevenDayClient, SevenDayError, campaign_config

DEFAULT_SETTINGS = {'signin_enabled': True, 'signin_time': '00:01',
                    'retry_interval_minutes': 5, 'max_attempts': 5}
HISTORY_RETENTION_DAYS = 180
_DAY_KEY = re.compile(r'\d{4}-\d{2}-\d{2}')
_PROTECTED_STATES = frozenset({'running', 'submitted', 'unknown', 'uncertain', 'payment_required'})
# 本期未接通的写能力：页面只展示，不提供提交入口。
CAPABILITIES = {'signin': True, 'draw': False, 'share': False, 'sms_claim': False}
NOT_CONNECTED_MESSAGE = '天天来夺宝抽奖与分享任务的写接口本期未接通，页面仅展示官方进度'


def _is_protected_record(record):
    if not isinstance(record, dict):
        return True
    if record.get('uncertain') or record.get('state') in _PROTECTED_STATES:
        return True
    if (record.get('submitted') and not record.get('confirmed')
            and record.get('state') not in ('failed', 'success')
            and not (record.get('code') and record.get('uncertain') is False)):
        return True
    return False


def _block_reason(kind, observation):
    """写操作前的只读闸门：返回非空字符串即不提交。"""
    if not observation.get('eligible'):
        return '官方未返回成长值信息，暂无法参与活动'
    if kind == 'signin':
        if observation.get('checked_today'):
            return '今日已打卡'
        if observation.get('completed'):
            return '本期连续打卡已完成'
        if observation.get('sold_out'):
            return '三个节点红包均已售罄'
        return ''
    if kind == 'draw':
        if int(observation.get('chances') or 0) <= 0:
            return '今日夺宝次数为 0'
        return NOT_CONNECTED_MESSAGE
    return '不支持的操作'


class SevenDayScheduler:
    def __init__(self, credentials, accounts, *, storage=None, client_factory=SevenDayClient,
                 now=None, executor=None, config_loader=campaign_config):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory, self.config_loader = client_factory, config_loader
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock, self.quit, self.wake = RLock(), Event(), Event()
        self.executor, self._owns_executor = bind_regular_executor(
            executor, max_workers=8, thread_name_prefix='seven-day',
        )
        self.thread = None
        self.running, self.pending, self.due, self.revisions = set(), {}, {}, {}
        self.config_due = 0
        self.restored = set()
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'observations': {}, 'records': {},
                     'campaign': dict(DEFAULT_CAMPAIGN)}
        if storage is not None:
            try:
                saved = storage.load_seven_day_data()
                if saved is not None:
                    if not isinstance(saved, dict) or any(not isinstance(saved.get(k), dict) for k in self.data):
                        raise LoginStorageError('七日活动数据格式无效，已保留原数据库。')
                    self.data = saved
            except LoginStorageError as error:
                self.warning = self.load_error = str(error)
        for key, value in DEFAULT_SETTINGS.items():
            self.data['settings'].setdefault(key, value)
        self.data.setdefault('attempts', {})

    def _prune_history(self, data):
        cutoff = (self.now().date() - timedelta(days=HISTORY_RETENTION_DAYS)).isoformat()
        records = data.get('records')
        if isinstance(records, dict):
            for login_id in list(records):
                days = records[login_id]
                if not isinstance(days, dict):
                    continue
                kept_days = {}
                for day, day_records in days.items():
                    if not (_DAY_KEY.fullmatch(str(day)) and str(day) < cutoff) or not isinstance(day_records, dict):
                        kept_days[day] = day_records
                        continue
                    kept_kinds = {kind: rec for kind, rec in day_records.items() if _is_protected_record(rec)}
                    if kept_kinds:
                        kept_days[day] = kept_kinds
                if kept_days:
                    records[login_id] = kept_days
                else:
                    records.pop(login_id, None)
        attempts = data.get('attempts')
        if isinstance(attempts, dict):
            for login_id in list(attempts):
                days = attempts[login_id]
                if not isinstance(days, dict):
                    continue
                kept_attempts = {
                    day: attempt for day, attempt in days.items()
                    if not (_DAY_KEY.fullmatch(str(day)) and str(day) < cutoff)
                    or not isinstance(attempt, dict)
                    or attempt.get('state') in _PROTECTED_STATES
                    or bool(attempt.get('uncertain'))
                    or bool(attempt.get('submitted'))
                }
                if kept_attempts:
                    attempts[login_id] = kept_attempts
                else:
                    attempts.pop(login_id, None)

    def _commit(self, data):
        if self.load_error:
            raise SevenDayError(self.load_error, 'STORAGE_ERROR', 503)
        self._prune_history(data)
        if self.storage is not None:
            self.storage.save_seven_day_data(data)
        self.data = data

    def metadata(self):
        with self.lock:
            value = deepcopy(self.data['campaign'])
        now = self.now()
        end = datetime.fromisoformat(value['end_at'])
        start = datetime.fromisoformat(value['start_at'])
        end_reason = 'time_expired' if now >= end else None
        ended = end_reason is not None
        return {**value, 'active': start <= now < end and not ended, 'ended': ended,
                'end_reason': end_reason, 'server_time': now.isoformat(),
                'capabilities': dict(CAPABILITIES)}

    def _available(self):
        campaign = self.metadata()
        if not campaign['active']:
            raise SevenDayError('活动已结束' if campaign['ended'] else '活动尚未开始', 'ACTIVITY_CLOSED', 409)

    def update_settings(self, payload):
        settings = {key: payload.get(key, self.data['settings'][key]) for key in DEFAULT_SETTINGS}
        if (not isinstance(settings['signin_enabled'], bool)
                or not isinstance(settings['signin_time'], str)
                or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', settings['signin_time'])
                or isinstance(settings['retry_interval_minutes'], bool) or not isinstance(settings['retry_interval_minutes'], int)
                or not 1 <= settings['retry_interval_minutes'] <= 1440
                or isinstance(settings['max_attempts'], bool) or not isinstance(settings['max_attempts'], int)
                or not 1 <= settings['max_attempts'] <= 100):
            raise SevenDayError('请填写有效时间；失败间隔1–1440分钟、每日最多1–100次（含首次）', 'INVALID_SETTINGS', 400)
        with self.lock:
            updated = deepcopy(self.data)
            updated['settings'] = settings
            self._commit(updated)
            self.due.clear()
        self.wake.set()
        return {'message': '自动设置已保存，所有有效账号统一使用', 'settings': settings}

    def _account(self, login_id):
        account = next((a for a in self.accounts() if a['id'] == login_id), None)
        if account is None or account['status'] != 'active':
            raise SevenDayError('请先恢复该共享账号的登录', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _expire_pending(self):
        for key, pending in list(self.pending.items()):
            if pending['expires'] <= time.monotonic() and key not in self.running:
                self.pending.pop(key)['client'].close()

    def busy_login(self, login_id):
        with self.lock:
            self._expire_pending()
            return login_id in self.running or login_id in self.pending

    def forget(self, login_id):
        with self.lock:
            if self.busy_login(login_id):
                raise SevenDayError('该账号正在执行，请完成后退出。', 'ACCOUNT_BUSY', 409)
            updated = deepcopy(self.data)
            updated['observations'].pop(login_id, None)
            updated['records'].pop(login_id, None)
            updated['attempts'].pop(login_id, None)
            self._commit(updated)
            self.due.pop(login_id, None)
            self.revisions.pop(login_id, None)
            self.restored.discard(login_id)

    def _record(self, login_id, kind, **fields):
        with self.lock:
            updated = deepcopy(self.data)
            date = self.now().date().isoformat()
            record = updated['records'].setdefault(login_id, {}).setdefault(date, {}).setdefault(kind, {})
            if fields.get('confirmed'):
                record.pop('code', None)
                record.pop('uncertain', None)
            record.update(fields, at=self.now().isoformat())
            self._commit(updated)

    def _submission(self, login_id, kind, message):
        self._available()
        if self.quit.is_set() or not feature_running():
            raise SevenDayError('自动任务已停止，本次没有提交', 'STOPPED', 409)
        self._record(login_id, kind, submitted=True, message=message)

    def _observe(self, login_id, observation, *, manual=False):
        with self.lock:
            updated = deepcopy(self.data)
            updated['observations'][login_id] = {**observation, 'updated_at': self.now().isoformat()}
            today = self.now().date().isoformat()
            check = updated['records'].get(login_id, {}).get(observation['date'], {}).get('check')
            if check and check.get('code'):
                check.pop('code', None)
                check.pop('uncertain', None)
                check.update(confirmed=True, message='已查询官方最新进度', at=self.now().isoformat())
            if observation['checked_today'] and observation['date'] == today:
                sign = updated['records'].get(login_id, {}).get(today, {}).get('signin')
                if sign and not sign.get('confirmed'):
                    sign.pop('code', None)
                    sign.pop('uncertain', None)
                    sign.update(confirmed=True, message='官方已确认今日打卡', at=self.now().isoformat())
            self._commit(updated)

    def _uncertain_signin_today(self, login_id, now):
        with self.lock:
            record = self.data['records'].get(login_id, {}).get(now.date().isoformat(), {}).get('signin', {})
            return bool(record.get('uncertain') and not record.get('confirmed'))

    def _retry_due(self, login_id, now):
        """自动调度的唯一闸门：状态、失败次数与重试间隔都取自本地持久记录。"""
        day = now.date().isoformat()
        attempt = self.data['attempts'].get(login_id, {}).get(day, {})
        check = self.data['records'].get(login_id, {}).get(day, {}).get('check', {})
        if (check.get('code') == 'INELIGIBLE' or attempt.get('state') == 'ineligible'
                or attempt.get('failed_attempts', 0) >= self.data['settings']['max_attempts']):
            return (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        if attempt.get('state') in ('running', 'failed'):
            return datetime.fromisoformat(attempt.get('finished_at') or attempt['started_at']) + timedelta(
                minutes=self.data['settings']['retry_interval_minutes'])
        return None

    def _done_today(self, login_id, now):
        observation = self.data['observations'].get(login_id, {})
        return (observation.get('date') == now.date().isoformat()
                and (not self.data['settings']['signin_enabled']
                     or observation.get('checked_today') or observation.get('completed')
                     or observation.get('sold_out')))

    def login_restored(self, login_id):
        with self.lock:
            self.restored.add(login_id)
        self.wake.set()

    def failure_count(self):
        now, accounts = self.now(), self.accounts()
        day = now.date().isoformat()
        with self.lock:
            count = 0
            for account in accounts:
                login_id = account['id']
                records = self.data['records'].get(login_id, {}).get(day, {})
                attempt = self.data['attempts'].get(login_id, {}).get(day, {})
                observed = self.data['observations'].get(login_id, {})
                errors = [record for kind, record in records.items()
                          if (record.get('code') or record.get('uncertain'))
                          and not (kind == 'signin' and observed.get('date') == day and observed.get('checked_today'))]
                if self._done_today(login_id, now) and not errors:
                    continue
                count += bool(account['status'] == 'login_required' or errors
                              or attempt.get('state') in ('failed', 'ineligible'))
            return count

    def status(self):
        campaign = self.metadata()
        with self.lock:
            self._expire_pending()
            settings = deepcopy(self.data['settings'])
            rows = []
            now = self.now()
            today_key = now.date().isoformat()
            for account in self.accounts():
                login_id = account['id']
                observation = deepcopy(self.data['observations'].get(login_id, {}))
                if observation and observation.get('date') != today_key:
                    observation.update(checked_today=False, chances=None)
                records = self.data['records'].get(login_id, {})
                entries = [r for values in records.values() for r in values.values()]
                last = max(entries, key=lambda r: r.get('at', ''), default={})
                check = records.get(today_key, {}).get('check', {})
                attempt = self.data['attempts'].get(login_id, {}).get(today_key, {})
                failed_attempts = attempt.get('failed_attempts', 0)
                done = self._done_today(login_id, now)
                exhausted = failed_attempts >= settings['max_attempts'] and not done
                due = self.due.get(login_id, now)
                retry_due = self._retry_due(login_id, now)
                if retry_due:
                    due = max(due, retry_due)
                block = _block_reason('signin', observation) if observation else '尚未查询官方进度'
                hour, minute = map(int, settings['signin_time'].split(':'))
                at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                rows.append({**account, 'running': login_id in self.running,
                             'observation': observation, 'last_run': last.get('at'),
                             'failed_attempts': failed_attempts, 'max_attempts': settings['max_attempts'],
                             'retry_exhausted': exhausted,
                             'activity_login_required': not done and check.get('code') == 'ACTIVITY_LOGIN_REQUIRED',
                             'retry_message': '' if done else
                                f"今日失败已达 {settings['max_attempts']} 次，明日再检查" if exhausted else
                                f"今日失败 {failed_attempts}/{settings['max_attempts']} 次，间隔 {settings['retry_interval_minutes']} 分钟再试"
                                if failed_attempts and attempt.get('state') == 'failed' else '',
                             'message': last.get('message', observation.get('message', '等待自动检查')),
                             'can_signin': bool(observation) and not block and not self._uncertain_signin_today(login_id, now),
                             'signin_block': block,
                             'draw_block': _block_reason('draw', observation) if observation else '尚未查询官方进度',
                             'next_run': max(at, due).isoformat()
                                if campaign['active'] and account['status'] == 'active'
                                and settings['signin_enabled'] and login_id not in self.pending else None})
            return {'campaign': campaign, 'settings': settings, 'accounts': rows, 'warning': self.warning,
                    'capabilities': dict(CAPABILITIES)}

    def history(self, login_id):
        with self.lock:
            return deepcopy(self.data['records'].get(login_id, {}))

    def run(self, login_id, kind='refresh', *, target=None):
        if kind in ('draw', 'prewarm'):
            raise SevenDayError(NOT_CONNECTED_MESSAGE, 'NOT_CONNECTED', 409)
        if kind not in ('signin', 'refresh', 'automatic', 'restored'):
            raise SevenDayError('请选择打卡或刷新', 'INVALID_KIND', 400)
        self._available()
        self._account(login_id)
        with self.lock:
            self._expire_pending()
            if login_id in self.running or login_id in self.pending:
                raise SevenDayError('该账号正在执行', 'ACCOUNT_BUSY', 409)
            attempt_day = None
            if kind in ('automatic', 'restored'):
                now = self.now()
                planned = target or now
                if self._done_today(login_id, planned):
                    return {'message': '今日任务已完成，无需重复获取活动凭据'}
                retry_due = self._retry_due(login_id, planned)
                if retry_due and now < retry_due:
                    return {'message': '当前处于自动重试等待或今日停止期，不会重复安排'}
                attempt_day = planned.date().isoformat()
                updated = deepcopy(self.data)
                attempt = updated['attempts'].setdefault(login_id, {}).setdefault(attempt_day, {})
                attempt.update(failed_attempts=attempt.get('failed_attempts', 0) + 1,
                               state='running', started_at=now.isoformat())
                attempt.pop('finished_at', None)
                self._commit(updated)
            self.running.add(login_id)
        try:
            self.executor.submit(self._work, login_id, kind, target, attempt_day)
        except RuntimeError:
            with self.lock:
                self.running.discard(login_id)
            raise
        self.wake.set()
        return {'message': '已加入执行队列'}

    def _work(self, login_id, kind, target=None, attempt_day=None):
        client = None
        failed, failure_code = False, ''
        try:
            if self.quit.is_set() or not feature_running():
                return
            client = self.client_factory(lambda: self.credentials(login_id))
            self._available()
            client.connect()
            # 1) 只读查官方进度
            observation = client.inspect(self.now())
            self._observe(login_id, observation, manual=kind == 'refresh')
            if kind == 'refresh':
                self._record(login_id, 'refresh', message='已更新官方打卡进度')
                return
            settings = dict(self.data['settings'])
            clock = self.now().strftime('%H:%M')
            do_signin = kind == 'signin' or (kind in ('automatic', 'restored')
                                             and settings['signin_enabled'] and clock >= settings['signin_time'])
            # 2) 满足条件才提交；今日已打卡 / 已完成 / 售罄 / 次数 0 一律不提交
            reason = _block_reason('signin', observation)
            if do_signin and reason:
                self._record(login_id, 'signin', message='未提交：' + reason)
            elif do_signin and self._uncertain_signin_today(login_id, self.now()):
                self._record(login_id, 'signin', message='上次打卡结果待核实，本次不重放')
            elif do_signin:
                try:
                    # 3) 提交前落 pending；4) 提交后回查官方确认
                    result = client.clock_in(lambda: self._submission(login_id, 'signin', '打卡已提交，正在核实官方结果'))
                    observation = client.inspect(self.now())
                    self._observe(login_id, observation)
                    if observation['checked_today']:
                        self._record(login_id, 'signin', confirmed=True, code=result['code'], message='今日已打卡')
                    else:
                        self._record(login_id, 'signin', submitted=True, uncertain=True, code=result['code'],
                                     message='官方尚未确认今日打卡，结果待核实，未自动重放')
                except SevenDayError as error:
                    failure_code = error.code
                    self._record(login_id, 'signin', message=str(error), code=error.code, uncertain=error.uncertain)
            failed = do_signin and not (observation['checked_today'] or observation['completed']
                                       or observation['sold_out'])
        except SevenDayError as error:
            failed, failure_code = True, error.code
            self._record(login_id, 'check', message=str(error), code=getattr(error, 'code', 'STORAGE_ERROR'),
                         uncertain=getattr(error, 'uncertain', False))
        except LoginStorageError as error:
            failed = True
            self.warning = str(error)
        finally:
            try:
                if client is not None:
                    client.close()
            finally:
                with self.lock:
                    try:
                        if attempt_day is not None:
                            updated = deepcopy(self.data)
                            attempt = updated['attempts'].get(login_id, {}).get(attempt_day)
                            if attempt is not None:
                                attempt.update(state='ineligible' if failed and failure_code == 'INELIGIBLE'
                                               else 'failed' if failed else 'success',
                                               finished_at=self.now().isoformat())
                                if not failed and attempt.get('failed_attempts', 0) > 0:
                                    attempt['failed_attempts'] -= 1
                                self._commit(updated)
                    finally:
                        self.running.discard(login_id)
                        self.due[login_id] = self.now() + timedelta(minutes=self.data['settings']['retry_interval_minutes'])
                self.wake.set()

    def send_sms(self, login_id):
        raise SevenDayError('本期节点红包在打卡时自动下发到「我的卡券」，无需短信领取', 'NOT_APPLICABLE', 409)

    def claim(self, login_id, code):
        raise SevenDayError('本期节点红包在打卡时自动下发到「我的卡券」，无需短信领取', 'NOT_APPLICABLE', 409)

    def tick(self):
        now = self.now()
        if accounts_load_error(self.accounts):
            return
        # 本地持久 campaign 可能仍是上一期：先按官方 CDN 刷新时间闸门，再判断本期是否已结束。
        if time.monotonic() >= self.config_due:
            self.config_due = time.monotonic() + 300
            try:
                config = self.config_loader()
                with self.lock:
                    updated = deepcopy(self.data)
                    updated['campaign'].update(config)
                    self._commit(updated)
                    self.warning = ''
            except (SevenDayError, LoginStorageError) as error:
                self.warning = str(error)
        if not self.metadata()['active']:
            return
        accounts = self.accounts()
        known = {a['id'] for a in accounts}
        with self.lock:
            stale = set(self.data['observations']) - known
        for login_id in stale:
            with self.lock:
                if not self.busy_login(login_id):
                    self.forget(login_id)
        settings = self.data['settings']
        for account in accounts:
            login_id = account['id']
            if account['status'] != 'active' or self.busy_login(login_id):
                continue
            with self.lock:
                restored = login_id in self.restored
                self.restored.discard(login_id)
            if restored and not self._done_today(login_id, now):
                self.run(login_id, 'restored')
                continue
            retry_due = self._retry_due(login_id, now)
            if retry_due and now < retry_due:
                continue
            if now < self.due.get(login_id, now):
                continue
            self.revisions[login_id] = account.get('credential_revision')
            observation = self.data['observations'].get(login_id, {})
            today = observation.get('date') == now.date().isoformat()
            signin_due = (settings['signin_enabled']
                          and now.strftime('%H:%M') >= settings['signin_time']
                          and not (today and (observation.get('checked_today') or observation.get('completed')
                                              or observation.get('sold_out')))
                          and not self._uncertain_signin_today(login_id, now))
            if signin_due:
                self.run(login_id, 'automatic')

    def _idle_interval(self):
        if self.quit.is_set():
            return 0.0
        now = self.now()
        accounts = [] if accounts_load_error(self.accounts) else self.accounts()
        with self.lock:
            campaign = self.data['campaign']
            start = datetime.fromisoformat(campaign['start_at'])
            end = datetime.fromisoformat(campaign['end_at'])
            if now >= end:
                # 已结束：不再提交任何写请求，只按配置刷新周期复查官方是否进入下一期。
                return 300.0
            settings = self.data['settings']
            midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
            # 跨日与打卡时间点临近时保持唤醒：活动开始前也要按官方进度补做核对。
            if 0 <= (midnight - now).total_seconds() <= 60:
                return 0.5
            if settings['signin_enabled']:
                hour, minute = map(int, settings['signin_time'].split(':'))
                signin_at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if 0 < (signin_at - now).total_seconds() <= 45:
                    return 0.5
            if now < start:
                delta = (start - now).total_seconds()
                return 0.5 if delta <= 45 else min(delta, 5.0)
            if self.restored:
                return 0.5
            for account in accounts:
                login_id = account['id']
                if account['status'] != 'active' or login_id in self.running or login_id in self.pending:
                    continue
                if self._done_today(login_id, now):
                    continue
                due = self.due.get(login_id)
                retry_due = self._retry_due(login_id, now)
                if retry_due and (due is None or retry_due > due):
                    due = retry_due
                if due is not None and 0 < (due - now).total_seconds() <= 45:
                    return 0.5
        return 5.0

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = Thread(target=self._loop, daemon=True, name='seven-day-clock')
        self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            self.wake.clear()
            try:
                # 本地持久 campaign 可能仍是上一期：先按官方 CDN 刷新，再判断本期是否已结束。
                self.tick()
                if self.metadata()['ended'] and not self.warning:
                    self.quit.set()
                    break
            except (SevenDayError, LoginStorageError) as error:
                self.warning = str(error)
            except Exception:
                logging.getLogger(__name__).exception('七日活动调度循环异常')
                self.warning = '七日活动后台调度发生异常，请查看日志。'
            if self.quit.is_set():
                break
            self.wake.wait(self._idle_interval())

    def shutdown(self, wait=False):
        self.quit.set()
        self.wake.set()
        if self.thread:
            self.thread.join(timeout=2)
        shutdown_regular_executor(self.executor, owns_executor=self._owns_executor, wait=wait, cancel_futures=True)
        with self.lock:
            pending, self.pending = self.pending, {}
        for value in pending.values():
            value['client'].close()
