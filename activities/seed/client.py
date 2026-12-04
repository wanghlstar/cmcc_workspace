"""AI豆苗养成记（dev.coc.10086.cn/coc3，activityId 17692）官方协议，纯 Python。

协议来源：cmcc-auto-checkin 的 cmcc_seed.py（Proxyman 抓包 + 页面 JS）：

  POST /coc3/gr/login/ssoRights/userLoginV2        大网 SSO ticket 换活动 token
  POST /api/activity/slgCredits/getSlgCreditsHomePage   首页/待领阳光值
  POST /api/activity/slgCredits/queryGrowthValue        当前阳光值
  POST /api/activity/slgCredits/getGrowthBubble         领取一条待领阳光值
  POST /cmpp-manage/task/getTaskSignInfo                签到任务
  POST /cmpp-manage/task/accumulateSign                 每日签到
  POST /cmpp-manage/task/getGrowthTaskList              任务清单
  POST /cmpp-manage/task/visit                          浏览/直播任务上报
  POST /cmpp-manage/task/share                          分享任务上报

鉴权：活动接口只认请求头 `phone`——由共享 APP 登录的 cookie 现换的短效 token。
不保存任何额外票据；账号掉线由共享登录层负责恢复。
"""
from __future__ import annotations

from contextlib import contextmanager
import re
import uuid

from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException, requests

ORIGIN = 'https://dev.coc.10086.cn'
BASE = ORIGIN + '/coc3/coc3-market-activity'
LOGIN_URL = ORIGIN + '/coc3/gr/login/ssoRights/userLoginV2'
PAGE_URL = ORIGIN + '/coc3/canvas/rightsmarket-h5-canvas/online/2026dmycj?pageRecorded=true'
PAGE_KEY = '2026dmycj'
ACTIVITY_ID = 17692
TASK_LIST_ID = 55
SIGN_TASK_ID = 3115
CHANNEL = 'P00000011939'
WTAC = 'P00000008211_'
USER_AGENT = ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 '
              '(KHTML, like Gecko) Mobile/15E148/wkwebview leadeon/12.5.2/CMCCIT')
READ_PATHS = {
    '/api/activity/slgCredits/getSlgCreditsHomePage',
    '/api/activity/slgCredits/queryGrowthValue',
    '/cmpp-manage/task/getTaskSignInfo',
    '/cmpp-manage/task/getGrowthTaskList',
}
WRITE_PATHS = {
    '/api/activity/slgCredits/getGrowthBubble',
    '/cmpp-manage/task/accumulateSign',
    '/cmpp-manage/task/visit',
    '/cmpp-manage/task/share',
}
SKIP_REASONS = {3: '需真实办理/订购', 6: '需真实好友助力'}


class SeedError(Exception):
    def __init__(self, message, code='SEED_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.code, self.status, self.uncertain = str(code), status, uncertain


def target_key(task):
    """从任务跳转地址取目标页短路径：.../online/yidongaini?x -> yidongaini"""
    match = re.search(r'/online/([^/?#]+)', str(task.get('unfinishRedirectUrl') or ''))
    return match.group(1) if match else ''


def read_data(value, *, stage, writing=False):
    if not isinstance(value, dict):
        raise SeedError(stage + '响应格式异常', 'UPSTREAM_FORMAT')
    code = value.get('resultCode')
    if code == 0:
        return value.get('data')
    message = str(value.get('msg') or code or '')
    if code == -516 or '登录' in message:
        raise SeedError('共享 APP 登录已失效，请在账号管理重新登录后再试。', 'APP_LOGIN_REQUIRED', 401)
    raise SeedError(stage + '未完成：' + message[:60], str(code), 502, uncertain=writing)


class SeedClient:
    def __init__(self, credentials_provider, *, session_factory=None):
        self.credentials_provider = credentials_provider
        self.session_factory = session_factory or requests.Session

    def _snapshot(self):
        value = self.credentials_provider()
        if (not isinstance(value, dict) or not isinstance(value.get('cookie'), str)
                or not re.search(r'(?i)(?:^|;)\s*JSESSIONID=', value['cookie'])
                or not re.fullmatch(r'1[3-9]\d{9}', str(value.get('phone', '')))):
            raise SeedError('共享 APP 登录不可用，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
        return value

    @contextmanager
    def session(self):
        if not feature_running():
            raise SeedError('AI豆苗养成记已关闭，本次不再执行。', 'STOPPED', 409)
        snapshot = self._snapshot()
        client = self.session_factory()
        client.headers.update({
            'user-agent': USER_AGENT,
            'accept': 'application/json, text/plain, */*',
            'content-type': 'application/json;charset=utf-8',
            'origin': ORIGIN, 'referer': PAGE_URL,
            'accept-language': 'zh-CN,zh-Hans;q=0.9',
        })
        try:
            response = client.post(LOGIN_URL, json={
                'ticket': snapshot['cookie'], 'ticketType': 11, 'businessType': 'RIGHTS_MARKET',
                'wxoaType': '', 'm1': '', 'm2': '', 's1': '', 's2': '', 'from': '',
                'jsid': snapshot['cookie'],
            }, timeout=(10, 30))
            payload = response.json()
            token = (payload.get('data') or {}).get('token') if isinstance(payload, dict) else None
            if not token:
                raise SeedError('共享 APP 登录不能换取活动 token，请在账号管理重新登录后再试。',
                                'APP_LOGIN_REQUIRED', 401)
            client.headers['phone'] = token
            yield client, token
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    def _post(self, client, path, body, *, writing=False):
        if path not in READ_PATHS | WRITE_PATHS:
            raise ValueError('Unsupported seed endpoint')
        try:
            response = client.post(BASE + path, json=body, timeout=(10, 30))
            value = response.json()
        except RequestException as error:
            raise SeedError('连接 AI豆苗活动失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                            uncertain=writing) from error
        except ValueError as error:
            raise SeedError('AI豆苗活动响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                            uncertain=writing) from error
        return value

    def status(self):
        with self.session() as (client, _token):
            growth = read_data(self._post(client, '/api/activity/slgCredits/queryGrowthValue',
                                          {'activityId': ACTIVITY_ID}), stage='阳光值查询')
            home = read_data(self._post(client, '/api/activity/slgCredits/getSlgCreditsHomePage',
                                        {'activityId': ACTIVITY_ID}), stage='活动页') or {}
            sign = read_data(self._post(client, '/cmpp-manage/task/getTaskSignInfo',
                                        {'taskId': SIGN_TASK_ID, 'needQyCredits': 1, 'needLimit': 0}),
                             stage='签到信息') or {}
            tasks = read_data(self._post(client, '/cmpp-manage/task/getGrowthTaskList',
                                         {'taskListId': TASK_LIST_ID}), stage='任务清单') or []
            return {'growth': (growth or {}).get('growthValue'),
                    'pending': home.get('unreceivedCreditsVOList') or [],
                    'sign_count': sign.get('accumulateCount'),
                    'tasks': tasks if isinstance(tasks, list) else []}

    def sign(self):
        with self.session() as (client, _token):
            data = read_data(self._post(client, '/cmpp-manage/task/accumulateSign', {
                'taskId': SIGN_TASK_ID, 'channelCode': CHANNEL, 'needLimit': 0,
                'wtAc': WTAC, 'wtAcId': str(uuid.uuid4()),
            }, writing=True), stage='签到', writing=True)
            awards = data if isinstance(data, list) else []
            names = '、'.join(str(item.get('awardName') or '奖励') for item in awards)
            return '签到成功：' + names if names else '签到已提交'

    def finish_tasks(self, accepted=()):
        """按任务清单完成浏览/分享类任务；返回 (结果行, 已接受上报的任务号)。"""
        lines, done, taken = [], [], set(accepted)
        with self.session() as (client, _token):
            tasks = read_data(self._post(client, '/cmpp-manage/task/getGrowthTaskList',
                                         {'taskListId': TASK_LIST_ID}), stage='任务清单') or []
            for task in tasks if isinstance(tasks, list) else []:
                title = task.get('taskMainTitle') or '任务%s' % task.get('taskId')
                kind, task_id = task.get('taskType'), task.get('taskId')
                if task.get('isFinish') == 1 or task_id in taken:
                    continue
                if kind in SKIP_REASONS:
                    lines.append('· %s（%s，跳过）' % (title, SKIP_REASONS[kind]))
                    continue
                if kind == 2:
                    path, body = '/cmpp-manage/task/share', {'channelCode': CHANNEL,
                                                             'visitUrl': PAGE_KEY, 'taskId': task_id}
                elif kind in (1, 4, 5) and target_key(task):
                    path, body = '/cmpp-manage/task/visit', {'channelCode': CHANNEL,
                                                             'visitUrl': target_key(task), 'taskId': task_id}
                else:
                    lines.append('· %s（暂不支持自动完成，跳过）' % title)
                    continue
                try:
                    data = read_data(self._post(client, path, body, writing=True),
                                     stage=title, writing=True)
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
        """领取所有待领阳光值；返回 (结果行, 合计阳光值)。"""
        with self.session() as (client, _token):
            home = read_data(self._post(client, '/api/activity/slgCredits/getSlgCreditsHomePage',
                                        {'activityId': ACTIVITY_ID}), stage='待领阳光值') or {}
            records = home.get('unreceivedCreditsVOList') or []
            if not records:
                return ['待领阳光值：无'], 0
            lines, total = [], 0
            for record in records:
                name = record.get('showName') or '阳光值'
                number = int(record.get('showNum') or 0)
                try:
                    read_data(self._post(client, '/api/activity/slgCredits/getGrowthBubble', {
                        'activityId': ACTIVITY_ID, 'creditsRecordId': record.get('recordId'),
                        'referer': PAGE_KEY, 'channelNo': CHANNEL,
                    }, writing=True), stage='领取' + name, writing=True)
                except SeedError as error:
                    lines.append('✗ 领取 %s 失败：%s' % (name, error))
                    continue
                total += number
                lines.append('✓ 领取 %s +%d' % (name, number))
            return lines, total
