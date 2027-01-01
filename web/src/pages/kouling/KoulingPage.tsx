import {
  CopyOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SearchOutlined,
  SettingOutlined,
  ThunderboltOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Collapse,
  Flex,
  Input,
  InputNumber,
  List,
  Modal,
  Space,
  Switch,
  Tag,
  Typography,
} from 'antd';
import type { TagProps } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchKoulingStatus,
  runKouling,
  saveKoulingGuessWord,
  saveKoulingSettings,
  selectKoulingGuess,
} from '../../api/kouling';
import type {
  KoulingAccount,
  KoulingRunKind,
  KoulingSettings,
  KoulingStatus,
} from '../../api/kouling';
import { AccountRail } from '../../components/AccountRail';
import { subscribeWindowEvents, WORKSPACE_EVENTS } from '../../core/events';
import { copyToClipboard } from '../../core/http';
import { useVisibilityPoll } from '../../shell/hooks/useVisibilityPoll';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

const { Text } = Typography;

const DEFAULT_SETTINGS: KoulingSettings = {
  enabled: true,
  fetch_time: '09:00:00',
  submit_time: '09:59:50',
  repeat_count: 8,
  interval: 2,
};

const CLOCK = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai',
  month: '2-digit',
  day: '2-digit',
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
  hour12: false,
});

function formatDate(value?: string): string {
  if (!value) return '—';
  const stamp = new Date(value).getTime();
  return Number.isFinite(stamp) ? CLOCK.format(stamp) : value;
}

function normalizeTime(value: string): string {
  const text = value.trim();
  return /^\d{2}:\d{2}$/.test(text) ? `${text}:00` : text;
}

function badgeMeta(account?: KoulingAccount): { text: string; color: TagProps['color'] } {
  if (!account) return { text: '未选择', color: 'default' };
  if (account.status !== 'active') return { text: '需登录', color: 'error' };
  if (account.pending) return { text: '结果待核实', color: 'warning' };
  const code = account.observation?.code;
  if (!code) return { text: '未查询', color: 'default' };
  if (code === 'WON') return { text: '本期已中奖', color: 'success' };
  if (code === 'SUCCESS') return { text: '可参与', color: 'blue' };
  if (account.saved_word?.word) return { text: '已保存待抢', color: 'cyan' };
  if (code === 'HAVE_NEW' || code === 'NOT_HAVE_NEW') return { text: '暂未发布', color: 'default' };
  return { text: account.observation?.state_label || code, color: 'default' };
}

function accountLabel(account?: KoulingAccount): string {
  if (!account) return '请选择账号';
  if (account.name && !account.phone_masked?.endsWith(account.name)) {
    return `${account.name} · ${account.phone_masked ?? ''}`;
  }
  return account.phone_masked || account.name || account.id;
}

export function KoulingPage() {
  const [model, setModel] = useState<KoulingStatus | null>(null);
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [posting, setPosting] = useState<string[]>([]);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [enabled, setEnabled] = useState(DEFAULT_SETTINGS.enabled);
  const [fetchTime, setFetchTime] = useState(DEFAULT_SETTINGS.fetch_time);
  const [submitTime, setSubmitTime] = useState(DEFAULT_SETTINGS.submit_time);
  const [repeatCount, setRepeatCount] = useState<number | null>(DEFAULT_SETTINGS.repeat_count);
  const [interval, setIntervalValue] = useState<number | null>(DEFAULT_SETTINGS.interval);
  const [guessInput, setGuessInput] = useState('');
  const selectedRef = useRef('');
  const postingRef = useRef(new Set<string>());
  const refreshRef = useRef<(id: string) => void>(() => undefined);

  const markPosting = (key: string, on: boolean) => {
    if (on) postingRef.current.add(key);
    else postingRef.current.delete(key);
    setPosting([...postingRef.current]);
  };

  const load = useCallback(async () => {
    try {
      const data = await fetchKoulingStatus();
      setModel(data);
      setError('');
      if (!data.accounts.some((item) => item.id === selectedRef.current)) {
        const next = data.accounts.find((item) => item.status === 'active') ?? data.accounts[0];
        selectedRef.current = next?.id ?? '';
        setSelected(selectedRef.current);
        if (next?.status === 'active') refreshRef.current(next.id);
      }
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '读取状态失败。');
    }
  }, []);

  const refresh = useCallback(
    async (id: string) => {
      if (!id) return;
      markPosting(id, true);
      try {
        await runKouling('refresh', id);
        await load();
      } catch (cause) {
        if (id === selectedRef.current) {
          setError(cause instanceof Error ? cause.message : '查询失败。');
        }
      } finally {
        markPosting(id, false);
      }
    },
    [load],
  );
  refreshRef.current = (id) => void refresh(id);

  useEffect(() => {
    void load();
    return subscribeWindowEvents([WORKSPACE_EVENTS.accountsChanged], () => void load());
  }, [load]);

  useVisibilityPoll(() => void load(), 2500);

  const run = async (kind: KoulingRunKind, all = false) => {
    const id = all ? null : selectedRef.current;
    const key = id ?? 'all';
    if (postingRef.current.has(key)) return;
    markPosting(key, true);
    setFeedback('');
    try {
      const result = await runKouling(kind, id);
      setFeedback(result.message || '已安排执行。');
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '操作未完成。');
    } finally {
      markPosting(key, false);
    }
  };

  const select = (id: string) => {
    if (id === selectedRef.current) return;
    selectedRef.current = id;
    setSelected(id);
    setFeedback('');
    setError('');
    void refresh(id);
  };

  const openSettings = () => {
    const cfg = { ...DEFAULT_SETTINGS, ...(model?.settings ?? {}) };
    setEnabled(Boolean(cfg.enabled));
    setFetchTime(normalizeTime(cfg.fetch_time));
    setSubmitTime(normalizeTime(cfg.submit_time));
    setRepeatCount(cfg.repeat_count);
    setIntervalValue(cfg.interval);
    setSettingsOpen(true);
  };

  const saveSettings = async () => {
    if (!fetchTime || !submitTime || repeatCount === null || interval === null) {
      setError('请填写完整的自动参与设置。');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const result = await saveKoulingSettings({
        enabled,
        fetch_time: normalizeTime(fetchTime),
        submit_time: normalizeTime(submitTime),
        repeat_count: Number(repeatCount),
        interval: Number(interval),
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

  const account = model?.accounts.find((item) => item.id === selected);
  const cfg = { ...DEFAULT_SETTINGS, ...(model?.settings ?? {}) };
  const observation = account?.observation;
  const savedWord = account?.saved_word;
  const guess = account?.guess;
  const guessWord = guess?.word || '';
  const earlyStamp = account?.early_target || observation?.early_at || '';

  useEffect(() => {
    setGuessInput(guessWord);
  }, [selected, guessWord]);

  const saveGuessWord = async () => {
    const word = guessInput.trim();
    if (!word || !selected) return;
    setError('');
    try {
      const result = await saveKoulingGuessWord(selected, word);
      setFeedback(result.message || `已保存口令「${word}」。`);
      await load();
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '保存口令失败。');
    }
  };
  const badge = badgeMeta(account);
  const displayWord =
    observation?.word || savedWord?.word || observation?.preview_word || '';

  const active = account?.status === 'active';
  const busySelected = Boolean(!active || account?.running || posting.includes(selected));
  const canClaim =
    !busySelected && !account?.pending && (!observation || observation.code === 'SUCCESS');
  const canBurst =
    !busySelected &&
    !account?.pending &&
    (Boolean(savedWord?.word) ||
      !observation ||
      observation.code === 'SUCCESS' ||
      (observation.code === 'HAVE_NEW' && Boolean(observation.preview_word)));

  const subtitle = cfg.enabled
    ? `自动计划：${cfg.fetch_time} 提前取词保存 → ${cfg.submit_time} 自动发送 ${cfg.repeat_count} 次（间隔 ${cfg.interval} 秒），活动时段 10:00—23:00。`
    : '已暂停自动参与；可随时手动刷新取词、单次发送或按配置多次参与。';

  const hint = account?.pending
    ? account.pending_detail?.word
      ? `上次已提交口令「${account.pending_detail.word}」，正在等待官方获奖记录确认；请点“仅复查状态”或在 APP 核对，不会自动重发。`
      : '上次提交结果待核实，请点“仅复查状态”核对官方记录。'
    : savedWord?.word && observation?.code !== 'WON'
      ? cfg.enabled
        ? `已保存今日口令「${savedWord.word}」（${savedWord.token_ready ? '灵犀凭据已就绪' : '到达发送时间自动校验凭据'}），将于 ${cfg.submit_time} 自动发送 ${cfg.repeat_count} 次（间隔 ${cfg.interval} 秒）。`
        : `已保存今日口令「${savedWord.word}」（${savedWord.token_ready ? '灵犀凭据已就绪' : '到达发送时间自动校验凭据'}）。`
      : observation?.next_hint
        ? `${observation.state_label ?? ''} · ${observation.next_hint}`
        : observation
          ? `当前官方状态：${observation.state_label ?? '—'}（仅以独立活动记录确认奖品）。`
          : '先查询官方当期口令状态，提前保存口令供定时或手动参与。';

  const railItems = (model?.accounts ?? []).map((item) => ({
    id: item.id,
    name: item.name || item.phone_masked?.slice(-4) || '账号',
    phoneMasked: item.phone_masked,
    status: item.status === 'active' ? 'active' : 'login_required',
  }));

  const prizes = observation?.win_records ?? [];
  const historyPrizes = observation?.history_records ?? [];
  const records = account?.records ?? [];
  const rules = model?.campaign?.rules || '';

  const renderPrize = (item: (typeof prizes)[number]) => {
    const parts = [item.winTime ? formatDate(item.winTime) : '', item.lxWord ? `口令：${item.lxWord}` : '', item.useStatus ?? ''];
    return (
      <List.Item>
        <List.Item.Meta
          title={item.prizeName || '官方未提供奖品名称'}
          description={
            <Text type="secondary" style={{ fontSize: 12 }}>
              {parts.filter(Boolean).join(' · ') || '—'}
            </Text>
          }
        />
      </List.Item>
    );
  };

  return (
    <WorkspaceShell title="灵犀口令红包">
      <Flex vertical gap={16}>
        <Card size="small">
          <Flex align="center" justify="space-between" gap={12} wrap>
            <Flex vertical gap={4}>
              <Text strong style={{ fontSize: 18 }}>
                灵犀口令红包
              </Text>
              <Text type="secondary" style={{ fontSize: 12.5 }}>
                {subtitle}
              </Text>
            </Flex>
            <Space wrap>
              <Button
                icon={<ReloadOutlined />}
                disabled={!active || posting.includes(selected)}
                loading={posting.includes(selected)}
                onClick={() => void refresh(selected)}
              >
                刷新取词
              </Button>
              <Button
                icon={<SearchOutlined />}
                disabled={!active || posting.includes(selected)}
                loading={posting.includes(selected)}
                onClick={() => void run('guess')}
              >
                猜口令
              </Button>
              <Button icon={<SettingOutlined />} onClick={openSettings}>
                自动设置
              </Button>
              <Button
                type="primary"
                icon={<ThunderboltOutlined />}
                disabled={posting.includes('all') || !(model?.accounts ?? []).some((item) => item.status === 'active')}
                loading={posting.includes('all')}
                onClick={() => void run('burst', true)}
              >
                全部账号参与
              </Button>
            </Space>
          </Flex>
        </Card>

        {error && <Alert type="error" showIcon closable title={error} onClose={() => setError('')} />}
        {feedback && (
          <Alert type="success" showIcon closable title={feedback} onClose={() => setFeedback('')} />
        )}
        {model?.warning && <Alert type="warning" showIcon title={model.warning} />}

        <div className="ws-account-layout">
          <AccountRail
            items={railItems}
            selectedId={selected}
            onSelect={select}
            emptyText="请先通过账号管理登录"
          />

          <Flex vertical gap={16} style={{ minWidth: 0 }}>
            <Card size="small">
              <Flex vertical gap={12}>
                <Flex align="center" justify="space-between" gap={12} wrap>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      {accountLabel(account)}
                    </Text>
                    <Flex align="center" gap={8} wrap>
                      <Text strong style={{ fontSize: 22 }}>
                        {displayWord || observation?.state_label || '等待查询当期口令'}
                      </Text>
                      {displayWord && (
                        <Button
                          size="small"
                          icon={<CopyOutlined />}
                          onClick={() => {
                            void copyToClipboard(displayWord).then((ok) => {
                              if (ok) setFeedback(`已复制口令「${displayWord}」。`);
                              else setError('复制失败，请手动复制。');
                            });
                          }}
                        >
                          复制
                        </Button>
                      )}
                    </Flex>
                  </Flex>
                  <Tag color={badge.color}>{badge.text}</Tag>
                </Flex>

                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  {hint}
                </Text>

                <Flex gap={24} wrap>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      当期状态
                    </Text>
                    <Text strong>{observation?.state_label || '—'}</Text>
                  </Flex>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      本期获奖
                    </Text>
                    <Text strong className="tabular-nums">
                      {prizes.length} 项
                    </Text>
                  </Flex>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      历史累计
                    </Text>
                    <Text strong className="tabular-nums">
                      {historyPrizes.length} 条
                    </Text>
                  </Flex>
                </Flex>

                <Flex align="center" justify="space-between" gap={12} wrap>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {account?.running
                      ? account.records?.[0]?.message || '任务已排队或正在执行，结果将自动两次复查。'
                      : account?.pending
                        ? '上次提交结果待核实，请点击“仅复查状态”核对官方记录。'
                        : account?.records?.[0]?.message ||
                          '仅按官方独立活动记录确认奖品，结果不确定时只做只读复查，绝不重发。'}
                  </Text>
                  <Space wrap>
                    <Button
                      size="small"
                      icon={<SearchOutlined />}
                      disabled={!active || posting.includes(selected)}
                      onClick={() => void refresh(selected)}
                    >
                      仅复查状态
                    </Button>
                    <Button size="small" disabled={!canClaim} onClick={() => void run('claim')}>
                      单次发送并复查
                    </Button>
                    <Button
                      size="small"
                      type="primary"
                      icon={<PlayCircleOutlined />}
                      disabled={!canBurst}
                      onClick={() => void run('burst')}
                    >
                      多次参与（{cfg.repeat_count} 次）
                    </Button>
                  </Space>
                </Flex>
              </Flex>
            </Card>

            <Card
              size="small"
              title={
                <Space size={8} wrap>
                  <span>猜口令（识别口令）</span>
                  <Tag color={guessWord || guess?.status === 'confirmed' ? 'success' : 'default'}>
                    {guess?.status === 'confirmed' || guess?.early_sent_date
                      ? '已猜口令 · 已锁定提前资格'
                      : guessWord
                        ? '已猜口令'
                        : '未猜口令'}
                  </Tag>
                </Space>
              }
              extra={
                earlyStamp ? (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    提前发送：{formatDate(earlyStamp)}
                  </Text>
                ) : null
              }
            >
              <Flex vertical gap={8}>
                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  猜口令日自动向灵犀发送“猜口令”，识别回复中的口令并发送“口令是…”确认；口令日到点自动提前发送。
                </Text>
                <Flex align="center" gap={8} wrap>
                  <Text>识别到的口令：</Text>
                  <Text strong>{guessWord || '—'}</Text>
                  {guess?.status === 'confirmed' && <Tag color="success">已向灵犀确认</Tag>}
                  {guess?.status === 'recognized' && <Tag color="blue">已识别</Tag>}
                  {guess?.status === 'confirm_uncertain' && <Tag color="warning">确认回复未完整收到</Tag>}
                  {guess?.status === 'unrecognized' && <Tag color="error">未能识别，请手动填写</Tag>}
                  {guess?.status === 'manual' && <Tag>手动指定</Tag>}
                  {guess?.status === 'error' && <Tag color="error">失败：{guess.error || '请重试'}</Tag>}
                  {guess?.early_sent_date && (
                    <Tag color="cyan">
                      已提前发送：{guess.early_sent_date} {guess.early_word || ''}
                    </Tag>
                  )}
                </Flex>
                {guess?.asked_at && (
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    猜口令时间：{formatDate(guess.asked_at)}
                  </Text>
                )}
                {guess?.reply && (
                  <Text type="secondary" style={{ fontSize: 12, whiteSpace: 'pre-wrap' }}>
                    灵犀回复：{guess.reply}
                  </Text>
                )}
                {guess?.confirm_reply && (
                  <Text type="secondary" style={{ fontSize: 12, whiteSpace: 'pre-wrap' }}>
                    确认回复：{guess.confirm_reply}
                  </Text>
                )}
                {(guess?.options?.length ?? 0) > 1 && (
                  <Space wrap size={4}>
                    <Text type="secondary" style={{ fontSize: 12 }}>
                      官方候选：
                    </Text>
                    {guess?.options?.map((option) => (
                      <Button
                        key={option.text}
                        size="small"
                        type={option.text === guessWord ? 'primary' : 'default'}
                        disabled={!active || posting.includes(selected) || !option.text}
                        onClick={() => {
                          const text = option.text;
                          if (!text) return;
                          setError('');
                          void selectKoulingGuess(selected, text)
                            .then((result) => {
                              setFeedback(result.message || `已发送“${text}”。`);
                              return load();
                            })
                            .catch((cause) => {
                              setError(cause instanceof Error ? cause.message : '发送候选口令失败。');
                            });
                        }}
                      >
                        {option.text}
                      </Button>
                    ))}
                  </Space>
                )}
                <Space wrap>
                  <Input
                    style={{ width: 220 }}
                    maxLength={24}
                    value={guessInput}
                    placeholder="识别失败时手动填写口令"
                    onChange={(event) => setGuessInput(event.target.value)}
                  />
                  <Button
                    size="small"
                    disabled={!active || posting.includes(selected) || !guessInput.trim()}
                    onClick={() => void saveGuessWord()}
                  >
                    使用此口令
                  </Button>
                </Space>
              </Flex>
            </Card>

            <Flex gap={16} wrap>
              <Card
                size="small"
                style={{ flex: '1 1 320px' }}
                title={`本期获奖记录（${prizes.length}）`}
              >
                <List
                  size="small"
                  dataSource={prizes}
                  locale={{
                    emptyText:
                      account?.status === 'active'
                        ? '本期暂无官方获奖记录。'
                        : '请先在账号管理恢复登录。',
                  }}
                  renderItem={renderPrize}
                />
              </Card>
              <Card
                size="small"
                style={{ flex: '1 1 320px' }}
                title="历史获奖记录"
                extra={
                  <Button type="link" size="small" href="/coupons" style={{ padding: 0 }}>
                    我的卡券 ↗
                  </Button>
                }
              >
                <List
                  size="small"
                  dataSource={historyPrizes}
                  locale={{
                    emptyText:
                      account?.status === 'active'
                        ? '暂无历史获奖记录。'
                        : '请先在账号管理恢复登录。',
                  }}
                  renderItem={renderPrize}
                />
              </Card>
            </Flex>

            <Collapse
              size="small"
              defaultActiveKey={['records']}
              items={[
                {
                  key: 'records',
                  label: '执行记录',
                  children: (
                    <List
                      size="small"
                      dataSource={records.slice(0, 20)}
                      locale={{ emptyText: '暂无执行记录。' }}
                      renderItem={(record) => (
                        <List.Item>
                          <Flex gap={10} align="baseline" wrap>
                            <Text type="secondary" className="tabular-nums" style={{ fontSize: 12 }}>
                              {formatDate(record.at)}
                            </Text>
                            <Text
                              type={
                                record.state === 'error' || record.state === 'uncertain'
                                  ? 'danger'
                                  : undefined
                              }
                              style={{ fontSize: 12.5 }}
                            >
                              {record.message}
                            </Text>
                          </Flex>
                        </List.Item>
                      )}
                    />
                  ),
                },
                ...(rules
                  ? [
                      {
                        key: 'rules',
                        label: '官方活动规则',
                        children: (
                          <Text type="secondary" style={{ fontSize: 12.5, whiteSpace: 'pre-wrap' }}>
                            {rules}
                          </Text>
                        ),
                      },
                    ]
                  : []),
              ]}
            />

            <Text type="secondary" style={{ fontSize: 12 }}>
              {observation
                ? `官方记录核对于 ${formatDate(observation.queried_at)} · 北京时间`
                : '北京时间 · 页面定时刷新本地记录'}
            </Text>
          </Flex>
        </div>
      </Flex>

      <Modal
        title="自动参与设置"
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
              <Text strong>每日自动取词并定时多次参与</Text>
              <Text type="secondary" style={{ fontSize: 11.5 }}>
                活动时段为北京时间 10:00—23:00，口令通常提前发布。
              </Text>
            </Flex>
            <Switch checked={enabled} onChange={setEnabled} />
          </Flex>
          <Flex gap={12} wrap>
            <div style={{ flex: '1 1 180px' }}>
              <Text strong style={{ display: 'block', marginBottom: 6 }}>
                提前取词时间（北京时间）
              </Text>
              <Input
                type="time"
                step="1"
                value={fetchTime}
                onChange={(event) => setFetchTime(event.target.value)}
              />
            </div>
            <div style={{ flex: '1 1 180px' }}>
              <Text strong style={{ display: 'block', marginBottom: 6 }}>
                自动参与时间（北京时间）
              </Text>
              <Input
                type="time"
                step="1"
                value={submitTime}
                onChange={(event) => setSubmitTime(event.target.value)}
              />
            </div>
          </Flex>
          <Flex gap={12} wrap>
            <div style={{ flex: '1 1 180px' }}>
              <Text strong style={{ display: 'block', marginBottom: 6 }}>
                自动发送次数（1～20 次）
              </Text>
              <InputNumber
                min={1}
                max={20}
                step={1}
                style={{ width: '100%' }}
                value={repeatCount}
                onChange={setRepeatCount}
              />
            </div>
            <div style={{ flex: '1 1 180px' }}>
              <Text strong style={{ display: 'block', marginBottom: 6 }}>
                每次间隔（0.5～30 秒）
              </Text>
              <InputNumber
                min={0.5}
                max={30}
                step={0.5}
                style={{ width: '100%' }}
                value={interval}
                onChange={setIntervalValue}
              />
            </div>
          </Flex>
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            默认 09:00:00 提前查询并保存今日口令、准备好灵犀凭据；到达 09:59:50 后按设定次数与间隔自动发送，发送结束后做两次官方记录复查。
          </Text>
        </Flex>
      </Modal>
    </WorkspaceShell>
  );
}
