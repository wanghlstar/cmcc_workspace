"""周周有权益（activityId 17765）：浏览任务攒次数后自动抽奖。"""
from __future__ import annotations

from activities.coc3_shop import Coc3Error, Coc3ShopClient

ORIGIN_PAGE = 'https://dev.coc.10086.cn/coc3/canvas/rightsmarket-h5-canvas/online/'
ACTIVITY_ID = 17765
CHANNEL = 'P00000152631'
PAGE_URL = ORIGIN_PAGE + 'zzcj2?channelCode=' + CHANNEL
DRAW_REFERER = 'zzcj3'
WT_AC = 'P00000153130_'
TASK_IDS = [3144, 3145, 3146, 3147, 3148, 3149, 3150, 3151, 3152]
TASK_PAGE = {
    3144: 'wdqy', 3145: 'zzcj3', 3146: 'home', 3147: 'zzcj3', 3148: 'szshhyy',
    3149: 'jzhw', 3150: 'tjhw2025MALL', 3151: 'newbojin', 3152: 'agzbj',
}
TASK_NAME = {
    3144: '浏览我的权益页', 3145: '浏览签到有礼活动', 3146: '访问移动爱购商城',
    3147: '浏览探索频道', 3148: '逛甄选专区', 3149: '逛九州好物专区',
    3150: '逛19.9元特价专区', 3151: '浏览铂金会员页面', 3152: '访问爱购直播间',
}
TASK_VISIT_TRIES = 5
MAX_DRAWS = 20


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _todo(tasks):
    return [task for task in tasks
            if _int(task.get('completedNum')) < _int(task.get('totalNum'), 1)]


class ZhouzhouClient(Coc3ShopClient):
    page_url = PAGE_URL

    def status(self):
        with self.connect() as session:
            activity = self.current_lottery(session, ACTIVITY_ID).get('activity') or {}
            remain = self.remain(session, ACTIVITY_ID)
            todo = _todo(self.tasks(session, TASK_IDS, scene=0))
            return {'activity': activity, 'remain': remain, 'todo': todo}

    def run(self):
        messages, wins = [], []
        failed = uncertain = False
        try:
            with self.connect() as session:
                remain0 = self.remain(session, ACTIVITY_ID)
                messages.append('初始抽奖机会 %d 次' % remain0)
                try:
                    ok, detail = self.visit_task(
                        session, {'channelCode': CHANNEL, 'visitUrl': DRAW_REFERER},
                        stage='页面访问', tries=1)
                    messages.append('页面访问已上报' if ok else '页面访问跳过：%s' % detail)
                except Coc3Error as error:
                    if error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH', 'SESSION_EXPIRED') or error.uncertain:
                        raise
                    messages.append('页面访问跳过：%s' % error)

                todo = _todo(self.tasks(session, TASK_IDS, scene=0))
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
                    }, stage='任务访问', tries=TASK_VISIT_TRIES)
                    if ok:
                        messages.append('%s：完成' % name)
                    else:
                        messages.append('%s：失败(%s)' % (name, detail))
                        failed = True
                    if index + 1 < len(todo):
                        self.sleep(3)

                remain = self.remain(session, ACTIVITY_ID)
                messages.append('任务后抽奖机会 %d 次' % remain)
                for index in range(min(remain, MAX_DRAWS)):
                    try:
                        outcome = self.draw_once(
                            session, activity_id=ACTIVITY_ID, channel_no=CHANNEL,
                            referer=DRAW_REFERER, wt_ac=WT_AC, stage='周周有权益抽奖')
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
                    else:
                        messages.append('第 %d 抽未中奖' % (index + 1))
                    if index + 1 < min(remain, MAX_DRAWS):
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
