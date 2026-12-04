"""Weekly Hebei evaluator benefit scheduler.

Runs on Wednesdays around the three official sessions (00:00 / 10:00 / 15:00).
Credentials come from the activity's own cookie import instead of the shared
CMCC app account pool; they live in the encrypted activity storage.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Event, RLock, Thread

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import HeEquityClient, HeEquityError, mask_phone, parse_cookie_lines

SCOPE = 'he-equity'
DEFAULT_SETTINGS = {'enabled': True, 'times': ['00:05', '10:00', '15:00']}
MAX_TIMES = 6
LATE_WINDOW = timedelta(hours=3)
RETRY_WINDOW = timedelta(minutes=10)
MAX_SLOT_ATTEMPTS = 3


def public_id(phone):
    return sha256(('he-equity:' + str(phone)).encode('utf-8')).hexdigest()[:16]


class HeEquityScheduler:
    def __init__(self, *, storage=None, client_factory=HeEquityClient, now=None, wait=None, pause=None):
        self.storage = storage
        self.client_factory = client_factory
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.wait = wait or Event().wait
        self.pause = pause or (lambda seconds: Event().wait(seconds))
        self.lock, self.quit, self.thread = RLock(), Event(), None
        self.running, self.batch_running = set(), False
        self.warning = self.load_error = ''
        self.data = {'settings': dict(DEFAULT_SETTINGS), 'accounts': {}, 'records': {}}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if (not isinstance(saved, dict)
                            or any(not isinstance(saved.get(key), dict)
                                   for key in ('settings', 'accounts', 'records'))):
                        raise LoginStorageError('河北周三权益日数据格式无效，已保留原数据库。')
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

    @staticmethod
    def _clock_text(value):
        clock = HeEquityScheduler._clock(value)
        return '%02d:%02d' % clock if clock else None

    def update_settings(self, payload):
        payload = payload if isinstance(payload, dict) else {}
        enabled, times = payload.get('enabled'), payload.get('times')
        if type(enabled) is not bool:
            raise HeEquityError('请选择是否开启自动领取。', 'INVALID_SETTINGS', 400)
        if not isinstance(times, list) or not 1 <= len(times) <= MAX_TIMES:
            raise HeEquityError('请设置 1-%s 个领取时间。' % MAX_TIMES, 'INVALID_SETTINGS', 400)
        normalized = []
        for item in times:
            text = self._clock_text(item)
            if text is None:
                raise HeEquityError('领取时间格式应为 HH:MM。', 'INVALID_SETTINGS', 400)
            if text not in normalized:
                normalized.append(text)
        with self.lock:
            changed = deepcopy(self.data)
            changed['settings'] = {'enabled': enabled, 'times': sorted(normalized)}
            self._commit(changed)
        return {'message': '设置已保存，周三按所选时间自动领取。', 'settings': dict(self.data['settings'])}

    def import_accounts(self, raw):
        if not isinstance(raw, str) or not raw.strip():
            raise HeEquityError('请粘贴河北移动 Cookie。', 'INVALID_ACCOUNTS', 400)
        if len(raw) > 20000:
            raise HeEquityError('粘贴内容过长，请分批导入。', 'INVALID_ACCOUNTS', 400)
        accounts, errors = parse_cookie_lines(raw)
        if not accounts:
            detail = '；'.join('第 %s 行缺少 %s' % (line, ', '.join(missing)) for line, missing in errors)
            raise HeEquityError('没有找到有效账号。' + (' ' + detail if detail else ''), 'INVALID_ACCOUNTS', 400)
        now = self.now().isoformat()
        with self.lock:
            changed = deepcopy(self.data)
            for account in accounts:
                changed['accounts'][account['phone']] = {
                    'phone': account['phone'],
                    'session_token': account['session_token'],
                    'sms_cookie': account['sms_cookie'],
                    'updated_at': now,
                }
                # A fresh Cookie should retry today, but keep older history.
                changed['records'].setdefault(account['phone'], {}).pop(self.now().date().isoformat(), None)
            self._commit(changed)
        warning = ''
        if errors:
            warning = '已跳过 %s 行不完整内容（%s）。' % (
                len(errors), '；'.join('第 %s 行' % line for line, _ in errors))
        return {'message': '已保存 %s 个河北移动账号。' % len(accounts), 'warning': warning,
                'accounts': len(accounts)}

    def _resolve(self, account_id):
        if account_id in self.data['accounts']:
            return account_id
        return next((phone for phone in self.data['accounts'] if public_id(phone) == account_id), None)

    def delete_account(self, account_id):
        with self.lock:
            phone = self._resolve(account_id)
            if phone is None:
                raise HeEquityError('找不到该账号。', 'NOT_FOUND', 404)
            changed = deepcopy(self.data)
            changed['accounts'].pop(phone, None)
            changed['records'].pop(phone, None)
            self._commit(changed)
        return {'message': '账号已移除，相关 Cookie 与记录已删除。'}

    def _day_record(self, phone, day):
        return (self.data['records'].get(phone) or {}).get(day) or {}

    @staticmethod
    def _day_state(record):
        slots = record.get('slots') if isinstance(record, dict) else None
        if isinstance(slots, dict):
            for item in slots.values():
                if isinstance(item, dict) and item.get('state') in ('success', 'claimed'):
                    return 'claimed'
        return record.get('state') or 'pending'

    def run(self, account_id, *, manual=False, slot=None):
        with self.lock:
            phone = self._resolve(account_id)
            account = self.data['accounts'].get(phone) if phone else None
            if account is None:
                raise HeEquityError('请先导入河北移动 Cookie。', 'ACCOUNT_REQUIRED', 400)
            if phone in self.running:
                return {'state': 'running', 'message': '该账号正在执行，请稍候。'}
            self.running.add(phone)
        result = {'state': 'failed', 'message': '执行失败'}
        try:
            client = self.client_factory(account['phone'], account['session_token'], account['sms_cookie'])
            result = client.run()
            if not isinstance(result, dict):
                result = {'state': 'failed', 'message': '河北移动返回格式异常'}
            result.setdefault('state', 'failed')
            result.setdefault('message', '')
        except HeEquityError as error:
            result = {'state': 'login_required' if error.code == 'AUTH_EXPIRED' else 'failed',
                      'message': str(error), 'uncertain': error.uncertain}
        finally:
            with self.lock:
                self.running.discard(phone)
        day = self.now().date().isoformat()
        slot_key = slot or ('manual-%s' % self.now().strftime('%H%M%S'))
        with self.lock:
            changed = deepcopy(self.data)
            days = changed['records'].setdefault(phone, {})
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
            account = changed['accounts'].get(phone)
            if account is not None and result.get('level'):
                account['level'], account['amount'] = result.get('level'), result.get('amount')
            for old in sorted(days)[:-60]:
                days.pop(old, None)
            self._commit(changed)
        return {**result, 'phone_masked': mask_phone(phone), 'slot': slot_key}

    def run_all(self, *, manual=True):
        with self.lock:
            if self.batch_running:
                return {'message': '正在批量领取，请稍候。', 'started': False}
            phones = list(self.data['accounts'])
            if not phones:
                raise HeEquityError('请先导入河北移动 Cookie。', 'ACCOUNT_REQUIRED', 400)
            self.batch_running = True
        Thread(target=self._run_batch, args=(phones, manual), daemon=True,
               name='he-equity-batch').start()
        return {'message': '已开始为 %s 个账号领取，稍后刷新查看结果。' % len(phones), 'started': True}

    def _run_batch(self, phones, manual):
        try:
            for index, phone in enumerate(phones):
                if self.quit.is_set():
                    break
                try:
                    self.run(phone, manual=manual)
                except HeEquityError:
                    pass
                if index < len(phones) - 1:
                    self.pause(1.5)
        finally:
            with self.lock:
                self.batch_running = False

    def tick(self):
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        now = self.now()
        if now.weekday() != 2:
            return
        settings = self.data['settings']
        if not settings.get('enabled'):
            return
        times = settings.get('times') or []
        due = []
        for text in times:
            clock = self._clock(text)
            if clock is None:
                continue
            start = now.replace(hour=clock[0], minute=clock[1], second=0, microsecond=0)
            if start <= now <= start + LATE_WINDOW:
                due.append((start, self._clock_text(text)))
        if not due:
            return
        slot_start, slot = max(due)
        day = now.date().isoformat()
        for phone in list(self.data['accounts']):
            record = self._day_record(phone, day)
            if self._day_state(record) == 'claimed':
                continue
            previous = (record.get('slots') or {}).get(slot) or {}
            attempts = int(previous.get('attempts') or 0)
            if attempts and not (previous.get('state') in ('not_started', 'failed')
                                 and attempts < MAX_SLOT_ATTEMPTS
                                 and now <= slot_start + RETRY_WINDOW):
                continue
            try:
                self.run(phone, slot=slot)
            except HeEquityError as error:
                self.warning = str(error)

    def metadata(self):
        now = self.now()
        return {'title': '河北周三权益日', 'active': True, 'server_time': now.isoformat(),
                'rules_text': '河北移动服务评价官每周三可领话费券：白银 5 元、黄金 10 元、钻石 20 元。'
                              '官方场次为凌晨 00:00、上午 10:00、下午 15:00，券量有限、先到先得。'}

    def status(self):
        now = self.now()
        day = now.date().isoformat()
        rows = []
        for phone, account in self.data['accounts'].items():
            record = self._day_record(phone, day)
            slots = record.get('slots') if isinstance(record.get('slots'), dict) else {}
            latest = None
            if slots:
                latest = max(slots.values(), key=lambda item: str(item.get('updated') or ''))
            rows.append({
                'id': public_id(phone),
                'phone_masked': mask_phone(phone),
                'name': '河北移动',
                'level': account.get('level') or '',
                'amount': account.get('amount'),
                'state': self._day_state(record),
                'message': record.get('message') or '',
                'updated': record.get('updated') or account.get('updated_at') or '',
                'running': phone in self.running,
                'has_credentials': bool(account.get('session_token') and account.get('sms_cookie')),
                'slots': [{'time': key, **(value or {})} for key, value in sorted(slots.items())],
                'last': latest or {},
            })
        return {'settings': dict(self.data['settings']), 'accounts': rows,
                'server_time': now.isoformat(), 'warning': self.warning or self.load_error,
                'batch_running': self.batch_running, 'today': day,
                'is_wednesday': now.weekday() == 2, 'date_text': now.strftime('%Y-%m-%d')}

    def busy_login(self, phone):
        with self.lock:
            return phone in self.running

    def forget(self, phone):
        with self.lock:
            changed = deepcopy(self.data)
            changed['accounts'].pop(phone, None)
            changed['records'].pop(phone, None)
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
            self.wait(45)

    def shutdown(self, wait=True):
        self.quit.set()
        if self.thread is not None:
            self.thread.join(timeout=1 if wait else 0)
