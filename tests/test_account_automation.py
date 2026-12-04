import unittest
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

from activities.daily_gold.scheduler import DailyGoldScheduler
from features.net_age.surprise_scheduler import SurpriseScheduler
from features.star_day.scheduler import StarDayScheduler
from workspace.account_automation import AccountAutomation, FEATURES

NOW = datetime(2026, 12, 3, 10, 30, tzinfo=timezone(timedelta(hours=8)))
ID = 'a' * 32
ACCOUNT = {'id': ID, 'name': '主号', 'phone_masked': '138****0000', 'status': 'active'}
CAMPAIGN = {'start_at': '2026-12-01T00:00:00+08:00', 'end_at': '2027-03-31T23:59:59+08:00'}


class MemoryStorage:
    def __init__(self):
        self.saved = {}

    def load_activity_data(self, key):
        return deepcopy(self.saved.get(key))

    def save_activity_data(self, key, data):
        self.saved[key] = deepcopy(data)


class AccountAutomationStoreTests(unittest.TestCase):
    def test_switch_is_per_feature_per_account_and_survives_a_reload(self):
        storage = MemoryStorage()
        automation = AccountAutomation(storage)
        self.assertTrue(automation.enabled('star-day', ID))
        automation.switch('star-day', ID, False)
        self.assertFalse(automation.enabled('star-day', ID))
        self.assertTrue(automation.enabled('daily-gold', ID))
        self.assertFalse(AccountAutomation(storage).enabled('star-day', ID))

    def test_public_reports_one_switch_per_feature(self):
        automation = AccountAutomation()
        automation.switch('net-age', ID, False)
        row = automation.public([ACCOUNT])[0]
        self.assertEqual(set(row['switches']), set(FEATURES))
        self.assertIn('seed', row['switches'])
        self.assertFalse(row['switches']['net-age'])
        self.assertTrue(row['switches']['star-day'])
        self.assertEqual((row['name'], row['phone_masked']), ('主号', '138****0000'))


class AutomationGateTests(unittest.TestCase):
    def test_daily_gold_leaves_a_disabled_account_without_a_next_automatic_run(self):
        automation = AccountAutomation()
        automation.switch('daily-gold', ID, False)
        scheduler = DailyGoldScheduler(lambda _id: {}, lambda: [dict(ACCOUNT)],
                                       config_loader=lambda: deepcopy(CAMPAIGN), now=lambda: NOW,
                                       automation=automation)
        self.addCleanup(scheduler.shutdown)
        self.assertIsNone(scheduler._next(dict(ACCOUNT), NOW))
        automation.switch('daily-gold', ID, True)
        self.assertIsNotNone(scheduler._next(dict(ACCOUNT), NOW))

    def test_net_age_surprise_does_not_queue_a_disabled_account(self):
        automation = AccountAutomation()
        automation.switch('net-age', ID, False)
        service = Mock()
        service.busy_login.return_value = False
        scheduler = SurpriseScheduler(service, lambda: [dict(ACCOUNT)], now=lambda: NOW, automation=automation)
        self.addCleanup(scheduler.shutdown)
        self.assertEqual(scheduler.tick(), 0)
        self.assertFalse(scheduler.status()['accounts'][0]['auto_enabled'])

    def test_star_day_skips_signin_for_a_disabled_account(self):
        automation = AccountAutomation()
        automation.switch('star-day', ID, False)
        scheduler = StarDayScheduler(lambda _id: {}, lambda: [dict(ACCOUNT)], now=lambda: NOW,
                                     automation=automation)
        self.addCleanup(lambda: scheduler.executor.shutdown(wait=False))
        scheduler._queue = Mock()
        scheduler.tick()
        scheduler._queue.assert_not_called()
        automation.switch('star-day', ID, True)
        scheduler.tick()
        self.assertEqual(scheduler._queue.call_args.args[:2], (ID, 'signin'))


class AutomationRouteTests(unittest.TestCase):
    def setUp(self):
        from workspace_test_support import create_app
        self.app = create_app()
        self.app.testing = True
        self.http = self.app.test_client()
        self.http.get('/')

    def test_switching_off_is_reflected_by_the_switch_list(self):
        saved = self.app.extensions['unified_logins'].remember(
            '13800000000', 'JSESSIONID=unit', {}, '', '主号')
        listing = self.http.get('/api/automation').json
        self.assertEqual([item['id'] for item in listing['features']], list(FEATURES))
        self.assertTrue(listing['accounts'][0]['switches']['star-day'])

        response = self.http.post('/api/automation/switch',
                                  json={'id': saved.id, 'feature': 'star-day', 'enabled': False})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertFalse(response.json['account']['switches']['star-day'])
        self.assertIn('已关闭', response.json['message'])
        self.assertFalse(self.http.get('/api/automation').json['accounts'][0]['switches']['star-day'])

    def test_unknown_feature_or_missing_account_is_rejected(self):
        saved = self.app.extensions['unified_logins'].remember(
            '13800000000', 'JSESSIONID=unit', {}, '', '主号')
        self.assertEqual(self.http.post('/api/automation/switch',
                                        json={'id': saved.id, 'feature': 'checkin', 'enabled': False}).status_code, 400)
        self.assertEqual(self.http.post('/api/automation/switch',
                                        json={'id': 'f' * 32, 'feature': 'star-day', 'enabled': False}).status_code, 404)


if __name__ == '__main__':
    unittest.main()
