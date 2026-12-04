import { PluginTaskPage } from '../../components/PluginTaskPage';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

export function SeedPage() {
  return (
    <WorkspaceShell title="AI豆苗养成记">
      <PluginTaskPage title="AI豆苗养成记" base="/api/seed"
        description="每日签到 + 浏览/分享任务赚阳光值，完成后自动领取；订购与邀请好友不代做。" />
    </WorkspaceShell>
  );
}
