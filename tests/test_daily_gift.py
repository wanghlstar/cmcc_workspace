from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from activities.daily_gift.client import (
    CHANNEL, DailyGiftClient, HAR_CHANNEL, HAR_WT_AC, LOTTERY_IDS, LOTTERY_PAGES,
    PAGE_KEY, SIGN_TASK_ID,
)

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=timezone(timedelta(hours=8)))
CREDENTIALS = {'cookie': 'JSESSIONID=unit; UID=u', 'phone': '13800000000',
               'profile': {'provinceCode': '851', 'cityCode': '0853'}}
BASE = '/coc3/coc3-market-activity/cmpp-manage'


class FakeResponse:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {}

    def _respond(self, url):
        value = self.routes[urlsplit(url).path]
        if callable(value):
            value = value()
        return FakeResponse(value)

    def get(self, url, **kwargs):
        self.calls.append(('GET', urlsplit(url).path, kwargs))
        return self._respond(url)

    def post(self, url, **kwargs):
        self.calls.append(('POST', urlsplit(url).path, kwargs))
        return self._respond(url)

    def close(self):
        return None


def build_session(sign_today=False, counts=None):
    counts = dict(counts or {17788: 0, 17789: 0, 18091: 0})
    sign = {'today': sign_today}

    def sign_status():
        return {'resultCode': 0, 'data': {
            'taskId': SIGN_TASK_ID, 'accumulateCount': 3 if sign['today'] else 2,
            'signToday': sign['today'], 'limitCount': False, 'skuList': [],
        }}

    def sign_call():
        sign['today'] = True
        return {'resultCode': 0, 'data': [{'awardName': '签到即得2GB'}]}

    def count_call(body):
        activity = body['activityId']
        if counts.get(activity, 0) > 0 and activity in drawn_after:
            pass
        return {'code': '200', 'data': counts.get(activity, 0), 'success': True}

    drawn_after = set()

    def residue(body=None):
        return None

    def count_factory(body=None):
        return None

    routes = {
        '/coc3/gr/login/ssoRights/userLoginV2': {'code': '0', 'data': {'token': 'phone-token'}},
        BASE + '/task/getTaskSignInfo': sign_status,
        BASE + '/task/accumulateSign': sign_call,
    }
    for activity in LOTTERY_IDS:
        def make_count(activity=activity):
            state = {'remaining': counts[activity]}

            def read(_body=None):
                return {'code': '200', 'data': state['remaining'], 'success': True}

            def draw(_body=None):
                state['remaining'] = 0
                return {'code': '60000', 'data': {
                    'activitySales': {'salesUnitId': '1', 'showName': '100MB流量日包券'},
                    'lotteryRecord': {'id': 'record-%s' % activity},
                }}
            return read, draw
        # count and draw share the same path with different bodies; route callable inspects nothing
        # so use a small wrapper below via custom session subclass instead.
    return routes


class DailyGiftSession(FakeSession):
    def __init__(self, sign_today=False, counts=None):
        super().__init__({})
        self.sign_today = sign_today
        self.counts = dict(counts or {17788: 0, 17789: 0, 18091: 0})
        self.draws = set()

    def _payload(self, method, path, kwargs):
        if path == '/coc3/gr/login/ssoRights/userLoginV2':
            return {'code': '0', 'data': {'token': 'phone-token'}}
        if path == BASE + '/task/getTaskSignInfo':
            return {'resultCode': 0, 'data': {
                'taskId': SIGN_TASK_ID, 'accumulateCount': 3 if self.sign_today else 2,
                'signToday': self.sign_today, 'limitCount': False, 'skuList': [],
            }}
        if path == BASE + '/task/accumulateSign':
            self.sign_today = True
            return {'resultCode': 0, 'data': [{'awardName': '签到即得2GB'}]}
        if path.endswith('/lottery/residueLotteryCount'):
            activity = kwargs['json']['activityId']
            return {'code': '200', 'data': self.counts.get(activity, 0), 'success': True}
        if path.endswith('/lottery/lottery'):
            activity = kwargs['json']['activityId']
            self.counts[activity] = 0
            return {'code': '60000', 'data': {
                'activitySales': {'salesUnitId': '1', 'showName': '100MB流量日包券'},
                'lotteryRecord': '4282220487343603714' if activity in LOTTERY_PAGES else {'id': 'record-%s' % activity},
            }}
        if path.endswith('/lottery/receivePrize'):
            return {'resultCode': 0, 'msg': 'success', 'data': None}
        if path.endswith('/lottery/giveUpPrize'):
            return {'resultCode': 0, 'msg': 'success', 'data': None}
        if path.endswith('/api/activity/checkActivityMutex'):
            return {'resultCode': 0, 'data': {'status': 0}}
        raise AssertionError('unexpected ' + method + ' ' + path)

    def get(self, url, **kwargs):
        path = urlsplit(url).path
        self.calls.append(('GET', path, kwargs))
        return FakeResponse(self._payload('GET', path, kwargs))

    def post(self, url, **kwargs):
        path = urlsplit(url).path
        self.calls.append(('POST', path, kwargs))
        return FakeResponse(self._payload('POST', path, kwargs))


class DailyGiftClientTests(unittest.TestCase):
    def build(self, *, sign_today=False, counts=None):
        session = DailyGiftSession(sign_today=sign_today, counts=counts)
        client = DailyGiftClient(lambda: dict(CREDENTIALS), now=lambda: NOW,
                                 session_factory=lambda: session)
        return client, session

    def test_signs_then_draws_available_chance_and_verifies(self):
        client, session = self.build(counts={17788: 1, 17789: 0, 18091: 0})
        with patch.object(DailyGiftClient, '_wheel_params', return_value='[]'):
            result = client.run()
        self.assertEqual(result['state'], 'done')
        self.assertIn('签到成功：签到即得2GB', result['message'])
        self.assertIn('活动 17788：100MB流量日包券（剩余 0 次）', result['message'])
        sign_call = [c for c in session.calls if c[1] == BASE + '/task/accumulateSign'][0]
        self.assertEqual(sign_call[2]['json'],
                         {'taskId': 3157, 'channelCode': CHANNEL, 'needLimit': 0})
        lottery_calls = [c for c in session.calls if c[1].endswith('/lottery/lottery')]
        self.assertEqual(len(lottery_calls), 1)
        self.assertEqual(lottery_calls[0][2]['json'],
                         {'activityId': 17788, 'channelNo': CHANNEL,
                          'referer': PAGE_KEY, 'manualReceive': True})
        self.assertEqual(lottery_calls[0][2]['headers'],
                         {'wasmParams': '[]', 'gr-risk-p3': ''})

    def test_already_signed_and_no_chances_does_not_submit(self):
        client, session = self.build(sign_today=True)
        with patch.object(DailyGiftClient, '_wheel_params', return_value='[]'):
            result = client.run()
        self.assertEqual(result['state'], 'done')
        self.assertIn('今日已签到', result['message'])
        self.assertFalse(any(c[1] == BASE + '/task/accumulateSign' for c in session.calls))
        self.assertFalse(any(c[1].endswith('/lottery/lottery') for c in session.calls))

    def test_har_activities_use_official_channel_and_receive_prize(self):
        client, session = self.build(counts={18007: 1, 17765: 1})
        with patch.object(DailyGiftClient, '_wheel_params', return_value='[]') as wheel:
            result = client.run()
        self.assertEqual(result['state'], 'done')
        self.assertIn('活动 18007：100MB流量日包券（剩余 0 次）', result['message'])
        self.assertIn('活动 17765：100MB流量日包券（剩余 0 次）', result['message'])
        draws = [c for c in session.calls if c[1].endswith('/lottery/lottery')]
        self.assertEqual([c[2]['json']['activityId'] for c in draws], [18007, 17765])
        for draw in draws:
            body = draw[2]['json']
            self.assertEqual(body['channelNo'], HAR_CHANNEL)
            self.assertEqual(body['wtAc'], HAR_WT_AC)
            self.assertEqual(body['wtAcId'], 'unit')
            self.assertEqual(body['referer'], LOTTERY_PAGES[body['activityId']][0])
        receives = [c for c in session.calls if c[1].endswith('/lottery/receivePrize')]
        self.assertEqual(len(receives), 2)
        self.assertEqual(receives[0][2]['json']['serialNumbers'], ['4282220487343603714'])
        self.assertEqual([c[2]['json']['referer'] for c in receives],
                         [LOTTERY_PAGES[18007][0], LOTTERY_PAGES[17765][0]])
        self.assertEqual(wheel.call_count, 2)

    def test_new_year_and_weekly_ids_present(self):
        self.assertIn(18007, LOTTERY_IDS)
        self.assertIn(17765, LOTTERY_IDS)


if __name__ == '__main__':
    unittest.main()
