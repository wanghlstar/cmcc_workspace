import {
  HistoryOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SearchOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Flex,
  Input,
  InputNumber,
  List,
  Modal,
  Popover,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchDailyGoldStatus,
  refreshDailyGold,
  runDailyGold,
  saveDailyGoldSettings,
} from '../../api/dailyGold';
import type {
  DailyGoldAccount,
  DailyGoldPrize,
  DailyGoldRunKind,
  DailyGoldSettings,
  DailyGoldStatus,
} from '../../api/dailyGold';
import { openAccountManager, subscribeWindowEvents, WORKSPACE_EVENTS } from '../../core/events';
import { useVisibilityPoll } from '../../shell/hooks/useVisibilityPoll';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

const { Text } = Typography;

const DEFAULT_SETTINGS: DailyGoldSettings = {
  enabled: true,
  start_time: '00:00:01',
  repeat_count: 5,
  interval_seconds: 1,
};

const DATE_TIME = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
});

const DAY_KEY = new Intl.DateTimeFormat('en-CA', {
  timeZone: 'Asia/Shanghai',
  year: 'numeric',
  month: '2-digit',
  day: '2-digit',
});

function formatDate(value?: string | null): string {
  if (!value) return '—';
  const stamp = Date.parse(value);
  return Number.isFinite(stamp) ? DATE_TIME.format(stamp) : '—';
}

function parsePrizeStamp(value?: string): number {
  if (!value) return Number.NaN;
  const normalized = value.replace(
    /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2}(?:\.\d+)?)$/,
    '$1T$2+08:00',
  );
  return Date.parse(normalized);
}

function normalizeTime(value: string): string {
  const text = value.trim();
  return /^\d{2}:\d{2}$/.test(text) ? `${text}:00` : text;
}

function signedToday(account: DailyGoldAccount, serverTime?: string): boolean | undefined {
  const stamp = Date.parse(serverTime ?? '');
  if (!Number.isFinite(stamp)) return undefined;
  if (account.observation?.date !== DAY_KEY.format(stamp)) return undefined;
  return account.observation.signed;
}

function PrizeLine({ prize }: { prize: DailyGoldPrize }) {
  return (
    <Flex vertical gap={0} style={{ paddingBlock: 2 }}>
      <Text style={{ fontSize: 12.5 }}>{prize.name || '奖品名称待核对'}</Text>
      <Text type="secondary" style={{ fontSize: 11 }} className="tabular-nums">
        {[prize.status, prize.received_at ? formatDate(prize.received_at) : '']
          .filter(Boolean)
          .join(' · ') || '—'}
      </Text>
    </Flex>
  );
}

function PrizeCell({ prizes, today }: { prizes?: DailyGoldPrize[]; today: string }) {
  if (!prizes) return <Text type="secondary" style={{ fontSize: 12 }}>奖品待查询</Text>;
  if (!prizes.length) return <Text type="secondary" style={{ fontSize: 12 }}>暂无已领奖品</Text>;
  const current: DailyGoldPrize[] = [];
  const previous: DailyGoldPrize[] = [];
  for (const prize of prizes) {
    const stamp = parsePrizeStamp(prize.received_at);
    (Number.isFinite(stamp) && DAY_KEY.format(stamp) === today ? current : previous).push(prize);
  }
  return (
    <Flex vertical gap={4}>
      {current.map((prize, index) => (
        <PrizeLine key={`current-${prize.name ?? 'prize'}-${index}`} prize={prize} />
      ))}
      {previous.length > 0 && (
        <Popover
          placement="right"
          title="历史奖励"
          content={
            <Flex vertical gap={2} style={{ maxWidth: 260, maxHeight: 300, overflowY: 'auto' }}>
              {previous.map((prize, index) => (
                <PrizeLine key={`history-${prize.name ?? 'prize'}-${index}`} prize={prize} />
              ))}
            </Flex>
          }
        >
          <Tag style={{ width: 'fit-content', cursor: 'pointer' }}>
            <HistoryOutlined /> 历史奖励（{previous.length}）
          </Tag>
        </Popover>
      )}
    </Flex>
  );
}

export function DailyGoldPage() {
  const [model, setModel] = useState<DailyGoldStatus | null>(null);
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [querying, setQuerying] = useState(false);
  const [busy, setBusy] = useState<string[]>([]);
  const [filter, setFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [enabled, setEnabled] = useState(DEFAULT_SETTINGS.enabled);
  const [startTime, setStartTime] = useState(DEFAULT_SETTINGS.start_time);
  const [repeatCount, setRepeatCount] = useState<number | null>(DEFAULT_SETTINGS.repeat_count);
  const [interval, setIntervalValue] = useState<number | null>(DEFAULT_SETTINGS.interval_seconds);
  const [recordsAccount, setRecordsAccount] = useState<DailyGoldAccount | null>(null);
  const busyRef = useRef(new Set<string>());

  const markBusy = (id: string, on: boolean) => {
    if (on) busyRef.current.add(id);
    else busyRef.current.delete(id);
    setBusy([...busyRef.current]);
  };

  const load = useCallback(async () => {
    try {
      setModel(await fetchDailyGoldStatus());
      setError('');
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取状态失败。');
    }
  }, []);

  const queryAll = useCallback(async () => {
    setQuerying(true);
    setError('');
    try {
      const result = await refreshDailyGold();
      setFeedback(result.message || '已安排查询。');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '查询失败。');
    } finally {
      setQuerying(false);
    }
  }, [load]);

  useEffect(() => {
    void load();
    return subscribeWindowEvents([WORKSPACE_EVENTS.accountsChanged], () => void load());
  }, [load]);

  useVisibilityPoll(() => void load(), 15000);

  const run = async (account: DailyGoldAccount, kind: DailyGoldRunKind) => {
    if (busyRef.current.has(account.id)) return;
    markBusy(account.id, true);
    setFeedback('');
    try {
      const result = await runDailyGold(account.id, kind);
      setFeedback(result.message || '已加入执行队列。');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '操作未完成。');
    } finally {
      markBusy(account.id, false);
    }
  };

  const openSettings = () => {
    if (!model) return;
    const cfg = { ...DEFAULT_SETTINGS, ...model.settings };
    setEnabled(Boolean(cfg.enabled));
    setStartTime(normalizeTime(cfg.start_time));
    setRepeatCount(cfg.repeat_count);
    setIntervalValue(cfg.interval_seconds);
    setSettingsOpen(true);
  };

  const saveSettings = async () => {
    if (!startTime || repeatCount === null || interval === null) {
      setError('请填写完整的自动打卡设置。');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const result = await saveDailyGoldSettings({
        enabled,
        start_time: normalizeTime(startTime),
        repeat_count: Number(repeatCount),
        interval_seconds: Number(interval),
      });
      setSettingsOpen(false);
      setFeedback(result.message || '设置已保存。');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存失败。');
    } finally {
      setSaving(false);
    }
  };

  const settings = { ...DEFAULT_SETTINGS, ...(model?.settings ?? {}) };
  const campaign = model?.campaign ?? {};
  const ended = Boolean(campaign.ended);
  const serverStamp = Date.parse(model?.server_time ?? '');
  const today = DAY_KEY.format(Number.isFinite(serverStamp) ? serverStamp : Date.now());
  const accounts = model?.accounts ?? [];
  const needle = search.trim().toLocaleLowerCase();
  const shown = accounts.filter((account) => {
    if (needle && !`${account.name ?? ''} ${account.phone_masked ?? ''}`.toLocaleLowerCase().includes(needle)) {
      return false;
    }
    const signed = signedToday(account, model?.server_time);
    if (filter === 'pending') return account.status === 'active' && signed !== true;
    if (filter === 'signed') return signed === true;
    if (filter === 'prizes') return (account.observation?.prizes ?? []).length > 0;
    if (filter === 'attention') {
      return (
        account.status !== 'active' ||
        [
          'failed',
          'login_required',
          'ineligible',
          'rate_limited',
          'verification_required',
          'uncertain',
          'unknown_result',
        ].includes(account.last_result?.state ?? '')
      );
    }
    return true;
  });
  const signedCount = accounts.filter(
    (account) => signedToday(account, model?.server_time) === true,
  ).length;

  const columns: ColumnsType<DailyGoldAccount> = [
    {
      title: '共享账号',
      key: 'account',
      width: 190,
      render: (_, account) => (
        <Flex vertical gap={0}>
          <Text strong>{account.name || account.phone_masked}</Text>
          <Text type="secondary" className="tabular-nums" style={{ fontSize: 11.5 }}>
            {account.phone_masked}
          </Text>
          {account.status !== 'active' && (
            <Text type="danger" style={{ fontSize: 11.5 }}>
              需要重新登录
            </Text>
          )}
        </Flex>
      ),
    },
    {
      title: '今日打卡',
      key: 'signed',
      width: 110,
      render: (_, account) => {
        const signed = signedToday(account, model?.server_time);
        if (signed === true) return <Tag color="success">今日已打卡</Tag>;
        if (signed === false) return <Tag color="warning">今日待打卡</Tag>;
        return <Tag>待查询</Tag>;
      },
    },
    {
      title: '已领奖品',
      key: 'prizes',
      render: (_, account) => (
        <PrizeCell prizes={account.observation?.prizes} today={today} />
      ),
    },
    {
      title: '下次自动打卡 · 北京时间',
      key: 'next',
      width: 170,
      render: (_, account) => (
        <Text type="secondary" className="tabular-nums" style={{ fontSize: 12 }}>
          {ended
            ? '已停止'
            : settings.enabled
              ? formatDate(account.next_run)
              : '未开启'}
        </Text>
      ),
    },
    {
      title: '最近结果',
      key: 'recent',
      render: (_, account) => (
        <Flex vertical gap={0}>
          <Text type="secondary" style={{ fontSize: 12 }}>
            {account.running || busy.includes(account.id)
              ? '正在核对并执行…'
              : account.last_result?.message || '尚未查询'}
          </Text>
          <Text type="secondary" className="tabular-nums" style={{ fontSize: 11 }}>
            {formatDate(account.last_result?.at)}
          </Text>
        </Flex>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 250,
      render: (_, account) => {
        const signed = signedToday(account, model?.server_time);
        const disabled =
          !campaign.active || account.status !== 'active' || Boolean(account.running) || busy.includes(account.id);
        return (
          <Space size={4} wrap>
            <Button
              size="small"
              icon={<ReloadOutlined />}
              disabled={disabled}
              onClick={() => void run(account, 'refresh')}
            >
              查询
            </Button>
            <Button
              size="small"
              icon={<PlayCircleOutlined />}
              disabled={disabled || signed === true || account.observation?.eligible === false}
              onClick={() => void run(account, 'signin')}
            >
              立即打卡
            </Button>
            <Button size="small" onClick={() => setRecordsAccount(account)}>
              记录
            </Button>
            {(account.status !== 'active' || account.activity_login_required) && (
              <Button
                size="small"
                type="link"
                onClick={() => openAccountManager({ reloginId: account.id })}
                style={{ paddingInline: 4 }}
              >
                重新登录
              </Button>
            )}
          </Space>
        );
      },
    },
  ];

  return (
    <WorkspaceShell title="天天转金喜">
      <Flex vertical gap={16}>
        <Card size="small">
          <Flex align="center" justify="space-between" gap={12} wrap>
            <Flex vertical gap={4}>
              <Flex align="center" gap={8} wrap>
                <Text strong style={{ fontSize: 18 }}>
                  天天转金喜
                </Text>
                <Tag color="volcano">短期活动</Tag>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {campaign.end_at ? `至 ${formatDate(campaign.end_at as string)}` : '活动期限待官方确认'}
                </Text>
              </Flex>
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                每日自动打卡，集中查看各账号已领取的奖品。
              </Text>
            </Flex>
            <Space wrap>
              <Button
                icon={<ReloadOutlined />}
                loading={querying}
                onClick={() => void queryAll()}
              >
                刷新
              </Button>
              <Button
                type="primary"
                icon={<SettingOutlined />}
                disabled={!model || ended}
                onClick={openSettings}
              >
                自动设置
              </Button>
            </Space>
          </Flex>
        </Card>

        {error && <Alert type="error" showIcon closable title={error} onClose={() => setError('')} />}
        {feedback && (
          <Alert type="success" showIcon closable title={feedback} onClose={() => setFeedback('')} />
        )}
        {model?.warning && <Alert type="warning" showIcon title={model.warning} />}
        {ended && (
          <Alert
            type="info"
            showIcon
            title="活动已结束"
            description="自动任务已停止，已领奖品仍可在下方查看。可前往平台管理永久移除此活动。"
          />
        )}

        <Card
          size="small"
          title={`共享账号（${accounts.length}）`}
          extra={
            <Space wrap>
              <Select
                size="small"
                value={filter}
                onChange={setFilter}
                style={{ width: 130 }}
                options={[
                  { value: 'all', label: '全部账号' },
                  { value: 'pending', label: '今日待打卡' },
                  { value: 'signed', label: '今日已打卡' },
                  { value: 'prizes', label: '有已领奖品' },
                  { value: 'attention', label: '需要处理' },
                ]}
              />
              <Input
                size="small"
                allowClear
                prefix={<SearchOutlined />}
                placeholder="搜索备注或尾号"
                style={{ width: 170 }}
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
            </Space>
          }
        >
          <Flex vertical gap={10}>
            <Flex justify="space-between" gap={12} wrap>
              <Text type="secondary" style={{ fontSize: 12 }}>
                显示 {shown.length} / {accounts.length} 个 · 今日已打卡 {signedCount} 个
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {settings.enabled
                  ? `每天 ${settings.start_time} 起 · 最多 ${settings.repeat_count} 次 · 间隔 ${settings.interval_seconds} 秒 · 全部有效账号`
                  : '每日自动打卡已关闭'}
              </Text>
            </Flex>
            <Table<DailyGoldAccount>
              size="middle"
              rowKey="id"
              columns={columns}
              dataSource={shown}
              pagination={false}
              scroll={{ x: 980 }}
              locale={{
                emptyText: accounts.length
                  ? '当前筛选下没有账号。'
                  : '共享账号池为空，请先通过账号管理登录。',
              }}
            />
          </Flex>
        </Card>

        {Boolean(campaign.rules_text) && (
          <Card size="small" title="活动规则">
            <Text type="secondary" style={{ fontSize: 12.5, whiteSpace: 'pre-wrap' }}>
              {campaign.rules_text as string}
            </Text>
          </Card>
        )}
      </Flex>

      <Modal
        title="自动打卡设置"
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
              <Text strong>每日自动打卡</Text>
              <Text type="secondary" style={{ fontSize: 11.5 }}>
                晚启动或账号恢复后，补做当天尚未完成的打卡。
              </Text>
            </Flex>
            <Switch checked={enabled} onChange={setEnabled} />
          </Flex>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>
              每日开始时间（北京时间）
            </Text>
            <Input
              type="time"
              step="1"
              value={startTime}
              onChange={(event) => setStartTime(event.target.value)}
            />
          </div>
          <Flex gap={12} wrap>
            <div style={{ flex: '1 1 180px' }}>
              <Text strong style={{ display: 'block', marginBottom: 6 }}>
                最多尝试次数
              </Text>
              <InputNumber
                min={1}
                max={100}
                step={1}
                style={{ width: '100%' }}
                value={repeatCount}
                onChange={setRepeatCount}
              />
            </div>
            <div style={{ flex: '1 1 180px' }}>
              <Text strong style={{ display: 'block', marginBottom: 6 }}>
                尝试间隔（秒）
              </Text>
              <InputNumber
                min={0.1}
                step={0.1}
                style={{ width: '100%' }}
                value={interval}
                onChange={setIntervalValue}
              />
            </div>
          </Flex>
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            官方确认打卡成功后即停止本轮；结果不确定时先核对进度，不重复提交。
          </Text>
        </Flex>
      </Modal>

      <Modal
        title="执行记录"
        open={recordsAccount !== null}
        onCancel={() => setRecordsAccount(null)}
        footer={null}
        width={560}
      >
        <Text type="secondary" style={{ fontSize: 12 }}>
          {recordsAccount?.name || recordsAccount?.phone_masked} · {recordsAccount?.phone_masked}
        </Text>
        <List
          size="small"
          style={{ marginTop: 8 }}
          dataSource={recordsAccount?.records ?? []}
          locale={{ emptyText: '暂无执行记录。' }}
          renderItem={(record) => (
            <List.Item>
              <Flex vertical gap={4} style={{ width: '100%' }}>
                <Flex gap={10} align="baseline" wrap>
                  <Text type="secondary" className="tabular-nums" style={{ fontSize: 12 }}>
                    {formatDate(record.at)}
                  </Text>
                  <Text
                    type={
                      record.state === 'failed' || record.state === 'uncertain'
                        ? 'danger'
                        : undefined
                    }
                    style={{ fontSize: 12.5 }}
                  >
                    {record.message || '官方未提供说明'}
                  </Text>
                </Flex>
                {(record.prizes ?? []).map((prize, index) => (
                  <PrizeLine key={`${record.at ?? ''}-${index}`} prize={prize} />
                ))}
              </Flex>
            </List.Item>
          )}
        />
      </Modal>
    </WorkspaceShell>
  );
}
