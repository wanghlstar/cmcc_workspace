import { PluginTaskPage } from '../../components/PluginTaskPage';

export function WelfareOfficerPage() {
  return (
    <PluginTaskPage
      title="灵犀福利官"
      description="按本周打卡 3/5/7 次，自动领取 0.5 元、2 元、3 元话费券。"
      base="/api/welfare-officer"
    />
  );
}
