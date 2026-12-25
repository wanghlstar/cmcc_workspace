"""日日领好礼：COC 累计签到与幸运抽奖官方协议，纯 Python。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import json
import re

from activities.net_age_surprise_protocol import (
    GETTOKEN_URL, SurpriseProtocolError, SurpriseWheel,
)
from recharge.cmcc import SHANGHAI
from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException, requests

ORIGIN = 'https://dev.coc.10086.cn'
BASE = ORIGIN + '/coc3/coc3-market-activity'
LOGIN_URL = ORIGIN + '/coc3/gr/login/ssoRights/userLoginV2'
PAGE_URL = (ORIGIN + '/coc3/canvas/rightsmarket-h5-canvas/online/271rrlhlbld'
            '?channelId=P00000050508&pageRecorded=true')
PAGE_KEY = '271rrlhlbld'
CHANNEL = 'P00000050508'
SIGN_TASK_ID = 3157
LOTTERY_IDS = (17788, 17789, 18091, 18007, 17765)
# 真实抓包中「日日领好礼」主页面的渠道与认证参数（与三日签基础页分开）
HAR_CHANNEL = 'P00000152630'
HAR_WT_AC = 'P00000154511_'
HAR_ENTRY = '271rrlhlqld'
# HAR 活动: activityId -> (抽奖 body 的 referer, 活动页 key)
LOTTERY_PAGES = {
    18091: ('271rrlhlqld&26smncld', '26smncld'),
    18007: ('271rrlhlqld&26smncld', '26smncld'),
    17765: ('271rrlhlqld&zzcj3', 'zzcj2'),
}
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/150.0.0.0 Safari/537.36')
TASK_PATHS = {
    '/cmpp-manage/task/getTaskSignInfo',
    '/cmpp-manage/task/accumulateSign',
    '/cmpp-manage/lottery/receivePrize',
    '/cmpp-manage/lottery/giveUpPrize',
}
LOTTERY_PATHS = {
    '/cmpp-manage/lottery/residueLotteryCount',
    '/cmpp-manage/lottery/lottery',
}


class DailyGiftError(Exception):
    def __init__(self, message, code='DAILY_GIFT_ERROR', status=502, *, uncertain=False):
        super().__init__(message)
        self.code, self.status, self.uncertain = str(code), status, uncertain


def _read_task(value, stage, *, writing=False):
    if not isinstance(value, dict):
        raise DailyGiftError(stage + '响应格式异常', 'UPSTREAM_FORMAT')
    code = value.get('resultCode')
    if code == 0:
        return value.get('data')
    message = str(value.get('msg') or code or '')
    if code == -516 or '登录' in message:
        raise DailyGiftError('共享 APP 登录已失效，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
    raise DailyGiftError(stage + '未完成：' + message[:60], str(code), 502, uncertain=writing)


def _read_lottery(value, stage, *, writing=False):
    if not isinstance(value, dict):
        raise DailyGiftError(stage + '响应格式异常', 'UPSTREAM_FORMAT')
    code = str(value.get('code') or '')
    if code in ('200', '60000') or value.get('success') is True and code in ('', 'None'):
        return value.get('data')
    message = str(value.get('msg') or value.get('message') or code or '')
    if code in ('401', '403'):
        raise DailyGiftError('共享 APP 登录已失效，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
    raise DailyGiftError(stage + '未完成：' + message[:60], code or 'LOTTERY_FAILED', 502,
                         uncertain=writing)


class DailyGiftClient:
    def __init__(self, credentials_provider, *, storage=None, now=None, session_factory=None):
        self.credentials_provider = credentials_provider
        self.storage = storage
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.session_factory = session_factory or (
            lambda: requests.Session(impersonate='chrome150', default_headers=False))

    def _snapshot(self):
        value = self.credentials_provider()
        if (not isinstance(value, dict) or not isinstance(value.get('cookie'), str)
                or not re.search(r'(?i)(?:^|;)\s*JSESSIONID=', value['cookie'])
                or not re.fullmatch(r'1[3-9]\d{9}', str(value.get('phone', '')))):
            raise DailyGiftError('共享 APP 登录不可用，请在账号管理重新登录。',
                                 'APP_LOGIN_REQUIRED', 401)
        return value

    @contextmanager
    def session(self):
        if not feature_running():
            raise DailyGiftError('日日领好礼已关闭，本次不再执行。', 'STOPPED', 409)
        snapshot = self._snapshot()
        client = self.session_factory()
        client.headers.update({
            'User-Agent': USER_AGENT,
            'Accept': 'application/json, text/plain, */*',
            'Content-Type': 'application/json;charset=UTF-8',
            'Origin': ORIGIN,
            'Referer': PAGE_URL,
            'Accept-Language': 'zh-CN,zh;q=0.9',
        })
        try:
            response = client.post(LOGIN_URL, json={
                'ticket': snapshot['cookie'], 'ticketType': 11, 'businessType': 'RIGHTS_MARKET',
                'wxoaType': '', 'm1': '', 'm2': '', 's1': '', 's2': '', 'from': '',
                'jsid': snapshot['cookie'],
            }, timeout=(10, 30))
            value = response.json()
            token = (value.get('data') or {}).get('token') if isinstance(value, dict) else None
            if not token:
                raise DailyGiftError('共享 APP 登录不能换取活动 token，请在账号管理重新登录。',
                                     'APP_LOGIN_REQUIRED', 401)
            client.headers['phone'] = token
            yield client, token, snapshot
        except (RequestException, ValueError, OSError) as error:
            raise DailyGiftError('连接日日领好礼失败，请稍后再试。', 'NETWORK_ERROR', 502) from error
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    @staticmethod
    def _post(client, path, body, *, writing=False, headers=None):
        try:
            response = client.post(BASE + path, json=body or {}, headers=headers or {},
                                   timeout=(10, 25), allow_redirects=False)
        except RequestException as error:
            raise DailyGiftError('连接活动接口失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                                 uncertain=writing) from error
        if response.status_code != 200:
            raise DailyGiftError('活动接口 HTTP %s' % response.status_code, 'UPSTREAM_HTTP',
                                 502, uncertain=writing)
        try:
            value = response.json()
        except ValueError as error:
            raise DailyGiftError('活动接口响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT',
                                 502, uncertain=writing) from error
        if not isinstance(value, dict):
            raise DailyGiftError('活动接口响应格式异常，请稍后主动重试。', 'UPSTREAM_FORMAT',
                                 502, uncertain=writing)
        return value

    def _task(self, client, path, body=None, *, stage, writing=False):
        if path not in TASK_PATHS:
            raise ValueError('Unsupported daily gift task endpoint')
        result = self._post(client, path, body, writing=writing)
        return _read_task(result, stage, writing=writing)

    def _lottery(self, client, path, body=None, *, stage, writing=False, headers=None):
        if path not in LOTTERY_PATHS:
            raise ValueError('Unsupported daily gift lottery endpoint')
        result = self._post(client, path, body, writing=writing, headers=headers)
        return _read_lottery(result, stage, writing=writing)

    def _status(self, client):
        return self._task(client, '/cmpp-manage/task/getTaskSignInfo',
                          {'taskId': SIGN_TASK_ID, 'needLimit': 0}, stage='签到信息') or {}

    def _sign(self, client):
        info = self._status(client)
        count = int(info.get('accumulateCount') or 0)
        if info.get('signToday') is True:
            return '今日已签到（累计 %d 天）' % count
        if info.get('limitCount') is True:
            return '本月签到已完成'
        data = self._task(client, '/cmpp-manage/task/accumulateSign',
                          {'taskId': SIGN_TASK_ID, 'channelCode': CHANNEL, 'needLimit': 0},
                          stage='每日签到', writing=True)
        awards = data if isinstance(data, list) else []
        names = '、'.join(
            str(item.get('awardName') or item.get('showName') or item.get('salesUnitName') or '奖励')
            for item in awards if isinstance(item, dict))
        after = self._status(client)
        if after.get('signToday') is not True:
            raise DailyGiftError('签到接口已返回，但官方记录未确认今日签到。', 'SIGN_UNCONFIRMED',
                                 502, uncertain=True)
        if names:
            return '签到成功：' + names
        return '签到成功'

    def _lottery_count(self, client, activity_id):
        value = self._lottery(client, '/cmpp-manage/lottery/residueLotteryCount',
                              {'activityId': activity_id}, stage='抽奖次数')
        if type(value) is not int or value < 0:
            raise DailyGiftError('抽奖次数格式异常', 'UPSTREAM_FORMAT')
        return value

    def _mutex(self, client, activity_id, token):
        try:
            response = client.get(
                BASE + '/api/activity/checkActivityMutex',
                params={'activityId': activity_id, 'memberId': '', 't': int(self.now().timestamp())},
                headers={'phone': token},
                timeout=(5, 12), allow_redirects=False)
            value = response.json() if response.status_code == 200 else None
        except (RequestException, ValueError, OSError) as error:
            raise DailyGiftError('活动互斥状态查询失败，本次未抽奖。', 'MUTEX_NETWORK', 502) from error
        if not isinstance(value, dict) or value.get('resultCode') != 0:
            raise DailyGiftError('活动互斥状态暂不可用，本次未抽奖。', 'MUTEX_FAILED', 502)
        data = value.get('data') if isinstance(value.get('data'), dict) else {}
        if data.get('status') not in (0, None):
            text = str(data.get('mutexRemind') or data.get('preRemind') or '存在活动互斥')
            raise DailyGiftError(text[:100], 'ACTIVITY_MUTEX', 409)

    def _wheel_params(self, client, token, page_url=PAGE_URL):
        wheel = SurpriseWheel(token, USER_AGENT, page_url, storage=self.storage)

        def transport(body, headers):
            try:
                response = client.post(GETTOKEN_URL, json=body, headers=headers,
                                       timeout=(10, 25), allow_redirects=False)
                if response.status_code != 200:
                    raise DailyGiftError('设备认证接口 HTTP %s' % response.status_code,
                                         'RISK_HTTP', 502)
                value = response.json()
            except (RequestException, ValueError, OSError) as error:
                raise DailyGiftError('设备认证请求失败，本次未抽奖。', 'RISK_NETWORK', 502) from error
            if not isinstance(value, dict):
                raise DailyGiftError('设备认证响应格式异常', 'RISK_FORMAT', 502)
            return value

        try:
            signed = wheel.sign(transport=transport)
        except SurpriseProtocolError as error:
            raise DailyGiftError(str(error), error.code, error.status) from error
        return json.dumps(signed['wasm_params'], separators=(',', ':'))

    def _draw(self, client, token, snapshot, activity_id):
        count = self._lottery_count(client, activity_id)
        if count == 0:
            return None
        self._mutex(client, activity_id, token)
        har = LOTTERY_PAGES.get(activity_id)
        if har:
            referer, page_key = har
            page_url = ORIGIN + '/coc3/canvas/rightsmarket-h5-canvas/online/' + page_key + '?channelCode=' + HAR_CHANNEL
            payload = {
                'activityId': activity_id, 'channelNo': HAR_CHANNEL, 'referer': referer,
                'wtAc': HAR_WT_AC, 'wtAcId': snapshot['cookie'].split('JSESSIONID=', 1)[1].split(';', 1)[0].strip(),
                'manualReceive': True,
            }
        else:
            page_url = PAGE_URL
            payload = {'activityId': activity_id, 'channelNo': CHANNEL, 'referer': PAGE_KEY,
                       'manualReceive': True}
        wasm_params = self._wheel_params(client, token, page_url)
        result = self._lottery(client, '/cmpp-manage/lottery/lottery', payload,
                               stage='幸运抽奖', writing=True,
                               headers={'wasmParams': wasm_params, 'gr-risk-p3': ''})
        data = result if isinstance(result, dict) else {}
        serial = data.get('lotteryRecord')
        record = serial if isinstance(serial, dict) else {}
        sales = data.get('activitySales') if isinstance(data.get('activitySales'), dict) else {}
        if not (record.get('id') or isinstance(serial, (str, int)) or sales):
            raise DailyGiftError('抽奖接口已返回，但未获得官方中奖记录，请稍后核对。',
                                 'LOTTERY_UNCONFIRMED', 502, uncertain=True)
        unit = str(sales.get('salesUnitId', ''))
        name = str(sales.get('showName') or sales.get('salesUnitName') or '') if sales else ''
        if unit in ('-1', '-2', '-3') or not name:
            outcome = '未中奖' if unit == '-1' else name or '奖品待核对'
        else:
            outcome = name
        won = bool(sales) and unit not in ('-1', '-2', '-3') and bool(name)
        if har and isinstance(serial, (str, int)) and won:
            # 页面在中奖后会立即调用 receivePrize 领取该券；未中奖则调用 giveUpPrize 放弃。
            try:
                self._task(client, '/cmpp-manage/lottery/receivePrize', {
                    'activityType': 3, 'channelNo': HAR_CHANNEL, 'referer': referer,
                    'serialNumbers': [str(serial)], 'wtAc': HAR_WT_AC,
                    'wtAcId': payload['wtAcId'],
                }, stage='奖品领取', writing=True)
            except DailyGiftError as error:
                outcome += '（领取待核对：%s）' % error
        elif har and isinstance(serial, (str, int)) and not won:
            try:
                self._task(client, '/cmpp-manage/lottery/giveUpPrize', {
                    'activityType': 3, 'serialNumbers': [str(serial)],
                }, stage='放弃奖品', writing=True)
            except DailyGiftError:
                pass
        after = self._lottery_count(client, activity_id)
        return '活动 %s：%s（剩余 %d 次）' % (activity_id, outcome, after)

    def run(self):
        messages, failed, uncertain = [], False, False
        with self.session() as (client, token, snapshot):
            try:
                messages.append(self._sign(client))
            except DailyGiftError as error:
                messages.append('签到失败：%s' % error)
                failed = True
                uncertain = uncertain or error.uncertain
            if uncertain:
                return {'state': 'failed', 'message': '；'.join(messages), 'uncertain': True}
            for activity_id in LOTTERY_IDS:
                try:
                    outcome = self._draw(client, token, snapshot, activity_id)
                    if outcome:
                        messages.append(outcome)
                except DailyGiftError as error:
                    messages.append('活动 %s 抽奖失败：%s' % (activity_id, error))
                    failed = True
                    uncertain = uncertain or error.uncertain
                    if error.uncertain or error.code == 'APP_LOGIN_REQUIRED':
                        break
            if failed:
                return {'state': 'failed', 'message': '；'.join(messages), 'uncertain': uncertain}
            if not messages:
                messages.append('今日签到与抽奖已核对')
            return {'state': 'done', 'message': '；'.join(messages)}
