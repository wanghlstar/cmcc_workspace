"""和包活动调度：只读核对 + 用户确认后的提交（先查官方状态，提交后回查官方记录，结果不确定不重放）。

提交成功后不会直接返回「成功」：必须回查只读官方接口并以官方记录为准；回查失败、官方状态无法判定
或官方记录尚未显示完成时，一律返回 ``submitted_unverified`` 并保留待核实，页面不得显示为已领取。
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from threading import Event, Lock, Thread

from activities.hebao.client import (ACTIVITIES, AUTHORIZATION_MISSING, HebaoClient, HebaoError,
                                     parse_authorization, prize_state, sign_state)

SCOPE = 'hebao'
CREDENTIAL_SCOPE = 'hebao'
SHANGHAI = timezone(timedelta(hours=8))
ACTIONS = ('query', 'sign', 'exchange', 'lead-claim', 'new-year-join')
WRITE_ACTIONS = frozenset({'sign', 'exchange', 'lead-claim', 'new-year-join'})
# 活动与提交动作的对应关系。
ACTION_TARGET = {'sign': 'sign-exchange', 'exchange': 'sign-exchange',
                 'lead-claim': 'lead-generation', 'new-year-join': 'new-year-red-packet'}
MANUAL_AUTHORIZATION_STEPS = (
    '1. 在手机和包 App 打开「签到攒话费」活动（ump.cmpay.com 禁止电脑浏览器直接访问，'
    '活动页运行在和包 App 内嵌 WebView 中），用 Charles／Proxyman／小黄鸟等抓手机和包 App 的流量。',
    '2. 抓包筛选 ump.cmpay.com/activities/v1 的请求，点开 signExchange/index 或 '
    'login-common/ssoTokenLogin。',
    '3. 复制该请求 Request Headers 里的「整段 Cookie」，必须包含 act_sid 和 BSFIT_DEVICEID '
    '（BSFIT_DEVICEID 同时是请求参数 opDfp）。',
    '4. 在 POST /activities/v1/login-common/ssoTokenLogin 的请求体 JSON 中取 ssoToken 字段值'
    '（也可从 signin/index 的 URL 参数 ssoToken= 获取）；App 内嵌页地址栏看不到，请从抓包请求里取。',
    '5. 在下方选择对应账号，分别粘贴 Cookie 与 ssoToken 保存；保存后本包会先做只读登录与状态查询。',
    '6. 提交类操作（签到、兑换、领取）仍需在页面上逐次点击确认；本包不会自动换票或自动重登。',
)
NOTE = '和包是独立的凭据域，需在手机和包 App 内抓 ump.cmpay.com/activities/v1 的 Cookie（含 act_sid、BSFIT_DEVICEID）与 ssoTokenLogin 请求体里的 ssoToken；未授权前不会发出任何和包请求。'


def today():
    return datetime.now(SHANGHAI).date().isoformat()


class HebaoScheduler:
    """单例调度器；``storage`` 与 ``credentials`` 均为平台注入的官方存储对象。"""

    def __init__(self, accounts, credentials, storage, *, client_factory=None, now=None):
        self.credentials, self.accounts, self.storage = credentials, accounts, storage
        self.client_factory = client_factory or HebaoClient
        self._now = now or (lambda: datetime.now(SHANGHAI))
        self.lock = Lock()
        self.running = set()
        self.deleted = False
        self._stop = Event()
        self._thread = None
        self.warnings = []
        data = self._load()
        self.data = data if isinstance(data, dict) else {}
        self.data.setdefault('records', {})
        self.data.setdefault('pending', {})
        self.data.setdefault('updated_at', '')

    # -------------------------------------------------------------- 存储

    def _load(self):
        try:
            return deepcopy(self.storage.load_activity_data(SCOPE))
        except Exception as error:  # 存储实现随平台形态不同，读取失败降级为空记录
            self.warnings.append(f'读取和包活动记录失败：{error}')
            return {}

    def _change(self, edit):
        with self.lock:
            draft = deepcopy(self.data)
            edit(draft)
            draft['updated_at'] = self._now().isoformat(timespec='seconds')
            if self.storage is not None:
                self.storage.save_activity_data(SCOPE, draft)
            self.data = draft

    def _accounts(self):
        if self.accounts is None:
            return []
        try:
            return list(self.accounts(include_phone=False))
        except TypeError:
            return list(self.accounts())

    def _record(self, login_id, activity_key, observation):
        def edit(draft):
            account = draft['records'].setdefault(str(login_id), {})
            account[activity_key] = observation
        self._change(edit)

    def _pending_key(self, login_id, action):
        return f'{login_id}|{action}|{today()}'

    # -------------------------------------------------------------- 授权

    def authorization(self, login_id):
        try:
            value = self.storage.load_credentials(CREDENTIAL_SCOPE, login_id)
        except Exception as error:
            self.warnings.append(f'读取和包授权失败：{error}')
            return None
        if not isinstance(value, dict) or not value.get('cookie'):
            return None
        parsed = parse_authorization(value.get('cookie'), value.get('sso_token'))
        if parsed['missing']:
            return None
        return {**value, **parsed}

    def save_authorization(self, login_id, cookie, sso_token='', login_jrn=''):
        parsed = parse_authorization(cookie, sso_token)
        if parsed['missing']:
            raise HebaoError('Cookie 缺少 ' + '、'.join(parsed['missing']) +
                             '，请抓 activities/v1 请求并复制完整 Cookie。', 'COOKIE_REQUIRED', 400)
        data = {'cookie': parsed['cookie'], 'sso_token': parsed['sso_token'],
                'op_dfp': parsed['op_dfp'], 'act_sid': parsed['act_sid'],
                'login_jrn': (login_jrn or 'ACT6262').strip(), 'source': 'manual-capture'}
        self.storage.save_credentials(CREDENTIAL_SCOPE, login_id, data)
        self.warnings = [item for item in self.warnings if '和包授权' not in item]
        return data

    def forget(self, login_id):
        """账号被移除时清理该账号的和包记录与和包授权。"""
        def edit(draft):
            draft['records'].pop(str(login_id), None)
            for key in [item for item in draft['pending'] if item.startswith(f'{login_id}|')]:
                draft['pending'].pop(key, None)
        self._change(edit)
        try:
            self.storage.delete_credentials(login_id=login_id, scope=CREDENTIAL_SCOPE)
        except Exception as error:
            self.warnings.append(f'清理和包授权失败：{error}')

    # -------------------------------------------------------------- 状态

    def metadata(self):
        return {
            'title': '和包活动',
            'note': NOTE,
            'manual_steps': list(MANUAL_AUTHORIZATION_STEPS),
            'activities': [dict(item) for item in ACTIVITIES.values()],
            'actions': list(ACTIONS),
            'today': today(),
            # 导航与平台管理按 active 判定是否展示入口；活动本身进行中，
            # 是否已授权、能否提交由页面与 authorization_connected 如实标注。
            'active': True,
        }

    def account_rows(self):
        rows = []
        for account in self._accounts():
            login_id = account.get('id')
            authorization = self.authorization(login_id)
            records = self.data['records'].get(str(login_id), {})
            rows.append({
                'id': login_id,
                'name': account.get('name') or account.get('phone_masked') or '',
                'phone_masked': account.get('phone_masked') or '',
                'status': account.get('status'),
                'authorized': authorization is not None,
                'records': records,
                'pending': [key.split('|')[1] for key in self.data['pending']
                            if key.startswith(f'{login_id}|')],
                'running': login_id in self.running,
            })
        return rows

    def status(self):
        rows = self.account_rows()
        return {
            'scope': SCOPE,
            'today': today(),
            'note': NOTE,
            'manual_steps': list(MANUAL_AUTHORIZATION_STEPS),
            'authorization_connected': any(row['authorized'] for row in rows),
            'accounts': rows,
            'activities': list(ACTIVITIES.values()),
            'actions': list(ACTIONS),
            'warnings': self.warnings[-5:],
        }

    def busy_login(self, login_id):
        return login_id in self.running

    # -------------------------------------------------------------- 查询

    def _account(self, login_id):
        for account in self._accounts():
            if account.get('id') == login_id:
                return account
        raise HebaoError('未找到该账号。', 'UNKNOWN_ACCOUNT', 404)

    def _observe(self, client):
        """只读核对三个活动的官方状态；每个活动独立，单个活动未授权不影响其它活动。"""
        observation = {}
        checks = (
            ('sign-exchange', 'signExchange/index', lambda: sign_state(client.index('sign-exchange'))),
            ('lead-generation', 'LeadGeneration/queryMyPrizeInfo',
             lambda: prize_state(client.query_my_prize_info('lead-generation'))),
            ('new-year-red-packet', 'newYearRedPacket/queryMyPrizeInfo',
             lambda: prize_state(client.query_my_prize_info('new-year-red-packet'))),
        )
        for key, source, operation in checks:
            try:
                observation[key] = {'source': source, **operation()}
            except HebaoError as error:
                # 未授权/失效按「未接通」如实标注，不伪造成功，也不拖垮其它活动的查询。
                observation[key] = {'source': source, 'known': False, 'received': False,
                                    'login': False, 'error': error.code,
                                    'message': '该活动未授权或登录态已失效，需重新抓包授权。'}
        return observation

    def _query(self, login_id, authorization):
        with self.client_factory(authorization).connect() as client:
            observation = self._observe(client)
        observation['queried_at'] = self._now().isoformat(timespec='seconds')
        for key, value in observation.items():
            if key != 'queried_at':
                self._record(login_id, key, value)
        # 官方已确认当天完成的动作，清掉同日的待核实意图。
        sign_exchange = observation['sign-exchange']
        lead = observation['lead-generation']
        new_year = observation['new-year-red-packet']
        done = {'sign': sign_exchange.get('day_signed'),
                'exchange': sign_exchange.get('monthly_awarded'),
                'lead-claim': bool(lead.get('known')) and bool(lead.get('received')),
                'new-year-join': bool(new_year.get('known')) and bool(new_year.get('received'))}
        cleared = [action for action, value in done.items()
                   if value and self._pending_key(login_id, action) in self.data['pending']]
        if cleared:
            def edit(draft):
                for action in cleared:
                    draft['pending'].pop(self._pending_key(login_id, action), None)
            self._change(edit)
        return {'status': 'ok', 'action': 'query', 'submitted': False, 'observation': observation,
                'cleared_pending': cleared}

    # -------------------------------------------------------------- 提交

    def _official_done(self, client, action):
        """返回 (done, known)。known=False 表示官方状态无法判定，调用方不得提交。"""
        if action in ('sign', 'exchange'):
            state = sign_state(client.index('sign-exchange'))
            if state.get('login') is not True:
                raise HebaoError('和包登录态已失效，需要用户主动完成一次性授权；不会自动换票。',
                                 'HEBAO_AUTH_REQUIRED', 401)
            return (state['day_signed'] if action == 'sign' else state['monthly_awarded']), True
        target = ACTION_TARGET[action]
        state = prize_state(client.query_my_prize_info(target))
        return state['received'], state['known']

    def _submit(self, login_id, action, client, before_submit):
        if action == 'sign':
            return client.sign(before_submit=before_submit)
        if action == 'exchange':
            return client.exchange_coupon(before_submit=before_submit)
        if action == 'lead-claim':
            return client.claim_lead(before_submit=before_submit)
        return client.join_new_year(before_submit=before_submit)

    def _clear_pending(self, login_id, action):
        def edit(draft):
            draft['pending'].pop(self._pending_key(login_id, action), None)
        self._change(edit)

    def run(self, login_id, action='query', confirmed=False):
        if action not in ACTIONS:
            raise HebaoError('未知的和包操作。', 'UNKNOWN_ACTION', 400)
        self._account(login_id)
        authorization = self.authorization(login_id)
        if authorization is None:
            # 未接通：如实告知，不发任何请求、不伪造结果、不用跳转冒充提交。
            return {'status': 'authorization_required', 'action': action, 'submitted': False,
                    'message': AUTHORIZATION_MISSING, 'manual_steps': list(MANUAL_AUTHORIZATION_STEPS)}
        if action in WRITE_ACTIONS and confirmed is not True:
            raise HebaoError('提交类操作需要页面确认。', 'CONFIRM_REQUIRED', 400)
        if login_id in self.running:
            raise HebaoError('该账号的和包操作正在执行，请稍候。', 'BUSY', 409)
        self.running.add(login_id)
        sent = {'value': False}
        try:
            if action == 'query':
                return self._query(login_id, authorization)
            if self._pending_key(login_id, action) in self.data['pending']:
                return {'status': 'submission_pending', 'action': action, 'submitted': False,
                        'message': '该操作上次结果未核实，已停止自动重放；请先执行「查询」核对官方状态。'}
            with self.client_factory(authorization).connect() as client:
                done, known = self._official_done(client, action)
                if not known:
                    return {'status': 'state_unknown', 'action': action, 'submitted': False,
                            'message': '官方状态无法判定，未提交；请先在和包页面核对。'}
                if done:
                    return {'status': 'already_done', 'action': action, 'submitted': False,
                            'message': '官方记录显示今日已完成，未重复提交。'}
                def journal():
                    sent['value'] = True
                    def edit(draft):
                        draft['pending'][self._pending_key(login_id, action)] = self._now().isoformat(timespec='seconds')
                    self._change(edit)

                result = self._submit(login_id, action, client, journal)
                # 提交后必须回查官方记录，并以官方记录为准；回查不了就如实保留待核实。
                try:
                    after_done, after_known = self._official_done(client, action)
                except HebaoError as recheck_error:
                    return {'status': 'submitted_unverified', 'action': action, 'submitted': True,
                            'verified': False, 'result': result,
                            'message': f'已提交，但回查官方记录失败（{recheck_error.code}），结果待核实；'
                                       '已保留待核实，不会自动重放。'}
            if not after_known:
                return {'status': 'submitted_unverified', 'action': action, 'submitted': True,
                        'verified': False, 'result': result,
                        'message': '已提交，但官方状态无法判定，结果待核实；已保留待核实，不会自动重放。'}
            if not after_done:
                return {'status': 'submitted_unverified', 'action': action, 'submitted': True,
                        'verified': False, 'result': result,
                        'message': '已提交，但官方记录尚未显示完成，结果待核实；请先执行「查询」核对官方状态。'}
            self._clear_pending(login_id, action)
            return {'status': 'ok', 'action': action, 'submitted': True, 'verified': True, 'result': result}
        except HebaoError as error:
            if error.uncertain:
                # 结果不确定：保留 pending，禁止自动重放。
                return {'status': 'uncertain', 'action': action, 'submitted': bool(sent['value']),
                        'message': ('提交请求已发出，官方结果暂未核实，请刷新查询；本包不会自动重放。'
                                    if sent['value'] else '官方结果暂未核实，请刷新查询；本包不会自动重放。')}
            if error.definitive_rejection:
                # 官方明确拒绝（未受理），不属于“不确定”，可以清除意图。
                self._clear_pending(login_id, action)
            raise
        finally:
            self.running.discard(login_id)

    # -------------------------------------------------------------- 后台

    def login_restored(self, login_id):
        """共享账号恢复登录不代表和包已授权；这里只清掉缓存，交由下一次查询重新核对。"""
        def edit(draft):
            draft['records'].pop(str(login_id), None)
        self._change(edit)
        return True

    def tick(self):
        """后台只做只读核对（补查当天官方进度），不提交任何业务。"""
        if self.deleted:
            return False
        results = []
        for account in self._accounts():
            login_id = account.get('id')
            if account.get('status') != 'active' or login_id in self.running:
                continue
            if self.authorization(login_id) is None:
                continue
            try:
                results.append(self.run(login_id, 'query'))
            except HebaoError as error:
                results.append({'status': 'error', 'id': login_id, 'code': error.code, 'message': str(error)})
        return results

    def _loop(self):
        while not self._stop.wait(600):
            try:
                self.tick()
            except Exception as error:  # 后台线程不能因单次异常退出
                self.warnings.append(f'后台核对失败：{error}')

    def start(self):
        if self.deleted or self._thread is not None:
            return
        self._thread = Thread(target=self._loop, name='hebao-scheduler', daemon=True)
        self._thread.start()

    def stop(self, wait=True):
        self.deleted = True
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and wait:
            thread.join(timeout=10)
