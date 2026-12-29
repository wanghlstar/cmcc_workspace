import json
import time
import unittest
from unittest.mock import Mock, patch

import workspace.accounts.login as login_module
from workspace.accounts.login import (AUTH_REFRESH_PATH, AUTO_LOGIN_PATH, REFRESH_PATH, SEND_SMS_PATH,
                                      AppCredentialError, AppLoginError, AppLoginSession, INIT_PATH)

PHONE = '19900000001'
# 手机端 cmcc_session_<号码>.json 的真实结构（HAR 还原），此处只保留结构与字段
PROFILE = {'phone': PHONE, 'url': 'https://client.app.coc.10086.cn/biz-orange/LN/uamonekeylogin/autoLogin',
           'xk': 'phone-xk',
           'template': {'ak': 'F4AA34B89513F0D087CA0EF11A3277469DC74905', 'cid': 'phone-cid',
                        'ctid': 'phone-cid', 'cv': '12.5.4', 'imei': 'oaid:unit', 'nt': '5',
                        'sb': 'meizu', 'sn': 'MEIZU 21', 'sp': '1080x2248', 'sv': '14',
                        'tel': PHONE, 'xc': 'A0000', 'prov': '851', 'city': '0853', 'xk': 'phone-xk',
                        'reqBody': {'cellNum': 'stale', 'pageUrl': 'ZF10000', 'sysTime': '1'}}}
DEVICE = {'ak': 'F4AA34B89513F0D087CA0EF11A3277469DC74905', 'cid': 'phone-cid', 'ctid': 'phone-cid',
          'cv': '12.5.4', 'imei': 'oaid:unit', 'nt': '5', 'sb': 'meizu', 'sn': 'MEIZU 21',
          'sp': '1080x2248', 'sv': '14', 'tel': PHONE, 'xc': 'A0000', 'prov': '851', 'city': '0853',
          'xk': 'phone-xk'}


class DeviceIdentityTests(unittest.TestCase):
    def setUp(self):
        login_module._AUTO_LOGIN_CACHE.clear()
        login_module._RESIGN_BLOCKED.clear()
        login_module._RISK_SILENCE.clear()

    def flow(self, **kwargs):
        return AppLoginSession(phone=PHONE, xk='phone-xk', device=dict(DEVICE), **kwargs)

    def test_envelope_reuses_the_phone_fingerprint_instead_of_this_machine(self):
        envelope = self.flow().envelope({'cellNum': PHONE})
        for key in ('cid', 'ctid', 'imei', 'sb', 'sn', 'sp', 'sv', 'xc', 'nt', 'cv'):
            self.assertEqual(envelope[key], DEVICE[key])

    def test_initialization_is_skipped_once_the_phone_identity_is_known(self):
        flow = self.flow()
        flow.call = Mock()
        self.assertEqual(flow.initialize(), {})
        flow.call.assert_not_called()
        # 旧账号只留下 xk 也要沿用，不再申请新设备票把手机挤下线
        legacy = AppLoginSession(phone=PHONE, xk='saved-xk', cookie='JSESSIONID=old')
        legacy.call = Mock()
        self.assertEqual(legacy.initialize(), {})
        legacy.call.assert_not_called()

    def test_initialization_still_runs_without_a_device_profile(self):
        flow = AppLoginSession(phone=PHONE)
        flow.call = Mock(side_effect=AppLoginError('连接中国移动登录网关失败，请稍后重试。'))
        with self.assertRaises(AppLoginError):
            flow.initialize()
        self.assertEqual(flow.call.call_args.args[0], INIT_PATH)

    def test_auto_login_signs_a_fresh_session_with_the_phone_identity_and_no_sms(self):
        flow = self.flow()
        def response(path, body):
            self.assertEqual(path, AUTO_LOGIN_PATH)
            self.assertEqual(body['pageUrl'], 'ZF10000')
            self.assertEqual(body['reqSource'], 'init')
            self.assertEqual(body['channelId'], '1')
            self.assertEqual(body['sendSmsFlag'], '0')
            self.assertEqual(body['imei'], 'oaid:unit')
            self.assertEqual(len(body['sysTime']), 13)
            self.assertNotEqual(body['cellNum'], PHONE)
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=live; UID=u',
                          'refreshToken': 'new-refresh', 'validityTerm': 123456,
                          'provinceCode': '851', 'cityCode': '0853'}}, {}
        flow.call = Mock(side_effect=response)
        self.assertIn('JSESSIONID=live', flow.auto_login())
        self.assertEqual(flow.refresh_token, 'new-refresh')
        context = flow.export_context()
        self.assertEqual(context['device'], DEVICE)
        rebuilt = AppLoginSession.from_credentials({'cookie': flow.cookie, 'phone': PHONE,
                                                   'profile': flow.user_info, 'app_context': context})
        self.assertEqual(rebuilt.device, DEVICE)
        self.assertEqual(rebuilt.xk, 'phone-xk')
        self.assertEqual(rebuilt.refresh_token, 'new-refresh')

    def test_invalidated_session_re_signs_even_without_a_device_profile(self):
        flow = AppLoginSession(phone=PHONE, xk='saved-xk', cookie='JSESSIONID=old')
        def response(path, body):
            if path == REFRESH_PATH:
                return 200, {'retCode': '420000'}, {}
            self.assertEqual(path, AUTO_LOGIN_PATH)
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=fresh'}}, {}
        flow.call = Mock(side_effect=response)
        self.assertIn('JSESSIONID=fresh', flow.refresh())
        self.assertEqual([item.args[0] for item in flow.call.call_args_list], [REFRESH_PATH, AUTO_LOGIN_PATH])
        self.assertEqual(flow.device['xk'], 'saved-xk')

    def test_re_sign_that_still_needs_verification_asks_for_a_login_once(self):
        flow = AppLoginSession(phone=PHONE, xk='saved-xk', cookie='JSESSIONID=old')
        flow.call = Mock(return_value=(200, {'retCode': '420000'}, {}))
        with self.assertRaises(AppCredentialError) as raised:
            flow.refresh()
        self.assertTrue(raised.exception.login_required)
        self.assertEqual(len(flow.call.call_args_list), 2)

    def test_re_sign_rate_limit_stays_retryable_instead_of_demanding_a_login(self):
        flow = AppLoginSession(phone=PHONE, xk='saved-xk', cookie='JSESSIONID=old')
        def response(path, body):
            return 200, {'retCode': '420000' if path == REFRESH_PATH else '233031'}, {}
        flow.call = Mock(side_effect=response)
        with self.assertRaises(AppLoginError) as raised:
            flow.refresh()
        self.assertNotIsInstance(raised.exception, AppCredentialError)
        self.assertEqual(raised.exception.code, '233031')

    def test_rejected_device_falls_back_to_token_renewal_and_stops_retrying_for_a_while(self):
        flow = self.flow(cookie='JSESSIONID=old; UID=u', refresh_token='rt')
        calls = []
        def response(path, body):
            calls.append(path)
            if path == REFRESH_PATH:
                return 200, {'retCode': '410000'}, {}
            if path == AUTO_LOGIN_PATH:
                return 200, {'retCode': '420000'}, {}
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=renewed'}}, {}
        flow.call = Mock(side_effect=response)
        self.assertIn('JSESSIONID=renewed', flow.refresh())
        self.assertEqual(calls, [REFRESH_PATH, AUTO_LOGIN_PATH, AUTH_REFRESH_PATH])

        calls.clear()
        self.assertIn('JSESSIONID=renewed', flow.refresh())
        self.assertEqual(calls, [REFRESH_PATH, AUTH_REFRESH_PATH])

    def test_sms_login_fixes_this_device_identity_so_it_can_re_sign_later(self):
        flow = AppLoginSession(phone=PHONE, xk='machine-xk')
        flow.sms_sent_at = time.monotonic()
        def response(path, body):
            self.assertEqual(path, '/biz-orange/LN/uamsmscode/login')
            flow.cookie = 'JSESSIONID=live; UID=u'
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=live; UID=u',
                          'refreshToken': 'rt', 'provinceCode': '851', 'cityCode': '0853'}}, {}
        flow.call = Mock(side_effect=response)
        flow.login(PHONE, '123456')

        self.assertEqual(flow.device['xk'], 'machine-xk')
        self.assertEqual(flow.device['tel'], PHONE)
        self.assertEqual((flow.device['prov'], flow.device['city']), ('851', '0853'))
        self.assertTrue(flow.device['cid'])

        # 手机重新登录把这条会话作废后：现签恢复，不再用 refreshToken 走凭证登录顶回去
        flow.call = Mock(side_effect=lambda path, body: (
            200, {'retCode': '410000'} if path == REFRESH_PATH
            else {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=fresh'}}, {}))
        self.assertIn('JSESSIONID=fresh', flow.refresh())
        self.assertEqual([item.args[0] for item in flow.call.call_args_list], [REFRESH_PATH, AUTO_LOGIN_PATH])

    def test_a_re_signing_result_is_reused_for_a_minute_instead_of_hitting_the_gateway(self):
        first = self.flow()
        first.call = Mock(return_value=(200, {'retCode': '000000',
                                              'rspBody': {'cookie': 'JSESSIONID=fresh; UID=u'}}, {}))
        self.assertIn('JSESSIONID=fresh', first.auto_login())

        second = self.flow()
        second.call = Mock()
        self.assertIn('JSESSIONID=fresh', second.auto_login())
        second.call.assert_not_called()

        login_module._AUTO_LOGIN_CACHE[PHONE] = (time.time() - login_module.AUTO_LOGIN_REUSE_SECONDS - 1,
                                                 'JSESSIONID=stale')
        third = self.flow()
        third.call = Mock(return_value=(200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=newer'}}, {}))
        self.assertIn('JSESSIONID=newer', third.auto_login())
        third.call.assert_called_once()

    def test_a_dead_session_drops_the_cached_cookie_before_re_signing(self):
        flow = self.flow(cookie='JSESSIONID=old; UID=u')
        login_module._AUTO_LOGIN_CACHE[PHONE] = (time.time(), 'JSESSIONID=old; UID=u')
        def response(path, body):
            if path == REFRESH_PATH:
                return 200, {'retCode': '410000'}, {}
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=fresh'}}, {}
        flow.call = Mock(side_effect=response)
        self.assertIn('JSESSIONID=fresh', flow.refresh())
        self.assertEqual([item.args[0] for item in flow.call.call_args_list], [REFRESH_PATH, AUTO_LOGIN_PATH])

    def test_expired_session_prefers_re_signing_over_replaying_the_refresh_token(self):
        flow = self.flow(cookie='JSESSIONID=old; UID=u', refresh_token='stale-refresh')
        def response(path, body):
            if path == '/biz-orange/DN/refreshSession':
                return 200, {'retCode': '410000'}, {}
            self.assertEqual(path, AUTO_LOGIN_PATH)
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=fresh'}}, {}
        flow.call = Mock(side_effect=response)
        self.assertIn('JSESSIONID=fresh', flow.refresh())
        self.assertEqual([item.args[0] for item in flow.call.call_args_list],
                         ['/biz-orange/DN/refreshSession', AUTO_LOGIN_PATH])

    def test_expired_session_without_refresh_token_re_signs_instead_of_asking_for_sms(self):
        flow = self.flow(cookie='JSESSIONID=old; UID=u')
        def response(path, body):
            if path == '/biz-orange/DN/refreshSession':
                return 200, {'retCode': '410000'}, {}
            self.assertEqual(path, AUTO_LOGIN_PATH)
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=fresh'}}, {}
        flow.call = Mock(side_effect=response)
        self.assertIn('JSESSIONID=fresh', flow.refresh())

        self.assertEqual([item.args[0] for item in flow.call.call_args_list],
                         ['/biz-orange/DN/refreshSession', AUTO_LOGIN_PATH])

    def test_auto_login_requires_the_phone_identity_and_keeps_the_old_cookie_on_failure(self):
        empty = AppLoginSession(phone=PHONE)
        with self.assertRaises(AppLoginError):
            empty.auto_login()
        flow = self.flow(cookie='JSESSIONID=old; UID=u')
        flow.call = Mock(return_value=(200, {'retCode': '214100'}, {}))
        with self.assertRaises(AppLoginError) as raised:
            flow.auto_login()
        self.assertIn('214100', str(raised.exception))
        self.assertEqual(flow.cookie, 'JSESSIONID=old; UID=u')

    def test_risk_code_pauses_re_sign_without_repeated_gateway_calls(self):
        flow = self.flow(cookie='JSESSIONID=old; UID=u', refresh_token='rt')
        def response(path, body):
            if path == REFRESH_PATH:
                return 200, {'retCode': '410000'}, {}
            self.assertEqual(path, AUTO_LOGIN_PATH)
            return 200, {'retCode': '214100'}, {}
        flow.call = Mock(side_effect=response)
        with self.assertRaises(AppLoginError) as first:
            flow.refresh()
        self.assertEqual(first.exception.code, '214100')
        with self.assertRaises(AppLoginError) as second:
            flow.refresh()
        self.assertEqual(second.exception.code, '214100')
        self.assertGreater(second.exception.retry_after, 0)
        self.assertEqual(sum(item.args[0] == AUTO_LOGIN_PATH for item in flow.call.call_args_list), 1)


class DeviceSummaryTests(unittest.TestCase):
    def setUp(self):
        login_module._AUTO_LOGIN_CACHE.clear()

    def test_public_exposes_a_masked_device_summary(self):
        from workspace.accounts.pool import SavedLogin
        imported = SavedLogin('a' * 32, PHONE, 'JSESSIONID=x', {}, '',
                              app_context={'device': dict(DEVICE, source='import')})
        self.assertEqual(imported.public()['device'], '真机档案 · MEIZU 21 · Android 14 · APP 12.5.4')
        local = SavedLogin('b' * 32, PHONE, 'JSESSIONID=x', {}, '', app_context={'device': {
            'sn': 'Xiaomi 2210132C', 'sv': '16', 'cv': '12.5.6', 'source': 'local'}})
        self.assertEqual(local.public()['device'], '本机新建设备 · Xiaomi 2210132C · Android 16 · APP 12.5.6')
        self.assertEqual(SavedLogin('c' * 32, PHONE, 'JSESSIONID=x', {}, '').public()['device'], '')


class DeviceLoginRouteTests(unittest.TestCase):
    def setUp(self):
        login_module._AUTO_LOGIN_CACHE.clear()
        from workspace_test_support import create_app
        self.app = create_app()
        self.app.testing = True
        self.http = self.app.test_client()
        self.http.get('/')
        self.app.extensions['feature_control'].set_enabled('lingxi', False)

    def test_importing_the_phone_profile_logs_in_without_sending_any_sms(self):
        def success(path, payload):
            self.assertEqual(path, AUTO_LOGIN_PATH)
            self.assertEqual(payload['pageUrl'], 'ZF10000')
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=private-cookie',
                          'refreshToken': 'rt'}}, {}
        with patch.object(AppLoginSession, 'call', side_effect=success) as send:
            response = self.http.post('/api/logins/auto', json={'phone': PHONE, 'device': PROFILE})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        self.assertEqual(len(self.http.get('/api/logins').json['accounts']), 1)
        paths = [item.args[0] for item in send.call_args_list]
        self.assertEqual(paths[0], AUTO_LOGIN_PATH)
        self.assertNotIn(INIT_PATH, paths)
        self.assertNotIn(SEND_SMS_PATH, paths)
        text = response.get_data(as_text=True)
        for secret in (PROFILE['xk'], 'private-cookie', PHONE):
            self.assertNotIn(secret, text)

    def test_har_auto_login_request_is_parsed_without_sms(self):
        body = dict(PROFILE['template'])
        body.update({'url': PROFILE['url'], 'xk': PROFILE['xk']})
        har = {'log': {'entries': [{
            'startedDateTime': '2026-12-08T09:49:00.000Z',
            'request': {
                'method': 'POST',
                'url': PROFILE['url'],
                'postData': {'mimeType': 'application/json', 'text': json.dumps(body)},
            },
        }]}}
        def success(path, payload):
            self.assertEqual(path, AUTO_LOGIN_PATH)
            self.assertEqual(payload['imei'], 'oaid:unit')
            return 200, {'retCode': '000000', 'rspBody': {'cookie': 'JSESSIONID=har-cookie'}}, {}
        with patch.object(AppLoginSession, 'call', side_effect=success) as send:
            response = self.http.post('/api/logins/auto',
                                      json={'phone': PHONE, 'device': json.dumps(har)})
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
        paths = [item.args[0] for item in send.call_args_list]
        self.assertEqual(paths[0], AUTO_LOGIN_PATH)
        self.assertNotIn(INIT_PATH, paths)
        self.assertNotIn(SEND_SMS_PATH, paths)

    def test_har_without_auto_login_request_is_rejected(self):
        with patch.object(AppLoginSession, 'call') as send:
            response = self.http.post('/api/logins/auto',
                                      json={'phone': PHONE, 'device': json.dumps({'log': {'entries': []}})})
        self.assertEqual(response.status_code, 400)
        self.assertIn('autoLogin', response.json['error'])
        send.assert_not_called()

    def test_device_profile_without_xk_is_rejected_before_any_network_call(self):
        with patch.object(AppLoginSession, 'call') as send:
            response = self.http.post('/api/logins/auto',
                                      json={'phone': PHONE, 'device': '{"phone":"13800000000"}'})
        self.assertEqual(response.status_code, 400)
        send.assert_not_called()

    def test_submitting_without_a_profile_is_rejected_before_any_network_call(self):
        with patch.object(AppLoginSession, 'call') as send:
            result = self.http.post('/api/logins/auto', json={'phone': PHONE})
        self.assertEqual(result.status_code, 400)
        self.assertIn('设备档案', result.json['error'])
        send.assert_not_called()


if __name__ == '__main__':
    unittest.main()
