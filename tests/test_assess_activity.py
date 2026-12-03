import json
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from activities.assess.client import (ENTRY, AssessClient, AssessError, pick_phone_credit,
                                      read_code)
from activities.assess.scheduler import AssessScheduler

NOW = datetime(2026, 12, 3, 10, 0, tzinfo=timezone(timedelta(hours=8)))
ID = 'b' * 32
ACCOUNT = {'id': ID, 'name': '主号', 'phone_masked': '138****0000', 'status': 'active'}
CREDENTIALS = {'cookie': 'JSESSIONID=unit; UID=u', 'phone': '13800000000',
               'profile': {'provinceCode': '851', 'cityCode': '0853'}}
PRIZES = [{'id': 101, 'name': '1元话费券', 'exchangePrice': 10},
          {'id': 102, 'name': '2元话费券', 'exchangePrice': 20},
          {'id': 103, 'name': '视频会员', 'exchangePrice': 20}]


class FakeResponse:
    def __init__(self, payload, text=''):
        self.status_code = 200
        self._payload = payload
        self.text = text
        self.url = 'https://wx.10086.cn/qwhdhub/assess/1024071116'
        self.headers = {}

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {}

    def _respond(self, url):
        path = urlsplit(url).path
        if path not in self.routes:
            raise AssertionError('unexpected request: ' + url)
        return FakeResponse(*self.routes[path]) if isinstance(self.routes[path], tuple) \
            else FakeResponse(self.routes[path])

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=None):
        self.calls.append(('GET', urlsplit(url).path, params))
        return self._respond(url)

    def post(self, url, json=None, headers=None, timeout=None, allow_redirects=None):
        self.calls.append(('POST', urlsplit(url).path, json))
        return self._respond(url)

    def close(self):
        return None


ENTRY_PATH = urlsplit(ENTRY).path
SSO_ROUTES = {
    ENTRY_PATH: ({}, "var loginPath = '/appTokenLogin?sid=unit';"),
    '/qwhdsso/appTokenLogin': {'code': 'SUCCESS', 'data': {'url': ENTRY}},
}


class AssessClientTests(unittest.TestCase):
    def build(self, routes):
        session = FakeSession({**SSO_ROUTES, **routes})
        client = AssessClient(lambda: dict(CREDENTIALS), session_factory=lambda: session)
        return client, session

    def test_status_reads_chance_balance_and_tiers_after_the_shared_app_login(self):
        client, session = self.build({
            '/qwhdhub/assess/markStatus': {'code': 'SUCCESS', 'data': {'score': 10, 'chance': True}},
            '/qwhdhub/account/query': {'code': 'SUCCESS', 'data': {'balance': 30, 'income': 40, 'outcome': 10}},
            '/qwhdhub/activity/info': {'code': 'SUCCESS', 'data': {'prizes': PRIZES}},
            '/qwhdhub/assess/prizeStatus': {'code': 'SUCCESS', 'data': {
                'remain': 3, 'convertType': 'mon',
                'prizeStatusHashMap': {'101': {'stockStatus': True, 'chanceStatus': True}}}},
        })
        state = client.status()
        self.assertTrue(state['chance'])
        self.assertEqual((state['score'], state['balance'], state['remain']), (10, 30, 3))
        sso = [call for call in session.calls if call[1] == '/qwhdsso/appTokenLogin']
        self.assertEqual(sso[0][2]['token'], CREDENTIALS['cookie'])
        self.assertEqual(sso[0][2]['userCheckId'], format(int(CREDENTIALS['phone']), 'x'))
        self.assertEqual([call[1] for call in session.calls if call[0] == 'GET'][1:],
                         [ENTRY_PATH, '/qwhdhub/assess/markStatus', '/qwhdhub/activity/info',
                          '/qwhdhub/assess/prizeStatus'])

    def test_evaluation_submits_a_full_score_once(self):
        client, session = self.build({
            '/qwhdhub/assess/assess': {'code': 'SUCCESS', 'data': {}},
        })
        self.assertIn('评价', client.evaluate())
        call = [item for item in session.calls if item[1] == '/qwhdhub/assess/assess'][0]
        self.assertEqual(call[2]['score'], 10)
        self.assertGreater(call[2]['time'], 0)

    def test_only_known_endpoints_are_allowed(self):
        client, _ = self.build({})
        with client.session() as (transport, referer):
            with self.assertRaises(ValueError):
                client._call(transport, referer, '/assess/bogus')

    def test_official_sso_failure_is_reported_and_requires_a_login_signal(self):
        client = AssessClient(lambda: dict(CREDENTIALS), session_factory=lambda: FakeSession({
            ENTRY_PATH: ({}, "var loginPath = '/appTokenLogin?sid=unit';"),
            '/qwhdsso/appTokenLogin': {'code': 'FAIL', 'msg': '会话失效'},
        }))
        with self.assertRaises(AssessError):
            client.status()
        with self.assertRaises(AssessError) as raised:
            AssessClient(lambda: {'cookie': '', 'phone': ''}).status()
        self.assertEqual(raised.exception.code, 'APP_LOGIN_REQUIRED')

    def test_credit_pick_prefers_the_exact_two_yuan_coupon_and_respects_stock_and_balance(self):
        status = {'101': {'stockStatus': True, 'chanceStatus': True},
                  '102': {'stockStatus': True, 'chanceStatus': True},
                  '103': {'stockStatus': True, 'chanceStatus': True}}
        self.assertEqual(pick_phone_credit(PRIZES, status, 30)['name'], '2元话费券')
        self.assertEqual(pick_phone_credit(PRIZES, status, 12)['name'], '1元话费券')
        self.assertIsNone(pick_phone_credit(PRIZES, status, 5))
        self.assertIsNone(pick_phone_credit(PRIZES, {'101': {'stockStatus': False}}, 99))

    def test_read_code_rejects_provider_errors_with_a_bounded_message(self):
        self.assertEqual(read_code({'code': 'SUCCESS', 'data': {'a': 1}}, stage='x'), {'a': 1})
        with self.assertRaises(AssessError) as raised:
            read_code({'code': 'PRIZE_LIMIT_MONTH', 'msg': '当月次数已用完但不要泄漏手机号'}, stage='兑换')
        self.assertIn('当月', str(raised.exception))


class FakeClient:
    def __init__(self, *, chance=True, balance=30, stock=True, fail=None):
        self.calls, self.chance, self.balance, self.stock, self.fail = [], chance, balance, stock, fail

    def status(self):
        self.calls.append('status')
        if self.fail:
            raise AssessError('共享 APP 登录不可用', 'APP_LOGIN_REQUIRED', 401)
        return {'chance': self.chance, 'score': 10, 'balance': self.balance, 'remain': 4,
                'prizes': PRIZES,
                'prize_status': {str(pid['id']): {'stockStatus': self.stock, 'chanceStatus': True}
                                 for pid in PRIZES}}

    def evaluate(self):
        self.calls.append('evaluate')
        self.chance = False
        self.balance += 10
        return '满分评价完成，+10 评价币'

    def redeem(self, prize_id):
        self.calls.append('redeem:' + str(prize_id))
        return '兑换成功'


class AssessSchedulerTests(unittest.TestCase):
    def build(self, client, *, storage=None, now=None):
        return AssessScheduler(lambda _id: dict(CREDENTIALS), lambda: [dict(ACCOUNT)],
                               storage=storage, client_factory=lambda provider: client,
                               now=now or (lambda: NOW))

    def test_a_single_daily_run_evaluates_then_redeems_the_coupon(self):
        client = FakeClient()
        scheduler = self.build(client)
        result = scheduler.run(ID, manual=True)
        self.assertEqual(client.calls, ['status', 'evaluate', 'status', 'redeem:102'])
        self.assertEqual(result['state'], 'done')
        self.assertIn('2元话费券', result['prize'])

    def test_an_account_that_already_evaluated_only_redeems_when_affordable(self):
        client = FakeClient(chance=False, balance=12)
        result = self.build(client).run(ID, manual=True)
        self.assertEqual(client.calls, ['status', 'redeem:101'])
        self.assertIn('本周已评过', result['message'])

    def test_insufficient_balance_skips_redemption(self):
        client = FakeClient(chance=False, balance=5)
        result = self.build(client).run(ID, manual=True)
        self.assertEqual(client.calls, ['status'])
        self.assertIn('暂无可兑话费券', result['message'])

    def test_login_required_is_surfaced_without_a_retry(self):
        result = self.build(FakeClient(fail=True)).run(ID, manual=True)
        self.assertEqual(result['state'], 'login_required')

    def test_tick_waits_for_the_configured_time_and_never_replays_a_day(self):
        client = FakeClient()
        early = self.build(client, now=lambda: NOW.replace(hour=8, minute=0))
        early.tick()
        self.assertEqual(client.calls, [])
        scheduler = self.build(client)
        scheduler.tick()
        self.assertEqual(client.calls.count('evaluate'), 1)
        scheduler.tick()
        self.assertEqual(client.calls.count('evaluate'), 1)
        self.assertEqual(scheduler.status()['accounts'][0]['state'], 'done')

    def test_settings_require_a_switch_and_a_clock(self):
        scheduler = self.build(FakeClient())
        with self.assertRaises(AssessError):
            scheduler.update_settings({'enabled': 'yes', 'start_time': '09:20'})
        self.assertEqual(scheduler.update_settings({'enabled': False, 'start_time': '08:30'})
                         ['settings'], {'enabled': False, 'start_time': '08:30'})

    def test_records_survive_a_storage_roundtrip(self):
        class Storage:
            def __init__(self):
                self.data = {}

            def load_activity_data(self, key):
                return json.loads(json.dumps(self.data.get(key))) if key in self.data else None

            def save_activity_data(self, key, value):
                self.data[key] = json.loads(json.dumps(value))

        storage = Storage()
        self.build(FakeClient(), storage=storage).tick()
        reloaded = self.build(FakeClient(), storage=storage)
        self.assertEqual(reloaded.status()['accounts'][0]['state'], 'done')


class AssessRouteTests(unittest.TestCase):
    def setUp(self):
        from workspace_test_support import create_app
        self.app = create_app()
        self.app.testing = True
        self.http = self.app.test_client()
        self.http.get('/')

    def test_page_and_status_are_available_and_do_not_touch_the_provider(self):
        page = self.http.get('/assess')
        self.assertEqual(page.status_code, 200)
        self.assertIn('评价有礼', page.get_data(as_text=True))
        status = self.http.get('/api/assess/status')
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json['accounts'], [])
        self.assertIn('settings', status.json)

    def test_run_requires_an_account_id(self):
        self.assertEqual(self.http.post('/api/assess/run', json={}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
