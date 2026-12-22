import { PluginTaskPage } from '../../components/PluginTaskPage';

export function WelfareOfficerPage() {
  return (
    <PluginTaskPage
      title="灵犀福利官"
      description="自动完成当日灵犀福利官打卡（周一至周三等已确认活动）并在本周满 3 次时领取 0.5 元话费兑换券（仅首档），本页显示打卡核对与领奖结果。"
      base="/api/welfare-officer"
    />
  );
}
