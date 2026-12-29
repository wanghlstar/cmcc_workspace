import unittest
from datetime import datetime
from threading import RLock
from unittest.mock import Mock, patch

from activities.bill26.scheduler import Bill26Scheduler
from activities.cmread_yuekan.scheduler import DEFAULT_SETTINGS as CMREAD_SETTINGS, SESSION_SCOPE
from recharge.cmcc import SHANGHAI
from workspace.feature_control import FeatureControl


class Store:
    def __init__(self):
        self.data = {}

    def load_activity_data(self, scope):
        return self.data.get(scope)

    def save_activity_data(self, scope, value):
        self.data[scope] = value


class NewPackageFixTests(unittest.TestCase):
    def test_bill26_loop_wakes_once_on_settings_change_without_hotsleep(self):
        store = Store()
        scheduler = Bill26Scheduler(lambda: [], None, store, now=lambda: datetime(2026, 12, 28, 9, 30, tzinfo=SHANGHAI))
        ticks = []
        scheduler._auto_tick = lambda: ticks.append(1)
        scheduler.start()
        try:
            scheduler.update_settings({'enabled': False})
            scheduler.update_settings({'enabled': True})
            scheduler.shutdown(wait=True)
        finally:
            scheduler.shutdown(wait=False)
        self.assertLessEqual(len(ticks), 3)

    def test_bill26_auto_tick_respects_feature_switch(self):
        from flask import Flask
        scheduler = Bill26Scheduler(lambda: [], None, Store(), now=lambda: datetime(2026, 12, 28, 9, 30, tzinfo=SHANGHAI))
        control = FeatureControl(Flask('fix-test'), Store())
        control.register('bill26', '年度通信人设', '/bill26', ('/bill26',))
        control.bind_scheduler('bill26', scheduler, background=('_auto_tick',))
        client = Mock()
        scheduler._client = lambda login_id: client
        scheduler.update_settings({'enabled': True})
        control.set_enabled('bill26', False)
        scheduler._auto_tick()
        client.connect.assert_not_called()

    def test_cmread_scope_is_namespaced_and_autotask_default_enabled(self):
        self.assertEqual(SESSION_SCOPE, 'cmread-yuekan:session')
        self.assertTrue(CMREAD_SETTINGS['enabled'])

    def test_migu_video_disconnected_claims_are_rejected(self):
        from activities.migu_video.scheduler import MiguVideoScheduler
        scheduler = MiguVideoScheduler(lambda: [{'id': 'a1', 'status': 'active'}], None, None)
        for kind in ('claim-traffic', 'claim-lottery'):
            with self.assertRaises(Exception) as ctx:
                scheduler.run('a1', kind, confirmed=True)
            self.assertEqual(getattr(ctx.exception, 'code', ''), 'NOT_CONNECTED')

    def test_builtin_cleanup_covers_all_new_packages(self):
        from workspace.platform_manager import BUILTIN_CLEANUP
        expected = {'bill26', 'canvas-lottery', 'cloud-play', 'cmread-yuekan', 'guandan',
                    'hebao', 'hotline-week', 'migu-video', 'qwhd-gifts'}
        self.assertTrue(expected.issubset(BUILTIN_CLEANUP))
        self.assertIn('cmread-yuekan:session', BUILTIN_CLEANUP['cmread-yuekan']['credential_scopes'])
        self.assertNotIn('session', BUILTIN_CLEANUP['cmread-yuekan']['credential_scopes'])


if __name__ == '__main__':
    unittest.main()
