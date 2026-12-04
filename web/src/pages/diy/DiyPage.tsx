import { PluginTaskPage } from '../../components/PluginTaskPage';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

export function DiyPage() {
  return (
    <WorkspaceShell title="通用活动任务">
      <PluginTaskPage title="通用活动任务" base="/api/diy" activityMode supportsActivities
        description="按配置的活动页完成每日代币任务并抽奖；入口、componentId 与抽奖窗口都可自行维护。" />
    </WorkspaceShell>
  );
}
