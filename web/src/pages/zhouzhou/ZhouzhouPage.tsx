import { PluginTaskPage } from '../../components/PluginTaskPage';

export function ZhouzhouPage() {
  return (
    <PluginTaskPage
      title="周周有权益"
      description="自动完成周周有权益浏览任务并抽奖，本页显示每日核对与抽奖结果。"
      base="/api/zhouzhou"
    />
  );
}
