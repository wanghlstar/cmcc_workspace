import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from activities.bill26.client import Bill26Client, Bill26Error
from activities.bill26.scheduler import Bill26Scheduler, DEFAULT_SETTINGS, SCOPE
from recharge.cmcc import SHANGHAI


class Storage:
    def __init__(self):
        self.data = {}

    def load_activity_data(self, scope):
        return self.data.get(scope)

    def save_activity_data(self, scope, value):
        self.data[scope] = value


class Client:
    def __init__(self, observation, submit_result=None, draw_result=None):
        self.observation = observation
        self.submit_result = submit_result if submit_result is not None else {'ticketCount': 1, 'correct': True}
        self.draw_result = draw_result if draw_result is not None else {'resultStatus': 'MISS', 'ticketCount': 0}
        self.calls = []
        self.answered = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def connect(self):
        return self

    def entry(self):
        self.calls.append('entry')
        return {'ticketCount': self.observation['entry']['tickets'], 'canDraw': True}

    def prepare(self):
        self.calls.append('prepare')
        return {'ticketCount': 0, 'quiz': {'answeredCount': self.answered, 'questions': [
            {'qid': 'q1', 'sort': 1, 'title': 'Q', 'options': [{'key': 'A', 'text': 'A'}]}]}}

    def reward_list(self):
        self.calls.append('reward_list')
        return []

    def match_list(self):
        self.calls.append('match_list')
        return {}

    def user_info(self):
        self.calls.append('user_info')
        return {'authorized': True}

    def prizes(self):
        self.calls.append('prizes')
        return []

    def submit(self, qid, answer, *, const_id=None):
        self.calls.append(('submit', qid, answer))
        self.answered = 1
        return self.submit_result

    def draw(self):
        self.calls.append('draw')
        return self.draw_result


class Bill26AutoTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 28, 9, 30, tzinfo=SHANGHAI)
        self.storage = Storage()
        self.accounts = lambda: [{'id': 'a1', 'name': 'A', 'phone_masked': '138****0001', 'status': 'active'}]
        self.client = Client({'entry': {'tickets': 1, 'can_draw': True}})
        self.scheduler = Bill26Scheduler(self.accounts, None, self.storage, now=lambda: self.now,
                                         client_factory=lambda login_id: self.client,
                                         risk_factory=lambda login_id, state: Mock(ensure=lambda: ''))

    def test_default_settings_enabled_and_validated(self):
        self.assertEqual(self.scheduler.settings(), DEFAULT_SETTINGS)
        self.assertTrue(self.scheduler.settings()['enabled'])
        with self.assertRaises(Bill26Error):
            self.scheduler.update_settings({'time': '99:99'})

    def test_auto_tick_answers_and_draws_once_per_day(self):
        self.scheduler._auto_tick()
        self.assertIn(('submit', 'q1', 'A'), self.client.calls)
        self.assertIn('draw', self.client.calls)
        self.assertEqual(self.scheduler.data['accounts']['a1']['auto']['day'], '2026-12-28')
        before = len(self.client.calls)
        self.scheduler._auto_tick()
        self.assertEqual(len(self.client.calls), before)

    def test_auto_tick_skips_when_disabled_or_before_start_time(self):
        self.scheduler.update_settings({'enabled': False})
        self.scheduler._auto_tick()
        self.assertEqual(self.client.calls, [])
        self.scheduler.update_settings({'enabled': True, 'time': '10:00'})
        self.scheduler._auto_tick()
        self.assertEqual(self.client.calls, [])
        self.now = self.now.replace(hour=10, minute=0)
        self.scheduler.update_settings({'enabled': True, 'time': '10:00'})
        self.scheduler._auto_tick()
        self.assertIn('draw', self.client.calls)
        self.assertIn(('submit', 'q1', 'A'), self.client.calls)

    def test_auto_tick_skips_unauthorized_and_pending(self):
        self.client.user_info = lambda: {'authorized': False}
        self.scheduler._auto_tick()
        self.assertNotIn('draw', self.client.calls)
        self.assertNotIn(('submit', 'q1', 'A'), self.client.calls)
        self.scheduler._change(lambda data: self.scheduler._record(data, 'a1').__setitem__(
            'pending', {'operation': 'submit', 'target': 'q1'}))
        self.client.calls.clear()
        self.scheduler._auto_tick()
        self.assertEqual(self.client.calls, [])

    def test_auto_draw_can_be_turned_off(self):
        self.scheduler.update_settings({'auto_draw': False})
        self.scheduler._auto_tick()
        self.assertIn(('submit', 'q1', 'A'), self.client.calls)
        self.assertNotIn('draw', self.client.calls)

    def test_login_restored_allows_retry_same_day(self):
        self.scheduler._auto_tick()
        self.scheduler.data['accounts']['a1']['auto'] = {'day': '2026-12-28'}
        before = len(self.client.calls)
        self.scheduler._auto_tick()
        self.assertEqual(len(self.client.calls), before)
        self.scheduler.login_restored('a1')
        self.scheduler._auto_tick()
        self.assertGreater(len(self.client.calls), before)

    def test_settings_persisted_across_restart(self):
        self.scheduler.update_settings({'enabled': False, 'time': '08:15', 'auto_draw': False})
        fresh = Bill26Scheduler(self.accounts, None, self.storage, now=lambda: self.now)
        self.assertEqual(fresh.settings(), {'enabled': False, 'time': '08:15', 'auto_draw': False})

    def test_draw_exhausted_response_is_idle_not_failure(self):
        self.assertTrue(Bill26Client._draw_exhausted({'code': '41601', 'msg': '抽奖券不足'}))
        self.assertTrue(Bill26Client._draw_exhausted({'code': '0', 'reason': 'NO_TICKET'}))
        self.assertFalse(Bill26Client._draw_exhausted({'code': '0', 'reason': 'OK'}))
        self.client.draw = Mock(side_effect=Bill26Error('今日抽奖机会已用完。', 'NO_TICKETS', 409))
        result = self.scheduler.draw('a1', confirmed=True)
        self.assertEqual(result['status'], 'no_tickets')
        self.assertIsNone(self.scheduler.data['accounts']['a1']['pending'])


if __name__ == '__main__':
    unittest.main()
