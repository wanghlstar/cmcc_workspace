import { PluginTaskPage } from '../../components/PluginTaskPage';

export function LuckyThreePage() {
  return (
    <PluginTaskPage
      title="幸运三日签"
      description="自动核对幸运三日签第二天、第三天抽奖资格并抽奖，本页显示每日核对结果。"
      base="/api/lucky-three"
    />
  );
}
