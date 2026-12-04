import unittest
from datetime import datetime, timedelta, timezone

from activities.cmlive.client import CmliveError, video_tasks
from activities.cmlive.scheduler import CmliveScheduler

SUNDAY = datetime(2026, 12, 6, 20, 0, tzinfo=timezone(timedelta(hours=8)))
FRIDAY = datetime(2026, 12, 4, 10, 0, tzinfo=timezone(timedelta(hours=8)))
ID = 'd' * 32
ACCOUNT = {'id': ID, 'name': '主号', 'phone_masked': '138****0000', 'status': 'active'}


class VideoTaskFilterTests(unittest.TestCase):
    def test_only_available_video_tasks_are_picked(self):
        data = {'undoTodayTaskList': [
            {'taskId': 1, 'name': '视频周日1', 'taskStage': 'UNDO', 'todayRemain': 1,
             'earnOpportunity': 1, 'url': 'https://v.cmcc-cs.cn/cmlive/x', 'param': 'QWHD_1'},
            {'taskId': 2, 'name': '视频周日2', 'taskStage': 'UNDO', 'todayRemain': 1, 'earnOpportunity': 1},
            {'taskId': 3, 'name': '视频已完成', 'taskStage': 'DONE', 'todayRemain': 1, 'earnOpportunity': 1},
            {'taskId': 4, 'name': '别的任务', 'taskStage': 'UNDO', 'todayRemain': 1, 'earnOpportunity': 1},
        ]}
        picked = video_tasks(data)
        self.assertEqual([task['taskId'] for task in picked], [1, 2])

    def test_a_single_leftover_todo_counts_as_the_video_task(self):
        data = {'undoTodayTaskList': [{'taskId': 9, 'name': '看看视频', 'taskStage': 'UNDO',
                                       'todayRemain': 1, 'earnOpportunity': 1}]}
        self.assertEqual(len(video_tasks(data)), 1)


class StubClient:
    def __init__(self, *, signed=False, remain=0, video=None, fail=None):
        self.signed, self._remain, self.fail = signed, remain, fail
        self.video = video or (['✓ 看精彩视频 完成'], 1)
        self.calls = []

    def sign_state(self):
        return self.signed

    def sign(self):
        self.calls.append('sign')
        return '打卡成功'

    def run_video(self):
        self.calls.append('video')
        return self.video

    def remain(self):
        self.calls.append('remain')
        return self._remain

    def lottery(self, times):
        self.calls.append(('lottery', times))
        return [{'prizeName': '5元话费'}] + [None] * (times - 1), 0


class CmliveSchedulerTests(unittest.TestCase):
    def build(self, client, now=FRIDAY):
        return CmliveScheduler(lambda _id: {}, lambda: [dict(ACCOUNT)],
                               client_factory=lambda _p: client, now=lambda: now)

    def test_daily_run_signs_in_and_completes_video_tasks_once(self):
        client = StubClient()
        scheduler = self.build(client)
        result = scheduler.run(ID)
        self.assertEqual(result['state'], 'done')
        self.assertEqual(client.calls, ['sign', 'video', 'remain'])
        self.assertEqual(scheduler.run(ID), result)
        self.assertEqual(client.calls, ['sign', 'video', 'remain'])

    def test_already_signed_is_not_signed_again(self):
        client = StubClient(signed=True)
        self.build(client).run(ID)
        self.assertNotIn('sign', client.calls)

    def test_lottery_only_runs_on_sunday_and_uses_every_ticket(self):
        friday = StubClient(remain=3)
        self.build(friday).run(ID)
        self.assertNotIn(('lottery', 3), friday.calls)
        sunday = StubClient(remain=3)
        result = self.build(sunday, SUNDAY).run(ID)
        self.assertIn(('lottery', 3), sunday.calls)
        self.assertIn('中奖 5元话费', result['message'])
        self.assertIn('未中奖', result['message'])

    def test_login_failure_is_recorded_as_login_required(self):
        class Denied(StubClient):
            def sign_state(self):
                raise CmliveError('共享 APP 登录不可用，请在账号管理重新登录。',
                                  'APP_LOGIN_REQUIRED', 401)
        scheduler = self.build(Denied())
        self.assertEqual(scheduler.run(ID)['state'], 'login_required')
        self.assertEqual(scheduler.status()['accounts'][0]['state'], 'login_required')

    def test_settings_validate_the_start_clock(self):
        scheduler = self.build(StubClient())
        self.assertEqual(scheduler.update_settings({'enabled': False, 'start_time': '08:05'})['settings'],
                         {'enabled': False, 'start_time': '08:05'})
        with self.assertRaises(CmliveError):
            scheduler.update_settings({'enabled': True, 'start_time': '25:00'})


class CmliveRouteTests(unittest.TestCase):
    def setUp(self):
        from workspace_test_support import create_app
        self.app = create_app()
        self.app.testing = True
        self.http = self.app.test_client()
        self.http.get('/')

    def test_page_and_status_are_served(self):
        self.assertEqual(self.http.get('/cmlive').status_code, 200)
        self.assertTrue(self.http.get('/api/cmlive/status').json['settings']['enabled'])

    def test_run_requires_a_known_account(self):
        response = self.http.post('/api/cmlive/run', json={'id': 'f' * 32})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(self.http.post('/api/cmlive/run', json={}).status_code, 400)


if __name__ == '__main__':
    unittest.main()
