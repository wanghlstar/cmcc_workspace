from datetime import datetime, timedelta
from threading import Barrier, Event, Thread
from unittest import mock
import time
import unittest

from features.coupons._common import CouponError, CouponUseError
from features.coupons.auto import DEFAULT_SETTINGS
from features.coupons.auto_scheduler import (
    SCHEDULE_RETRY_SECONDS, STATE_DEFAULTS, CouponAutoError, CouponAutoScheduler,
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

    def test_run_now_marks_queued_state_without_changing_schedule_date(self):
        storage = Storage()
        scheduler = CouponAutoScheduler(FakeUses(), storage=storage)
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '07:30'})
        scheduler._state('acc-1')['schedule_date'] = '2026-12-14'
        scheduler._save()

        self.assertEqual(scheduler.run_now('acc-1'), {'state': 'queued'})
        self.assertEqual(scheduler.run_now('acc-1'), {'state': 'queued'})

        self.assertEqual(scheduler.queue, ['acc-1'])
        state = scheduler._state('acc-1')
        self.assertEqual((state['status'], state['message']), ('queued', '等待执行'))
        self.assertEqual(state['schedule_date'], '2026-12-14')
        reloaded = CouponAutoScheduler(FakeUses(), storage=storage)
        reloaded_state = reloaded._state('acc-1')
        self.assertEqual((reloaded_state['status'], reloaded_state['message']),
                         ('queued', '等待执行'))
        self.assertEqual(reloaded_state['schedule_date'], '2026-12-14')

    def test_run_now_save_failure_propagates_without_queueing(self):
        class Failing(Storage):
            def save_activity_data(self, scope, data):
                raise OSError('write failed')

        scheduler = CouponAutoScheduler(FakeUses(), storage=Failing())
        with self.assertRaises(OSError):
            scheduler.run_now('acc-1')
        self.assertEqual(scheduler.queue, [])
        self.assertNotIn('acc-1', scheduler.data['accounts'])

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
            {'low_flow_threshold_mb': 0},
            {'low_flow_threshold_mb': 10241},
            {'low_flow_max_coupons': 0},
            {'low_flow_max_coupons': 3},
            {'low_flow_max_coupons': 21},
        ):
            with self.subTest(patch=patch):
                with self.assertRaises(CouponAutoError):
                    scheduler.save_settings('acc-1', patch)

    def test_valid_numeric_boundaries_are_accepted(self):
        scheduler = CouponAutoScheduler(None, storage=Storage())
        for patch in (
            {'flow_cap_mb': 1, 'small_max_mb': 1, 'small_limit': 0,
             'large_limit': 0, 'sms_timeout_seconds': 30,
             'low_flow_threshold_mb': 1, 'low_flow_max_coupons': 1},
            {'flow_cap_mb': 10240, 'small_max_mb': 10240, 'small_limit': 20,
             'large_limit': 20, 'sms_timeout_seconds': 900,
             'low_flow_threshold_mb': 10240, 'low_flow_max_coupons': 2},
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
            {'low_flow_clock_1': '7:10'},
            {'low_flow_clock_2': '24:00'},
            {'flow_enabled': 1},
            {'fee_enabled': 'yes'},
            {'low_flow_enabled': None},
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


class FakeUses:
    def __init__(self):
        self.calls = []
        self.sms_polls = []
        self.sms_requests = []
        self.sms_error = None
        self.abandoned = []

    def busy_login(self, login_id):
        return False

    def masked_phone(self, login_id):
        return '138****0001'

    def query(self, login_id, *, state='available', page=1, sort='default'):
        return {'items': [
            {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
             'use_kind': 'flow', 'status': 'available', 'amount': '100', 'unit': 'MB',
             'expires_at': '2026-12-20T10:00:00+08:00'},
        ], 'has_more': False}

    def prepare(self, login_id, coupon_id):
        self.calls.append(('prepare', coupon_id))
        return {'operation_id': 'op-1', 'requires_sms': True,
                'coupon_name': '100MB流量日包券'}

    def sms(self, operation_id):
        self.sms_requests.append(operation_id)
        if self.sms_error is not None:
            raise self.sms_error
        return {'message': '验证码已发送'}

    def sms_status(self, operation_id):
        self.sms_polls.append(operation_id)
        return {'received': len(self.sms_polls) >= 2,
                'sms_code': '123456' if len(self.sms_polls) >= 2 else ''}

    def abandon(self, operation_id):
        self.abandoned.append(operation_id)
        return True

    def confirm(self, operation_id, sms_code=''):
        self.calls.append(('confirm', operation_id, sms_code))
        return {'state': 'accepted', 'message': '兑换成功'}


class FakeNotifier:
    def __init__(self):
        self.texts = []
        self.sent = []

    def success_text(self, *, account, name, amount_text, used_mb, cap_mb, at):
        self.texts.append((account, name, amount_text, used_mb, cap_mb, at))
        return f'OK {account} {name}'

    def send(self, url, text):
        self.sent.append((url, text))
        return {'ok': True}


class CouponAutoRunTests(unittest.TestCase):
    def test_runs_one_coupon_waits_for_sms_and_notifies(self):
        uses, notifier = FakeUses(), FakeNotifier()
        now = datetime(2026, 12, 14, 8, 5, 0, tzinfo=SHANGHAI)
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), notifier=notifier,
            now=lambda: now, sleep=lambda _: None,
        )
        scheduler.data['wecom_url'] = (
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k')

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.calls, [
            ('prepare', 'a' * 24),
            ('confirm', 'op-1', '123456'),
        ])
        self.assertEqual(uses.sms_requests, ['op-1'])
        self.assertEqual(uses.sms_polls, ['op-1', 'op-1'])
        self.assertEqual(uses.abandoned, [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 100)
        self.assertEqual(state['small_count'], 1)
        self.assertEqual(len(state['history']), 1)
        self.assertEqual(state['history'][0]['status'], 'success')
        self.assertEqual(state['history'][0]['name'], '100MB流量日包券')
        self.assertEqual(len(notifier.texts), 1)
        self.assertEqual(notifier.texts[0][0], '138****0001')
        self.assertEqual(notifier.texts[0][3], 100)
        self.assertEqual(notifier.texts[0][4], 500)
        self.assertEqual(notifier.texts[0][5], '2026-12-14 08:05:00')
        self.assertEqual(len(notifier.sent), 1)
        self.assertEqual(notifier.sent[0][0], scheduler.data['wecom_url'])

    def test_wecom_push_failure_does_not_affect_redemption(self):
        class FailingNotifier(FakeNotifier):
            def send(self, url, text):
                raise OSError('network down')

        uses, notifier, storage = FakeUses(), FailingNotifier(), Storage()
        now = datetime(2026, 12, 14, 8, 5, 0, tzinfo=SHANGHAI)
        scheduler = CouponAutoScheduler(
            uses, storage=storage, notifier=notifier,
            now=lambda: now, sleep=lambda _: None,
        )
        scheduler.data['wecom_url'] = (
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k')

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 100)
        self.assertEqual(state['small_count'], 1)
        self.assertEqual(state['status'], 'idle')
        self.assertEqual(len(state['history']), 1)
        self.assertEqual(state['history'][0]['status'], 'success')
        persisted = CouponAutoScheduler(
            FakeUses(), storage=storage, now=lambda: now)._state('acc-1')
        self.assertEqual(persisted['flow_used_mb'], 100)
        self.assertEqual(persisted['history'][0]['status'], 'success')

    def _scheduler(self, uses, **kwargs):
        now = datetime(2026, 12, 14, 8, 5, 0, tzinfo=SHANGHAI)
        options = dict(storage=Storage(), now=lambda: now, sleep=lambda _: None)
        options.update(kwargs)
        return CouponAutoScheduler(uses, **options)

    def test_busy_login_skips_query(self):
        uses = FakeUses()
        uses.busy_login = mock.Mock(return_value=True)
        uses.query = mock.Mock(side_effect=AssertionError('query must not run'))
        scheduler = self._scheduler(uses)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'busy', 'message': '账号正在其他用券流程中'})
        uses.query.assert_not_called()
        state = scheduler._state('acc-1')
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['message'], '账号正在其他用券流程中')

    def test_queued_manual_busy_clears_queued_status_and_saves(self):
        uses = FakeUses()
        uses.busy_login = mock.Mock(return_value=True)
        uses.query = mock.Mock(side_effect=AssertionError('query must not run'))
        scheduler = self._scheduler(uses)
        self.assertEqual(scheduler.run_now('acc-1'), {'state': 'queued'})
        self.assertEqual(scheduler._state('acc-1')['status'], 'queued')

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'busy', 'message': '账号正在其他用券流程中'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['message'], '账号正在其他用券流程中')
        uses.query.assert_not_called()

    def test_scheduled_busy_sets_retry_without_consuming_schedule_date(self):
        now = [datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI)]
        uses = FakeUses()
        uses.busy_login = mock.Mock(return_value=True)
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: now[0], sleep=lambda _seconds: None)
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '08:00'})

        result = scheduler.tick()

        self.assertEqual(result['state'], 'busy')
        state = scheduler._state('acc-1')
        self.assertEqual(state['schedule_date'], '')
        self.assertEqual(state['schedule_retry_at'],
                         (now[0] + timedelta(seconds=SCHEDULE_RETRY_SECONDS)).isoformat())
        self.assertEqual(state['message'], '账号正在其他用券流程中')
        uses.busy_login.reset_mock()
        now[0] += timedelta(seconds=SCHEDULE_RETRY_SECONDS - 1)
        self.assertIsNone(scheduler.tick())
        uses.busy_login.assert_not_called()
        uses.busy_login = mock.Mock(return_value=False)
        now[0] += timedelta(seconds=2)
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        uses.busy_login.assert_called_once()
        state = scheduler._state('acc-1')
        self.assertEqual(state['schedule_date'], '2026-12-14')
        self.assertEqual(state['schedule_retry_at'], '')

    def test_scheduled_query_failure_clears_schedule_date_and_retries_after_delay(self):
        now = [datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI)]
        uses = FakeUses()
        uses.query = mock.Mock(side_effect=[
            CouponError('请求频繁', 'RATE_LIMITED'),
            {'items': [
                {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                 'use_kind': 'flow', 'status': 'available', 'amount': '100',
                 'unit': 'MB'},
            ], 'has_more': False},
        ])
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: now[0], sleep=lambda _seconds: None)
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '08:00'})

        result = scheduler.tick()

        self.assertEqual(result, {'state': 'failed'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['status'], 'failed')
        self.assertIn('RATE_LIMITED', state['message'])
        self.assertEqual(state['schedule_date'], '')
        self.assertEqual(state['schedule_retry_at'],
                         (now[0] + timedelta(seconds=SCHEDULE_RETRY_SECONDS)).isoformat())
        self.assertEqual(uses.query.call_count, 1)
        now[0] += timedelta(seconds=SCHEDULE_RETRY_SECONDS - 1)
        self.assertIsNone(scheduler.tick())
        self.assertEqual(uses.query.call_count, 1)
        now[0] += timedelta(seconds=2)
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        self.assertEqual(uses.query.call_count, 2)
        state = scheduler._state('acc-1')
        self.assertEqual(state['schedule_date'], '2026-12-14')
        self.assertEqual(state['schedule_retry_at'], '')

    def test_scheduled_query_unexpected_failure_records_failed_and_retries(self):
        now = [datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI)]
        uses = FakeUses()
        uses.query = mock.Mock(side_effect=RuntimeError('boom'))
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: now[0], sleep=lambda _seconds: None)
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '08:00'})

        result = scheduler.tick()

        self.assertEqual(result, {'state': 'failed'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['status'], 'failed')
        self.assertTrue(state['message'])
        self.assertEqual(state['schedule_date'], '')
        self.assertEqual(state['schedule_retry_at'],
                         (now[0] + timedelta(seconds=SCHEDULE_RETRY_SECONDS)).isoformat())

    def test_prepare_verification_required_skips_and_continues(self):
        class TwoUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100',
                     'unit': 'MB'},
                    {'id': 'b' * 24, 'name': '200MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '200',
                     'unit': 'MB'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                if coupon_id == 'a' * 24:
                    raise CouponUseError('need verify', 'VERIFICATION_REQUIRED')
                return {'operation_id': 'op-2'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        uses = TwoUses()
        scheduler = self._scheduler(uses)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertIn(('prepare', 'a' * 24), uses.calls)
        self.assertIn(('prepare', 'b' * 24), uses.calls)
        self.assertIn(('confirm', 'op-2', ''), uses.calls)
        state = scheduler._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 200)
        self.assertEqual([row['status'] for row in state['history']],
                         ['skipped', 'success'])

    def test_confirm_risk_required_abandons(self):
        class RiskUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'risk_required', 'message': '风控校验'}

        uses = RiskUses()
        scheduler = self._scheduler(uses)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.abandoned, ['op-1'])
        state = scheduler._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 0)
        self.assertEqual(state['history'][0]['status'], 'skipped')

    def test_auto_confirm_fingerprint_required_halts_run(self):
        class RiskSkipUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100',
                     'unit': 'MB'},
                    {'id': 'b' * 24, 'name': '200MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '200',
                     'unit': 'MB'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[0]}

            def auto_confirm(self, operation_id, sms_code=''):
                self.calls.append(('auto_confirm', operation_id, sms_code))
                if operation_id == 'op-a':
                    raise CouponUseError('需要设备校验', 'FINGERPRINT_REQUIRED')
                return {'state': 'accepted'}

        uses = RiskSkipUses()
        scheduler = self._scheduler(uses)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertIn(('auto_confirm', 'op-a', ''), uses.calls)
        self.assertNotIn(('auto_confirm', 'op-b', ''), uses.calls)
        self.assertEqual(uses.abandoned, ['op-a'])
        state = scheduler._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 0)
        self.assertEqual([row['status'] for row in state['history']], ['skipped'])
        self.assertEqual(state['history'][-1]['reason'],
                         '需人工处理（confirm:FINGERPRINT_REQUIRED）')
        self.assertIn('已停止本次', state['message'])

    def test_auto_confirm_stop_codes_stop_account_without_processing_next_coupon(self):
        class StopUses(FakeUses):
            def __init__(self, code):
                super().__init__()
                self.code = code

            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100', 'unit': 'MB'},
                    {'id': 'b' * 24, 'name': '200MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '200', 'unit': 'MB'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[0]}

            def auto_confirm(self, operation_id, sms_code=''):
                self.calls.append(('auto_confirm', operation_id, sms_code))
                raise CouponUseError('官方拒绝本次用券', self.code)

        for code in ('RATE_LIMITED', 'UPSTREAM_NETWORK', 'UPSTREAM_HTTP',
                     'COUPON_LOGIN_REQUIRED', 'RISK_INITIALIZATION_FAILED', 'RISK_STEP_REQUIRED'):
            with self.subTest(code=code):
                uses = StopUses(code)
                scheduler = self._scheduler(uses)
                result = scheduler.run_account('acc-1')
                self.assertEqual(result, {'state': 'failed'})
                self.assertEqual([call for call in uses.calls if call[0] == 'auto_confirm'],
                                 [('auto_confirm', 'op-a', '')])
                self.assertNotIn(('prepare', 'b' * 24), uses.calls)
                self.assertEqual(uses.abandoned, ['op-a'])
                state = scheduler._state('acc-1')
                self.assertEqual(state['status'], 'failed')
                self.assertEqual(state['flow_used_mb'], 0)
                self.assertEqual(state['history'], [])
                self.assertTrue(state['message'])

    def test_confirm_errors_and_unknown_results_abandon_operation(self):
        class AbandonUses(FakeUses):
            def __init__(self, mode):
                super().__init__()
                self.mode = mode

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                if self.mode == 'stop':
                    raise CouponUseError('请求频繁', 'RATE_LIMITED')
                if self.mode == 'skip':
                    raise CouponUseError('需人工验证', 'VERIFICATION_REQUIRED')
                return {'state': 'unknown', 'message': '待核实'}

        for mode, expected_status, expected_result in (
                ('stop', 'failed', {'state': 'failed'}),
                ('skip', 'idle', {'state': 'idle'}),
                ('unknown', 'failed', {'state': 'failed'})):
            with self.subTest(mode=mode):
                uses = AbandonUses(mode)
                scheduler = self._scheduler(uses)
                result = scheduler.run_account('acc-1')
                self.assertEqual(result, expected_result)
                self.assertEqual(uses.abandoned, ['op-1'])
                self.assertEqual(scheduler._state('acc-1')['status'], expected_status)

    def test_sms_timeout_abandons_and_stops(self):
        class TimeoutUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[:2], 'requires_sms': True}

            def sms_status(self, operation_id):
                return {'received': False}

        uses = TimeoutUses()
        ticks = [1000.0]

        def fake_monotonic():
            return ticks[0]

        def advance(_seconds):
            ticks[0] += 31

        with mock.patch('features.coupons.auto_scheduler.time.monotonic', fake_monotonic):
            scheduler = CouponAutoScheduler(
                uses, storage=Storage(), now=lambda: datetime(
                    2026, 12, 14, 8, 5, 0, tzinfo=SHANGHAI), sleep=advance)
            scheduler.save_settings('acc-1', {'sms_timeout_seconds': 30})

            result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'failed'})
        self.assertEqual(uses.sms_requests, ['op-aa'])
        self.assertEqual(uses.abandoned, ['op-aa'])
        self.assertEqual([call for call in uses.calls if call[0] == 'confirm'], [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['unknown'], [])

    def test_sms_send_rejection_records_stage_and_coupon(self):
        uses = FakeUses()
        uses.sms_error = CouponUseError('官方拒绝此操作（500021），本次未完成。', '500021')
        scheduler = self._scheduler(uses)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'failed'})
        self.assertEqual(uses.abandoned, ['op-1'])
        state = scheduler._state('acc-1')
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['last_failure']['stage'], 'sms')
        self.assertEqual(state['last_failure']['code'], '500021')
        self.assertIn('500021', state['message'])
        self.assertIn('sms', state['message'])
        self.assertIn('100MB', state['message'])

    def test_skip_reason_includes_stage_and_code(self):
        class SkipUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                raise CouponUseError('需要设备校验', 'FINGERPRINT_REQUIRED')

        uses = SkipUses()
        scheduler = self._scheduler(uses)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.sms_requests, [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['history'][-1]['status'], 'skipped')
        self.assertEqual(state['history'][-1]['reason'],
                         '需人工处理（prepare:FINGERPRINT_REQUIRED）')

    def test_sms_cooldown_waits_between_sends(self):
        class TwoUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100', 'unit': 'MB',
                     'expires_at': '2026-12-20T10:00:00+08:00'},
                    {'id': 'b' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100', 'unit': 'MB',
                     'expires_at': '2026-12-21T10:00:00+08:00'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[:2], 'requires_sms': True}

            def sms_status(self, operation_id):
                return {'received': True, 'sms_code': '123456'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted', 'message': 'ok'}

        uses = TwoUses()
        waits = []
        scheduler = self._scheduler(uses, sleep=lambda seconds: waits.append(seconds))
        scheduler.save_settings('acc-1', {
            'flow_cap_mb': 500, 'small_max_mb': 100, 'small_limit': 2})

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.sms_requests, ['op-aa', 'op-bb'])
        self.assertTrue(any(wait >= 60 for wait in waits))

    def test_fingerprint_required_halts_run(self):
        class HaltUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100', 'unit': 'MB',
                     'expires_at': '2026-12-20T10:00:00+08:00'},
                    {'id': 'b' * 24, 'name': '200MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '200', 'unit': 'MB',
                     'expires_at': '2026-12-21T10:00:00+08:00'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[:2], 'requires_sms': True}

            def sms_status(self, operation_id):
                return {'received': True, 'sms_code': '123456'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                raise CouponUseError('官方需要设备环境校验', 'FINGERPRINT_REQUIRED')

        uses = HaltUses()
        scheduler = self._scheduler(uses)
        scheduler.save_settings('acc-1', {
            'flow_cap_mb': 500, 'small_max_mb': 100, 'small_limit': 2})

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.sms_requests, ['op-aa'])
        state = scheduler._state('acc-1')
        self.assertEqual(state['history'][-1]['reason'],
                         '需人工处理（confirm:FINGERPRINT_REQUIRED）')
        self.assertIn('已停止本次', state['message'])

    def test_confirm_result_unknown_marks_unknown_and_stops(self):
        class UnknownUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1', 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                raise CouponUseError('连接中断', 'RESULT_UNKNOWN')

            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100',
                     'unit': 'MB'},
                    {'id': 'b' * 24, 'name': '200MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '200',
                     'unit': 'MB'},
                ], 'has_more': False}

        uses = UnknownUses()
        notifier = FakeNotifier()
        scheduler = self._scheduler(uses, notifier=notifier)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'failed'})
        self.assertEqual([call for call in uses.calls if call[0] == 'confirm'],
                         [('confirm', 'op-1', '')])
        self.assertEqual(notifier.sent, [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], ['a' * 24])
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['history'], [])
        self.assertEqual(state['flow_used_mb'], 0)

    def test_unknown_fee_coupon_is_skipped_on_next_run(self):
        class FeeUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'f' * 24, 'name': '1元话费兑换券', 'category': 'fee',
                     'use_kind': 'exchange', 'status': 'available', 'amount': '1'},
                ], 'has_more': False}

        uses = FeeUses()
        scheduler = self._scheduler(uses)
        scheduler.save_settings('acc-1', {'fee_amount': '1'})
        scheduler._state('acc-1')['unknown'].append('f' * 24)
        scheduler._save()

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.calls, [])

    def test_reconcile_unknown_flow_success_updates_quota_history_without_resubmitting(self):
        class ReconcileUses(FakeUses):
            def __init__(self):
                super().__init__()
                self.reconciled = []

            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'c' * 24, 'name': '未知流量券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100', 'unit': 'MB'},
                ], 'has_more': False}

            def reconcile_unknown(self, login_id, coupon_id):
                self.reconciled.append((login_id, coupon_id))
                return {'state': 'accepted', 'message': '已使用',
                        'coupon': {'id': coupon_id, 'name': '100MB流量日包券',
                                   'category': 'flow', 'use_kind': 'flow',
                                   'amount': '100', 'unit': 'MB'}}

        uses = ReconcileUses()
        scheduler = self._scheduler(uses)
        state = scheduler._state('acc-1')
        state['unknown'].append('c' * 24)
        scheduler._save()

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.reconciled, [('acc-1', 'c' * 24)])
        self.assertEqual(uses.calls, [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], [])
        self.assertEqual(state['flow_used_mb'], 100)
        self.assertEqual(state['small_count'], 1)
        self.assertEqual(state['large_count'], 0)
        self.assertEqual(len(state['history']), 1)
        self.assertEqual(state['history'][0]['coupon_id'], 'c' * 24)
        self.assertEqual(state['history'][0]['status'], 'success')
        self.assertEqual(state['history'][0]['amount'], 100)

    def test_reconcile_unknown_fee_success_records_history_without_quota(self):
        class ReconcileUses(FakeUses):
            def __init__(self):
                super().__init__()
                self.reconciled = []

            def query(self, login_id, **kwargs):
                return {'items': [], 'has_more': False}

            def reconcile_unknown(self, login_id, coupon_id):
                self.reconciled.append((login_id, coupon_id))
                return {'state': 'accepted', 'message': '已使用',
                        'coupon': {'id': coupon_id, 'name': '1元话费兑换券', 'category': 'fee',
                                   'use_kind': 'exchange', 'amount': '1', 'unit': '元'}}

        uses = ReconcileUses()
        scheduler = self._scheduler(uses)
        scheduler._state('acc-1')['unknown'].append('f' * 24)
        scheduler._save()

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.reconciled, [('acc-1', 'f' * 24)])
        self.assertEqual(uses.calls, [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], [])
        self.assertEqual(state['flow_used_mb'], 0)
        self.assertEqual(state['small_count'], 0)
        self.assertEqual(state['large_count'], 0)
        self.assertEqual(len(state['history']), 1)
        self.assertEqual(state['history'][0]['coupon_id'], 'f' * 24)
        self.assertEqual(state['history'][0]['name'], '1元话费兑换券')
        self.assertEqual(state['history'][0]['status'], 'success')
        self.assertIsNone(state['history'][0]['amount'])

    def test_reconcile_unknown_unresolved_stays_excluded_and_not_submitted(self):
        class ReconcileUses(FakeUses):
            def __init__(self):
                super().__init__()
                self.reconciled = []

            def reconcile_unknown(self, login_id, coupon_id):
                self.reconciled.append((login_id, coupon_id))
                return {'state': 'unconfirmed', 'message': '仍待核实',
                        'coupon': {'id': coupon_id, 'name': '100MB流量日包券',
                                   'category': 'flow', 'use_kind': 'flow',
                                   'amount': '100', 'unit': 'MB', 'status': 'available'}}

        uses = ReconcileUses()
        scheduler = self._scheduler(uses)
        scheduler._state('acc-1')['unknown'].append('a' * 24)
        scheduler._save()

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.reconciled, [('acc-1', 'a' * 24)])
        self.assertEqual(uses.calls, [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], ['a' * 24])
        self.assertEqual(state['flow_used_mb'], 0)
        self.assertEqual(state['history'], [])

    def test_reconcile_unknown_failure_fails_run_and_preserves_unknown_without_query(self):
        class ReconcileUses(FakeUses):
            def __init__(self, error):
                super().__init__()
                self.error = error
                self.query = mock.Mock(side_effect=AssertionError('query must not run'))

            def reconcile_unknown(self, login_id, coupon_id):
                raise self.error

        for error in (CouponUseError('官方核实失败', 'UPSTREAM_NETWORK'),
                      RuntimeError('unexpected failure')):
            with self.subTest(error=type(error).__name__):
                uses = ReconcileUses(error)
                scheduler = self._scheduler(uses)
                scheduler._state('acc-1')['unknown'].append('a' * 24)
                scheduler._save()

                result = scheduler.run_account('acc-1')

                self.assertEqual(result, {'state': 'failed'})
                uses.query.assert_not_called()
                self.assertEqual(uses.calls, [])
                state = scheduler._state('acc-1')
                self.assertEqual(state['unknown'], ['a' * 24])
                self.assertEqual(state['status'], 'failed')
                self.assertEqual(state['flow_used_mb'], 0)
                self.assertEqual(state['history'], [])
                self.assertTrue(state['message'])

    def test_cap_quota_boundaries_prepare_never_called(self):
        class WatchingUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1', 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        small = {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                 'use_kind': 'flow', 'status': 'available', 'amount': '100',
                 'unit': 'MB'}
        large = {'id': 'b' * 24, 'name': '1000MB流量日包券', 'category': 'flow',
                 'use_kind': 'flow', 'status': 'available', 'amount': '1000',
                 'unit': 'MB'}
        cases = (
            ({'flow_used_mb': 960}, [small], []),
            ({'small_count': 2}, [small, large], [('prepare', 'b' * 24)]),
            ({'large_count': 1}, [small, large], [('prepare', 'a' * 24)]),
        )
        for state_patch, items, expected_prepare in cases:
            with self.subTest(state_patch=state_patch):
                uses = WatchingUses()
                uses.query = mock.Mock(return_value={'items': items, 'has_more': False})
                scheduler = self._scheduler(uses)
                scheduler.save_settings(
                    'acc-1', {'flow_cap_mb': 1024, 'small_max_mb': 100})
                scheduler._state('acc-1').update(state_patch)
                scheduler._save()

                result = scheduler.run_account('acc-1')

                self.assertEqual(result, {'state': 'idle'})
                self.assertEqual(
                    [call for call in uses.calls if call[0] == 'prepare'],
                    expected_prepare)

    def test_manual_and_schedule_share_state(self):
        class TwoUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100',
                     'unit': 'MB'},
                    {'id': 'b' * 24, 'name': '200MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '200',
                     'unit': 'MB'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                if coupon_id == 'a' * 24:
                    raise CouponUseError('结果待核实', 'RESULT_UNKNOWN')
                return {'operation_id': 'op-b'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        uses = TwoUses()
        storage = Storage()
        now = datetime(2026, 12, 14, 8, 5, 0, tzinfo=SHANGHAI)
        scheduler = CouponAutoScheduler(
            uses, storage=storage, now=lambda: now, sleep=lambda _: None)
        scheduler.save_settings('acc-1', {'enabled': True})

        first = scheduler.run_account('acc-1', source='manual')
        self.assertEqual(first, {'state': 'failed'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], ['a' * 24])

        uses.calls.clear()
        second = scheduler.run_account('acc-1', source='schedule')
        self.assertEqual(second, {'state': 'idle'})
        self.assertEqual([call for call in uses.calls if call[0] == 'prepare'],
                         [('prepare', 'b' * 24)])
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], ['a' * 24])
        self.assertEqual(state['flow_used_mb'], 200)
        persisted = CouponAutoScheduler(
            FakeUses(), storage=storage, now=lambda: now)._state('acc-1')
        self.assertEqual(persisted['unknown'], ['a' * 24])
        self.assertEqual(persisted['last_source'], 'schedule')

    def test_stop_error_code_is_reported_in_message(self):
        class LimitedUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1', 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                raise CouponUseError('请求频繁', 'RATE_LIMITED')

        uses = LimitedUses()
        scheduler = self._scheduler(uses)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'failed'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['status'], 'failed')
        self.assertIn('RATE_LIMITED', state['message'])
        self.assertEqual(state['unknown'], [])
        self.assertEqual(state['history'], [])

    def test_confirm_unknown_result_dict_marks_unknown_and_stops(self):
        class PendingUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1', 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'unknown', 'code': 'RESULT_PENDING',
                        'message': '结果待核实'}

        uses = PendingUses()
        notifier = FakeNotifier()
        scheduler = self._scheduler(uses, notifier=notifier)
        scheduler.data['wecom_url'] = (
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k')

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'failed'})
        self.assertEqual(notifier.sent, [])
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], ['a' * 24])
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['history'], [])
        self.assertEqual(state['flow_used_mb'], 0)

        uses.calls.clear()
        second = scheduler.run_account('acc-1')
        self.assertEqual(second, {'state': 'idle'})
        self.assertEqual(uses.calls, [])

class CouponAutoHardeningTests(unittest.TestCase):
    def test_in_flight_is_persisted_before_prepare_and_cleared_after(self):
        storage = Storage()
        observed = []

        class ObservingUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                observed.append(storage.activities.get('coupon-auto'))
                return {'operation_id': 'op-1'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        scheduler = CouponAutoScheduler(
            ObservingUses(), storage=storage,
            now=lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI),
            sleep=lambda _seconds: None)

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(
            observed[0]['accounts']['acc-1']['state']['in_flight'], 'a' * 24)
        self.assertEqual(scheduler._state('acc-1')['in_flight'], '')
        reloaded = CouponAutoScheduler(FakeUses(), storage=storage)
        self.assertEqual(reloaded._state('acc-1')['in_flight'], '')

    def test_shutdown_during_confirm_persists_accepted_outcome(self):
        storage = Storage()
        holder = {}

        class QuitOnConfirmUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1'}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                holder['scheduler'].quit.set()
                return {'state': 'accepted', 'message': '兑换成功'}

        now = datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI)
        scheduler = CouponAutoScheduler(
            QuitOnConfirmUses(), storage=storage, now=lambda: now,
            sleep=lambda _seconds: None)
        holder['scheduler'] = scheduler

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'stopped'})
        reloaded = CouponAutoScheduler(FakeUses(), storage=storage, now=lambda: now)
        state = reloaded._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 100)
        self.assertEqual(state['small_count'], 1)
        self.assertEqual([row['status'] for row in state['history']], ['success'])
        self.assertEqual(state['in_flight'], '')

    def test_prepare_unconfirmed_without_operation_marks_unknown_and_stops(self):
        class UnconfirmedUses(FakeUses):
            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'state': 'unconfirmed', 'message': '待核实'}

        uses, notifier = UnconfirmedUses(), FakeNotifier()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), notifier=notifier,
            now=lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI),
            sleep=lambda _seconds: None)
        scheduler.data['wecom_url'] = (
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=k')

        result = scheduler.run_account('acc-1')

        self.assertEqual(result, {'state': 'failed'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['unknown'], ['a' * 24])
        self.assertEqual(state['status'], 'failed')
        self.assertEqual(state['history'], [])
        self.assertEqual(state['flow_used_mb'], 0)
        self.assertEqual(notifier.sent, [])

        uses.calls.clear()
        second = scheduler.run_account('acc-1')
        self.assertEqual(second, {'state': 'idle'})
        self.assertEqual(uses.calls, [])

    def test_schedule_date_save_failure_does_not_mutate_live_state(self):
        class FailOnce(Storage):
            def __init__(self):
                super().__init__()
                self.fail_next = False

            def save_activity_data(self, scope, data):
                if self.fail_next:
                    self.fail_next = False
                    raise OSError('write failed')
                super().save_activity_data(scope, data)

        now = lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI)
        uses, storage = FakeUses(), FailOnce()
        uses.query = mock.Mock(side_effect=AssertionError('query must not run'))
        uses.busy_login = mock.Mock(return_value=False)
        scheduler = CouponAutoScheduler(
            uses, storage=storage, now=now, sleep=lambda _seconds: None)
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '08:00'})
        storage.fail_next = True
        with self.assertRaises(OSError):
            scheduler.run_account('acc-1', source='schedule')
        self.assertEqual(scheduler._state('acc-1')['schedule_date'], '')
        self.assertEqual(scheduler._state('acc-1')['schedule_retry_at'], '')
        reloaded = CouponAutoScheduler(FakeUses(), storage=storage, now=now)
        self.assertEqual(reloaded._state('acc-1')['schedule_date'], '')
        self.assertEqual(reloaded._state('acc-1')['schedule_retry_at'], '')
        self.assertEqual(uses.calls, [])

    def test_malformed_persisted_settings_set_load_error_and_block_tick_writes(self):
        cases = (
            {'enabled': True, 'clock': 'not-a-clock'},
            {'enabled': True, 'flow_cap_mb': 0},
        )
        for settings in cases:
            with self.subTest(settings=settings):
                storage = Storage()
                original = {'accounts': {'acc-1': {'settings': settings}}}
                storage.activities['coupon-auto'] = original
                scheduler = CouponAutoScheduler(
                    FakeUses(), storage=storage,
                    now=lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI))
                self.assertTrue(scheduler.load_error)
                self.assertIsNone(scheduler.tick())
                with self.assertRaises(CouponAutoError):
                    scheduler.save_settings('acc-1', {'enabled': True})
                self.assertEqual(storage.activities['coupon-auto'], original)

    def test_wait_for_sms_returns_none_immediately_when_quit_is_set(self):
        class ImmediateSms:
            def __init__(self):
                self.calls = 0

            def sms_status(self, operation_id):
                self.calls += 1
                return {'received': True, 'sms_code': '123456'}

        uses, sleep = ImmediateSms(), mock.Mock()
        scheduler = CouponAutoScheduler(uses, storage=Storage(), sleep=sleep)
        scheduler.quit.set()
        self.assertIsNone(scheduler._wait_for_sms('op-1', 900))
        self.assertEqual(uses.calls, 0)
        sleep.assert_not_called()

    def test_save_is_noop_after_quit(self):
        storage = Storage()
        scheduler = CouponAutoScheduler(None, storage=storage)
        scheduler.quit.set()
        scheduler._save()
        scheduler._save({'accounts': {'acc-1': {}}, 'wecom_url': ''})
        self.assertNotIn('coupon-auto', storage.activities)

    def test_shutdown_stops_thread_during_sms_wait_without_late_writes(self):
        class RecordingStorage(Storage):
            def __init__(self):
                super().__init__()
                self.activity_writes = 0

            def save_activity_data(self, scope, data):
                self.activity_writes += 1
                super().save_activity_data(scope, data)

        class WaitingUses(FakeUses):
            def __init__(self):
                super().__init__()
                self.sms_started = Event()

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-1', 'requires_sms': True}

            def sms_status(self, operation_id):
                self.sms_started.set()
                return {'received': False}

        storage, uses = RecordingStorage(), WaitingUses()
        scheduler = CouponAutoScheduler(
            uses, storage=storage, notifier=FakeNotifier(),
            now=lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI),
            sleep=lambda _seconds: time.sleep(0.05),
        )
        scheduler.data['accounts']['acc-1'] = {
            'settings': {**DEFAULT_SETTINGS, 'sms_timeout_seconds': 0.5},
        }
        scheduler.run_now('acc-1')
        scheduler.start()
        self.addCleanup(scheduler.shutdown)
        self.assertTrue(uses.sms_started.wait(timeout=2))
        writes_at_shutdown = storage.activity_writes
        scheduler.shutdown()
        self.assertFalse(scheduler.thread.is_alive())
        self.assertEqual(storage.activity_writes, writes_at_shutdown)
        self.assertEqual(uses.calls, [('prepare', 'a' * 24)])

    @staticmethod
    def _usage(remaining, *, unlimited=False):
        return {'overview': [{
            'key': 'flow', 'name': '国内通用流量', 'unit': 'MB',
            'remaining': str(remaining), 'unlimited': unlimited,
        }]}

    def test_low_flow_above_threshold_skips_coupon_query_and_marks_checkpoint(self):
        uses = FakeUses()
        uses.query = mock.Mock(side_effect=AssertionError('query must not run'))
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: datetime(2026, 12, 14, 7, 10, tzinfo=SHANGHAI),
            sleep=lambda _: None, usage_query=lambda _: self._usage(500),
            low_flow_jitter=lambda: 0,
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True, 'flow_enabled': True,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        result = scheduler.run_account('acc-1', source='low_flow', low_flow_clock='07:10')

        self.assertEqual(result, {'state': 'idle'})
        uses.query.assert_not_called()
        state = scheduler._state('acc-1')
        self.assertEqual(state['low_flow_done'], ['07:10'])
        self.assertEqual(state['flow_used_mb'], 0)
        self.assertIn('高于阈值', state['message'])

    def test_low_flow_unknown_remaining_is_treated_as_zero_and_redeems(self):
        uses = FakeUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(),
            now=lambda: datetime(2026, 12, 14, 7, 10, tzinfo=SHANGHAI),
            sleep=lambda _: None, usage_query=lambda _: self._usage(None),
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        result = scheduler.run_account('acc-1', source='low_flow', low_flow_clock='07:10')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual([call[0] for call in uses.calls], ['prepare', 'confirm'])
        state = scheduler._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 100)
        self.assertIn('按剩余 0 MB 处理', state['message'])

    def test_low_flow_unlimited_does_not_redeem(self):
        uses = FakeUses()
        uses.query = mock.Mock(side_effect=AssertionError('query must not run'))
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(),
            now=lambda: datetime(2026, 12, 14, 7, 10, tzinfo=SHANGHAI),
            sleep=lambda _: None, usage_query=lambda _: self._usage(0, unlimited=True),
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        result = scheduler.run_account('acc-1', source='low_flow', low_flow_clock='07:10')

        self.assertEqual(result, {'state': 'idle'})
        uses.query.assert_not_called()
        self.assertEqual(scheduler._state('acc-1')['flow_used_mb'], 0)

    def test_low_flow_query_failure_is_treated_as_zero_and_redeems(self):
        def broken(_login_id):
            raise RuntimeError('usage down')

        uses = FakeUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(),
            now=lambda: datetime(2026, 12, 14, 7, 10, tzinfo=SHANGHAI),
            sleep=lambda _: None, usage_query=broken,
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        with self.assertLogs('features.coupons.auto_scheduler', level='ERROR'):
            result = scheduler.run_account('acc-1', source='low_flow', low_flow_clock='07:10')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual([call[0] for call in uses.calls], ['prepare', 'confirm'])
        state = scheduler._state('acc-1')
        self.assertEqual(state['flow_used_mb'], 100)
        self.assertIn('查询套餐余量失败，按剩余 0 MB 处理', state['message'])

    def test_low_flow_redeems_at_most_two_or_until_threshold_is_covered(self):
        class LowFlowUses(FakeUses):
            def __init__(self, count=3):
                super().__init__()
                self.count = count

            def query(self, login_id, **kwargs):
                return {'items': [{
                    'id': chr(97 + index) * 24,
                    'name': '100MB流量日包券', 'category': 'flow',
                    'use_kind': 'flow', 'status': 'available',
                    'amount': '100', 'unit': 'MB',
                } for index in range(self.count)], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[:2], 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        uses = LowFlowUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(),
            now=lambda: datetime(2026, 12, 14, 7, 10, tzinfo=SHANGHAI),
            sleep=lambda _: None, usage_query=lambda _: self._usage(0),
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True, 'flow_cap_mb': 10240,
            'small_max_mb': 100, 'small_limit': 20, 'large_limit': 20,
            'low_flow_max_coupons': 2,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        result = scheduler.run_account('acc-1', source='low_flow', low_flow_clock='07:10')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual([call[0] for call in uses.calls], ['prepare', 'confirm', 'prepare', 'confirm'])
        self.assertEqual(scheduler._state('acc-1')['flow_used_mb'], 200)

        uses = LowFlowUses(count=2)
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(),
            now=lambda: datetime(2026, 12, 14, 7, 10, tzinfo=SHANGHAI),
            sleep=lambda _: None, usage_query=lambda _: self._usage(150),
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True, 'flow_cap_mb': 10240,
            'small_max_mb': 100, 'small_limit': 20, 'large_limit': 20,
            'low_flow_max_coupons': 2,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        result = scheduler.run_account('acc-1', source='low_flow', low_flow_clock='07:10')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual([call[0] for call in uses.calls], ['prepare', 'confirm'])
        self.assertEqual(scheduler._state('acc-1')['flow_used_mb'], 100)

    def test_low_flow_checkpoint_applies_jitter_and_runs_once(self):
        now = [datetime(2026, 12, 14, 7, 10, 0, tzinfo=SHANGHAI)]
        uses = FakeUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: now[0], sleep=lambda _: None,
            usage_query=lambda _: self._usage(0), low_flow_jitter=lambda: 300,
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        self.assertIsNone(scheduler.tick())
        state = scheduler._state('acc-1')
        self.assertEqual(state['low_flow_pending_clock'], '07:10')
        self.assertEqual(state['low_flow_pending_at'],
                         '2026-12-14T07:15:00+08:00')
        self.assertEqual(uses.calls, [])

        now[0] = now[0] + timedelta(seconds=299)
        self.assertIsNone(scheduler.tick())
        self.assertEqual(uses.calls, [])

        now[0] = now[0] + timedelta(seconds=1)
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        self.assertEqual([call[0] for call in uses.calls], ['prepare', 'confirm'])
        state = scheduler._state('acc-1')
        self.assertEqual(state['low_flow_done'], ['07:10'])
        self.assertEqual(state['low_flow_pending_at'], '')
        self.assertIsNone(scheduler.tick())
        self.assertEqual([call[0] for call in uses.calls], ['prepare', 'confirm'])

    def test_low_flow_two_checkpoints_run_and_reset_next_day(self):
        now = [datetime(2026, 12, 14, 7, 10, 0, tzinfo=SHANGHAI)]
        uses = FakeUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: now[0], sleep=lambda _: None,
            usage_query=lambda _: self._usage(0), low_flow_jitter=lambda: 0,
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
            'clock': '23:59', 'flow_cap_mb': 10240,
            'small_max_mb': 100, 'small_limit': 20, 'large_limit': 20,
            'low_flow_max_coupons': 2,
        })

        self.assertIsNone(scheduler.tick())
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        self.assertEqual(scheduler._state('acc-1')['low_flow_done'], ['07:10'])
        self.assertEqual(scheduler._state('acc-1')['flow_used_mb'], 100)

        now[0] = datetime(2026, 12, 14, 12, 10, 0, tzinfo=SHANGHAI)
        self.assertIsNone(scheduler.tick())
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        self.assertEqual(scheduler._state('acc-1')['low_flow_done'], ['07:10', '12:10'])
        self.assertEqual(scheduler._state('acc-1')['flow_used_mb'], 200)

        now[0] = datetime(2026, 12, 15, 7, 10, 0, tzinfo=SHANGHAI)
        self.assertIsNone(scheduler.tick())
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        state = scheduler._state('acc-1')
        self.assertEqual(state['low_flow_done'], ['07:10'])
        self.assertEqual(state['flow_used_mb'], 100)

    def test_low_flow_busy_retries_without_consuming_checkpoint(self):
        now = [datetime(2026, 12, 14, 7, 10, 0, tzinfo=SHANGHAI)]
        uses = FakeUses()
        uses.busy_login = mock.Mock(return_value=True)
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(), now=lambda: now[0], sleep=lambda _: None,
            usage_query=lambda _: self._usage(0), low_flow_jitter=lambda: 0,
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True,
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })

        self.assertIsNone(scheduler.tick())
        self.assertEqual(scheduler.tick()['state'], 'busy')
        state = scheduler._state('acc-1')
        self.assertEqual(state['low_flow_done'], [])
        self.assertEqual(state['low_flow_pending_clock'], '07:10')
        self.assertEqual(state['low_flow_pending_at'],
                         (now[0] + timedelta(seconds=SCHEDULE_RETRY_SECONDS)).isoformat())

        uses.busy_login = mock.Mock(return_value=False)
        now[0] = now[0] + timedelta(seconds=SCHEDULE_RETRY_SECONDS)
        self.assertEqual(scheduler.tick(), {'state': 'idle'})
        self.assertEqual(scheduler._state('acc-1')['low_flow_done'], ['07:10'])

    def test_schedule_with_low_flow_enabled_only_redeems_fee_coupon(self):
        class MixedUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100',
                     'unit': 'MB'},
                    {'id': 'f' * 24, 'name': '1元话费兑换券', 'category': 'fee',
                     'use_kind': 'exchange', 'status': 'available', 'amount': '1'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[:2], 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        uses = MixedUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(),
            now=lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI),
            sleep=lambda _: None,
            usage_query=mock.Mock(side_effect=AssertionError('usage must not run')),
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True, 'fee_amount': '1',
        })

        result = scheduler.run_account('acc-1', source='schedule')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual([call[0] for call in uses.calls], ['prepare', 'confirm'])
        self.assertEqual(uses.calls[0][1], 'f' * 24)
        self.assertEqual(scheduler._state('acc-1')['flow_used_mb'], 0)

    def test_manual_with_low_flow_above_threshold_still_redeems_fee_coupon(self):
        class MixedUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100',
                     'unit': 'MB'},
                    {'id': 'f' * 24, 'name': '1元话费兑换券', 'category': 'fee',
                     'use_kind': 'exchange', 'status': 'available', 'amount': '1'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[:2], 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        uses = MixedUses()
        scheduler = CouponAutoScheduler(
            uses, storage=Storage(),
            now=lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI),
            sleep=lambda _: None, usage_query=lambda _: self._usage(500),
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True, 'fee_amount': '1',
        })

        result = scheduler.run_account('acc-1', source='manual')

        self.assertEqual(result, {'state': 'idle'})
        self.assertEqual(uses.calls[0][1], 'f' * 24)
        self.assertEqual(scheduler._state('acc-1')['flow_used_mb'], 0)
        self.assertIn('高于阈值', scheduler._state('acc-1')['message'])

    def test_low_flow_reset_keeps_today_flow_usage_until_low_flow_day_is_known(self):
        now = datetime(2026, 12, 14, 7, 10, tzinfo=SHANGHAI)
        scheduler = CouponAutoScheduler(
            FakeUses(), storage=Storage(), now=lambda: now,
            sleep=lambda _: None, usage_query=lambda _: self._usage(500),
            low_flow_jitter=lambda: 0,
        )
        scheduler.save_settings('acc-1', {
            'enabled': True, 'low_flow_enabled': True, 'clock': '23:59',
            'low_flow_clock_1': '07:10', 'low_flow_clock_2': '12:10',
        })
        state = scheduler._state('acc-1', reset=False)
        state.update(date='2026-12-14', low_flow_date='', flow_used_mb=500,
                     small_count=2, large_count=1)
        scheduler._save()

        self.assertIsNone(scheduler.tick())

        state = scheduler._state('acc-1', reset=False)
        self.assertEqual(state['flow_used_mb'], 500)
        self.assertEqual(state['small_count'], 2)
        self.assertEqual(state['large_count'], 1)
        self.assertEqual(state['low_flow_date'], '2026-12-14')
        self.assertEqual(state['low_flow_pending_clock'], '07:10')

    def test_disabling_low_flow_clears_stale_pending_checkpoint(self):
        now = datetime(2026, 12, 14, 7, 0, tzinfo=SHANGHAI)
        scheduler = CouponAutoScheduler(
            FakeUses(), storage=Storage(), now=lambda: now,
            sleep=lambda _: None, usage_query=lambda _: self._usage(0),
        )
        scheduler.save_settings('acc-1', {'enabled': True, 'clock': '23:59'})
        state = scheduler._state('acc-1', reset=False)
        state.update(
            date='2026-12-14', low_flow_date='2026-12-14',
            low_flow_pending_at=now.isoformat(),
            low_flow_pending_clock='07:10',
        )
        scheduler._save()

        self.assertIsNone(scheduler.tick())

        state = scheduler._state('acc-1', reset=False)
        self.assertEqual(state['low_flow_pending_at'], '')
        self.assertEqual(state['low_flow_pending_clock'], '')

    def test_flow_and_fee_switches_are_independent(self):
        class MixedUses(FakeUses):
            def query(self, login_id, **kwargs):
                return {'items': [
                    {'id': 'a' * 24, 'name': '100MB流量日包券', 'category': 'flow',
                     'use_kind': 'flow', 'status': 'available', 'amount': '100',
                     'unit': 'MB'},
                    {'id': 'f' * 24, 'name': '1元话费兑换券', 'category': 'fee',
                     'use_kind': 'exchange', 'status': 'available', 'amount': '1'},
                ], 'has_more': False}

            def prepare(self, login_id, coupon_id):
                self.calls.append(('prepare', coupon_id))
                return {'operation_id': 'op-' + coupon_id[:2], 'requires_sms': False}

            def confirm(self, operation_id, sms_code=''):
                self.calls.append(('confirm', operation_id, sms_code))
                return {'state': 'accepted'}

        for patch, expected in (
                ({'flow_enabled': True, 'fee_enabled': False}, 'a' * 24),
                ({'flow_enabled': False, 'fee_enabled': True}, 'f' * 24),
        ):
            with self.subTest(patch=patch):
                uses = MixedUses()
                scheduler = CouponAutoScheduler(
                    uses, storage=Storage(),
                    now=lambda: datetime(2026, 12, 14, 8, 5, tzinfo=SHANGHAI),
                    sleep=lambda _: None,
                )
                scheduler.save_settings('acc-1', {
                    'enabled': True, 'fee_amount': '1', **patch,
                })

                result = scheduler.run_account('acc-1', source='schedule')

                self.assertEqual(result, {'state': 'idle'})
                self.assertEqual(uses.calls[0][1], expected)
                self.assertEqual(len([call for call in uses.calls if call[0] == 'prepare']), 1)
