from datetime import datetime, timedelta, timezone
import unittest
from urllib.parse import urlsplit

from activities.coc3_shop import Coc3Error, Coc3ShopClient
from activities.huashi.client import DiyError, HuashiClient
from activities.huashi.scheduler import HuashiScheduler
from activities.xyzz.client import XyzzClient

SHANGHAI = timezone(timedelta(hours=8))
NOW = datetime(2026, 12, 30, 10, 0, tzinfo=SHANGHAI)
ACCOUNT = {'id': 'account-fixture', 'name': '主号', 'phone_masked': '138****0000', 'status': 'active'}
CREDENTIALS = {'id': 'account-fixture', 'phone': '13800000000',
               'cookie': 'JSESSIONID=unit; UID=unit',
               'profile': {'provinceCode': '851', 'cityCode': '0853'}}


class FakeResponse:
    def __init__(self, payload, *, status=200, text='', headers=None, url=''):
        self._payload, self.status_code, self.text = payload, status, text
        self.headers, self.url = headers or {}, url

    def json(self):
        return self._payload


class CocSession:
    def __init__(self):
        self.headers, self.calls, self.remaining = {}, [], 1

    def post(self, url, *, json=None, timeout=None, allow_redirects=None, **kwargs):
        path = urlsplit(url).path
        self.calls.append((path, json))
        if path.endswith('/userLoginV2'):
            self.assert_login(json)
            return FakeResponse({'code': '0', 'data': {'mobileMask': '138****0000', 'token': 'phone-token'}})
        if path.endswith('/lottery/residueLotteryCount'):
            return FakeResponse({'code': '200', 'data': self.remaining})
        if path.endswith('/task/getTaskList'):
            return FakeResponse({'resultCode': 0, 'data': {'taskQueryTimeVOS': [
                {'taskId': 3274, 'completedNum': 0, 'totalNum': 1}]}})
        if path.endswith('/task/visit'):
            if json.get('taskId'):
                self.remaining = 2
            return FakeResponse({'code': '200', 'data': None})
        if path.endswith('/lottery/lottery'):
            self.remaining = 0
            return FakeResponse({'code': '200', 'data': {
                'activitySales': {'salesUnitId': '1', 'salesUnitName': '2元话费券'},
                'lotteryRecord': 'record-1'}})
        if path.endswith('/lottery/receivePrize'):
            return FakeResponse({'resultCode': 0, 'data': None})
        raise AssertionError(path)

    @staticmethod
    def assert_login(body):
        if body.get('ticketType') != 11 or body.get('businessType') != 'RIGHTS_MARKET':
            raise AssertionError(body)

    def close(self):
        return None


class Coc3ClientTests(unittest.TestCase):
    def test_cached_activity_jsessionid_is_reused_for_write_session(self):
        class Cookie:
            name, domain = 'JSESSIONID', 'dev.coc.10086.cn'
            def is_expired(self):
                return False

        class Jar:
            def __init__(self):
                self.jar = []
            def set(self, name, value, domain=None, path=None):
                self.jar.append(Cookie())

        class CookieSession(CocSession):
            def __init__(self):
                super().__init__()
                self.cookies = Jar()

        class Cache:
            def peek(self, scope, snapshot):
                if scope == 'national-rights-market:dou-miao':
                    return {'cookies': [{'name': 'JSESSIONID', 'value': 'session-cookie',
                                         'domain': 'dev.coc.10086.cn', 'expires': None}]}
                return None

        session = CookieSession()
        client = Coc3ShopClient(lambda: dict(CREDENTIALS), session_factory=lambda: session,
                                credential_cache=Cache())
        client._ensure_cookie(session, dict(CREDENTIALS))
        self.assertEqual(len(session.cookies.jar), 1)
        self.assertEqual(session.cookies.jar[0].name, 'JSESSIONID')

    def test_xyzz_draws_and_receives_with_official_payload(self):
        session = CocSession()
        sleeps = []
        client = XyzzClient(lambda: dict(CREDENTIALS), session_factory=lambda: session,
                            sleep=sleeps.append)
        result = client.run()
        self.assertEqual(result['state'], 'done')
        self.assertEqual(result['wins'], ['2元话费券'])
        self.assertEqual(session.headers.get('phone'), 'phone-token')
        draws = [body for path, body in session.calls if path.endswith('/lottery/lottery')]
        self.assertEqual(len(draws), 1)
        self.assertEqual(draws[0]['activityId'], 17926)
        self.assertEqual(draws[0]['channelNo'], 'P00000011939')
        self.assertTrue(draws[0]['manualReceive'])
        receive = [body for path, body in session.calls if path.endswith('/lottery/receivePrize')]
        self.assertEqual(receive[0]['serialNumbers'], ['record-1'])
        self.assertEqual(receive[0]['activityType'], 3)

    def test_visit_task_waits_and_retries_rate_limit(self):
        calls = []

        class RateSession:
            headers = {}

            def post(self, url, **kwargs):
                calls.append(url)
                if len(calls) == 1:
                    return FakeResponse({'code': '200', 'data': '访问过于频繁'})
                return FakeResponse({'code': '200', 'data': None})

            def close(self):
                return None

        sleeps = []
        client = Coc3ShopClient(lambda: dict(CREDENTIALS), session_factory=lambda: RateSession(),
                                sleep=sleeps.append)
        session = RateSession()
        ok, detail = client.visit_task(session, {'channelCode': 'c', 'visitUrl': 'zzcj3'},
                                       tries=2)
        self.assertTrue(ok)
        self.assertEqual(detail, '')
        self.assertEqual(sleeps, [15])

    def test_missing_login_token_is_reported_without_retry(self):
        class BadSession(CocSession):
            def post(self, url, **kwargs):
                if url.endswith('/userLoginV2'):
                    return FakeResponse({'code': '401', 'msg': '登录已失效'})
                raise AssertionError(url)

        client = Coc3ShopClient(lambda: dict(CREDENTIALS), session_factory=lambda: BadSession())
        with self.assertRaises(Coc3Error) as raised:
            client.remain_connected() if hasattr(client, 'remain_connected') else client._login(
                BadSession(), CREDENTIALS)
        self.assertEqual(raised.exception.code, 'APP_LOGIN_REQUIRED')


class HuashiSession:
    def __init__(self):
        self.headers, self.calls = {}, []

    def get(self, url, **kwargs):
        path = urlsplit(url).path
        if path.startswith('/qwhdhub') and path != '/qwhdhub/diy-client/1126086939':
            path = path[len('/qwhdhub'):]
        self.calls.append(('GET', path, kwargs))
        if path == '/qwhdhub/diy-client/1126086939':
            return FakeResponse({}, text="var loginPath = '/appTokenLogin?sid=unit';", url=url)
        if path.startswith('/diyTask/startBrowse/'):
            return FakeResponse({}, status=302, headers={'location': 'https://wx.10086.cn/qwhdhub/'}, url=url)
        if path == '/diyTask/list/50HQAg0-9YaSW4St7MDT':
            return FakeResponse({'code': 'SUCCESS', 'data': [{
                'taskId': 'task-1', 'name': '浏览活动', 'type': 'browse', 'taskStage': 'UNDO',
                'todayRemain': 1, 'url': '/qwhdhub/diyTask/startBrowse/abc?x=1'}]}, url=url)
        if path == '/diyLottery/queryWinRecord':
            return FakeResponse(None, url=url)
        raise AssertionError(url)

    def post(self, url, *, json=None, **kwargs):
        path = urlsplit(url).path
        if path.startswith('/qwhdhub'):
            path = path[len('/qwhdhub'):]
        self.calls.append(('POST', path, json))
        if path == '/qwhdsso/appTokenLogin':
            return FakeResponse({'code': 'SUCCESS', 'data': {
                'url': 'https://wx.10086.cn/qwhdhub/diy-client/1126086939'}})
        if path == '/api/diySaturdayGame/getClockInStatus':
            return FakeResponse({'code': 'SUCCESS', 'data': {'signed': False, 'currentCycleDay': 1}})
        if path == '/api/diySaturdayGame/clockIn':
            return FakeResponse({'code': 'SUCCESS', 'data': None})
        if path == '/diyTask/list/50HQAg0-9YaSW4St7MDT':
            return FakeResponse({'code': 'SUCCESS', 'data': [{
                'taskId': 'task-1', 'name': '浏览活动', 'type': 'browse', 'taskStage': 'UNDO',
                'todayRemain': 1, 'url': '/qwhdhub/diyTask/startBrowse/abc?x=1'}]})
        if path == '/diyTask/queryTmpCache':
            return FakeResponse({'code': 'SUCCESS', 'data': {'dataList': []}})
        if path.startswith('/diyLottery/period/remain/'):
            return FakeResponse({'code': 'SUCCESS', 'data': {'remain': 0, 'remainGameVal': 0}})
        raise AssertionError(url)

    def close(self):
        return None


class HuashiClientTests(unittest.TestCase):
    def test_run_clocks_tasks_and_respects_reserve(self):
        session = HuashiSession()
        client = HuashiClient(lambda: dict(CREDENTIALS), session_factory=lambda: session,
                              sleep=lambda _seconds: None,
                              now=lambda: datetime(2026, 12, 26, 10, 0, tzinfo=SHANGHAI).timestamp())
        result = client.run()
        self.assertEqual(result['state'], 'done')
        browse = [call for call in session.calls if call[0] == 'GET' and call[1].startswith('/diyTask/startBrowse/')]
        self.assertEqual(len(browse), 1)
        self.assertFalse(browse[0][2]['allow_redirects'])
        self.assertFalse(any(path.startswith('/diyLottery/lotterySafely/') for _, path, _ in session.calls))
        self.assertTrue(client._seckill_reserve())

    def test_missing_credentials_is_login_required(self):
        client = HuashiClient(lambda: {'cookie': '', 'phone': ''}, session_factory=lambda: HuashiSession())
        result = client.run()
        self.assertEqual(result['state'], 'login_required')
        self.assertEqual(result['code'], 'APP_LOGIN_REQUIRED')


class FakeHuashiClient:
    instances = []

    def __init__(self, provider):
        self.run_calls, self.seckill_calls = [], []
        FakeHuashiClient.instances.append(self)

    def run(self, dead=None):
        self.run_calls.append(dead)
        return {'state': 'done', 'message': 'daily-done', 'steps': [], 'wins': [], 'dead': {}}

    def run_seckill(self, target_ts=None):
        self.seckill_calls.append(target_ts)
        return {'state': 'done', 'message': 'seckill-done', 'wins': ['券'], 'uncertain': False}


class HuashiSchedulerTests(unittest.TestCase):
    def setUp(self):
        FakeHuashiClient.instances = []

    def test_saturday_seckill_runs_once_per_slot_and_is_persisted(self):
        saturday = datetime(2026, 12, 26, 9, 58, tzinfo=SHANGHAI)
        scheduler = HuashiScheduler(lambda _id: dict(CREDENTIALS), lambda: [dict(ACCOUNT)],
                                    client_factory=FakeHuashiClient, now=lambda: saturday,
                                    wait=lambda _seconds: True)
        scheduler.data['settings'] = {'enabled': True, 'start_time': '23:00'}
        scheduler.tick()
        for worker in list(scheduler.seckill_threads):
            worker.join(timeout=2)
        self.assertEqual(len(FakeHuashiClient.instances[0].seckill_calls), 1)
        self.assertIn('2026-12-26 10:00', scheduler.data['seckill_records'][ACCOUNT['id']])
        scheduler.tick()
        for worker in list(scheduler.seckill_threads):
            worker.join(timeout=2)
        self.assertEqual(len(FakeHuashiClient.instances[0].seckill_calls), 1)

    def test_disabled_auto_task_does_not_start_seckill(self):
        saturday = datetime(2026, 12, 26, 9, 58, tzinfo=SHANGHAI)
        scheduler = HuashiScheduler(lambda _id: dict(CREDENTIALS), lambda: [dict(ACCOUNT)],
                                    client_factory=FakeHuashiClient, now=lambda: saturday,
                                    wait=lambda _seconds: True)
        scheduler.data['settings'] = {'enabled': False, 'start_time': '09:05'}
        scheduler.tick()
        self.assertEqual(FakeHuashiClient.instances, [])


class NewActivityRouteTests(unittest.TestCase):
    def test_routes_and_pages_register_and_defaults_expose_status(self):
        from tests.workspace_test_support import create_app
        app = create_app()
        app.testing = True
        client = app.test_client()
        client.get('/')
        for path, base in (('/zhouzhou', '/api/zhouzhou'),
                           ('/xyzz', '/api/xyzz'),
                           ('/huashi', '/api/huashi'),
                           ('/lucky-three', '/api/lucky-three')):
            with self.subTest(path=path):
                page = client.get(path)
                self.assertEqual(page.status_code, 200)
                status = client.get(base + '/status')
                self.assertEqual(status.status_code, 200)
                self.assertIn('settings', status.json)
        self.assertEqual(client.post('/api/huashi/run', json={}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
