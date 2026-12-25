"""移动云盘趣玩AI / 会员宠爱礼调度：先查后提交、结果不确定不重放。

幂等判据必须落到**本次动作对应的具体奖品 id / 具体记录**：只有回查命中同一动作的奖品或
记录 id 才允许记 ``claimed``；官方「有任意今日记录 / 有任意已领奖品」只能用于「不再提交」，
不能据此判成功。无法确定时一律记 ``unknown`` 并保留 pending，禁止自动重放。
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime
import time
from threading import RLock

from features.checkin.client import CheckinError
from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError

from activities.cloud_tasks.common import clean_message

from activities.cloud_tasks.device import valid_device_profile

from .client import MCLOUDDAY_ENTRY, NOT_CONNECTED, UNVERIFIED_SUBMIT, VERIFIED_SUBMIT

SCOPE = 'cloud-play'
TARGETS = ('funai', 'mcloudday')
ACTIONS = {
    'funai_lottery': {'target': 'funai', 'period': 'day', 'title': '趣玩AI 抽奖'},
    'gift_receive': {'target': 'mcloudday', 'period': 'month', 'title': '会员宠爱礼 16 日多选一'},
    'blindbox_lottery': {'target': 'mcloudday', 'period': 'day', 'title': '会员宠爱礼 盲盒抽奖'},
}
OFFICIAL_ENTRY = 'https://m.mcloud.139.com/portal/mobilecloud/index.html'


def _period(kind: str, now: datetime) -> str:
    return now.strftime('%Y-%m-%d') if kind == 'day' else now.strftime('%Y-%m')


def _is_today(value, now: datetime) -> bool:
    """官方时间字段口径未核实，只在能明确解析为当天时认定为今日记录。"""
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    day = now.strftime('%Y-%m-%d')
    if text.startswith(day):
        return True
    if text.startswith(now.strftime('%Y%m%d')):
        return True
    if text.isdigit() and len(text) == 13:  # 毫秒时间戳
        try:
            return datetime.fromtimestamp(int(text) / 1000, SHANGHAI).date() == now.date()
        except (OverflowError, OSError, ValueError):
            return False
    return False


def _row_key(row):
    """官方记录行的身份键（奖品 id + 名称 + 时间），用于比对「本次动作新增了哪一行」。"""
    return (str(row.get('prize_id') or ''), str(row.get('name') or ''), str(row.get('won_at') or ''))


def _row_keys(rows):
    return {_row_key(row) for row in rows or [] if isinstance(row, dict)}


# 只认能明确指向「本次动作结果」的 id 字段；泛化的 id 字段（活动 id 等）不作为判据。
_RESULT_ID_KEYS = ('prizeId', 'prizeCode', 'recordId', 'orderId', 'prizeOrderId')


def _response_ids(value, depth=0):
    """从官方写响应中取出本次动作对应的奖品/记录 id；取不到就返回空集合。"""
    ids: set[str] = set()
    if depth > 3:
        return ids
    if isinstance(value, dict):
        for key, item in value.items():
            if key in _RESULT_ID_KEYS and isinstance(item, (str, int)) and not isinstance(item, bool):
                text = str(item).strip()
                if text:
                    ids.add(text)
            else:
                ids |= _response_ids(item, depth + 1)
    elif isinstance(value, list):
        for item in value[:20]:
            ids |= _response_ids(item, depth + 1)
    return ids


class CloudPlayScheduler:
    def __init__(self, accounts, credentials, storage, *, cache=None, now=None, client_factory=None,
                 device_factory=None):
        self.accounts, self.credentials, self.storage = accounts, credentials, storage
        self.cache = cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.client_factory = client_factory
        self.device_factory = device_factory
        self.lock = RLock()
        self.device_lock = RLock()
        self.running: set[str] = set()
        self._devices: dict[str, dict] = {}
        self.warning = self.load_error = ''
        self.data = {'records': {}, 'pending': {}, 'observations': {}, 'devices': {}, 'updated_at': 0}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict) or any(
                            not isinstance(saved.get(key), dict)
                            for key in ('records', 'pending', 'observations')):
                        raise ValueError('移动云盘活动记录格式无效，已保留原数据。')
                    self.data = {
                        'records': deepcopy(saved['records']),
                        'pending': deepcopy(saved['pending']),
                        'observations': deepcopy(saved['observations']),
                        # 设备档案与活动记录同存一个 scope：活动包存储只允许读写自己的 scope。
                        'devices': deepcopy(saved['devices']) if isinstance(saved.get('devices'), dict) else {},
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
            updated.setdefault('devices', {})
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

    def metadata(self):
        now = self.now()
        return {
            'title': '移动云盘·趣玩AI与会员宠爱礼',
            'active': True,
            'ended': False,
            'server_time': now.isoformat(),
            'official_entry': OFFICIAL_ENTRY,
            'gift_entry': MCLOUDDAY_ENTRY,
            'sms_required': True,
            'sms_note': '会员宠爱礼领取需短信验证：① 校验资格 → ② 获取并填写短信验证码 → ③ 提交领取；'
                        '不自动发短信、不自动重发、不重放结果不确定的提交。',
            'device_note': '提交领取需数美设备标识（本地按账号生成并复用，页面不展示）。',
            'write_untested': bool(UNVERIFIED_SUBMIT),
            'not_connected': list(NOT_CONNECTED),
            'unverified_submit': list(UNVERIFIED_SUBMIT),
            'verified_submit': list(VERIFIED_SUBMIT),
        }

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            rows = []
            for account in self._accounts():
                login_id = account.get('id')
                rows.append({
                    'id': login_id,
                    'name': account.get('name') or '',
                    'phone_masked': account.get('phone_masked') or '',
                    'status': account.get('status') or '',
                    'records': data['records'].get(login_id) or {},
                    'pending': data['pending'].get(login_id) or {},
                    'observation': data['observations'].get(login_id),
                    'running': login_id in self.running,
                })
        return {
            'accounts': rows,
            'campaign': self.metadata(),
            'actions': [{'key': key, **value} for key, value in ACTIONS.items()],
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
            self._change(lambda data: [data['records'].pop(login_id, None),
                                       data['pending'].pop(login_id, None),
                                       data['observations'].pop(login_id, None)])
        self._forget_device(login_id)

    def start(self):
        pass

    def shutdown(self, wait=True):
        pass

    # ---------------------------------------------------------------- 账号

    def _client(self, login_id):
        if self.client_factory is None:
            raise CheckinError('未配置云盘活动客户端。', 'CLIENT_UNAVAILABLE', 500)
        return self.client_factory(login_id)

    def _account(self, login_id):
        account = next((item for item in self._accounts() if item.get('id') == login_id), None)
        if account is None:
            raise CheckinError('账号不在共享账号池中。', 'ACCOUNT_NOT_FOUND', 404)
        if account.get('status') != 'active':
            raise CheckinError('账号尚未就绪，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _enter(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            self.running.add(login_id)

    def _leave(self, login_id):
        with self.lock:
            self.running.discard(login_id)

    # ---------------------------------------------------------------- 查询

    def _observe(self, client, target):
        """只读查询官方状态；不提交任何业务操作。"""
        if target == 'funai':
            module = client.funai_module()
            return {
                'target': 'funai',
                'module': module,
                'prizes': client.funai_prizes(),
                'prize_list': client.funai_prize_list(),
                'checked_at': time.time(),
            }
        gifts = client.gift_list()
        return {
            'target': 'mcloudday',
            'gifts': gifts,
            'received_prize_ids': sorted({row['prize_id'] for row in gifts if row['received']}),
            'blindbox_records': client.blindbox_records(),
            'checked_at': time.time(),
        }

    def _rows(self, action, observation):
        if action == 'funai_lottery':
            rows = observation.get('prizes') or []
        elif action == 'blindbox_lottery':
            rows = observation.get('blindbox_records') or []
        else:
            return []
        return [row for row in rows if isinstance(row, dict)]

    def _satisfied(self, action, observation, prize_id=None):
        """官方状态是否已表明**本次动作**完成（幂等判据，必须落到具体奖品 id）。"""
        if action != 'gift_receive':
            # 抽奖：官方「有任意今日记录」无法确认是本次动作产生的，一律不算完成。
            return False
        if not isinstance(prize_id, str) or not prize_id.strip():
            return False
        target = prize_id.strip()
        # 16 日多选一：只有本次要领的那个奖品被官方标记为已领取，才算完成。
        return target in {str(item) for item in observation.get('received_prize_ids') or []}

    def _blocks(self, action, observation, prize_id=None):
        """官方状态是否表明今天/本月已做过同类动作（只用于「不再提交」，不能据此记 claimed）。"""
        if action == 'gift_receive':
            return self._satisfied(action, observation, prize_id)
        return any(_is_today(row.get('won_at'), self.now()) for row in self._rows(action, observation))

    def _confirmed(self, action, before, after, response, prize_id=None):
        """回查是否命中**本次动作**对应的奖品/记录；无法确定时一律返回 False。"""
        if action == 'gift_receive':
            if not isinstance(prize_id, str) or not prize_id.strip():
                return False
            target = prize_id.strip()
            now_ids = {str(item) for item in after.get('received_prize_ids') or []}
            before_ids = {str(item) for item in before.get('received_prize_ids') or []}
            # 必须是本次动作之后新出现的「同一个奖品」，不能凭任意已领奖品判成功。
            return target in now_ids and target not in before_ids
        before_keys = _row_keys(self._rows(action, before))
        new_rows = [row for row in self._rows(action, after) if _row_key(row) not in before_keys]
        if not new_rows:
            return False
        ids = _response_ids(response)
        if ids:
            # 官方写响应给出了本次动作的奖品/记录 id：回查必须命中同一个 id。
            return any(str(row.get('prize_id') or '').strip() in ids for row in new_rows)
        # 写响应没有可核对的 id：只有新增行且官方时间明确落在今天，才算本次动作的结果。
        return any(_is_today(row.get('won_at'), self.now()) for row in new_rows)

    def query(self, login_id, target):
        if target not in TARGETS or not isinstance(login_id, str) or not login_id:
            raise CheckinError('请选择账号及查询对象。', 'INVALID_OPERATION', 400)
        account = self._account(login_id)
        self._enter(login_id)
        try:
            client = self._client(login_id)
            with client.connect():
                observation = self._observe(client, target)
            observation['phone_masked'] = account.get('phone_masked') or ''
            self._change(lambda data: data['observations'].__setitem__(login_id, observation))
            return {'status': 'checked', 'observation': observation,
                    'message': '已读取官方状态，未提交任何操作。'}
        finally:
            self._leave(login_id)

    # ---------------------------------------------------------------- 提交

    def submit(self, login_id, action, *, prize_id=None, confirmed=False,
               sms_code=None, sms_seq=None, order_id=None):
        if action not in ACTIONS or not isinstance(login_id, str) or not login_id:
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        if confirmed is not True:
            raise CheckinError('提交会真实改变账号状态，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        spec = ACTIONS[action]
        if action == 'gift_receive' and (not isinstance(prize_id, str) or not prize_id.strip()):
            raise CheckinError('请先选择要领取的奖品。', 'INVALID_OPERATION', 400)
        if action == 'gift_receive' and (not isinstance(sms_code, str) or not sms_code.strip()):
            raise CheckinError('提交领取必须填写短信验证码；请先获取并填写验证码。', 'SMS_CODE_REQUIRED', 400)
        account = self._account(login_id)
        period = _period(spec['period'], self.now())
        with self.lock:
            pending = (self.data['pending'].get(login_id) or {}).get(action)
            if isinstance(pending, dict) and pending.get('period') == period:
                raise CheckinError('该操作存在待核实记录，请先到官方页面核对；不会自动重放。',
                                   'SUBMISSION_PENDING', 409)
            record = (self.data['records'].get(login_id) or {}).get(action)
            if isinstance(record, dict) and record.get('period') == period and record.get('status') == 'claimed':
                return {'status': 'already_claimed', 'record': record,
                        'message': '官方记录已确认完成，未重复提交。'}
        self._enter(login_id)
        try:
            client = self._client(login_id)
            with client.connect():
                before = self._observe(client, spec['target'])
                if self._satisfied(action, before, prize_id):
                    record = self._record(login_id, action, period, account, 'claimed',
                                          verified_by='official_query', prize_id=prize_id)
                    self._change(lambda data: [
                        data['records'].setdefault(login_id, {}).__setitem__(action, record),
                        data['pending'].get(login_id, {}).pop(action, None),
                    ])
                    return {'status': 'already_claimed', 'record': record,
                            'message': '官方状态已显示完成，未提交。'}
                if self._blocks(action, before, prize_id):
                    # 官方已有同类记录，但无法确认属于本次动作：不提交、不记 claimed，保留待核实。
                    record = self._record(login_id, action, period, account, 'unknown',
                                          error='官方已显示同类记录，但无法确认是否属于本次操作；未提交，也未标记为已领取。',
                                          prize_id=prize_id)
                    self._change(lambda data: [
                        data['records'].setdefault(login_id, {}).__setitem__(action, record),
                        data['pending'].setdefault(login_id, {}).__setitem__(action, {
                            'period': period, 'phone_masked': account.get('phone_masked') or '',
                            'prize_id': prize_id or '', 'reason': 'ambiguous_official_state',
                            'created_at': time.time(),
                        }),
                    ])
                    return {'status': 'unknown', 'record': record,
                            'message': '官方已显示同类记录，但无法确认是否属于本次操作；未提交，已保留待核实。'}
                baseline = self._baseline(action, before)
                device_id = ''
                if action == 'gift_receive':
                    # 官方预检：不符合资格或官方拒绝时**不得提交**；预检不改状态、不落 pending。
                    precheck = client.gift_verify(prize_id)
                    if not precheck.get('eligible'):
                        raise CheckinError(precheck.get('message') or '该账号不符合本次活动资格，未提交。',
                                           'NOT_ELIGIBLE', 409)
                    # 数美设备档案按账号生成并复用；取不到就不提交（页面会给出明确提示）。
                    profile = self._device(login_id)
                    device_id = profile['deviceId']
                    setter = getattr(client, 'set_device', None)
                    if setter is not None:
                        setter(profile)
                # 意图先落盘，再提交官方接口；结果不确定时保留 pending。
                self._change(lambda data: data['pending'].setdefault(login_id, {}).__setitem__(action, {
                    'period': period, 'phone_masked': account.get('phone_masked') or '',
                    'prize_id': prize_id or '', 'baseline': baseline, 'created_at': time.time(),
                }))
                try:
                    response = self._write(client, action, prize_id, sms_code=sms_code, sms_seq=sms_seq,
                                           order_id=order_id, device_id=device_id)
                except CheckinError as error:
                    if error.uncertain:
                        record = self._record(login_id, action, period, account, 'unknown',
                                              error=clean_message(error), prize_id=prize_id)
                        self._change(lambda data: data['records'].setdefault(login_id, {})
                                     .__setitem__(action, record))
                        return {'status': 'unknown', 'record': record,
                                'message': '提交中断，结果不确定；已保留待核实，不会自动重试。'}
                    # 明确拒绝：只有回查命中本次动作的具体奖品才可记 claimed，抽奖不得凭任意记录判成功。
                    try:
                        after = self._observe(client, spec['target'])
                    except CheckinError as recheck_error:
                        record = self._record(login_id, action, period, account, 'unknown',
                                              error=clean_message(recheck_error), prize_id=prize_id)
                        self._change(lambda data: data['records'].setdefault(login_id, {})
                                     .__setitem__(action, record))
                        return {'status': 'unknown', 'record': record,
                                'message': '提交被拒绝且回查失败，结果待核实；已保留待核实，不会自动重试。'}
                    if action == 'gift_receive' and self._confirmed(action, before, after, None, prize_id):
                        record = self._record(login_id, action, period, account, 'claimed',
                                              verified_by='official_recheck', prize_id=prize_id)
                        self._change(lambda data: [
                            data['records'].setdefault(login_id, {}).__setitem__(action, record),
                            data['pending'].get(login_id, {}).pop(action, None),
                        ])
                        return {'status': 'claimed', 'record': record,
                                'message': '提交被拒绝，但官方回查显示该奖品已领取。'}
                    self._change(lambda data: data['pending'].get(login_id, {}).pop(action, None))
                    raise
                try:
                    after = self._observe(client, spec['target'])
                except CheckinError as recheck_error:
                    # 已提交但回查失败：不得当作未提交，保留 pending。
                    record = self._record(login_id, action, period, account, 'unknown',
                                          error=clean_message(recheck_error), prize_id=prize_id)
                    self._change(lambda data: data['records'].setdefault(login_id, {})
                                 .__setitem__(action, record))
                    return {'status': 'unknown', 'record': record,
                            'message': '已提交，但回查官方状态失败，结果待核实；已保留待核实，不会自动重试。'}
                if self._confirmed(action, before, after, response, prize_id):
                    record = self._record(login_id, action, period, account, 'claimed',
                                          verified_by='official_recheck', prize_id=prize_id)
                    self._change(lambda data: [
                        data['records'].setdefault(login_id, {}).__setitem__(action, record),
                        data['pending'].get(login_id, {}).pop(action, None),
                    ])
                    return {'status': 'claimed', 'record': record,
                            'message': '提交完成，并已回查官方记录命中本次操作的奖品。'}
                record = self._record(login_id, action, period, account, 'unknown',
                                      error='官方已响应，但回查未命中本次操作对应的奖品或记录，请到官方页面核对。',
                                      prize_id=prize_id)
                self._change(lambda data: data['records'].setdefault(login_id, {})
                             .__setitem__(action, record))
                return {'status': 'unknown', 'record': record,
                        'message': '官方已响应但未确认结果，已保留待核实，不会自动重试。'}
        finally:
            self._leave(login_id)

    def clear_pending(self, login_id, action, *, confirmed=False):
        """用户在官方页面核对后，手动解除待核实标记（不会补发任何请求）。"""
        if action not in ACTIONS or not isinstance(login_id, str) or not login_id:
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        if confirmed is not True:
            raise CheckinError('请确认已在官方页面核对结果。', 'CONFIRM_REQUIRED', 400)
        period = _period(ACTIONS[action]['period'], self.now())
        with self.lock:
            pending = (self.data['pending'].get(login_id) or {}).get(action)
            if not isinstance(pending, dict) or pending.get('period') != period:
                raise CheckinError('当前没有待核实的提交。', 'NOTHING_PENDING', 409)
        self._change(lambda data: data['pending'].get(login_id, {}).pop(action, None))
        return {'status': 'cleared', 'message': '已解除待核实标记，未发起任何官方请求。'}

    # ---------------------------------------------------------------- 预检 / 验证码 / 设备

    def precheck(self, login_id, prize_id, *, confirmed=False):
        """领取预检（官方 ``gift/verify``）：不落 pending、不写 records、不提交领取。"""
        if not isinstance(login_id, str) or not login_id or not isinstance(prize_id, str) \
                or not prize_id.strip():
            raise CheckinError('请选择账号及要领取的奖品。', 'INVALID_OPERATION', 400)
        if confirmed is not True:
            raise CheckinError('预检会向官方发起一次资格校验请求，请确认后再执行。', 'CONFIRM_REQUIRED', 400)
        self._account(login_id)
        self._enter(login_id)
        try:
            client = self._client(login_id)
            with client.connect():
                result = client.gift_verify(prize_id)
        finally:
            self._leave(login_id)
        return {'ok': bool(result.get('ok')), 'code': result.get('code'), 'message': result.get('message') or '',
                'need_sms': bool(result.get('need_sms')), 'eligible': bool(result.get('eligible')),
                'prize_id': prize_id}

    def send_sms(self, login_id, prize_id, *, confirmed=False):
        """用户主动触发的发验证码（官方 ``gift/getSmsCode``）：不落 pending、不写 records、
        不自动重试、不自动重发。返回的 smsSeq/orderId 只交给当前页面，不落盘。"""
        if not isinstance(login_id, str) or not login_id or not isinstance(prize_id, str) \
                or not prize_id.strip():
            raise CheckinError('请选择账号及要领取的奖品。', 'INVALID_OPERATION', 400)
        if confirmed is not True:
            raise CheckinError('发送验证码会向该账号手机下发短信，请确认后再执行。', 'CONFIRM_REQUIRED', 400)
        self._account(login_id)
        self._enter(login_id)
        try:
            client = self._client(login_id)
            with client.connect():
                result = client.gift_sms_code(prize_id)
        finally:
            self._leave(login_id)
        return {'ok': True, 'code': 0, 'message': result.get('message') or '',
                'sms_seq': result.get('sms_seq') or '', 'order_id': result.get('order_id') or '',
                'prize_id': prize_id}

    def _device(self, login_id):
        """按账号取数美设备档案：内存缓存 → 活动记录里的 devices → 首次生成；失败则拒绝提交领取。

        活动包存储只允许读写自己的 scope（ActivityPackageStorage._state_key），所以设备档案
        必须与活动记录存在同一个 scope 里，不能另开一个 scope。
        """
        with self.device_lock:
            cached = self._devices.get(login_id)
            if isinstance(cached, dict) and valid_device_profile(cached):
                return cached
            with self.lock:
                stored = self.data.get('devices') if isinstance(self.data.get('devices'), dict) else {}
            profile = stored.get(login_id)
            if not (isinstance(profile, dict) and valid_device_profile(profile)):
                profile = self._generate_device(login_id)
                if self.storage is not None:
                    try:
                        self._change(lambda data: data.setdefault('devices', {}).__setitem__(login_id, profile))
                    except LoginStorageError as error:
                        raise CheckinError(f'保存设备档案失败：{error}', 'DEVICE_STORAGE_ERROR', 500) from error
            self._devices[login_id] = profile
            return profile

    def _generate_device(self, login_id):
        if self.device_factory is not None:
            profile = self.device_factory(login_id)
        else:
            # 内嵌 V8 采集数美设备；环境不可用时抛出明确错误，绝不带空 deviceId 提交。
            from activities.cloud_tasks.device import generate_device_profile
            profile = generate_device_profile(login_id)
        if not (isinstance(profile, dict) and valid_device_profile(profile)):
            raise CheckinError('未取得有效的数美设备标识，已拒绝提交领取。', 'DEVICE_CAPTURE_INVALID', 502)
        return profile

    def _forget_device(self, login_id):
        """账号移除时一并丢弃其数美设备档案，不留下与账号关联的数据；清理失败不阻塞账号移除。"""
        with self.device_lock:
            self._devices.pop(login_id, None)
            if self.storage is None:
                return
            with self.lock:
                stored = self.data.get('devices') if isinstance(self.data.get('devices'), dict) else {}
                if login_id not in stored:
                    return
            try:
                self._change(lambda data: data.get('devices', {}).pop(login_id, None))
            except LoginStorageError:
                return

    # ---------------------------------------------------------------- 辅助

    def _write(self, client, action, prize_id, *, sms_code=None, sms_seq=None, order_id=None, device_id=None):
        if action == 'funai_lottery':
            return client.funai_lottery()
        if action == 'blindbox_lottery':
            return client.blindbox_lottery()
        return client.gift_receive(prize_id, sms_code=sms_code, sms_seq=sms_seq,
                                   order_id=order_id, device_id=device_id)

    def _baseline(self, action, observation):
        """提交前的官方状态快照（按行身份记录，供人工核对；不作为成功判据）。"""
        if action == 'gift_receive':
            return {'received': sorted({str(item) for item in observation.get('received_prize_ids') or []})}
        return {'rows': [list(key) for key in sorted(_row_keys(self._rows(action, observation)))]}

    def _record(self, login_id, action, period, account, status, *, verified_by='', error='', prize_id=None):
        return {
            'status': status,
            'period': period,
            'title': ACTIONS[action]['title'],
            'phone_masked': account.get('phone_masked') or '',
            'prize_id': prize_id or '',
            'verified_by': verified_by,
            'error': error,
            'checked_at': time.time(),
        }
