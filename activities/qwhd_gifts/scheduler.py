"""QWHD 好礼活动调度：只读查询、先查后提交的领取、短信验证码登录（仅用户主动触发）。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import re
import time
from threading import RLock

from features.checkin.client import CheckinError
from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError

from .client import ACTIVITIES, ACTIVITY_IDS, SCOPE, QwhdGiftsClient, SmsSession, clean_message

KINDS = ('check', 'claim')
SMS_TTL = 600
SMS_RESEND_INTERVAL = 60
ENTRY_STATE_TEXT = {
    'ready': '活动入口已就绪',
    'limited': '官方返回访问受限',
    'prov_unsupported': '归属地未开展',
    'not_found': '官方未返回该活动入口',
    'unknown': '入口落地页无法识别',
}
BLOCKED_STATES = ('claimed', 'not_won', 'participated')


def _month(now):
    return now.strftime('%Y-%m')


class QwhdGiftsScheduler:
    """账号 × 活动 的本地记录与状态机；不自动轮询官方接口，不自动重放提交。"""

    def __init__(self, accounts, credentials, storage, *, cache=None, now=None,
                 client_factory=None, sms_factory=None):
        self.accounts, self.credentials, self.storage = accounts, credentials, storage
        self.cache = cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.client_factory = client_factory
        self.sms_factory = sms_factory or (lambda activity_id, phone: SmsSession(activity_id, phone))
        self.lock = RLock()
        self.running = set()
        self.sms = {}
        self.warning = self.load_error = ''
        self.data = {'records': {}, 'pending': {}, 'observations': {}, 'updated_at': 0}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict) or not isinstance(saved.get('records'), dict):
                        raise ValueError('QWHD 好礼记录格式无效，已保留原数据。')
                    self.data = {
                        'records': deepcopy(saved['records']),
                        'pending': deepcopy(saved.get('pending') if isinstance(saved.get('pending'), dict) else {}),
                        'observations': deepcopy(saved.get('observations')
                                                 if isinstance(saved.get('observations'), dict) else {}),
                        'updated_at': saved.get('updated_at') if isinstance(saved.get('updated_at'), (int, float)) else 0,
                    }
            except (LoginStorageError, ValueError) as error:
                self.load_error = self.warning = str(error)

    # ---------------------------------------------------------------- 存储

    def _change(self, edit):
        with self.lock:
            if self.load_error:
                raise LoginStorageError(self.load_error)
            updated = deepcopy(self.data)
            edit(updated)
            updated['updated_at'] = time.time()
            if self.storage is not None:
                self.storage.save_activity_data(SCOPE, updated)
            self.data = updated

    @staticmethod
    def _slot(bucket, login_id, activity_id):
        return bucket.setdefault(login_id, {}).setdefault(activity_id, {})

    @staticmethod
    def _drop(bucket, login_id, activity_id):
        row = bucket.get(login_id)
        if not isinstance(row, dict):
            return
        row.pop(activity_id, None)
        if not row:
            bucket.pop(login_id, None)

    def _accounts(self):
        if self.accounts is None:
            return []
        try:
            return list(self.accounts(include_phone=True))
        except TypeError:
            return list(self.accounts())

    def _account(self, login_id):
        account = next((item for item in self._accounts() if item.get('id') == login_id), None)
        if account is None:
            raise CheckinError('账号不在共享账号池中。', 'ACCOUNT_NOT_FOUND', 404)
        if account.get('status') != 'active':
            raise CheckinError('账号尚未就绪，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _phone(self, login_id):
        snapshot = self.credentials(login_id)
        phone = str((snapshot or {}).get('phone') or '')
        if not re.fullmatch(r'1[3-9]\d{9}', phone):
            raise CheckinError('共享账号手机号不可用，无法发送验证码。', 'APP_LOGIN_REQUIRED', 401)
        return phone

    # ---------------------------------------------------------------- 对外

    def activities(self):
        now = self.now()
        rows = []
        for activity_id in ACTIVITY_IDS:
            activity = dict(ACTIVITIES[activity_id])
            active = ended = None
            if activity['start_at'] and activity['end_at']:
                try:
                    start = datetime.fromisoformat(activity['start_at'])
                    end = datetime.fromisoformat(activity['end_at'])
                    active, ended = start <= now <= end, now > end
                except ValueError:
                    active = ended = None
            activity.update(active=active, ended=ended)
            rows.append(activity)
        return rows

    def metadata(self):
        rows = self.activities()
        return {
            'title': 'QWHD 活动好礼',
            'activities': rows,
            'active': any(row.get('active') for row in rows),
            'server_time': self.now().isoformat(),
        }

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            sms = {key: {'sent_at': value['sent_at'], 'verified': value['session'].verified}
                   for key, value in self.sms.items()}
            rows = []
            for account in self._accounts():
                login_id = account.get('id')
                rows.append({
                    'id': login_id,
                    'name': account.get('name') or '',
                    'phone_masked': account.get('phone_masked') or '',
                    'status': account.get('status') or '',
                    'running': login_id in self.running,
                    'records': data['records'].get(login_id) or {},
                    'pending': data['pending'].get(login_id) or {},
                    'observations': data['observations'].get(login_id) or {},
                    'sms': {activity_id: value for (owner, activity_id), value in sms.items()
                            if owner == login_id},
                })
        return {
            'accounts': rows,
            'activities': self.activities(),
            'warning': self.warning,
            'server_time': self.now().isoformat(),
        }

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候再退出。', 'ACCOUNT_BUSY', 409)
            for key in [key for key in self.sms if key[0] == login_id]:
                self.sms.pop(key)['session'].close()
            self._change(lambda data: [data['records'].pop(login_id, None),
                                        data['pending'].pop(login_id, None),
                                        data['observations'].pop(login_id, None)])

    def start(self):
        pass

    def shutdown(self, wait=True):
        with self.lock:
            for key in list(self.sms):
                self.sms.pop(key)['session'].close()

    # ---------------------------------------------------------------- 会话

    def _client(self, login_id):
        if self.client_factory is not None:
            return self.client_factory(login_id)
        return QwhdGiftsClient(lambda: self.credentials(login_id), credential_cache=self.cache)

    def _verified_sms(self, login_id, activity_id):
        with self.lock:
            entry = self.sms.get((login_id, activity_id))
            if entry is None:
                return None
            if time.time() - entry['sent_at'] > SMS_TTL or not entry['session'].verified:
                self.sms.pop((login_id, activity_id))['session'].close()
                return None
            return entry['session']

    # ---------------------------------------------------------------- 只读查询

    def _observe(self, handle, activity_id):
        bound = handle.bind(activity_id)
        observation = {'entry_state': bound['state'], 'entry_url': bound['url'],
                       'checked_at': time.time(), 'prelogin': None, 'user': None, 'history': None}
        observation['prelogin'] = handle.prelogin(activity_id)
        if bound['state'] == 'ready':
            observation['user'] = handle.user_info()
            observation['history'] = handle.win_records()
        return observation

    def _reconcile(self, login_id, activity_id, observation, month, account):
        """上次提交结果不确定时，用官方中奖记录核对；核对到记录才落定，不重放。"""
        pending = self.data['pending'].get(login_id, {}).get(activity_id)
        history = observation.get('history')
        if not isinstance(pending, dict) or pending.get('month') != month:
            return None
        if not isinstance(history, dict) or history.get('total', 0) <= 0:
            return None
        record = {
            'status': 'participated', 'month': month, 'verified_by': 'win_record',
            'history': history.get('prizes') or [], 'history_total': history.get('total', 0),
            'phone_masked': account.get('phone_masked') or '', 'checked_at': time.time(),
            'message': '已按官方中奖记录核对上次提交：账号已有参与记录。',
        }
        self._change(lambda data: [self._slot(data['records'], login_id, activity_id).update(record),
                                   self._drop(data['pending'], login_id, activity_id)])
        return record

    def check(self, login_id, activity_id):
        account = self._account(login_id)
        month = _month(self.now())
        client = self._client(login_id)
        with client.connect():
            observation = self._observe(client, activity_id)
        self._change(lambda data: self._slot(data['observations'], login_id, activity_id).update(observation))
        reconciled = self._reconcile(login_id, activity_id, observation, month, account)
        if reconciled is not None:
            return {'status': 'reconciled', 'observation': observation, 'record': reconciled,
                    'message': reconciled['message']}
        return {'status': 'checked', 'observation': observation,
                'message': '已查询官方活动状态（只读）。'}

    # ---------------------------------------------------------------- 领取

    def _participate(self, handle, login_id, activity_id, account, month):
        bound = handle.bind(activity_id)
        if bound['state'] != 'ready':
            raise CheckinError('活动入口未就绪（' + ENTRY_STATE_TEXT.get(bound['state'], bound['state'])
                               + '），未提交领取。', 'ENTRY_NOT_READY', 409)
        history = handle.win_records()
        if history['total'] > 0:
            record = {
                'status': 'participated', 'month': month, 'verified_by': 'win_record',
                'history': history['prizes'], 'history_total': history['total'],
                'phone_masked': account.get('phone_masked') or '', 'checked_at': time.time(),
                'message': '官方记录显示该账号已有参与或中奖记录，未重复提交。',
            }
            self._change(lambda data: [self._slot(data['records'], login_id, activity_id).update(record),
                                       self._drop(data['pending'], login_id, activity_id)])
            return {'status': 'already_participated', 'record': record, 'message': record['message']}
        # 提交意图先落盘，之后才发官方领取请求；结果不确定时保留 pending，不重放。
        self._change(lambda data: self._slot(data['pending'], login_id, activity_id).update({
            'month': month, 'phone_masked': account.get('phone_masked') or '', 'created_at': time.time()}))
        try:
            result = handle.claim(before_submit=lambda: None)
        except CheckinError as error:
            if error.uncertain:
                record = {'status': 'unknown', 'month': month, 'error': clean_message(error),
                          'phone_masked': account.get('phone_masked') or '', 'checked_at': time.time()}
                self._change(lambda data: self._slot(data['records'], login_id, activity_id).update(record))
                return {'status': 'unknown', 'record': record,
                        'message': '领取请求中断，结果不确定；请先查询核对，不会自动重试。'}
            self._change(lambda data: self._drop(data['pending'], login_id, activity_id))
            raise
        record = {
            'status': result['outcome'], 'month': month, 'awarded': result['awarded'],
            'flag': result['flag'], 'prizes': result['prizes'],
            'phone_masked': account.get('phone_masked') or '', 'checked_at': time.time(),
            'message': result['message'],
        }
        try:
            verified = handle.win_records()
            record['history_total'] = verified['total']
            record['verified_by'] = 'win_record'
        except CheckinError as error:
            record['history_total'] = None
            self.warning = clean_message(error)
        self._change(lambda data: [self._slot(data['records'], login_id, activity_id).update(record),
                                   self._drop(data['pending'], login_id, activity_id)])
        return {'status': record['status'], 'record': record, 'message': result['message']}

    def claim(self, login_id, activity_id, *, confirmed=False):
        activity = ACTIVITIES[activity_id]
        if not activity['claimable']:
            raise CheckinError('该活动的领取接口尚未确认，暂不能提交；页面仅提供只读查询。',
                               'CLAIM_UNCONFIRMED', 409)
        if confirmed is not True:
            raise CheckinError('领取会消耗该账号在本活动的参与机会，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        account = self._account(login_id)
        month = _month(self.now())
        with self.lock:
            record = self.data['records'].get(login_id, {}).get(activity_id) or {}
            pending = self.data['pending'].get(login_id, {}).get(activity_id)
            if record.get('month') == month and record.get('status') in BLOCKED_STATES:
                return {'status': 'already_participated', 'record': record,
                        'message': '该账号本月已参与过本活动，未重复提交。'}
            if record.get('month') == month and record.get('status') == 'unknown':
                raise CheckinError('上次领取结果不确定，请先点击查询核对官方记录，不会重复提交。',
                                   'SUBMISSION_PENDING', 409)
            if isinstance(pending, dict) and pending.get('month') == month:
                raise CheckinError('上次领取结果尚未核实，请先点击查询核对官方记录，不会重复提交。',
                                   'SUBMISSION_PENDING', 409)
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            self.running.add(login_id)
        try:
            sms = self._verified_sms(login_id, activity_id)
            if sms is not None:
                return self._participate(sms, login_id, activity_id, account, month)
            with self._client(login_id).connect() as client:
                return self._participate(client, login_id, activity_id, account, month)
        finally:
            with self.lock:
                self.running.discard(login_id)

    def run(self, login_id, activity_id, kind, *, confirmed=False):
        if (kind not in KINDS or not isinstance(login_id, str) or not login_id
                or activity_id not in ACTIVITIES):
            raise CheckinError('请选择账号、活动及操作。', 'INVALID_OPERATION', 400)
        if kind == 'check':
            with self.lock:
                if login_id in self.running:
                    raise CheckinError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
                self.running.add(login_id)
            try:
                return self.check(login_id, activity_id)
            finally:
                with self.lock:
                    self.running.discard(login_id)
        return self.claim(login_id, activity_id, confirmed=confirmed)

    # ---------------------------------------------------------------- 短信登录

    def sms_send(self, login_id, activity_id, *, confirmed=False):
        if activity_id not in ACTIVITIES or ACTIVITIES[activity_id]['kind'] != 'leadin':
            raise CheckinError('该活动不支持短信验证码登录。', 'SMS_UNSUPPORTED', 409)
        if confirmed is not True:
            raise CheckinError('发送验证码会向该号码发送官方短信，请确认。', 'CONFIRM_REQUIRED', 400)
        self._account(login_id)
        key = (login_id, activity_id)
        with self.lock:
            existing = self.sms.get(key)
            if existing is not None and time.time() - existing['sent_at'] < SMS_RESEND_INTERVAL:
                raise CheckinError('验证码刚刚发送过，请等待短信到达后再试。', 'SMS_THROTTLED', 429)
        session = self.sms_factory(activity_id, self._phone(login_id))
        try:
            session.prepare()
            result = session.send_code()
        except CheckinError:
            session.close()
            raise
        with self.lock:
            previous = self.sms.pop(key, None)
            self.sms[key] = {'session': session, 'sent_at': time.time()}
        if previous is not None:
            previous['session'].close()
        return {'status': 'sent', 'message': result['message']}

    def sms_verify(self, login_id, activity_id, code):
        if activity_id not in ACTIVITIES:
            raise CheckinError('请选择有效的活动。', 'INVALID_OPERATION', 400)
        self._account(login_id)
        key = (login_id, activity_id)
        with self.lock:
            entry = self.sms.get(key)
        if entry is None:
            raise CheckinError('请先获取验证码。', 'SMS_NOT_READY', 409)
        if time.time() - entry['sent_at'] > SMS_TTL:
            with self.lock:
                self.sms.pop(key, None)
            entry['session'].close()
            raise CheckinError('验证码会话已过期，请重新获取。', 'SMS_EXPIRED', 409)
        result = entry['session'].verify(code)
        bound = entry['session'].bind()
        return {'status': 'verified', 'entry_state': bound['state'], 'message': result['message']}
