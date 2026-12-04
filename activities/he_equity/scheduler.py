"""Weekly Hebei evaluator benefit scheduler.

The activity roster is the shared workspace account pool.  Hebei's H5 uses a
separate login realm, so each pooled account binds its own captured Cookie once;
the binding is stored in the encrypted activity storage and never exposed by
the status API.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import HeEquityClient, HeEquityError, mask_phone, parse_cookie_lines

SCOPE = 'he-equity'
FEATURE = 'he-equity'
DEFAULT_SETTINGS = {'enabled': True, 'times': ['00:00', '10:00', '15:00'], 'lead_seconds': 40}
MAX_TIMES = 6
LATE_WINDOW = timedelta(hours=3)
RETRY_WINDOW = timedelta(minutes=10)
MAX_SLOT_ATTEMPTS = 3


class HeEquityScheduler:
    def __init__(self, accounts=None, *, automation=None, storage=None, client_factory=HeEquityClient,
                 now=None, wait=None, pause=None):
        self.accounts = accounts or (lambda: [])
        self.automation = automation
        self.storage = storage
        self.client_factory = client_factory
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.pause = pause or (lambda seconds: Event().wait(seconds))
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running, self.pending, self.batch_running = set(), set(), False
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'bindings': {}, 'records': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict):
                        raise LoginStorageError('河北周三权益日数据格式无效，已保留原数据库。')
                    if 'bindings' not in saved and isinstance(saved.get('accounts'), dict):
                        saved = self._migrate_legacy(saved)
                    if any(not isinstance(saved.get(key), dict)
                           for key in ('settings', 'bindings', 'records')):
                        raise LoginStorageError('河北周三权益日数据格式无效，已保留原数据库。')
                    self.data = saved
            except LoginStorageError as error:
                self.load_error = str(error)

    def _migrate_legacy(self, saved):
        """Map the first standalone-cookie schema onto shared account ids."""
        pool = {item.get('phone_masked'): item.get('id') for item in self._pool()
                if item.get('phone_masked') and item.get('id')}
        bindings = {}
        for phone, item in (saved.get('accounts') or {}).items():
            if not isinstance(item, dict):
                continue
            account_id = pool.get(mask_phone(phone))
            if account_id:
                bindings[account_id] = {
                    'phone': phone,
                    'session_token': item.get('session_token', ''),
                    'sms_cookie': item.get('sms_cookie', ''),
                    'updated_at': item.get('updated_at', ''),
                }
        return {'settings': saved.get('settings') or dict(DEFAULT_SETTINGS),
                'bindings': bindings, 'records': saved.get('records') or {}}

    def _commit(self, changed):
        if self.storage is not None:
            self.storage.save_activity_data(SCOPE, changed)
        self.data = changed

    @staticmethod
    def _clock(value):
        if not isinstance(value, str):
            return None
        parts = value.strip().split(':')
        if len(parts) not in (2, 3):
            return None
        try:
            hour, minute = int(parts[0]), int(parts[1])
        except (TypeError, ValueError):
            return None
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
        return hour, minute

    @classmethod
    def _clock_text(cls, value):
        clock = cls._clock(value)
        return '%02d:%02d' % clock if clock else None

    def update_settings(self, payload):
        payload = payload if isinstance(payload, dict) else {}
        enabled, times = payload.get('enabled'), payload.get('times')
        lead = payload.get('lead_seconds', self.data['settings'].get('lead_seconds', 40))
        if type(enabled) is not bool:
            raise HeEquityError('请选择是否开启自动领取。', 'INVALID_SETTINGS', 400)
        if not isinstance(times, list) or not 1 <= len(times) <= MAX_TIMES:
            raise HeEquityError('请设置 1-%s 个领取时间。' % MAX_TIMES, 'INVALID_SETTINGS', 400)
        if type(lead) is not int or not 5 <= lead <= 120:
            raise HeEquityError('提前准备时间需要 5-120 秒。', 'INVALID_SETTINGS', 400)
        normalized = []
        for item in times:
            text = self._clock_text(item)
            if text is None:
                raise HeEquityError('领取时间格式应为 HH:MM。', 'INVALID_SETTINGS', 400)
            if text not in normalized:
                normalized.append(text)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'times': sorted(normalized), 'lead_seconds': lead}
            self._commit(changed)
        return {'message': '设置已保存，周三按所选时间自动领取。', 'settings': dict(self.data['settings'])}

    def _pool(self):
        try:
            return list(self.accounts())
        except (TypeError, AttributeError):
            return []

    def _account(self, login_id):
        return next((item for item in self._pool() if item.get('id') == login_id), None)

    def import_accounts(self, raw, login_id=None):
        if not isinstance(raw, str) or not raw.strip():
            raise HeEquityError('请粘贴河北移动 Cookie。', 'INVALID_ACCOUNTS', 400)
        if len(raw) > 20000:
            raise HeEquityError('粘贴内容过长，请分批导入。', 'INVALID_ACCOUNTS', 400)
        parsed, errors = parse_cookie_lines(raw)
        if not parsed:
            detail = '；'.join('第 %s 行缺少 %s' % (line, ', '.join(missing)) for line, missing in errors)
            raise HeEquityError('没有找到有效账号。' + (' ' + detail if detail else ''), 'INVALID_ACCOUNTS', 400)
        pool = self._pool()
        by_mask = {}
        for account in pool:
            if account.get('phone_masked'):
                by_mask.setdefault(account['phone_masked'], account)
        matched, unmatched = [], []
        if login_id:
            if len(parsed) != 1:
                raise HeEquityError('请选择一个共享账号并粘贴对应的 Cookie。', 'INVALID_ACCOUNTS', 400)
            target = next((account for account in pool if account.get('id') == login_id), None)
            if target is None:
                raise HeEquityError('请选择共享账号池中的账号。', 'ACCOUNT_REQUIRED', 400)
            info = parsed[0]
            if target.get('phone_masked') and target['phone_masked'] != mask_phone(info['phone']):
                raise HeEquityError('Cookie 中的手机号与所选账号不一致。', 'INVALID_ACCOUNTS', 400)
            matched.append((target['id'], info))
        else:
            for info in parsed:
                target = by_mask.get(mask_phone(info['phone']))
                if target is None:
                    unmatched.append(mask_phone(info['phone']))
                else:
                    matched.append((target['id'], info))
        if not matched:
            raise HeEquityError(
                '账号池中没有匹配的手机号：%s。请先在账号管理登录这些账号，或在绑定窗口直接选择账号。'
                % '、'.join(unmatched), 'ACCOUNT_REQUIRED', 400)
        now = self.now().isoformat()
        with self.lock:
            changed = deepcopy(self.data)
            for account_id, info in matched:
                changed['bindings'][account_id] = {
                    'phone': info['phone'],
                    'session_token': info['session_token'],
                    'sms_cookie': info['sms_cookie'],
                    'updated_at': now,
                }
                changed['records'].setdefault(account_id, {}).pop(self.now().date().isoformat(), None)
            self._commit(changed)
        warning = ''
        if errors:
            warning = '已跳过 %s 行不完整内容（%s）。' % (
                len(errors), '；'.join('第 %s 行' % line for line, _ in errors))
        if unmatched:
            warning = (warning + ' ' if warning else '') + '账号池中未找到：%s。' % '、'.join(unmatched)
        return {'message': '已为 %s 个共享账号绑定河北 Cookie。' % len(matched),
                'warning': warning, 'accounts': len(matched)}

    def unbind(self, login_id):
        with self.lock:
            if login_id not in self.data['bindings']:
                raise HeEquityError('该账号还没有绑定河北 Cookie。', 'NOT_FOUND', 404)
            changed = deepcopy(self.data)
            changed['bindings'].pop(login_id, None)
            changed['records'].pop(login_id, None)
            self._commit(changed)
        return {'message': '已解除河北 Cookie 绑定，账号池账号不受影响。'}

    def _day_record(self, login_id, day):
        return (self.data['records'].get(login_id) or {}).get(day) or {}

    @staticmethod
    def _day_state(record):
        slots = record.get('slots') if isinstance(record, dict) else None
        if isinstance(slots, dict):
            for item in slots.values():
                if isinstance(item, dict) and item.get('state') in ('success', 'claimed'):
                    return 'claimed'
        return record.get('state') or 'pending'

    def run(self, login_id, *, manual=False, slot=None, target_at=None, day=None):
        with self.lock:
            account = self._account(login_id)
            if account is None:
                raise HeEquityError('请选择共享账号池中的账号。', 'APP_LOGIN_REQUIRED', 401)
            binding = self.data['bindings'].get(login_id)
            if not binding:
                raise HeEquityError('请先为该账号绑定河北移动 Cookie。', 'COOKIE_REQUIRED', 400)
            if login_id in self.running:
                return {'state': 'running', 'message': '该账号正在执行，请稍候。'}
            self.running.add(login_id)
        result = {'state': 'failed', 'message': '执行失败'}
        try:
            client = self.client_factory(binding['phone'], binding['session_token'], binding['sms_cookie'])
            result = self._timed_run(client, target_at) if target_at is not None else client.run()
            if not isinstance(result, dict):
                result = {'state': 'failed', 'message': '河北移动返回格式异常'}
            result.setdefault('state', 'failed')
            result.setdefault('message', '')
        except HeEquityError as error:
            result = {'state': 'login_required' if error.code == 'AUTH_EXPIRED' else 'failed',
                      'message': str(error), 'uncertain': error.uncertain}
        finally:
            with self.lock:
                self.running.discard(login_id)
        day = day or self.now().date().isoformat()
        slot_key = slot or ('manual-%s' % self.now().strftime('%H%M%S'))
        with self.lock:
            changed = deepcopy(self.data)
            days = changed['records'].setdefault(login_id, {})
            record = days.setdefault(day, {'slots': {}, 'state': 'pending', 'message': '', 'updated': ''})
            slots = record.setdefault('slots', {})
            previous = slots.get(slot_key) if isinstance(slots.get(slot_key), dict) else {}
            item = {**previous, **{key: value for key, value in result.items() if key != 'attempts'}}
            item['attempts'] = int(previous.get('attempts') or 0) + 1
            item['updated'] = self.now().isoformat()
            slots[slot_key] = item
            record['updated'] = item['updated']
            if result['state'] in ('success', 'claimed'):
                record['state'], record['message'] = result['state'], result['message']
            elif self._day_state(record) == 'pending':
                record['state'], record['message'] = result['state'], result['message']
            binding = changed['bindings'].get(login_id)
            if binding is not None and result.get('level'):
                binding['level'], binding['amount'] = result.get('level'), result.get('amount')
            for old in sorted(days)[:-60]:
                days.pop(old, None)
            self._commit(changed)
        return {**result, 'phone_masked': account.get('phone_masked', ''), 'slot': slot_key}

    def _timed_run(self, client, target_at):
        prepared = client.prepare()
        while True:
            now = self.now()
            if prepared.get('ready'):
                delay = (target_at - now).total_seconds()
                if delay > 0:
                    self.wait(delay)
                result = client.claim_ready(prepared)
                if (result.get('state') == 'not_started'
                        and self.now() <= target_at + timedelta(seconds=5)):
                    prepared = client.evaluate_page()
                    if prepared.get('ready'):
                        result = client.claim_ready(prepared)
                return result
            if prepared.get('state') == 'not_started':
                if now < target_at - timedelta(seconds=1):
                    self.wait(max(0.2, (target_at - now).total_seconds() - 1))
                elif now <= target_at + timedelta(seconds=5):
                    self.wait(0.3)
                else:
                    return prepared
                prepared = client.evaluate_page()
                continue
            return prepared

    def run_all(self, *, manual=True):
        with self.lock:
            if self.batch_running:
                return {'message': '正在批量领取，请稍候。', 'started': False}
            ids = [item['id'] for item in self._pool()
                   if item.get('id') in self.data['bindings']]
            if not ids:
                raise HeEquityError('请先为账号池账号绑定河北移动 Cookie。', 'COOKIE_REQUIRED', 400)
            self.batch_running = True
        Thread(target=self._run_batch, args=(ids, manual), daemon=True,
               name='he-equity-batch').start()
        return {'message': '已开始为 %s 个账号领取，稍后刷新查看结果。' % len(ids), 'started': True}

    def _run_batch(self, ids, manual):
        try:
            for index, login_id in enumerate(ids):
                if self.quit.is_set():
                    break
                try:
                    self.run(login_id, manual=manual)
                except HeEquityError:
                    pass
                if index < len(ids) - 1:
                    self.pause(1.5)
        finally:
            with self.lock:
                self.batch_running = False

    def tick(self):
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        now = self.now()
        settings = self.data['settings']
        if not settings.get('enabled'):
            return
        lead = int(settings.get('lead_seconds') or 40)
        due = []
        for offset in (0, 1):
            date = (now + timedelta(days=offset)).date()
            if date.weekday() != 2:
                continue
            for text in settings.get('times') or []:
                clock = self._clock(text)
                if clock is None:
                    continue
                start = datetime.combine(date, datetime.min.time(), tzinfo=SHANGHAI).replace(
                    hour=clock[0], minute=clock[1])
                if offset == 1 and now > start:
                    continue
                if start - timedelta(seconds=lead) <= now <= start + LATE_WINDOW:
                    due.append((start, self._clock_text(text)))
        if not due:
            return
        slot_start, slot = max(due)
        record_day = slot_start.date().isoformat()
        with self.lock:
            accounts = self._pool()
            bindings = set(self.data['bindings'])
        for account in accounts:
            login_id = account.get('id')
            if not login_id or login_id not in bindings:
                continue
            if account.get('status') != 'active':
                continue
            if self.automation is not None and not self.automation.enabled(FEATURE, login_id):
                continue
            record = self._day_record(login_id, record_day)
            if self._day_state(record) == 'claimed':
                continue
            previous = (record.get('slots') or {}).get(slot) or {}
            attempts = int(previous.get('attempts') or 0)
            if attempts and not (previous.get('state') in ('not_started', 'failed')
                                 and attempts < MAX_SLOT_ATTEMPTS
                                 and now <= slot_start + RETRY_WINDOW):
                continue
            key = (login_id, record_day, slot)
            with self.lock:
                if key in self.pending:
                    continue
                self.pending.add(key)
            if now < slot_start:
                Thread(target=self._run_timed, args=(login_id, slot, slot_start, record_day, key),
                       daemon=True, name='he-equity-slot').start()
            else:
                try:
                    self.run(login_id, slot=slot, target_at=slot_start, day=record_day)
                except HeEquityError as error:
                    self.warning = str(error)
                finally:
                    with self.lock:
                        self.pending.discard(key)

    def _run_timed(self, login_id, slot, slot_start, record_day, key):
        try:
            self.run(login_id, slot=slot, target_at=slot_start, day=record_day)
        except HeEquityError as error:
            self.warning = str(error)
        finally:
            with self.lock:
                self.pending.discard(key)


    def metadata(self):
        now = self.now()
        return {'title': '河北周三权益日', 'active': True, 'server_time': now.isoformat(),
                'rules_text': '河北移动服务评价官每周三可领话费券：白银 5 元、黄金 10 元、钻石 20 元。'
                              '官方场次为凌晨 00:00、上午 10:00、下午 15:00，券量有限、先到先得。'}

    def status(self):
        now = self.now()
        day = now.date().isoformat()
        rows = []
        bindings = self.data['bindings']
        for account in self._pool():
            login_id = account.get('id')
            binding = bindings.get(login_id) or {}
            record = self._day_record(login_id, day)
            slots = record.get('slots') if isinstance(record.get('slots'), dict) else {}
            rows.append({
                'id': login_id,
                'name': account.get('name') or '',
                'phone_masked': account.get('phone_masked') or '',
                'status': account.get('status') or '',
                'bound': bool(binding),
                'auto_enabled': (self.automation.enabled(FEATURE, login_id)
                                 if self.automation is not None else True),
                'level': binding.get('level') or '',
                'amount': binding.get('amount'),
                'state': 'unbound' if not binding else self._day_state(record),
                'message': record.get('message') if binding else '未绑定河北移动 Cookie',
                'updated': record.get('updated') or binding.get('updated_at') or '',
                'running': login_id in self.running,
                'has_credentials': bool(binding.get('session_token') and binding.get('sms_cookie')),
                'slots': [{'time': key, **(value or {})} for key, value in sorted(slots.items())],
            })
        return {'settings': dict(self.data['settings']), 'accounts': rows,
                'server_time': now.isoformat(), 'warning': self.warning or self.load_error,
                'batch_running': self.batch_running, 'today': day,
                'is_wednesday': now.weekday() == 2, 'date_text': now.strftime('%Y-%m-%d')}

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            changed = deepcopy(self.data)
            changed['bindings'].pop(login_id, None)
            changed['records'].pop(login_id, None)
            self._commit(changed)

    def start(self):
        if self.thread is None:
            self.thread = Thread(target=self._loop, daemon=True, name='he-equity-clock')
            self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            try:
                self.tick()
            except (HeEquityError, LoginStorageError) as error:
                self.warning = str(error)
            self.wait(5)

    def shutdown(self, wait=True):
        self.quit.set()
        if self.thread is not None:
            self.thread.join(timeout=1 if wait else 0)
