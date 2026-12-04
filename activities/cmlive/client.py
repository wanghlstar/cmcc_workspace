"""追剧领福利（qwhdhub 1126082530 + 视频站 cmlive）官方协议，纯 Python。

协议来源：cmcc-auto-checkin 的 cmcc_extra.py（抓包 + 前端 JS 双重确认）：

  GET  /qwhdhub/api/diyVideoDayRedesign/sign/querySignStatus   打卡状态
  GET  /qwhdhub/api/diyVideoDayRedesign/sign/doSign            打卡
  GET  /qwhdhub/api/diyVideoDayRedesign/task/queryDiyVideoTask 视频任务(jtToken)
  GET  /qwhdhub/user/getYDRZToken?targetSourceId=017027        换视频站票据
  POST https://v.cmcc-cs.cn/cmlive/api/user/auth/cmpassLoginByCmToken  换视频站 JWT
  GET  /cmlive/api/advert/lottery/getFiveMinuteTaskInfo        下发 cToken
  GET  /cmlive/api/advert/lottery/fiveMinuteTaskFinish         完成（+1 抽奖次数）

抽奖次数（组件 4EC96l0-9btuobajC9Yu，wallet=remain）仅周日开放、过期作废，
所以抽到次数为 0 为止（不因未中奖停下）。
"""
from __future__ import annotations

import re

from workspace.http_transport import requests

from activities.diy.client import BASE, DiyClient, DiyError, read_code

ENTRY = BASE + '/diy-client/1126082530?A_C_CODE=10hep1ZhkL&channelId=P00000119581'
COMPONENT = '4EC96l0-9btuobajC9Yu'
SIGN_STATUS = '/qwhdhub/api/diyVideoDayRedesign/sign/querySignStatus'
SIGN_DO = '/qwhdhub/api/diyVideoDayRedesign/sign/doSign'
TASK_LIST = '/qwhdhub/api/diyVideoDayRedesign/task/queryDiyVideoTask'
YDRZ = '/qwhdhub/user/getYDRZToken'
CMLIVE_BASE = 'https://v.cmcc-cs.cn/cmlive/api'
CMLIVE_SOURCE = '017027'
VIDEO_PATHS = (SIGN_STATUS, SIGN_DO, TASK_LIST, YDRZ)
VIDEO_REFERER = ('https://v.cmcc-cs.cn/cmlive/live/feed?id=102518&cmliveChannelId=203'
                 '&belongChannelId=203&secondChannel=spr&openSelfResearch=1&tagId=157&jtCode=1')


class CmliveError(DiyError):
    pass


def video_tasks(data):
    """从任务清单挑出今日可做的视频任务（周日可能两个）。"""
    todo = [task for task in data.get('undoTodayTaskList') or []
            if task.get('taskStage') == 'UNDO'
            and int(task.get('todayRemain') or 0) > 0
            and int(task.get('earnOpportunity') or 0) > 0]
    picked = [task for task in todo
              if '视频' in f"{task.get('name') or ''}{task.get('description') or ''}"
              or 'cmlive' in str(task.get('url') or '')]
    return picked or (todo if len(todo) == 1 else [])


class CmliveClient:
    def __init__(self, credentials_provider, *, diy_factory=DiyClient, session_factory=None):
        self.credentials_provider = credentials_provider
        self.diy = diy_factory(credentials_provider)
        self.session_factory = session_factory or (lambda: requests.Session(impersonate='chrome'))

    @staticmethod
    def _call(client, referer, path, *, method='GET', writing=False):
        """视频日活动接口不在通用 diy 白名单里，这里单独放行本活动用到的路径。"""
        if path not in VIDEO_PATHS:
            raise ValueError('Unsupported cmlive endpoint')
        try:
            if method == 'GET':
                response = client.get(BASE + path, headers=DiyClient._headers(referer), timeout=(10, 25))
            else:
                response = client.post(BASE + path, json={}, headers=DiyClient._headers(referer), timeout=(10, 25))
            return response.json()
        except requests.RequestException as error:
            raise CmliveError('连接活动接口失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                              uncertain=writing) from error
        except ValueError as error:
            raise CmliveError('活动接口响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                              uncertain=writing) from error

    def sign_state(self):
        with self.diy.session(ENTRY) as (client, referer):
            data = read_code(self._call(client, referer, SIGN_STATUS), stage='打卡状态') or {}
            return data.get('todaySignFlag') == '1'

    def sign(self):
        with self.diy.session(ENTRY) as (client, referer):
            read_code(self._call(client, referer, SIGN_DO, writing=True), stage='打卡', writing=True)
            return '打卡成功'

    def video_tasks(self):
        with self.diy.session(ENTRY) as (client, referer):
            data = read_code(self._call(client, referer, TASK_LIST), stage='视频任务清单') or {}
            return video_tasks(data)

    def remain(self):
        return (self.diy.remain(ENTRY, COMPONENT) or {}).get('remain')

    def lottery(self, times):
        """一次会话内连抽；返回 (结果列表, 抽完后的剩余次数)。None 表示未中奖。"""
        results = []
        with self.diy.session(ENTRY) as (client, referer):
            for _ in range(max(0, times)):
                value = self.diy._call(client, referer, '/qwhdhub/diyLottery/lotterySafely/' + COMPONENT,
                                       writing=True)
                if isinstance(value, dict) and value.get('code') == 'NOT_WON':
                    results.append(None)
                    continue
                data = read_code(value, stage='抽奖')
                results.append((data or [{}])[0] if isinstance(data, list) else None)
            remain = read_code(self.diy._call(client, referer,
                                              '/qwhdhub/diyLottery/period/remain/' + COMPONENT,
                                              method='POST', body={}), stage='抽奖余额') or {}
        return results, remain.get('remain')

    def _open_video(self, qwhd):
        """QWHD 会话 → YDRZ 票据 → 视频站 JWT；返回 (视频站会话, jwt)。"""
        response = qwhd.get(BASE + YDRZ, params={'targetSourceId': CMLIVE_SOURCE}, timeout=(10, 30))
        try:
            ticket = (response.json() or {}).get('data') or ''
        except ValueError as error:
            raise CmliveError('视频站取票响应无法解析。', 'VIDEO_TICKET', 502) from error
        if not isinstance(ticket, str) or not ticket:
            raise CmliveError('视频站取票为空，请稍后主动重试。', 'VIDEO_TICKET', 502)
        client = self.session_factory()
        client.headers.update({'accept-language': 'zh-CN,zh-Hans;q=0.9'})
        reply = client.post(CMLIVE_BASE + '/user/auth/cmpassLoginByCmToken',
                            json={'cmpassToken': ticket}, headers=self._video_headers(''), timeout=(10, 30))
        try:
            payload = reply.json()
        except ValueError as error:
            raise CmliveError('视频站登录响应无法解析。', 'VIDEO_LOGIN', 502) from error
        jwt = payload.get('object') if isinstance(payload, dict) and isinstance(payload.get('object'), str) else ''
        if not payload.get('rtnCode') == '0' or not jwt:
            raise CmliveError('视频站登录被拒（%s），共享登录可能已失效。'
                              % (payload.get('rtnMsg') or payload.get('rtnCode')), 'APP_LOGIN_REQUIRED', 401)
        return client, jwt

    @staticmethod
    def _video_headers(referer, jwt=''):
        headers = {'accept': 'application/json, text/plain, */*', 'origin': 'https://v.cmcc-cs.cn',
                   'referer': referer, 'x-requested-with': 'XMLHttpRequest'}
        if jwt:
            headers['authorization'] = jwt
        return headers

    def _video_get(self, client, jwt, path, params, referer):
        try:
            reply = client.get(CMLIVE_BASE + path, params=params,
                               headers=self._video_headers(referer, jwt), timeout=(10, 30))
            return reply.json()
        except requests.RequestException as error:
            raise CmliveError('连接视频站失败，本次没有自动重试。', 'NETWORK_ERROR', 502, uncertain=True) from error
        except ValueError as error:
            raise CmliveError('视频站响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                              uncertain=True) from error

    def _complete_one(self, qwhd, client, jwt, task):
        name = task.get('name') or '看精彩视频'
        token = str(task.get('param') or '') or ('QWHD_' + str(task.get('taskId') or ''))
        if token == 'QWHD_':
            raise CmliveError(name + ' 缺少 jtToken。', 'VIDEO_TOKEN', 502)
        target = str(task.get('url') or '')
        if target.startswith('/'):
            qwhd.get(BASE + target, timeout=(10, 30), allow_redirects=False)
        referer = VIDEO_REFERER + '&jtToken=' + token
        info = self._video_get(client, jwt, '/advert/lottery/getFiveMinuteTaskInfo',
                               {'token': token}, referer)
        body = (info.get('object') or {}) if isinstance(info, dict) else {}
        data = body.get('data') or {}
        if info.get('rtnCode') != '0' or body.get('code') != 'SUCCESS' or not data:
            raise CmliveError(name + ' 领取失败：' + str(body.get('msg') or info.get('rtnMsg') or ''), 'VIDEO_INFO', 502)
        if str(data.get('status') or '') == '0':
            return name + ' 已完成（' + str(data.get('finishDesc') or '奖励已发放') + '）'
        ctoken = data.get('cToken') or ''
        if str(data.get('status') or '') != '1' or not ctoken:
            raise CmliveError(name + ' 未下发 cToken。', 'VIDEO_CTOKEN', 502)
        finish = self._video_get(client, jwt, '/advert/lottery/fiveMinuteTaskFinish',
                                 {'token': ctoken}, referer)
        fobj = (finish.get('object') or {}) if isinstance(finish, dict) else {}
        if finish.get('rtnCode') != '0' or not fobj.get('data'):
            raise CmliveError(name + ' 上报失败：' + str(fobj.get('msg') or finish.get('rtnMsg') or ''), 'VIDEO_FINISH', 502)
        return name + ' 完成'

    def run_video(self):
        """完成今日全部视频任务；返回 (结果行, 完成次数)。"""
        lines, done = [], 0
        with self.diy.session(ENTRY) as (qwhd, referer):
            tasks = video_tasks(read_code(self._call(qwhd, referer, TASK_LIST), stage='视频任务清单') or {})
            if not tasks:
                return ['视频任务今日已完成（或已到上限）'], 0
            client, jwt = self._open_video(qwhd)
            for _ in range(5):
                task_list = read_code(self._call(qwhd, referer, TASK_LIST), stage='视频任务清单') or {}
                pending = video_tasks(task_list)
                if not pending:
                    break
                lines.append('✓ ' + self._complete_one(qwhd, client, jwt, pending[0]))
                done += 1
        return lines or ['视频任务今日已完成（或已到上限）'], done
