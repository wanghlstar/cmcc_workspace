"""幸运转转赚（activityId 17926）：浏览我的权益页任务后按月抽奖并领奖。"""
from __future__ import annotations

from activities.coc3_shop import Coc3Error, Coc3ShopClient

ORIGIN_PAGE = 'https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/'
ACTIVITY_ID = 17926
CHANNEL = 'P00000011939'
PAGE_CHANNEL = 'P00000010835'
PAGE_URL = ORIGIN_PAGE + 'xyzzz?pageRecorded=true'
DRAW_REFERER = 'xyzzz'
WT_AC = 'P00000131356_'
TASK_IDS = [3274]
TASK_PAGE = {3274: 'xyzzz'}
TASK_NAME = {3274: '浏览我的权益页'}
MAX_DRAWS = 5


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _todo(tasks):
    return [task for task in tasks
            if _int(task.get('completedNum')) < _int(task.get('totalNum'), 1)]


class XyzzClient(Coc3ShopClient):
    page_url = PAGE_URL

    def status(self):
        with self.connect() as session:
            remain = self.remain(session, ACTIVITY_ID)
            todo = _todo(self.tasks(session, TASK_IDS, scene=1))
            return {'remain': remain, 'todo': todo}

    def run(self):
        messages, wins = [], []
        failed = uncertain = False
        try:
            with self.connect() as session:
                remain0 = self.remain(session, ACTIVITY_ID)
                messages.append('初始抽奖机会 %d 次' % remain0)
                try:
                    ok, detail = self.visit_task(
                        session, {'channelCode': PAGE_CHANNEL, 'visitUrl': 'wdqy'},
                        stage='页面访问', tries=1)
                    messages.append('页面访问已上报' if ok else '页面访问跳过：%s' % detail)
                except Coc3Error as error:
                    if error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH', 'SESSION_EXPIRED') or error.uncertain:
                        raise
                    messages.append('页面访问跳过：%s' % error)

                todo = _todo(self.tasks(session, TASK_IDS, scene=1))
                messages.append('待做任务 %d 个' % len(todo))
                for index, task in enumerate(todo):
                    task_id = _int(task.get('taskId'))
                    if not task_id:
                        continue
                    name = TASK_NAME.get(task_id, str(task_id))
                    ok, detail = self.visit_task(session, {
                        'channelCode': CHANNEL,
                        'visitUrl': TASK_PAGE.get(task_id, DRAW_REFERER),
                        'taskId': task_id,
                    }, stage='任务访问', tries=1)
                    if ok:
                        messages.append('%s：完成' % name)
                    else:
                        messages.append('%s：失败(%s)' % (name, detail))
                        failed = True
                    if index + 1 < len(todo):
                        self.sleep(2)

                remain = self.remain(session, ACTIVITY_ID)
                messages.append('任务后抽奖机会 %d 次' % remain)
                for index in range(min(remain, MAX_DRAWS)):
                    try:
                        if self.remain(session, ACTIVITY_ID) <= 0:
                            break
                        outcome = self.draw_once(
                            session, activity_id=ACTIVITY_ID, channel_no=CHANNEL,
                            referer=DRAW_REFERER, wt_ac=WT_AC, manual_receive=True,
                            stage='幸运转转赚抽奖')
                    except Coc3Error as error:
                        if error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH', 'SESSION_EXPIRED') or error.uncertain:
                            raise
                        messages.append('第 %d 抽异常：%s' % (index + 1, error))
                        failed = True
                        break
                    if outcome.get('no_chance'):
                        messages.append('已无抽奖次数')
                        break
                    if outcome.get('won'):
                        wins.append(outcome['name'])
                        messages.append('第 %d 抽中：%s' % (index + 1, outcome['name']))
                        if outcome.get('record'):
                            try:
                                self.receive_prize(
                                    session, activity_type=3, channel_no=CHANNEL,
                                    referer=DRAW_REFERER, serial_numbers=[outcome['record']],
                                    wt_ac=WT_AC, stage='幸运转转赚领奖')
                                messages.append('奖品已领取')
                            except Coc3Error as error:
                                if error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH', 'SESSION_EXPIRED') or error.uncertain:
                                    raise
                                messages.append('奖品领取待核对：%s' % error)
                        else:
                            messages.append('中奖记录待核对')
                    else:
                        messages.append('第 %d 抽未中奖' % (index + 1))
                    self.sleep(1.5)
                remain2 = self.remain(session, ACTIVITY_ID)
                messages.append('剩余抽奖机会 %d 次' % remain2)
        except Coc3Error as error:
            messages.append(str(error))
            uncertain = error.uncertain
            if error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH'):
                return {'state': 'login_required', 'message': '；'.join(messages),
                        'uncertain': uncertain, 'code': error.code, 'wins': wins}
            failed = True
        return {
            'state': 'failed' if failed or uncertain else 'done',
            'message': '；'.join(messages) or '今日已核对',
            'uncertain': uncertain,
            'wins': wins,
            'code': '' if not failed else 'PARTIAL_FAILED',
        }
