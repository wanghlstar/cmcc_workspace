from datetime import datetime, timedelta, timezone
import unittest
from urllib.parse import urlsplit

from activities.diy.client import DiyError
from activities.welfare_officer.client import (
    ENTRY, LEVELS, WelfareOfficerClient, parse_clock_link,
)

NOW = datetime(2026, 12, 23, 10, 30, tzinfo=timezone(timedelta(hours=8)))
CREDENTIALS = {'cookie': 'JSESSIONID=unit; UID=u', 'phone': '13800000000',
               'profile': {'provinceCode': '851', 'cityCode': '0853'}}
API = '/qwhdhub/api/diyLxWelfareOfficer'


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
        value = self.routes[path]
        if callable(value):
            value = value()
        return FakeResponse(value if isinstance(value, dict) else value[0],
                            value[1] if not isinstance(value, dict) else '')

    def get(self, url, headers=None, timeout=None, allow_redirects=None):
        self.calls.append(('GET', urlsplit(url).path, None))
        return self._respond(url)

    def post(self, url, json=None, headers=None, timeout=None, allow_redirects=None):
        self.calls.append(('POST', urlsplit(url).path, json))
        return self._respond(url)

    def close(self):
        return None


class ParsingTests(unittest.TestCase):
    def test_card_link_token_is_decoded(self):
        text = ('哈喽~ <card>{"data":{"cardslots":[{"cardName":"灵犀福利官打卡入口",'
                '"topText":"签到有礼","rtnText":"https://wx.10086.cn/qwhdhub/qwhdmark/1021122301'
                '?channelId=P00000154511&lingxi_sign_token=abc%3D%3D&x=1"}]}}</card>')
        token, url = parse_clock_link(text)
        self.assertEqual(token, 'abc==')
        self.assertIn('qwhdmark', url)

    def test_missing_link_is_rejected(self):
        with self.assertRaises(DiyError):
            parse_clock_link('您已完成今日打卡')


class ClockInTests(unittest.TestCase):
    def build(self):
        clock_responses = [
            {'code': 'SUCCESS', 'data': [
                {'weekData': 'MONDAY', 'status': True},
                {'weekData': 'TUESDAY', 'status': True},
                {'weekData': 'WEDNESDAY', 'status': False},
            ]},
            {'code': 'SUCCESS', 'data': [
                {'weekData': 'MONDAY', 'status': True},
                {'weekData': 'TUESDAY', 'status': True},
                {'weekData': 'WEDNESDAY', 'status': True},
            ]},
        ]
        prizes = [
            {'code': 'SUCCESS', 'data': []},
            {'code': 'SUCCESS', 'data': [
                {'level': 1, 'couponStatus': 'UNUSED'},
            ]},
        ]
        routes = {
            urlsplit(ENTRY).path: ({}, "var loginPath = '/appTokenLogin?sid=unit';"),
            '/qwhdsso/appTokenLogin': {'code': 'SUCCESS', 'data': {'url': ENTRY}},
            API + '/diyQueryClockInRecordList': lambda: clock_responses.pop(0),
            API + '/diyQueryAllPrize': {'code': 'SUCCESS', 'data': [
                {'level': 1, 'name': '0.5元话费兑换券'}]},
            API + '/diyQueryPrizeList': lambda: prizes.pop(0),
            API + '/diyFinishClockIn': {
                'code': 'SUCCESS', 'msg': '成功', 'data': {'status': True}},
            API + '/diyLotterySafely': {
                'code': 'SUCCESS', 'data': [{'claimStatus': 'SUCCESS',
                                             'prizeName': '0.5元话费兑换券'}]},
        }
        session = FakeSession(routes)
        client = WelfareOfficerClient(lambda: dict(CREDENTIALS),
                                      lingxi_token=lambda: 'auth',
                                      now=lambda: NOW,
                                      session_factory=lambda: session)
        client._lingxi_clock_link = lambda auth: (
            'token', 'https://wx.10086.cn/qwhdhub/hlwyxhdhub/act-wedrecharge/index.html'
                     '?lingxi_sign_token=token')
        return client, session

    def test_wednesday_clocks_in_then_claims_first_tier(self):
        client, session = self.build()
        result = client.run(ENTRY)
        self.assertEqual(result['count'], 3)
        self.assertEqual(result['claimed_levels'], [1])
        self.assertIn('今日打卡成功', result['message'])
        self.assertIn('领取成功', result['message'])
        clock_calls = [call for call in session.calls if call[1].endswith('/diyFinishClockIn')]
        self.assertEqual(clock_calls[0][2], {'lxParam': 'token',
                                             'channelName': 'WEDNESDAY_ACTIVITY'})
        self.assertEqual(LEVELS, ((1, 3, '0.5元话费兑换券'), (2, 5, '2元话费兑换券'),
                                  (3, 7, '3元话费兑换券')))


if __name__ == '__main__':
    unittest.main()
