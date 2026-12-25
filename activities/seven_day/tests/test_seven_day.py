from datetime import datetime
import json
import unittest
from unittest.mock import Mock

from recharge.cmcc import SHANGHAI
from activities.seven_day.client import (
    CHANNEL, CLOCK_IDS, CLOCK_TOUCH_CODE, DRAW_ID, NODES, PAGE_ID, WHEEL_EN_VERSION,
    SevenDayClient, SevenDayError, campaign_config, tier_for_level, _order_groups, _order_summary,
)
from activities.seven_day.scheduler import (
    CAPABILITIES, NOT_CONNECTED_MESSAGE, SevenDayScheduler,
)

NOW = datetime(2026, 12, 25, 8, 0, tzinfo=SHANGHAI)


class FakeQueue:
    def __init__(self):
        self.jobs = []
        self.shutdowns = 0

    def submit(self, fn, *args):
        self.jobs.append((fn, args))

    def drain(self):
        while self.jobs:
            fn, args = self.jobs.pop(0)
            fn(*args)

    def shutdown(self, **kwargs):
        self.shutdowns += 1


class FakeStorage:
    def __init__(self):
        self.saved = None

    def load_seven_day_data(self):
        return self.saved

    def save_seven_day_data(self, value):
        self.saved = value


class FakeResponse:
    def __init__(self, text='', payload=None):
        self.text = text
        self._payload = payload
        self.status_code = 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


class SevenDayTests(unittest.TestCase):
    def test_campaign_config_uses_official_cdn_fields(self):
        body = ('var configData = {"configItemList":['
                '{"configContent_0":"2026/11/27 09:00:00"},'
                '{"configContent_1":"2026/12/31 23:59:59"}]}\n')
        session = Mock()
        session.get.return_value = FakeResponse(body)
        config = campaign_config(session=session)
        self.assertEqual(config['start_at'], '2026-11-27T09:00:00+08:00')
        self.assertEqual(config['end_at'], '2026-12-31T23:59:59+08:00')
        self.assertEqual(config['title'], '七日打卡分百万（含天天来夺宝）')

    def test_tier_node_and_order_helpers(self):
        self.assertEqual(tier_for_level(' v5 '), 'v4v5')
        self.assertEqual(tier_for_level('V3'), 'other')
        self.assertEqual(CHANNEL, 'P00000005743')
        self.assertEqual(PAGE_ID, '2090341662452445184')
        self.assertEqual(CLOCK_TOUCH_CODE, 'P00000001090')
        self.assertEqual(WHEEL_EN_VERSION, '1586234121417629696')
        self.assertEqual(len(NODES['v4v5']), 3)
        groups = _order_groups({'activityOrderDTO': {CLOCK_IDS['other']: [{'activityOrderId': 'o1'}]}})
        self.assertEqual(groups[CLOCK_IDS['other']][0]['activityOrderId'], 'o1')
        self.assertEqual(_order_summary({'orderId': 'o1', 'skuName': '红包'})['name'], '红包')

    def test_inspect_builds_progress_nodes_and_chances(self):
        client = object.__new__(SevenDayClient)
        client.level, client.tier = '', 'other'
        client.growth_level = lambda: setattr(client, 'level', 'V3') or 'V3'
        values = {
            'activities/prize/consecutiveClockInQuery': {'clockInDateList': ['20261224'], 'taskCompleted': 0},
            'activities/prize/drawDayNum': {'dayRemainNum': 2, 'shareTaskDone': True},
            'activities/prize/activityOrderListNew': {'activityOrderDTO': {CLOCK_IDS['other']: [{
                'activityOrderId': 'order-3', 'skuName': '红包', 'prizeIds': [NODES['other'][0]['prize_ids'][0]]}]}},
            'activities/prize/stock': {'stock': 8},
        }
        client.post = lambda path, body=None, **kw: values[path]
        result = client.inspect(NOW)
        client.stock = lambda activity_id, sku: values['activities/prize/stock']['stock']
        # stock is called through client.stock in inspect
        result = client.inspect(NOW)
        self.assertEqual(result['tier'], 'other')
        self.assertEqual(result['days'], 1)
        self.assertFalse(result['checked_today'])
        self.assertEqual(result['claimed_days'], [3])
        self.assertEqual(result['claimed_amount'], 0.5)
        self.assertEqual(result['chances'], 2)
        self.assertTrue(result['share_done'])
        self.assertFalse(result['sold_out'])
        self.assertTrue(result['eligible'])

    def test_clock_in_uses_current_tier_masked_mobile_and_wheel_headers(self):
        client = object.__new__(SevenDayClient)
        client.tier = 'v4v5'
        client.user = {'maskedMobile': '138****0000', 'mobile': '13800000000', 'provinceCode': '100'}
        client.growth_level = lambda: setattr(client, 'tier', 'v4v5') or 'V4'
        client.wheel_request = lambda payload, profile: (payload, {'coc-aurora': 'abc'})
        client.wheel_wire_body = None
        client.current = lambda: None
        response = FakeResponse(payload={'code': '0', 'data': {'ok': True}})
        client.client = Mock()
        client.client.post.return_value = response
        order = []
        result = client.clock_in(before_submit=lambda: order.append('journal'))
        body = client.client.post.call_args.kwargs['json']
        self.assertEqual(body['lotteryId'], CLOCK_IDS['v4v5'])
        self.assertEqual(body['mobile'], '138****0000')
        self.assertEqual(json.loads(body['jsonExtParam'])['touchCode'], CLOCK_TOUCH_CODE)
        self.assertEqual(client.client.post.call_args.kwargs['headers']['coc-en-version'], WHEEL_EN_VERSION)
        self.assertEqual(order, ['journal'])
        self.assertEqual(result['code'], '0')

    def test_draw_and_share_declare_not_connected(self):
        self.assertEqual(CAPABILITIES['signin'], True)
        self.assertEqual(CAPABILITIES['draw'], False)
        scheduler = self.create_scheduler()
        with self.assertRaises(SevenDayError) as caught:
            scheduler.run('a', 'draw')
        self.assertEqual(caught.exception.code, 'NOT_CONNECTED')
        self.assertIn('未接通', str(caught.exception))

    def create_scheduler(self, client=None):
        accounts = lambda: [{'id': 'a', 'status': 'active', 'name': 'A', 'phone_masked': '138****0000',
                             'credential_revision': 1}]
        credentials = lambda login_id: {'phone': '13800000000', 'cookie': 'JSESSIONID=x; UID=y'}
        factory = (lambda provider: client) if client is not None else (lambda provider: FakeClient())
        scheduler = SevenDayScheduler(credentials, accounts, storage=FakeStorage(),
                                      client_factory=factory, now=lambda: NOW,
                                      executor=FakeQueue(), config_loader=lambda: {
                                          'start_at': '2026-11-27T09:00:00+08:00',
                                          'end_at': '2026-12-31T23:59:59+08:00'})
        scheduler.config_due = 10**12
        return scheduler

    def test_successful_signin_records_confirm_and_does_not_repeat(self):
        client = FakeClient()
        scheduler = self.create_scheduler(client)
        scheduler.run('a', 'signin')
        scheduler.executor.drain()
        self.assertEqual(client.clocks, 1)
        record = scheduler.history('a')['2026-12-25']['signin']
        self.assertTrue(record['confirmed'])
        scheduler.run('a', 'signin')
        scheduler.executor.drain()
        self.assertEqual(client.clocks, 1)

    def test_uncertain_signin_is_stored_and_not_replayed(self):
        client = FakeClient(clock_error=SevenDayError('网络中断', 'UPSTREAM_NETWORK', uncertain=True))
        scheduler = self.create_scheduler(client)
        scheduler.run('a', 'signin')
        scheduler.executor.drain()
        record = scheduler.history('a')['2026-12-25']['signin']
        self.assertTrue(record['uncertain'])
        self.assertTrue(record['submitted'])
        # even if official next read is still unsigned, pending uncertain blocks replay
        client.checked = False
        client.clock_error = None
        scheduler.run('a', 'automatic', target=NOW)
        scheduler.executor.drain()
        self.assertEqual(client.clocks, 1)

    def test_already_checked_today_blocked_before_submit(self):
        client = FakeClient(checked=True)
        scheduler = self.create_scheduler(client)
        scheduler.run('a', 'signin')
        scheduler.executor.drain()
        self.assertEqual(client.clocks, 0)
        self.assertEqual(scheduler.history('a')['2026-12-25']['signin']['message'], '未提交：今日已打卡')


class FakeClient:
    def __init__(self, *, checked=False, clock_error=None):
        self.checked = checked
        self.clock_error = clock_error
        self.clocks = 0
        self.closed = 0

    def connect(self):
        return self

    def close(self):
        self.closed += 1

    def inspect(self, now):
        return {'date': now.date().isoformat(), 'days': 1 if self.checked else 0, 'dates': [],
                'checked_today': self.checked, 'completed': False, 'claimed': False,
                'chances': 2, 'share_done': False, 'sold_out': False, 'eligible': True,
                'claimed_days': [], 'claimed_amount': 0, 'nodes': [], 'orders': [], 'draw_orders': [],
                'tier': 'other', 'level': 'V3', 'message': '官方进度'}

    def clock_in(self, before_submit=None):
        self.clocks += 1
        if before_submit:
            before_submit()
        if self.clock_error:
            if self.clock_error.uncertain:
                raise self.clock_error
            raise self.clock_error
        self.checked = True
        return {'code': '0', 'data': {}}


if __name__ == '__main__':
    unittest.main()
