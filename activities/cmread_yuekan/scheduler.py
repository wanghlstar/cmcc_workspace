"""咪咕悦看随行调度：只读查询、受控领取、pending 幂等与结果核对。"""
from __future__ import annotations

import time
from copy import deepcopy
from datetime import datetime
from threading import Event, RLock, Thread

from .client import (COUPON_ARRIVAL_NOTE, MANUAL_VERIFICATION_NOTE, PLUGINS, RESULT_IDEMPOTENT,
                     RESULT_NOT_LOGIN, RESULT_OK, RESULT_SOLD_OUT, RULES, SHANGHAI, CmreadClient,
                     CmreadError, clean_message, parse_plugin)

SCOPE = 'cmread-yuekan'
SESSION_SCOPE = 'cmread-yuekan:session'
KINDS = ('query', 'claim')
MAX_CLAIMS = 60
DEFAULT_SETTINGS = {'enabled': True, 'time': '09:05'}


def _key(login_id, plugin_id):
    return f'{login_id}:{plugin_id}'


def period_key(plugin_id, now):
    """1026687 每周一次（ISO 周），1026688 每日一次。"""
    if PLUGINS.get(plugin_id, {}).get('cycle') == 'weekly':
        year, week, _ = now.isocalendar()
        return f'{year}-W{week:02d}'
    return now.strftime('%Y-%m-%d')


def _changed(before, after):
    for field in ('drawed_times', 'daily_left', 'draw_left'):
        old, new = before.get(field), after.get(field)
        if isinstance(old, int) and isinstance(new, int) and old != new:
            return True
    return False


def _exhausted(plugin_id, state):
    daily_left, draw_left, drawed = state.get('daily_left'), state.get('draw_left'), state.get('drawed_times')
    if isinstance(daily_left, int) and daily_left <= 0:
        return True
    if PLUGINS.get(plugin_id, {}).get('needs_draw_left') and isinstance(draw_left, int) and draw_left <= 0:
        return True
    return isinstance(drawed, int) and drawed >= 1


def _outcome(status, data, message=''):
    prize_type = data.get('prizeType')
    try:
        prize_type = int(str(prize_type))
    except (TypeError, ValueError):
        prize_type = None
    winning = str(data.get('isWinning') or '') == '1'
    return {
        'status': status,
        'winning': winning,
        'prize_type': prize_type,
        'prize_name': clean_message(data.get('prizeName') or data.get('prizeDesc') or ''),
        'coupon': prize_type in (36, 37),
        'note': COUPON_ARRIVAL_NOTE if prize_type in (36, 37) else '',
        'raw_message': clean_message(data.get('messageDesc') or message or ''),
    }


class CmreadScheduler:
    def __init__(self, accounts, credentials, storage, *, cache=None, now=None, client_factory=None):
        self.accounts, self.credentials, self.storage = accounts, credentials, storage
        self.cache = cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.client_factory = client_factory
        self.lock = RLock()
        self.running = set()
        self.warning = self.load_error = ''
        self._stop = Event()
        self._thread = None
        self.data = {'observations': {}, 'pending': {}, 'claims': {}, 'auto': {},
                     'settings': dict(DEFAULT_SETTINGS), 'updated_at': 0}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict):
                        raise ValueError('咪咕悦看随行记录格式无效，已保留原数据。')
                    self.data = {
                        'observations': deepcopy(saved.get('observations') or {}),
                        'pending': deepcopy(saved.get('pending') or {}),
                        'claims': deepcopy(saved.get('claims') or {}),
                        'auto': deepcopy(saved.get('auto') or {}),
                        'settings': {**DEFAULT_SETTINGS, **(saved.get('settings') or {})},
                        'updated_at': saved.get('updated_at') if isinstance(saved.get('updated_at'), (int, float)) else 0,
                    }
            except Exception as error:  # noqa: BLE001 - 存储异常只提示，不阻断只读
                self.load_error = self.warning = clean_message(error)

    # ------------------------------------------------------------ 存储
    def _change(self, edit):
        with self.lock:
            if self.load_error:
                raise CmreadError(self.load_error, 'STORAGE_ERROR', 500)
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

    def _account(self, login_id):
        account = next((item for item in self._accounts() if item.get('id') == login_id), None)
        if account is None:
            raise CmreadError('账号不在共享账号池中。', 'ACCOUNT_NOT_FOUND', 404)
        if account.get('status') != 'active':
            raise CmreadError('账号尚未就绪，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _client(self, login_id):
        if self.client_factory is not None:
            return self.client_factory(login_id)
        # 客户端按 credentials(login_id) 取凭据快照；回调必须带账号参数，否则线上建会话会 TypeError。
        return CmreadClient(login_id, credentials=lambda account_id: self.credentials(account_id),
                            storage=self.storage, session_scope=SESSION_SCOPE)

    # ------------------------------------------------------------ 对外
    def plugins(self):
        now = self.now()
        return [{'id': pid, 'title': meta['title'], 'cycle': meta['cycle'],
                 'period_label': meta['period_label'], 'period': period_key(pid, now)}
                for pid, meta in PLUGINS.items()]

    def metadata(self):
        # 导航按顶层 active 判定是否展示入口，必须为 True。
        return {'id': SCOPE, 'title': '咪咕悦看随行', 'active': True, 'plugins': self.plugins(),
                'settings': dict(self.data['settings']), 'rules': list(RULES)}

    def settings(self):
        with self.lock:
            return dict(self.data['settings'])

    def set_settings(self, *, enabled=None, time_text=None):
        def edit(data):
            if isinstance(enabled, bool):
                data['settings']['enabled'] = enabled
            if isinstance(time_text, str) and len(time_text) == 5 and time_text[2] == ':':
                hour, minute = time_text[:2], time_text[3:]
                if hour.isdigit() and minute.isdigit() and int(hour) < 24 and int(minute) < 60:
                    data['settings']['time'] = time_text

        self._change(edit)
        return self.settings()

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            now = self.now()
            rows = []
            for account in self._accounts():
                login_id = account.get('id')
                states = {}
                for pid in PLUGINS:
                    key = _key(login_id, pid)
                    claims = data['claims'].get(key, [])
                    period = period_key(pid, now)
                    states[pid] = {
                        'observation': data['observations'].get(key),
                        'pending': data['pending'].get(key),
                        'claims': claims[-10:],
                        'running': key in self.running,
                        'period': period,
                        'done': any(row.get('period') == period and row.get('confirmed') for row in claims),
                    }
                rows.append({'id': login_id, 'name': account.get('name') or '',
                             'phone_masked': account.get('phone_masked') or '',
                             'status': account.get('status') or '', 'plugins': states})
        return {'plugins': self.plugins(), 'accounts': rows, 'settings': dict(data['settings']),
                'rules': list(RULES), 'server_time': now.isoformat(), 'warning': self.warning,
                'manual_verification_note': MANUAL_VERIFICATION_NOTE}

    def busy_login(self, login_id):
        with self.lock:
            return any(key.startswith(f'{login_id}:') for key in self.running)

    def forget(self, login_id):
        with self.lock:
            if self.busy_login(login_id):
                raise CmreadError('该账号正在处理，请稍候再退出。', 'ACCOUNT_BUSY', 409)
            prefix = f'{login_id}:'

            def edit(data):
                for bucket in ('observations', 'pending', 'claims', 'auto'):
                    for key in [item for item in data[bucket] if item.startswith(prefix)]:
                        data[bucket].pop(key, None)

            self._change(edit)
        if self.storage is not None:
            self.storage.delete_credentials(login_id=login_id, scope=SESSION_SCOPE)

    # ------------------------------------------------------------ 后台（默认关闭）
    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = Thread(target=self._loop, name='cmread-yuekan-auto', daemon=True)
        self._thread.start()

    def shutdown(self, wait=True):
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and wait:
            thread.join(timeout=5)

    def _loop(self):
        while not self._stop.wait(30):
            try:
                self._auto_tick()
            except Exception as error:  # noqa: BLE001 - 后台任务不因单次失败退出
                self.warning = clean_message(error)

    def _auto_tick(self):
        settings = self.settings()
        if not settings.get('enabled'):
            return
        now = self.now()
        if now.strftime('%H:%M') < str(settings.get('time') or DEFAULT_SETTINGS['time']):
            return
        for account in self._accounts():
            if account.get('status') != 'active':
                continue
            for pid in PLUGINS:
                self._auto_one(account.get('id'), pid, now)

    def _auto_one(self, login_id, pid, now):
        key = _key(login_id, pid)
        period = period_key(pid, now)
        with self.lock:
            if key in self.running or self.data['pending'].get(key):
                return
            if self.data['auto'].get(key) == period:
                return
            if any(row.get('period') == period and row.get('confirmed')
                   for row in self.data['claims'].get(key, [])):
                return
        # 自动资格检查/提交每个周期只做一次，先落盘再执行，避免失败后循环重试。
        self._change(lambda data: data['auto'].__setitem__(key, period))
        try:
            self.run(login_id, 'claim', plugin=pid, confirmed=True)
        except CmreadError as error:
            self.warning = clean_message(error)

    # ------------------------------------------------------------ 账号操作
    def run(self, login_id, kind, *, plugin=None, confirmed=False):
        if kind not in KINDS or not isinstance(login_id, str) or not login_id:
            raise CmreadError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        if plugin is not None and plugin not in PLUGINS:
            raise CmreadError('请选择有效的活动。', 'INVALID_OPERATION', 400)
        if kind == 'claim' and confirmed is not True:
            raise CmreadError('领取会消耗账号的参与次数，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        self._account(login_id)
        targets = [plugin] if plugin else list(PLUGINS)
        keys = [_key(login_id, pid) for pid in targets]
        with self.lock:
            if any(key in self.running for key in keys):
                raise CmreadError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            if kind == 'claim' and any(isinstance(self.data['pending'].get(key), dict) for key in keys):
                raise CmreadError('上次领取结果尚未核实，请先查询核对，不会重复提交。',
                                  'SUBMISSION_PENDING', 409)
            self.running.update(keys)
        try:
            client = self._client(login_id)
            if kind == 'query':
                return self._query(client, login_id, targets)
            results = []
            for pid in targets:
                try:
                    results.append(self._claim(client, login_id, pid))
                except CmreadError as error:
                    # 门禁/会话类错误：请求未发出，页面直接展示原因，不写 pending。
                    results.append({'status': 'blocked', 'plugin': pid, 'code': error.code,
                                    'message': clean_message(error)})
            if len(results) == 1:
                return {**results[0], 'plugin': targets[0]}
            return {'status': 'batch', 'results': results,
                    'message': ' '.join(item.get('message', '') for item in results).strip()}
        finally:
            with self.lock:
                self.running.difference_update(keys)

    def _observation(self, state):
        return {**state, 'checked_at': self.now().isoformat()}

    def _query(self, client, login_id, targets):
        raw = client.fetch()
        states = {pid: parse_plugin(raw, pid) for pid in PLUGINS}
        observations = {pid: self._observation(states[pid]) for pid in targets}

        def edit(data):
            for pid, observation in observations.items():
                data['observations'][_key(login_id, pid)] = observation

        self._change(edit)
        messages, status = [], 'checked'
        for pid in targets:
            key = _key(login_id, pid)
            with self.lock:
                pending = deepcopy(self.data['pending'].get(key))
            if not isinstance(pending, dict):
                continue
            confirmed = self._reconcile(pid, pending, states[pid])
            if confirmed is None:
                status = 'pending'
                messages.append('「%s」上次领取结果仍未核实，官方次数未变化；不会重复提交。'
                                % PLUGINS[pid]['title'])
                continue
            self._save_claim(key, confirmed)
            self._change(lambda data, key=key: data['pending'].pop(key, None))
            status = 'reconciled'
            messages.append('「%s」已按官方状态核对上次领取结果。' % PLUGINS[pid]['title'])
        for pid in targets:
            if not states[pid]['service_available']:
                messages.append('「%s」插件服务不可用（%s）。'
                                % (PLUGINS[pid]['title'], states[pid]['service_status']))
            elif states[pid]['is_verify'] == '1':
                messages.append('「%s」%s' % (PLUGINS[pid]['title'], MANUAL_VERIFICATION_NOTE))
        return {'status': status, 'plugins': {pid: observations[pid] for pid in targets},
                'message': ' '.join(messages) or '已查询官方活动状态。'}

    def _claim(self, client, login_id, pid):
        key = _key(login_id, pid)
        now = self.now()
        period = period_key(pid, now)
        with self.lock:
            claims = self.data['claims'].get(key, [])
        if any(row.get('period') == period and row.get('confirmed') for row in claims):
            return {'status': 'already_done', 'period': period,
                    'message': '本周期（%s）已确认领取完成，不会重复提交。' % period}
        attempt = {'attempt_id': time.time_ns(), 'created_at': now.isoformat(), 'period': period,
                   'before': None, 'outcome': None}
        # 先落盘意图，再发官方写请求。
        self._change(lambda data: data['pending'].__setitem__(key, attempt))
        submitted = []
        try:
            result = client.claim(pid, before_submit=lambda: submitted.append(True))
        except CmreadError as error:
            if error.uncertain or submitted:
                return {'status': 'unknown', 'period': period,
                        'message': '领取结果不确定，已保留待核实记录；不会自动重试。'
                                   + clean_message(error)}
            self._change(lambda data: data['pending'].pop(key, None))
            raise
        except Exception:
            if not submitted:
                self._change(lambda data: data['pending'].pop(key, None))
            raise
        before = result.get('before') or {}
        outcome = _outcome(result.get('status'), result.get('data') or {}, result.get('message'))
        attempt = {**attempt, 'before': before, 'outcome': outcome, 'url_status': result.get('status')}
        self._change(lambda data: data['pending'].__setitem__(key, attempt))
        if result.get('status') == RESULT_NOT_LOGIN:
            # 官方明确判定未登录：本次没有生效，撤销意图，下一次只读按需恢复会话。
            self._change(lambda data: data['pending'].pop(key, None))
            raise CmreadError('活动会话已失效，本次领取未提交；请重新查询。', 'SESSION_EXPIRED', 409)
        try:
            after = client.state(pid)
        except CmreadError as error:
            self.warning = clean_message(error)
            return {'status': 'unknown', 'period': period, 'outcome': outcome,
                    'message': '官方已返回回执，但未能复查次数；请查询核对，不会自动重试。'}
        confirmed = self._reconcile(pid, attempt, after)
        if (confirmed is None and result.get('status') == RESULT_SOLD_OUT
                and not _changed(before, after)):
            # 官方明确提示今日奖品已抽完，且只读复查次数未变化：本次提交未生效，
            # 撤销待核实记录并原样带出官方提示；同时撤销本周期自动标记，次日库存刷新后可再试一次。
            self._change(lambda data: [data['pending'].pop(key, None), data['auto'].pop(key, None),
                                       data['observations'].__setitem__(key, self._observation(after))])
            return {'status': 'rejected', 'period': period, 'outcome': outcome,
                    'message': outcome.get('raw_message') or '官方提示今日奖品已抽完，下次再来吧。'}
        if confirmed is None:
            note = ('官方返回 %s（疑为已领取/次数已用），只读复查未见次数变化；'
                    '已保留待核实记录，不会重复提交。' % RESULT_IDEMPOTENT
                    if result.get('status') == RESULT_IDEMPOTENT else
                    '官方已返回回执，但次数尚未同步；请查询核对，不会重复提交。')
            return {'status': 'unknown', 'period': period, 'outcome': outcome, 'message': note}
        self._save_claim(key, {**confirmed, 'period': period})
        self._change(lambda data: [
            data['pending'].pop(key, None),
            data['observations'].__setitem__(key, self._observation(after)),
        ])
        return {'status': 'claimed', 'period': period, 'outcome': confirmed,
                'message': self._claim_message(confirmed)}

    @staticmethod
    def _claim_message(outcome):
        if outcome.get('status') == 'already':
            return '官方显示本周期次数已用完或已领取，未重复提交。'
        if outcome.get('winning'):
            return '领取成功。' + (outcome.get('note') or '请在中国移动客户端-我的-卡券核对。')
        return '官方已处理本次请求，但未中奖。'

    def _reconcile(self, pid, pending, after):
        """只读复查确认：次数变化、已无剩余次数，或回执本身给出中奖/奖品类型。"""
        before = pending.get('before') or {}
        outcome = pending.get('outcome') or {}
        if _changed(before, after):
            return {**outcome, 'confirmed': True, 'verified_by': 'official_counts'}
        if _exhausted(pid, after):
            if outcome.get('status') == RESULT_OK and outcome.get('winning'):
                return {**outcome, 'confirmed': True, 'verified_by': 'official_receipt'}
            return {**outcome, 'status': 'already', 'winning': None, 'confirmed': True,
                    'verified_by': 'official_exhausted'}
        if outcome.get('status') == RESULT_OK and (outcome.get('winning') or outcome.get('prize_type')):
            return {**outcome, 'confirmed': True, 'verified_by': 'official_receipt'}
        return None

    def _save_claim(self, key, outcome):
        def edit(data):
            rows = [*data['claims'].get(key, []), {**outcome, 'saved_at': self.now().isoformat()}]
            data['claims'][key] = rows[-MAX_CLAIMS:]

        self._change(edit)
