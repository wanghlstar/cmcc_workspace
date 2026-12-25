from contextlib import contextmanager
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from activities.seed.client import (
    ACCUMULATE_SIGN, ACTIVITY_ID, CHANNEL_CODE, LOGIN_URL, PAGE_KEY, SeedClient, SeedError,
    SIGN_CHECK, SLG_BUBBLE, SLG_GROWTH_VALUE, SLG_HOME, TASK_SIGN_INFO, GROWTH_TASK_LIST,
    read_data, target_key,
)
from activities.seed.scheduler import SeedScheduler

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone(timedelta(hours=8)))
ID = 'c' * 32
MASK = '138****0000'
ACCOUNT = {'id': ID, 'name': '主号', 'phone_masked': MASK, 'status': 'active'}
CREDENTIALS = {'cookie': 'JSESSIONID=unit; UID=u', 'phone': '13800000000'}
TASKS = [
    {'taskId': 1, 'taskMainTitle': '移动AI你', 'taskType': 1, 'isFinish': 0,
     'unfinishRedirectUrl': 'https://dev.coc.10086.cn/coc3/canvas/x/online/yidongaini?x=1'},
    {'taskId': 2, 'taskMainTitle': '每日分享', 'taskType': 2, 'isFinish': 0},
    {'taskId': 3, 'taskMainTitle': '订购会员', 'taskType': 3, 'isFinish': 0},
    {'taskId': 4, 'taskMainTitle': '已完成', 'taskType': 1, 'isFinish': 1,
     'unfinishRedirectUrl': 'https://dev.coc.10086.cn/coc3/canvas/x/online/done'},
]
BASE = '/coc3/coc3-market-activity'


class FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


def _path(value):
    return urlsplit(value).path if '://' in value else value


class FakeSession:
    def __init__(self, routes):
        self.routes = {_path(key): value for key, value in routes.items()}
        self.calls, self.headers = [], {}

    def request(self, method, url, **kwargs):
        path = urlsplit(url).path
        self.calls.append((method, path, kwargs))
        if path not in self.routes:
            raise AssertionError('unexpected request: ' + url)
        route = self.routes[path]
        return FakeResponse(route() if callable(route) else route)

    def close(self):
        return None


class FakeCoc:
    def __init__(self, snapshot):
        self.user = {'maskedMobile': MASK, 'token': 'passport-token'}
        self.connected = self.closed = False
        self.calls = []

    def connect(self):
        self.connected = True
        return self

    def post(self, path, payload, **kwargs):
        self.calls.append((path, payload, kwargs))
        if path.endswith('user/getCmPassPortTokenByUid'):
            return {'cmPassPortToken': 'cm-ticket'}
        return {}

    def close(self):
        self.closed = True


AUTH_PATH = urlsplit(LOGIN_URL).path
AUTH_ROUTE = {AUTH_PATH: {'code': '0', 'data': {'mobileMask': MASK, 'token': 'activity-token'}}}


class SeedClientTests(unittest.TestCase):
    def build(self, routes, *, coc=None):
        session = FakeSession({**AUTH_ROUTE, **routes})
        created = []

        def make_coc(snapshot):
            value = coc or FakeCoc(snapshot)
            created.append(value)
            return value

        client = SeedClient(lambda _id=None: dict(CREDENTIALS), session_factory=lambda: session,
                            coc_factory=make_coc)
        return client, session, created

    def test_status_uses_robust_coc_ticket_and_returns_legacy_summary(self):
        client, session, cocs = self.build({
            BASE + '/api/activity/slgCredits/getGrowthBubble': {'resultCode': 0, 'data': {}},
            SLG_GROWTH_VALUE: {'resultCode': 0, 'data': {'growthValue': 120}},
            SLG_HOME: {'resultCode': 0, 'data': {'unreceivedCreditsVOList': [
                {'recordId': 9, 'showName': '签到', 'showNum': 10}]}},
            TASK_SIGN_INFO: {'resultCode': 0, 'data': {'accumulateCount': 3}},
            GROWTH_TASK_LIST: {'resultCode': 0, 'data': TASKS},
        })
        state = client.status()
        self.assertEqual(state['growth'], 120)
        self.assertEqual(state['sign_count'], 3)
        self.assertEqual(len(state['pending']), 1)
        self.assertEqual(len(cocs), 1)
        self.assertTrue(cocs[0].connected and cocs[0].closed)
        self.assertIn('user/authenticationLogin', cocs[0].calls[0][0])
        self.assertIn('getCmPassPortTokenByUid', cocs[0].calls[1][0])
        auth = [call for call in session.calls if call[1] == AUTH_PATH][0]
        self.assertEqual(auth[2]['json']['ticket'], 'cm-ticket')
        self.assertEqual(auth[2]['json']['ticketType'], 8)
        self.assertEqual(auth[2]['json']['businessType'], 'RIGHTS_MARKET')
        self.assertEqual(session.headers['phone'], 'activity-token')

    def test_login_failure_requires_a_shared_app_login(self):
        session = FakeSession({AUTH_PATH: {'code': '40006', 'data': {}}})
        client = SeedClient(lambda _id=None: dict(CREDENTIALS), session_factory=lambda: session,
                            coc_factory=FakeCoc)
        with self.assertRaises(SeedError) as raised:
            client.status()
        self.assertEqual(raised.exception.code, 'APP_LOGIN_REQUIRED')

    def test_provider_failure_maps_to_default_codes(self):
        with self.assertRaises(SeedError) as raised:
            SeedClient(lambda: {'cookie': '', 'phone': ''}).status()
        self.assertEqual(raised.exception.code, 'APP_LOGIN_REQUIRED')
        with self.assertRaises(SeedError) as raised:
            read_data({'resultCode': -516, 'msg': '请登录'}, stage='阳光值')
        self.assertEqual(raised.exception.code, 'APP_LOGIN_REQUIRED')
        with self.assertRaises(SeedError) as raised:
            read_data({'resultCode': 500, 'msg': '官方繁忙'}, stage='阳光值')
        self.assertEqual((raised.exception.code, str(raised.exception)), ('500', '阳光值未完成：官方繁忙'))

    def test_target_key_reads_the_short_page_name(self):
        self.assertEqual(target_key(TASKS[0]), 'yidongaini')
        self.assertEqual(target_key({'unfinishRedirectUrl': 'https://x/a/b'}), '')

    def test_finish_tasks_visits_shares_and_skips_paid_or_invite_tasks(self):
        client, session, _ = self.build({
            GROWTH_TASK_LIST: {'resultCode': 0, 'data': TASKS},
            BASE + '/cmpp-manage/task/visit': {'code': '0', 'data': None},
            BASE + '/cmpp-manage/task/share': {'code': '0', 'data': True},
        })
        lines, accepted = client.finish_tasks()
        self.assertEqual(accepted, {1, 2})
        self.assertTrue(any('移动AI你' in line for line in lines))
        self.assertTrue(any('订购会员' in line and '跳过' in line for line in lines))
        self.assertFalse(any('已完成' in line for line in lines))
        visit = [call for call in session.calls if call[1].endswith('/task/visit')][0]
        self.assertEqual(visit[2]['json']['visitUrl'], 'yidongaini')
        self.assertEqual(visit[2]['json']['channelCode'], CHANNEL_CODE)

    def test_finish_tasks_does_not_resubmit_tasks_accepted_earlier(self):
        client, session, _ = self.build({GROWTH_TASK_LIST: {'resultCode': 0, 'data': TASKS}})
        lines, accepted = client.finish_tasks(accepted=(1, 2))
        self.assertEqual(accepted, {1, 2})
        self.assertTrue(all(not call[1].endswith(('/task/visit', '/task/share'))
                            for call in session.calls))
        self.assertTrue(any('订购会员' in line for line in lines))

    def test_claim_collects_every_pending_bubble(self):
        client, session, _ = self.build({
            SLG_HOME: {'resultCode': 0, 'data': {'unreceivedCreditsVOList': [
                {'recordId': 1, 'showName': '签到', 'showNum': 10},
                {'recordId': 2, 'showName': '浏览', 'showNum': 5}]}},
            SLG_BUBBLE: {'resultCode': 0, 'data': {}},
        })
        lines, total = client.claim()
        self.assertEqual(total, 15)
        self.assertEqual(len([call for call in session.calls if call[1] == _path(SLG_BUBBLE)]), 2)
        self.assertTrue(any('签到 +10' in line for line in lines))

    def test_sign_today_checks_before_submit_and_rechecks_official_state(self):
        client, session, _ = self.build({
            SIGN_CHECK: {'resultCode': 0, 'data': {}},
            ACCUMULATE_SIGN: {'resultCode': 0, 'data': {}},
            TASK_SIGN_INFO: {'resultCode': 0, 'data': {
                'taskId': 3115, 'signToday': True, 'accumulateCount': 1, 'skuList': []}},
        })
        events = []

        def before_submit():
            events.append('before_submit')

        with client.connect() as connected:
            events.append('submit')
            result = connected.sign_today(before_submit=before_submit)
        self.assertTrue(result['confirmed'])
        self.assertTrue(result['state']['signed_today'])
        self.assertEqual(events, ['submit', 'before_submit'])
        writes = [call[1] for call in session.calls if call[1] in (_path(SIGN_CHECK), _path(ACCUMULATE_SIGN), _path(TASK_SIGN_INFO))]
        self.assertEqual(writes, [_path(SIGN_CHECK), _path(ACCUMULATE_SIGN), _path(TASK_SIGN_INFO)])
        sign_body = [call[2]['json'] for call in session.calls if call[1] == _path(ACCUMULATE_SIGN)][0]
        self.assertEqual(sign_body, {'taskId': 3115, 'channelCode': CHANNEL_CODE, 'needLimit': 0})

    def test_sign_today_marks_unconfirmed_when_recheck_fails(self):
        client, session, _ = self.build({
            SIGN_CHECK: {'resultCode': 0, 'data': {}},
            ACCUMULATE_SIGN: {'resultCode': 0, 'data': {}},
            TASK_SIGN_INFO: {'resultCode': -516, 'msg': '请登录'},
        })
        with client.connect() as connected:
            result = connected.sign_today()
        self.assertFalse(result['confirmed'])
        self.assertTrue(result['recheck_failed'])
        self.assertEqual(result['recheck_code'], 'SESSION_EXPIRED')


class StubClient:
    def __init__(self, signed=False, fail=None, sign_result=None):
        self.signed = signed
        self.fail = fail
        self.sign_result = sign_result
        self.calls = []

    @contextmanager
    def connect(self, login_id=None):
        if self.fail == 'connect':
            raise SeedError('共享 APP 登录已失效。', 'APP_LOGIN_REQUIRED', 401)
        yield self

    def sign_state(self):
        if self.fail == 'state':
            raise SeedError('共享 APP 登录已失效。', 'APP_LOGIN_REQUIRED', 401)
        return {'signed_today': self.signed, 'accumulate_count': 4 if self.signed else 0,
                'need_sms_code': False, 'awards': []}

    def growth_overview(self, activity_id):
        return {'growth': {'growthValue': 110 if self.signed else 100}, 'home': {}}

    def sign_today(self, *, before_submit=None):
        if self.fail == 'sign_uncertain':
            if before_submit:
                before_submit()
            raise SeedError('提交结果暂未核实。', 'RESULT_UNCERTAIN', 502, uncertain=True)
        if before_submit:
            before_submit()
        self.signed = True
        self.calls.append('sign')
        if self.sign_result is not None:
            return self.sign_result
        return {'confirmed': True, 'state': self.sign_state(), 'recheck_failed': False}

    def finish_tasks(self):
        self.calls.append('tasks')
        return ['✓ 任务已上报'], {1}

    def claim(self):
        self.calls.append('claim')
        return ['✓ 领取签到 +10'], 10


class SeedSchedulerTests(unittest.TestCase):
    def build(self, client, **kwargs):
        return SeedScheduler(lambda _id: {}, lambda: [dict(ACCOUNT)],
                             client_factory=lambda _p: client, now=lambda: NOW, **kwargs)

    def test_run_signs_once_then_runs_tasks_and_claim(self):
        client = StubClient()
        scheduler = self.build(client)
        result = scheduler.run(ID)
        self.assertEqual(result['state'], 'done')
        self.assertTrue(result['signed'])
        self.assertEqual(client.calls, ['sign', 'tasks', 'claim'])
        self.assertIn('领取签到', result['message'])
        again = scheduler.run(ID)
        self.assertEqual(again['state'], 'done')
        self.assertEqual(again['message'], result['message'])
        self.assertEqual(client.calls, ['sign', 'tasks', 'claim'])

    def test_previous_official_signed_skips_submit(self):
        client = StubClient(signed=True)
        scheduler = self.build(client)
        result = scheduler.run(ID)
        self.assertEqual(result['state'], 'done')
        self.assertNotIn('sign', client.calls)
        self.assertIn('今日已签到', result['message'])

    def test_login_required_is_recorded_and_stops_auto_retry_for_the_day(self):
        client = StubClient(fail='state')
        scheduler = self.build(client)
        result = scheduler.run(ID)
        self.assertEqual(result['state'], 'login_required')
        self.assertEqual(scheduler.status()['accounts'][0]['state'], 'login_required')
        self.assertEqual(scheduler.run(ID), result)
        self.assertEqual(scheduler.run(ID, manual=True)['state'], 'login_required')

    def test_uncertain_sign_keeps_pending_and_does_not_replay(self):
        client = StubClient(fail='sign_uncertain')
        scheduler = self.build(client)
        result = scheduler.run(ID)
        self.assertEqual(result['state'], 'unknown')
        self.assertIsNotNone(scheduler.status()['accounts'][0]['pending'])
        # 同一日自动流程不重放；人工核对前的提交也被 pending 拦截。
        self.assertEqual(scheduler.run(ID)['state'], 'unknown')
        self.assertEqual(client.calls, [])

    def test_start_time_gates_the_automatic_tick(self):
        client = StubClient()
        scheduler = self.build(client)
        scheduler.data['settings']['start_time'] = '23:00'
        scheduler.tick()
        self.assertEqual(client.calls, [])


class SeedRouteTests(unittest.TestCase):
    def setUp(self):
        from workspace_test_support import create_app
        self.app = create_app()
        self.app.testing = True
        self.http = self.app.test_client()
        self.http.get('/')

    def test_page_and_status_are_served(self):
        self.assertEqual(self.http.get('/seed').status_code, 200)
        payload = self.http.get('/api/seed/status').json
        self.assertIn('settings', payload)
        self.assertTrue(payload['settings']['enabled'])

    def test_run_requires_a_known_account(self):
        response = self.http.post('/api/seed/run', json={'id': 'f' * 32})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json['code'], 'APP_LOGIN_REQUIRED')
        self.assertEqual(self.http.post('/api/seed/run', json={}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
