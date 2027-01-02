"""2026 年度通信人设（act-bill26）调度：自动查询 / 答题 / 抽奖 + 结果核对。

约定：
- 页面装载：查询时按官方进入页面的口径，把 prepare（报告 + 全部题目 + 券数）与 entry / rewardList
  **并发**装载；prepare 不是「同意授权」提交，只是页面主数据装载接口。
- 先查后提交：每个写操作前先做一次只读查询（userInfo / entry / matchList / rewardList / prizes），
  题目沿用上次页面装载的结果，写操作不再重复调用 prepare。
- 写操作先落盘意图（pending），提交后回查官方状态；结果不确定时保留 pending，绝不自动重放。
- 官方判定不符合资格或限流时，当天不再自动重复查询（用户显式 recheck 属于主动重试）。
- 后台自动流程默认开启：按时间配置对所有有效账号执行查询 → 答题 → 抽奖；每日每账号有界，
  官方未授权、待核实、当日已封禁或结果不确定时停在该账号，不重复提交。
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
import re
import time
from threading import Event, RLock, Thread

from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import feature_running

from .client import (ACTIVITY, Bill26Client, Bill26Error, ENTRY, PAGE, SCOPE, clean_message,
                     parse_entry, parse_match_list, parse_match_state, parse_prepare, parse_prizes)
from .risk import ConstIdProvider
from recharge.cmcc import SHANGHAI

CAMPAIGN = {
    'title': '中国移动 2026 年度通信人设',
    'activity_id': ACTIVITY,
    'official_url': ENTRY,
    'reference_url': PAGE,
    'end_at': '2027-01-25T23:59:59+08:00',
    'start_verified': False,
    'rewards_note': '9 万份话费券（5 元档为主）+ 流量券 + 手机 / 蓝牙耳机；抽奖券来源＝答题 + 组队。',
}
OPERATIONS = ('refresh', 'authorize', 'answer', 'match', 'ack', 'draw')
DEFAULT_SETTINGS = {'enabled': True, 'time': '09:30', 'auto_draw': True}
MAX_AUTO_STEPS = 20
_TIME = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d')
UNVERIFIED = (
    '活动开始时间未核实',
    'prepare 响应结构未实测：报告 fields、quiz.questions / answeredCount / correctCount、ticketCount 的实际字段以官方为准，解析不到就留空',
    'prepare 是否落库「同意」、是否幂等、重复调用是否重复发券未实测：只在用户主动查询时随页面装载调用一次，不后台轮询',
    'submit / draw / match / ackEvent 的真实返回体未实测（未调用过任何写接口）',
    'submit 是否强校验 constId 未核实：提交前按官方口径取 _zw.ConstID 令牌（轻量缓存请求 / 内嵌 V8 固定 SDK），取不到则与官方前端一样不带 constId 提交',
    'constId 缺失时官方是否拒收未核实',
    'prizes.status 枚举未确认，原样展示',
    'authReport 已按官方前端接入，仅由用户显式确认触发；真实响应与 authorized 是否即时更新未实测，openReport 仍不调用',
    'rewardList 实测为全站中奖公示（含 provinceCode/prizeInfo/phoneMask），不是本人奖励列表',
    '实物奖品收件信息与卡券兑换接口在官方 bundle 内不存在，保持未接通',
    '自动答题按官方题目顺序逐题提交（无题库时选第一选项）；官方前端答错也发抽奖券/奖品，但不保证每题必对',
)


def _safe_user(data):
    data = data if isinstance(data, dict) else {}
    return {
        'prov': str(data.get('prov') or ''),
        'mobile': clean_message(data.get('mobile') or data.get('phone') or ''),
        'gold_card': bool(data.get('goldCard')),
        'open_status': str(data.get('openStatus') or ''),
        # 与官方前端的严格判定保持一致；不能把字符串 "false" 当成已授权。
        'authorized': data.get('authorized') is True,
        'has_available_tasks': bool(data.get('hasAvailableTasks')),
        'channel': str(data.get('channel') or ''),
    }


def _safe_rewards(data):
    """rewardList 实测为全站中奖公示，只保留奖项与脱敏尾号。"""
    items = data if isinstance(data, list) else (data.get('list') or data.get('rewards') or []
                                                 if isinstance(data, dict) else [])
    rows = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, dict):
            rows.append({'name': str(item.get('prizeInfo') or item.get('name') or item.get('prizeName')
                                     or item.get('title') or ''),
                         'status': str(item.get('status') or item.get('state') or ''),
                         'province': str(item.get('provinceCode') or ''),
                         'phone_tail': clean_message(item.get('phoneMask') or '')})
    return rows[:50]


def _safe_result(operation, data):
    """只保留已知字段，未核实字段如实留空。"""
    data = data if isinstance(data, dict) else {}
    summary = {'operation': operation, 'keys': sorted(str(key) for key in data)[:20]}
    for key in ('eventId', 'matchCount', 'ticketCount', 'prizeName', 'prizeLevel', 'answeredCount',
                'result', 'resultStatus', 'correct'):
        if key in data:
            summary[key] = clean_message(data[key]) if isinstance(data[key], str) else data[key]
    if 'ticketGranted' in data:
        summary['ticketGranted'] = bool(data['ticketGranted'])
    return summary


def _answered_count(observation):
    """官方续答进度取 prepare.quiz.answeredCount；entry.flow 实测没有 answeredCount。"""
    prepare = observation.get('prepare') or {}
    count = prepare.get('answered_count')
    if count is None:
        count = observation['entry'].get('answered_count')
    return count if isinstance(count, int) else None


def _settings_value(payload):
    if not isinstance(payload, dict):
        raise Bill26Error('设置格式无效。', 'INVALID_SETTINGS', 400)
    enabled = payload.get('enabled', True)
    auto_draw = payload.get('auto_draw', True)
    time_text = payload.get('time', DEFAULT_SETTINGS['time'])
    if (type(enabled) is not bool or type(auto_draw) is not bool
            or not isinstance(time_text, str) or not _TIME.fullmatch(time_text)):
        raise Bill26Error('请填写 HH:MM 格式的时间与开关。', 'INVALID_SETTINGS', 400)
    return {'enabled': enabled, 'time': time_text, 'auto_draw': auto_draw}


class Bill26Scheduler:
    def __init__(self, accounts, credentials, storage, *, cache=None, now=None, client_factory=None,
                 risk_factory=None):
        self.accounts, self.credentials, self.storage = accounts, credentials, storage
        self.cache = cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.client_factory = client_factory
        self.risk_factory = risk_factory
        self.lock = RLock()
        self.running = set()
        self.warning = self.load_error = ''
        self.stop_event = Event()
        self.wake = Event()
        self.thread = None
        self.restored = set()
        self.data = {'accounts': {}, 'settings': dict(DEFAULT_SETTINGS), 'updated_at': 0}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict) or not isinstance(saved.get('accounts'), dict):
                        raise ValueError('年度通信人设记录格式无效，已保留原数据。')
                    self.data = {'accounts': deepcopy(saved['accounts']),
                                 'settings': {**DEFAULT_SETTINGS, **(saved.get('settings') or {})},
                                 'updated_at': saved.get('updated_at') if isinstance(saved.get('updated_at'),
                                                                                    (int, float)) else 0}
                    try:
                        self.data['settings'] = _settings_value(self.data['settings'])
                    except (Bill26Error, TypeError, ValueError):
                        self.data['settings'] = dict(DEFAULT_SETTINGS)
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

    def _record(self, data, login_id):
        return data['accounts'].setdefault(login_id, {'observation': None, 'pending': None,
                                                      'history': [], 'blocked': None})

    def _accounts(self):
        if self.accounts is None:
            return []
        try:
            return list(self.accounts(include_phone=True))
        except TypeError:
            return list(self.accounts())

    # ---------------------------------------------------------------- 对外

    def metadata(self):
        now = self.now()
        try:
            end = datetime.fromisoformat(CAMPAIGN['end_at'])
            ended = now > end
        except (TypeError, ValueError):
            ended = False
        return {**CAMPAIGN, 'active': not ended, 'ended': ended, 'server_time': now.isoformat(),
                'unverified': list(UNVERIFIED)}

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            rows = []
            for account in self._accounts():
                login_id = account.get('id')
                record = data['accounts'].get(login_id) or {}
                auto = record.get('auto') or {}
                rows.append({
                    'id': login_id,
                    'name': account.get('name') or '',
                    'phone_masked': account.get('phone_masked') or '',
                    'status': account.get('status') or '',
                    'observation': record.get('observation'),
                    'pending': record.get('pending'),
                    'blocked': record.get('blocked'),
                    'auto': auto if isinstance(auto, dict) else {},
                    'history': (record.get('history') or [])[-5:],
                    'running': login_id in self.running,
                })
        return {'accounts': rows, 'campaign': self.metadata(), 'settings': dict(data['settings']),
                'warning': self.warning,
                'server_time': self.now().isoformat()}

    def settings(self):
        with self.lock:
            return dict(self.data['settings'])

    def update_settings(self, payload):
        settings = _settings_value(payload)
        self._change(lambda data: data.__setitem__('settings', settings))
        self.wake.set()
        return {'message': '自动设置已保存，应用于所有有效账号。', 'settings': settings}

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise Bill26Error('该账号正在处理，请稍候再退出。', 'ACCOUNT_BUSY', 409)
            self._change(lambda data: data['accounts'].pop(login_id, None))
            self.restored.discard(login_id)

    def login_restored(self, login_id):
        with self.lock:
            self.restored.add(login_id)
        self.wake.set()

    def start(self):
        if self.thread is not None:
            return
        self.stop_event.clear()
        self.thread = Thread(target=self._loop, daemon=True, name='bill26-auto')
        self.thread.start()

    def shutdown(self, wait=True):
        self.stop_event.set()
        self.wake.set()
        thread, self.thread = self.thread, None
        if thread is not None and wait:
            thread.join(timeout=3)

    def _loop(self):
        while not self.stop_event.is_set():
            self.wake.clear()
            try:
                self._auto_tick()
            except Exception as error:  # noqa: BLE001 - 后台任务不因单次异常退出
                self.warning = clean_message(error)
            if self.stop_event.is_set():
                break
            self.wake.wait(30)

    def _auto_tick(self):
        settings = self.settings()
        now = self.now()
        day = now.strftime('%Y-%m-%d')
        if not settings['enabled'] or now.strftime('%H:%M') < settings['time']:
            return
        if self.metadata()['ended'] or not feature_running() or not getattr(self, 'feature_enabled', lambda: True)():
            return
        for account in self._accounts():
            login_id = account.get('id')
            if account.get('status') != 'active' or login_id in self.running:
                continue
            with self.lock:
                record = self.data['accounts'].get(login_id) or {}
                auto = record.get('auto') or {}
                restored = login_id in self.restored
                self.restored.discard(login_id)
                if (isinstance(record.get('pending'), dict)
                        or (record.get('blocked') or {}).get('day') == day):
                    continue
                if auto.get('day') == day and not restored:
                    continue
            self._change(lambda data, login_id=login_id, day=day: self._record(
                data, login_id).__setitem__('auto', {'day': day, 'tried_at': time.time()}))
            try:
                self._auto_account(login_id, settings)
            except Bill26Error as error:
                self.warning = clean_message(error)
            except Exception as error:  # noqa: BLE001
                self.warning = clean_message(error)

    def _auto_account(self, login_id, settings):
        """自动流程：一次会话内查询 → 逐题答题 → 抽奖，全程复用同一份有效凭据。"""
        with self.lock:
            if login_id in self.running:
                return
            self.running.add(login_id)
        try:
            self._auto_account_inner(login_id, settings)
        finally:
            self._release(login_id)

    def _auto_account_inner(self, login_id, settings):
        client = self._client(login_id)
        with client.connect():
            result = self._load(login_id, client=client)
            if result.get('status') != 'checked':
                return
            observation = result['observation']
            if not observation['user']['authorized']:
                return
            prepared = observation.get('prepare')
            answered = set()
            for _ in range(MAX_AUTO_STEPS):
                questions = (prepared or {}).get('questions') or []
                question = next((row for row in questions if row.get('answered') is not True
                                 and row['qid'] not in answered), None)
                if question is not None:
                    answer = question['options'][0]['value'] if question['options'] else ''
                    if not answer:
                        return
                    outcome = self.answer(login_id, question['qid'], answer, confirmed=True,
                                          client=client, prepare=prepared)
                    if outcome.get('status') == 'submitted':
                        answered.add(question['qid'])
                        continue
                    return
                if not settings['auto_draw']:
                    return
                tickets = observation['entry']['tickets']
                if tickets is None:
                    tickets = (observation.get('prepare') or {}).get('tickets')
                if not isinstance(tickets, int) or tickets <= 0 or observation['entry']['can_draw'] is False:
                    return
                outcome = self.draw(login_id, confirmed=True, client=client)
                if outcome.get('status') == 'submitted' and outcome.get('result', {}).get('won') is not True:
                    observation = outcome['observation']
                    continue
                return

    # ---------------------------------------------------------------- 内部

    def _client(self, login_id):
        if self.client_factory is not None:
            return self.client_factory(login_id)
        provider = lambda: self.credentials(login_id)
        return Bill26Client(provider, credential_cache=self.cache)

    def _account(self, login_id):
        account = next((item for item in self._accounts() if item.get('id') == login_id), None)
        if account is None:
            raise Bill26Error('账号不在共享账号池中。', 'ACCOUNT_NOT_FOUND', 404)
        if account.get('status') != 'active':
            raise Bill26Error('账号尚未就绪，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _begin(self, login_id, *, allow_pending=False, skip_running=False):
        with self.lock:
            if not skip_running and login_id in self.running:
                raise Bill26Error('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            record = self.data['accounts'].get(login_id) or {}
            if not allow_pending and isinstance(record.get('pending'), dict):
                raise Bill26Error('上次提交结果尚未核实，请先查询官方状态，不会重复提交。',
                                  'SUBMISSION_PENDING', 409)
            self.running.add(login_id)

    def _release(self, login_id):
        with self.lock:
            self.running.discard(login_id)

    def _stored_prepare(self, login_id):
        with self.lock:
            record = self.data['accounts'].get(login_id) or {}
        observation = record.get('observation')
        return observation.get('prepare') if isinstance(observation, dict) else None

    def _const_id(self, login_id):
        """答题提交前按官方口径取风控令牌；失败不带 constId 提交并如实记录原因。

        只在用户确认后的写操作里调用一次：只读查询与页面轮询不触发风控请求，有效令牌跨重启复用。
        """
        with self.lock:
            state = (self.data['accounts'].get(login_id) or {}).get('risk')
        provider = (self.risk_factory(login_id, state) if self.risk_factory is not None
                    else ConstIdProvider(login_id, state=state))
        try:
            token = provider.ensure()
        except Bill26Error as error:
            return '', clean_message(error)
        new_state = provider.export_state()
        if new_state and new_state != state:
            # 令牌与设备标识只落在加密账号存储里，不进 status()、日志与页面响应。
            self._change(lambda data: self._record(data, login_id).__setitem__('risk', new_state))
        return token, ''

    def _observe(self, client, prepare=None, *, load_prepare=False):
        """官方进入页面即并发 entry + prepare + rewardList（不同 URL，官方只对同一 URL 去重）。

        ``load_prepare`` 只在页面装载（refresh）时为真；写操作沿用上次装载的题目，不再调用 prepare。
        prepare 失败不丢弃只读结果：题目与报告如实留空，错误写进 ``prepare_error``，本次不重放。
        """
        prepare_error = ''
        if load_prepare:
            with ThreadPoolExecutor(max_workers=3) as pool:
                entry_future = pool.submit(client.entry)
                prepare_future = pool.submit(client.prepare)
                rewards_future = pool.submit(client.reward_list)
                # 只读结果照旧抛出：资格判定与限流都依赖 entry / rewardList。
                entry_raw = entry_future.result()
                rewards_raw = rewards_future.result()
                try:
                    prepare = parse_prepare(prepare_future.result())
                except Bill26Error as error:
                    prepare, prepare_error = None, clean_message(error)
        else:
            entry_raw = client.entry()
            rewards_raw = client.reward_list()
        entry = parse_entry(entry_raw)
        match_list = client.match_list()
        return {
            'user': _safe_user(client.user_info()),
            'entry': entry,
            'prepare': prepare,
            'prepare_error': prepare_error,
            'matches': parse_match_list(match_list),
            'match_state': parse_match_state(match_list),
            'rewards': _safe_rewards(rewards_raw),
            'prizes': parse_prizes(client.prizes()),
            'checked_at': time.time(),
            'day': self.now().strftime('%Y-%m-%d'),
        }

    def _save_observation(self, login_id, observation):
        self._change(lambda data: self._record(data, login_id).__setitem__('observation', observation))

    def _intent(self, login_id, intent):
        self._change(lambda data: self._record(data, login_id).__setitem__('pending', intent))

    def _clear_pending(self, login_id, history=None):
        def edit(data):
            record = self._record(data, login_id)
            record['pending'] = None
            if history is not None:
                record['history'] = (record.get('history') or [])[-19:] + [history]
        self._change(edit)

    def _block(self, login_id, error):
        day = self.now().strftime('%Y-%m-%d')
        blocked = {'day': day, 'code': error.code, 'message': clean_message(error)}
        self._change(lambda data: self._record(data, login_id).__setitem__('blocked', blocked))
        return blocked

    def _blocked_today(self, login_id):
        with self.lock:
            blocked = (self.data['accounts'].get(login_id) or {}).get('blocked')
        if isinstance(blocked, dict) and blocked.get('day') == self.now().strftime('%Y-%m-%d'):
            return blocked
        return None

    def _failed(self, login_id, error, intent):
        """写操作失败：不确定结果保留 pending 且不重放；明确拒绝才清 pending 并记 rejected。"""
        if error.uncertain:
            self._change(lambda data: self._record(data, login_id).__setitem__(
                'pending', {**intent, 'uncertain': True, 'error': clean_message(error)}))
            return {'status': 'unknown', 'pending': {**intent, 'uncertain': True},
                    'message': '提交结果不确定，请先刷新查询官方状态；不会自动重试。'}
        self._clear_pending(login_id, {**intent, 'rejected': True, 'code': error.code,
                                       'error': clean_message(error), 'at': time.time()})
        if error.code == 'NO_TICKETS':
            return {'status': 'no_tickets', 'message': clean_message(error)}
        if error.code in ('INELIGIBLE', 'HTTP_ACCESS_LIMIT'):
            self._block(login_id, error)
        raise error

    def _verify_after(self, login_id, client, intent, result, verify=None):
        """提交后回查官方状态；回查失败则保留 pending，不重放。"""
        try:
            observation = self._observe(client, self._stored_prepare(login_id))
        except Bill26Error as error:
            self._change(lambda data: self._record(data, login_id).__setitem__(
                'pending', {**intent, 'uncertain': True, 'error': clean_message(error)}))
            return {'status': 'unknown', 'result': result,
                    'message': '已提交但官方状态回查失败，请刷新查询核对；不会自动重试。'}
        self._save_observation(login_id, observation)
        if verify is not None and not verify(observation):
            error = '官方未回查确认本次操作生效，请先刷新核对；不会自动重试。'
            self._change(lambda data: self._record(data, login_id).__setitem__(
                'pending', {**intent, 'uncertain': True, 'error': error}))
            return {'status': 'unknown', 'result': result, 'observation': observation, 'message': error}
        history = {**intent, 'result': result, 'at': time.time()}
        self._clear_pending(login_id, history)
        return {'status': 'submitted', 'result': result, 'observation': observation,
                'message': '已提交并回查官方状态。'}

    def _resolve_pending(self, login_id, observation):
        """只读回查后，若官方状态已体现该次提交，则清除 pending；否则继续保留。"""
        with self.lock:
            pending = (self.data['accounts'].get(login_id) or {}).get('pending')
        if not isinstance(pending, dict):
            return None
        operation, target = pending.get('operation'), pending.get('target')
        verified = False
        if operation == 'submit':
            questions = (observation.get('prepare') or {}).get('questions') or []
            question = next((row for row in questions if row['qid'] == target), None)
            baseline = pending.get('baseline')
            current = _answered_count(observation)
            verified = bool(question and question.get('answered') is True) or (
                isinstance(baseline, int) and isinstance(current, int) and current > baseline)
        elif operation == 'match':
            verified = any(row['report_id'] == target for row in observation['matches'])
        elif operation == 'ackEvent':
            row = next((item for item in observation['matches'] if item['event_id'] == target), None)
            verified = bool(row and row['group'] != 'pending')
        elif operation == 'authorize':
            verified = observation['user']['authorized'] is True
        if verified:
            self._clear_pending(login_id, {**pending, 'verified_by': 'official', 'at': time.time()})
            return None
        return pending

    def clear_pending(self, login_id, *, confirmed=False):
        """本地状态操作：不调用任何官方接口，仅清除“待核实”标记。"""
        if confirmed is not True:
            raise Bill26Error('请先在中国移动 App 核对官方记录，再清除待核实标记。', 'CONFIRM_REQUIRED', 400)
        self._account(login_id)
        with self.lock:
            pending = (self.data['accounts'].get(login_id) or {}).get('pending')
        if not isinstance(pending, dict):
            return {'status': 'cleared', 'message': '没有待核实的提交。'}
        self._clear_pending(login_id, {**pending, 'verified_by': 'user', 'at': time.time()})
        return {'status': 'cleared', 'message': '已清除待核实标记，未调用任何官方接口。'}

    # ---------------------------------------------------------------- 只读

    def _load(self, login_id, *, recheck=False, client=None):
        if not isinstance(login_id, str) or not login_id:
            raise Bill26Error('请选择账号。', 'INVALID_OPERATION', 400)
        account = self._account(login_id)
        blocked = self._blocked_today(login_id)
        if blocked and not recheck:
            return {'status': 'blocked', 'blocked': blocked,
                    'message': '该账号今日已被官方判定为不可参与或限流，今天不再重复查询；如需主动重试请点“仍要重新查询”。'}
        self._begin(login_id, allow_pending=True, skip_running=client is not None)
        try:
            if client is None:
                client = self._client(login_id)
                with client.connect():
                    observation = self._observe(client, load_prepare=True)
                    self._save_observation(login_id, observation)
            else:
                observation = self._observe(client, load_prepare=True)
                self._save_observation(login_id, observation)
            self._change(lambda data: self._record(data, login_id).__setitem__('blocked', None))
            pending = self._resolve_pending(login_id, observation)
            message = '已查询官方状态。'
            if observation.get('prepare_error'):
                message = ('已查询官方状态；报告与题目（prepare）本次未装载成功，未自动重放，'
                           '请稍后重新查询。')
            if pending is not None:
                message = '已查询官方状态；上次提交仍未在官方记录中体现，标记保留，不会自动重放。'
            return {'status': 'checked', 'observation': observation, 'pending': pending,
                    'account': account.get('phone_masked') or '', 'message': message}
        except Bill26Error as error:
            if error.code in ('INELIGIBLE', 'HTTP_ACCESS_LIMIT'):
                blocked = self._block(login_id, error)
                return {'status': 'blocked', 'blocked': blocked,
                        'message': '官方判定该账号当前不可参与或需要人工验证，今天不再重复查询。'}
            raise
        finally:
            self._release(login_id)

    def refresh(self, login_id, *, recheck=False):
        return self._load(login_id, recheck=recheck)

    # ---------------------------------------------------------------- 写操作

    def _write(self, login_id, operation, target, action, *, precheck=None, client=None, prepare=None, verify=None):
        account = self._account(login_id)
        self._begin(login_id, skip_running=client is not None)
        try:
            if client is None:
                client = self._client(login_id)
                with client.connect():
                    return self._write_inner(login_id, operation, target, action, precheck, client, prepare, verify)
            return self._write_inner(login_id, operation, target, action, precheck, client, prepare, verify)
        finally:
            self._release(login_id)

    def _write_inner(self, login_id, operation, target, action, precheck, client, prepare=None, verify=None):
        # 写前只读回查；题目沿用上次页面装载的 prepare 结果，不再重复调用 prepare。
        observation = self._observe(client, prepare or self._stored_prepare(login_id))
        self._save_observation(login_id, observation)
        early = precheck(observation) if precheck is not None else None
        if early is not None:
            return {**early, 'observation': observation}
        intent = {'operation': operation, 'target': clean_message(target),
                  'created_at': time.time(),
                  'baseline': _answered_count(observation)}
        self._intent(login_id, intent)
        try:
            result = action(client)
        except Bill26Error as error:
            return self._failed(login_id, error, intent)
        return self._verify_after(login_id, client, intent, result, verify)

    def authorize(self, login_id, *, confirmed=False):
        if confirmed is not True:
            raise Bill26Error('授权同意会写入官方记录，请核对规则并确认后再提交。', 'CONFIRM_REQUIRED', 400)

        def precheck(observation):
            if observation['user']['authorized']:
                return {'status': 'already_authorized', 'message': '官方已记录授权同意，无需重复提交。'}
            return None

        outcome = self._write(login_id, 'authorize', 'consent',
                              lambda client: _safe_result('authReport', client.authorize()),
                              precheck=precheck,
                              verify=lambda observation: observation['user']['authorized'] is True)
        if outcome.get('status') == 'submitted':
            # 授权已经由官方回查确认，不能再因为后续只读装载失败把这次授权改判为不确定。
            try:
                loaded = self._load(login_id)
            except Bill26Error as error:
                outcome['message'] = ('官方已确认授权同意（authorized=true），但报告与题目自动装载失败：'
                                      + clean_message(error) + '。请稍后重新查询；不会重复提交授权。')
            else:
                if loaded.get('status') == 'checked':
                    outcome['observation'] = loaded['observation']
                    if loaded['observation'].get('prepare_error'):
                        outcome['message'] = ('官方已确认授权同意（authorized=true），但报告与题目本次未装载成功：'
                                              + loaded['observation']['prepare_error']
                                              + '。请稍后重新查询；不会重复提交授权。')
                    elif loaded['observation']['user']['authorized'] is not True:
                        outcome['message'] = ('官方刚才已回查确认授权同意，但再次装载显示尚未授权。'
                                              '请稍后重新查询核对；不会重复提交授权。')
                    else:
                        outcome['message'] = '官方已确认授权同意（authorized=true），并已自动装载报告与题目。'
                else:
                    outcome['message'] = ('官方已确认授权同意（authorized=true），但页面数据本次未能装载。'
                                          '请稍后重新查询；不会重复提交授权。')
        return outcome

    def answer(self, login_id, qid, answer, *, confirmed=False, client=None, prepare=None):
        if confirmed is not True:
            raise Bill26Error('答题会消耗官方答题机会，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        if not isinstance(qid, str) or not qid or not isinstance(answer, str) or not answer:
            raise Bill26Error('请选择题目与答案。', 'INVALID_OPERATION', 400)

        def precheck(observation):
            if not observation['user']['authorized']:
                return {'status': 'needs_authorization',
                        'message': '官方显示该账号尚未授权同意（authorized=false），未提交答题；请先在官方活动页完成“同意”。'}
            questions = (observation.get('prepare') or {}).get('questions') or []
            question = next((row for row in questions if row['qid'] == qid), None)
            if question is None:
                raise Bill26Error('官方当前未返回该题目（题目来自 prepare），未提交。', 'QUIZ_NOT_FOUND', 409)
            if question.get('answered') is True:
                return {'status': 'already_answered', 'message': '该题官方已记录作答，未重复提交。'}
            if question['options'] and answer not in [option['value'] for option in question['options']]:
                raise Bill26Error('所选答案不在官方选项中，未提交。', 'ANSWER_INVALID', 400)
            return None

        def action(client):
            const_id, risk_error = self._const_id(login_id)
            result = client.submit(qid, answer, const_id=const_id or None)
            summary = _safe_result('submit', result)
            summary['const_id_used'] = bool(const_id)
            if risk_error:
                summary['risk_error'] = risk_error
            return summary

        return self._write(login_id, 'submit', qid, action, precheck=precheck, client=client, prepare=prepare)

    def match(self, login_id, report_id, *, confirmed=False):
        if confirmed is not True:
            raise Bill26Error('组队会消耗官方组队机会，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        if not isinstance(report_id, str):
            raise Bill26Error('请输入对方暗号。', 'INVALID_OPERATION', 400)
        report_id = report_id.strip()

        def precheck(observation):
            state = observation['match_state']
            mine = state['my_report_id']
            if mine and report_id.lower() == mine.lower():
                return {'status': 'self_match', 'message': '不能与自己组队，未提交。'}
            if any(row['report_id'] == report_id for row in observation['matches']):
                return {'status': 'already_matched', 'message': '该暗号已在官方匹配记录中，未重复提交。'}
            if not observation['user']['authorized']:
                return {'status': 'needs_authorization',
                        'message': '官方显示该账号尚未授权同意（authorized=false），未提交组队；请先在官方活动页完成“同意”。'}
            if state['input_limit'] and state['input_used'] >= state['input_limit']:
                return {'status': 'quota_reached',
                        'message': '官方今日输入暗号次数已用完，未提交。'}
            if state['matched_today'] is True:
                return {'status': 'quota_reached', 'message': '官方显示今日已完成组队，未重复提交。'}
            return None

        def action(client):
            result = client.match(report_id)
            summary = _safe_result('match', result)
            matched = isinstance(result, dict) and str(result.get('result')) == 'MATCHED'
            summary['matched'] = matched
            event_id = str((result or {}).get('eventId') or '') if isinstance(result, dict) else ''
            if matched and event_id:
                # 官方匹配成功后才发券确认；ackEvent 不带幂等头，失败不重放。
                try:
                    ack = client.ack_event(event_id)
                    summary['ack'] = _safe_result('ackEvent', ack)
                except Bill26Error as error:
                    summary['ack_error'] = clean_message(error)
                    summary['ack_uncertain'] = bool(error.uncertain)
            else:
                summary['ack'] = None
            return summary

        return self._write(login_id, 'match', report_id, action, precheck=precheck)

    def ack(self, login_id, event_id, *, confirmed=False):
        if confirmed is not True:
            raise Bill26Error('发券确认会改变官方记录，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        if not isinstance(event_id, str) or not event_id.strip():
            raise Bill26Error('请选择待确认的组队记录。', 'INVALID_OPERATION', 400)
        event_id = event_id.strip()

        def precheck(observation):
            row = next((item for item in observation['matches'] if item['event_id'] == event_id), None)
            if row is None:
                raise Bill26Error('官方匹配记录中没有该事件，未提交。', 'EVENT_NOT_FOUND', 409)
            if row['group'] != 'pending':
                return {'status': 'already_acked', 'message': '该事件不在待确认列表，未重复提交。'}
            return None

        return self._write(login_id, 'ackEvent', event_id,
                           lambda client: _safe_result('ackEvent', client.ack_event(event_id)),
                           precheck=precheck)

    def draw(self, login_id, *, confirmed=False, client=None):
        if confirmed is not True:
            raise Bill26Error('抽奖会消耗抽奖券，请确认后再提交。', 'CONFIRM_REQUIRED', 400)

        def precheck(observation):
            if not observation['user']['authorized']:
                return {'status': 'needs_authorization',
                        'message': '官方显示该账号尚未授权同意（authorized=false），未提交抽奖；请先在官方活动页完成“同意”。'}
            tickets = observation['entry']['tickets']
            if tickets is None:
                tickets = (observation.get('prepare') or {}).get('tickets')
            if tickets is None:
                raise Bill26Error('官方未返回抽奖券数量，无法确认，未提交。', 'TICKETS_UNKNOWN', 409)
            if tickets <= 0:
                return {'status': 'no_tickets', 'message': '官方显示抽奖券为 0，未提交抽奖。'}
            if observation['entry']['can_draw'] is False:
                return {'status': 'not_allowed', 'message': '官方当前不允许抽奖（canDraw=false），未提交。'}
            return None

        def action(client):
            result = client.draw()
            summary = _safe_result('draw', result)
            summary['won'] = isinstance(result, dict) and str(result.get('resultStatus')) == 'WIN'
            return summary

        return self._write(login_id, 'draw', 'draw', action, precheck=precheck, client=client)


__all__ = ['Bill26Scheduler', 'CAMPAIGN', 'OPERATIONS', 'SCOPE']
