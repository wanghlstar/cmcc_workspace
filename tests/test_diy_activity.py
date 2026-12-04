import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from activities.diy.client import DiyClient, DiyError, parse_entry
from activities.diy.scheduler import DiyScheduler, normalize_activities

NOW = datetime(2026, 12, 5, 13, 0, tzinfo=timezone(timedelta(hours=8)))  # 周六 13:00
ID = 'd' * 32
ACCOUNT = {'id': ID, 'name': '主号', 'phone_masked': '138****0000', 'status': 'active'}
CREDENTIALS = {'cookie': 'JSESSIONID=unit; UID=u', 'phone': '13800000000',
               'profile': {'provinceCode': '851', 'cityCode': '0853'}}
ENTRY = 'https://wx.10086.cn/qwhdhub/diy-client/1126086939?A_C_CODE=x&channelId=P00000119581'
COMPONENT = '50HQAg0-9YaSW4St7MDT'
LOTTERY = {'component': COMPONENT, 'wallet_key': 'remainGameVal', 'cost': 10, 'count_key': 'remain',
           'weekday': 6, 'start_hour': 12, 'label': '游戏币', 'stop_on_miss': True}
ACTIVITIES = [{'name': '周六游戏中心', 'entry': ENTRY, 'task_component': COMPONENT, 'lottery': LOTTERY}]


class FakeResponse:
    def __init__(self, payload, text=''):
        self.status_code = 200
        self._payload, self.text, self.headers = payload, text, {}
        self.url = ENTRY

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {}

    def _respond(self, url):
        path = urlsplit(url).path
        if path not in self.routes:
            raise AssertionError('unexpected request: ' + url)
        value = self.routes[path]
        return FakeResponse(value if isinstance(value, dict) else value[0],
                            value[1] if not isinstance(value, dict) else '')

    def get(self, url, headers=None, timeout=None, allow_redirects=None):
        self.calls.append(('GET', urlsplit(url).path))
        return self._respond(url)

    def post(self, url, json=None, headers=None, timeout=None, allow_redirects=None):
        self.calls.append(('POST', urlsplit(url).path))
        return self._respond(url)

    def close(self):
        return None


BASE = '/qwhdhub'
SSO = {
    urlsplit(ENTRY).path: ({}, "var loginPath = '/appTokenLogin?sid=unit';"),
    '/qwhdsso/appTokenLogin': {'code': 'SUCCESS', 'data': {'url': ENTRY}},
    BASE + '/diyTask/list/' + COMPONENT: {'code': 'SUCCESS', 'data': [
        {'taskId': 11, 'taskStage': 'UNDO'}, {'taskId': 12, 'taskStage': 'DONE'}]},
    BASE + '/diyTask/finish/11': {'code': 'SUCCESS', 'data': {}},
    BASE + '/diyLottery/period/remain/' + COMPONENT: {'code': 'SUCCESS',
        'data': {'remainGameVal': 30, 'remain': 5}},
    BASE + '/diyLottery/lotterySafely/' + COMPONENT: {'code': 'NOT_WON', 'msg': '未中奖'},
}


class DiyClientTests(unittest.TestCase):
    def build(self, extra=None):
        session = FakeSession({**SSO, **(extra or {})})
        return DiyClient(lambda: dict(CREDENTIALS), session_factory=lambda: session), session

    def test_tasks_lists_undo_items_after_the_shared_app_sso(self):
        client, session = self.build()
        tasks = client.tasks(ENTRY, COMPONENT)
        self.assertEqual([item['taskId'] for item in tasks], [11, 12])
        sso = [call for call in session.calls if call[1] == '/qwhdsso/appTokenLogin'][0]
        self.assertEqual(sso[0], 'POST')

    def test_finish_verifies_the_task_left_the_undo_list(self):
        client, session = self.build({
            BASE + '/diyTask/list/' + COMPONENT: {'code': 'SUCCESS', 'data': [
                {'taskId': 12, 'taskStage': 'DONE'}]}})
        self.assertIsNone(client.finish(ENTRY, COMPONENT, 11))

    def test_lottery_reports_not_won_as_a_result_instead_of_an_error(self):
        client, _ = self.build()
        self.assertIsNone(client.lottery(ENTRY, COMPONENT))

    def test_remain_reads_the_configured_wallet(self):
        client, _ = self.build()
        self.assertEqual(client.remain(ENTRY, COMPONENT)['remainGameVal'], 30)

    def test_unknown_endpoint_is_refused(self):
        client, _ = self.build()
        with client.session(ENTRY) as (transport, referer):
            with self.assertRaises(ValueError):
                client._call(transport, referer, '/qwhdhub/other')

    def test_entry_must_be_an_official_page(self):
        with self.assertRaises(DiyError):
            parse_entry('https://evil.example.com/qwhdhub/x')
        with self.assertRaises(DiyError):
            parse_entry('http://wx.10086.cn/qwhdhub/x')

    def test_config_validation_requires_name_entry_and_component(self):
        with self.assertRaises(DiyError):
            normalize_activities([])
        with self.assertRaises(DiyError):
            normalize_activities([{'name': 'x', 'entry': ENTRY}])
        with self.assertRaises(DiyError):
            normalize_activities([{'name': 'x', 'entry': 'https://evil/x', 'task_component': 'c'}])
        with self.assertRaises(DiyError):
            normalize_activities([{'name': 'x', 'entry': ENTRY, 'task_component': 'c',
                                   'lottery': {'component': 'c', 'cost': 0}}])


class DiySchedulerTests(unittest.TestCase):
    def build(self, client, **kwargs):
        return DiyScheduler(lambda _id: {}, lambda: [dict(ACCOUNT)], client_factory=lambda _p: client,
                            now=lambda: NOW, **kwargs)

    def test_one_run_per_activity_and_day(self):
        client = DiyClient(lambda: dict(CREDENTIALS), session_factory=lambda: FakeSession(SSO))
        scheduler = self.build(client)
        scheduler.data['activities'] = normalize_activities(ACTIVITIES)
        result = scheduler.run('周六游戏中心', ID)
        self.assertEqual(result['state'], 'done')
        self.assertIn('任务完成 1 个', result['message'])
        again = scheduler.run('周六游戏中心', ID)
        self.assertEqual(again, result)

    def test_lottery_only_runs_inside_its_window(self):
        client = DiyClient(lambda: dict(CREDENTIALS), session_factory=lambda: FakeSession(SSO))
        scheduler = self.build(client)
        scheduler.data['activities'] = normalize_activities(ACTIVITIES)
        scheduler.data['activities'][0]['lottery']['weekday'] = 7   # 今天周六，窗口不在
        result = scheduler.run('周六游戏中心', ID)
        self.assertIn('未到开放窗口', result['message'])
        scheduler.data['activities'][0]['lottery'].update(weekday=6, start_hour=12)
        scheduler.forget(ID)
        result = scheduler.run('周六游戏中心', ID)
        self.assertIn('已抽 1 次：未中奖', result['message'])

    def test_login_required_stops_automatic_retry_for_the_day(self):
        class Denied(DiyClient):
            def tasks(self, entry, component):
                raise DiyError('共享 APP 登录不可用，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
        scheduler = self.build(Denied(lambda: {}))
        scheduler.data['activities'] = normalize_activities(ACTIVITIES)
        result = scheduler.run('周六游戏中心', ID)
        self.assertEqual(result['state'], 'login_required')
        self.assertEqual(scheduler.run('周六游戏中心', ID), result)


class DiyRouteTests(unittest.TestCase):
    def setUp(self):
        from workspace_test_support import create_app
        self.app = create_app()
        self.app.testing = True
        self.http = self.app.test_client()
        self.http.get('/')

    def test_page_and_status_are_served(self):
        self.assertEqual(self.http.get('/diy-activity').status_code, 200)
        payload = self.http.get('/api/diy/status').json
        self.assertIn('settings', payload)
        self.assertTrue(payload['activities'])

    def test_settings_and_run_validate_their_payload(self):
        self.assertEqual(self.http.post('/api/diy/settings', json={'enabled': True}).status_code, 400)
        self.assertEqual(self.http.post('/api/diy/run', json={}).status_code, 400)
        self.assertEqual(self.http.post('/api/diy/run',
                                        json={'id': 'f' * 32, 'activity': 'nope'}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
