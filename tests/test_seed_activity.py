import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from activities.seed.client import (ACTIVITY_ID, LOGIN_URL, SeedClient, SeedError, read_data,
                                    target_key)
from activities.seed.scheduler import SeedScheduler

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone(timedelta(hours=8)))
ID = 'c' * 32
ACCOUNT = {'id': ID, 'name': '主号', 'phone_masked': '138****0000', 'status': 'active'}
CREDENTIALS = {'cookie': 'JSESSIONID=unit; UID=u', 'phone': '13800000000'}
TASKS = [
    {'taskId': 1, 'taskMainTitle': '移动AI你', 'taskType': 1, 'isFinish': 0,
     'unfinishRedirectUrl': 'https://dev.coc.10086.cn/coc3/canvas/x/online/yidongaini?x=1'},
    {'taskId': 2, 'taskMainTitle': '每日分享', 'taskType': 2, 'isFinish': 0},
    {'taskId': 3, 'taskMainTitle': '订购会员', 'taskType': 3, 'isFinish': 0},
    {'taskId': 4, 'taskMainTitle': '已完成', 'taskType': 1, 'isFinish': 1,
     'unfinishRedirectUrl': 'https://dev.coc.10086.cn/coc3/canvas/x/online/done'},
]


class FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {}

    def post(self, url, json=None, headers=None, timeout=None):
        path = urlsplit(url).path
        self.calls.append(('POST', path, json))
        if path not in self.routes:
            raise AssertionError('unexpected request: ' + url)
        return FakeResponse(self.routes[path])

    def close(self):
        return None


LOGIN = urlsplit(LOGIN_URL).path
LOGIN_ROUTE = {LOGIN: {'data': {'token': 'activity-token'}}}


class SeedClientTests(unittest.TestCase):
    def build(self, routes):
        session = FakeSession({**LOGIN_ROUTE, **routes})
        return SeedClient(lambda: dict(CREDENTIALS), session_factory=lambda: session), session

    def test_status_exchanges_the_shared_app_cookie_for_the_activity_token(self):
        client, session = self.build({
            '/coc3/coc3-market-activity/api/activity/slgCredits/queryGrowthValue':
                {'resultCode': 0, 'data': {'growthValue': 120}},
            '/coc3/coc3-market-activity/api/activity/slgCredits/getSlgCreditsHomePage':
                {'resultCode': 0, 'data': {'unreceivedCreditsVOList': [{'recordId': 9, 'showName': '签到', 'showNum': 10}]}},
            '/coc3/coc3-market-activity/cmpp-manage/task/getTaskSignInfo':
                {'resultCode': 0, 'data': {'accumulateCount': 3}},
            '/coc3/coc3-market-activity/cmpp-manage/task/getGrowthTaskList':
                {'resultCode': 0, 'data': TASKS},
        })
        state = client.status()
        self.assertEqual(state['growth'], 120)
        self.assertEqual(state['sign_count'], 3)
        self.assertEqual(len(state['pending']), 1)
        login = [call for call in session.calls if call[1] == LOGIN][0]
        self.assertEqual(login[2]['ticket'], CREDENTIALS['cookie'])
        self.assertEqual(login[2]['businessType'], 'RIGHTS_MARKET')
        self.assertEqual(session.headers['phone'], 'activity-token')

    def test_login_failure_requires_a_shared_app_login(self):
        session = FakeSession({LOGIN: {'data': {}}})
        client = SeedClient(lambda: dict(CREDENTIALS), session_factory=lambda: session)
        with self.assertRaises(SeedError) as raised:
            client.status()
        self.assertEqual(raised.exception.code, 'APP_LOGIN_REQUIRED')

    def test_provider_failure_maps_to_default_codes(self):
        client = SeedClient(lambda: {'cookie': '', 'phone': ''})
        with self.assertRaises(SeedError) as raised:
            client.status()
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
        client, session = self.build({
            '/coc3/coc3-market-activity/cmpp-manage/task/getGrowthTaskList':
                {'resultCode': 0, 'data': TASKS},
            '/coc3/coc3-market-activity/cmpp-manage/task/visit': {'resultCode': 0, 'data': None},
            '/coc3/coc3-market-activity/cmpp-manage/task/share': {'resultCode': 0, 'data': True},
        })
        lines, accepted = client.finish_tasks()
        self.assertEqual(accepted, {1, 2})
        self.assertTrue(any('移动AI你' in line for line in lines))
        self.assertTrue(any('订购会员' in line and '跳过' in line for line in lines))
        self.assertFalse(any('已完成' in line for line in lines))
        visit = [call for call in session.calls if call[1].endswith('/task/visit')][0]
        self.assertEqual(visit[2]['visitUrl'], 'yidongaini')
        self.assertIn('channelCode', visit[2])

    def test_finish_tasks_does_not_resubmit_tasks_accepted_earlier(self):
        client, session = self.build({
            '/coc3/coc3-market-activity/cmpp-manage/task/getGrowthTaskList':
                {'resultCode': 0, 'data': TASKS},
        })
        lines, accepted = client.finish_tasks(accepted=(1, 2))
        self.assertEqual(accepted, {1, 2})
        self.assertTrue(all(not call[1].endswith(('/task/visit', '/task/share'))
                            for call in session.calls))
        self.assertTrue(any('订购会员' in line for line in lines))

    def test_claim_collects_every_pending_bubble(self):
        client, session = self.build({
            '/coc3/coc3-market-activity/api/activity/slgCredits/getSlgCreditsHomePage':
                {'resultCode': 0, 'data': {'unreceivedCreditsVOList': [
                    {'recordId': 1, 'showName': '签到', 'showNum': 10},
                    {'recordId': 2, 'showName': '浏览', 'showNum': 5}]}},
            '/coc3/coc3-market-activity/api/activity/slgCredits/getGrowthBubble':
                {'resultCode': 0, 'data': {}},
        })
        lines, total = client.claim()
        self.assertEqual(total, 15)
        self.assertEqual(len([call for call in session.calls if call[1].endswith('/getGrowthBubble')]), 2)
        self.assertTrue(any('签到 +10' in line for line in lines))


class StubClient:
    def __init__(self, state=None, fail=None):
        self.state, self.fail, self.calls = state or {}, fail, []

    def status(self):
        return self.state

    def sign(self):
        self.calls.append('sign')
        return '签到成功：+10 阳光值'

    def finish_tasks(self, accepted=()):
        self.calls.append('tasks')
        return ['✓ 任务已上报'], {1}

    def claim(self):
        self.calls.append('claim')
        return ['✓ 领取签到 +10'], 10


class SeedSchedulerTests(unittest.TestCase):
    def build(self, client, **kwargs):
        return SeedScheduler(lambda _id: {}, lambda: [dict(ACCOUNT)], client_factory=lambda _p: client,
                             now=lambda: NOW, **kwargs)

    def test_one_run_per_account_and_day(self):
        client = StubClient({'growth': 100, 'sign_count': 0})
        scheduler = self.build(client)
        first = scheduler.run(ID)
        self.assertEqual(first['state'], 'done')
        self.assertIn('+10', first['message'])
        self.assertEqual(client.calls, ['sign', 'tasks', 'claim'])
        again = scheduler.run(ID)
        self.assertEqual(again, first)
        self.assertEqual(client.calls, ['sign', 'tasks', 'claim'])

    def test_previous_sign_count_means_today_is_already_signed(self):
        client = StubClient({'growth': 110, 'sign_count': 5})
        scheduler = self.build(client)
        scheduler.data['accounts'] = {ID: {'last_sign_count': 4}}
        result = scheduler.run(ID)
        self.assertNotIn('sign', client.calls)
        self.assertIn('今日已签到', result['message'])

    def test_login_required_is_recorded_and_stops_retry_for_the_day(self):
        class Denied(StubClient):
            def status(self):
                raise SeedError('共享 APP 登录已失效，请在账号管理重新登录后再试。',
                                'APP_LOGIN_REQUIRED', 401)
        scheduler = self.build(Denied())
        result = scheduler.run(ID)
        self.assertEqual(result['state'], 'login_required')
        self.assertEqual(scheduler.status()['accounts'][0]['state'], 'login_required')
        # 自动流程当天不再重试；用户手动点仍会重新尝试（修好登录后即可恢复）
        self.assertEqual(scheduler.run(ID), result)
        self.assertEqual(scheduler.run(ID, manual=True)['state'], 'login_required')

    def test_start_time_gates_the_automatic_tick(self):
        client = StubClient({'growth': 1, 'sign_count': 0})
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
