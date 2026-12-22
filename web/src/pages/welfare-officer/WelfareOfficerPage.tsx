import { PluginTaskPage } from '../../components/PluginTaskPage';

export function WelfareOfficerPage() {
  return (
    <PluginTaskPage
      title="灵犀福利官"
      description="本周打卡满 3 次自动领取 0.5 元话费兑换券（仅首档）；打卡由完成对应活动自动记录（AI豆/签到/周三/网龄/爱购/周六/追剧），本页负责核对和领奖。"
      base="/api/welfare-officer"
    />
  );
}
