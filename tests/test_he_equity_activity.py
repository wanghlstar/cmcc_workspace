import unittest
from datetime import datetime, timezone, timedelta

from activities.he_equity.client import (HeEquityClient, find_target_prize, normalize_prize_status,
                                         parse_cookie_lines)
from activities.he_equity.scheduler import HeEquityError, HeEquityScheduler

SHANGHAI = timezone(timedelta(hours=8))
WEDNESDAY = datetime(2026, 12, 2, 10, 0, 5, tzinfo=SHANGHAI)
COOKIE = 'USERID=13800138000; SESSIONTKEN=tok; SmsNoPwdLoginCookie=sms'
ACCOUNT_ID = 'a' * 32
ACCOUNT = {'id': ACCOUNT_ID, 'name': '主号', 'phone_masked': '138****8000', 'status': 'active'}
PRIZES = {
    'isEvaluator': True,
    'isOpen': True,
    'isYG': False,
    'session': 2,
    'level': '2',
    'level2Prizes': {
        'prizes': [
            {'F_ID': 'p5', 'F_NAME': '5元话费券', 'btn_state': '0'},
            {'F_ID': 'p10', 'F_NAME': '10元话费券', 'btn_state': '1'},
        ],
    },
}


class FakeResponse:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload
        self.text = ''

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {}

    def post(self, url, data=None, timeout=None, headers=None):
        interface = (headers or {}).get('lc-act-ifs', '')
        self.calls.append((interface, data))
        payload = self.routes.get(interface)
        if payload is None:
            raise AssertionError('unexpected interface: ' + interface)
        return FakeResponse(payload)


def ok(result=None, **extra):
    return {'success': True, 'resultObj': result or {}, **extra}


class ClientTests(unittest.TestCase):
    def build(self, routes):
        session = FakeSession(routes)
        client = HeEquityClient('13800138000', 'tok', 'sms', session_factory=lambda: session,
                                sleep=lambda _seconds: None, single_id='fixed')
        return client, session

    def test_cookie_parser_accepts_any_field_order_and_reports_bad_lines(self):
        accounts, errors = parse_cookie_lines(
            'SmsNoPwdLoginCookie=sms; USERID=13800138000; SESSIONTKEN=tok\n'
            'USERID=13900139000; SESSIONTKEN=only\n'
        )
        self.assertEqual(accounts[0]['phone'], '13800138000')
        self.assertEqual(errors, [(2, ['sms_cookie'])])

    def test_prize_lookup_prefers_the_level_group_and_reads_button_state(self):
        target = find_target_prize(PRIZES, '2', 10)
        self.assertEqual(target['F_ID'], 'p10')
        self.assertEqual(normalize_prize_status(target)[0], 'available')
        self.assertEqual(normalize_prize_status({'btn_state': '5'})[0], 'claimed')
        self.assertEqual(normalize_prize_status({'btn_state': '2'})[0], 'soldout')

    def test_login_then_pageinit_then_claim_returns_success(self):
        client, session = self.build({
            'SSOLogin_isLogin': ok(),
            'loginUtil_loginMobile': ok({'encodeMobile': 'x'}),
            'act2114_pageInit': ok(PRIZES),
            'act2114_lotteryDraw': ok({'F_NAME': '10元话费券'}),
        })
        result = client.run()
        self.assertEqual(result['state'], 'success')
        self.assertIn('10元话费券', result['message'])
        self.assertEqual([call[0] for call in session.calls],
                         ['SSOLogin_isLogin', 'loginUtil_loginMobile', 'act2114_pageInit',
                          'act2114_lotteryDraw'])
        self.assertEqual(session.calls[1][1]['isCommon'], '1')
        self.assertEqual(session.calls[-1][1]['code'], 'p10')

    def test_claimed_prize_is_not_submitted_again(self):
        prizes = {'isEvaluator': True, 'isOpen': True, 'level': '2',
                  'level2Prizes': {'prizes': [{'F_ID': 'p10', 'F_NAME': '10元话费券', 'btn_state': '0'}]}}
        client, session = self.build({
            'SSOLogin_isLogin': ok(),
            'loginUtil_loginMobile': ok({}),
            'act2114_pageInit': ok(prizes),
        })
        result = client.run()
        self.assertEqual(result['state'], 'claimed')
        self.assertNotIn('act2114_lotteryDraw', [call[0] for call in session.calls])

    def test_sold_out_prize_still_tries_once_like_the_script(self):
        prizes = {'isEvaluator': True, 'isOpen': True, 'level': '2',
                  'level2Prizes': {'prizes': [{'F_ID': 'p10', 'F_NAME': '10元话费券', 'btn_state': '2'}]}}
        client, session = self.build({
            'SSOLogin_isLogin': ok(),
            'loginUtil_loginMobile': ok({}),
            'act2114_pageInit': ok(prizes),
            'act2114_lotteryDraw': {'success': False, 'errorCode': '211406', 'resultMsg': '已领完'},
        })
        result = client.run()
        self.assertEqual(result['state'], 'soldout')
        self.assertIn('act2114_lotteryDraw', [call[0] for call in session.calls])

    def test_expired_cookie_is_surfaced_without_a_retry(self):
        client, session = self.build({
            'SSOLogin_isLogin': {'success': False, 'errorCode': '-900062'},
        })
        result = client.run()
        self.assertEqual(result['state'], 'login_required')
        self.assertEqual(len(session.calls), 1)

    def test_claim_busy_is_retried(self):
        client, session = self.build({
            'SSOLogin_isLogin': ok(),
            'loginUtil_loginMobile': ok({}),
            'act2114_pageInit': ok(PRIZES),
            'act2114_lotteryDraw': {'success': False, 'errorCode': '211407'},
        })
        # A permanently busy code retries CLAIM_RETRY times and then fails.
        result = client.run()
        self.assertEqual(result['state'], 'failed')
        draws = [call for call in session.calls if call[0] == 'act2114_lotteryDraw']
        self.assertEqual(len(draws), 3)


class FakeClient:
    def __init__(self, states):
        self.states, self.calls = list(states), []

    def run(self):
        self.calls.append('run')
        return self.states.pop(0) if self.states else {'state': 'failed', 'message': 'no more'}

    def prepare(self):
        self.calls.append('prepare')
        return {'ready': True, 'code': 'p10', 'name': '10元话费券', 'base': {}}

    def claim_ready(self, prepared):
        self.calls.append('claim')
        return self.states.pop(0) if self.states else {'state': 'failed', 'message': 'no more'}


class SchedulerTests(unittest.TestCase):
    def build(self, client=None, now=None):
        return HeEquityScheduler(lambda: [dict(ACCOUNT)], client_factory=lambda *_: client or FakeClient([]),
                                 now=now or (lambda: WEDNESDAY), wait=lambda _seconds: None,
                                 pause=lambda _seconds: None)

    def test_import_binds_cookie_to_pool_account_and_status_never_returns_it(self):
        scheduler = self.build()
        result = scheduler.import_accounts(COOKIE)
        self.assertEqual(result['accounts'], 1)
        saved = scheduler.data['bindings'][ACCOUNT_ID]
        self.assertEqual(saved['session_token'], 'tok')
        status = scheduler.status()
        self.assertEqual(status['accounts'][0]['id'], ACCOUNT_ID)
        self.assertTrue(status['accounts'][0]['bound'])
        self.assertNotIn('tok', str(status))
        self.assertNotIn('sms', str(status))
        self.assertNotIn('13800138000', str(status))

    def test_import_rejects_a_cookie_for_another_phone(self):
        scheduler = self.build()
        with self.assertRaises(HeEquityError):
            scheduler.import_accounts('USERID=13900139000; SESSIONTKEN=t; SmsNoPwdLoginCookie=s')

    def test_run_persists_result_and_masks_phone(self):
        client = FakeClient([{'state': 'success', 'message': '10元话费券：领取成功', 'level': '黄金', 'amount': 10}])
        scheduler = self.build(client)
        scheduler.import_accounts(COOKIE)
        result = scheduler.run(ACCOUNT_ID, manual=True)
        self.assertEqual(result['phone_masked'], '138****8000')
        account = scheduler.status()['accounts'][0]
        self.assertEqual(account['state'], 'claimed')
        self.assertEqual(account['level'], '黄金')
        self.assertEqual(client.calls, ['run'])

    def test_tick_runs_only_on_wednesday_and_does_not_repeat_after_success(self):
        client = FakeClient([{'state': 'success', 'message': 'ok'}])
        scheduler = self.build(client)
        scheduler.import_accounts(COOKIE)
        scheduler.tick()
        self.assertEqual(client.calls, ['prepare', 'claim'])
        scheduler.tick()
        self.assertEqual(client.calls, ['prepare', 'claim'])

    def test_tick_skips_other_weekdays(self):
        client = FakeClient([{'state': 'success', 'message': 'ok'}])
        scheduler = self.build(client, now=lambda: datetime(2026, 12, 3, 10, 0, tzinfo=SHANGHAI))
        scheduler.import_accounts(COOKIE)
        scheduler.tick()
        self.assertEqual(client.calls, [])

    def test_timed_run_prepares_then_claims_at_the_official_slot(self):
        class Clock:
            def __init__(self, value):
                self.value = value

            def __call__(self):
                return self.value

            def wait(self, seconds):
                self.value += timedelta(seconds=seconds)

        clock = Clock(datetime(2026, 12, 2, 9, 59, 20, tzinfo=SHANGHAI))
        client = FakeClient([{'state': 'success', 'message': 'ok'}])
        scheduler = self.build(client, now=clock)
        scheduler.wait = clock.wait
        scheduler.import_accounts(COOKIE)
        result = scheduler.run(ACCOUNT_ID, slot='10:00', target_at=datetime(2026, 12, 2, 10, 0, tzinfo=SHANGHAI),
                               day='2026-12-02')
        self.assertEqual(result['state'], 'success')
        self.assertEqual(client.calls, ['prepare', 'claim'])
        self.assertEqual(clock.value, datetime(2026, 12, 2, 10, 0, tzinfo=SHANGHAI))

    def test_tick_skips_an_unbound_pool_account(self):
        client = FakeClient([])
        scheduler = self.build(client)
        scheduler.tick()
        self.assertEqual(client.calls, [])

    def test_settings_reject_invalid_time(self):
        scheduler = self.build()
        with self.assertRaises(HeEquityError):
            scheduler.update_settings({'enabled': True, 'times': ['25:00']})
        saved = scheduler.update_settings({'enabled': True, 'times': ['10:00', '10:00', '15:00'], 'lead_seconds': 45})
        self.assertEqual(saved['settings']['times'], ['10:00', '15:00'])
        self.assertEqual(saved['settings']['lead_seconds'], 45)
