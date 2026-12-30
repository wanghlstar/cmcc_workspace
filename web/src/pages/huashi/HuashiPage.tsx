import { PluginTaskPage } from '../../components/PluginTaskPage';

export function HuashiPage() {
  return (
    <PluginTaskPage
      title="花式宠你季"
      description="自动完成花式宠你季签到、任务与每日抽奖；周六 10/12/14 点自动参与秒杀，保留游戏币。本页显示每日结果。"
      base="/api/huashi"
    />
  );
}
