import unittest
from unittest.mock import Mock

from activities.hebao.client import HebaoClient, HebaoError, parse_authorization
from activities.hebao.scheduler import HebaoScheduler


class Response:
    def __init__(self, value, status_code=200):
        self._value = value
        self.status_code = status_code

    def json(self):
        return self._value


def ok(body):
    return {'msgCd': 'MKM00000', 'body': body}


class HebaoClientTests(unittest.TestCase):
    def authorization(self):
        return {'cookie': 'act_sid=act-1; BSFIT_DEVICEID=dfp-1', 'sso_token': 'sso-1',
                'op_dfp': 'dfp-1', 'act_sid': 'act-1'}

    def client(self, responses):
        session = Mock()
        session.headers = {}
        session.request = Mock(side_effect=responses)
        client = HebaoClient(self.authorization(), session=session, randint=lambda a, b: 1)
        return client, session

    def test_cookie_only_authorized_without_sso_token(self):
        client = HebaoClient({'cookie': 'act_sid=act-1; BSFIT_DEVICEID=dfp-1'})
        self.assertTrue(client.authorized)
        self.assertEqual(client.sso_token, '')

    def test_query_uses_cookie_without_login_when_valid(self):
        client, session = self.client([Response(ok({'loginFlag': True, 'daySignFlag': True}))])
        with client.connect():
            body = client.index('sign-exchange')
        self.assertTrue(body['daySignFlag'])
        self.assertEqual(session.request.call_count, 1)
        self.assertTrue(session.request.call_args[0][1].endswith('/signExchange/index'))

    def test_mkm50251_triggers_single_sso_token_login_then_retry(self):
        client, session = self.client([
            Response(ok({'loginFlag': False})),
            Response(ok({'jrnNo': 'ACT6262', 'loginFlag': True, 'checkTokenFlag': True})),
            Response(ok({'loginFlag': True, 'daySignFlag': True})),
        ])
        with client.connect():
            body = client.index('sign-exchange')
        self.assertTrue(body['daySignFlag'])
        paths = [call[0][1].rsplit('/activities/v1/', 1)[-1] for call in session.request.call_args_list]
        self.assertEqual(paths, ['signExchange/index', 'login-common/ssoTokenLogin', 'signExchange/index'])

    def test_no_sso_token_raises_auth_required_without_auto_relogin(self):
        session = Mock()
        session.headers = {}
        session.request = Mock(return_value=Response(ok({'loginFlag': False})))
        client = HebaoClient({'cookie': 'act_sid=act-1; BSFIT_DEVICEID=dfp-1'}, session=session)
        with client.connect():
            with self.assertRaises(HebaoError) as raised:
                client.index('sign-exchange')
        self.assertEqual(raised.exception.code, 'HEBAO_AUTH_REQUIRED')
        self.assertEqual(session.request.call_count, 1)

    def test_write_never_auto_relogs(self):
        client, session = self.client([Response({'msgCd': 'MKM50251', 'msgInfo': '请先登录'})])
        with client.connect():
            with self.assertRaises(HebaoError) as raised:
                client.sign()
        self.assertEqual(raised.exception.code, 'HEBAO_AUTH_REQUIRED')
        self.assertEqual(session.request.call_count, 1)

    def test_pcd10001_also_triggers_auth_required(self):
        session = Mock()
        session.headers = {}
        session.request = Mock(return_value=Response({'msgCd': 'PCD10001'}))
        client = HebaoClient({'cookie': 'act_sid=act-1; BSFIT_DEVICEID=dfp-1'}, session=session)
        with client.connect():
            with self.assertRaises(HebaoError) as raised:
                client.index('sign-exchange')
        self.assertEqual(raised.exception.code, 'HEBAO_AUTH_REQUIRED')
        self.assertEqual(session.request.call_count, 1)


class SchedulerObserveTests(unittest.TestCase):
    def setUp(self):
        self.storage = Mock()
        self.storage.load_activity_data.return_value = {}
        self.scheduler = HebaoScheduler(lambda: [], lambda login_id: None, self.storage)

    def test_one_activity_failure_does_not_hide_others(self):
        client = Mock()
        client.index.return_value = {'loginFlag': True, 'daySignFlag': True, 'monthlySignAwardFlag': False}
        client.query_my_prize_info.side_effect = [
            HebaoError('未授权', 'HEBAO_AUTH_REQUIRED', 401),
            {'receiveFlag': False},
        ]
        observation = self.scheduler._observe(client)
        self.assertTrue(observation['sign-exchange']['day_signed'])
        self.assertEqual(observation['lead-generation']['error'], 'HEBAO_AUTH_REQUIRED')
        self.assertFalse(observation['lead-generation']['known'])
        self.assertFalse(observation['new-year-red-packet']['received'])

    def test_authorization_allows_cookie_without_sso_token(self):
        self.storage.load_credentials.return_value = {
            'cookie': 'act_sid=act-1; BSFIT_DEVICEID=dfp-1', 'sso_token': '',
        }
        auth = self.scheduler.authorization('a')
        self.assertEqual(auth['act_sid'], 'act-1')
        self.assertEqual(auth['sso_token'], '')
        self.scheduler.save_authorization('a', 'act_sid=act-2; BSFIT_DEVICEID=dfp-2')
        self.assertEqual(self.storage.save_credentials.call_args[0][2]['act_sid'], 'act-2')


if __name__ == '__main__':
    unittest.main()
