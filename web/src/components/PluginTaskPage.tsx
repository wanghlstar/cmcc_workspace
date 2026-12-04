import { PlayCircleOutlined, ReloadOutlined, SettingOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Flex, Input, Modal, Switch, Table, Tag, Typography, theme as antdTheme } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useCallback, useEffect, useState } from 'react';
import { fetchPluginStatus, runPlugin, savePluginSettings } from '../api/pluginTasks';
import type { PluginAccountRow, PluginStatus } from '../api/pluginTasks';

const { Text } = Typography;

export interface PluginTaskPageProps {
  title: string;
  description: string;
  base: string;
  activityMode?: boolean;
  supportsActivities?: boolean;
}

function stateOf(row: PluginAccountRow) {
  if (row.running) return { label: '执行中', color: 'processing' };
  if (row.state === 'done') return { label: '已完成', color: 'success' };
  if (row.state === 'login_required') return { label: '需要重新登录', color: 'error' };
  if (row.state === 'failed') return { label: '本次未完成', color: 'warning' };
  return { label: '今日待执行', color: 'default' };
}

export function PluginTaskPage({ title, description, base, activityMode, supportsActivities }: PluginTaskPageProps) {
  const { token } = antdTheme.useToken();
  const [model, setModel] = useState<PluginStatus | null>(null);
  const [working, setWorking] = useState('');
  const [feedback, setFeedback] = useState('');
  const [error, setError] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [startTime, setStartTime] = useState('09:30');
  const [activitiesText, setActivitiesText] = useState('');

  const load = useCallback(async () => {
    try {
      setModel(await fetchPluginStatus(base));
      setError('');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取状态失败。');
    }
  }, [base]);

  useEffect(() => {
    void load();
  }, [load]);

  const openSettings = () => {
    setEnabled(model?.settings.enabled !== false);
    setStartTime(String(model?.settings.start_time || '09:30'));
    setActivitiesText(JSON.stringify(model?.activities ?? [], null, 2));
    setFeedback('');
    setSettingsOpen(true);
  };

  const save = async () => {
    const payload: Record<string, unknown> = { enabled, start_time: startTime };
    if (supportsActivities) {
      try {
        payload.activities = JSON.parse(activitiesText);
      } catch {
        setError('活动配置不是合法 JSON。');
        return;
      }
    }
    try {
      await savePluginSettings(base, payload);
      setSettingsOpen(false);
      setFeedback('设置已保存');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败。');
    }
  };

  const run = async (row: PluginAccountRow) => {
    const key = (row.activity || '') + ':' + row.id;
    setWorking(key);
    setFeedback('正在执行，请稍候…');
    try {
      const result = await runPlugin(base, activityMode ? { activity: row.activity, id: row.id } : { id: row.id });
      setFeedback(result.message || '已完成');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '执行失败。');
    } finally {
      setWorking('');
    }
  };

  const columns: ColumnsType<PluginAccountRow> = [
    ...(activityMode
      ? [{ title: '活动', dataIndex: 'activity', key: 'activity', width: 150 } as ColumnsType<PluginAccountRow>[number]]
      : []),
    {
      title: '账号', key: 'account', width: 200,
      render: (_, row) => (
        <Flex vertical gap={0}>
          <Text strong className="tabular-nums">{row.name || row.phone_masked}</Text>
          {row.name ? <Text type="secondary" className="tabular-nums" style={{ fontSize: 11.5 }}>{row.phone_masked}</Text> : null}
        </Flex>
      ),
    },
    {
      title: '今日', key: 'state', width: 110,
      render: (_, row) => {
        const state = stateOf(row);
        return <Tag color={state.color}>{state.label}</Tag>;
      },
    },
    {
      title: '最近结果', key: 'message',
      render: (_, row) => <Text type="secondary" style={{ fontSize: 12.5 }}>{row.message || '—'}</Text>,
    },
    {
      title: '操作', key: 'action', width: 120,
      render: (_, row) => {
        const key = (row.activity || '') + ':' + row.id;
        return (
          <Button
            size="small"
            icon={<PlayCircleOutlined />}
            loading={working === key}
            disabled={Boolean(working) || row.status !== 'active'}
            onClick={() => void run(row)}
          >
            立即执行
          </Button>
        );
      },
    },
  ];

  const rows = (model?.accounts ?? []).map((row, index) => ({ ...row, key: (row.activity || '') + ':' + row.id + ':' + index }));

  return (
    <Flex vertical gap={16}>
      <Card size="small">
        <Flex align="center" justify="space-between" gap={12} wrap>
          <Flex vertical gap={4}>
            <Text strong style={{ fontSize: 18 }}>{title}</Text>
            <Text type="secondary" style={{ fontSize: 12.5 }}>{description}</Text>
          </Flex>
          <Flex gap={8}>
            <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
            <Button icon={<SettingOutlined />} onClick={openSettings}>自动设置</Button>
          </Flex>
        </Flex>
        <Flex align="center" gap={12} style={{ marginTop: 10, fontSize: 12, color: token.colorTextTertiary }}>
          <span>{model?.settings.enabled === false ? '自动任务已关闭，手动按钮始终可用。' : `每日 ${String(model?.settings.start_time || '')}（北京时间）自动执行，所有有效账号自动参与。`}</span>
          <span>共 {model?.accounts?.length ?? 0} 条</span>
        </Flex>
      </Card>
      {error && <Alert type="error" showIcon closable title={error} onClose={() => setError('')} />}
      {feedback && <Alert type="success" showIcon closable title={feedback} onClose={() => setFeedback('')} />}
      {model?.warning && <Alert type="warning" showIcon title={model.warning} />}
      <Card size="small" styles={{ body: { padding: 0 } }}>
        <Table<PluginAccountRow>
          size="middle"
          columns={columns}
          dataSource={rows}
          pagination={false}
          locale={{ emptyText: '共享账号池里还没有账号。' }}
        />
      </Card>
      <Modal
        title="自动设置"
        open={settingsOpen}
        onCancel={() => setSettingsOpen(false)}
        onOk={() => void save()}
        okText="保存设置"
        cancelText="取消"
      >
        <Flex vertical gap={14}>
          <Flex align="center" justify="space-between" gap={12}>
            <Flex vertical>
              <Text strong>每日自动执行</Text>
              <Text type="secondary" style={{ fontSize: 11.5 }}>晚启动或账号恢复登录后，补做当天尚未完成的任务。</Text>
            </Flex>
            <Switch checked={enabled} onChange={setEnabled} />
          </Flex>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>每日开始时间（北京时间）</Text>
            <Input type="time" value={startTime} onChange={(event) => setStartTime(event.target.value)} />
          </div>
          {supportsActivities && (
            <div>
              <Text strong style={{ display: 'block', marginBottom: 6 }}>活动配置（JSON）</Text>
              <Input.TextArea rows={8} value={activitiesText} onChange={(event) => setActivitiesText(event.target.value)} spellCheck={false} />
            </div>
          )}
        </Flex>
      </Modal>
    </Flex>
  );
}
