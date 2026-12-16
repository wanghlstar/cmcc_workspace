from urllib.parse import parse_qsl, urlsplit

from workspace.http_transport import requests


def valid_wecom_url(url):
    if not isinstance(url, str) or not url or len(url) > 2048:
        return False
    if any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url):
        return False
    if '#' in url:
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != 'https' or parts.hostname != 'qyapi.weixin.qq.com':
        return False
    if parts.username is not None or parts.password is not None or port not in (None, 443):
        return False
    if parts.path != '/cgi-bin/webhook/send':
        return False
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    return len(pairs) == 1 and pairs[0][0] == 'key' and bool(pairs[0][1])


class WeComNotifier:
    def __init__(self, session_factory=None):
        self.session_factory = session_factory or (lambda: requests.Session())

    def send(self, url, content):
        if not valid_wecom_url(url):
            return {'ok': False, 'error': '企业微信机器人地址未配置或格式无效'}
        try:
            with self.session_factory() as session:
                response = session.post(url, json={
                    'msgtype': 'markdown_v2',
                    'markdown_v2': {'content': content},
                }, timeout=10)
        except Exception:
            return {'ok': False, 'error': '企业微信推送请求失败'}
        try:
            result = response.json()
            ok = (response.status_code == 200
                  and isinstance(result, dict)
                  and result.get('errcode') == 0)
        except Exception:
            ok = False
        if not ok:
            return {'ok': False, 'error': '企业微信推送失败'}
        return {'ok': True, 'error': ''}

    def success_text(self, *, account, name, amount_text, used_mb, cap_mb, at):
        return (f'**卡券自动兑换成功**\n'
                f'> 账号：{account}\n'
                f'> 卡券：{name}\n'
                f'> 额度：{amount_text}\n'
                f'> 今日流量：{used_mb}/{cap_mb}MB\n'
                f'> 时间：{at}')
