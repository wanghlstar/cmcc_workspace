"""掼蛋挑战赛调度：只读查询 + 需人工确认的单次抽奖。

本活动包**不提供自动抽奖**。抽奖涉及实物与话费券，且官方 `/diyLottery/lotterySafely`
的成功回执形态尚未实测，写操作只在用户显式二次确认后提交一次；提交前先落盘意图，
结果不确定时保留标记，绝不重放。后台线程只做只读的活动配置刷新。
"""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta
import logging
import re
from threading import Event, RLock, Thread

from features.checkin.client import CheckinError
from recharge.cmcc import SHANGHAI
from workspace.accounts.pool import accounts_load_error
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import bind_regular_executor, feature_running, shutdown_regular_executor
from workspace.http_transport import RequestException
from .client import COMPONENTS, DEFAULT_CAMPAIGN, clean_message

SCOPE = 'guandan'
DEFAULT_SETTINGS = {'enabled': True, 'refresh_time': '09:00'}
CONFIG_REFRESH_HOURS = 6
KINDS = ('refresh', 'draw', 'release')


def _record_key(row):
    if not isinstance(row, dict):
        return str(row)
    return (str(row.get('name') or ''), str(row.get('status') or ''),
            str(row.get('received_at') or ''))


def _new_records(before, after):
    """官方列表中比提交前多出来的记录；相同记录按次数抵消。"""
    known = Counter(_record_key(row) for row in before)
    fresh = []
    for row in after:
        key = _record_key(row)
        if known[key] > 0:
            known[key] -= 1
        else:
            fresh.append(row)
    return fresh


def settings_value(payload):
    if (not isinstance(payload, dict) or type(payload.get('enabled')) is not bool
            or not isinstance(payload.get('refresh_time'), str)
            or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', payload['refresh_time'])):
        raise CheckinError('请填写是否自动查询及正确的北京时间。', 'INVALID_SETTINGS', 400)
    return {key: payload[key] for key in DEFAULT_SETTINGS}


class GuandanScheduler:
    def __init__(self, accounts, factory, storage, *, now=None, executor=None):
        self.accounts, self.factory, self.storage = accounts, factory, storage
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock, self.quit, self.wake, self.thread = RLock(), Event(), Event(), None
        self.executor, self._owns_executor = bind_regular_executor(
            executor, max_workers=4, thread_name_prefix=SCOPE)
        self.running = set()
        self.warning = self.load_error = ''
        self.data = {
            'settings': dict(DEFAULT_SETTINGS),
            'campaign': deepcopy(DEFAULT_CAMPAIGN),
            'observations': {}, 'records': {}, 'pending': {}, 'route_tags': {},
            'config_check_after': None,
        }
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict) or any(
                            not isinstance(saved.get(key), dict)
                            for key in ('settings', 'campaign', 'observations', 'records', 'pending', 'route_tags')):
                        raise ValueError('全民掼蛋挑战赛记录格式无效，已保留原数据。')
                    self.data = {
                        **saved,
                        'settings': {**DEFAULT_SETTINGS, **saved['settings']},
                        'campaign': {**DEFAULT_CAMPAIGN, **saved['campaign']},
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
            if self.storage is not None:
                self.storage.save_activity_data(SCOPE, updated)
            self.data = updated

    def _commit(self, updated):
        if self.storage is not None:
            self.storage.save_activity_data(SCOPE, updated)
        self.data = updated

    # ---------------------------------------------------------------- 对外

    def metadata(self):
        with self.lock:
            campaign = deepcopy(self.data['campaign'])
        now = self.now()
        start = datetime.fromisoformat(campaign['start_at'])
        end = datetime.fromisoformat(campaign['end_at'])
        return {**campaign, 'active': start <= now <= end, 'ended': now > end,
                'server_time': now.isoformat()}

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            rows = [{
                **account,
                'observation': data['observations'].get(account['id']),
                'records': data['records'].get(account['id'], []),
                'pending': data['pending'].get(account['id']),
                'running': account['id'] in self.running,
            } for account in self.accounts()]
        return {'accounts': rows, 'settings': data['settings'], 'campaign': self.metadata(),
                'warning': self.warning, 'server_time': self.now().isoformat()}

    def settings(self, payload):
        values = settings_value(payload)
        self._change(lambda data: data.update(settings=values))
        return {'message': '设置已保存，覆盖全部有效共享账号。'}

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候再退出。', 'ACCOUNT_BUSY', 409)
            updated = deepcopy(self.data)
            for key in ('observations', 'records', 'pending', 'route_tags'):
                updated[key].pop(login_id, None)
            self._commit(updated)

    def queue(self, login_id, kind, *, component_id=None, prize_code=None, confirmed=False):
        if kind not in KINDS or not isinstance(login_id, str) or not login_id:
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        if kind == 'draw':
            if (component_id not in COMPONENTS or not isinstance(prize_code, str)
                    or not prize_code.strip() or confirmed is not True):
                raise CheckinError('请选择抽奖组件与奖品，并确认提交。', 'INVALID_OPERATION', 400)
        if kind == 'release' and confirmed is not True:
            raise CheckinError('请先核实官方抽奖记录，确认没有本次抽奖记录后再解除。', 'CONFIRM_REQUIRED', 400)
        with self.lock:
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            # 只有抽奖会被未核实的意图挡住；刷新只按官方新增记录核实，人工解除需明确确认。
            if kind == 'draw' and self.data['pending'].get(login_id):
                raise CheckinError('上一次抽奖结果尚未核实，请先刷新查询，不会重复提交。',
                                   'SUBMISSION_PENDING', 409)
            if kind == 'release' and not self.data['pending'].get(login_id):
                raise CheckinError('该账号当前没有待核实的抽奖。', 'NO_PENDING', 409)
            self.running.add(login_id)
        try:
            if kind == 'release':
                return self._release(login_id)
            return self.executor.submit(self._work, login_id, kind, component_id, prize_code).result()
        finally:
            with self.lock:
                self.running.discard(login_id)
            self.wake.set()

    # ---------------------------------------------------------------- 执行

    def _work(self, login_id, kind, component_id, prize_code):
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        client = self.factory(login_id)
        try:
            with client.connect():
                if kind == 'refresh':
                    return self._refresh(login_id, client)
                return self._draw(login_id, client, component_id, prize_code)
        except CheckinError as error:
            with self.lock:
                updated = deepcopy(self.data)
                if not getattr(error, 'uncertain', False):
                    updated['pending'].pop(login_id, None)
                observation = updated['observations'].get(login_id) or {}
                observation['error'] = clean_message(error)
                updated['observations'][login_id] = observation
                self._commit(updated)
            raise
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    def _refresh(self, login_id, client):
        observation = client.observe(config=True)
        with self.lock:
            updated = deepcopy(self.data)
            updated['observations'][login_id] = observation
            updated['records'][login_id] = observation['records']
            updated['campaign'] = deepcopy(client.campaign)
            pending = updated['pending'].get(login_id)
            cleared = False
            if isinstance(pending, dict):
                before = pending.get('before_records')
                if isinstance(before, list) and _new_records(before, observation.get('records') or []):
                    updated['pending'].pop(login_id, None)
                    cleared = True
            updated['config_check_after'] = (
                self.now() + timedelta(hours=CONFIG_REFRESH_HOURS)).isoformat()
            self._commit(updated)
        if isinstance(pending, dict):
            message = ('已刷新官方活动状态，官方记录中出现了新的抽奖记录，待核实标记已清除。' if cleared else
                       '已刷新官方活动状态；官方记录中仍没有新增记录，继续保留待核实，不会重复提交。')
        else:
            message = '已刷新官方活动状态。'
        return {'message': message, 'observation': observation,
                'pending_cleared': cleared}

    def _release(self, login_id):
        with self.lock:
            updated = deepcopy(self.data)
            updated['pending'].pop(login_id, None)
            self._commit(updated)
        return {'message': '已解除待核实锁定。请确认官方记录中确实没有本次抽奖；之后再抽奖会作为新的提交。'}

    def _draw(self, login_id, client, component_id, prize_code):
        # 写前落盘意图：一旦提交，结果不确定时保留标记，绝不重放。
        with self.lock:
            intent = {'component_id': component_id, 'prize_code': prize_code,
                      'at': self.now().isoformat(),
                      'before_records': deepcopy(self.data['records'].get(login_id) or [])}
            self._change(lambda data: data['pending'].__setitem__(login_id, intent))
        try:
            result = client.draw(component_id, prize_code, before_submit=lambda: None)
        except CheckinError as error:
            if getattr(error, 'uncertain', False) or not getattr(error, 'definitive_rejection', False):
                # 提交可能已生效，保留意图，交给人工刷新核实。
                self.warning = clean_message(error)
                raise
            self._change(lambda data: data['pending'].pop(login_id, None))
            raise
        with self.lock:
            updated = deepcopy(self.data)
            updated['pending'].pop(login_id, None)
            records = updated['records'].get(login_id) or []
            name = ''
            if isinstance(result, dict):
                name = str(result.get('prizeName') or result.get('name') or '')
            records.insert(0, {'name': name or '官方已受理', 'status': '官方已确认',
                               'received_at': self.now().isoformat()})
            updated['records'][login_id] = records[:100]
            self._commit(updated)
        return {'message': '抽奖已提交，请刷新查看官方结果。', 'result': result}

    # ---------------------------------------------------------------- 后台

    def start(self):
        if self.thread is not None:
            return
        self.thread = Thread(target=self._loop, daemon=True, name='guandan-clock')
        self.thread.start()

    def _loop(self):
        while not self.quit.is_set():
            self.wake.clear()
            try:
                if self.metadata()['ended']:
                    self.quit.set()
                    break
                self._tick()
            except (CheckinError, RequestException, LoginStorageError) as error:
                self.warning = clean_message(error)
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).exception('全民掼蛋挑战赛调度循环异常')
                self.warning = '全民掼蛋挑战赛后台调度发生异常，请查看日志。'
            if self.quit.is_set():
                break
            self.wake.wait(300.0)

    def _tick(self):
        """后台只做只读的事：活动期内按间隔刷新一次官方活动配置。"""
        if self.load_error or accounts_load_error(self.accounts) or not feature_running():
            return
        campaign = self.metadata()
        if not campaign['active']:
            return
        with self.lock:
            due = self.data.get('config_check_after')
            if due and self.now() < datetime.fromisoformat(due):
                return
            enabled, refresh_time = self.data['settings'].get('enabled', True), self.data['settings'].get('refresh_time', '09:00')
        if not enabled or self.now().strftime('%H:%M') < refresh_time:
            return
        login_id = next((account['id'] for account in self.accounts()
                         if account.get('status') == 'active'), None)
        if login_id is None:
            return
        client = self.factory(login_id)
        try:
            with client.connect():
                client.config()
                with self.lock:
                    updated = deepcopy(self.data)
                    updated['campaign'] = deepcopy(client.campaign)
                    updated['config_check_after'] = (
                        self.now() + timedelta(hours=CONFIG_REFRESH_HOURS)).isoformat()
                    self._commit(updated)
                    self.warning = ''
        except (CheckinError, RequestException, LoginStorageError) as error:
            self.warning = clean_message(error)
            with self.lock:
                updated = deepcopy(self.data)
                updated['config_check_after'] = (
                    self.now() + timedelta(hours=CONFIG_REFRESH_HOURS)).isoformat()
                self._commit(updated)
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    def shutdown(self, wait=False):
        self.quit.set()
        self.wake.set()
        if self.thread is not None:
            self.thread.join(timeout=2)
        shutdown_regular_executor(self.executor, owns_executor=self._owns_executor,
                                  wait=wait, cancel_futures=True)
