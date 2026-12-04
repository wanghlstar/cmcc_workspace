import { PluginTaskPage } from '../../components/PluginTaskPage';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

export function AssessPage() {
  return (
    <WorkspaceShell title="评价有礼">
      <PluginTaskPage title="评价有礼" base="/api/assess"
        description="每周满分评价一次得 10 评价币，余额够就自动兑换话费券；每月限兑 4 次。" />
    </WorkspaceShell>
  );
}
