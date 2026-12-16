import unittest

from features.coupons.auto_notify import WeComNotifier, valid_wecom_url


class FakeResponse:
    def __init__(self, status_code=200, payload=None, json_error=None):
        self.status_code = status_code
        self.payload = payload
        self.json_error = json_error

    def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload


class FakeSession:
    def __init__(self, response=None, error=None, owner=None):
        self.response = response
        self.error = error
        self.owner = owner
        self.calls = []
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self

    def __exit__(self, *args):
        self.exited = True
        return False

    def post(self, url, **options):
        self.calls.append((url, options))
        if self.error is not None:
            raise self.error
        return self.response


class WeComUrlTests(unittest.TestCase):
    def test_accepts_official_webhook_url(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc-def_123'
        self.assertTrue(valid_wecom_url(url))

    def test_accepts_default_https_port(self):
        url = 'https://qyapi.weixin.qq.com:443/cgi-bin/webhook/send?key=abc'
        self.assertTrue(valid_wecom_url(url))

    def test_rejects_invalid_urls(self):
        cases = [
            None,
            '',
            'plain-text',
            123,
            'http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc',
            'https://example.com/cgi-bin/webhook/send?key=abc',
            'https://qyapi.weixin.qq.com.evil.example/cgi-bin/webhook/send?key=abc',
            'https://evil.example/qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/other?key=abc',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc&extra=1',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc&key=def',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?other=abc',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc#frag',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc#',
            'https://user:pass@qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc',
            'https://qyapi.weixin.qq.com:8443/cgi-bin/webhook/send?key=abc',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc\n',
            ' https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc\t',
            'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=' + 'a' * 2010,
        ]
        for url in cases:
            with self.subTest(url=url):
                self.assertFalse(valid_wecom_url(url))


class WeComNotifierTests(unittest.TestCase):
    def make_notifier(self, response=None, error=None, factory_error=None):
        state = {}

        def factory():
            state['calls'] = state.get('calls', 0) + 1
            if factory_error is not None:
                raise factory_error
            return FakeSession(response=response, error=error, owner=state)

        return WeComNotifier(session_factory=factory), state

    def test_send_posts_markdown_v2_and_accepts_errcode_zero(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        content = '**卡券自动兑换成功**\n> 卡券：100MB流量日包券'
        sessions = []

        class TrackingSession(FakeSession):
            def __init__(self):
                super().__init__(response=FakeResponse(200, {'errcode': 0, 'errmsg': 'ok'}))
                sessions.append(self)

        notifier = WeComNotifier(session_factory=TrackingSession)
        result = notifier.send(url, content)

        self.assertEqual(result, {'ok': True, 'error': ''})
        self.assertEqual(len(sessions), 1)
        self.assertTrue(sessions[0].entered)
        self.assertTrue(sessions[0].exited)
        self.assertEqual(sessions[0].calls, [(url, {
            'json': {'msgtype': 'markdown_v2', 'markdown_v2': {'content': content}},
            'timeout': 10,
        })])

    def test_send_non_200_fails(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        notifier, _ = self.make_notifier(response=FakeResponse(500, {'errcode': 0}))
        result = notifier.send(url, 'content')
        self.assertFalse(result['ok'])
        self.assertTrue(result['error'])
        self.assertNotIn('secret-key', result['error'])
        self.assertNotIn('key=', result['error'])
        self.assertNotIn(url, result['error'])

    def test_send_nonzero_errcode_fails(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        notifier, _ = self.make_notifier(response=FakeResponse(200, {'errcode': 93000, 'errmsg': 'bad'}))
        result = notifier.send(url, 'content')
        self.assertFalse(result['ok'])
        self.assertTrue(result['error'])
        self.assertNotIn('secret-key', result['error'])

    def test_send_string_errcode_fails(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        notifier, _ = self.make_notifier(response=FakeResponse(200, {'errcode': '0'}))
        self.assertFalse(notifier.send(url, 'content')['ok'])

    def test_send_invalid_json_and_non_dict_fail(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        for payload, error in (
            (None, ValueError('not json')),
            ({'errcode': 0}, None),
        ):
            with self.subTest(payload=payload, error=error):
                response = FakeResponse(200, payload, json_error=error)
                if error is None:
                    response.payload = [0]
                notifier, _ = self.make_notifier(response=response)
                result = notifier.send(url, 'content')
                self.assertFalse(result['ok'])
                self.assertTrue(result['error'])

    def test_send_request_exception_returns_failure_without_key(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        notifier, _ = self.make_notifier(error=OSError('network down'))
        result = notifier.send(url, 'content')
        self.assertEqual(result['ok'], False)
        self.assertTrue(result['error'])
        self.assertNotIn('secret-key', result['error'])
        self.assertNotIn('network down', result['error'])

    def test_send_session_factory_exception_returns_failure(self):
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        notifier, _ = self.make_notifier(factory_error=RuntimeError('boom'))
        result = notifier.send(url, 'content')
        self.assertFalse(result['ok'])
        self.assertTrue(result['error'])
        self.assertNotIn('secret-key', result['error'])

    def test_send_invalid_url_does_not_create_session(self):
        state = {'calls': 0}

        def factory():
            state['calls'] += 1
            return FakeSession(response=FakeResponse(200, {'errcode': 0}))

        notifier = WeComNotifier(session_factory=factory)
        bad = 'https://evil.example/cgi-bin/webhook/send?key=secret-key'
        result = notifier.send(bad, 'content')
        self.assertFalse(result['ok'])
        self.assertTrue(result['error'])
        self.assertEqual(state['calls'], 0)
        self.assertNotIn('secret-key', result['error'])
        self.assertNotIn('evil.example', result['error'])

    def test_success_text_format_and_sensitive_fields(self):
        notifier = WeComNotifier(session_factory=lambda: FakeSession())
        url = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret-key'
        text = notifier.success_text(
            account='138****0001', name='100MB流量日包券', amount_text='100MB',
            used_mb=100, cap_mb=1024, at='2026-12-14 08:05:00',
        )
        self.assertEqual(text, (
            '**卡券自动兑换成功**\n'
            '> 账号：138****0001\n'
            '> 卡券：100MB流量日包券\n'
            '> 额度：100MB\n'
            '> 今日流量：100/1024MB\n'
            '> 时间：2026-12-14 08:05:00'
        ))
        self.assertNotIn('尾号', text)
        self.assertNotIn('13800001234', text)
        self.assertNotIn('1380000', text)
        self.assertNotIn('654321', text)
        self.assertNotIn('key=', text)
        self.assertNotIn('secret-key', text)
        self.assertNotIn(url, text)
        self.assertNotIn('qyapi.weixin.qq.com', text)


if __name__ == '__main__':
    unittest.main()
