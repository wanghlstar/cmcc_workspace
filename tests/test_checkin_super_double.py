from contextlib import contextmanager
import unittest
from unittest.mock import patch

from features.checkin.super_double import activate_super_double


class FakeDiy:
    remain, lottery, calls = 1, {'code': 'SUCCESS', 'data': []}, []

    def __init__(self, provider):
        self.provider = provider

    @contextmanager
    def session(self, entry):
        self.calls.append(('session', entry))
        yield object(), 'referer'

    def _call(self, session, referer, path, **kwargs):
        self.calls.append((path, kwargs.get('method', 'GET'), kwargs.get('body'), kwargs.get('writing')))
        if 'period/remain/' in path:
            return {'code': 'SUCCESS', 'data': {'remain': self.remain}}
        return self.lottery


class SuperDoubleTests(unittest.TestCase):
    def test_non_business_coupon_is_not_activated(self):
        self.assertIsNone(activate_super_double(lambda: {}, {'prizeCategory': 'FLOW'}))

    def test_forced_activation_runs_even_without_business_coupon_category(self):
        FakeDiy.calls = []
        FakeDiy.remain = 1
        FakeDiy.lottery = {'code': 'SUCCESS', 'data': [{'prizeName': '第31天5元话费兑换券'}]}
        with patch('activities.diy.client.DiyClient', FakeDiy):
            result = activate_super_double(lambda: {}, {}, force=True)
        self.assertEqual(result['state'], 'activated')
        self.assertIn('第31天5元话费兑换券', result['message'])
        self.assertIn(('/qwhdhub/diyLottery/lotterySafely/YhBAT90-0CdD6RFzzk5E', 'GET', None, True), FakeDiy.calls)

    def test_business_coupon_claims_auto_lottery_and_returns_prize_name(self):
        FakeDiy.calls = []
        FakeDiy.remain = 1
        FakeDiy.lottery = {'code': 'SUCCESS', 'data': [{'prizeName': '第22天200MB日包流量券'}]}
        with patch('activities.diy.client.DiyClient', FakeDiy):
            result = activate_super_double(lambda: {}, {'prizeCategory': 'BUSINESS_COUPON',
                'useUrl': 'https://wx.10086.cn/qwhdhub/diy-client/1126121356?A_C_CODE=x'})
        self.assertEqual(result['state'], 'activated')
        self.assertIn('第22天200MB日包流量券', result['message'])
        self.assertIn(('/qwhdhub/diyLottery/lotterySafely/YhBAT90-0CdD6RFzzk5E', 'GET', None, True), FakeDiy.calls)

    def test_zero_remaining_skips_lottery(self):
        FakeDiy.calls = []
        FakeDiy.remain = 0
        with patch('activities.diy.client.DiyClient', FakeDiy):
            result = activate_super_double(lambda: {}, {'prizeCategory': 'BUSINESS_COUPON'})
        self.assertEqual(result['state'], 'skipped')
        self.assertFalse(any('lotterySafely' in call[0] for call in FakeDiy.calls))

    def test_not_won_response_is_reported(self):
        FakeDiy.calls = []
        FakeDiy.remain = 1
        FakeDiy.lottery = {'code': 'NOT_WON', 'msg': 'no chance'}
        with patch('activities.diy.client.DiyClient', FakeDiy):
            result = activate_super_double(lambda: {}, {'prizeCategory': 'BUSINESS_COUPON'})
        self.assertEqual(result['state'], 'not_won')


if __name__ == '__main__':
    unittest.main()
