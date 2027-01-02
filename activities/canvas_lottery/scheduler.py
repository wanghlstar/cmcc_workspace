"""画布抽奖调度：查询、幂等抽奖、结果核对与本地记录。"""
from copy import deepcopy
from datetime import datetime
import time
from threading import RLock

from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError

from .client import ACTIVITIES, CanvasLotteryClient, CanvasLotteryError, clean_message

SCOPE = 'canvas-lottery'
KINDS = ('query', 'draw', 'release')
MAX_DRAWS = 60


def _key(login_id, activity_key):
    return f'{login_id}:{activity_key}'


class CanvasLotteryScheduler:
    def __init__(self, accounts, credentials, storage, *, cache=None, now=None, client_factory=None):
        self.accounts, self.credentials, self.storage = accounts, credentials, storage
        self.cache = cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.client_factory = client_factory
        self.lock = RLock()
        self.running = set()
        self.warning = self.load_error = ''
        self.data = {'observations': {}, 'pending': {}, 'draws': {}, 'updated_at': 0}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict):
                        raise ValueError('画布抽奖记录格式无效，已保留原数据。')
                    self.data = {
                        'observations': deepcopy(saved.get('observations') or {}),
                        'pending': deepcopy(saved.get('pending') or {}),
                        'draws': deepcopy(saved.get('draws') or {}),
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

    def _accounts(self):
        if self.accounts is None:
            return []
        try:
            return list(self.accounts(include_phone=True))
        except TypeError:
            return list(self.accounts())

    # ---------------------------------------------------------------- 对外

    def activities(self):
        now = self.now()
        rows = []
        for activity in ACTIVITIES.values():
            try:
                start = datetime.fromisoformat(activity['start_at'])
                end = datetime.fromisoformat(activity['end_at'])
                active, ended = start <= now <= end, now > end
            except (KeyError, TypeError, ValueError):
                active, ended = False, False
            rows.append({**deepcopy(activity), 'active': active, 'ended': ended})
        return {'activities': rows, 'server_time': now.isoformat()}

    def metadata(self):
        data = self.activities()
        # 导航与平台管理按顶层 active 判定是否展示入口；任一活动在期内即视为进行中，
        # 单个活动是否可抽奖由 activities[].active / ended 与页面状态如实标注。
        data['active'] = any(row['active'] for row in data['activities'])
        return data

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            rows = []
            for account in self._accounts():
                login_id = account.get('id')
                states = {}
                for activity_key in ACTIVITIES:
                    key = _key(login_id, activity_key)
                    states[activity_key] = {
                        'observation': data['observations'].get(key),
                        'pending': data['pending'].get(key),
                        'draws': data['draws'].get(key, [])[-10:],
                        'running': key in self.running,
                    }
                rows.append({
                    'id': login_id,
                    'name': account.get('name') or '',
                    'phone_masked': account.get('phone_masked') or '',
                    'status': account.get('status') or '',
                    'activities': states,
                })
        return {**self.activities(), 'accounts': rows, 'warning': self.warning}

    def busy_login(self, login_id):
        with self.lock:
            return any(key.startswith(f'{login_id}:') for key in self.running)

    def forget(self, login_id):
        with self.lock:
            if self.busy_login(login_id):
                raise CanvasLotteryError('该账号正在处理，请稍候再退出。', 'ACCOUNT_BUSY', 409)
            prefix = f'{login_id}:'

            def edit(data):
                for bucket in ('observations', 'pending', 'draws'):
                    for key in [item for item in data[bucket] if item.startswith(prefix)]:
                        data[bucket].pop(key, None)

            self._change(edit)

    def start(self):
        pass

    def shutdown(self, wait=True):
        pass

    # ---------------------------------------------------------------- 账号操作

    def _client(self, login_id):
        if self.client_factory is not None:
            return self.client_factory(login_id)
        provider = lambda: self.credentials(login_id)
        return CanvasLotteryClient(provider, credential_cache=self.cache)

    def _account(self, login_id):
        account = next((item for item in self._accounts() if item.get('id') == login_id), None)
        if account is None:
            raise CanvasLotteryError('账号不在共享账号池中。', 'ACCOUNT_NOT_FOUND', 404)
        if account.get('status') != 'active':
            raise CanvasLotteryError('账号尚未就绪，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _activity(self, activity_key):
        activity = ACTIVITIES.get(activity_key)
        if activity is None:
            raise CanvasLotteryError('请选择有效的活动。', 'INVALID_OPERATION', 400)
        return activity

    def _observation(self, activity_key, state):
        return {'activity': activity_key, 'remaining': state['remaining'],
                'prizes': state['prizes'], 'order_ids': state['order_ids'],
                'current': state['current'], 'paid': bool(state.get('paid')),
                'need_sms': bool(state.get('need_sms')),
                'lottery_check': bool(state.get('lottery_check')),
                'current_code': str(state.get('current_code') or ''),
                'official_note': clean_message(state.get('official_note') or ''),
                'checked_at': self.now().isoformat()}

    @staticmethod
    def _reconcile(pending, state):
        """Return a confirmed outcome when official state proves the pending draw landed."""
        if not isinstance(pending, dict):
            return None
        before = pending.get('before_remaining')
        if not isinstance(before, int) or state['remaining'] >= before:
            return None
        outcome = pending.get('outcome')
        if isinstance(outcome, dict) and outcome.get('record_id') in state['record_ids']:
            return {**outcome, 'confirmed': True}
        new_ids = sorted(state['record_ids'] - set(pending.get('before_record_ids') or []))
        if not new_ids:
            return None
        record = (state.get('records') or {}).get(new_ids[0]) or {}
        name, unit = str(record.get('name') or ''), str(record.get('unit') or '')
        if name and unit:
            return {'record_id': new_ids[0], 'won': unit != '-1', 'name': name,
                    'date': str(record.get('date') or ''), 'needs_address': unit == '-2',
                    'confirmed': True}
        return {'record_id': new_ids[0], 'won': None,
                'name': '官方已生成抽奖记录，奖品名称请在中国移动 App 核对',
                'date': '', 'needs_address': False, 'confirmed': True, 'name_unverified': True}

    def _backfill(self, key, state):
        """用官方记录补齐已保存抽奖记录里尚未核实的奖品名。"""
        records = state.get('records') or {}
        if not records:
            return

        def edit(data):
            for row in data['draws'].get(key, []):
                if not row.get('name_unverified'):
                    continue
                official = records.get(str(row.get('record_id'))) or {}
                name, unit = str(official.get('name') or ''), str(official.get('unit') or '')
                if not name or not unit:
                    continue
                row.update(name=name, won=unit != '-1', date=str(official.get('date') or ''),
                           needs_address=unit == '-2')
                row.pop('name_unverified', None)

        self._change(edit)

    def run(self, login_id, activity_key, kind, *, confirmed=False):
        if kind not in KINDS or not isinstance(login_id, str) or not login_id:
            raise CanvasLotteryError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        activity = self._activity(activity_key)
        if kind in ('draw', 'release') and confirmed is not True:
            raise CanvasLotteryError('抽奖或解除待核实都需要明确确认后再提交。', 'CONFIRM_REQUIRED', 400)
        if kind == 'draw' and not next(row for row in self.activities()['activities']
                                       if row['key'] == activity_key)['active']:
            raise CanvasLotteryError('活动尚未开始或已结束。', 'ACTIVITY_CLOSED', 409)
        account = self._account(login_id)
        key = _key(login_id, activity_key)
        with self.lock:
            if key in self.running:
                raise CanvasLotteryError('该账号已有操作在处理，请等待本次结果。', 'OPERATION_RUNNING', 409)
            pending = self.data['pending'].get(key)
            if kind == 'draw' and isinstance(pending, dict):
                raise CanvasLotteryError('上次抽奖结果尚未核实，请先查询核对，不会重复提交。',
                                         'SUBMISSION_PENDING', 409)
            if kind == 'release':
                if not isinstance(pending, dict):
                    raise CanvasLotteryError('该账号当前没有待核实的抽奖。', 'NO_PENDING', 409)
                self._change(lambda data: data['pending'].pop(key, None))
                return {'status': 'released',
                        'message': '已解除待核实锁定。请确认你已在官方 App 查验本次抽奖没有中奖记录，'
                                   '之后再次抽奖将是一次新的提交。'}
            self.running.add(key)
        try:
            client = self._client(login_id)
            with client.connect(activity):
                before = client.state(activity)
                self._backfill(key, before)
                observation = self._observation(activity_key, before)
                self._change(lambda data: data['observations'].__setitem__(key, observation))
                if kind == 'query':
                    return self._after_query(key, before, observation)
                if before['remaining'] <= 0:
                    message = ('官方剩余抽奖次数为 0，未提交抽奖。'
                               + ('次数需在 App/站外完成任务获得，纯协议无法获取。'
                                  if activity['external_chances'] else '')
                               + ('官方提示：' + clean_message(before['official_note'])
                                  if before.get('official_note') else ''))
                    return {'status': 'no_chance', 'observation': observation, 'message': message}
                if before.get('need_sms'):
                    raise CanvasLotteryError('官方要求短信验证码后才能抽奖，纯协议不会发送验证码。',
                                             'VERIFICATION_REQUIRED', 409)
                order_id = before['order_ids'][0] if before['order_ids'] else None
                attempt = {'attempt_id': time.time_ns(), 'created_at': self.now().isoformat(),
                           'before_remaining': before['remaining'],
                           'before_record_ids': sorted(before['record_ids']), 'outcome': None}
                # 先落盘意图，再提交官方写接口。
                self._change(lambda data: data['pending'].__setitem__(key, attempt))
                submitted = []
                try:
                    outcome = client.draw(activity, before_submit=lambda: submitted.append(True),
                                          order_id=order_id,
                                          need_sms=bool(before.get('need_sms')))
                except CanvasLotteryError as error:
                    if error.uncertain:
                        return {'status': 'unknown', 'observation': observation,
                                'message': '抽奖请求中断，结果不确定；请查询核对，不会自动重试。'
                                           + clean_message(error)}
                    self._change(lambda data: data['pending'].pop(key, None))
                    raise
                except Exception:
                    # 官方写请求发出之前就失败时，本次没有提交，可以撤销意图；
                    # 已经发出而结果不明时保留 pending，不重放。
                    if not submitted:
                        self._change(lambda data: data['pending'].pop(key, None))
                    raise
                self._change(lambda data: data['pending'].__setitem__(key, {**attempt, 'outcome': outcome}))
                try:
                    after = client.state(activity)
                    self._backfill(key, after)
                except CanvasLotteryError as error:
                    self.warning = clean_message(error)
                    return {'status': 'unknown', 'outcome': outcome,
                            'message': '官方已返回回执，但未能复查次数与记录；请查询核对，不会自动重试。'}
                confirmed_outcome = self._reconcile({**attempt, 'outcome': outcome}, after)
                if confirmed_outcome is None:
                    return {'status': 'unknown', 'outcome': outcome,
                            'message': '官方已返回回执，次数或记录尚未同步；请查询核对，不会重复提交。'}
                self._save_draw(key, confirmed_outcome)
                self._change(lambda data: [
                    data['pending'].pop(key, None),
                    data['observations'].__setitem__(key, self._observation(activity_key, after)),
                ])
                return {'status': 'drawn', 'outcome': confirmed_outcome,
                        'observation': self._observation(activity_key, after),
                        'message': '抽奖完成，已核对官方次数与记录。'}
        finally:
            with self.lock:
                self.running.discard(key)

    def _save_draw(self, key, outcome):
        def edit(data):
            rows = [*data['draws'].get(key, []), {**outcome, 'saved_at': self.now().isoformat()}]
            data['draws'][key] = rows[-MAX_DRAWS:]

        self._change(edit)

    def _after_query(self, key, state, observation):
        with self.lock:
            pending = deepcopy(self.data['pending'].get(key))
        if not isinstance(pending, dict):
            return {'status': 'checked', 'observation': observation, 'message': '已查询官方抽奖状态。'}
        outcome = self._reconcile(pending, state)
        if outcome is None:
            return {'status': 'pending', 'observation': observation,
                    'message': '上次抽奖结果仍未核实，官方次数与记录未变化；不会重复提交。'}
        self._save_draw(key, outcome)
        self._change(lambda data: data['pending'].pop(key, None))
        return {'status': 'reconciled', 'outcome': outcome, 'observation': observation,
                'message': '已按官方次数与记录核对上次抽奖结果。'}
