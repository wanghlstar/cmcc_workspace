from contextlib import closing
from datetime import datetime
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from threading import RLock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from flask import Flask

from activities.coc_client import COC_SCOPE
from activities import net_age_surprise_protocol as surprise_protocol
from activities.net_age_surprise_protocol import SurpriseWheel
from activities.sunday_drama.scheduler import DramaScheduler, SCOPE as DRAMA_SCOPE
from activities.sunday_drama.visits import GIFT_SCOPE
from activities.wechat_checkin.plugin import ACCOUNTS_KEY as WECHAT_ACCOUNTS_KEY, SCOPE as WECHAT_SCOPE
from features.checkin.baidu_map import SCOPE as BAIDU_SCOPE
from features.checkin.migu import SCOPE as MIGU_SCOPE
from features.checkin.partner_logins import PROFILE_KEY as PARTNER_PROFILE_KEY
from features.checkin.taobao import SCOPE as TAOBAO_SCOPE
from features.coupons.native_device import SCOPE as NATIVE_DEVICE_SCOPE
from features.coupons.recharge_device import SCOPE as RECHARGE_DEVICE_SCOPE
from features.coupons.reminders import SCOPE as REMINDERS_SCOPE
from features.member_benefits.protocol import CampusRiskProtocol, DFP_STATE_SCOPE
from features.member_benefits.service import (
    CAMPUS_CLAIMS,
    DISCOUNT_CLAIMS,
    MEMBER_AVAILABILITY,
    SESSION_SCOPE as MEMBER_SESSION_SCOPE,
    STARBUCKS_CLAIM_SCOPE,
    STARBUCKS_CLAIMS,
    SUIXIN_CLAIMS,
    SUIXIN_SCOPE,
)
from features.net_age.service import (
    AVAILABILITY_SCOPE as NET_AGE_AVAILABILITY,
    DEVICE_COOKIES_SCOPE as NET_AGE_DEVICE_COOKIES,
    SURPRISE_DRAWS_SCOPE,
    SURPRISE_ENTRY,
    SURPRISE_SCOPE,
    SURPRISE_UA,
)
from recharge.cmcc import (
    DEVICE_STATE_SCOPE,
    DEVICE_TOKEN_SCOPE,
    SHANGHAI,
    device_account_key,
    forget_device_state,
)
from workspace.accounts.credentials import CredentialCache
from workspace.accounts.storage import DatabaseLoginStorage, LoginStorageError
from workspace.platform_manager import PlatformManager
from workspace_test_support import create_app


ROOT = Path(__file__).resolve().parents[1]


def _seed_cache_entry(cache, scope, login_id, phone, *, headers=None, data=None):
    saved = {
        'phone': phone,
        'data': data or {'ok': True},
        'cookies': [{'name': 'sid', 'value': f'{scope}-{login_id}', 'domain': '.10086.cn',
                     'path': '/', 'secure': True, 'expires': None}],
        'headers': headers or {},
        'expires_at': None,
        'generation': f'gen-{scope}-{login_id}',
        'created_at': 1000.0,
    }
    if cache.storage is not None:
        cache.storage.save_credentials(scope, login_id, saved)
    with cache.lock:
        cache.entries[(scope, login_id)] = saved
    return saved


class StoragePrefixHelpersTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state.sqlite3'
        self.storage = DatabaseLoginStorage(
            self.path,
            protect=lambda value: b'enc:' + value,
            unprotect=lambda value: value.removeprefix(b'enc:'),
        )
        self.addCleanup(self.storage.close)

    def test_activity_data_keys_and_delete_prefix_avoid_like_wildcards(self):
        for key in (
            'coupon-recharge-device',
            'coupon-recharge-device:app_1',
            'coupon-recharge-device:app%2',
            'prefix_a',
            'prefixXa',
            'prefix%1',
            'prefix91',
            'other-key',
        ):
            self.storage.save_activity_data(key, {'k': key})

        self.assertEqual(
            self.storage.activity_data_keys('coupon-recharge-device:'),
            ['coupon-recharge-device:app%2', 'coupon-recharge-device:app_1'],
        )
        # Underscore and percent must be literal, never SQL LIKE wildcards.
        self.assertEqual(self.storage.activity_data_keys('prefix_'), ['prefix_a'])
        self.assertEqual(self.storage.activity_data_keys('prefix%'), ['prefix%1'])
        self.assertEqual(len(self.storage.activity_data_keys()), 8)

        self.storage.delete_activity_data_prefix('prefix_')
        self.assertIsNone(self.storage.load_activity_data('prefix_a'))
        self.assertEqual(self.storage.load_activity_data('prefixXa'), {'k': 'prefixXa'})

        self.storage.delete_activity_data_prefix('prefix%')
        self.assertIsNone(self.storage.load_activity_data('prefix%1'))
        self.assertEqual(self.storage.load_activity_data('prefix91'), {'k': 'prefix91'})

        with self.assertRaises(LoginStorageError):
            self.storage.delete_activity_data_prefix('')
        with self.assertRaises(LoginStorageError):
            self.storage.activity_data_keys(123)  # type: ignore[arg-type]
        with patch.object(self.storage, '_connect', side_effect=sqlite3.OperationalError('locked')):
            with self.assertRaises(LoginStorageError):
                self.storage.activity_data_keys('other')
            with self.assertRaises(LoginStorageError):
                self.storage.delete_activity_data_prefix('other')


class LogoutAllSixPersistenceDomainsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / 'accounts.sqlite3'
        self.recharge_dir = self.root / 'recharge'
        self.dfp_dir = self.root / 'member-benefits'
        self.dfp_dir.mkdir()
        surprise_protocol._states.clear()
        surprise_protocol._storage_states.clear()
        self.addCleanup(surprise_protocol._states.clear)
        self.addCleanup(surprise_protocol._storage_states.clear)

    def _new_app(self, *, enable_recharge=True):
        app = create_app(
            enable_recharge=enable_recharge,
            database_path=self.db_path,
            recharge_data_dir=self.recharge_dir if enable_recharge else None,
        )
        app.testing = True
        app.extensions['member_benefits'].campus_protocol.state_dir = self.dfp_dir

        def cleanup():
            app.extensions['platform_manager'].shutdown()
            app.extensions['monthly_coupon_scheduler'].shutdown()
            app.extensions['checkin_scheduler'].shutdown()
            app.extensions['checkin_beans'].shutdown()
            app.extensions['star_day_scheduler'].shutdown()
            app.extensions['lingxi_scheduler'].shutdown()
            app.extensions['net_age_surprise_scheduler'].shutdown()
            if enable_recharge:
                app.extensions['recharge_app'].extensions['scheduler'].stop()
            storage = app.extensions['unified_logins'].storage
            if storage is not None:
                storage.close()

        self.addCleanup(cleanup)
        return app

    def test_full_logout_after_restart_clears_all_six_domains_and_preserves_other_account(self):
        # Phase 1: Populate all 6 persistence domains for accounts A and B.
        app1 = self._new_app(enable_recharge=True)
        store1 = app1.extensions['unified_logins']
        storage1 = store1.storage
        cache1 = app1.extensions['credential_cache']

        phone_b = '19900000002'
        phone_a = '19900000001'
        saved_b = store1.remember(phone_b, 'JSESSIONID=cookie-b', {'provinceCode': '851'}, 'token-b', '保留号')
        saved_a = store1.remember(phone_a, 'JSESSIONID=cookie-a', {'provinceCode': '851'}, 'token-a', '退登号')
        id_a, id_b = saved_a.id, saved_b.id

        # Domain 1: monthly_coupon_data
        storage1.save_monthly_coupon_data({
            'automation': {'enabled': True, 'time': '08:05', 'retry_interval_minutes': 5, 'max_retries': 5},
            'page': {'entry_url': app1.extensions['monthly_coupon_scheduler'].page()['entry_url']},
            'accounts': {
                id_a: {'auto_enabled': True, 'clock': '08:05', 'next_run_at': None, 'last_run_at': None,
                       'message': 'ok-a', 'observation': {}, 'history': []},
                id_b: {'auto_enabled': True, 'clock': '08:05', 'next_run_at': None, 'last_run_at': None,
                       'message': 'ok-b', 'observation': {}, 'history': []},
            },
            'actions': {
                f'{id_a}:direct:202611': {'submitted': True, 'time': '2026-11-27T08:05:00+08:00'},
                f'{id_a}:punch:20261127': {'submitted': True, 'time': '2026-11-27T08:05:01+08:00'},
                f'{id_b}:direct:202611': {'submitted': True, 'time': '2026-11-27T08:05:02+08:00'},
            },
        })

        # Domain 2: partner_logins & checkin_beans (+ migu device)
        storage1.save_activity_data(PARTNER_PROFILE_KEY, {
            f'{id_a}:taobao': {'uid': 'tb-a'},
            f'{id_a}:baidu-map': {'uid': 'bd-a', 'phone_info': {'cuid': 'c', 'sv': '1'}},
            id_a: {'legacy': True},
            f'{id_b}:taobao': {'uid': 'tb-b'},
        })
        storage1.save_activity_data('checkin-bean-tasks', {
            id_a: {'date': '2026-11-27', 'state': 'completed'},
            id_b: {'date': '2026-11-27', 'state': 'completed'},
        })
        storage1.save_activity_data(f'checkin-ai-beans:{id_a}', {'kind': 'claim', 'id': 't1'})
        storage1.save_activity_data(f'checkin-ai-beans:{id_b}', {'kind': 'claim', 'id': 't2'})
        storage1.save_activity_data(f'checkin-migu-device:{id_a}', {'device_id': 'migu-dev-a'})
        storage1.save_activity_data(f'checkin-migu-device:{phone_a}', {'device_id': 'migu-legacy-a'})
        storage1.save_activity_data(f'checkin-migu-device:{id_b}', {'device_id': 'migu-dev-b'})
        for scope in (TAOBAO_SCOPE, BAIDU_SCOPE, MIGU_SCOPE):
            _seed_cache_entry(cache1, scope, id_a, phone_a)
            _seed_cache_entry(cache1, scope, id_b, phone_b)

        # Domain 3: net_age & SurpriseWheel (default UA, custom UA, and legacy token-keyed without account_key)
        surprise_token_a = 'surprise-tok-a-0001'
        surprise_token_b = 'surprise-tok-b-0002'
        _seed_cache_entry(cache1, SURPRISE_SCOPE, id_a, phone_a, headers={'phone': surprise_token_a})
        _seed_cache_entry(cache1, SURPRISE_SCOPE, id_b, phone_b, headers={'phone': surprise_token_b})
        _seed_cache_entry(cache1, COC_SCOPE, id_a, phone_a)
        _seed_cache_entry(cache1, COC_SCOPE, id_b, phone_b)
        storage1.save_activity_data('net-age-submissions', {id_a: {'flow': {'period': '2026-11'}}, id_b: {'flow': {'period': '2026-11'}}})
        storage1.save_activity_data(NET_AGE_AVAILABILITY, {id_a: {'month': '2026-11', 'groups': []}, id_b: {'month': '2026-11', 'groups': []}})
        storage1.save_activity_data(NET_AGE_DEVICE_COOKIES, {id_a: [{'name': 'gdp_user_id', 'value': 'a'}], id_b: [{'name': 'gdp_user_id', 'value': 'b'}]})
        storage1.save_activity_data(SURPRISE_DRAWS_SCOPE, {id_a: {'remaining': 0}, id_b: {'remaining': 1}})
        storage1.save_activity_data(f'net-age-crypto:{id_a}', {'captured_at': '2026-11-27'})
        storage1.save_activity_data(f'net-age-crypto:{id_b}', {'captured_at': '2026-11-27'})

        wheel_scope_a_default = SurpriseWheel.scope_for(id_a, SURPRISE_UA, SURPRISE_ENTRY)
        wheel_scope_a_custom = SurpriseWheel.scope_for(id_a, 'CustomAgent/1.0', SURPRISE_ENTRY)
        wheel_scope_a_legacy_tok = SurpriseWheel.scope_for(surprise_token_a, SURPRISE_UA, SURPRISE_ENTRY)
        wheel_scope_b = SurpriseWheel.scope_for(id_b, SURPRISE_UA, SURPRISE_ENTRY)
        storage1.save_activity_data(wheel_scope_a_default, {'device_token': 'dt-a1', 'history': ['dt-a1'], 'account_key': id_a})
        storage1.save_activity_data(wheel_scope_a_custom, {'device_token': 'dt-a2', 'history': ['dt-a2'], 'account_key': id_a})
        storage1.save_activity_data(wheel_scope_a_legacy_tok, {'device_token': 'dt-a-legacy', 'history': ['dt-a-legacy']})
        storage1.save_activity_data(wheel_scope_b, {'device_token': 'dt-b1', 'history': ['dt-b1'], 'account_key': id_b})

        # Domain 4: coupons/use & coupons/recharge_device (including non-default app_id persisted across restarts)
        storage1.save_coupon_use_data({
            'hash-a-1': {'login_id': id_a, 'coupon_id': 'c1', 'state': 'accepted'},
            'hash-a-2': {'login_id': id_a, 'coupon_id': 'c2', 'state': 'payment_required', 'order_id': 'ord-a'},
            'hash-b-1': {'login_id': id_b, 'coupon_id': 'c3', 'state': 'accepted'},
        })
        storage1.save_activity_data(REMINDERS_SCOPE, {id_a: {'items': {}, 'checked_at': '2026-11-27'}, id_b: {'items': {}, 'checked_at': '2026-11-27'}})
        storage1.save_activity_data(NATIVE_DEVICE_SCOPE, {id_a: {'token': 'm1-a'}, id_b: {'token': 'm1-b'}})
        storage1.save_activity_data(RECHARGE_DEVICE_SCOPE, {id_a: {'token': 'c1-a'}, id_b: {'token': 'c1-b'}})
        storage1.save_activity_data(RECHARGE_DEVICE_SCOPE + ':official-payment-app', {id_a: {'token': 'pay-a'}, id_b: {'token': 'pay-b'}})
        storage1.save_activity_data(RECHARGE_DEVICE_SCOPE + ':sole-a-app', {id_a: {'token': 'sole-a'}})

        # Domain 5: member_benefits & CampusRiskProtocol (DFP_STATE_SCOPE + legacy dfp-<key>.json)
        mb_token_a = '11111111-2222-3333-4444-555555555555'
        mb_token_b = '66666666-7777-8888-9999-aaaaaaaaaaaa'
        _seed_cache_entry(cache1, MEMBER_SESSION_SCOPE, id_a, phone_a, headers={'phone': mb_token_a})
        _seed_cache_entry(cache1, MEMBER_SESSION_SCOPE, id_b, phone_b, headers={'phone': mb_token_b})
        _seed_cache_entry(cache1, SUIXIN_SCOPE, id_a, phone_a)
        _seed_cache_entry(cache1, STARBUCKS_CLAIM_SCOPE, id_a, phone_a)
        storage1.save_activity_data(MEMBER_AVAILABILITY, {id_a: {'period': '2026-11'}, id_b: {'period': '2026-11'}})
        storage1.save_activity_data(STARBUCKS_CLAIMS, {id_a: {'period': '2026-11', 'state': 'claimed'}, id_b: {'period': '2026-11', 'state': 'claimed'}})
        storage1.save_activity_data(CAMPUS_CLAIMS, {f'{id_a}:1055': {'period': '2026-11', 'state': 'claimed'}, f'{id_b}:1055': {'period': '2026-11', 'state': 'claimed'}})
        storage1.save_activity_data(DISCOUNT_CLAIMS, {f'{id_a}:1:10': {'period': '2026-11', 'state': 'claimed'}, f'{id_b}:1:10': {'period': '2026-11', 'state': 'claimed'}})
        storage1.save_activity_data(SUIXIN_CLAIMS, {f'{id_a}|prod': {'period': '2026-11', 'offer_id': '1'}, f'{id_b}|prod': {'period': '2026-11', 'offer_id': '2'}})
        dfp_key_a = CampusRiskProtocol.account_key(id_a)
        dfp_key_a_tok = CampusRiskProtocol.account_key(mb_token_a)
        dfp_key_b = CampusRiskProtocol.account_key(id_b)
        storage1.save_activity_data(DFP_STATE_SCOPE, {
            dfp_key_a: {'cache': 'dfp-a'},
            dfp_key_a_tok: {'cache': 'dfp-a-legacy'},
            dfp_key_b: {'cache': 'dfp-b'},
        })
        legacy_dfp_a = self.dfp_dir / f'dfp-{dfp_key_a}.json'
        legacy_dfp_b = self.dfp_dir / f'dfp-{dfp_key_b}.json'
        legacy_dfp_a.write_text(json.dumps({'cache': 'legacy-a'}), encoding='utf-8')
        legacy_dfp_b.write_text(json.dumps({'cache': 'legacy-b'}), encoding='utf-8')

        # Domain 6: recharge (wednesday-recharge-{dfp-state,const-id}, wed-checkin, activity_accounts, schedules.json)
        rech_key_a = device_account_key(phone_a)
        rech_key_b = device_account_key(phone_b)
        storage1.save_activity_data(DEVICE_STATE_SCOPE, {rech_key_a: {'dfp': 'a'}, rech_key_b: {'dfp': 'b'}})
        storage1.save_activity_data(DEVICE_TOKEN_SCOPE, {rech_key_a: 'a' * 40, rech_key_b: 'b' * 40})
        storage1.save_activity_data('wed-checkin', {
            'settings': {'enabled': True, 'time': '00:01'},
            'records': {id_a: {'state': 'ready'}, id_b: {'state': 'ready'}},
        })
        _seed_cache_entry(cache1, 'wed-recharge', id_a, phone_a)
        _seed_cache_entry(cache1, 'wed-recharge', id_b, phone_b)

        # Bind B to 'default' and A to a non-'default' UUID activity_accounts row with managed jobs.
        recharge_sched1 = app1.extensions['recharge_app'].extensions['scheduler']
        recharge_sched1.sync_automatic()
        recharge_mgr1 = app1.extensions['recharge_app'].extensions['accounts']
        acct_b = next(acc for acc in recharge_mgr1.accounts.values() if acc.pool_login_id == id_b)
        acct_a = next(acc for acc in recharge_mgr1.accounts.values() if acc.pool_login_id == id_a)
        self.assertEqual(acct_b.id, 'default')
        self.assertNotEqual(acct_a.id, 'default')
        self.assertIn(acct_a.id, recharge_sched1.jobs)
        self.assertIn(acct_b.id, recharge_sched1.jobs)

        # Phase 2: Simulate cold process restart!
        app1.extensions['platform_manager'].shutdown()
        app1.extensions['recharge_app'].extensions['scheduler'].stop()
        storage1.close()
        surprise_protocol._states.clear()
        surprise_protocol._storage_states.clear()

        app2 = self._new_app(enable_recharge=True)
        storage2 = app2.extensions['unified_logins'].storage
        cache2 = app2.extensions['credential_cache']
        monthly2 = app2.extensions['monthly_coupon_scheduler']
        recharge_mgr2 = app2.extensions['recharge_app'].extensions['accounts']
        recharge_sched2 = app2.extensions['recharge_app'].extensions['scheduler']

        # Confirm cold restart state: app_material is None, RechargeDevices._apps is empty!
        cold_acct_a = next(acc for acc in recharge_mgr2.accounts.values() if acc.pool_login_id == id_a)
        self.assertIsNone(cold_acct_a.client.app_material)
        self.assertEqual(app2.extensions['coupon_uses'].recharge_devices.legacy._apps, {})

        # Also seed in-memory monthly_coupon markers, SurpriseWheel memory, CredentialCache memory, and drama share_locks.
        monthly2.checked[id_a] = datetime(2026, 11, 27, 8, 5, tzinfo=SHANGHAI)
        monthly2.checked[id_b] = datetime(2026, 11, 27, 8, 5, tzinfo=SHANGHAI)
        monthly2.execute_after_refresh.add(id_a)
        monthly2.refresh_after_run.add(id_a)
        SurpriseWheel(surprise_token_a, SURPRISE_UA, SURPRISE_ENTRY, storage=storage2, account_key=id_a)
        SurpriseWheel(surprise_token_b, SURPRISE_UA, SURPRISE_ENTRY, storage=storage2, account_key=id_b)
        cache2.peek(SURPRISE_SCOPE, {'id': id_a, 'phone': phone_a})
        cache2.peek(MEMBER_SESSION_SCOPE, {'id': id_a, 'phone': phone_a})
        cache2.peek(COC_SCOPE, {'id': id_a, 'phone': phone_a})
        cache2.peek(COC_SCOPE, {'id': id_b, 'phone': phone_b})
        drama_entry = app2.extensions['platform_manager'].platforms.get('sunday-drama')
        if drama_entry and drama_entry['controller'] is not None:
            drama_sched = drama_entry['controller'].scheduler
            drama_sched.share_locks[id_a] = RLock()
            drama_sched.share_locks[id_b] = RLock()

        # Phase 3: Execute full logout for account A!
        client2 = app2.test_client()
        resp = client2.post('/api/logins/logout', json={'id': id_a})
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))

        # Phase 4: Assert ZERO leftover data for A across ALL 6 domains, SQLite tables, files, and memory!
        # Account sessions & activity_accounts
        remaining_sessions = storage2.load()
        self.assertEqual([item['id'] for item in remaining_sessions], [id_b])
        remaining_activity_accounts = storage2.load_accounts()
        self.assertEqual([row['id'] for row in remaining_activity_accounts], ['default'])
        self.assertEqual(remaining_activity_accounts[0]['pool_login_id'], id_b)
        self.assertNotIn(cold_acct_a.id, recharge_mgr2.accounts)
        self.assertNotIn(cold_acct_a.id, recharge_sched2.jobs)
        self.assertIn('default', recharge_sched2.jobs)

        # Domain 1: monthly_coupon_data + in-memory markers
        mc_data = storage2.load_monthly_coupon_data()
        self.assertNotIn(id_a, mc_data['accounts'])
        self.assertIn(id_b, mc_data['accounts'])
        self.assertFalse(any(k.startswith(f'{id_a}:') for k in mc_data['actions']))
        self.assertIn(f'{id_b}:direct:202611', mc_data['actions'])
        self.assertNotIn(id_a, monthly2.checked)
        self.assertIn(id_b, monthly2.checked)
        self.assertNotIn(id_a, monthly2.execute_after_refresh)
        self.assertNotIn(id_a, monthly2.refresh_after_run)

        # Domain 2: partner_logins & checkin_beans (+ migu device)
        profiles = storage2.load_activity_data(PARTNER_PROFILE_KEY)
        self.assertFalse(any(k == id_a or k.startswith(f'{id_a}:') for k in profiles))
        self.assertIn(f'{id_b}:taobao', profiles)
        self.assertNotIn(id_a, storage2.load_activity_data('checkin-bean-tasks'))
        self.assertIn(id_b, storage2.load_activity_data('checkin-bean-tasks'))
        self.assertIsNone(storage2.load_activity_data(f'checkin-ai-beans:{id_a}'))
        self.assertIsNotNone(storage2.load_activity_data(f'checkin-ai-beans:{id_b}'))
        self.assertIsNone(storage2.load_activity_data(f'checkin-migu-device:{id_a}'))
        self.assertIsNone(storage2.load_activity_data(f'checkin-migu-device:{phone_a}'))
        self.assertIsNotNone(storage2.load_activity_data(f'checkin-migu-device:{id_b}'))

        # Domain 3: net_age & SurpriseWheel (SQLite + in-memory buckets)
        for key in ('net-age-submissions', NET_AGE_AVAILABILITY, NET_AGE_DEVICE_COOKIES, SURPRISE_DRAWS_SCOPE):
            self.assertNotIn(id_a, storage2.load_activity_data(key), key)
            self.assertIn(id_b, storage2.load_activity_data(key), key)
        self.assertIsNone(storage2.load_activity_data(f'net-age-crypto:{id_a}'))
        self.assertIsNotNone(storage2.load_activity_data(f'net-age-crypto:{id_b}'))
        for wheel_scope in (wheel_scope_a_default, wheel_scope_a_custom, wheel_scope_a_legacy_tok):
            self.assertIsNone(storage2.load_activity_data(wheel_scope), wheel_scope)
        self.assertIsNotNone(storage2.load_activity_data(wheel_scope_b))
        mem_bucket = surprise_protocol._storage_states.get(storage2, {})
        self.assertNotIn(wheel_scope_a_default, mem_bucket)
        self.assertIn(wheel_scope_b, mem_bucket)

        # Domain 4: coupon_use_data & coupon-recharge-device*
        coupon_data = storage2.load_coupon_use_data()
        self.assertFalse(any(r.get('login_id') == id_a for r in coupon_data.values()))
        self.assertEqual(list(coupon_data.keys()), ['hash-b-1'])
        for key in (REMINDERS_SCOPE, NATIVE_DEVICE_SCOPE, RECHARGE_DEVICE_SCOPE,
                    RECHARGE_DEVICE_SCOPE + ':official-payment-app'):
            self.assertNotIn(id_a, storage2.load_activity_data(key), key)
            self.assertIn(id_b, storage2.load_activity_data(key), key)
        self.assertIsNone(storage2.load_activity_data(RECHARGE_DEVICE_SCOPE + ':sole-a-app'))

        # Domain 5: member_benefits & CampusRiskProtocol
        for key in (MEMBER_AVAILABILITY, STARBUCKS_CLAIMS, CAMPUS_CLAIMS, DISCOUNT_CLAIMS, SUIXIN_CLAIMS):
            data = storage2.load_activity_data(key)
            self.assertFalse(any(k == id_a or k.startswith((id_a + ':', id_a + '|')) for k in data), key)
            self.assertTrue(any(k == id_b or k.startswith((id_b + ':', id_b + '|')) for k in data), key)
        dfp_states = storage2.load_activity_data(DFP_STATE_SCOPE)
        self.assertNotIn(dfp_key_a, dfp_states)
        self.assertNotIn(dfp_key_a_tok, dfp_states)
        self.assertIn(dfp_key_b, dfp_states)
        self.assertFalse(legacy_dfp_a.exists())
        self.assertTrue(legacy_dfp_b.exists())

        # Domain 6: recharge device state & continuous checkin
        self.assertNotIn(rech_key_a, storage2.load_activity_data(DEVICE_STATE_SCOPE))
        self.assertIn(rech_key_b, storage2.load_activity_data(DEVICE_STATE_SCOPE))
        self.assertNotIn(rech_key_a, storage2.load_activity_data(DEVICE_TOKEN_SCOPE))
        self.assertIn(rech_key_b, storage2.load_activity_data(DEVICE_TOKEN_SCOPE))
        wed_checkin = storage2.load_activity_data('wed-checkin')
        self.assertNotIn(id_a, wed_checkin['records'])
        self.assertIn(id_b, wed_checkin['records'])

        # Credential sessions (SQLite) & CredentialCache (memory)
        with closing(sqlite3.connect(self.db_path)) as conn:
            a_creds = conn.execute('SELECT scope FROM credential_sessions WHERE login_id=?', (id_a,)).fetchall()
            b_creds = conn.execute('SELECT scope FROM credential_sessions WHERE login_id=?', (id_b,)).fetchall()
        self.assertEqual(a_creds, [])
        self.assertTrue(b_creds)
        with cache2.lock:
            self.assertFalse(any(login_id == id_a for _, login_id in cache2.entries))
            self.assertTrue(any(login_id == id_b for _, login_id in cache2.entries))

        # Sunday drama share_locks cleanup
        if drama_entry and drama_entry['controller'] is not None:
            drama_sched = drama_entry['controller'].scheduler
            self.assertNotIn(id_a, drama_sched.share_locks)
            self.assertIn(id_b, drama_sched.share_locks)

        # Now log out account B (on 'default') and assert 'default' is unbound cleanly with managed job removed.
        resp_b = client2.post('/api/logins/logout', json={'id': id_b})
        self.assertEqual(resp_b.status_code, 200, resp_b.get_json())
        final_accounts = storage2.load_accounts()
        self.assertEqual(len(final_accounts), 1)
        self.assertEqual(final_accounts[0]['id'], 'default')
        self.assertEqual(final_accounts[0]['pool_login_id'], '')
        self.assertEqual(final_accounts[0]['phone_masked'], '')
        self.assertEqual(final_accounts[0]['name'], '账号 1')
        self.assertEqual(recharge_sched2.jobs, {})

    def test_logout_with_enable_recharge_false_still_cleans_recharge_device_state(self):
        app = self._new_app(enable_recharge=False)
        store = app.extensions['unified_logins']
        storage = store.storage
        phone = '19900000088'
        saved = store.remember(phone, 'JSESSIONID=c88', {}, 'tok-88', '无充值测试')
        key = device_account_key(phone)
        storage.save_activity_data(DEVICE_STATE_SCOPE, {key: {'dfp': '88'}})
        storage.save_activity_data(DEVICE_TOKEN_SCOPE, {key: '8' * 40})

        resp = app.test_client().post('/api/logins/logout', json={'id': saved.id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(storage.load_activity_data(DEVICE_STATE_SCOPE), {})
        self.assertEqual(storage.load_activity_data(DEVICE_TOKEN_SCOPE), {})

    def test_forget_device_state_handles_masked_and_login_id_keys(self):
        storage = DatabaseLoginStorage(
            self.root / 'direct.sqlite3',
            protect=lambda v: b'p:' + v,
            unprotect=lambda v: v.removeprefix(b'p:'),
        )
        self.addCleanup(storage.close)
        phone = '19900000077'
        login_id = 'login-77'
        k_phone = device_account_key(phone)
        k_masked = device_account_key('199****0077')
        k_login = device_account_key(login_id)
        k_keep = device_account_key('19900000099')
        storage.save_activity_data(DEVICE_STATE_SCOPE, {
            k_phone: {'a': 1}, k_masked: {'a': 2}, k_login: {'a': 3}, k_keep: {'keep': True},
        })
        storage.save_activity_data(DEVICE_TOKEN_SCOPE, {
            k_phone: '1' * 40, k_masked: '2' * 40, k_login: '3' * 40, k_keep: '9' * 40,
        })
        forget_device_state(storage, phone, login_id=login_id)
        self.assertEqual(storage.load_activity_data(DEVICE_STATE_SCOPE), {k_keep: {'keep': True}})
        self.assertEqual(storage.load_activity_data(DEVICE_TOKEN_SCOPE), {k_keep: '9' * 40})


class PermanentActivityDeleteCleanupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db_path = self.root / 'state.sqlite3'
        self.storage = DatabaseLoginStorage(
            self.db_path,
            protect=lambda value: b'enc:' + value,
            unprotect=lambda value: value.removeprefix(b'enc:'),
        )
        self.addCleanup(self.storage.close)

    def _seed_wechat_and_drama_and_shared(self, host_cache, login_id, phone):
        # wechat-checkin state & credentials
        self.storage.save_activity_data('wechat-checkin', {'accounts': {'wx-1': {'done': True}}})
        self.storage.save_activity_data(WECHAT_ACCOUNTS_KEY, {'wx-1': {'id': 'wx-1', 'phone': phone, 'label': 'wx'}})
        _seed_cache_entry(host_cache, WECHAT_SCOPE, 'wx-1', phone)

        # sunday-drama state & credentials (both direct & package-scoped keys)
        self.storage.save_activity_data(DRAMA_SCOPE, {'observations': {login_id: {'ok': True}}})
        self.storage.save_activity_data('activity-plugin:' + DRAMA_SCOPE, {'observations': {login_id: {'pkg': True}}})
        _seed_cache_entry(host_cache, DRAMA_SCOPE, login_id, phone)
        _seed_cache_entry(host_cache, GIFT_SCOPE, login_id, phone)
        self.storage.save_credentials('activity-plugin:sunday-drama:extra', login_id, {'phone': phone, 'extra': True})

        # Shared scopes that MUST NOT be deleted
        _seed_cache_entry(host_cache, COC_SCOPE, login_id, phone)
        _seed_cache_entry(host_cache, 'checkin:cmlive', login_id, phone)

    def _assert_all_cleaned_and_shared_preserved(self, host_cache, login_id, phone):
        # wechat-checkin 100% gone
        self.assertIsNone(self.storage.load_activity_data('wechat-checkin'))
        self.assertIsNone(self.storage.load_activity_data(WECHAT_ACCOUNTS_KEY))
        self.assertIsNone(self.storage.load_credentials(WECHAT_SCOPE, 'wx-1'))

        # sunday-drama 100% gone
        self.assertIsNone(self.storage.load_activity_data(DRAMA_SCOPE))
        self.assertIsNone(self.storage.load_activity_data('activity-plugin:' + DRAMA_SCOPE))
        self.assertIsNone(self.storage.load_credentials(DRAMA_SCOPE, login_id))
        self.assertIsNone(self.storage.load_credentials(GIFT_SCOPE, login_id))
        self.assertIsNone(self.storage.load_credentials('activity-plugin:sunday-drama:extra', login_id))

        # In-memory host CredentialCache entries gone for deleted scopes
        with host_cache.lock:
            self.assertNotIn((WECHAT_SCOPE, 'wx-1'), host_cache.entries)
            self.assertNotIn((DRAMA_SCOPE, login_id), host_cache.entries)
            self.assertNotIn((GIFT_SCOPE, login_id), host_cache.entries)
            # Shared COC_SCOPE & checkin:cmlive 100% intact in memory and SQLite!
            self.assertIn((COC_SCOPE, login_id), host_cache.entries)
            self.assertIn(('checkin:cmlive', login_id), host_cache.entries)
        self.assertIsNotNone(self.storage.load_credentials(COC_SCOPE, login_id))
        self.assertIsNotNone(self.storage.load_credentials('checkin:cmlive', login_id))
        self.assertIsNotNone(host_cache.load(COC_SCOPE, {'id': login_id, 'phone': phone}))

    def test_loaded_delete_wechat_and_sunday_drama_cleans_db_and_memory_and_preserves_coc_scope(self):
        saved_modules = {
            name: mod for name, mod in sys.modules.items()
            if name == 'activities.wechat_checkin' or name.startswith('activities.wechat_checkin.')
            or name == 'activities.sunday_drama' or name.startswith('activities.sunday_drama.')
        }

        def restore_modules():
            for name, mod in saved_modules.items():
                sys.modules[name] = mod

        self.addCleanup(restore_modules)

        app = create_app(database_path=self.db_path)
        app.testing = True
        manager = app.extensions['platform_manager']
        self.addCleanup(manager.shutdown)
        self.addCleanup(app.extensions['unified_logins'].storage.close)
        # Re-open handles against the app's storage instance.
        self.storage.close()
        self.storage = app.extensions['unified_logins'].storage
        host_cache = app.extensions['credential_cache']
        login_id, phone = 'acc-loaded-1', '19900000101'

        self._seed_wechat_and_drama_and_shared(host_cache, login_id, phone)
        wechat_ctrl = manager.platforms['wechat-checkin']['controller']
        _seed_cache_entry(wechat_ctrl.cache, WECHAT_SCOPE, 'wx-1', phone)

        # Protect source tree (workspace repo has .git, so built-in files won't be deleted on disk).
        self.assertEqual(manager.platforms['wechat-checkin']['state'], 'running')
        self.assertEqual(manager.platforms['sunday-drama']['state'], 'running')

        manager.delete('wechat-checkin')
        manager.delete('sunday-drama')

        self._assert_all_cleaned_and_shared_preserved(host_cache, login_id, phone)
        with wechat_ctrl.cache.lock:
            self.assertNotIn((WECHAT_SCOPE, 'wx-1'), wechat_ctrl.cache.entries)
        self.assertEqual(wechat_ctrl.phones, {})

    def test_pending_unloaded_delete_wechat_and_sunday_drama_cleans_db_and_memory_and_preserves_coc_scope(self):
        activities_root = self.root / 'empty-activities'
        activities_root.mkdir()
        pkg_root = self.root / 'packages'
        pkg_root.mkdir()

        app = Flask('pending-delete-test', template_folder=str(ROOT / 'templates'))
        host_cache = CredentialCache(self.storage)
        app.extensions['credential_cache'] = host_cache

        manager = PlatformManager(
            app,
            root_dir=activities_root,
            package_dir=pkg_root,
            storage=self.storage,
            credentials=lambda _id: None,
            accounts=lambda: [],
        )
        self.addCleanup(manager.shutdown)

        # Register pending (unloaded) releases for wechat-checkin and sunday-drama (controller is None!).
        for platform_id, folder_name, home, nav in (
            ('wechat-checkin', 'wechat_checkin', '/checkin/wechat', 'checkin'),
            ('sunday-drama', 'sunday_drama', '/sunday-drama', 'main'),
        ):
            folder = pkg_root / platform_id / '1.0.1' / folder_name
            folder.mkdir(parents=True)
            manifest = SimpleNamespace(
                id=platform_id, title=platform_id, home=home, navigation=nav,
                temporary=platform_id == 'sunday-drama', folder=folder,
                version='1.0.1', version_key=(1, 0, 1),
            )
            manager.releases[platform_id] = [manifest]

        self.assertNotIn('wechat-checkin', manager.platforms)
        self.assertNotIn('sunday-drama', manager.platforms)

        login_id, phone = 'acc-pending-1', '19900000102'
        self._seed_wechat_and_drama_and_shared(host_cache, login_id, phone)

        manager.delete('wechat-checkin')
        manager.delete('sunday-drama')

        self._assert_all_cleaned_and_shared_preserved(host_cache, login_id, phone)

    def test_declarative_plugin_cleanup_attributes_and_coc_scope_protection(self):
        activities_root = self.root / 'custom-activities'
        activities_root.mkdir()
        folder = activities_root / 'custom_act'
        folder.mkdir()
        (folder / 'manifest.json').write_text(json.dumps({
            'id': 'custom-act', 'title': '自定义活动', 'home': '/custom-act',
            'module': 'activities.custom_act.plugin', 'temporary': True,
        }), encoding='utf-8')
        (folder / 'plugin.py').write_text('# stub', encoding='utf-8')

        app = Flask('custom-delete-test', template_folder=str(ROOT / 'templates'))
        host_cache = CredentialCache(self.storage)
        app.extensions['credential_cache'] = host_cache

        class CustomController:
            cleanup_storage_keys = ('custom-act-extra',)
            cleanup_storage_prefixes = ('custom-act:item:',)
            # Even if a plugin mistakenly lists COC_SCOPE, PlatformManager must protect it!
            cleanup_credential_scopes = ('custom-act:realm', COC_SCOPE)

            def __init__(self):
                self.deleted = False
                self.scheduler = SimpleNamespace(start=lambda: None)

            def metadata(self):
                return {'active': True, 'ended': False}

            def busy_login(self, login_id):
                return False

            def forget(self, login_id):
                return None

            def stop(self, wait=True):
                return None

        module = SimpleNamespace(register=lambda *args: CustomController())
        with patch('workspace.platform_manager.import_module', return_value=module):
            manager = PlatformManager(
                app,
                root_dir=activities_root,
                storage=self.storage,
                credentials=lambda _id: None,
                accounts=lambda: [],
            )
        self.addCleanup(manager.shutdown)

        login_id, phone = 'acc-custom-1', '19900000103'
        self.storage.save_activity_data('custom-act', {'main': 1})
        self.storage.save_activity_data('custom-act-extra', {'extra': 2})
        self.storage.save_activity_data('custom-act:item:1', {'i': 1})
        self.storage.save_activity_data('custom-act:item:2', {'i': 2})
        self.storage.save_activity_data('unrelated-keep', {'keep': True})
        _seed_cache_entry(host_cache, 'custom-act:realm', login_id, phone)
        _seed_cache_entry(host_cache, 'custom-act', login_id, phone)
        _seed_cache_entry(host_cache, COC_SCOPE, login_id, phone)

        manager.delete('custom-act')

        for gone in ('custom-act', 'custom-act-extra', 'custom-act:item:1', 'custom-act:item:2'):
            self.assertIsNone(self.storage.load_activity_data(gone), gone)
        self.assertEqual(self.storage.load_activity_data('unrelated-keep'), {'keep': True})
        self.assertIsNone(self.storage.load_credentials('custom-act:realm', login_id))
        self.assertIsNone(self.storage.load_credentials('custom-act', login_id))
        with host_cache.lock:
            self.assertNotIn(('custom-act:realm', login_id), host_cache.entries)
            self.assertNotIn(('custom-act', login_id), host_cache.entries)
            self.assertIn((COC_SCOPE, login_id), host_cache.entries)
        self.assertIsNotNone(self.storage.load_credentials(COC_SCOPE, login_id))

    def test_sunday_drama_scheduler_forget_pops_share_lock_only_for_target_account(self):
        scheduler = DramaScheduler(lambda: [], lambda _id: Mock(), lambda _id: Mock(), self.storage)
        self.addCleanup(scheduler.shutdown)
        scheduler.share_locks['acc-1'] = RLock()
        scheduler.share_locks['acc-2'] = RLock()
        scheduler.data['observations']['acc-1'] = {'ok': True}
        scheduler.data['observations']['acc-2'] = {'ok': True}

        scheduler.forget('acc-1')

        self.assertNotIn('acc-1', scheduler.share_locks)
        self.assertIn('acc-2', scheduler.share_locks)
        self.assertNotIn('acc-1', scheduler.data['observations'])
        self.assertIn('acc-2', scheduler.data['observations'])

    def test_delete_seven_day_clears_activity_data_but_preserves_shared_coc_scope(self):
        activities_root = self.root / 'seven-day-root'
        activities_root.mkdir()
        pkg_root = self.root / 'seven-day-pkgs'
        pkg_root.mkdir()
        app = Flask('seven-day-delete-test', template_folder=str(ROOT / 'templates'))
        host_cache = CredentialCache(self.storage)
        app.extensions['credential_cache'] = host_cache

        manager = PlatformManager(
            app,
            root_dir=activities_root,
            package_dir=pkg_root,
            storage=self.storage,
            credentials=lambda _id: None,
            accounts=lambda: [],
        )
        self.addCleanup(manager.shutdown)

        folder = pkg_root / 'seven-day' / '1.0.0' / 'seven_day'
        folder.mkdir(parents=True)
        manager.releases['seven-day'] = [SimpleNamespace(
            id='seven-day', title='7日活动', home='/seven-day', navigation='main',
            temporary=True, folder=folder, version='1.0.0', version_key=(1, 0, 0),
        )]

        login_id, phone = 'acc-coc-1', '19900000104'
        self.storage.save_activity_data('seven-day', {'records': {login_id: {'day': 1}}})
        _seed_cache_entry(host_cache, COC_SCOPE, login_id, phone)

        manager.delete('seven-day')

        self.assertIsNone(self.storage.load_activity_data('seven-day'))
        self.assertIsNotNone(self.storage.load_credentials(COC_SCOPE, login_id))
        with host_cache.lock:
            self.assertIn((COC_SCOPE, login_id), host_cache.entries)


class EdgeCaseProtectionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / 'edge.sqlite3'
        self.storage = DatabaseLoginStorage(
            self.db_path,
            protect=lambda value: b'enc:' + value,
            unprotect=lambda value: value.removeprefix(b'enc:'),
        )
        self.addCleanup(self.storage.close)
        surprise_protocol._states.clear()
        surprise_protocol._storage_states.clear()
        self.addCleanup(surprise_protocol._states.clear)
        self.addCleanup(surprise_protocol._storage_states.clear)

    def test_surprise_wheel_forget_clears_memory_only_states_without_storage(self):
        wheel_a = SurpriseWheel('tok-a', SURPRISE_UA, SURPRISE_ENTRY, storage=None, account_key='acc-a')
        wheel_b = SurpriseWheel('tok-b', SURPRISE_UA, SURPRISE_ENTRY, storage=None, account_key='acc-b')
        wheel_a._state.token = 'dev-a'
        wheel_a._state.history.append('dev-a')
        wheel_b._state.token = 'dev-b'
        wheel_b._state.history.append('dev-b')

        SurpriseWheel.forget(None, 'acc-a')

        self.assertNotIn(wheel_a.scope, surprise_protocol._states)
        self.assertEqual(wheel_a._state.token, '')
        self.assertEqual(wheel_a._state.history, [])
        self.assertIn(wheel_b.scope, surprise_protocol._states)
        self.assertEqual(wheel_b._state.token, 'dev-b')

    def test_forget_respects_load_error_without_overwriting_corrupted_rows(self):
        from features.checkin.partner_logins import PartnerLogins
        from features.coupons.use import CouponUseManager
        from features.member_benefits.service import MemberBenefits
        from features.monthly_coupon.scheduler import MonthlyCouponScheduler, MonthlyTaskError

        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute('INSERT OR REPLACE INTO monthly_coupon_data(id,payload) VALUES(1,?)', (b'corrupt-mc',))
            conn.execute('INSERT OR REPLACE INTO coupon_use_data(id,payload) VALUES(1,?)', (b'corrupt-cu',))
            conn.execute('INSERT OR REPLACE INTO activity_state(platform_id,payload) VALUES(?,?)',
                         (PARTNER_PROFILE_KEY, b'corrupt-pl'))
            conn.execute('INSERT OR REPLACE INTO activity_state(platform_id,payload) VALUES(?,?)',
                         (STARBUCKS_CLAIMS, b'corrupt-mb'))

        mc = MonthlyCouponScheduler(lambda _id: None, lambda: [], lambda *_a, **_kw: None, storage=self.storage)
        self.addCleanup(mc.shutdown)
        with self.assertRaises(MonthlyTaskError) as mc_err:
            mc.forget('acc-1')
        self.assertEqual(mc_err.exception.status, 503)

        cu = CouponUseManager(lambda _id: None, storage=self.storage)
        with self.assertRaises(LoginStorageError):
            cu.forget('acc-1')

        pl = PartnerLogins(lambda: [], lambda _id: None, CredentialCache(self.storage), SimpleNamespace(login_maintenance=None))
        with self.assertRaises(LoginStorageError):
            pl.forget('acc-1')

        mb = MemberBenefits(lambda _id: None, CredentialCache(self.storage))
        with self.assertRaises(LoginStorageError):
            mb.forget('acc-1')

        with closing(sqlite3.connect(self.db_path)) as conn:
            self.assertEqual(conn.execute('SELECT payload FROM monthly_coupon_data WHERE id=1').fetchone()[0], b'corrupt-mc')
            self.assertEqual(conn.execute('SELECT payload FROM coupon_use_data WHERE id=1').fetchone()[0], b'corrupt-cu')
            self.assertEqual(conn.execute('SELECT payload FROM activity_state WHERE platform_id=?', (PARTNER_PROFILE_KEY,)).fetchone()[0], b'corrupt-pl')
            self.assertEqual(conn.execute('SELECT payload FROM activity_state WHERE platform_id=?', (STARBUCKS_CLAIMS,)).fetchone()[0], b'corrupt-mb')


if __name__ == '__main__':
    unittest.main()
