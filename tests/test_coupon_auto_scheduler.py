from datetime import datetime
from threading import Barrier, Thread
import unittest

from features.coupons.auto import DEFAULT_SETTINGS
from features.coupons.auto_scheduler import (
    STATE_DEFAULTS, CouponAutoError, CouponAutoScheduler,
)
from recharge.cmcc import SHANGHAI
from tests.test_coupon_reminders import Storage


class CouponAutoSchedulerStoreTests(unittest.TestCase):
    def test_unconfigured_account_returns_defaults(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        self.assertEqual(scheduler.settings('acc-1'), DEFAULT_SETTINGS)
        self.assertNotIn('acc-1', scheduler.data['accounts'])

    def test_defaults_save_reload_and_daily_reset(self):
        storage = Storage()
        now = [datetime(2026, 12, 14, 8, 0, tzinfo=SHANGHAI)]
        scheduler = CouponAutoScheduler(None, storage=storage, now=lambda: now[0])
        self.assertEqual(scheduler.settings('acc-1'), DEFAULT_SETTINGS)
        scheduler.save_settings('acc-1', {'enabled': True, 'flow_cap_mb': 512})
        reloaded = CouponAutoScheduler(None, storage=storage, now=lambda: now[0])
        self.assertEqual(reloaded.settings('acc-1')['flow_cap_mb'], 512)
        reloaded._state('acc-1').update(flow_used_mb=300, small_count=1, date='2026-12-14')
        reloaded._save()
        now[0] = datetime(2026, 12, 15, 8, 0, tzinfo=SHANGHAI)
        self.assertEqual(reloaded._state('acc-1')['flow_used_mb'], 0)
        self.assertEqual(reloaded._state('acc-1')['small_count'], 0)

    def test_partial_state_is_normalized(self):
        storage = Storage()
        storage.activities['coupon-auto'] = {'accounts': {'a': {'state': {}}}}
        scheduler = CouponAutoScheduler(None, storage=storage)
        state = scheduler._state('a')
        for key in STATE_DEFAULTS:
            self.assertIn(key, state)
        for key in ('history', 'unknown', 'in_flight', 'status', 'message',
                    'last_run_at', 'last_source'):
            self.assertEqual(state[key], STATE_DEFAULTS[key])

    def test_state_handle_survives_settings_save(self):
        storage = Storage()
        scheduler = CouponAutoScheduler(None, storage=storage)
        state = scheduler._state('a')
        scheduler.save_settings('b', {'enabled': True})
        state['flow_used_mb'] = 500
        scheduler._save()
        reloaded = CouponAutoScheduler(None, storage=storage)
        self.assertEqual(reloaded._state('a')['flow_used_mb'], 500)

    def test_daily_reset_preserves_history_and_unknown(self):
        storage = Storage()
        now = [datetime(2026, 12, 14, 23, 59, tzinfo=SHANGHAI)]
        scheduler = CouponAutoScheduler(None, storage=storage, now=lambda: now[0])
        state = scheduler._state('acc-1')
        state.update(flow_used_mb=600, small_count=2, large_count=1,
                     history=[{'coupon': 'old'}], unknown=[{'coupon': 'lost'}])
        scheduler._save()
        now[0] = datetime(2026, 12, 15, 0, 1, tzinfo=SHANGHAI)
        reset = scheduler._state('acc-1')
        self.assertEqual(reset['flow_used_mb'], 0)
        self.assertEqual(reset['small_count'], 0)
        self.assertEqual(reset['large_count'], 0)
        self.assertEqual(reset['history'], [{'coupon': 'old'}])
        self.assertEqual(reset['unknown'], [{'coupon': 'lost'}])

    def test_load_error_is_retained_and_does_not_overwrite(self):
        class Broken(Storage):
            def load_activity_data(self, scope):
                raise RuntimeError('db locked')
        storage = Broken()
        scheduler = CouponAutoScheduler(None, storage=storage)
        self.assertIn('db locked', scheduler.load_error)
        with self.assertRaises(CouponAutoError):
            scheduler.save_settings('acc-1', {'enabled': True})
        self.assertNotIn('coupon-auto', storage.activities)

    def test_load_error_keeps_original_activity_data(self):
        class Broken(Storage):
            def load_activity_data(self, scope):
                raise RuntimeError('db locked')
        storage = Broken()
        original = {'accounts': {'keep': {'state': {'date': '2026-12-13'}}}}
        storage.activities['coupon-auto'] = original
        scheduler = CouponAutoScheduler(None, storage=storage)
        with self.assertRaises(CouponAutoError):
            scheduler.save_settings('acc-1', {'enabled': True})
        self.assertEqual(storage.activities['coupon-auto'], original)

    def test_empty_load_error_still_blocks_overwrite(self):
        class Broken(Storage):
            def load_activity_data(self, scope):
                raise RuntimeError()
        storage = Broken()
        original = {'accounts': {'keep': {'state': {'date': '2026-12-13'}}}}
        storage.activities['coupon-auto'] = original
        scheduler = CouponAutoScheduler(None, storage=storage)
        self.assertEqual(scheduler.load_error, '自动兑换数据读取失败')
        with self.assertRaises(CouponAutoError):
            scheduler.save_settings('acc-1', {'enabled': True})
        self.assertEqual(storage.activities['coupon-auto'], original)

    def test_malformed_loaded_data_blocks_writes(self):
        malformed = (
            {'accounts': []},
            {'accounts': {'a': []}},
            {'accounts': {'a': {'settings': []}}},
            {'accounts': {'a': {'state': []}}},
            {'accounts': {}, 'wecom_url': 1},
        )
        for data in malformed:
            with self.subTest(data=data):
                storage = Storage()
                storage.activities['coupon-auto'] = data
                scheduler = CouponAutoScheduler(None, storage=storage)
                self.assertTrue(scheduler.load_error)
                with self.assertRaises(CouponAutoError):
                    scheduler.save_settings('acc-1', {'enabled': True})
                self.assertEqual(storage.activities['coupon-auto'], data)

    def test_interrupted_run_is_moved_to_unknown(self):
        storage = Storage()
        storage.activities['coupon-auto'] = {'accounts': {'acc-1': {'state': {
            'in_flight': 'c1', 'unknown': ['old'], 'status': 'running'}}}}
        scheduler = CouponAutoScheduler(None, storage=storage)
        state = scheduler.data['accounts']['acc-1']['state']
        self.assertEqual(state['unknown'], ['old', 'c1'])
        self.assertEqual(state['in_flight'], '')
        self.assertEqual(state['status'], 'interrupted')
        self.assertEqual(scheduler.settings('acc-1'), DEFAULT_SETTINGS)
        scheduler.save_settings('acc-1', {'enabled': True})
        reloaded = CouponAutoScheduler(None, storage=storage)
        reloaded_state = reloaded.data['accounts']['acc-1']['state']
        self.assertEqual(reloaded_state['unknown'], ['old', 'c1'])
        self.assertEqual(reloaded_state['in_flight'], '')
        self.assertEqual(reloaded_state['status'], 'interrupted')
        self.assertTrue(reloaded.settings('acc-1')['enabled'])

    def test_saves_for_different_accounts_are_isolated(self):
        storage = Storage()
        scheduler = CouponAutoScheduler(None, storage=storage)
        scheduler.save_settings('a', {'flow_cap_mb': 512})
        scheduler.save_settings('b', {'flow_cap_mb': 1024, 'enabled': True})
        reloaded = CouponAutoScheduler(None, storage=storage)
        self.assertEqual(reloaded.settings('a')['flow_cap_mb'], 512)
        self.assertFalse(reloaded.settings('a')['enabled'])
        self.assertEqual(reloaded.settings('b')['flow_cap_mb'], 1024)
        self.assertTrue(reloaded.settings('b')['enabled'])

    def test_concurrent_saves_to_different_accounts_both_persist(self):
        storage = Storage()
        scheduler = CouponAutoScheduler(None, storage=storage)
        barrier = Barrier(2)
        errors = []

        def save(login_id, cap):
            try:
                barrier.wait(timeout=5)
                scheduler.save_settings(login_id, {'enabled': True, 'flow_cap_mb': cap})
            except BaseException as error:
                errors.append(error)

        threads = [
            Thread(target=save, args=('a', 512)),
            Thread(target=save, args=('b', 1024)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        reloaded = CouponAutoScheduler(None, storage=storage)
        self.assertTrue(reloaded.settings('a')['enabled'])
        self.assertEqual(reloaded.settings('a')['flow_cap_mb'], 512)
        self.assertTrue(reloaded.settings('b')['enabled'])
        self.assertEqual(reloaded.settings('b')['flow_cap_mb'], 1024)

    def test_fee_amount_is_normalized_and_must_be_positive(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        for amount in ('0', '0.0', '0.00'):
            with self.subTest(amount=amount):
                with self.assertRaises(CouponAutoError):
                    scheduler.save_settings('acc-1', {'fee_amount': amount})
        self.assertEqual(
            scheduler.save_settings('acc-1', {'fee_amount': '1.5'})['fee_amount'], '1.5')
        self.assertEqual(
            scheduler.save_settings('acc-1', {'fee_amount': 2})['fee_amount'], '2')
        self.assertEqual(
            scheduler.save_settings('acc-1', {'fee_amount': ' 2.00 '})['fee_amount'], '2.00')

    def test_invalid_login_id_is_rejected(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        for login_id in (None, '', '   ', 123):
            with self.subTest(login_id=login_id):
                with self.assertRaises(CouponAutoError):
                    scheduler.settings(login_id)
                with self.assertRaises(CouponAutoError):
                    scheduler.save_settings(login_id, {'enabled': True})
                with self.assertRaises(CouponAutoError):
                    scheduler._state(login_id)

    def test_numeric_boundaries_are_enforced(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        for patch in (
            {'flow_cap_mb': 0},
            {'flow_cap_mb': 10241},
            {'small_limit': 21},
            {'large_limit': 21},
            {'sms_timeout_seconds': 29},
            {'sms_timeout_seconds': 901},
        ):
            with self.subTest(patch=patch):
                with self.assertRaises(CouponAutoError):
                    scheduler.save_settings('acc-1', patch)

    def test_valid_numeric_boundaries_are_accepted(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        for patch in (
            {'flow_cap_mb': 1, 'small_max_mb': 1, 'small_limit': 0,
             'large_limit': 0, 'sms_timeout_seconds': 30},
            {'flow_cap_mb': 10240, 'small_max_mb': 10240, 'small_limit': 20,
             'large_limit': 20, 'sms_timeout_seconds': 900},
        ):
            with self.subTest(patch=patch):
                saved = scheduler.save_settings('acc-1', patch)
                for key, value in patch.items():
                    self.assertEqual(saved[key], value)

    def test_save_failure_does_not_mutate_memory(self):
        class Failing(Storage):
            def save_activity_data(self, scope, data):
                raise OSError('write failed')
        scheduler = CouponAutoScheduler(None, storage=Failing())
        with self.assertRaises(OSError):
            scheduler.save_settings('acc-1', {'enabled': True})
        self.assertNotIn('acc-1', scheduler.data['accounts'])

    def test_invalid_settings_are_rejected(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        for patch in (
            {'clock': '24:00'},
            {'clock': 805},
            {'small_max_mb': 2048},
            {'fee_amount': 'abc'},
        ):
            with self.subTest(patch=patch):
                with self.assertRaises(CouponAutoError):
                    scheduler.save_settings('acc-1', patch)

    def test_settings_patch_ignores_unknown_keys(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        saved = scheduler.save_settings('acc-1', {'enabled': True, 'hacked': 1})
        self.assertTrue(saved['enabled'])
        self.assertNotIn('hacked', saved)
        self.assertNotIn('hacked', scheduler.settings('acc-1'))
