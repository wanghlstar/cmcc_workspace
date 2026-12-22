import { PluginTaskPage } from '../../components/PluginTaskPage';

export function DailyGiftPage() {
  return (
    <PluginTaskPage
      title="日日领好礼"
      description="自动完成每日签到并领取可用抽奖机会，本页显示签到与抽奖结果。"
      base="/api/daily-gift"
    />
  );
}
