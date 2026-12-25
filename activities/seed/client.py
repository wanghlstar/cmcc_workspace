"""AI 豆苗养成记（COC3 画布 2026dmycj）纯 Python 协议客户端（合并 2.4.0 豆苗实现）。

只读接口已实测：
* ``getTaskSignInfo``（免登录可查，data 含 ``signToday``/``accumulateCount``/``skuList``）
* ``getProByActId``（GET，免登录可查）
* ``slgCredits/*`` 参数形态（``activityId`` 必填；``getGrowthBubble`` 另需 ``creditsRecordId``/``channelNo``）

写接口（``signCheck`` / ``accumulateSign``）路由存在（GET 探测返回 405），
**已实测**：2026-12-23 用共享账号提交一次签到，官方回查 ``getTaskSignInfo`` 确认
``accumulateCount`` 由 0 变为 1，因此 :data:`SUBMIT_VERIFIED` 为 ``True``。
调用方仍必须先核对官方当天记录再提交，且不得自动重放结果不确定的提交。
权益金兑换与 1 AI 豆秒杀需要 WASM 风控令牌与支付会话，本模块**不提供**提交能力。
"""
from contextlib import contextmanager
import re
import uuid

from workspace.feature_runtime import feature_running
from workspace.http_transport import requests

ORIGIN = 'https://dev.coc.10086.cn'
ACT = ORIGIN + '/coc3/coc3-market-activity'
AUTH = ORIGIN + '/coc3/gr/login/ssoRights/userLoginV2'

PAGE_PATH = '2026dmycj'
PAGE_ID = 20672
CHANNEL_CODE = 'P00000112160'
CHANNEL = CHANNEL_CODE
PAGE_KEY = PAGE_PATH
LOGIN_URL = AUTH
ENTRY = (f'{ORIGIN}/coc3/canvas/rightsmarket-h5-canvas/online/{PAGE_PATH}'
         f'?channelCode={CHANNEL_CODE}&pageKey=2')
LAYOUT_URL = ('https://res.coc.10086.cn/res/cdn/coc1/fixedPath/'
              f'production.rightsmarket-h5-canvas.online.layout.{PAGE_PATH}.json')

SESSION_SCOPE = 'national-rights-market:dou-miao'
TOKEN_HEADER = 'phone'
#: COC 会话域与网龄惊喜礼共用，复用线上已建立的 COC 登录，不重复换票。
COC_SCOPE = 'seven-day'
#: 换票目标源（与网龄惊喜礼一致），用于 userLoginV2 的 ticketType 8 票据。
PASSPORT_SOURCE_ID = '056002'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/126.0 Safari/537.36')

ACTIVITY_ID = 17692
SIGN_TASK_ID = 3115
EXCHANGE_ACTIVITY_ID = 17755
EXCHANGE_ACCOUNT_ID = '4101161553835581440'
EXCHANGE_SKU_IDS = (93363, 93365, 93371, 93410, 93411, 93412, 93413, 93418,
                    98842, 98843, 98844, 98847)
SECKILL_ACTIVITY_ID = 17768
SECKILL_SKU_ID = 93429

TASK_SIGN_INFO = ACT + '/cmpp-manage/task/getTaskSignInfo'
SIGN_CHECK = ACT + '/cmpp-manage/task/signCheck'
ACCUMULATE_SIGN = ACT + '/cmpp-manage/task/accumulateSign'
GROWTH_TASK_LIST = ACT + '/cmpp-manage/task/getGrowthTaskList'
SLG_HOME = ACT + '/api/activity/slgCredits/getSlgCreditsHomePage'
SLG_GROWTH_VALUE = ACT + '/api/activity/slgCredits/queryGrowthValue'
SLG_BUBBLE = ACT + '/api/activity/slgCredits/getGrowthBubble'
SLG_RULE = ACT + '/api/activity/slgCredits/getSlgCreditsActivityRule'
PRO_BY_ACT = ACT + '/arrange/getProByActId'
QUALIFICATION = ACT + '/arrange/checkQualificByActivityId/v3'
MUTEX = ACT + '/api/activity/checkActivityMutex'

#: 签到提交接口已实测（2026-12-23，官方回查确认累计次数 0→1）。
SUBMIT_VERIFIED = True
#: 兑换/秒杀需要 WASM 风控与支付会话，未接通。
EXCHANGE_SUBMITTABLE = False
SECKILL_SUBMITTABLE = False

BASE = ACT
PAGE_URL = ENTRY
TASK_LIST_ID = 55
WTAC = 'P00000008211_'
SKIP_REASONS = {3: '需真实办理/订购', 6: '需真实好友助力'}


def target_key(task):
    match = re.search(r'/online/([^/?#]+)', str(task.get('unfinishRedirectUrl') or ''))
    return match.group(1) if match else ''


def read_data(value, *, stage, writing=False):
    if not isinstance(value, dict):
        raise SeedError(stage + '响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=writing)
    code = value.get('resultCode')
    if code == 0:
        return value.get('data')
    message = str(value.get('msg') or code or '')
    if code == -516 or '登录' in message:
        raise SeedError('共享 APP 登录已失效，请在账号管理重新登录后再试。', 'APP_LOGIN_REQUIRED', 401)
    raise SeedError(stage + '未完成：' + message[:60], str(code), 502, uncertain=writing)

_SESSION_EXPIRED_CODES = ('-516', '40006', '926')
_RATE_LIMIT_CODES = ('-800', '999', '429')
_SUCCESS_CODES = ('0', '200')


def clean_message(value):
    return re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3] + '****' + match[0][-4:], str(value))[:500]


def _int(value, default=0):
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip().lstrip('-').isdigit():
        return int(value.strip())
    return default


def _truthy(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in ('1', 'true', 'y', 'yes')
    return False


def _code_of(value):
    for key in ('resultCode', 'code'):
        if isinstance(value, dict) and key in value and value[key] is not None:
            return str(value[key])
    return ''


class SeedError(Exception):
    """活动协议错误。``uncertain`` 表示提交结果不确定，禁止自动重放。"""

    def __init__(self, message, code='DOU_MIAO_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.uncertain = uncertain
        self.definitive_rejection = False
        self.operation = ''


class SeedClient:
    """AI 豆苗养成记客户端：建会话、只读查询、每日签到提交。"""

    def __init__(self, credentials_provider, *, credential_cache=None, session_factory=None,
                 coc_factory=None):
        self.credentials = credentials_provider
        self.cache = credential_cache
        self.session_factory = session_factory or (lambda: requests.Session())
        self.coc_factory = coc_factory or self._default_coc
        self.session = None

    # ------------------------------------------------------------ 会话

    def _default_coc(self, snapshot):
        from activities.coc_client import CocClient
        # 不传 app_session_recover：共享 APP 身份不得因活动查询被强制续期。
        return CocClient(lambda: snapshot, entry=ENTRY, credential_cache=self.cache,
                         credential_scope=COC_SCOPE)

    @staticmethod
    def _coc_failure(error):
        code = getattr(error, 'code', '')
        status = getattr(error, 'status', 502)
        if code in ('APP_LOGIN_REQUIRED', 'ACTIVITY_LOGIN_REQUIRED') or status == 401:
            return SeedError('共享 APP 登录已失效，请先在账号管理恢复登录。',
                                'APP_LOGIN_REQUIRED', 401)
        if code == 'UPSTREAM_NETWORK':
            return SeedError('连接活动服务失败，请稍后刷新。', 'UPSTREAM_NETWORK', 502)
        if code in ('UPSTREAM_FORMAT', 'UPSTREAM_HTTP'):
            return SeedError('活动授权响应格式异常。', 'UPSTREAM_FORMAT', 502)
        return SeedError(clean_message(str(error) or '活动授权未完成。'),
                            'ACTIVITY_AUTH_FAILED', 502)

    def _login(self, session, snapshot):
        cookie = snapshot.get('cookie') or ''
        phone = snapshot.get('phone') or ''
        if (not phone or not re.search(r'(?:^|;)\s*JSESSIONID=', cookie, re.I)
                or not re.search(r'(?:^|;)\s*UID=', cookie, re.I)):
            raise SeedError('请先在账号管理恢复 APP 登录。', 'APP_LOGIN_REQUIRED', 401)
        if snapshot.get('primary_status') == 'login_required':
            raise SeedError('请先在账号管理恢复 APP 登录。', 'APP_LOGIN_REQUIRED', 401)
        mask = phone[:3] + '****' + phone[-4:]
        coc = self.coc_factory(snapshot)
        try:
            coc.connect()
            user = coc.user if isinstance(coc.user, dict) else {}
            if user.get('maskedMobile') != mask:
                raise SeedError('官方认证未确认当前账号身份。', 'ACCOUNT_MISMATCH', 409)
            token = user.get('token')
            if not isinstance(token, str) or not token:
                raise SeedError('官方未发放活动授权。', 'AUTH_REQUIRED', 401)
            coc.post('user/authenticationLogin', {'token': token}, mutation=True)
            granted = coc.post('user/getCmPassPortTokenByUid',
                               {'token': token, 'targetSourceId': PASSPORT_SOURCE_ID}, mutation=True)
        except SeedError:
            raise
        except Exception as error:
            raise self._coc_failure(error) from error
        finally:
            coc.close()
        ticket = granted.get('cmPassPortToken') if isinstance(granted, dict) else None
        if not isinstance(ticket, str) or not ticket:
            raise SeedError('官方未发放活动授权票据。', 'AUTH_REQUIRED', 401)
        response = session.request(
            'POST', AUTH, timeout=(10, 25), allow_redirects=False,
            headers={'Content-Type': 'application/json;charset=UTF-8'},
            json={'ticket': ticket, 'ticketType': 8, 'businessType': 'RIGHTS_MARKET',
                  'wxoaType': '', 'm1': '', 'm2': '', 's1': '', 's2': '', 'from': ''})
        try:
            value = response.json()
        except Exception as error:
            raise SeedError('活动登录响应无法解析。', 'UPSTREAM_FORMAT', 502) from error
        code = _code_of(value)
        if code in _SESSION_EXPIRED_CODES:
            raise SeedError('共享 APP 登录已失效，请先在账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
        if code != '0':
            raise SeedError('官方未发放活动授权。', 'AUTH_REQUIRED', 401)
        data = value.get('data') if isinstance(value, dict) else None
        if not isinstance(data, dict):
            raise SeedError('活动登录响应格式异常。', 'UPSTREAM_FORMAT', 502)
        if data.get('mobileMask') != mask:
            raise SeedError('官方认证未确认当前账号身份。', 'ACCOUNT_MISMATCH', 409)
        token = data.get('token')
        if not isinstance(token, str) or not token:
            raise SeedError('官方未发放活动令牌。', 'AUTH_REQUIRED', 401)
        session.headers[TOKEN_HEADER] = token
        return {}

    @contextmanager
    def connect(self, login_id=None):
        try:
            snapshot = self.credentials(login_id) if self.credentials is not None else None
        except TypeError:
            snapshot = self.credentials() if self.credentials is not None else None
        if not isinstance(snapshot, dict):
            raise SeedError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        snapshot = {**snapshot, 'id': login_id}
        session = self.session_factory()
        try:
            session.headers.update({'User-Agent': USER_AGENT, 'Origin': ORIGIN,
                                    'Referer': ENTRY, 'Accept': 'application/json'})
            if self.cache is None:
                self._login(session, snapshot)
            else:
                self.cache.connect(SESSION_SCOPE, snapshot, session,
                                   lambda: self._login(session, snapshot), headers=(TOKEN_HEADER,))
            self.session = session
            try:
                yield self
            finally:
                self.session = None
                if self.cache is not None:
                    self.cache.sync(session)
        finally:
            close = getattr(session, 'close', None)
            if callable(close):
                close()

    # ------------------------------------------------------------ 请求

    def _call(self, method, url, *, json_body=None, params=None, writing=False,
              before_submit=None, recover=True):
        if not feature_running():
            raise SeedError('活动已停止。', 'STOPPED', 409)
        if self.session is None:
            raise SeedError('活动会话尚未建立。', 'SESSION_REQUIRED', 401)
        if writing and before_submit is not None:
            before_submit()
        try:
            response = self.session.request(
                method, url, timeout=(10, 25), allow_redirects=False,
                headers={'Content-Type': 'application/json;charset=UTF-8'},
                **({'json': json_body or {}} if method == 'POST' else {'params': params or {}}))
            status = response.status_code
            value = response.json()
        except SeedError:
            raise
        except Exception as error:
            raise SeedError('官方结果暂未核实，请刷新查询。' if writing else '连接活动服务失败，请稍后刷新。',
                               'RESULT_UNCERTAIN' if writing else 'UPSTREAM_NETWORK',
                               502, uncertain=writing) from error
        code = _code_of(value if isinstance(value, dict) else {})
        if status == 401 or code in _SESSION_EXPIRED_CODES:
            if (not writing and recover and self.cache is not None
                    and self.cache.recover(self.session)):
                return self._call(method, url, json_body=json_body, params=params,
                                  writing=writing, before_submit=before_submit, recover=False)
            error = SeedError('活动会话已失效，请重新查询。', 'SESSION_EXPIRED', 401)
            error.operation = url
            if writing:
                # 会话失效不等于官方未受理：写请求可能已被处理，一律按结果不确定处理，
                # 调用方必须保留 pending，不得当作明确拒绝而清除待核实意图。
                error.uncertain = True
            raise error
        if status >= 400 or not isinstance(value, dict):
            error = SeedError(clean_message((value or {}).get('msg') or '官方响应格式异常。'),
                                 'PARAM_ERROR' if status == 400 else 'UPSTREAM_FORMAT',
                                 400 if status == 400 else 502, uncertain=writing)
            error.operation = url
            raise error
        if not code:
            # 响应缺少结果码：无法判断官方是否受理，写操作不得判成功也不得判明确拒绝。
            error = SeedError('官方未返回结果码，结果暂未核实。', 'RESULT_UNCERTAIN', 502,
                                 uncertain=writing)
            error.operation = url
            raise error
        if code in _RATE_LIMIT_CODES:
            error = SeedError('官方请求频繁，请稍后再试。', 'RATE_LIMIT', 429)
            error.definitive_rejection = writing
            error.operation = url
            raise error
        if code == '-102':
            error = SeedError('官方判定请求参数错误。', 'PARAM_ERROR', 400)
            error.definitive_rejection = writing
            error.operation = url
            raise error
        if code == '-9009':
            error = SeedError('官方任务已结束。', 'TASK_ENDED', 409)
            error.definitive_rejection = writing
            error.operation = url
            raise error
        if code not in _SUCCESS_CODES:
            message = clean_message(value.get('msg') or value.get('message') or '官方未通过本次请求。')
            error = SeedError(message, 'REJECTED', 409)
            error.definitive_rejection = writing
            error.operation = url
            raise error
        return value.get('data')

    # ------------------------------------------------------------ 只读

    def sign_info(self, task_id=SIGN_TASK_ID):
        data = self._call('POST', TASK_SIGN_INFO, json_body={'taskId': task_id, 'needLimit': 0})
        if not isinstance(data, dict):
            raise SeedError('签到状态响应格式异常。', 'UPSTREAM_FORMAT', 502)
        return data

    def sign_state(self, task_id=SIGN_TASK_ID):
        data = self.sign_info(task_id)
        awards = []
        for row in data.get('skuList') or []:
            if not isinstance(row, dict):
                continue
            awards.append({
                'sign_days': _int(row.get('signDays')),
                'sku_id': _int(row.get('skuId')),
                'name': str(row.get('awardName') or '')[:80],
                'has_remain': _truthy(row.get('hasRemainCount')),
            })
        return {
            'task_id': _int(data.get('taskId'), task_id),
            'signed_today': _truthy(data.get('signToday')),
            'accumulate_count': _int(data.get('accumulateCount')),
            'limit_count': _int(data.get('limitCount')),
            'need_sms_code': _truthy(data.get('needSmsCode')),
            'push_status': data.get('pushStatus'),
            'awards': awards,
        }

    def growth_overview(self, activity_id=ACTIVITY_ID):
        home = self._call('POST', SLG_HOME, json_body={'activityId': activity_id})
        value = self._call('POST', SLG_GROWTH_VALUE, json_body={'activityId': activity_id})
        return {'home': home if isinstance(home, dict) else {}, 'growth': value if isinstance(value, dict) else {}}

    def activity_rule(self, activity_id=ACTIVITY_ID):
        data = self._call('POST', SLG_RULE, json_body={'activityId': activity_id})
        return str((data or {}).get('description') or '') if isinstance(data, dict) else ''

    def products(self, activity_id=EXCHANGE_ACTIVITY_ID):
        data = self._call('GET', PRO_BY_ACT, params={
            'activityId': activity_id, 'selfChannelCode': CHANNEL_CODE,
            'batchId': 0, 'showLimit': 1, 'from': 'page'})
        if not isinstance(data, dict):
            raise SeedError('商品响应格式异常。', 'UPSTREAM_FORMAT', 502)
        batches = []
        for batch in data.get('subActivityList') or []:
            if not isinstance(batch, dict):
                continue
            goods = []
            for item in batch.get('goodsList') or []:
                if not isinstance(item, dict):
                    continue
                goods.append({
                    'sku_id': _int(item.get('skuid')),
                    'name': str(item.get('name') or '')[:120],
                    'price': _int(item.get('price')),
                    'available_num': _int(item.get('availableNum')),
                    'sales_id': _int(item.get('salesId')),
                })
            batches.append({
                'id': _int(batch.get('id')),
                'status': _int(batch.get('activityStatus')),
                'start_time': batch.get('startTime'),
                'end_time': batch.get('endTime'),
                'goods': goods,
            })
        return {'id': _int(data.get('id'), activity_id), 'name': str(data.get('name') or '')[:120],
                'start_time': data.get('startTime'), 'end_time': data.get('endTime'), 'batches': batches}

    def qualification(self, activity_id=EXCHANGE_ACTIVITY_ID):
        return self._call('GET', QUALIFICATION, params={'activityId': activity_id,
                                                       'selfChannelCode': CHANNEL_CODE})

    def mutex(self, activity_id=EXCHANGE_ACTIVITY_ID):
        return self._call('POST', MUTEX, json_body={'activityId': activity_id})


    # ------------------------------------------------------------ 兼容旧接口：状态 / 签到 / 任务 / 阳光值

    def status(self):
        with self.connect() as _connected:
            growth = self._call('POST', SLG_GROWTH_VALUE,
                                json_body={'activityId': ACTIVITY_ID}) or {}
            home = self._call('POST', SLG_HOME,
                              json_body={'activityId': ACTIVITY_ID}) or {}
            sign = self.sign_info()
            tasks = self._call('POST', GROWTH_TASK_LIST,
                               json_body={'taskListId': TASK_LIST_ID}) or []
        return {'growth': growth.get('growthValue') if isinstance(growth, dict) else None,
                'pending': home.get('unreceivedCreditsVOList') if isinstance(home, dict) else [],
                'sign_count': sign.get('accumulateCount'),
                'tasks': tasks if isinstance(tasks, list) else []}

    def sign(self):
        with self.connect() as _connected:
            state = self.sign_state()
            if state['signed_today']:
                return '今日已签到'
            outcome = self.sign_today()
            if not outcome.get('confirmed'):
                raise SeedError('签到结果暂未核实，请刷新查询。', 'RESULT_UNCERTAIN', 409,
                                uncertain=True)
            state = outcome.get('state') or {}
            names = []
            for row in state.get('awards') or []:
                if row.get('name'):
                    names.append(row['name'])
            return '签到成功：' + '、'.join(names) if names else '签到成功'

    def finish_tasks(self, accepted=()):
        lines, done, taken = [], [], set(accepted)
        with self.connect() as _connected:
            tasks = self._call('POST', GROWTH_TASK_LIST,
                               json_body={'taskListId': TASK_LIST_ID}) or []
            for task in tasks if isinstance(tasks, list) else []:
                if not isinstance(task, dict):
                    continue
                title = task.get('taskMainTitle') or '任务%s' % task.get('taskId')
                kind, task_id = task.get('taskType'), task.get('taskId')
                if task.get('isFinish') == 1 or task_id in taken:
                    continue
                if kind in SKIP_REASONS:
                    lines.append('· %s（%s，跳过）' % (title, SKIP_REASONS[kind]))
                    continue
                if kind == 2:
                    path, body = 'cmpp-manage/task/share', {
                        'channelCode': CHANNEL_CODE, 'visitUrl': PAGE_KEY, 'taskId': task_id}
                elif kind in (1, 4, 5) and target_key(task):
                    path, body = 'cmpp-manage/task/visit', {
                        'channelCode': CHANNEL_CODE, 'visitUrl': target_key(task), 'taskId': task_id}
                else:
                    lines.append('· %s（暂不支持自动完成，跳过）' % title)
                    continue
                try:
                    data = self._call('POST', ACT + '/' + path, json_body=body, writing=True)
                except SeedError as error:
                    lines.append('✗ %s：%s' % (title, error))
                    continue
                if isinstance(data, str) and '频繁' in data:
                    lines.append('· %s：官方提示操作频繁，稍后再试' % title)
                    continue
                taken.add(task_id)
                done.append(title)
                lines.append('✓ %s 已上报' % title)
            return lines or ['任务已全部完成'], taken

    def claim(self):
        lines, total = [], 0
        with self.connect() as _connected:
            home = self._call('POST', SLG_HOME,
                              json_body={'activityId': ACTIVITY_ID}) or {}
            records = home.get('unreceivedCreditsVOList') if isinstance(home, dict) else []
            records = records if isinstance(records, list) else []
            if not records:
                return ['待领阳光值：无'], 0
            for record in records:
                if not isinstance(record, dict):
                    continue
                name = record.get('showName') or '阳光值'
                number = int(record.get('showNum') or 0)
                try:
                    self._call('POST', SLG_BUBBLE, json_body={
                        'activityId': ACTIVITY_ID, 'creditsRecordId': record.get('recordId'),
                        'referer': PAGE_KEY, 'channelNo': CHANNEL_CODE,
                    }, writing=True)
                except SeedError as error:
                    lines.append('✗ 领取 %s 失败：%s' % (name, error))
                    continue
                total += number
                lines.append('✓ 领取 %s +%d' % (name, number))
            return lines, total

    # ------------------------------------------------------------ 写（未实测）

    def sign_today(self, *, before_submit=None):
        """提交当日签到/浇水，随后回查官方 ``signToday``。结果不确定时不得重放。

        提交后的只读回查若失败（网络、格式、会话失效等），一律按「已提交但未核实」
        返回（``recheck_failed`` 为真），调用方必须保留 pending，不得当作未提交。
        """
        body = {'taskId': SIGN_TASK_ID, 'channelCode': CHANNEL_CODE, 'needLimit': 0}
        self._call('POST', SIGN_CHECK, json_body=body)
        if self.session is None:
            # 复核会话若已关闭，这里绝不能继续提交（否则会把真正的错误替换成 SESSION_REQUIRED）。
            raise SeedError('活动会话已关闭，本次未提交。', 'SESSION_CLOSED', 409)
        submitted = self._call('POST', ACCUMULATE_SIGN, json_body=body, writing=True,
                               before_submit=before_submit)
        try:
            state = self.sign_state()
        except SeedError as error:
            return {'submit': submitted, 'state': None, 'confirmed': False,
                    'recheck_failed': True, 'recheck_error': clean_message(error),
                    'recheck_code': error.code}
        return {'submit': submitted, 'state': state, 'confirmed': state['signed_today'],
                'recheck_failed': False, 'recheck_error': '', 'recheck_code': ''}
