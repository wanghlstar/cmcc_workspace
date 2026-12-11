import { PluginTaskPage } from '../../components/PluginTaskPage';

export function WelfareOfficerPage() {
  return (
    <PluginTaskPage
      title="灵犀福利官"
      description="本周打卡 3/5/7 次可领 0.5/2/3 元话费券；打卡需完成对应活动（AI豆/签到/周三/网龄/爱购/周六/追剧），本页负责核对和领奖。"
      base="/api/welfare-officer"
    />
  );
}
