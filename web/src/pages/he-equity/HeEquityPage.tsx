import {
  CloudUploadOutlined,
  LinkOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SettingOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  InputNumber,
  Card,
  Flex,
  Input,
  Modal,
  Popconfirm,
  Select,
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
import { switchAutomation } from '../../api/automation';
import { useVisibilityPoll } from '../../shell/hooks/useVisibilityPoll';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

const { Text } = Typography;
const TIME_PATTERN = /^([01]\d|2[0-3]):[0-5]\d$/;

function stateMeta(account: HeEquityAccount): { text: string; color: TagProps['color'] } {
  if (!account.bound) return { text: '未绑定', color: 'default' };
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

function accountLabel(account: HeEquityAccount): string {
  return account.name ? `${account.name} · ${account.phone_masked}` : account.phone_masked;
}

export function HeEquityPage() {
  const { token } = antdTheme.useToken();
  const [model, setModel] = useState<HeEquityStatus | null>(null);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [working, setWorking] = useState('');
  const [bindOpen, setBindOpen] = useState(false);
  const [bindTarget, setBindTarget] = useState('');
  const [cookieText, setCookieText] = useState('');
  const [importing, setImporting] = useState(false);
  const [autoPending, setAutoPending] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [enabled, setEnabled] = useState(true);
  const [timeText, setTimeText] = useState('00:00, 10:00, 15:00');
  const [lead, setLead] = useState<number | null>(40);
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
    setTimeText((model?.settings.times ?? ['00:00', '10:00', '15:00']).join(', '));
    setLead(model?.settings.lead_seconds ?? 40);
    setFeedback('');
    setSettingsOpen(true);
  };

  const openBind = (account?: HeEquityAccount) => {
    const candidate = account || model?.accounts.find((row) => row.status === 'active' && !row.bound)
      || model?.accounts[0];
    if (!candidate) {
      setError('共享账号池里还没有账号，请先到「账号管理」登录。');
      return;
    }
    setBindTarget(candidate.id);
    setCookieText('');
    setFeedback('');
    setBindOpen(true);
  };

  const saveSettings = async () => {
    const times = timeText.split(/[,，\s]+/).map((item) => item.trim()).filter(Boolean);
    if (!times.length || times.some((item) => !TIME_PATTERN.test(item))) {
      setError('领取时间请使用 HH:MM 格式，并用逗号分隔。');
      return;
    }
    setSaving(true);
    try {
      if (lead === null || lead < 5 || lead > 120) {
        setError('提前准备时间需要 5-120 秒。');
        return;
      }
      const result = await saveHeEquitySettings({ enabled, times, lead_seconds: lead });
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
    if (!bindTarget) {
      setError('请选择共享账号池中的账号。');
      return;
    }
    if (!cookieText.trim()) {
      setError('请粘贴河北移动 Cookie。');
      return;
    }
    setImporting(true);
    try {
      const result = await importHeEquityAccounts(cookieText, bindTarget);
      setBindOpen(false);
      setCookieText('');
      setFeedback(`${result.message || '绑定成功'}${result.warning ? ` ${result.warning}` : ''}`);
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '绑定失败。');
    } finally {
      setImporting(false);
    }
  };

  const run = async (account?: HeEquityAccount) => {
    const key = account?.id || 'all';
    setWorking(key);
    setFeedback(account ? '正在登录并领取，请稍候…' : '正在为全部已绑定账号领取，稍后刷新查看结果…');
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

  const toggleAuto = async (account: HeEquityAccount, checked: boolean) => {
    setAutoPending(account.id);
    try {
      const result = await switchAutomation({ id: account.id, feature: 'he-equity', enabled: checked });
      setFeedback(result.message);
      setModel((previous) => previous ? {
        ...previous,
        accounts: previous.accounts.map((row) => row.id === account.id
          ? { ...row, auto_enabled: result.account.switches['he-equity'] !== false }
          : row),
      } : previous);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '自动开关保存失败。');
    } finally {
      setAutoPending('');
    }
  };

  const unbind = async (account: HeEquityAccount) => {
    setWorking(account.id);
    try {
      const result = await deleteHeEquityAccount(account.id);
      setFeedback(result.message || '已解除绑定');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '解绑失败。');
    } finally {
      setWorking('');
    }
  };

  const columns: ColumnsType<HeEquityAccount> = [
    {
      title: '账号池账号',
      key: 'account',
      width: 210,
      render: (_, row) => (
        <Flex vertical gap={0}>
          <Text strong className="tabular-nums">{accountLabel(row)}</Text>
          {row.status && row.status !== 'active'
            ? <Text type="danger" style={{ fontSize: 11.5 }}>共享账号需要重新登录</Text>
            : null}
        </Flex>
      ),
    },
    {
      title: '等级 / 权益',
      key: 'level',
      width: 150,
      render: (_, row) => <Text type={row.level ? undefined : 'secondary'}>{levelText(row)}</Text>,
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
      title: '自动',
      key: 'auto',
      width: 82,
      render: (_, row) => (
        <Switch
          size="small"
          checked={row.auto_enabled !== false}
          aria-label={`自动领取 ${row.phone_masked}`}
          loading={autoPending === row.id}
          disabled={!row.bound}
          onChange={(checked) => void toggleAuto(row, checked)}
        />
      ),
    },
    {
      title: '最近结果',
      key: 'message',
      render: (_, row) => <Text type="secondary" style={{ fontSize: 12.5 }}>{row.message || '—'}</Text>,
    },
    {
      title: '操作',
      key: 'action',
      width: 190,
      render: (_, row) => (
        <Flex gap={6}>
          {row.bound ? (
            <>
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
                title="解除河北 Cookie 绑定"
                description="只删除活动绑定，不删除账号管理里的共享账号。"
                okText="解绑"
                cancelText="取消"
                onConfirm={() => void unbind(row)}
              >
                <Button
                  size="small"
                  icon={<LinkOutlined />}
                  aria-label="解绑河北 Cookie"
                  disabled={Boolean(working)}
                >
                  解绑
                </Button>
              </Popconfirm>
            </>
          ) : (
            <Button size="small" type="primary" ghost icon={<CloudUploadOutlined />}
              disabled={Boolean(working)} onClick={() => openBind(row)}>
              绑定 Cookie
            </Button>
          )}
        </Flex>
      ),
    },
  ];

  const rows = (model?.accounts ?? []).map((row) => ({ ...row, key: row.id }));
  const boundCount = rows.filter((row) => row.bound).length;
  const autoText = model?.settings.enabled === false
    ? '自动领取已关闭，手动按钮始终可用。'
    : `周三 ${(model?.settings.times ?? []).join(' / ') || '—'} 自动领取：提前 ${model?.settings.lead_seconds ?? 40} 秒准备，到点提交（北京时间）。`;

  return (
    <WorkspaceShell title="河北周三权益日">
      <Flex vertical gap={16}>
        <Card size="small">
          <Flex align="center" justify="space-between" gap={12} wrap>
            <Flex vertical gap={4}>
              <Text strong style={{ fontSize: 18 }}>河北周三权益日</Text>
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                账号池里的共享账号各绑定一次河北移动 Cookie，即可每周三领话费券：白银 5 元、黄金 10 元、钻石 20 元。
                官方场次 00:00 / 10:00 / 15:00。
              </Text>
            </Flex>
            <Flex gap={8} wrap>
              <Button icon={<ReloadOutlined />} onClick={() => void load()}>刷新</Button>
              <Button icon={<CloudUploadOutlined />} onClick={() => openBind()}>绑定 Cookie</Button>
              <Button icon={<SettingOutlined />} onClick={openSettings}>自动设置</Button>
              <Button
                type="primary"
                icon={<ThunderboltOutlined />}
                loading={working === 'all' || Boolean(model?.batch_running)}
                disabled={Boolean(working) || !boundCount}
                onClick={() => void run()}
              >
                全部领取
              </Button>
            </Flex>
          </Flex>
          <Flex align="center" gap={12} style={{ marginTop: 10, fontSize: 12, color: token.colorTextTertiary }} wrap>
            <span>{autoText}</span>
            <span>{model?.date_text ?? ''}{model?.is_wednesday === false ? '（今天不是周三，仅可手动测试）' : ''}</span>
            <span>共 {rows.length} 个账号 · 已绑定 {boundCount}</span>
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
            locale={{ emptyText: '共享账号池里还没有账号，请先到「账号管理」登录。' }}
          />
        </Card>
      </Flex>

      <Modal
        title="绑定河北移动 Cookie"
        open={bindOpen}
        onCancel={() => setBindOpen(false)}
        onOk={() => void importAccounts()}
        okText="保存绑定"
        cancelText="取消"
        confirmLoading={importing}
        width={640}
      >
        <Flex vertical gap={12}>
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            河北移动 H5 使用独立的登录会话，无法直接复用账号池的移动 APP Cookie。请为账号池中的账号补绑一次河北 Cookie；
            只保存在本机加密数据库，不会上传。
          </Text>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>账号池账号</Text>
            <Select
              style={{ width: '100%' }}
              value={bindTarget || undefined}
              onChange={setBindTarget}
              options={(model?.accounts ?? []).map((account) => ({
                value: account.id,
                label: accountLabel(account),
              }))}
              placeholder="请选择共享账号"
            />
          </div>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>河北移动 Cookie</Text>
            <Input.TextArea
              rows={7}
              value={cookieText}
              onChange={(event) => setCookieText(event.target.value)}
              placeholder={'USERID=13800138000; SESSIONTKEN=...; SmsNoPwdLoginCookie=...'}
              spellCheck={false}
            />
            <Text type="secondary" style={{ fontSize: 12 }}>
              至少包含 USERID、SESSIONTKEN、SmsNoPwdLoginCookie 三个字段，其他字段自动忽略。
            </Text>
          </div>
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
                每场只试一次，失败会在 10 分钟内最多补试 3 次；成功后当天停止。按账号的开关在「账号管理」页。
              </Text>
            </Flex>
            <Switch checked={enabled} onChange={setEnabled} />
          </Flex>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>领取时间（北京时间）</Text>
            <Input
              value={timeText}
              onChange={(event) => setTimeText(event.target.value)}
              placeholder="00:00, 10:00, 15:00"
            />
            <Text type="secondary" style={{ fontSize: 11.5 }}>
              多个时间用逗号分隔；默认按官方场次 00:00 / 10:00 / 15:00。
            </Text>
          </div>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>提前准备（秒）</Text>
            <InputNumber min={5} max={120} value={lead} onChange={setLead} style={{ width: 140 }} />
            <Text type="secondary" style={{ display: 'block', fontSize: 11.5 }}>
              提前登录并读取奖品状态，到点立即提交；建议 30-60 秒。
            </Text>
          </div>
        </Flex>
      </Modal>
    </WorkspaceShell>
  );
}
