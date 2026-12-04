import {
  LinkOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SearchOutlined,
  SettingOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Empty,
  Flex,
  Input,
  InputNumber,
  Modal,
  Progress,
  Select,
  Space,
  Switch,
  Table,
  Tag,
  Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import {
  fetchMonthlyCouponStatus,
  runMonthlyCoupon,
  saveMonthlyCouponPage,
  saveMonthlyCouponSettings,
} from '../../api/monthlyCoupon';
import type {
  MonthlyCouponAccount,
  MonthlyCouponStatusResponse,
} from '../../api/monthlyCoupon';
import { WORKSPACE_EVENTS, openAccountManager, subscribeWindowEvents } from '../../core/events';
import { useRefreshQueue } from '../../shell/hooks/useRefreshQueue';
import { useVisibilityPoll } from '../../shell/hooks/useVisibilityPoll';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

const { Text, Title } = Typography;

const STATE_NAMES: Record<string, string> = {
  unknown: '未查询',
  available: '可领取',
  claimed: '本月已领取',
  completed: '已完成',
  used: '已使用',
  participated: '奖品待核实',
  not_eligible: '不符合条件',
  failed: '执行失败',
  login_required: '需要重新登录',
  running: '执行中',
  pending: '待完成任务',
};

function isClaimed(state?: string): boolean {
  return state === 'claimed' || state === 'completed';
}

function isAvailable(account: MonthlyCouponAccount): boolean {
  return account.status === 'active' && account.eligible !== false;
}

function prizeName(prize?: MonthlyCouponAccount['direct_prize']): string {
  if (!prize) return '';
  if (typeof prize === 'string') return prize;
  return prize.name || prize.prizeName || '';
}

function formatBeijingTime(value?: string | null): string {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

function renderStateTag(state?: string) {
  const key = state || 'unknown';
  const color = isClaimed(key) || key === 'used'
    ? 'success'
    : key === 'running'
      ? 'processing'
      : key === 'failed' || key === 'login_required'
        ? 'error'
        : key === 'available' || key === 'participated'
          ? 'warning'
          : 'default';
  return (
    <Tag color={color} variant="filled" style={{ marginInlineEnd: 0 }}>
      {STATE_NAMES[key] || key}
    </Tag>
  );
}

export function MonthlyCouponPage() {
  const [model, setModel] = useState<MonthlyCouponStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [query, setQuery] = useState('');
  const [filter, setFilter] = useState('all');
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [feedback, setFeedback] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  // Settings modal
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [autoEnabled, setAutoEnabled] = useState(true);
  const [autoTime, setAutoTime] = useState('08:05');
  const [retryInterval, setRetryInterval] = useState(5);
  const [maxRetries, setMaxRetries] = useState(5);
  const [settingsError, setSettingsError] = useState('');

  // Entry page modal
  const [pageOpen, setPageOpen] = useState(false);
  const [entryUrl, setEntryUrl] = useState('');
  const [pageError, setPageError] = useState('');

  const refresh = useRefreshQueue(async () => {
    try {
      const data = await fetchMonthlyCouponStatus();
      setModel(data);
    } catch (error) {
      setFeedback({
        type: 'error',
        text: `读取失败：${error instanceof Error ? error.message : '服务暂未连接'}`,
      });
    } finally {
      setLoading(false);
    }
  });

  useEffect(() => {
    void refresh();
    return subscribeWindowEvents([WORKSPACE_EVENTS.accountsChanged, 'focus'], () => {
      void refresh();
    });
  }, [refresh]);

  useVisibilityPoll(() => {
    if (!working) void refresh();
  }, 5000);

  const visibleAccounts = useMemo(() => {
    const accounts = model?.accounts ?? [];
    const needle = query.trim().toLocaleLowerCase();
    return accounts.filter((account) => {
      if (needle && !`${account.name} ${account.phone_masked}`.toLocaleLowerCase().includes(needle)) {
        return false;
      }
      if (filter === 'completed') {
        return isClaimed(account.direct_state) && isClaimed(account.bonus_state);
      }
      if (filter === 'automatic') return account.auto_enabled === true;
      if (filter === 'attention') {
        return (
          account.status === 'login_required'
          || [account.direct_state, account.bonus_state].some((s) =>
            ['failed', 'login_required', 'participated'].includes(s ?? ''),
          )
        );
      }
      if (filter === 'ineligible') {
        return account.eligible === false || account.direct_state === 'not_eligible';
      }
      if (filter === 'pending') {
        return (
          account.eligible !== false
          && !(isClaimed(account.direct_state) && isClaimed(account.bonus_state))
        );
      }
      return true;
    });
  }, [model, query, filter]);

  const validSelected = useMemo(() => {
    const allowed = new Set(visibleAccounts.filter(isAvailable).map((a) => a.id));
    return selectedIds.filter((id) => allowed.has(id));
  }, [visibleAccounts, selectedIds]);

  const handleRunAccounts = async (ids: string[]) => {
    if (working || ids.length === 0) return;
    setWorking(true);
    try {
      const res = await runMonthlyCoupon(ids);
      setFeedback({
        type: 'success',
        text: res.message || '已安排所选账号检查领取与任务状态，请查看表格中的官方结果。',
      });
      await refresh();
    } catch (error) {
      setFeedback({
        type: 'error',
        text: error instanceof Error ? error.message : '操作失败。',
      });
    } finally {
      setWorking(false);
    }
  };

  // F-06 fix: preserve model.automation.time and retry params when toggling a single account
  const handleToggleAccountAuto = async (account: MonthlyCouponAccount, enabled: boolean) => {
    if (working || !model) return;
    setWorking(true);
    try {
      const res = await saveMonthlyCouponSettings({
        login_ids: [account.id],
        enabled,
        time: model.automation.time,
        retry_interval_minutes: model.automation.retry_interval_minutes ?? 5,
        max_retries: model.automation.max_retries ?? 5,
      });
      setFeedback({
        type: 'success',
        text: res.message || (enabled ? '已恢复该账号的自动执行。' : '已停用该账号的自动执行。'),
      });
      await refresh();
    } catch (error) {
      setFeedback({
        type: 'error',
        text: error instanceof Error ? error.message : '设置保存失败。',
      });
    } finally {
      setWorking(false);
    }
  };

  const openSettingsModal = () => {
    if (!model) return;
    setAutoEnabled(model.automation.enabled);
    setAutoTime(model.automation.time || '08:05');
    setRetryInterval(model.automation.retry_interval_minutes ?? 5);
    setMaxRetries(model.automation.max_retries ?? 5);
    setSettingsError('');
    setSettingsOpen(true);
  };

  const handleSaveSettings = async () => {
    if (working) return;
    setWorking(true);
    setSettingsError('');
    try {
      const res = await saveMonthlyCouponSettings({
        enabled: autoEnabled,
        time: autoTime,
        retry_interval_minutes: retryInterval,
        max_retries: maxRetries,
      });
      setSettingsOpen(false);
      setFeedback({
        type: 'success',
        text: res.message || '自动执行设置已保存。',
      });
      await refresh();
    } catch (error) {
      setSettingsError(error instanceof Error ? error.message : '保存失败。');
    } finally {
      setWorking(false);
    }
  };

  const openPageModal = () => {
    if (!model?.page) return;
    setEntryUrl(model.page.entry_url);
    setPageError('');
    setPageOpen(true);
  };

  const handleSavePage = async () => {
    if (working) return;
    setWorking(true);
    setPageError('');
    try {
      const res = await saveMonthlyCouponPage(entryUrl.trim());
      setPageOpen(false);
      setFeedback({ type: 'success', text: res.message || '活动地址已保存。' });
      await refresh();
    } catch (error) {
      setPageError(error instanceof Error ? error.message : '活动地址保存失败。');
    } finally {
      setWorking(false);
    }
  };

  const columns: TableColumnsType<MonthlyCouponAccount> = [
    {
      title: '账号',
      key: 'account',
      width: 170,
      render: (_, account) => (
        <Flex vertical gap={2}>
          <Text strong>{account.name || account.phone_masked}</Text>
          <Text type="secondary" className="tabular-nums" style={{ fontSize: 12 }}>
            {account.phone_masked}
          </Text>
          {account.status !== 'active' && (
            <Text type="danger" style={{ fontSize: 11 }}>
              {account.status === 'login_required'
                ? '需要重新登录'
                : account.status === 'restoring'
                  ? '正在恢复登录'
                  : '等待重连'}
            </Text>
          )}
          {account.eligible === false && (
            <Text type="warning" style={{ fontSize: 11 }}>
              不符合本活动条件
            </Text>
          )}
        </Flex>
      ),
    },
    {
      title: '直接领取',
      key: 'direct',
      width: 145,
      render: (_, account) => {
        const used = account.direct_receipt?.status === 'used';
        const prize = prizeName(account.direct_prize);
        return (
          <Flex vertical gap={4}>
            <div>{renderStateTag(used ? 'used' : account.direct_state)}</div>
            {prize && <Text strong style={{ fontSize: 12 }}>{prize}</Text>}
          </Flex>
        );
      },
    },
    {
      title: '任务与打卡',
      key: 'progress',
      width: 175,
      render: (_, account) => (
        <Flex vertical gap={4}>
          {typeof account.task_progress === 'number' && Number.isFinite(account.task_progress) ? (
            <Progress percent={account.task_progress} size="small" />
          ) : (
            <Text type="secondary" style={{ fontSize: 12 }}>
              任务进度未查询
            </Text>
          )}
          <Space size={4} wrap>
            <Text type="secondary" style={{ fontSize: 11 }} className="tabular-nums">
              打卡 {account.punch_days ?? '—'} / 3 天
            </Text>
            {account.punched_today === true && (
              <Tag color="success" variant="filled">今日已打卡</Tag>
            )}
            {account.punched_today === false && (
              <Tag variant="filled">今日未打卡</Tag>
            )}
          </Space>
        </Flex>
      ),
    },
    {
      title: '额外领取',
      key: 'bonus',
      width: 145,
      render: (_, account) => {
        const used = account.bonus_receipt?.status === 'used';
        const prize = prizeName(account.bonus_prize);
        return (
          <Flex vertical gap={4}>
            <div>{renderStateTag(used ? 'used' : account.bonus_state)}</div>
            {prize && <Text strong style={{ fontSize: 12 }}>{prize}</Text>}
          </Flex>
        );
      },
    },
    {
      title: '自动安排',
      key: 'auto',
      width: 155,
      render: (_, account) => (
        <Flex vertical gap={2}>
          <div>
            <Tag color={account.auto_enabled ? 'success' : 'default'} variant="filled">
              {account.auto_enabled === true
                ? '已开启'
                : account.auto_enabled === false
                  ? '未开启'
                  : '未读取'}
            </Tag>
          </div>
          {account.next_run_at && (
            <Text type="secondary" style={{ fontSize: 11 }} className="tabular-nums">
              下次 {formatBeijingTime(account.next_run_at)}
            </Text>
          )}
          {account.daily_completed && (
            <Text type="success" style={{ fontSize: 11 }}>
              今日任务已完成
            </Text>
          )}
          {account.retry_exhausted && (
            <Text type="danger" style={{ fontSize: 11 }}>
              今日重试已用完
            </Text>
          )}
        </Flex>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 185,
      render: (_, account) => (
        <Space size={4} wrap>
          <Button
            size="small"
            icon={<PlayCircleOutlined />}
            disabled={
              working
              || !isAvailable(account)
              || account.direct_state === 'running'
              || account.bonus_state === 'running'
            }
            onClick={() => void handleRunAccounts([account.id])}
          >
            执行
          </Button>
          {account.auto_enabled === true ? (
            <Button
              size="small"
              disabled={working}
              onClick={() => void handleToggleAccountAuto(account, false)}
            >
              停用自动
            </Button>
          ) : account.auto_enabled === false ? (
            <Button
              size="small"
              disabled={working}
              onClick={() => void handleToggleAccountAuto(account, true)}
            >
              开启自动
            </Button>
          ) : null}
          {account.status === 'login_required' && (
            <Button
              size="small"
              type="primary"
              onClick={() => openAccountManager({ reloginId: account.id })}
            >
              重新登录
            </Button>
          )}
        </Space>
      ),
    },
  ];

  const allAccounts = model?.accounts ?? [];
  const directDone = allAccounts.filter((a) => isClaimed(a.direct_state)).length;
  const bonusDone = allAccounts.filter((a) => isClaimed(a.bonus_state)).length;
  const monthLabel = model?.server_time
    ? new Date(model.server_time).toLocaleDateString('zh-CN', {
        timeZone: 'Asia/Shanghai',
        year: 'numeric',
        month: 'long',
      })
    : '';

  return (
    <WorkspaceShell title="每月话费券">
      <Flex vertical gap={16}>
        <Flex align="center" justify="space-between" wrap gap={12}>
          <div>
            <Space size={8} align="center">
              <Title level={4} style={{ margin: 0 }}>
                每月话费券
              </Title>
              {monthLabel && <Tag color="blue" variant="filled">{monthLabel}</Tag>}
            </Space>
            <Text type="secondary" style={{ display: 'block', marginTop: 2 }}>
              显示 {visibleAccounts.length} / {allAccounts.length} 个 · 直接已领 {directDone} 个 · 额外已领 {bonusDone} 个
            </Text>
          </div>
          <Space wrap>
            <Button icon={<ReloadOutlined />} loading={loading} onClick={() => void refresh()}>
              刷新
            </Button>
            <Button
              icon={<LinkOutlined />}
              disabled={working || !model?.page}
              onClick={openPageModal}
            >
              活动地址
            </Button>
            <Button
              icon={<SettingOutlined />}
              disabled={working || !model}
              onClick={openSettingsModal}
            >
              自动设置
            </Button>
            <Button
              type="primary"
              icon={<PlayCircleOutlined />}
              disabled={working || validSelected.length === 0}
              onClick={() => void handleRunAccounts(validSelected)}
            >
              执行所选 ({validSelected.length})
            </Button>
          </Space>
        </Flex>

        {model?.warning && <Alert type="warning" showIcon title={model.warning} />}
        {feedback && <Alert type={feedback.type} showIcon title={feedback.text} />}

        <Card size="small">
          <Flex vertical gap={12}>
            <Flex align="center" justify="space-between" wrap gap={8}>
              <Space wrap>
                <Input
                  size="small"
                  allowClear
                  prefix={<SearchOutlined />}
                  placeholder="搜索备注或手机号"
                  style={{ width: 200 }}
                  value={query}
                  onChange={(event) => {
                    setQuery(event.target.value);
                    setSelectedIds([]);
                  }}
                />
                <Select
                  size="small"
                  style={{ width: 150 }}
                  value={filter}
                  onChange={(value) => {
                    setFilter(value);
                    setSelectedIds([]);
                  }}
                  options={[
                    { value: 'all', label: '全部账号' },
                    { value: 'pending', label: '待完成' },
                    { value: 'completed', label: '本月已完成' },
                    { value: 'automatic', label: '已开启自动' },
                    { value: 'attention', label: '需关注' },
                    { value: 'ineligible', label: '不符合条件' },
                  ]}
                />
                {validSelected.length > 0 && (
                  <Button size="small" type="link" onClick={() => setSelectedIds([])}>
                    清空选择
                  </Button>
                )}
              </Space>
              <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums">
                {model?.server_time
                  ? `北京时间 · 最近同步 ${formatBeijingTime(model.server_time)}`
                  : '等待同步…'}
              </Text>
            </Flex>

            <Table
              rowKey="id"
              size="small"
              tableLayout="fixed"
              loading={loading}
              columns={columns}
              dataSource={visibleAccounts}
              pagination={false}
              scroll={{ x: 960 }}
              rowSelection={{
                selectedRowKeys: validSelected,
                onChange: (keys) => setSelectedIds(keys.map(String)),
                getCheckboxProps: (account) => ({
                  disabled: working || !isAvailable(account),
                }),
              }}
              expandable={{
                expandedRowRender: (account) => (
                  <Flex vertical gap={6} style={{ fontSize: 12 }}>
                    <Text>
                      最近执行：{formatBeijingTime(account.last_run_at)} ·{' '}
                      {account.message || '暂无执行结果'}
                    </Text>
                    {account.direct_message && <Text type="secondary">直接领取：{account.direct_message}</Text>}
                    {account.bonus_message && <Text type="secondary">额外领取：{account.bonus_message}</Text>}
                    {account.direct_receipt?.used_at && (
                      <Text type="secondary">
                        直接券使用于：{formatBeijingTime(account.direct_receipt.used_at)}
                      </Text>
                    )}
                    {account.bonus_receipt?.used_at && (
                      <Text type="secondary">
                        额外券使用于：{formatBeijingTime(account.bonus_receipt.used_at)}
                      </Text>
                    )}
                    {(account.tasks ?? []).filter((t) => !t.name?.includes('打卡')).length > 0 && (
                      <Space wrap size={6}>
                        {(account.tasks ?? [])
                          .filter((t) => !t.name?.includes('打卡'))
                          .map((task, idx) => {
                            const done =
                              task.done === true
                              || (typeof task.done === 'number'
                                && typeof task.total === 'number'
                                && task.done >= task.total);
                            return (
                              <Tag key={idx} color={done ? 'success' : 'default'} variant="filled">
                                {done ? '✓ ' : '· '}
                                {task.name}
                              </Tag>
                            );
                          })}
                      </Space>
                    )}
                  </Flex>
                ),
              }}
              locale={{
                emptyText: (
                  <Empty
                    image={Empty.PRESENTED_IMAGE_SIMPLE}
                    description={
                      allAccounts.length > 0
                        ? '当前筛选下没有账号。'
                        : '账号池为空，请先通过账号管理登录账号。'
                    }
                  />
                ),
              }}
            />
          </Flex>
        </Card>
      </Flex>

      <Modal
        open={settingsOpen}
        title="配置自动执行"
        okText="保存设置"
        cancelText="取消"
        confirmLoading={working}
        onOk={() => void handleSaveSettings()}
        onCancel={() => {
          if (!working) setSettingsOpen(false);
        }}
      >
        <Flex vertical gap={12}>
          <Text type="secondary">
            应用于所有有效账号，新增或恢复登录后自动纳入，无需选择账号。
          </Text>
          <Flex align="center" justify="space-between">
            <Text strong>开启每日自动检查</Text>
            <Switch checked={autoEnabled} onChange={setAutoEnabled} />
          </Flex>
          {autoEnabled && (
            <div>
              <Text style={{ display: 'block', marginBottom: 4 }}>每日开始时间（北京时间 HH:mm）</Text>
              <Input
                type="time"
                value={autoTime}
                onChange={(event) => setAutoTime(event.target.value)}
              />
            </div>
          )}
          <Flex gap={12} wrap>
            <div>
              <Text style={{ display: 'block', marginBottom: 4 }}>重试间隔（分钟）</Text>
              <InputNumber
                min={1}
                max={120}
                precision={0}
                value={retryInterval}
                onChange={(v) => typeof v === 'number' && setRetryInterval(v)}
              />
            </div>
            <div>
              <Text style={{ display: 'block', marginBottom: 4 }}>最大重试次数</Text>
              <InputNumber
                min={0}
                max={20}
                precision={0}
                value={maxRetries}
                onChange={(v) => typeof v === 'number' && setMaxRetries(v)}
              />
            </div>
          </Flex>
          <Text type="secondary" style={{ fontSize: 12 }}>
            首次失败后最多再重试 {maxRetries} 次，间隔 {retryInterval} 分钟；不符合活动资格的账号仍每天检查一次。
          </Text>
          {settingsError && <Alert type="error" showIcon title={settingsError} />}
        </Flex>
      </Modal>

      <Modal
        open={pageOpen}
        title="每月话费券活动地址"
        okText="保存地址"
        cancelText="取消"
        confirmLoading={working}
        onOk={() => void handleSavePage()}
        onCancel={() => {
          if (!working) setPageOpen(false);
        }}
      >
        <Flex vertical gap={12}>
          <Input
            value={entryUrl}
            disabled={working}
            placeholder="输入官方活动入口 URL"
            onChange={(event) => setEntryUrl(event.target.value)}
          />
          {model?.page?.default_entry_url && (
            <div>
              <Button
                size="small"
                disabled={working}
                onClick={() => {
                  setEntryUrl(model.page!.default_entry_url);
                  setPageError('');
                }}
              >
                恢复默认地址
              </Button>
            </div>
          )}
          {pageError && <Alert type="error" showIcon title={pageError} />}
        </Flex>
      </Modal>
    </WorkspaceShell>
  );
}
