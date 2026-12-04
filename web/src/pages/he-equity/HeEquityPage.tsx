import {
  CloudUploadOutlined,
  DeleteOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SettingOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Flex,
  Input,
  Modal,
  Popconfirm,
  Switch,
  Table,
  Tag,
  Typography,
  theme as antdTheme,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { TagProps } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import {
  deleteHeEquityAccount,
  fetchHeEquityStatus,
  importHeEquityAccounts,
  runHeEquityAccount,
  saveHeEquitySettings,
} from '../../api/heEquity';
import type { HeEquityAccount, HeEquityStatus } from '../../api/heEquity';
import { useVisibilityPoll } from '../../shell/hooks/useVisibilityPoll';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

const { Text } = Typography;
const TIME_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/;

function stateMeta(account: HeEquityAccount): { text: string; color: TagProps['color'] } {
  if (account.running) return { text: '领取中', color: 'processing' };
  if (account.state === 'success') return { text: '领取成功', color: 'success' };
  if (account.state === 'claimed') return { text: '今日已领取', color: 'success' };
  if (account.state === 'soldout') return { text: '已领完', color: 'warning' };
  if (account.state === 'not_started') return { text: '未开始', color: 'default' };
  if (account.state === 'ended') return { text: '本场已结束', color: 'default' };
  if (account.state === 'login_required') return { text: 'Cookie 失效', color: 'error' };
  if (account.state === 'failed') return { text: '本次未完成', color: 'warning' };
  return { text: '待领取', color: 'default' };
}

function levelText(account: HeEquityAccount): string {
  if (!account.level) return '—';
  return `${account.level} · ${account.amount ?? '?'} 元`;
}

export function HeEquityPage() {
  const { token } = antdTheme.useToken();
  const [model, setModel] = useState<HeEquityStatus | null>(null);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [working, setWorking] = useState('');
  const [importOpen, setImportOpen] = useState(false);
  const [cookieText, setCookieText] = useState('');
  const [importing, setImporting] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [timeText, setTimeText] = useState('00:05, 10:00, 15:00');
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      setModel(await fetchHeEquityStatus());
      setError('');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取状态失败。');
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);
  useVisibilityPoll(() => void load(), 12000);

  const openSettings = () => {
    setEnabled(model?.settings.enabled !== false);
    setTimeText((model?.settings.times ?? ['00:05', '10:00', '15:00']).join(', '));
    setFeedback('');
    setSettingsOpen(true);
  };

  const saveSettings = async () => {
    const times = timeText.split(/[,，\s]+/).map((item) => item.trim()).filter(Boolean);
    if (!times.length || times.some((item) => !TIME_PATTERN.test(item))) {
      setError('领取时间请使用 HH:MM 格式，并用逗号分隔。');
      return;
    }
    setSaving(true);
    try {
      const result = await saveHeEquitySettings({ enabled, times });
      setSettingsOpen(false);
      setFeedback(result.message || '设置已保存');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setSaving(false);
    }
  };

  const importAccounts = async () => {
    if (!cookieText.trim()) {
      setError('请粘贴河北移动 Cookie。');
      return;
    }
    setImporting(true);
    try {
      const result = await importHeEquityAccounts(cookieText);
      setImportOpen(false);
      setCookieText('');
      setFeedback(`${result.message || '账号已保存'}${result.warning ? ` ${result.warning}` : ''}`);
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setImporting(false);
    }
  };

  const run = async (account?: HeEquityAccount) => {
    const key = account?.id || 'all';
    setWorking(key);
    setFeedback(account ? '正在登录并领取，请稍候…' : '正在为全部账号领取，稍后刷新查看结果…');
    try {
      const result = await runHeEquityAccount(account?.id);
      setFeedback(result.message || '已完成');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '执行失败。');
    } finally {
      setWorking('');
    }
  };

  const remove = async (account: HeEquityAccount) => {
    setWorking(account.id);
    try {
      const result = await deleteHeEquityAccount(account.id);
      setFeedback(result.message || '账号已移除');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '移除失败。');
    } finally {
      setWorking('');
    }
  };

  const columns: ColumnsType<HeEquityAccount> = [
    {
      title: '账号',
      key: 'account',
      width: 190,
      render: (_, row) => (
        <Flex vertical gap={0}>
          <Text strong className="tabular-nums">{row.phone_masked}</Text>
          <Text type="secondary" style={{ fontSize: 11.5 }}>河北移动</Text>
        </Flex>
      ),
    },
    {
      title: '等级 / 权益',
      key: 'level',
      width: 150,
      render: (_, row) => (
        <Text type={row.level ? undefined : 'secondary'}>{levelText(row)}</Text>
      ),
    },
    {
      title: '今日',
      key: 'state',
      width: 120,
      render: (_, row) => {
        const meta = stateMeta(row);
        return <Tag color={meta.color}>{meta.text}</Tag>;
      },
    },
    {
      title: '最近结果',
      key: 'message',
      render: (_, row) => (
        <Text type="secondary" style={{ fontSize: 12.5 }}>{row.message || '—'}</Text>
      ),
    },
    {
      title: '操作',
      key: 'action',
      width: 168,
      render: (_, row) => (
        <Flex gap={6}>
          <Button
            size="small"
            icon={<PlayCircleOutlined />}
            loading={working === row.id}
            disabled={Boolean(working) || row.running}
            onClick={() => void run(row)}
          >
            领取
          </Button>
          <Popconfirm
            title="移除账号"
            description="保存的 Cookie 与记录会一并删除。"
            okText="移除"
            cancelText="取消"
            onConfirm={() => void remove(row)}
          >
            <Button size="small" danger icon={<DeleteOutlined />} aria-label="移除账号" disabled={Boolean(working)} />
          </Popconfirm>
        </Flex>
      ),
    },
  ];

  const rows = (model?.accounts ?? []).map((row) => ({ ...row, key: row.id }));
  const autoText = model?.settings.enabled === false
    ? '自动领取已关闭，手动按钮始终可用。'
    : `周三 ${(model?.settings.times ?? []).join(' / ') || '—'} 自动领取（北京时间）。`;

  return (
    <WorkspaceShell title="河北周三权益日">
      <Flex vertical gap={16}>
        <Card size="small">
          <Flex align="center" justify="space-between" gap={12} wrap>
            <Flex vertical gap={4}>
              <Text strong style={{ fontSize: 18 }}>河北周三权益日</Text>
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                服务评价官每周三领话费券：白银 5 元、黄金 10 元、钻石 20 元；官方场次 00:00 / 10:00 / 15:00。
              </Text>
            </Flex>
            <Flex gap={8} wrap>
              <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
              <Button icon={<CloudUploadOutlined />} onClick={() => setImportOpen(true)}>导入账号</Button>
              <Button icon={<SettingOutlined />} onClick={openSettings}>自动设置</Button>
              <Button
                type="primary"
                icon={<ThunderboltOutlined />}
                loading={working === 'all' || Boolean(model?.batch_running)}
                disabled={Boolean(working) || !rows.length}
                onClick={() => void run()}
              >
                全部领取
              </Button>
            </Flex>
          </Flex>
          <Flex align="center" gap={12} style={{ marginTop: 10, fontSize: 12, color: token.colorTextTertiary }} wrap>
            <span>{autoText}</span>
            <span>{model?.date_text ?? ''}{model?.is_wednesday === false ? '（今天不是周三，仅可手动测试）' : ''}</span>
            <span>共 {rows.length} 个账号</span>
          </Flex>
        </Card>
        {error && <Alert type="error" showIcon closable title={error} onClose={() => setError('')} />}
        {feedback && <Alert type="success" showIcon closable title={feedback} onClose={() => setFeedback('')} />}
        {model?.warning && <Alert type="warning" showIcon title={model.warning} />}
        <Card size="small" styles={{ body: { padding: 0 } }}>
          <Table<HeEquityAccount>
            size="middle"
            columns={columns}
            dataSource={rows}
            pagination={false}
            locale={{ emptyText: '还没有账号，点击右上角「导入账号」粘贴河北移动 Cookie。' }}
          />
        </Card>
      </Flex>

      <Modal
        title="导入河北移动账号"
        open={importOpen}
        onCancel={() => setImportOpen(false)}
        onOk={() => void importAccounts()}
        okText="保存账号"
        cancelText="取消"
        confirmLoading={importing}
        width={640}
      >
        <Flex vertical gap={12}>
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            每行一个账号，直接粘贴抓包得到的 Cookie。只需包含 <Text code>USERID</Text>、
            <Text code>SESSIONTKEN</Text>、<Text code>SmsNoPwdLoginCookie</Text> 三个字段，其他字段会自动忽略。
          </Text>
          <Input.TextArea
            rows={7}
            value={cookieText}
            onChange={(event) => setCookieText(event.target.value)}
            placeholder={'USERID=13800138000; SESSIONTKEN=...; SmsNoPwdLoginCookie=...'}
            spellCheck={false}
          />
          <Text type="secondary" style={{ fontSize: 12 }}>
            Cookie 只保存在本机加密数据库，不会上传；过期后重新粘贴同一号码即可覆盖。
          </Text>
        </Flex>
      </Modal>

      <Modal
        title="自动领取设置"
        open={settingsOpen}
        onCancel={() => setSettingsOpen(false)}
        onOk={() => void saveSettings()}
        okText="保存设置"
        cancelText="取消"
        confirmLoading={saving}
      >
        <Flex vertical gap={14}>
          <Flex align="center" justify="space-between" gap={12}>
            <Flex vertical>
              <Text strong>周三自动领取</Text>
              <Text type="secondary" style={{ fontSize: 11.5 }}>
                每场只试一次，失败会在 10 分钟内最多补试 3 次；成功后当天停止。
              </Text>
            </Flex>
            <Switch checked={enabled} onChange={setEnabled} />
          </Flex>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>领取时间（北京时间）</Text>
            <Input
              value={timeText}
              onChange={(event) => setTimeText(event.target.value)}
              placeholder="00:05, 10:00, 15:00"
            />
            <Text type="secondary" style={{ fontSize: 11.5 }}>
              多个时间用逗号分隔；建议在官方场次后留几秒。
            </Text>
          </div>
        </Flex>
      </Modal>
    </WorkspaceShell>
  );
}
