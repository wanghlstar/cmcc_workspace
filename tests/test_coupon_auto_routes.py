import json
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from features.coupons._common import CouponUseError
from features.coupons.auto import DEFAULT_SETTINGS
from features.coupons.auto_scheduler import STATE_DEFAULTS, CouponAutoError, CouponAutoScheduler
from recharge.cmcc import SHANGHAI
from tests.test_coupon_auto_scheduler import FakeUses, FakeNotifier
from tests.test_coupon_reminders import Storage
from workspace.lifecycle import SHUTDOWN_COMPONENTS, START_COMPONENT_KEYS

VALID_URL = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=1234567890abcdef'
MASKED = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=****cdef'


class RecordingNotifier:
    def __init__(self):
        self.sent = []

    def send(self, url, text):
        self.sent.append((url, text))
        return {'ok': True, 'error': ''}

    def success_text(self, **_kwargs):
        return ''


class RaisingNotifier:
    def send(self, url, _text):
        raise RuntimeError(f'failed {url} key=1234567890abcdef')


class CouponAutoRouteTests(unittest.TestCase):
    def setUp(self):
        from workspace_test_support import create_app
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_app(database_path=Path(self.temp.name) / 'accounts.sqlite3')
        self.scheduler = self.app.extensions['coupon_auto_scheduler']
        self.addCleanup(self.scheduler.shutdown)
        self.addCleanup(self.app.extensions['platform_manager'].shutdown)
        self.client = self.app.test_client()
        self.unified = self.app.extensions['unified_logins']
        self.record = self.unified.remember(
            '13800000099', 'JSESSIONID=fixture', {}, '', name='工作台备注',
        )
        self.login_id = self.record.id

    def test_snapshot_returns_defaults_without_creating_account_or_starting_thread(self):
        response = self.client.get('/api/coupons/auto')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        self.assertEqual(data['accounts'][self.login_id]['settings'], DEFAULT_SETTINGS)
        state = data['accounts'][self.login_id]['state']
        for key, value in STATE_DEFAULTS.items():
            self.assertEqual(state[key], value)
        self.assertEqual(data['wecom'], {'configured': False, 'masked': ''})
        self.assertNotIn(self.login_id, self.scheduler.data['accounts'])
        self.assertIsNone(self.scheduler.thread)

    def test_lifecycle_registers_scheduler_and_app_creation_does_not_start_it(self):
        self.assertIn('coupon_auto_scheduler', START_COMPONENT_KEYS)
        self.assertIn(('coupon_auto_scheduler', 'shutdown'), SHUTDOWN_COMPONENTS)
        self.assertIsNone(self.scheduler.thread)

    def test_save_settings_echoes_and_persists(self):
        response = self.client.post('/api/coupons/auto/settings', json={
            'login_id': self.login_id,
            'enabled': True,
            'clock': '07:30',
            'flow_enabled': True,
            'fee_enabled': False,
            'low_flow_enabled': True,
            'low_flow_threshold_mb': 200,
            'low_flow_clock_1': '07:10',
            'low_flow_clock_2': '12:10',
            'low_flow_max_coupons': 2,
            'flow_cap_mb': 512,
            'small_max_mb': 100,
            'small_limit': 3,
            'large_limit': 2,
            'fee_amount': '2.50',
            'sms_timeout_seconds': 120,
        })
        self.assertEqual(response.status_code, 200)
        settings = response.get_json()['accounts'][self.login_id]['settings']
        self.assertEqual(settings['clock'], '07:30')
        self.assertTrue(settings['enabled'])
        self.assertTrue(settings['flow_enabled'])
        self.assertFalse(settings['fee_enabled'])
        self.assertTrue(settings['low_flow_enabled'])
        self.assertEqual(settings['low_flow_threshold_mb'], 200)
        self.assertEqual(settings['low_flow_clock_1'], '07:10')
        self.assertEqual(settings['low_flow_clock_2'], '12:10')
        self.assertEqual(settings['low_flow_max_coupons'], 2)
        self.assertEqual(settings['flow_cap_mb'], 512)
        self.assertEqual(settings['small_limit'], 3)
        self.assertEqual(settings['large_limit'], 2)
        self.assertEqual(settings['fee_amount'], '2.50')
        self.assertEqual(settings['sms_timeout_seconds'], 120)
        snapshot = self.client.get('/api/coupons/auto').get_json()
        self.assertEqual(snapshot['accounts'][self.login_id]['settings'], settings)
        reloaded = CouponAutoScheduler(None, storage=self.app.extensions['database'])
        self.assertEqual(reloaded.settings(self.login_id), settings)

    def test_unknown_login_returns_404_for_settings_and_run(self):
        for path in ('/api/coupons/auto/settings', '/api/coupons/auto/run'):
            with self.subTest(path=path):
                response = self.client.post(path, json={'login_id': 'missing'})
                self.assertEqual(response.status_code, 404)
                self.assertEqual(response.get_json()['code'], 'ACCOUNT_NOT_FOUND')
        self.assertEqual(self.scheduler.queue, [])

    def test_run_only_enqueues_without_executing_inline(self):
        with mock.patch.object(
                self.scheduler, 'run_account', side_effect=AssertionError('must not run inline')):
            response = self.client.post('/api/coupons/auto/run', json={'login_id': self.login_id})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json(), {'state': 'queued'})
            repeated = self.client.post('/api/coupons/auto/run', json={'login_id': self.login_id})
            self.assertEqual(repeated.status_code, 200)
        self.assertEqual(self.scheduler.queue, [self.login_id])
        snapshot = self.client.get('/api/coupons/auto').get_json()
        state = snapshot['accounts'][self.login_id]['state']
        self.assertEqual((state['status'], state['message']), ('queued', '等待执行'))

    def test_coupon_use_error_keeps_existing_account_error_contract(self):
        with mock.patch.object(
                self.app.extensions['coupon_uses'], 'prepare',
                side_effect=CouponUseError('禁止', 'APP_LOGIN_REQUIRED', 401)):
            response = self.client.post('/api/coupons/use/prepare', json={
                'login_id': self.login_id, 'coupon_id': 'coupon-1',
            })
        self.assertEqual(response.status_code, 401)
        data = response.get_json()
        self.assertEqual(data['error'], '禁止')
        self.assertEqual(data['code'], 'APP_LOGIN_REQUIRED')
        self.assertIn('account', data)
        self.assertEqual(data['account']['id'], self.login_id)

    def test_wecom_url_is_saved_masked_and_never_echoed_in_full(self):
        response = self.client.post('/api/coupons/auto/wecom', json={'url': VALID_URL})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'configured': True, 'masked': MASKED})
        self.assertNotIn('1234567890abcdef', response.get_data(as_text=True))
        snapshot = self.client.get('/api/coupons/auto')
        self.assertEqual(snapshot.get_json()['wecom'], {'configured': True, 'masked': MASKED})
        self.assertNotIn('1234567890abcdef', snapshot.get_data(as_text=True))
        self.assertNotIn('1234567890abcdef', json.dumps(self.scheduler.wecom_config()))

    def test_invalid_wecom_url_is_rejected_without_saving_or_leaking(self):
        bad_url = 'https://evil.example/hook?key=secret123456'
        response = self.client.post('/api/coupons/auto/wecom', json={'url': bad_url})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('secret123456', response.get_data(as_text=True))
        self.assertNotIn('evil.example', response.get_data(as_text=True))
        self.assertEqual(
            self.client.get('/api/coupons/auto').get_json()['wecom'],
            {'configured': False, 'masked': ''},
        )
        self.assertEqual(self.scheduler.wecom_config(), {'configured': False, 'masked': ''})

    def test_wecom_test_route_uses_notifier_and_hides_failures(self):
        self.client.post('/api/coupons/auto/wecom', json={'url': VALID_URL})
        notifier = RecordingNotifier()
        self.scheduler.notifier = notifier
        response = self.client.post('/api/coupons/auto/wecom', json={'test': True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {'ok': True, 'error': ''})
        self.assertEqual(notifier.sent[0][0], VALID_URL)
        self.assertNotIn('1234567890abcdef', notifier.sent[0][1])
        self.assertNotIn(VALID_URL, notifier.sent[0][1])

        self.scheduler.notifier = RaisingNotifier()
        failed = self.client.post('/api/coupons/auto/wecom', json={'test': True})
        self.assertEqual(failed.status_code, 200)
        self.assertEqual(failed.get_json(), {'ok': False, 'error': '企业微信推送请求失败'})
        self.assertNotIn('1234567890abcdef', failed.get_data(as_text=True))
        self.assertNotIn(VALID_URL, failed.get_data(as_text=True))


class CouponAutoSchedulerExtendedTests(unittest.TestCase):
    def test_snapshot_is_read_only_and_returns_full_shape(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        snapshot = scheduler.snapshot(['acc-1'])
        self.assertEqual(snapshot, {
            'accounts': {
                'acc-1': {
                    'settings': DEFAULT_SETTINGS,
                    'state': STATE_DEFAULTS,
                },
            },
            'wecom': {'configured': False, 'masked': ''},
        })
        self.assertEqual(scheduler.data['accounts'], {})
        scheduler.save_settings('acc-1', {'enabled': True})
        snapshot = scheduler.snapshot(['acc-1', 'acc-2'])
        self.assertTrue(snapshot['accounts']['acc-1']['settings']['enabled'])
        self.assertNotIn('acc-2', scheduler.data['accounts'])

    def test_wecom_config_masks_keys_and_save_is_copy_on_write(self):
        storage = Storage()
        scheduler = CouponAutoScheduler(None, storage=storage)
        self.assertEqual(scheduler.wecom_config(), {'configured': False, 'masked': ''})
        self.assertEqual(scheduler.save_wecom_url(VALID_URL),
                         {'configured': True, 'masked': MASKED})
        self.assertNotIn('1234567890abcdef', json.dumps(scheduler.wecom_config()))
        short_url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abcd'
        self.assertEqual(scheduler.save_wecom_url(short_url),
                         {'configured': True, 'masked': '****'})
        with self.assertRaises(CouponAutoError) as error:
            scheduler.save_wecom_url('https://evil.example/hook?key=secret123')
        self.assertNotIn('secret123', str(error.exception))
        self.assertNotIn('evil.example', str(error.exception))
        self.assertEqual(scheduler.wecom_config()['masked'], '****')

        class Failing(Storage):
            def save_activity_data(self, scope, data):
                raise OSError('write failed')

        failing = CouponAutoScheduler(None, storage=Failing())
        with self.assertRaises(OSError):
            failing.save_wecom_url(VALID_URL)
        self.assertEqual(failing.wecom_config(), {'configured': False, 'masked': ''})
        self.assertEqual(failing.data['wecom_url'], '')

    def test_run_now_validates_and_deduplicates_without_executing(self):
        uses = FakeUses()
        scheduler = CouponAutoScheduler(uses, storage=Storage())
        self.assertEqual(scheduler.run_now('acc-1'), {'state': 'queued'})
        self.assertEqual(scheduler.run_now('acc-1'), {'state': 'queued'})
        scheduler.run_now('acc-2')
        self.assertEqual(scheduler.queue, ['acc-1', 'acc-2'])
        self.assertEqual(uses.calls, [])
        with self.assertRaises(CouponAutoError):
            scheduler.run_now('   ')

    def test_test_wecom_requires_valid_url_and_notifier(self):
        scheduler = CouponAutoScheduler(None, storage=Storage(), notifier=RecordingNotifier())
        self.assertEqual(scheduler.test_wecom(),
                         {'ok': False, 'error': '企业微信机器人地址未配置或格式无效'})
        scheduler.save_wecom_url(VALID_URL)
        scheduler.notifier = None
        self.assertEqual(scheduler.test_wecom(),
                         {'ok': False, 'error': '企业微信机器人地址未配置或格式无效'})
        scheduler.notifier = RecordingNotifier()
        self.assertEqual(scheduler.test_wecom(), {'ok': True, 'error': ''})

    def test_tick_runs_one_queued_manual_account_before_scheduled(self):
        scheduler = CouponAutoScheduler(None, storage=Storage(), now=lambda: datetime(
            2026, 12, 14, 8, 5, tzinfo=SHANGHAI))
        scheduler.save_settings('scheduled-1', {'enabled': True, 'clock': '07:00'})
        scheduler.save_settings('scheduled-2', {'enabled': True, 'clock': '08:00'})
        calls = []

        def run_account(login_id, source='manual'):
            calls.append((login_id, source))
            return {'state': 'idle'}

        scheduler.run_account = run_account
        scheduler.run_now('manual-1')
        scheduler.tick()
        self.assertEqual(calls, [('manual-1', 'manual')])
        self.assertEqual(scheduler.queue, [])
        scheduler.tick()
        self.assertEqual(calls, [('manual-1', 'manual'), ('scheduled-1', 'schedule')])

    def test_tick_only_runs_due_scheduled_accounts_when_clock_passed(self):
        scheduler = CouponAutoScheduler(None, storage=Storage(), now=lambda: datetime(
            2026, 12, 14, 8, 5, tzinfo=SHANGHAI))
        scheduler.save_settings('disabled', {'enabled': False, 'clock': '07:00'})
        scheduler.save_settings('future', {'enabled': True, 'clock': '09:00'})
        scheduler.save_settings('due', {'enabled': True, 'clock': '08:05'})
        calls = []
        scheduler.run_account = lambda login_id, source='manual': (
            calls.append((login_id, source)) or {'state': 'idle'})
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        self.assertEqual(calls, [('due', 'schedule')])

    def test_schedule_date_prevents_repeated_scheduled_runs_and_manual_does_not_consume_it(self):
        now = [datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI)]
        uses = FakeUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), notifier=FakeNotifier(),
            now=lambda: now[0], sleep=lambda _seconds: None,
        )
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '09:00'})
        self.assertEqual(scheduler.run_account('acc-1', source='manual'), {'state': 'idle'})
        self.assertEqual(scheduler._state('acc-1')['schedule_date'], '')
        now[0] = datetime(2026, 12, 14, 9, 0, tzinfo=SHANGHAI)
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        self.assertEqual(scheduler._state('acc-1')['schedule_date'], '2026-12-14')
        self.assertIsNone(scheduler.tick())
        self.assertIsNone(scheduler.tick())

    def test_busy_scheduled_attempt_sets_retry_without_marking_schedule_date(self):
        now = [datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI)]
        uses = FakeUses()
        uses.busy_login = mock.Mock(return_value=True)
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: now[0])
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '08:00'})
        self.assertEqual(scheduler.tick()['state'], 'busy')
        state = scheduler._state('acc-1')
        self.assertEqual(state['schedule_date'], '')
        self.assertTrue(state['schedule_retry_at'])
        uses.busy_login.reset_mock()
        self.assertIsNone(scheduler.tick())
        uses.busy_login.assert_not_called()

    def test_start_runs_daemon_thread_and_shutdown_stops_it(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        scheduler.shutdown()
        scheduler.start()
        thread = scheduler.thread
        self.assertIsNotNone(thread)
        self.assertEqual(thread.name, 'coupon-auto')
        self.assertTrue(thread.daemon)
        deadline = time.monotonic() + 2
        while not thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(thread.is_alive())
        scheduler.shutdown()
        self.assertFalse(thread.is_alive())
        self.assertIsNone(scheduler.tick())


if __name__ == '__main__':
    unittest.main()
