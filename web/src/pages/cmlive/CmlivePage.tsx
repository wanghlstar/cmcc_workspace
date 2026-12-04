import { PluginTaskPage } from '../../components/PluginTaskPage';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

export function CmlivePage() {
  return (
    <WorkspaceShell title="追剧领福利">
      <PluginTaskPage title="追剧领福利" base="/api/cmlive"
        description="每日打卡；完成「看精彩视频」任务各 +1 次抽奖机会（每周最多 8 次、周日可做 2 次）；抽奖仅周日开放、过期作废。" />
    </WorkspaceShell>
  );
}
