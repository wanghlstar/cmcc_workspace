from datetime import datetime
import unittest

from features.coupons.auto import DEFAULT_SETTINGS
from features.coupons.auto_scheduler import CouponAutoError, CouponAutoScheduler
from recharge.cmcc import SHANGHAI
from tests.test_coupon_reminders import Storage


class CouponAutoSchedulerStoreTests(unittest.TestCase):
    def test_unconfigured_account_returns_defaults(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        self.assertEqual(scheduler.settings('acc-1'), DEFAULT_SETTINGS)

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
