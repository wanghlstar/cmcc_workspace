"""Unit and integration tests for activities/lingxi_kouling."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
from pathlib import Path
from queue import Queue
import subprocess
import sys
import tempfile
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

from activity_packages import read_manifest
from activities.lingxi_kouling.client import (
    ACTIVITY,
    API_PREFIX,
    BASE,
    ENTRY,
    INFO_PATH,
    STATES,
    ChatSendResult,
    KoulingClient,
    build_chat_payload,
    extract_record_keys,
    parse_campaign_config,
)
from activities.lingxi_kouling.scheduler import KoulingScheduler, SCOPE
from features.checkin.client import CheckinClient, CheckinError
from features.lingxi.client import CHAT_URL, LingxiError
from recharge.cmcc import SHANGHAI
from workspace.accounts.credentials import CredentialCache
from workspace.accounts.storage import DatabaseLoginStorage
from workspace.http_transport import RequestException
from workspace_test_support import create_app


ROOT = Path(__file__).resolve().parents[1]


def _make_config_payload(component_id='cmp-001', *, compressed=True, extra_elements=None, rules='<p>规则一</p><p>规则二</p>'):
    elements = [
        {'componentName': 'diyLxRedPacket', 'elementId': component_id, 'children': []},
    ]
    if rules:
        elements.append({'componentName': 'activityRulesWindow', 'pluginProps': {'content': rules}, 'children': []})
    if extra_elements:
        elements.extend(extra_elements)
    page_json = json.dumps({'pages': [{'elements': elements}]}, ensure_ascii=False)
    if compressed:
        raw = base64.b64encode(zlib.compress(page_json.encode('utf-8'))).decode('ascii')
    else:
        raw = page_json
    return {
        'templateActivity': {'code': ACTIVITY, 'name': '灵犀口令红包'},
        'activityPageConfigJson': raw,
    }


class FakeCookieJar:
    def __init__(self, values: dict[str, str]):
        self._values = values

    def __iter__(self):
        for name, value in self._values.items():
            yield SimpleNamespace(name=name, value=value)


class FakeCookies:
    def __init__(self, values: dict[str, str]):
        self.jar = FakeCookieJar(values)


class FakeResponse:
    def __init__(self, status_code=200, payload=None, *, url='', headers=None, lines=None, line_error=None):
        self.status_code = status_code
        self._payload = payload
        self.url = url
        self.headers = headers or {}
        self._lines = list(lines or [])
        self._line_error = line_error
        self.closed = False

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def iter_lines(self):
        for line in self._lines:
            yield line
        if self._line_error is not None:
            raise self._line_error

    def close(self):
        self.closed = True


class FakeKoulingClient:
    """In-memory KoulingClient stub driving deterministic scheduler tests."""

    def __init__(self, script):
        self.script = script
        self.campaign = {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': '活动规则'}

    @contextmanager
    def connect(self):
        yield self

    def observe(self, *, refresh_config=True):
        return self.script.observe(refresh_config=refresh_config)

    def query_word(self, component_id):
        return self.script.query_word(component_id)

    def history_records(self):
        return self.script.history_records()

    def send_chat_once(self, auth_code, word, *, before_submit=None, timeout=(10, 30)):
        if before_submit is not None:
            before_submit()
        return self.script.send_chat_once(auth_code, word)


class KoulingProtocolTests(unittest.TestCase):
    def test_parse_campaign_config_supports_plain_and_compressed_and_rejects_ambiguous(self):
        plain = parse_campaign_config(_make_config_payload('cmp-plain', compressed=False))
        self.assertEqual(plain['component_id'], 'cmp-plain')
        self.assertIn('规则一', plain['rules'])

        compressed = parse_campaign_config(_make_config_payload('cmp-zip', compressed=True))
        self.assertEqual(compressed['component_id'], 'cmp-zip')

        dup = _make_config_payload(
            'cmp-1',
            compressed=False,
            extra_elements=[{'componentName': 'diyLxRedPacket', 'elementId': 'cmp-2', 'children': []}],
        )
        with self.assertRaises(CheckinError) as ctx:
            parse_campaign_config(dup)
        self.assertEqual(ctx.exception.code, 'COMPONENT_CHANGED')

    def test_extract_record_keys_rejects_missing_or_duplicate_ids(self):
        keys = extract_record_keys([{'id': 101, 'esId': 'e1'}, {'id': '102'}])
        self.assertEqual(keys[0], frozenset({'id:101', 'esId:e1'}))
        self.assertEqual(keys[1], frozenset({'id:102'}))

        with self.assertRaises(CheckinError) as missing:
            extract_record_keys([{'prizeName': '1元话费券'}])
        self.assertEqual(missing.exception.code, 'INVALID_RECORD_ID')

        with self.assertRaises(CheckinError) as duplicate:
            extract_record_keys([{'id': '101'}, {'id': '101'}])
        self.assertEqual(duplicate.exception.code, 'INVALID_RECORD_ID')

    def test_build_chat_payload_matches_official_type100_contract(self):
        body = build_chat_payload('灵犀送好礼')
        self.assertEqual(body['type'], 100)
        self.assertEqual(body['msg'], '灵犀送好礼')
        self.assertEqual(body['inputType'], 'Auto')
        self.assertTrue(body['videoEnabled'])
        self.assertEqual(len(body['sessionId']), 32)
        self.assertTrue(body['extInfo']['callId'].startswith('lingxi'))
        ext = body['extInfo']['scene']['ext']
        self.assertEqual(ext['pCode'], 'P00000146120')
        self.assertEqual(ext['entranceType'], '前置触点-灵犀口令红包')
        self.assertEqual(ext['envClass'], '灵犀口令红包首页')
        self.assertEqual(ext['userAsk'], '灵犀送好礼')
        self.assertEqual(ext['messageType'], 'recommend')

    def test_qwhd_session_reuses_route_tag_and_recovers_once_on_goto_login(self):
        saved_routes = {}
        cookies = {'QWHD_SESSION_TOKEN': 'tok-1'}
        follow_calls = []
        request_calls = []

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.cookies = FakeCookies(cookies)

            def request(self, method, url, **kwargs):
                request_calls.append((method, url))
                if len(request_calls) == 1:
                    return FakeResponse(200, {'code': 'GOTO_LOGIN'})
                return FakeResponse(200, {'code': 'SUCCESS', 'data': _make_config_payload('cmp-recovered')})

        fake_session = FakeSession()

        class FakeCache:
            def __init__(self):
                self.recover_calls = 0

            def recover(self, session):
                self.recover_calls += 1
                cookies['QWHD_SESSION_TOKEN'] = 'tok-2'
                return True

            def sync(self, session):
                pass

            def invalidate(self, session):
                pass

        class FakeAuth:
            @contextmanager
            def _session(self):
                yield fake_session, {'phone': '13800138000', 'cookie': 'JSESSIONID=a'}

            def _follow(self, session, url, *, source):
                follow_calls.append(url)
                return FakeResponse(200, url=ENTRY)

            def _current(self, snapshot):
                pass

        cache = FakeCache()
        client = KoulingClient(
            lambda: {'phone': '13800138000', 'cookie': 'JSESSIONID=a'},
            cache,
            auth=FakeAuth(),
            load_route=lambda: saved_routes.get('acc1'),
            save_route=lambda state: saved_routes.__setitem__('acc1', state),
        )

        with client.connect():
            cfg = client.config()
        self.assertEqual(cfg['component_id'], 'cmp-recovered')
        self.assertEqual(cache.recover_calls, 1)
        # First entry for tok-1, second entry after recovery rotated to tok-2.
        self.assertEqual(len(follow_calls), 2)

        # Next connect with the same tok-2 MUST NOT re-fetch ENTRY.
        with client.connect():
            pass
        self.assertEqual(len(follow_calls), 2)

    def test_send_chat_once_tolerates_eof_curl56_and_detects_401(self):
        eof_error = RequestException('Connection closed abruptly')
        eof_error.code = 56
        captured = []

        class FakeChatSession:
            def __init__(self, response):
                self.response = response

            def post(self, url, **kwargs):
                captured.append((url, kwargs))
                return self.response

            def close(self):
                pass

        class FakeAuth:
            def _current(self, snapshot):
                pass

        sse_resp = FakeResponse(
            200,
            headers={'connection': 'close'},
            lines=[
                b'data: {"code": "0", "data": {"type": "Txt", "content": "\xe5\xb7\xb2\xe6\x94\xb6\xe5\x88\xb0"}}',
                b'',
            ],
            line_error=eof_error,
        )
        submitted = []
        client = KoulingClient(
            lambda: None,
            None,
            auth=FakeAuth(),
            after_submit=lambda: submitted.append('after'),
            chat_session_factory=lambda: FakeChatSession(sse_resp),
        )
        client.snapshot = {'phone': '13800138000', 'cookie': 'JSESSIONID=a'}

        result = client.send_chat_once('auth-ok', '测试口令', before_submit=lambda: submitted.append('before'))
        self.assertEqual(result.status_code, 200)
        self.assertFalse(result.auth_rejected)
        self.assertEqual(result.stream_error, '')
        self.assertEqual(result.reply_preview, '已收到')
        self.assertEqual(submitted, ['before', 'after'])
        self.assertEqual(captured[0][0], CHAT_URL)
        self.assertEqual(captured[0][1]['headers']['authToken'], 'auth-ok')

        resp_401 = FakeResponse(401)
        client_401 = KoulingClient(
            lambda: None,
            None,
            auth=FakeAuth(),
            chat_session_factory=lambda: FakeChatSession(resp_401),
        )
        client_401.snapshot = {'phone': '13800138000', 'cookie': 'JSESSIONID=a'}
        res_401 = client_401.send_chat_once('auth-expired', '测试口令', before_submit=lambda: None)
        self.assertTrue(res_401.auth_rejected)
        self.assertEqual(res_401.status_code, 401)


class KoulingSchedulerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.storage = DatabaseLoginStorage(
            Path(self.temp.name) / 'state.sqlite3',
            protect=lambda v: b'enc:' + v,
            unprotect=lambda v: v.removeprefix(b'enc:'),
        )
        self.clock = datetime(2026, 12, 1, 10, 0, tzinfo=SHANGHAI)
        self.accounts = [{'id': 'acc-1', 'name': '主号', 'phone_masked': '138****0001', 'status': 'active'}]

    def _make_scheduler(self, script, *, token_ensure=None, token_invalidate=None):
        scheduler = KoulingScheduler(
            lambda: list(self.accounts),
            lambda _login_id: FakeKoulingClient(script),
            token_ensure or (lambda _login_id: 'lingxi-auth-token'),
            self.storage,
            lingxi_token_invalidate=token_invalidate or (lambda _login_id, _tok: None),
            now=lambda: self.clock,
        )
        self.addCleanup(scheduler.shutdown)
        return scheduler

    def test_claim_full_lifecycle_double_verifies_new_prize_and_never_resends(self):
        class Script:
            def __init__(self):
                self.word_calls = 0
                self.chat_calls = 0

            def observe(self, *, refresh_config=True):
                return {
                    'component_id': 'cmp-001',
                    'code': 'SUCCESS',
                    'data': {'lxWord': '移动好礼', 'winRecords': []},
                    'history': [{'id': 'old-1', 'prizeName': '旧奖品'}],
                    'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': '规则'},
                }

            def query_word(self, component_id):
                self.word_calls += 1
                if self.word_calls == 1:
                    # Recheck after authentication
                    return 'SUCCESS', {'lxWord': '移动好礼', 'winRecords': []}
                # Two independent post-chat verifications
                return 'WON', {
                    'lxWord': '移动好礼',
                    'winRecords': [{'id': 'new-99', 'esId': 'es-99', 'prizeName': '2元话费券'}],
                }

            def history_records(self):
                return [{'id': 'old-1', 'prizeName': '旧奖品'}, {'id': 'new-99', 'prizeName': '2元话费券'}]

            def send_chat_once(self, auth_code, word):
                self.chat_calls += 1
                # Even if SSE drops midway, double verification must still confirm and record prize!
                return ChatSendResult(stream_error='聊天响应中断（RequestException）')

        script = Script()
        scheduler = self._make_scheduler(script)
        scheduler._work('acc-1', automatic=True, multi=False)

        self.assertEqual(script.chat_calls, 1)
        self.assertEqual(script.word_calls, 3)  # 1 pre-submit + 2 post-submit
        self.assertFalse(scheduler.data['pending'].get('acc-1'))
        self.assertTrue(scheduler.data['automatic']['acc-1']['complete'])
        latest = scheduler.data['records']['acc-1'][0]
        self.assertEqual(latest['state'], 'completed')
        self.assertIn('2元话费券', latest['message'])

    def test_prefetch_at_9am_and_multi_round_submit_at_095950_with_double_verify(self):
        class BurstScript:
            def __init__(self):
                self.observe_calls = 0
                self.chat_calls = []
                self.word_calls = 0

            def observe(self, *, refresh_config=True):
                self.observe_calls += 1
                # 09:00:00 preview word already published under HAVE_NEW
                return {
                    'component_id': 'cmp-001',
                    'code': 'HAVE_NEW',
                    'data': {'lxWord': '十点抢红包', 'nextStartTime': '2026-12-01 10:00:00'},
                    'history': [{'id': 'old-1', 'prizeName': '旧奖品'}],
                    'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': '规则'},
                }

            def query_word(self, component_id):
                self.word_calls += 1
                return 'WON', {
                    'lxWord': '十点抢红包',
                    'winRecords': [{'id': 'new-100', 'prizeName': '5元话费券'}],
                }

            def history_records(self):
                return [{'id': 'old-1', 'prizeName': '旧奖品'}, {'id': 'new-100', 'prizeName': '5元话费券'}]

            def send_chat_once(self, auth_code, word):
                self.chat_calls.append((auth_code, word))
                return ChatSendResult(status_code=200)

        script = BurstScript()
        token_calls = []
        scheduler = self._make_scheduler(
            script,
            token_ensure=lambda lid: (token_calls.append(lid), 'warm-lingxi-token')[1],
        )
        scheduler.settings({
            'enabled': True,
            'fetch_time': '09:00:00',
            'submit_time': '09:59:50',
            'repeat_count': 3,
            'interval': 0.5,
        })

        # 08:59:59 -> neither prepare nor claim
        queued = []
        with patch.object(scheduler, 'queue', side_effect=lambda *a, **kw: queued.append((a, kw))):
            self.clock = datetime(2026, 12, 1, 8, 59, 59, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(queued, [])

            # 09:00:00 -> triggers prepare
            self.clock = datetime(2026, 12, 1, 9, 0, 0, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(queued, [(('acc-1', 'prepare'), {'automatic': True})])

        # Execute prepare -> saves word & warms Lingxi token
        scheduler._prepare('acc-1', automatic=True)
        saved_word = scheduler.data['saved_words']['acc-1']
        self.assertEqual(saved_word['word'], '十点抢红包')
        self.assertTrue(saved_word['token_ready'])
        self.assertEqual(len(token_calls), 1)
        self.assertEqual(script.observe_calls, 1)

        # 09:59:49 -> already prepared, not yet submit_time -> no trigger
        queued.clear()
        with patch.object(scheduler, 'queue', side_effect=lambda *a, **kw: queued.append((a, kw))):
            self.clock = datetime(2026, 12, 1, 9, 59, 49, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(queued, [])

            # 09:59:50 -> exact second trigger for claim
            self.clock = datetime(2026, 12, 1, 9, 59, 50, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(queued, [(('acc-1', 'claim'), {'automatic': True})])

        # Execute automatic multi-round work -> uses prefetched fast path (no extra pre-observe!), sends 3 rounds, double-verifies
        with patch.object(scheduler.quit, 'wait', return_value=False):
            scheduler._work('acc-1', automatic=True, multi=True)
        self.assertEqual(script.observe_calls, 1)  # fast path reused saved word without pre-observe
        self.assertEqual(len(script.chat_calls), 3)
        self.assertEqual(script.word_calls, 2)  # double verification after burst
        self.assertNotIn('acc-1', scheduler.data['pending'])
        self.assertNotIn('acc-1', scheduler.data['saved_words'])
        self.assertTrue(scheduler.data['automatic']['acc-1']['complete'])
        self.assertIn('5元话费券', scheduler.data['records']['acc-1'][0]['message'])

    def test_pending_blocks_duplicate_chat_and_reconciles_on_readonly_refresh(self):
        class Script:
            def __init__(self):
                self.stage = 'uncertain'
                self.chat_calls = 0

            def observe(self, *, refresh_config=True):
                if self.stage == 'uncertain':
                    return {
                        'component_id': 'cmp-001',
                        'code': 'SUCCESS',
                        'data': {'lxWord': '今日口令', 'winRecords': []},
                        'history': [],
                        'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': ''},
                    }
                return {
                    'component_id': 'cmp-001',
                    'code': 'WON',
                    'data': {'lxWord': '今日口令', 'winRecords': [{'id': 'w-7', 'prizeName': '1GB流量'}]},
                    'history': [{'id': 'w-7', 'prizeName': '1GB流量'}],
                    'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': ''},
                }

            def query_word(self, component_id):
                return 'SUCCESS', {'lxWord': '今日口令', 'winRecords': []}

            def history_records(self):
                return []

            def send_chat_once(self, auth_code, word):
                self.chat_calls += 1
                return ChatSendResult(status_code=200)

        script = Script()
        scheduler = self._make_scheduler(script)

        # First run sends once, but both rechecks still return SUCCESS -> pending stays persisted.
        scheduler._work('acc-1', automatic=False)
        self.assertEqual(script.chat_calls, 1)
        self.assertIn('acc-1', scheduler.data['pending'])
        self.assertEqual(scheduler.data['records']['acc-1'][0]['state'], 'uncertain')

        # Second claim attempt MUST NOT resend chat while pending is unresolved.
        scheduler._work('acc-1', automatic=False)
        self.assertEqual(script.chat_calls, 1)
        self.assertIn('acc-1', scheduler.data['pending'])

        # Later read-only refresh sees official WON -> automatically clears pending and records prize.
        script.stage = 'won'
        scheduler._refresh('acc-1')
        self.assertNotIn('acc-1', scheduler.data['pending'])
        self.assertEqual(scheduler.data['records']['acc-1'][0]['state'], 'completed')
        self.assertIn('1GB流量', scheduler.data['records']['acc-1'][0]['message'])

    def test_terminal_states_and_401_auth_rejection_are_distinguished(self):
        invalidated = []

        class TerminalScript:
            def __init__(self, post_code, auth_rejected=False):
                self.post_code = post_code
                self.auth_rejected = auth_rejected
                self.step = 0

            def observe(self, *, refresh_config=True):
                return {
                    'component_id': 'cmp-001',
                    'code': 'SUCCESS',
                    'data': {'lxWord': '口令A', 'winRecords': []},
                    'history': [],
                    'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': ''},
                }

            def query_word(self, component_id):
                self.step += 1
                if self.step == 1:
                    return 'SUCCESS', {'lxWord': '口令A', 'winRecords': []}
                if self.post_code == 'SUCCESS':
                    return 'SUCCESS', {'lxWord': '口令A', 'winRecords': []}
                return self.post_code, {}

            def history_records(self):
                return []

            def send_chat_once(self, auth_code, word):
                return ChatSendResult(status_code=401 if self.auth_rejected else 200, auth_rejected=self.auth_rejected)

        # Case 1: NO_STOCK after submit -> clears pending, marks terminal & daily suppressed.
        sched_nostock = self._make_scheduler(TerminalScript('NO_STOCK'))
        sched_nostock._work('acc-1', automatic=True)
        self.assertNotIn('acc-1', sched_nostock.data['pending'])
        self.assertTrue(sched_nostock.data['automatic']['acc-1']['complete'])
        self.assertEqual(sched_nostock.data['automatic']['acc-1']['code'], 'NO_STOCK')
        self.assertIn(STATES['NO_STOCK'], sched_nostock.data['records']['acc-1'][0]['message'])

        # Case 2: 401 auth rejection with unchanged SUCCESS -> invalidates token, clears pending, suppresses daily auto.
        sched_401 = self._make_scheduler(
            TerminalScript('SUCCESS', auth_rejected=True),
            token_invalidate=lambda login_id, tok: invalidated.append((login_id, tok)),
        )
        sched_401._work('acc-1', automatic=True)
        self.assertEqual(invalidated, [('acc-1', 'lingxi-auth-token')])
        self.assertNotIn('acc-1', sched_401.data['pending'])
        self.assertTrue(sched_401.data['automatic']['acc-1']['complete'])
        self.assertEqual(sched_401.data['automatic']['acc-1']['code'], 'LINGXI_AUTH_REQUIRED')

    def test_late_startup_catchup_and_login_restored_and_forget(self):
        queued = []

        class ReadyScript:
            def observe(self, *, refresh_config=True):
                return {
                    'component_id': 'cmp-001',
                    'code': 'WON',
                    'data': {'lxWord': '口令B', 'winRecords': [{'id': '1', 'prizeName': '奖品'}]},
                    'history': [],
                    'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': ''},
                }

            def query_word(self, _):
                return 'WON', {'lxWord': '口令B', 'winRecords': [{'id': '1', 'prizeName': '奖品'}]}

            def history_records(self):
                return []

            def send_chat_once(self, *_):
                raise AssertionError('Should not send when already WON')

        scheduler = self._make_scheduler(ReadyScript())
        # Before default 09:00:00 fetch_time -> no auto trigger
        self.clock = datetime(2026, 12, 1, 8, 55, tzinfo=SHANGHAI)
        with patch.object(scheduler, 'queue', side_effect=lambda *a, **kw: queued.append((a, kw))):
            scheduler.tick()
            self.assertEqual(queued, [])

            # After 23:00 activity window -> no auto trigger
            self.clock = datetime(2026, 12, 1, 23, 5, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(queued, [])

            # Late startup at 11:00 inside 10:00-23:00 window -> triggers catchup claim for active account
            self.clock = datetime(2026, 12, 1, 11, 0, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(len(queued), 1)
            self.assertEqual(queued[0][0], ('acc-1', 'claim'))
            self.assertTrue(queued[0][1]['automatic'])

            # Simulate login failure block cleared by login_restored
            scheduler._change(
                lambda d: d['automatic'].__setitem__(
                    'acc-1', {'date': '2026-12-01', 'complete': True, 'code': 'APP_LOGIN_REQUIRED'}
                )
            )
            queued.clear()
            scheduler.login_restored('acc-1')
            self.assertNotIn('acc-1', scheduler.data['automatic'])
            self.assertEqual(len(queued), 1)

        # Forget cleans account state
        scheduler._change(lambda d: d['route_tags'].__setitem__('acc-1', {'auth_tag': 'x'}))
        scheduler.forget('acc-1')
        self.assertNotIn('acc-1', scheduler.data['route_tags'])

    def test_automatic_tasks_are_available_every_day_in_window(self):
        scheduler = self._make_scheduler(object())
        queued = []
        with patch.object(scheduler, 'queue', side_effect=lambda *a, **kw: queued.append((a, kw))):
            self.clock = datetime(2026, 12, 2, 9, 0, tzinfo=SHANGHAI)  # Wednesday
            scheduler.tick()
            self.assertEqual(queued, [(('acc-1', 'prepare'), {'automatic': True})])

            queued.clear()
            self.clock = datetime(2026, 12, 3, 9, 0, tzinfo=SHANGHAI)  # Thursday
            scheduler.tick()
            self.assertEqual(queued, [(('acc-1', 'prepare'), {'automatic': True})])

    def test_waiting_window_aligns_to_10am_or_preview_time_and_stops_at_23(self):
        class WaitingScript:
            def __init__(self, data):
                self.data = data

            def observe(self, *, refresh_config=True):
                return {
                    'component_id': 'cmp-001',
                    'code': 'HAVE_NEW',
                    'data': self.data,
                    'history': [],
                    'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': ''},
                }

            def query_word(self, _):
                return 'HAVE_NEW', self.data

            def history_records(self):
                return []

            def send_chat_once(self, *_):
                raise AssertionError('Should not send when HAVE_NEW')

        # Before 10:00 without explicit preview time -> aligns directly to 10:00 (not +60m)
        self.clock = datetime(2026, 12, 1, 9, 40, tzinfo=SHANGHAI)
        sched1 = self._make_scheduler(WaitingScript({'lxWord': '预告口令'}))
        sched1._work('acc-1', automatic=True)
        auto1 = sched1.data['automatic']['acc-1']
        self.assertFalse(auto1['complete'])
        self.assertEqual(auto1['retry_at'], datetime(2026, 12, 1, 10, 0, tzinfo=SHANGHAI).isoformat())
        self.assertIn('预告口令：预告口令', sched1.data['observations']['acc-1']['next_hint'])

        # With explicit official nextStartTime inside 10:00-23:00 -> aligns to that preview time (+2s)
        self.clock = datetime(2026, 12, 1, 10, 5, tzinfo=SHANGHAI)
        sched2 = self._make_scheduler(WaitingScript({'nextStartTime': '2026-12-01 14:00:00'}))
        sched2._work('acc-1', automatic=True)
        auto2 = sched2.data['automatic']['acc-1']
        self.assertFalse(auto2['complete'])
        self.assertEqual(auto2['retry_at'], datetime(2026, 12, 1, 14, 0, 2, tzinfo=SHANGHAI).isoformat())

        # At 22:30 (next +60m would cross 23:00) -> marks complete for today
        self.clock = datetime(2026, 12, 1, 22, 30, tzinfo=SHANGHAI)
        sched3 = self._make_scheduler(WaitingScript({}))
        sched3._work('acc-1', automatic=True)
        self.assertTrue(sched3.data['automatic']['acc-1']['complete'])


class KoulingHostIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_path = Path(self.temp.name) / 'accounts.sqlite3'
        self.app = create_app(database_path=self.db_path)
        self.client = self.app.test_client()
        self.manager = self.app.extensions['platform_manager']
        self.addCleanup(self.manager.shutdown)

    def test_routes_feature_switch_and_safe_deletion_preserve_shared_credentials(self):
        self.assertIn('lingxi-kouling', self.manager.platforms)
        self.assertEqual(self.client.get('/lingxi-kouling').status_code, 200)
        self.assertEqual(self.client.get('/api/lingxi-kouling/status').status_code, 200)

        # Validate second-precision settings API
        bad = self.client.post('/api/lingxi-kouling/settings', json={'enabled': True, 'submit_time': '99:99:99'})
        self.assertEqual(bad.status_code, 400)
        ok = self.client.post(
            '/api/lingxi-kouling/settings',
            json={
                'enabled': False,
                'fetch_time': '09:05:30',
                'submit_time': '09:59:55',
                'repeat_count': 6,
                'interval': 1.5,
            },
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(
            self.client.get('/api/lingxi-kouling/status').json['settings'],
            {
                'enabled': False,
                'fetch_time': '09:05:30',
                'submit_time': '09:59:55',
                'repeat_count': 6,
                'interval': 1.5,
            },
        )

        # Disabling lingxi-kouling blocks API with 423
        self.assertEqual(self.client.post('/api/features/lingxi-kouling', json={'enabled': False}).status_code, 200)
        self.assertEqual(self.client.get('/api/lingxi-kouling/status').status_code, 423)
        self.assertEqual(self.client.post('/api/features/lingxi-kouling', json={'enabled': True}).status_code, 200)

        # Disabling the unrelated `lingxi` chat feature MUST NOT break lingxi_token_provider for lingxi-kouling
        unified = self.app.extensions['unified_logins']
        saved = unified.remember('13800138000', 'JSESSIONID=abc', {'provinceCode': '100'}, token='cached-lingxi-token')
        with unified.lock:
            saved.app_context['lingxi_verified_at'] = datetime.now(SHANGHAI).timestamp()
            unified.save()
        self.assertEqual(self.client.post('/api/features/lingxi', json={'enabled': False}).status_code, 200)
        provider = self.app.extensions['lingxi_token_provider']
        self.assertEqual(provider.ensure(saved.id), 'cached-lingxi-token')

        # Deleting lingxi-kouling must clean its own activity_state while preserving shared qwhdmark & unified token!
        cache: CredentialCache = self.app.extensions['credential_cache']
        self.manager.storage.save_credentials('qwhdmark:1021122301', saved.id, {'cookies': {'QWHD_SESSION_TOKEN': 'keep'}})
        self.manager.delete('lingxi-kouling')
        self.assertIsNone(self.manager.storage.load_activity_data(SCOPE))
        self.assertIsNotNone(self.manager.storage.load_credentials('qwhdmark:1021122301', saved.id))
        self.assertEqual(unified.get_id(saved.id).token, 'cached-lingxi-token')

    def test_manifest_and_activity_package_zip_build(self):
        folder = ROOT / 'activities' / 'lingxi_kouling'
        manifest = read_manifest(folder, packaged=True)
        self.assertEqual(manifest.id, 'lingxi-kouling')
        self.assertEqual(manifest.home, '/lingxi-kouling')
        self.assertFalse(manifest.temporary)

        out_zip = Path(self.temp.name) / 'lingxi-kouling.zip'
        completed = subprocess.run(
            [sys.executable, str(ROOT / 'activity_packages.py'), str(folder), str(out_zip)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue(out_zip.is_file())


if __name__ == '__main__':
    unittest.main()


class KoulingGuessTests(unittest.TestCase):
    def test_recognize_kouling_word_extracts_common_reply_shapes(self):
        from activities.lingxi_kouling.client import recognize_kouling_word

        cases = [
            ('今日口令是「钟声迎新年」，快来参与吧！', '钟声迎新年'),
            ('口令是钟声迎新年', '钟声迎新年'),
            ('口令：钟声迎新年', '钟声迎新年'),
            ('谜底：钟声迎新年', '钟声迎新年'),
            ('#钟声迎新年#', '钟声迎新年'),
            ('钟声迎新年', '钟声迎新年'),
        ]
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(recognize_kouling_word(text)['word'], expected)
        self.assertEqual(recognize_kouling_word('你好呀，今天也要开心哦。')['word'], '')
        card = json.dumps({'text': '今日口令为钟声迎新年'}, ensure_ascii=False)
        self.assertEqual(recognize_kouling_word('', [card])['word'], '钟声迎新年')

    def test_card_password_packet_is_recognized_with_official_return_text(self):
        from activities.lingxi_kouling.client import recognize_kouling_word

        card = json.dumps({
            'cardNumber': 'CardPasswordPacket',
            'data': {'pwdList': [
                {'text': '小寒寻梅去', 'barType': 4, 'returnText': '口令是小寒寻梅去'},
                {'text': '小寒赏雪景', 'barType': 4, 'returnText': '口令是小寒赏雪景'},
            ]},
        }, ensure_ascii=False)
        rec = recognize_kouling_word('小寒节气一到，天气虽然冷飕飕的。', [card])
        self.assertEqual(rec['word'], '小寒寻梅去')
        self.assertEqual(rec['return_text'], '口令是小寒寻梅去')
        self.assertEqual(rec['candidates'], ['小寒寻梅去', '小寒赏雪景'])
        self.assertEqual(len(rec['options']), 2)

    def test_guess_uses_card_return_text_and_saves_options(self):
        from activities.lingxi_kouling.scheduler import KoulingScheduler

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        storage = DatabaseLoginStorage(
            Path(temp.name) / 'state.sqlite3',
            protect=lambda v: b'enc:' + v,
            unprotect=lambda v: v.removeprefix(b'enc:'),
        )
        clock = datetime(2027, 1, 4, 9, 30, tzinfo=SHANGHAI)
        sent = []
        card = json.dumps({
            'cardNumber': 'CardPasswordPacket',
            'data': {'pwdList': [
                {'text': '小寒寻梅去', 'barType': 4, 'returnText': '口令是小寒寻梅去'},
                {'text': '小寒赏雪景', 'barType': 4, 'returnText': '口令是小寒赏雪景'},
            ]},
        }, ensure_ascii=False)

        def chat_sender(token, message, session_id=''):
            sent.append((message, session_id))
            if message == '猜口令':
                return {'text': '小寒节气一到', 'cards': [card], 'session_id': 'sid-card',
                        'auth_rejected': False, 'error': ''}
            return {'text': '太准啦，就是【小寒寻梅去】，您已获得【1月5日】9:50提前入场资格',
                    'cards': [], 'session_id': session_id, 'auth_rejected': False, 'error': ''}

        scheduler = KoulingScheduler(
            lambda: [{'id': 'acc-1', 'name': '主号', 'phone_masked': '138****0001', 'status': 'active'}],
            lambda _lid: FakeKoulingClient(None),
            lambda _lid: 'chat-token',
            storage,
            lingxi_token_invalidate=lambda _lid, _tok: None,
            now=lambda: clock,
            chat_sender=chat_sender,
        )
        self.addCleanup(scheduler.shutdown)
        scheduler._guess('acc-1', automatic=True)
        self.assertEqual(sent, [('猜口令', ''), ('口令是小寒寻梅去', 'sid-card')])
        guess = scheduler.data['guesses']['acc-1']
        self.assertEqual(guess['word'], '小寒寻梅去')
        self.assertEqual(guess['status'], 'confirmed')
        self.assertEqual(len(guess['options']), 2)
        self.assertIn('1月5日', guess['confirm_reply'])
        self.assertEqual(guess['early_target'], '2027-01-05T09:50:00+08:00')
        self.assertEqual(scheduler.data['early_targets']['acc-1'], '2027-01-05T09:50:00+08:00')

    def test_guess_flow_sends_guess_then_confirm_and_saves_word(self):
        from activities.lingxi_kouling.scheduler import KoulingScheduler

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        storage = DatabaseLoginStorage(
            Path(temp.name) / 'state.sqlite3',
            protect=lambda v: b'enc:' + v,
            unprotect=lambda v: v.removeprefix(b'enc:'),
        )
        clock = datetime(2026, 12, 1, 9, 30, tzinfo=SHANGHAI)
        sent = []

        def chat_sender(token, message, session_id=''):
            sent.append((token, message, session_id))
            if message == '猜口令':
                return {'text': '今日口令是「钟声迎新年」，祝你好运！', 'cards': [], 'session_id': 'sid-1', 'auth_rejected': False, 'error': ''}
            return {'text': '已收到口令', 'cards': [], 'session_id': session_id, 'auth_rejected': False, 'error': ''}

        scheduler = KoulingScheduler(
            lambda: [{'id': 'acc-1', 'name': '主号', 'phone_masked': '138****0001', 'status': 'active'}],
            lambda _lid: FakeKoulingClient(None),
            lambda _lid: 'chat-token',
            storage,
            lingxi_token_invalidate=lambda _lid, _tok: None,
            now=lambda: clock,
            chat_sender=chat_sender,
        )
        self.addCleanup(scheduler.shutdown)
        scheduler._guess('acc-1', automatic=True)

        self.assertEqual(
            sent,
            [('chat-token', '猜口令', ''), ('chat-token', '口令是钟声迎新年', 'sid-1')],
        )
        guess = scheduler.data['guesses']['acc-1']
        self.assertEqual(guess['word'], '钟声迎新年')
        self.assertEqual(guess['status'], 'confirmed')
        self.assertIn('钟声迎新年', guess['reply'])
        self.assertEqual(guess['asked_date'], '2026-12-01')

    def test_guess_treats_qualified_reply_as_confirmed_and_keeps_word(self):
        from activities.lingxi_kouling.scheduler import KoulingScheduler

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        storage = DatabaseLoginStorage(
            Path(temp.name) / 'state.sqlite3',
            protect=lambda v: b'enc:' + v,
            unprotect=lambda v: v.removeprefix(b'enc:'),
        )
        clock = datetime(2027, 1, 1, 12, 20, tzinfo=SHANGHAI)
        sent = []

        def chat_sender(token, message, session_id=''):
            sent.append(message)
            if message == '猜口令':
                return {'text': '您已锁定下期抢先资格，记得【1月5日】9点50来抢！',
                        'cards': [], 'session_id': 'sid-q', 'auth_rejected': False, 'error': ''}
            return {'text': '已收到', 'cards': [], 'session_id': session_id, 'auth_rejected': False, 'error': ''}

        scheduler = KoulingScheduler(
            lambda: [{'id': 'acc-1', 'name': '主号', 'phone_masked': '138****0001', 'status': 'active'}],
            lambda _lid: FakeKoulingClient(None),
            lambda _lid: 'chat-token',
            storage,
            lingxi_token_invalidate=lambda _lid, _tok: None,
            now=lambda: clock,
            chat_sender=chat_sender,
        )
        self.addCleanup(scheduler.shutdown)
        scheduler._change(lambda data: data['guesses'].__setitem__('acc-1', {'word': '小寒寻梅去'}))
        scheduler._guess('acc-1', automatic=True)

        self.assertEqual(sent, ['猜口令'])
        guess = scheduler.data['guesses']['acc-1']
        self.assertEqual(guess['word'], '小寒寻梅去')
        self.assertEqual(guess['status'], 'confirmed')
        self.assertEqual(guess['early_target'], '2027-01-05T09:50:00+08:00')
        self.assertEqual(scheduler.data['early_targets']['acc-1'], '2027-01-05T09:50:00+08:00')

    def test_early_tick_triggers_at_0950_from_can_advance_and_sends_guessed_word(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        storage = DatabaseLoginStorage(
            Path(temp.name) / 'state.sqlite3',
            protect=lambda v: b'enc:' + v,
            unprotect=lambda v: v.removeprefix(b'enc:'),
        )
        clock = datetime(2026, 12, 1, 9, 0, tzinfo=SHANGHAI)
        sent_words = []

        class Script:
            @contextmanager
            def connect(self):
                yield self

            def observe(self, *, refresh_config=True):
                return {
                    'component_id': 'cmp-001',
                    'code': 'HAVE_NEW_OUT_TIME',
                    'data': {},
                    'history': [{'id': 'old-1', 'prizeName': '旧奖品'}],
                    'campaign': {'title': '灵犀口令红包', 'component_id': 'cmp-001', 'rules': '规则'},
                }

            def query_word(self, component_id):
                return 'WON', {
                    'lxWord': '钟声迎新年',
                    'winRecords': [{'id': 'new-1', 'prizeName': '2元话费券'}],
                }

            def history_records(self):
                return [{'id': 'old-1', 'prizeName': '旧奖品'}, {'id': 'new-1', 'prizeName': '2元话费券'}]

            def send_chat_once(self, auth_code, word, *, before_submit=None, timeout=(10, 30)):
                if before_submit is not None:
                    before_submit()
                sent_words.append(word)
                return ChatSendResult(status_code=200)

        scheduler = KoulingScheduler(
            lambda: [{'id': 'acc-1', 'name': '主号', 'phone_masked': '138****0001', 'status': 'active'}],
            lambda _lid: Script(),
            lambda _lid: 'chat-token',
            storage,
            lingxi_token_invalidate=lambda _lid, _tok: None,
            now=lambda: clock,
            chat_sender=lambda _t, _m: {'text': '', 'cards': [], 'auth_rejected': False, 'error': ''},
        )
        self.addCleanup(scheduler.shutdown)
        scheduler._change(
            lambda data: (
                data['observations'].__setitem__(
                    'acc-1',
                    {'code': 'CAN_ADVANCE', 'early_at': '2026-12-02T09:50:00+08:00', 'state_label': '今日无口令'},
                ),
                data['guesses'].__setitem__('acc-1', {'word': '钟声迎新年', 'status': 'confirmed', 'asked_date': '2026-12-01'}),
            )
        )

        queued = []
        with patch.object(scheduler, 'queue', side_effect=lambda *a, **kw: queued.append((a, kw))):
            clock = datetime(2026, 12, 1, 8, 0, 0, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(queued, [])

            clock = datetime(2026, 12, 2, 9, 50, 0, tzinfo=SHANGHAI)
            scheduler.tick()
            self.assertEqual(queued, [(('acc-1', 'early'), {'automatic': True})])

        scheduler._early_claim('acc-1', automatic=True)
        self.assertEqual(sent_words, ['钟声迎新年'])
        self.assertEqual(scheduler.data['guesses']['acc-1']['early_sent_date'], '2026-12-02')
        self.assertEqual(scheduler.data['records']['acc-1'][0]['state'], 'completed')
        self.assertIn('2元话费券', scheduler.data['records']['acc-1'][0]['message'])
