"""热线七日礼调度：读取已保存回执、单账号领取、猫池批量领取。"""
from copy import deepcopy
from datetime import datetime
import time
from threading import RLock

from features.checkin.client import CheckinClient, CheckinError
from recharge.cmcc import SHANGHAI
from workspace import sms_pool
from workspace.accounts.storage import LoginStorageError
from .client import ACTIVITY, COMPONENT, DEFAULT_CAMPAIGN, ENTRY, HotlineWeekClient, clean_message

SCOPE = 'hotline-week'
KINDS = ('check', 'claim')


def _claim_month(claim):
    if not isinstance(claim, dict):
        return ''
    month = claim.get('month')
    if isinstance(month, str) and len(month) >= 7:
        return month[:7]
    win_at = claim.get('win_at')
    values = [win_at] if isinstance(win_at, str) else (win_at if isinstance(win_at, (list, tuple)) else [])
    for value in values:
        if isinstance(value, str) and len(value) >= 7:
            return value[:7]
    for prize in claim.get('prizes') or []:
        if not isinstance(prize, dict):
            continue
        for key in ('win_at', 'winAt'):
            value = prize.get(key)
            if isinstance(value, str) and len(value) >= 7:
                return value[:7]
    return ''


class HotlineWeekScheduler:
    def __init__(self, accounts, credentials, storage, *, cache=None, now=None, client_factory=None):
        self.accounts, self.credentials, self.storage = accounts, credentials, storage
        self.cache = cache
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.client_factory = client_factory
        self.lock = RLock()
        self.running = set()
        self.warning = self.load_error = ''
        self.data = {
            'campaign': deepcopy(DEFAULT_CAMPAIGN),
            'claims': {}, 'pending': {}, 'observations': {}, 'updated_at': 0,
        }
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict) or not isinstance(saved.get('claims'), dict):
                        raise ValueError('热线七日礼记录格式无效，已保留原数据。')
                    campaign = deepcopy(DEFAULT_CAMPAIGN)
                    old_campaign = saved.get('campaign')
                    if isinstance(old_campaign, dict):
                        for key in ('title', 'state', 'start_at', 'end_at', 'play_method'):
                            if isinstance(old_campaign.get(key), str):
                                campaign[key] = old_campaign[key]
                    self.data = {
                        'campaign': campaign,
                        'claims': deepcopy(saved['claims']),
                        'pending': deepcopy(saved.get('pending') if isinstance(saved.get('pending'), dict) else {}),
                        'observations': deepcopy(saved.get('observations') if isinstance(saved.get('observations'), dict) else {}),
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
        with self.lock:
            campaign = deepcopy(self.data['campaign'])
        now = self.now()
        try:
            start = datetime.fromisoformat(campaign['start_at'])
            end = datetime.fromisoformat(campaign['end_at'])
            active, ended = start <= now <= end, now > end
        except (KeyError, TypeError, ValueError):
            active, ended = False, False
        return {**campaign, 'active': active, 'ended': ended, 'server_time': now.isoformat()}

    def status(self):
        with self.lock:
            data = deepcopy(self.data)
            month = self.now().strftime('%Y-%m')
            rows = []
            for account in self._accounts():
                login_id = account.get('id')
                claim = data['claims'].get(login_id)
                if _claim_month(claim) != month:
                    claim = None
                pending = data['pending'].get(login_id)
                if not isinstance(pending, dict) or pending.get('month') != month:
                    pending = None
                observation = data['observations'].get(login_id)
                rows.append({
                    'id': login_id,
                    'name': account.get('name') or '',
                    'phone_masked': account.get('phone_masked') or '',
                    'status': account.get('status') or '',
                    'catpool': bool(sms_pool.supports(account.get('phone') or '')),
                    'claim': claim,
                    'pending': pending,
                    'observation': observation,
                    'running': login_id in self.running,
                })
        return {
            'accounts': rows,
            'campaign': self.metadata(),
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
            self._change(lambda data: [data['claims'].pop(login_id, None),
                                        data['pending'].pop(login_id, None),
                                        data['observations'].pop(login_id, None)])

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
        return HotlineWeekClient(provider, credential_cache=self.cache, auth=auth)

    def _account(self, login_id):
        account = next((item for item in self._accounts() if item.get('id') == login_id), None)
        if account is None:
            raise CheckinError('账号不在共享账号池中。', 'ACCOUNT_NOT_FOUND', 404)
        if account.get('status') != 'active':
            raise CheckinError('账号尚未就绪，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        return account

    def run(self, login_id, kind, *, confirmed=False):
        if kind not in KINDS or not isinstance(login_id, str) or not login_id:
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        if kind == 'claim' and confirmed is not True:
            raise CheckinError('领取会消耗本月机会，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        if kind == 'claim' and not self.metadata().get('active'):
            raise CheckinError('活动尚未开始或已结束。', 'ACTIVITY_CLOSED', 409)
        account = self._account(login_id)
        month = self.now().strftime('%Y-%m')
        with self.lock:
            if login_id in self.running:
                raise CheckinError('该账号正在处理，请稍候。', 'ACCOUNT_BUSY', 409)
            claim = self.data['claims'].get(login_id)
            claim_month = _claim_month(claim)
            if kind == 'claim' and claim is not None and not claim_month:
                raise CheckinError('该账号存在无法识别的历史领取记录，请先核实官方记录，不会重复提交。',
                                   'SUBMISSION_PENDING', 409)
            if kind == 'claim' and claim_month == month and claim.get('status') == 'claimed':
                return {'status': 'already_claimed', 'claim': claim,
                        'message': '该账号本月已领取，未重复提交。'}
            if kind == 'claim' and claim_month == month and claim.get('status') == 'no_chance':
                return {'status': 'no_chance', 'claim': claim,
                        'message': '该账号本月剩余次数为 0，未提交领取。'}
            pending = self.data['pending'].get(login_id)
            if kind == 'claim' and isinstance(pending, dict) and pending.get('month') == month:
                raise CheckinError('上次领取结果尚未核实，请先查询或核对官方记录，不会重复提交。',
                                   'SUBMISSION_PENDING', 409)
            if kind == 'claim' and claim_month == month and claim.get('status') in ('unknown', 'empty'):
                raise CheckinError('上次领取结果不确定，请先到中国移动 App 核对，不会重复提交。',
                                   'SUBMISSION_PENDING', 409)
            self.running.add(login_id)
        try:
            client = self._client(login_id)
            with client.connect():
                before = client.remaining()
                observation = {
                    'remaining': before['remain'], 'win_remaining': before['win_remain'],
                    'checked_at': time.time(), 'month': month,
                }
                self._change(lambda data: data['observations'].__setitem__(login_id, observation))
                if kind == 'check':
                    pending = self.data['pending'].get(login_id)
                    existing = self.data['claims'].get(login_id)
                    if (before['remain'] <= 0 and isinstance(pending, dict)
                            and pending.get('month') == month
                            and (not isinstance(existing, dict)
                                 or existing.get('status') in ('unknown', 'empty'))):
                        recovered = {
                            **(existing if isinstance(existing, dict) else {}),
                            'status': 'claimed', 'month': month,
                            'phone_masked': account.get('phone_masked') or '',
                            'remain_after': 0, 'checked_at': time.time(),
                            'verified_by': 'remaining',
                        }
                        self._change(lambda data: [
                            data['claims'].__setitem__(login_id, recovered),
                            data['pending'].pop(login_id, None),
                        ])
                        return {'status': 'checked', 'observation': observation, 'claim': recovered,
                                'message': '官方剩余次数为 0，已将上次待核实结果按已领取核对。'}
                    return {'status': 'checked', 'observation': observation,
                            'message': '已查询官方剩余次数。'}
                if before['remain'] <= 0:
                    claim = {'status': 'no_chance', 'month': month,
                             'phone_masked': account.get('phone_masked') or '',
                             'checked_at': time.time(), 'remain_after': 0}
                    self._change(lambda data: data['claims'].__setitem__(login_id, claim))
                    return {'status': 'no_chance', 'claim': claim,
                            'message': '本月剩余次数为 0，未提交领取。'}
                # 领取意图先落盘，之后才提交官方 GET；结果不确定时保留 pending。
                self._change(lambda data: data['pending'].__setitem__(login_id, {
                    'month': month, 'phone_masked': account.get('phone_masked') or '',
                    'created_at': time.time(),
                }))
                try:
                    rows = client.claim(before_submit=lambda: None)
                except CheckinError as error:
                    if error.uncertain:
                        claim = {'status': 'unknown', 'month': month,
                                 'phone_masked': account.get('phone_masked') or '',
                                 'error': clean_message(error), 'checked_at': time.time()}
                        self._change(lambda data: data['claims'].__setitem__(login_id, claim))
                        return {'status': 'unknown', 'claim': claim,
                                'message': '领取请求中断，结果不确定；请到中国移动 App 核对，不会自动重试。'}
                    self._change(lambda data: data['pending'].pop(login_id, None))
                    raise
                try:
                    after = client.remaining()
                    remain_after = after['remain']
                except CheckinError as error:
                    remain_after = None
                    self.warning = clean_message(error)
                if not rows:
                    claim = {
                        'status': 'unknown', 'month': month,
                        'phone_masked': account.get('phone_masked') or '',
                        'error': '官方未返回券包回执，请到中国移动 App 核对。',
                        'remain_after': remain_after, 'checked_at': time.time(),
                    }
                    self._change(lambda data: data['claims'].__setitem__(login_id, claim))
                    return {'status': 'unknown', 'claim': claim,
                            'message': '官方已响应但未返回券包回执，结果待核实；不会自动重试。'}
                claim = {
                    'status': 'claimed', 'month': month,
                    'phone_masked': account.get('phone_masked') or '',
                    'prizes': [row.get('prize_name') or '' for row in rows],
                    'order_numbers': [row.get('order_number') or '' for row in rows],
                    'win_at': [row.get('win_at') or '' for row in rows],
                    'remain_after': remain_after, 'checked_at': time.time(),
                }
                self._change(lambda data: [data['claims'].__setitem__(login_id, claim),
                                            data['pending'].pop(login_id, None)])
                return {'status': claim['status'], 'claim': claim,
                        'message': '领取完成，已保存官方回执。'}
        finally:
            with self.lock:
                self.running.discard(login_id)

    def claim_catpool(self, *, confirmed=False):
        if confirmed is not True:
            raise CheckinError('领取全部猫池账号会消耗各账号本月机会，请确认。', 'CONFIRM_REQUIRED', 400)
        month = self.now().strftime('%Y-%m')
        accounts = [account for account in self._accounts()
                    if account.get('status') == 'active' and sms_pool.supports(account.get('phone') or '')]
        results = []
        for account in accounts:
            login_id = account['id']
            with self.lock:
                claim = self.data['claims'].get(login_id)
                pending = self.data['pending'].get(login_id)
            claim_month = _claim_month(claim)
            if claim is not None and not claim_month:
                results.append({'id': login_id, 'phone_masked': account.get('phone_masked') or '',
                                'name': account.get('name') or '', 'status': 'pending'})
                continue
            if claim_month == month and claim.get('status') == 'claimed':
                results.append({'id': login_id, 'phone_masked': account.get('phone_masked') or '',
                                'name': account.get('name') or '', 'status': 'already_claimed'})
                continue
            if claim_month == month and claim.get('status') == 'no_chance':
                results.append({'id': login_id, 'phone_masked': account.get('phone_masked') or '',
                                'name': account.get('name') or '', 'status': 'no_chance'})
                continue
            if claim_month == month and claim.get('status') in ('unknown', 'empty'):
                results.append({'id': login_id, 'phone_masked': account.get('phone_masked') or '',
                                'name': account.get('name') or '', 'status': 'pending'})
                continue
            if isinstance(pending, dict) and pending.get('month') == month:
                results.append({'id': login_id, 'phone_masked': account.get('phone_masked') or '',
                                'name': account.get('name') or '', 'status': 'pending'})
                continue
            try:
                outcome = self.run(login_id, 'claim', confirmed=True)
                results.append({'id': login_id, 'phone_masked': account.get('phone_masked') or '',
                                'name': account.get('name') or '', **outcome})
            except CheckinError as error:
                results.append({'id': login_id, 'phone_masked': account.get('phone_masked') or '',
                                'name': account.get('name') or '', 'status': 'error',
                                'error': clean_message(error), 'code': error.code})
            time.sleep(0.3)
        return {'accounts': results, 'count': len(results),
                'message': '猫池账号处理完成。'}
