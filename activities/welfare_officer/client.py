"""灵犀福利官：自动完成当日打卡，按周累计 3/5/7 天领取 0.5/2/3 元话费兑换券。"""
from __future__ import annotations

from datetime import datetime
import html
import json
import re
import secrets
import uuid
from urllib.parse import parse_qs, urlsplit

from activities.diy.client import DiyClient, DiyError, read_code
from features.lingxi.client import CHAT_URL, LingxiError, chat_lines, parse_sse
from recharge.cmcc import APP_UA, SHANGHAI
from workspace.feature_runtime import feature_running
from workspace.http_transport import CurlHttpVersion, RequestException, requests

ENTRY = ('https://wx.10086.cn/qwhdhub/diy-client/1126095600'
         '?A_C_CODE=2klZWiQDtZ&channelId=P00000119582&yx=1608082001')
API = '/qwhdhub/api/diyLxWelfareOfficer'
LEVELS = ((1, 3, '0.5元话费兑换券'), (2, 5, '2元话费兑换券'), (3, 7, '3元话费兑换券'))
WEEKDAY_NAMES = ('MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY', 'SATURDAY', 'SUNDAY')
WEEKDAY_LABELS = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
DAY_CHANNELS = {1: 'TUESDAY_ACTIVITY', 2: 'WEDNESDAY_ACTIVITY',
                5: 'SATURDAY_ACTIVITY', 6: 'SUNDAY_ACTIVITY'}
SUPPORTED_WEEKDAYS = frozenset(DAY_CHANNELS) | {0}
REQUEST_TEXT = '我要参加【灵犀福利官】活动'
SDK_APPKEY = 'zgydAppSDK'
COC_ORIGIN = 'https://dev.coc.10086.cn'
COC_BASE = COC_ORIGIN + '/coc3/coc3-market-activity'
COC_LOGIN = COC_ORIGIN + '/coc3/gr/login/ssoRights/userLoginV2'


class WelfareOfficerError(DiyError):
    pass


def _clock_link(value) -> str:
    if isinstance(value, dict):
        for item in value.values():
            found = _clock_link(item)
            if found:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _clock_link(item)
            if found:
                return found
    elif isinstance(value, str) and 'lingxi_sign_token=' in value:
        url = html.unescape(value.strip())
        parts = urlsplit(url)
        host = parts.hostname or ''
        if (parts.scheme == 'https' and (host == '10086.cn' or host.endswith('.10086.cn'))
                and parse_qs(parts.query).get('lingxi_sign_token')):
            return url
    return ''


def parse_clock_link(text: str) -> tuple[str, str]:
    for match in re.finditer(r'<card>\s*', text):
        try:
            value, _ = json.JSONDecoder().raw_decode(text[match.end():])
        except ValueError:
            continue
        url = _clock_link(value)
        if url:
            break
    else:
        match = re.search(r'https?://[^\s"<>]+lingxi_sign_token=[^\s"<>]+', text)
        url = html.unescape(match.group(0)) if match else ''
    if not url:
        raise WelfareOfficerError('灵犀回复中未找到今日福利官打卡链接。', 'CLOCK_LINK_MISSING', 409)
    token = (parse_qs(urlsplit(url).query).get('lingxi_sign_token') or [''])[0]
    if not token or any(ch in token for ch in '\r\n\t '):
        raise WelfareOfficerError('福利官打卡链接缺少有效令牌。', 'CLOCK_TOKEN_INVALID', 409)
    return token, url


def _chat_payload(message: str) -> dict:
    ext = {'screenState': '0', 'entranceType': '前置触点-灵犀福利官',
           'envClass': '灵犀福利官首页-主流程', 'pCode': 'P00000154511',
           'userAsk': message, 'messageType': 'recommend'}
    return {
        'sessionId': secrets.token_hex(16),
        'msg': message,
        'type': 100,
        'requestId': str(uuid.uuid4()),
        'tokenId': '',
        'extInfo': {
            'callId': 'lingxi' + secrets.token_hex(13),
            'device': {'netType': '', 'osType': '', 'appVersion': '', 'phoneBrand': ''},
            'scene': {'brand': '', 'initPageUrl': '', 'latestPageUrl': '',
                      'pageTitle': '', 'pageType': '', 'ext': ext},
            'productExplain': [], 'orderExplain': [], 'location': {},
            'uiState': 'HalfScreen',
        },
        'videoEnabled': True,
        'inputType': 'Auto',
    }


class WelfareOfficerClient(DiyClient):
    def __init__(self, credentials_provider, *, lingxi_token=None, now=None, **kwargs):
        super().__init__(credentials_provider, **kwargs)
        self.lingxi_token = lingxi_token
        self.now = now or (lambda: datetime.now(SHANGHAI))

    def _lingxi_clock_link(self, auth_code: str) -> tuple[str, str]:
        if not feature_running():
            raise WelfareOfficerError('灵犀福利官已停止。', 'STOPPED', 409)
        if (not isinstance(auth_code, str) or not auth_code.strip()
                or any(ch in auth_code for ch in '\r\n')):
            raise WelfareOfficerError('灵犀授权缺失或格式不正确。', 'LINGXI_AUTH_REQUIRED', 401)
        if not callable(self.lingxi_token):
            raise WelfareOfficerError('尚未配置灵犀授权。', 'LINGXI_AUTH_REQUIRED', 401)
        response = None
        parts: list[str] = []
        session = requests.Session(impersonate='chrome')
        try:
            response = session.post(
                CHAT_URL, json=_chat_payload(REQUEST_TEXT),
                headers={'Content-Type': 'application/json', 'Accept': 'text/event-stream',
                         'authToken': auth_code, 'sdkAppkey': SDK_APPKEY,
                         'Origin': 'https://wx.10086.cn/', 'Referer': 'https://wx.10086.cn/',
                         'Cache-Control': 'no-cache'},
                timeout=(10, 30), http_version=CurlHttpVersion.V1_1,
                allow_redirects=False, stream=True,
            )
            if response.status_code in (401, 403):
                raise WelfareOfficerError('灵犀授权已失效，请重新登录共享账号。', 'LINGXI_AUTH_REQUIRED', 401)
            if response.status_code != 200:
                raise WelfareOfficerError('灵犀聊天返回 HTTP %s' % response.status_code, 'UPSTREAM_HTTP')
            for _event, raw in parse_sse(chat_lines(response)):
                if raw.strip() == '[DONE]':
                    break
                try:
                    item = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                code = str(item.get('code'))
                if code in ('401', '403'):
                    raise WelfareOfficerError('灵犀授权已失效，请重新登录共享账号。', 'LINGXI_AUTH_REQUIRED', 401)
                if code != '0':
                    continue
                part = item.get('data')
                if not isinstance(part, dict):
                    continue
                content = part.get('content')
                if isinstance(content, str):
                    parts.append(content)
                elif isinstance(content, (dict, list)):
                    parts.append(json.dumps(content, ensure_ascii=False))
        except (RequestException, LingxiError, ValueError, OSError) as error:
            raise WelfareOfficerError('灵犀聊天请求失败：' + str(error)[:120], 'LINGXI_NETWORK') from error
        finally:
            if response is not None:
                response.close()
            session.close()
        return parse_clock_link('\n'.join(parts))

    def _coc_sign_record(self, token: str, url: str) -> str:
        snapshot = self._snapshot()
        with requests.Session(impersonate='chrome') as client:
            client.headers.update({'User-Agent': APP_UA, 'Origin': COC_ORIGIN,
                                   'Referer': url, 'Content-Type': 'application/json;charset=UTF-8'})
            try:
                login = client.post(COC_LOGIN, json={
                    'ticket': snapshot['cookie'], 'ticketType': 11, 'businessType': 'RIGHTS_MARKET',
                    'wxoaType': '', 'm1': '', 'm2': '', 's1': '', 's2': '', 'from': '',
                    'jsid': snapshot['cookie'],
                }, timeout=(10, 25))
                payload = login.json()
                phone = (payload.get('data') or {}).get('token') if isinstance(payload, dict) else None
                if not phone:
                    return '官方活动登录未返回令牌'
                response = client.post(COC_BASE + '/cmpp-manage/task/insertSignRecord',
                                       json={'token': token}, headers={'phone': phone},
                                       timeout=(10, 25))
                body = response.json()
            except (RequestException, ValueError) as error:
                raise WelfareOfficerError('官方打卡请求失败：' + str(error)[:120], 'COC_NETWORK') from error
        if not isinstance(body, dict):
            return '官方打卡响应格式异常'
        if body.get('resultCode') in (0, -9014):
            return ''
        return str(body.get('msg') or body.get('resultCode') or '官方未确认打卡')

    def _clock_in(self, client, referer, weekday: int) -> str:
        if weekday != 0 and weekday not in DAY_CHANNELS:
            return '今日（%s）暂不支持自动打卡' % WEEKDAY_LABELS[weekday]
        try:
            token, url = self._lingxi_clock_link(self.lingxi_token())
            if weekday == 0:
                return self._coc_sign_record(token, url)
            channel = DAY_CHANNELS[weekday]
            result = self._call(client, url,
                API + '/diyFinishClockIn?enableSessionTokenTrust=true',
                method='POST', body={'lxParam': token, 'channelName': channel}, writing=True)
        except (WelfareOfficerError, DiyError, LingxiError) as error:
            return str(error)
        if not isinstance(result, dict):
            return '官方打卡响应格式异常'
        if result.get('code') == 'SUCCESS' and isinstance(result.get('data'), dict) \
                and result['data'].get('status') is True:
            return ''
        if result.get('msg') == '今日已打卡':
            return ''
        return str(result.get('msg') or result.get('code') or '官方未确认打卡')

    def run(self, entry=ENTRY):
        with self.session(entry) as (client, referer):
            clock = read_code(self._call(client, referer,
                API + '/diyQueryClockInRecordList', method='POST', body={}),
                stage='福利官打卡记录')
            catalog = read_code(self._call(client, referer, API + '/diyQueryAllPrize'),
                stage='福利官奖品目录')
            mine = read_code(self._call(client, referer, API + '/diyQueryPrizeList',
                method='POST', body={}), stage='福利官已领奖品')
            rows = clock if isinstance(clock, list) else []
            count = sum(1 for row in rows if isinstance(row, dict) and row.get('status'))
            mine_rows = [row for row in (mine if isinstance(mine, list) else [])
                         if isinstance(row, dict)]
            claimed = {int(str(row.get('level'))) for row in mine_rows
                       if str(row.get('level', '')).isdigit()}
            claimed_status = {int(str(row.get('level'))): str(row.get('couponStatus') or '').upper()
                              for row in mine_rows if str(row.get('level', '')).isdigit()}
            prizes = catalog if isinstance(catalog, list) else []
            messages, claimed_now = [], []
            weekday = self.now().weekday()
            today_name = WEEKDAY_NAMES[weekday]
            today_checked = any(isinstance(row, dict) and row.get('weekData') == today_name
                                and row.get('status') is True for row in rows)
            first_threshold = LEVELS[0][1]
            if 1 not in claimed and count < first_threshold and not today_checked:
                if weekday not in SUPPORTED_WEEKDAYS:
                    messages.append('今日（%s）暂不支持自动打卡' % WEEKDAY_LABELS[weekday])
                else:
                    error = self._clock_in(client, referer, weekday)
                    try:
                        clock = read_code(self._call(client, referer,
                            API + '/diyQueryClockInRecordList', method='POST', body={}),
                            stage='福利官打卡复查')
                        rows = clock if isinstance(clock, list) else []
                        count = sum(1 for row in rows if isinstance(row, dict) and row.get('status'))
                        today_checked = any(isinstance(row, dict) and row.get('weekData') == today_name
                                            and row.get('status') is True for row in rows)
                    except DiyError as verify_error:
                        messages.append('今日打卡复查失败：%s' % verify_error)
                    if today_checked:
                        messages.append('今日打卡成功')
                    elif error:
                        messages.append('今日打卡失败：%s' % error)
                    else:
                        messages.append('今日打卡接口已返回，但复查未确认')
            for level, threshold, default_name in LEVELS:
                name = next((str(row.get('name') or '') for row in prizes
                             if isinstance(row, dict) and row.get('level') == level), default_name)
                if level in claimed:
                    status = claimed_status.get(level)
                    if status == 'NO_STOCK':
                        messages.append('%s：已抢光' % name)
                    elif status == 'EXPIRED':
                        messages.append('%s：已过期' % name)
                    elif status == 'USED':
                        messages.append('%s：已使用' % name)
                    else:
                        messages.append('%s：已领取' % name)
                    continue
                if count < threshold:
                    continue
                try:
                    result = read_code(self._call(client, referer, API + '/diyLotterySafely',
                        method='POST', body={'level': level, 'batchFlag': False}, writing=True),
                        stage='领取福利官奖品', writing=True)
                except DiyError as error:
                    if error.code in ('NOT_WON', 'EXPIRED', 'SOLD_OUT'):
                        messages.append('%s：%s' % (name, error))
                        continue
                    raise
                first = result[0] if isinstance(result, list) and result and isinstance(result[0], dict) else {}
                if first.get('claimStatus') == 'NO_STOCK':
                    messages.append('%s：已抢光' % name)
                    continue
                after = read_code(self._call(client, referer, API + '/diyQueryPrizeList',
                    method='POST', body={}), stage='福利官领取复查')
                verified = any(isinstance(row, dict) and str(row.get('level')) == str(level)
                               and str(row.get('couponStatus') or '').upper() != 'NO_STOCK'
                               for row in (after if isinstance(after, list) else []))
                if not verified:
                    messages.append('%s：领取接口已返回，但复查未查到，请稍后刷新确认' % name)
                    continue
                claimed_now.append(level)
                prize = str(first.get('prizeName') or first.get('name') or '')
                messages.append('%s：领取成功%s' % (name, '（%s）' % prize if prize else ''))
            if not any(level in claimed or level in claimed_now for level, _, _ in LEVELS):
                messages.append('本周打卡 %d 次，满 3/5/7 次可领 0.5/2/3 元话费兑换券' % count)
            return {'state': 'done', 'count': count, 'claimed_levels': sorted(claimed | set(claimed_now)),
                    'message': '；'.join(messages)}
