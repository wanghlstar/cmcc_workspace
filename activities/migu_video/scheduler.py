"""咪咕视频「冰雪绽FUN」调度：只读查询、用户确认后提交、结果核对与幂等。

状态机（每个账号、每个项目 kind）：
* ``unknown``      尚未查询或上次结果不确定（保留 pending，不重放）
* ``available``    官方查询可判断且未领取
* ``claimed``      官方查询确认已领取（幂等判据，不再提交）
* ``manual``       官方要求图形码/短信等人工验证，当天停止自动提交
* ``pending``      已提交意图但结果未核实，禁止再次提交
* ``rejected``     官方明确拒绝本次提交（未产生领取），可再次查询后重试
* ``ineligible``   官方预检/雪球余额确认不符合活动资格，当天不再提交，也不重复做资格检查
"""
from copy import deepcopy
from datetime import datetime
import time
from threading import RLock

from features.checkin.client import CheckinClient, CheckinError
from recharge.cmcc import SHANGHAI
from workspace.accounts.storage import LoginStorageError
from .client import (CAPABILITIES, CLAIMS, ENTRY, MiguVideoClient, clean_message, has_ware)

SCOPE = 'migu-video'
KINDS = ('check', 'claim-traffic', 'claim-lottery')
CLAIM_KINDS = ('claim-traffic', 'claim-lottery')


def _today(now):
    return now.strftime('%Y-%m-%d')


class MiguVideoScheduler:
    def __init__(self, accounts, credentials, storage, *, cache=None, now=None, client_factory=None):
        self.accounts, self.credentials, self.storage = accounts, credentials, storage
        self.cache = cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.client_factory = client_factory
        self.lock = RLock()
        self.running = set()
        self.warning = self.load_error = ''
        self.data = {'records': {}, 'pending': {}, 'manual': {}, 'eligibility': {}, 'updated_at': 0}
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict) or not isinstance(saved.get('records'), dict):
                        raise ValueError('咪咕视频活动记录格式无效，已保留原数据。')
                    self.data = {
                        'records': deepcopy(saved['records']),
                        'pending': deepcopy(saved.get('pending') if isinstance(saved.get('pending'), dict) else {}),
                        'manual': deepcopy(saved.get('manual') if isinstance(saved.get('manual'), dict) else {}),
                        'eligibility': deepcopy(saved.get('eligibility')
                                                if isinstance(saved.get('eligibility'), dict) else {}),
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

    def metadata(self):
        now = self.now()
        return {
            'title': '咪咕视频「冰雪绽FUN」',
            'entry': ENTRY,
            'capabilities': deepcopy(CAPABILITIES),
            'server_time': now.isoformat(),
            'today': _today(now),
            # 导航与平台管理按 active 判定是否展示入口；活动期内恒为进行中，
            # 单项是否可提交由 capabilities 与页面状态如实标注。
            'active': True,
        }

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            today = _today(self.now())
            rows = []
            for account in self._accounts():
                login_id = account.get('id')
                records = data['records'].get(login_id) if isinstance(data['records'].get(login_id), dict) else {}
                pending = data['pending'].get(login_id)
                if not isinstance(pending, dict) or pending.get('day') != today:
                    pending = None
                manual = data['manual'].get(login_id)
                if not isinstance(manual, dict) or manual.get('day') != today:
                    manual = None
                rows.append({
                    'id': login_id,
                    'name': account.get('name') or '',
                    'phone_masked': account.get('phone_masked') or '',
                    'status': account.get('status') or '',
                    'records': records if records.get('day') == today else {},
                    'pending': pending,
                    'manual': manual,
                    'running': login_id in self.running,
                })
        return {'accounts': rows, 'campaign': self.metadata(), 'warning': self.warning,
                'server_time': self.now().isoformat()}

    def busy_login(self, login_id):
        with self.lock:
            return login_id in self.running

    def forget(self, login_id):
        with self.lock:
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候再退出。', 'ACCOUNT_BUSY', 409)
            self._change(lambda data: [data['records'].pop(login_id, None),
                                       data['pending'].pop(login_id, None),
                                       data['manual'].pop(login_id, None),
                                       data['eligibility'].pop(login_id, None)])

    def start(self):
        pass

    def shutdown(self, wait=True):
        pass

    # ---------------------------------------------------------------- 账号操作

    def _client(self, login_id):
        if self.client_factory is not None:
            return self.client_factory(login_id)
        provider = lambda: self.credentials(login_id)
        auth = CheckinClient(provider, credential_cache=self.cache)
        return MiguVideoClient(provider, credential_cache=self.cache, auth=auth)

    def _account(self, login_id):
        account = next((item for item in self._accounts() if item.get('id') == login_id), None)
        if account is None:
            raise CheckinError('账号不在共享账号池中。', 'ACCOUNT_NOT_FOUND', 404)
        if account.get('status') != 'active':
            raise CheckinError('账号尚未就绪，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def _record(self, login_id, day, kind, value):
        def edit(data):
            account = data['records'].setdefault(login_id, {'day': day})
            account['day'] = day
            account[kind] = value
        self._change(edit)

    def run(self, login_id, kind, *, confirmed=False):
        if kind not in KINDS or not isinstance(login_id, str) or not login_id:
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        if kind in CLAIM_KINDS and confirmed is not True:
            raise CheckinError('提交领取前请确认；结果不确定时不会自动重放。', 'CONFIRM_REQUIRED', 400)
        connected = {cap['id']: cap['connected'] for cap in CAPABILITIES}
        if kind in CLAIM_KINDS and not connected.get(kind, False):
            raise CheckinError('该能力尚未接通，官方未确认可用，未提交任何请求。', 'NOT_CONNECTED', 409)
        account = self._account(login_id)
        day = _today(self.now())
        with self.lock:
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            manual = self.data['manual'].get(login_id)
            if kind in CLAIM_KINDS and isinstance(manual, dict) and manual.get('day') == day:
                raise CheckinError('官方要求人工验证，今天不再自动提交，请到官方页面处理。',
                                   'MANUAL_VERIFY_REQUIRED', 409)
            pending = self.data['pending'].get(login_id)
            if kind in CLAIM_KINDS and isinstance(pending, dict) and pending.get('day') == day:
                raise CheckinError('上次提交结果尚未核实，请先查询官方记录，不会重复提交。',
                                   'SUBMISSION_PENDING', 409)
            stored = self._stored_eligibility(login_id, day, kind[len('claim-'):]) if kind in CLAIM_KINDS else None
            self.running.add(login_id)
        try:
            if stored is not None and stored.get('passed') is not True:
                # 官方已确认不符合资格：当天不再连接官方、不再提交，刷新页面或重启都不会绕过。
                return {'status': 'ineligible', 'eligibility': stored,
                        'message': stored.get('reason') or '官方确认该账号不符合活动资格，今天不再提交。'}
            client = self._client(login_id)
            with client.connect():
                if kind == 'check':
                    return self._check(login_id, day, account, client)
                return self._claim(login_id, day, account, client, kind[len('claim-'):])
        finally:
            with self.lock:
                self.running.discard(login_id)

    # ---------------------------------------------------------------- 只读查询

    def _observe(self, client, claim_kind):
        target = CLAIMS[claim_kind]
        rows, recognised = client.wares(target['intf_id'])
        try:
            remain, remain_known = client.remainder(target['intf_id'])
        except CheckinError as error:
            remain, remain_known = None, False
            self.warning = clean_message(error)
        claimed = has_ware(rows, target['keywords']) if recognised else None
        return {
            'wares': rows[:20], 'recognised': recognised, 'claimed': claimed,
            'remain': remain, 'remain_known': remain_known, 'checked_at': time.time(),
        }

    # ---------------------------------------------------------------- 领取前置资格闸门

    def _stored_eligibility(self, login_id, day, claim_kind):
        with self.lock:
            account = self.data['eligibility'].get(login_id)
            value = account.get(claim_kind) if isinstance(account, dict) else None
        if not isinstance(value, dict) or value.get('day') != day:
            return None
        return {key: item for key, item in value.items() if key != 'day'}

    def _eligibility(self, login_id, day, client, claim_kind, *, remain=None):
        """preCheck + 雪球余额闸门（只读）；结论按账号按动作每天最多自动检查一次。"""
        stored = self._stored_eligibility(login_id, day, claim_kind)
        if stored is not None:
            return stored
        intf_id = CLAIMS[claim_kind]['intf_id']
        try:
            pre = client.precheck(intf_id)
        except CheckinError as error:
            # 预检没拿到官方结论：不算不符合资格，也不占用当天唯一一次自动检查。
            return {'passed': None, 'reason': clean_message(error), 'cost': None, 'balance': None,
                    'remain': remain, 'checked_at': time.time()}
        cost = pre.get('cost')
        balance = None
        if pre.get('passed') and isinstance(cost, int) and cost > 0:
            try:
                amount, known = client.snowball_balance()
            except CheckinError as error:
                self.warning = clean_message(error)
                amount, known = None, False
            balance = amount if known else None
        if not pre.get('passed'):
            passed, reason = False, pre.get('reason') or '官方预检未通过，未提交。'
        elif isinstance(cost, int) and cost > 0 and balance is None:
            passed, reason = False, '无法确认雪球余额（本次需 %d 个雪球），未提交。' % cost
        elif isinstance(cost, int) and cost > 0 and balance < cost:
            passed, reason = False, '雪球余额不足（余额 %d，本次需 %d 个），未提交。' % (balance, cost)
        else:
            passed, reason = True, ''
        value = {'passed': passed, 'reason': reason, 'cost': cost, 'balance': balance,
                 'remain': remain, 'checked_at': time.time()}
        if pre.get('definitive'):
            # 官方给出了明确结论才落盘：当天不再重复做资格检查，刷新页面、重启、凭据版本变化都不绕过。
            self._change(lambda data: data['eligibility'].setdefault(login_id, {}).__setitem__(
                claim_kind, dict(value, day=day)))
        return value

    def _check(self, login_id, day, account, client):
        observation = {kind: self._observe(client, kind) for kind in CLAIMS}
        eligibility = {kind: self._eligibility(
            login_id, day, client, kind,
            remain=observation[kind]['remain'] if observation[kind]['remain_known'] else None)
            for kind in CLAIMS}
        for kind, value in observation.items():
            self._record(login_id, day, kind, {
                'status': 'claimed' if value['claimed'] else ('available' if value['recognised'] else 'unknown'),
                'wares': value['wares'], 'remain': value['remain'], 'checked_at': value['checked_at'],
                'eligibility': eligibility[kind],
            })
        with self.lock:
            pending = self.data['pending'].get(login_id)
            pending = pending if isinstance(pending, dict) and pending.get('day') == day else None
        if pending is not None:
            kind = pending.get('kind')
            value = observation.get(kind) or {}
            if value.get('claimed'):
                self._change(lambda data: data['pending'].pop(login_id, None))
                return {'status': 'checked', 'observation': observation, 'eligibility': eligibility,
                        'message': '官方记录确认已领取，已核销上次待核实提交。'}
            return {'status': 'pending', 'observation': observation, 'eligibility': eligibility,
                    'message': '上次提交结果仍未核实；不会自动重放，请到官方页面核对。'}
        return {'status': 'checked', 'observation': observation, 'eligibility': eligibility,
                'message': '已查询官方记录。'}

    # ---------------------------------------------------------------- 提交

    def _claim(self, login_id, day, account, client, claim_kind):
        target = CLAIMS[claim_kind]
        before = self._observe(client, claim_kind)
        eligibility = self._eligibility(
            login_id, day, client, claim_kind,
            remain=before['remain'] if before['remain_known'] else None)
        self._record(login_id, day, claim_kind, {
            'status': 'claimed' if before['claimed'] else ('available' if before['recognised'] else 'unknown'),
            'wares': before['wares'], 'remain': before['remain'], 'checked_at': before['checked_at'],
            'eligibility': eligibility,
        })
        if before['claimed']:
            return {'status': 'already_claimed', 'record': self.data['records'][login_id][claim_kind],
                    'message': '官方记录显示已领取，未重复提交。'}
        if not before['recognised']:
            raise CheckinError('无法从官方查询确认是否已领取，为避免重复提交未提交。',
                               'IDEMPOTENCY_UNKNOWN', 409)
        if eligibility.get('passed') is not True:
            # 资格闸门：官方预检不通过或雪球余额不足时一律不提交 action，只保留官方原文提示。
            record = dict(self.data['records'][login_id][claim_kind], status='ineligible')
            self._record(login_id, day, claim_kind, record)
            return {'status': 'ineligible', 'record': record, 'eligibility': eligibility,
                    'message': eligibility.get('reason') or '官方确认该账号不符合活动资格，未提交。'}
        # 意图先落盘，之后才提交；结果不确定时保留 pending。
        self._change(lambda data: data['pending'].__setitem__(login_id, {
            'day': day, 'kind': claim_kind, 'phone_masked': account.get('phone_masked') or '',
            'created_at': time.time(),
        }))
        try:
            receipt = client.claim(claim_kind, before_submit=lambda: None)
        except CheckinError as error:
            if getattr(error, 'manual_required', False):
                # 官方要求人工验证：本次没有产生领取，待核实必须清掉，否则账号当天被卡死。
                self._change(lambda data: [data['manual'].__setitem__(login_id, {
                    'day': day, 'kind': claim_kind, 'reason': clean_message(error), 'at': time.time(),
                }), data['pending'].pop(login_id, None)])
                return {'status': 'manual_required',
                        'message': clean_message(error)}
            if error.uncertain:
                self._record(login_id, day, claim_kind, {'status': 'unknown', 'error': clean_message(error),
                                                         'checked_at': time.time()})
                return {'status': 'unknown',
                        'message': '提交中断，结果不确定；已保留待核实，不会自动重试。'}
            # 官方明确拒绝（业务错误或鉴权失败）：请求未产生领取，清掉待核实并如实记录。
            self._change(lambda data: data['pending'].pop(login_id, None))
            self._record(login_id, day, claim_kind, {
                'status': 'rejected', 'wares': before['wares'], 'remain': before['remain'],
                'error': clean_message(error), 'checked_at': time.time(),
            })
            raise
        try:
            after = self._observe(client, claim_kind)
        except CheckinError as error:
            after = {'claimed': None, 'recognised': False, 'wares': [], 'remain': None,
                     'remain_known': False, 'checked_at': time.time()}
            self.warning = clean_message(error)
        if after['claimed']:
            record = {'status': 'claimed', 'wares': after['wares'], 'receipt': receipt,
                      'remain': after['remain'], 'checked_at': after['checked_at'],
                      'verified_by': 'userWares'}
            self._change(lambda data: [data['records'].setdefault(login_id, {'day': day}).__setitem__(
                                          claim_kind, record), data['pending'].pop(login_id, None)])
            return {'status': 'claimed', 'record': record, 'message': '提交完成，官方记录已确认领取。'}
        record = {'status': 'unknown', 'wares': after['wares'], 'receipt': receipt,
                  'remain': after['remain'], 'checked_at': after['checked_at'],
                  'error': '官方已响应但记录中未确认该奖品，结果待核实。'}
        self._record(login_id, day, claim_kind, record)
        return {'status': 'unknown', 'record': record,
                'message': '已提交但官方记录未确认，结果待核实；不会自动重试。'}
