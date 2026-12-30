"""花式宠你季（周六游戏日）协议：签到、任务、每日抽奖与周六秒杀。"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime
import time
from urllib.parse import urlsplit, urlunsplit

from activities.diy.client import ORIGIN, DiyClient, DiyError, parse_entry
from recharge.cmcc import APP_UA, SHANGHAI
from workspace.feature_runtime import feature_running
from workspace.http_transport import RequestException, requests

ENTRY = ('https://wx.10086.cn/qwhdhub/diy-client/1126086939'
         '?A_C_CODE=pXMkQhEmZ7&channelId=P00000119581')
REF = 'https://wx.10086.cn/qwhdhub/diy-client/1126086939'
GROUP = '50HQAg0-9YaSW4St7MDT'
SECKILL_COMP = '50E3cC0-lD5Gw0gMrrZ9'
SECKILL_LOTTERY_ACT = 1026082965
COST = 10
DEAD_TTL = 7 * 86400
MANUAL_TYPES = ('business',)
READ_PREFIXES = (
    '/api/diySaturdayGame/getClockInStatus', '/diyTask/list/',
    '/diyLottery/period/remain/', '/diyLottery/queryWinRecord',
    '/diyLottery/querySeckillCoupons', '/api/open/_pub/task/getOneTaskInfo',
)
WRITE_PREFIXES = (
    '/api/diySaturdayGame/clockIn', '/diyLottery/lotterySafely/',
    '/diyTask/startBrowse/', '/api/open/_pub/task/openFinish', '/diyTask/receive',
    '/diyTask/queryTmpCache', '/api/seckill/lotterySafely',
)
PROCESS_PATHS = frozenset((
    '/api/diySaturdayGame/clockIn', '/diyLottery/lotterySafely/',
    '/api/open/_pub/task/openFinish', '/diyTask/receive', '/diyTask/queryTmpCache',
    '/api/seckill/lotterySafely',
))


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_dt(value):
    try:
        dt = datetime.strptime(str(value or ''), '%Y-%m-%d %H:%M:%S')
    except (TypeError, ValueError):
        return 0.0
    return dt.replace(tzinfo=SHANGHAI).timestamp()


def _todo(tasks):
    out = []
    for task in tasks or []:
        if isinstance(task, dict) and _int(task.get('todayRemain')) > 0 \
                and str(task.get('taskStage')) != 'DONE':
            out.append(task)
    return out


def _manual(tasks):
    return [task for task in _todo(tasks) if str(task.get('type')) in MANUAL_TYPES]


def _wait_receive(tasks):
    return [task for task in tasks or []
            if isinstance(task, dict) and str(task.get('taskStage')) == 'WAIT_RECEIVE']


class HuashiClient(DiyClient):
    def __init__(self, credentials_provider, *, session_factory=None, now=None, sleep=None):
        super().__init__(credentials_provider, session_factory=session_factory)
        self.now = now or time.time
        self.sleep = sleep or time.sleep

    @contextmanager
    def connect(self):
        if not feature_running():
            raise DiyError('花式宠你季已关闭，本次不再执行。', 'STOPPED', 409)
        snapshot = self._snapshot()
        client = self.session_factory()
        client.headers.update({'User-Agent': APP_UA, 'Origin': ORIGIN, 'Referer': ENTRY})
        try:
            self._authenticate(client, snapshot, parse_entry(ENTRY))
            yield client
        finally:
            close = getattr(client, 'close', None)
            if callable(close):
                close()

    def _call_any(self, client, path, *, method='GET', body=None, writing=False, params=None):
        if not path.startswith(READ_PREFIXES + WRITE_PREFIXES):
            raise ValueError('Unsupported huashi endpoint')
        headers = self._headers(REF)
        try:
            url = ORIGIN + '/qwhdhub' + path
            if method == 'GET':
                response = client.get(url, params=params, headers=headers, timeout=(10, 25))
            else:
                response = client.post(url, json=body or {}, headers=headers, timeout=(10, 25))
        except RequestException as error:
            raise DiyError('连接活动接口失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                           uncertain=writing) from error
        if response.status_code in (401, 403):
            raise DiyError('共享 APP 活动会话已失效，请在账号管理重新登录。',
                           'APP_LOGIN_REQUIRED', 401)
        if response.status_code != 200:
            raise DiyError('活动接口 HTTP %s' % response.status_code, 'UPSTREAM_HTTP', 502,
                           uncertain=writing)
        try:
            value = response.json()
        except ValueError as error:
            raise DiyError('活动接口响应无法解析，请稍后主动重试。', 'UPSTREAM_FORMAT', 502,
                           uncertain=writing) from error
        if isinstance(value, dict):
            code = value.get('code')
            message = str(value.get('msg') or value.get('message') or '')
            if str(code) in ('401', '403') or any(
                    text in message for text in ('请登录', '登录已失效', '登录失效')):
                raise DiyError('共享 APP 活动会话已失效，请在账号管理重新登录。',
                               'APP_LOGIN_REQUIRED', 401)
        return value

    @staticmethod
    def _success(value, stage, *, writing=False, allow_null=False):
        if value is None and allow_null:
            return None
        if not isinstance(value, dict):
            raise DiyError(stage + '响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=writing)
        code = value.get('code')
        if code in (None, 'SUCCESS', 200):
            return value.get('data')
        message = str(value.get('msg') or value.get('message') or code)
        if str(code) in ('401', '403') or any(text in message for text in ('请登录', '登录已失效', '登录失效')):
            raise DiyError('共享 APP 活动会话已失效，请在账号管理重新登录。', 'APP_LOGIN_REQUIRED', 401)
        raise DiyError(stage + '未完成：' + message[:80], str(code), 502, uncertain=writing)

    def _post_raw(self, client, path, body, stage, *, writing=False):
        return self._call_any(client, path, method='POST', body=body, writing=writing)

    def _post_data(self, client, path, body, stage, *, writing=False):
        return self._success(self._post_raw(client, path, body, stage, writing=writing),
                             stage, writing=writing)

    def _get_data(self, client, path, stage, *, params=None):
        return self._success(self._call_any(client, path, method='GET', params=params),
                             stage)

    def clock_status(self, client):
        data = self._post_data(client, '/api/diySaturdayGame/getClockInStatus', {},
                               '签到状态')
        return data if isinstance(data, dict) else {}

    def remain(self, client):
        data = self._post_data(client, '/diyLottery/period/remain/' + GROUP, {}, '游戏币余额')
        data = data if isinstance(data, dict) else {}
        return _int(data.get('remain')), _int(data.get('remainGameVal'))

    def task_list(self, client):
        data = self._get_data(client, '/diyTask/list/' + GROUP, '任务清单')
        if not isinstance(data, list) or any(not isinstance(item, dict) for item in data):
            raise DiyError('任务清单格式异常', 'UPSTREAM_FORMAT')
        return data

    def win_record(self, client):
        value = self._call_any(client, '/diyLottery/queryWinRecord', method='GET',
                               params={'withStatus': 'true'})
        if value is None:
            return 0, []
        data = self._success(value, '中奖记录')
        if data is None:
            return 0, []
        if not isinstance(data, dict):
            raise DiyError('中奖记录格式异常', 'UPSTREAM_FORMAT')
        rows = data.get('data') if isinstance(data.get('data'), list) else []
        return _int(data.get('total')), rows

    def seckill_sessions(self, client):
        data = self._post_data(client, '/diyLottery/querySeckillCoupons', {
            'componentId': SECKILL_COMP, 'activityId': SECKILL_LOTTERY_ACT,
        }, '秒杀场次')
        return data if isinstance(data, list) else []

    def _do_clock(self, client, cs, steps):
        if cs.get('signed'):
            steps.append('今日已签到（连续 %d 天）' % _int(cs.get('consecutiveDays')))
            return False
        day = _int(cs.get('currentCycleDay'), 1)
        payload = {}
        if day >= 7:
            plist = cs.get('prizeList') if isinstance(cs.get('prizeList'), list) else []
            pool_name = str(cs.get('poolName') or '')
            groups = {}
            for prize in plist:
                if not isinstance(prize, dict):
                    continue
                if pool_name and pool_name not in str(prize.get('pool') or ''):
                    continue
                groups.setdefault(str(prize.get('pool') or ''), []).append(prize)
            keys = sorted(groups.keys())
            cand = [p for p in (groups.get(keys[6]) if len(keys) > 6 else []) or []
                    if str(p.get('useStatus')) != 'NOSTOCK'] or \
                   [p for p in plist if str(p.get('useStatus')) != 'NOSTOCK']
            cur = [p for p in cand if _int(p.get('type')) == 904]
            other = [p for p in cand if _int(p.get('type')) != 904]
            pick = (other or cur or [None])[0]
            if pick and pick.get('id'):
                payload = {'prizeCode': pick['id']}
        try:
            value = self._post_raw(client, '/api/diySaturdayGame/clockIn', payload,
                                   '每日签到', writing=True)
        except DiyError as error:
            if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                raise
            steps.append('签到失败：%s' % error)
            return False
        if not isinstance(value, dict):
            raise DiyError('签到响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=True)
        code = value.get('code')
        if code == 'NO_WON':
            steps.append('签到返回 NO_WON（今日已签到）')
            return False
        if code in ('SUCCESS', None, 200):
            if payload:
                data = value.get('data')
                name = ''
                if isinstance(data, list) and data and isinstance(data[0], dict):
                    name = data[0].get('name') or data[0].get('prizeName') or ''
                steps.append('满签领奖：%s' % (name or '已领取'))
                return True
            steps.append('签到成功')
            return True
        steps.append('签到返回：%s %s' % (code, value.get('msg') or ''))
        return False

    def _hit_browse(self, client, url):
        target = urlsplit(str(url or ''))
        if target.scheme:
            if (target.scheme != 'https' or target.username or target.password
                    or target.hostname != 'wx.10086.cn'):
                raise DiyError('任务地址不是官方活动页', 'UNSAFE_URL', 502)
            target_url = urlunsplit(('https', 'wx.10086.cn', target.path, target.query, ''))
        else:
            path = target.path if target.path.startswith('/') else '/' + target.path
            if path.startswith('/qwhdhub'):
                target_url = ORIGIN + path + (('?' + target.query) if target.query else '')
            else:
                target_url = ORIGIN + '/qwhdhub' + path + (('?' + target.query) if target.query else '')
        split = urlsplit(target_url)
        if not split.path.startswith('/qwhdhub/diyTask/startBrowse/'):
            raise DiyError('任务地址不是浏览任务入口', 'UNSAFE_URL', 502)
        try:
            response = client.get(target_url, headers=self._headers(REF), timeout=(10, 25),
                                  allow_redirects=False)
        except RequestException as error:
            raise DiyError('连接活动任务失败，本次没有自动重试。', 'NETWORK_ERROR', 502,
                           uncertain=True) from error
        if response.status_code in (200, 301, 302, 303, 307, 308):
            return True
        if response.status_code in (401, 403):
            raise DiyError('共享 APP 活动会话已失效，请在账号管理重新登录。',
                           'APP_LOGIN_REQUIRED', 401)
        raise DiyError('浏览任务 HTTP %s' % response.status_code, 'UPSTREAM_HTTP', 502)

    def _do_pub_task(self, client, task, steps):
        name = task.get('name') or task.get('taskId')
        param = task.get('param')
        if not param:
            steps.append('任务「%s」无 param，跳过' % name)
            return False
        value = self._post_raw(client, '/api/open/_pub/task/getOneTaskInfo',
                               {'jtToken': param}, '任务信息')
        data = self._success(value, '任务信息')
        data = data if isinstance(data, dict) else {}
        token = data.get('cToken')
        if not token:
            steps.append('任务「%s」取 token 失败' % name)
            return False
        wait = _int(data.get('scanTime'), 5)
        self.sleep(min(max(wait, 1), 15) + 1)
        try:
            fr = self._post_raw(client, '/api/open/_pub/task/openFinish', {'cToken': token},
                                '任务上报', writing=True)
        except DiyError as error:
            if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                raise
            steps.append('任务「%s」上报失败：%s' % (name, error))
            return False
        if not isinstance(fr, dict):
            raise DiyError('任务上报响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=True)
        if fr.get('success') or fr.get('data') is True or fr.get('code') in ('SUCCESS', None, 200):
            steps.append('完成任务：%s' % name)
            return True
        steps.append('任务「%s」上报返回：%s %s' % (name, fr.get('code'), fr.get('msg') or ''))
        return False

    def _sweep(self, client, dead, steps):
        now = float(self.now())
        dead = {str(key): value for key, value in (dead or {}).items()
                if isinstance(value, (int, float)) and now - float(value) <= DEAD_TTL * 2}
        tasks = self.task_list(client)
        todo = _todo(tasks)
        steps.append('任务 %d 个，今日待做 %d 个' % (len(tasks), len(todo)))
        for task in _wait_receive(tasks):
            name = task.get('name') or task.get('taskId')
            try:
                self._post_data(client, '/diyTask/receive', {'taskId': task.get('taskId')},
                                '领取任务奖励', writing=True)
                steps.append('领取奖励：%s' % name)
            except DiyError as error:
                if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                    raise
                steps.append('领取「%s」失败：%s' % (name, error))
        manual = [task for task in todo if str(task.get('type')) in MANUAL_TYPES]
        if manual:
            steps.append('需人工任务 %d 个：%s' % (
                len(manual), '、'.join(str(task.get('name') or '')[:8] for task in manual)))
        ok = fail = 0
        for task in todo:
            if str(task.get('type')) in MANUAL_TYPES:
                continue
            task_id = str(task.get('taskId') or '')
            name = task.get('name') or task_id
            if task_id and now - float(dead.get(task_id) or 0) < DEAD_TTL:
                continue
            kind = str(task.get('type') or '')
            try:
                if kind in ('browse', 'browse_out', 'browse_app', 'share'):
                    if not task.get('url'):
                        steps.append('任务「%s」无 url，跳过' % name)
                        continue
                    try:
                        self._hit_browse(client, task.get('url'))
                    except DiyError as error:
                        if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                            raise
                        dead[task_id] = now
                        fail += 1
                        steps.append('任务「%s」失败：%s' % (name, error))
                        continue
                    steps.append('完成任务(%s)：%s' % (kind, name))
                    dead.pop(task_id, None)
                    ok += 1
                elif kind == 'inapp_cdt':
                    if self._do_pub_task(client, task, steps):
                        dead.pop(task_id, None)
                        ok += 1
                    else:
                        dead[task_id] = now
                        fail += 1
                else:
                    steps.append('任务「%s」类型 %s 未支持，跳过' % (name, kind))
                    continue
            except DiyError as error:
                if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                    raise
                dead[task_id] = now
                fail += 1
                steps.append('任务「%s」失败：%s' % (name, error))
            self.sleep(0.6)
        return ok, fail, dead

    def _seckill_reserve(self):
        dt = datetime.fromtimestamp(float(self.now()), SHANGHAI)
        if dt.isoweekday() != 6:
            return False
        hm = dt.hour * 60 + dt.minute
        return 9 * 60 <= hm < 16 * 60

    def _draw_daily(self, client, steps):
        got = []
        if self._seckill_reserve():
            steps.append('周六秒杀日：留住游戏币给 10/12/14 点三场，跳过每日抽奖')
            return got
        for _ in range(20):
            _, gameval = self.remain(client)
            if gameval < COST:
                break
            try:
                value = self._call_any(client, '/diyLottery/lotterySafely/' + GROUP,
                                       method='GET', writing=True)
            except DiyError as error:
                if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                    raise
                steps.append('抽奖异常：%s' % error)
                break
            if value is None:
                raise DiyError('抽奖响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=True)
            if not isinstance(value, dict):
                raise DiyError('抽奖响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=True)
            code = value.get('code')
            if code == 'NO_WON':
                steps.append('抽奖未中奖（余 %d 币）' % max(gameval - COST, 0))
            elif code in ('SUCCESS', None, 200):
                data = value.get('data')
                item = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) \
                    else (data if isinstance(data, dict) else {})
                name = item.get('name') or item.get('prizeName') or '奖品'
                got.append(name)
                steps.append('抽中：%s' % name)
            else:
                steps.append('抽奖返回：%s %s' % (code, value.get('msg') or ''))
                break
            self.sleep(1.2)
        return got

    def seckill_fire(self, client, steps=None):
        steps = steps if steps is not None else []
        got = []
        try:
            sessions = self.seckill_sessions(client)
        except DiyError as error:
            if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                raise
            steps.append('秒杀场次查询失败：%s' % error)
            return got, '场次查询失败'
        _, gameval = self.remain(client)
        if gameval < COST:
            return got, '游戏币不足（%d < %d）' % (gameval, COST)
        now = float(self.now())
        live = []
        for item in sessions:
            session = item.get('activitySession') if isinstance(item, dict) else None
            session = session if isinstance(session, dict) else {}
            start, end = _parse_dt(session.get('startTime')), _parse_dt(session.get('endTime'))
            if start and end and start <= now < end:
                live.append(item)
        if not live:
            return got, '当前没有进行中的场次'
        for item in live:
            session = item.get('activitySession') if isinstance(item, dict) else {}
            session = session if isinstance(session, dict) else {}
            prizes = [p for p in (item.get('prizes') or [])
                      if isinstance(p, dict) and (p.get('id') or p.get('stockId'))]
            usable = [p for p in prizes if str(p.get('useStatus')) not in ('NOSTOCK', 'USED')]
            pick = (usable or prizes or [None])[0]
            if not pick:
                steps.append('场次 %s 无奖品配置' % session.get('startTime'))
                continue
            payload = {
                'componentId': SECKILL_COMP,
                'prizeCode': pick.get('id') or pick.get('stockId'),
                'activityId': session.get('activityId'),
            }
            try:
                value = self._post_raw(client, '/api/seckill/lotterySafely', payload,
                                       '周六秒杀', writing=True)
            except DiyError as error:
                if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                    raise
                steps.append('秒杀异常(%s)：%s' % (session.get('startTime'), error))
                continue
            if not isinstance(value, dict):
                raise DiyError('秒杀响应格式异常', 'UPSTREAM_FORMAT', 502, uncertain=True)
            data = value.get('data')
            if data == 'LOTTERY' or value.get('success') is True:
                if data == 'LOTTERY':
                    got.append(pick.get('name') or '秒杀奖品')
                    steps.append('秒杀命中：%s（%s）' % (pick.get('name'), session.get('startTime')))
                else:
                    steps.append('秒杀返回：%s %s' % (value.get('code'), value.get('msg') or ''))
            else:
                steps.append('秒杀未中：%s %s' % (value.get('code'), value.get('msg') or ''))
            self.sleep(0.5)
        return got, '；'.join(steps[-3:]) or '已执行'

    def run(self, dead=None):
        steps, wins = [], []
        failed = uncertain = False
        dead_state = dict(dead or {})
        try:
            with self.connect() as client:
                cs = self.clock_status(client)
                self._do_clock(client, cs, steps)
                ok, fail, dead_state = self._sweep(client, dead_state, steps)
                if ok or fail:
                    steps.append('任务完成 %d 个，失败 %d 个' % (ok, fail))
                failed = fail > 0
                try:
                    value = self._post_raw(client, '/diyTask/queryTmpCache',
                                           {'type': 'auto_prize'}, '缓存奖励', writing=True)
                    data = value.get('data') if isinstance(value, dict) else {}
                    data_list = data.get('dataList') if isinstance(data, dict) else []
                    if isinstance(data_list, list) and data_list:
                        steps.append('缓存领出：%s' % str(data_list[0])[:60])
                except DiyError as error:
                    if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                        raise
                    steps.append('缓存领取跳过：%s' % error)
                remain, gameval = self.remain(client)
                steps.append('抽奖前：%d 币 / %d 次' % (gameval, remain))
                wins = self._draw_daily(client, steps)
                remain2, gameval2 = self.remain(client)
                cs2 = self.clock_status(client)
                tasks2 = self.task_list(client)
                todo2 = _todo(tasks2)
                total, rows = self.win_record(client)
                done_today = bool(cs2.get('signed')) and gameval2 < COST and not todo2
                if total and rows and isinstance(rows[0], dict):
                    steps.append('已中奖品 %d 个，最近：%s' % (total, rows[0].get('prizeName') or ''))
        except DiyError as error:
            steps.append(str(error))
            uncertain = error.uncertain
            if error.code in ('APP_LOGIN_REQUIRED',):
                return {'state': 'login_required', 'message': '；'.join(steps[:8]) or str(error),
                        'steps': steps, 'wins': wins, 'uncertain': uncertain,
                        'code': error.code, 'dead': dead_state}
            failed = True
        return {
            'state': 'failed' if failed or uncertain else 'done',
            'message': '；'.join(steps[:8]) or '完成',
            'steps': steps,
            'wins': wins,
            'uncertain': uncertain,
            'done_today': bool(done_today) if 'done_today' in locals() else False,
            'code': '' if not failed else 'PARTIAL_FAILED',
            'dead': dead_state,
        }

    def run_seckill(self, target_ts=None):
        steps, wins = [], []
        uncertain = failed = False
        try:
            with self.connect() as client:
                target = float(target_ts) if target_ts else float(self.now())
                while self.now() < target - 0.25:
                    self.sleep(min(0.2, max(0.02, target - self.now() - 0.25)))
                for index in range(6):
                    try:
                        wins, message = self.seckill_fire(client, steps)
                    except DiyError as error:
                        if error.code in ('APP_LOGIN_REQUIRED',) or error.uncertain:
                            raise
                        message = '异常：%s' % error
                    if wins:
                        break
                    if index and self.now() > target + 90:
                        break
                    if index < 5:
                        self.sleep(4)
                if not wins:
                    message = message if 'message' in locals() else '未开抢'
        except DiyError as error:
            steps.append(str(error))
            uncertain = error.uncertain
            if error.code in ('APP_LOGIN_REQUIRED',):
                return {'state': 'login_required', 'message': str(error), 'wins': wins,
                        'uncertain': uncertain, 'code': error.code}
            failed = True
            message = str(error)
        return {
            'state': 'failed' if failed or uncertain else ('done' if wins else 'failed'),
            'message': ('秒杀成功：' + '、'.join(wins)) if wins else (message or '秒杀未成功'),
            'wins': wins,
            'uncertain': uncertain,
            'code': '' if wins else 'SECKILL_NOT_WON',
        }
