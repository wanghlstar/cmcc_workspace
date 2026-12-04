import { ReloadOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Flex, Switch, Typography, theme as antdTheme } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import { fetchAutomation, switchAutomation } from '../api/automation';
import type { AutomationAccount, AutomationFeature } from '../api/automation';

const { Text } = Typography;

export function AccountAutomationCard() {
  const { token } = antdTheme.useToken();
  const [features, setFeatures] = useState<AutomationFeature[]>([]);
  const [accounts, setAccounts] = useState<AutomationAccount[]>([]);
  const [pending, setPending] = useState('');
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    try {
      const data = await fetchAutomation();
      setFeatures(data.features ?? []);
      setAccounts(data.accounts ?? []);
      setError('');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '自动任务设置读取失败。');
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const toggle = useCallback(
    async (account: AutomationAccount, feature: AutomationFeature, enabled: boolean) => {
      const key = account.id + ':' + feature.id;
      setPending(key);
      setError('');
      try {
        const result = await switchAutomation({ id: account.id, feature: feature.id, enabled });
        setAccounts((rows) =>
          rows.map((row) => (row.id === account.id ? { ...row, switches: result.account.switches } : row)),
        );
        setMessage(result.message);
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : '自动任务设置保存失败。');
      } finally {
        setPending('');
      }
    },
    [],
  );

  return (
    <Card
      size="small"
      style={{ marginTop: 16 }}
      title={
        <Flex align="center" gap={8}>
          <Text strong style={{ fontSize: 14 }}>
            按账号的自动任务
          </Text>
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            关掉后只停自动执行，随时可以手动运行
          </Text>
        </Flex>
      }
      extra={
        <Button size="small" icon={<ReloadOutlined />} onClick={() => void load()}>
          刷新
        </Button>
      }
    >
      {error && <Alert type="error" showIcon title={error} style={{ marginBottom: 12 }} />}
      {message && <Alert type="success" showIcon title={message} style={{ marginBottom: 12 }} />}
      {accounts.length === 0 ? (
        <Text type="secondary" style={{ fontSize: 12.5 }}>
          共享账号池里还没有账号。
        </Text>
      ) : (
        <Flex vertical gap={10}>
          {accounts.map((account) => (
            <Flex
              key={account.id}
              align="center"
              justify="space-between"
              gap={12}
              wrap
              style={{ paddingBottom: 8, borderBottom: `1px solid ${token.colorSplit}` }}
            >
              <Flex vertical gap={2} style={{ minWidth: 0 }}>
                <Text strong className="tabular-nums" style={{ fontSize: 13 }}>
                  {account.name || account.phone_masked}
                </Text>
                <Text type="secondary" className="tabular-nums" style={{ fontSize: 11.5 }}>
                  {account.name ? account.phone_masked : ''}
                  {account.status !== 'active' ? ' 需要重新登录' : ''}
                </Text>
              </Flex>
              <Flex align="center" gap={16} wrap>
                {features.map((feature) => (
                  <Flex key={feature.id} align="center" gap={6}>
                    <Text style={{ fontSize: 12.5 }}>{feature.title}</Text>
                    <Switch
                      size="small"
                      checked={account.switches[feature.id] !== false}
                      loading={pending === account.id + ':' + feature.id}
                      onChange={(checked) => void toggle(account, feature, checked)}
                    />
                  </Flex>
                ))}
              </Flex>
            </Flex>
          ))}
        </Flex>
      )}
      <Text type="secondary" style={{ display: 'block', marginTop: 10, fontSize: 11.5, lineHeight: '16px' }}>
        星动日：关闭后不再自动签到、也不会在准备时间为该账号建立活动凭据。
        天天转金喜、网龄惊喜礼：关闭后不进入每日自动队列。
        河北周三权益日：关闭后不自动领取，手动按钮不受影响（仍需绑定河北 Cookie）。
      </Text>
    </Card>
  );
}
