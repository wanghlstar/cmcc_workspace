import {
  CloudUploadOutlined,
  DeleteOutlined,
  FormOutlined,
  PlayCircleOutlined,
  ReloadOutlined,
  SettingOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Collapse,
  Flex,
  Input,
  List,
  Modal,
  Radio,
  Space,
  Switch,
  Tag,
  Typography,
} from 'antd';
import type { TagProps } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchCloudStatus,
  fetchCloudSurvey,
  runCloudTasks,
  saveCloudSettings,
  submitCloudSurvey,
} from '../../api/cloudTasks';
import type {
  CloudAccount,
  CloudRunKind,
  CloudSettings,
  CloudStatus,
  CloudSurveySchema,
  CloudTaskItem,
} from '../../api/cloudTasks';
import { AccountRail } from '../../components/AccountRail';
import { subscribeWindowEvents, WORKSPACE_EVENTS } from '../../core/events';
import { useVisibilityPoll } from '../../shell/hooks/useVisibilityPoll';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

const { Text } = Typography;

const DEFAULT_SETTINGS: CloudSettings = {
  enabled: true,
  run_time: '08:15:00',
  enable_task_522: false,
  enable_task_620: false,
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

const CATEGORY_ORDER: Record<string, number> = {
  claimable: 0,
  executable: 1,
  needs_survey: 2,
  needs_device: 3,
  disabled_by_setting: 4,
  done: 5,
  excluded: 6,
};

function formatDate(value?: string): string {
  if (!value) return '—';
  const stamp = new Date(value).getTime();
  return Number.isFinite(stamp) ? CLOCK.format(stamp) : value;
}

function normalizeTime(value: string): string {
  const text = value.trim();
  return /^\d{2}:\d{2}$/.test(text) ? `${text}:00` : text;
}

function badgeMeta(account?: CloudAccount): { text: string; color: TagProps['color'] } {
  if (!account) return { text: '未选择', color: 'default' };
  if (account.status !== 'active') return { text: '需登录', color: 'error' };
  if (account.pending) return { text: '结果待核实', color: 'warning' };
  const obs = account.observation;
  if (!obs) return { text: '未查询', color: 'default' };
  if (obs.today_signed) return { text: '今日已签到', color: 'success' };
  return { text: '今日未签到', color: 'blue' };
}

function categoryMeta(task: CloudTaskItem): { text: string; color: TagProps['color'] } {
  if (task.done) return { text: '已完成', color: 'success' };
  if (task.category === 'claimable') return { text: '待领奖励', color: 'gold' };
  if (task.category === 'executable') return { text: '可自动执行', color: 'blue' };
  if (task.category === 'needs_survey') return { text: '需手动填问卷', color: 'orange' };
  if (task.category === 'needs_device') return { text: '待采设备档案', color: 'orange' };
  if (task.category === 'disabled_by_setting') return { text: '设置未启用', color: 'default' };
  return { text: '已排除', color: 'default' };
}

function accountLabel(account?: CloudAccount): string {
  if (!account) return '请选择账号';
  if (account.name && !account.phone_masked?.endsWith(account.name)) {
    return `${account.name} · ${account.phone_masked ?? ''}`;
  }
  return account.phone_masked || account.name || account.id;
}

export function CloudTasksPage() {
  const [model, setModel] = useState<CloudStatus | null>(null);
  const [selected, setSelected] = useState('');
  const [error, setError] = useState('');
  const [feedback, setFeedback] = useState('');
  const [posting, setPosting] = useState<string[]>([]);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [enabled, setEnabled] = useState(DEFAULT_SETTINGS.enabled);
  const [runTime, setRunTime] = useState(DEFAULT_SETTINGS.run_time);
  const [enable522, setEnable522] = useState(DEFAULT_SETTINGS.enable_task_522);
  const [enable620, setEnable620] = useState(DEFAULT_SETTINGS.enable_task_620);
  const [surveyOpen, setSurveyOpen] = useState(false);
  const [surveyLoading, setSurveyLoading] = useState(false);
  const [survey, setSurvey] = useState<CloudSurveySchema | null>(null);
  const [surveyError, setSurveyError] = useState('');
  const [score, setScore] = useState<number | null>(null);
  const [improvements, setImprovements] = useState<string[]>([]);
  const [other, setOther] = useState('');
  const [suggestion, setSuggestion] = useState('');
  const [followUp, setFollowUp] = useState<boolean | null>(null);
  const [surveySubmitting, setSurveySubmitting] = useState(false);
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
      const data = await fetchCloudStatus();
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
        await runCloudTasks('refresh', id);
        await load();
      } catch (cause) {
        if (id === selectedRef.current) {
          setError(cause instanceof Error ? cause.message : '刷新失败。');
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

  const run = async (kind: CloudRunKind, all = false) => {
    const id = all ? null : selectedRef.current;
    const key = id ?? 'all';
    if (postingRef.current.has(key)) return;
    markPosting(key, true);
    setFeedback('');
    try {
      const result = await runCloudTasks(kind, id);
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
    setRunTime(normalizeTime(cfg.run_time));
    setEnable522(Boolean(cfg.enable_task_522));
    setEnable620(Boolean(cfg.enable_task_620));
    setSettingsOpen(true);
  };

  const saveSettings = async () => {
    if (!runTime) {
      setError('请填写每日开始执行时间。');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const result = await saveCloudSettings({
        enabled,
        run_time: normalizeTime(runTime),
        enable_task_522: enable522,
        enable_task_620: enable620,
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

  const openSurvey = async () => {
    setSurveyOpen(true);
    setSurvey(null);
    setSurveyError('');
    setSurveyLoading(true);
    setScore(null);
    setImprovements([]);
    setOther('');
    setSuggestion('');
    setFollowUp(null);
    try {
      setSurvey(await fetchCloudSurvey());
    } catch (cause) {
      setSurveyError(cause instanceof Error ? cause.message : '加载问卷失败。');
    } finally {
      setSurveyLoading(false);
    }
  };

  const submitSurvey = async () => {
    if (score === null || followUp === null) {
      setSurveyError('请先选择 1–10 分评分以及是否愿意接受回访。');
      return;
    }
    if (score <= 6 && improvements.length === 0) {
      setSurveyError('评分 1–6 分时请选择需要改进的方面。');
      return;
    }
    if (improvements.includes('其他') && !other.trim()) {
      setSurveyError('请填写“其他”改进意见。');
      return;
    }
    if (!selectedRef.current) return;
    setSurveySubmitting(true);
    setSurveyError('');
    try {
      const result = await submitCloudSurvey(selectedRef.current, {
        score,
        improvements: score <= 6 ? improvements : [],
        other: score <= 6 ? other.trim() : '',
        suggestion: suggestion.trim(),
        follow_up: followUp,
      });
      setSurveyOpen(false);
      setFeedback(result.message || '问卷已提交。');
      await load();
    } catch (cause) {
      setSurveyError(cause instanceof Error ? cause.message : '提交失败。');
    } finally {
      setSurveySubmitting(false);
    }
  };

  const account = model?.accounts.find((item) => item.id === selected);
  const cfg = { ...DEFAULT_SETTINGS, ...(model?.settings ?? {}) };
  const obs = account?.observation;
  const badge = badgeMeta(account);
  const tasks = obs?.tasks ?? [];
  const doneCount = tasks.filter((task) => task.done).length;
  const sortedTasks = [...tasks].sort(
    (a, b) =>
      (CATEGORY_ORDER[a.category ?? ''] ?? 9) - (CATEGORY_ORDER[b.category ?? ''] ?? 9) ||
      a.id - b.id,
  );
  const task118 = tasks.find((task) => task.id === 118 && !task.done);
  const task522 = tasks.find((task) => task.id === 522 && !task.done);
  const active = account?.status === 'active';
  const busySelected = Boolean(!active || account?.running || posting.includes(selected));

  const extras: string[] = [];
  if (cfg.enable_task_522) extras.push('含 522 批量上传');
  if (cfg.enable_task_620) extras.push('含 620 星动日访问');
  const subtitle = cfg.enabled
    ? `自动计划：每日 ${cfg.run_time}（北京时间）自动签到与执行任务${extras.length ? `（${extras.join('、')}）` : ''}，晚启动自动补做。`
    : '已暂停每日自动任务；可随时手动刷新状态、签到、执行任务或填答调查问卷。';

  const deviceHint = account?.device_ready
    ? `已持久保存进程内 V8 数美设备档案（${account.device_summary?.prefix ?? 'B…'}，采集于 ${formatDate(account.device_summary?.created_at)}），自动复用。`
    : '尚未采集数美设备档案；首次执行签到或领取 AI 豆奖励时将自动通过内嵌 V8 采集并加密保存。';

  const railItems = (model?.accounts ?? []).map((item) => ({
    id: item.id,
    name: item.name || item.phone_masked?.slice(-4) || '账号',
    phoneMasked: item.phone_masked,
    status: item.status === 'active' ? 'active' : 'login_required',
  }));

  const questions = survey?.questions ?? [];
  const q1 = questions[0];
  const q2 = questions[1];
  const q3 = questions[2];
  const q4 = questions[3];
  const showImprovements = score !== null && score >= 1 && score <= 6;
  const showOther = showImprovements && improvements.includes('其他');

  return (
    <WorkspaceShell title="移动云盘任务">
      <Flex vertical gap={16}>
        <Card size="small">
          <Flex align="center" justify="space-between" gap={12} wrap>
            <Flex vertical gap={4}>
              <Text strong style={{ fontSize: 18 }}>
                移动云盘任务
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
                刷新状态
              </Button>
              <Button icon={<SettingOutlined />} onClick={openSettings}>
                自动设置
              </Button>
              <Button
                type="primary"
                icon={<SyncOutlined />}
                disabled={posting.includes('all') || !(model?.accounts ?? []).some((item) => item.status === 'active')}
                loading={posting.includes('all')}
                onClick={() => void run('all', true)}
              >
                全部账号执行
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
                    <Text strong style={{ fontSize: 18 }}>
                      {obs
                        ? `${obs.today_signed ? '今日已签到' : '今日尚未签到'} · 当前余额 ${obs.total ?? 0} AI 豆`
                        : '等待查询移动云盘状态'}
                    </Text>
                  </Flex>
                  <Tag color={badge.color}>{badge.text}</Tag>
                </Flex>

                <Text type="secondary" style={{ fontSize: 12.5 }}>
                  {deviceHint}
                </Text>

                <Flex gap={24} wrap>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      专属 AI 豆余额
                    </Text>
                    <Text strong className="tabular-nums">
                      {obs ? `${obs.total ?? 0} 豆` : '—'}
                    </Text>
                  </Flex>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      本月 / 累计签到
                    </Text>
                    <Text strong className="tabular-nums">
                      {obs ? `${obs.month_days ?? 0} / ${obs.sign_count ?? 0} 天` : '—'}
                    </Text>
                  </Flex>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      可领待领收益
                    </Text>
                    <Text strong className="tabular-nums">
                      {(obs?.pending_rewards ?? []).length} 项
                    </Text>
                  </Flex>
                  <Flex vertical gap={2}>
                    <Text type="secondary" style={{ fontSize: 11.5 }}>
                      数美设备档案
                    </Text>
                    <Text strong>{account?.device_ready ? '已就绪' : '待采集'}</Text>
                  </Flex>
                </Flex>

                <Flex align="center" justify="space-between" gap={12} wrap>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    {account?.running
                      ? account.records?.[0]?.message || '云盘任务正在后台执行并核对官方状态…'
                      : account?.pending
                        ? `存在待核实记录（${(account.pending_keys ?? []).join('、')}），请点“刷新状态”核对官方结果，不会重复提交。`
                        : account?.records?.[0]?.message ||
                          '所有写入先落盘防重，网络异常时仅只读复查，绝不盲目重发。'}
                  </Text>
                  <Space wrap>
                    <Button
                      size="small"
                      disabled={busySelected}
                      onClick={() => void run('device')}
                    >
                      刷新设备档案
                    </Button>
                    <Button
                      size="small"
                      icon={<DeleteOutlined />}
                      disabled={busySelected}
                      onClick={() => void run('cleanup')}
                    >
                      清理过期自检文件
                    </Button>
                    <Button
                      size="small"
                      disabled={busySelected || Boolean(obs?.today_signed)}
                      onClick={() => void run('sign')}
                    >
                      立即签到
                    </Button>
                    <Button
                      size="small"
                      disabled={busySelected}
                      onClick={() => void run('tasks')}
                    >
                      执行任务与领奖
                    </Button>
                    <Button
                      size="small"
                      type="primary"
                      icon={<PlayCircleOutlined />}
                      disabled={busySelected}
                      onClick={() => void run('all')}
                    >
                      一键签到+任务
                    </Button>
                  </Space>
                </Flex>
              </Flex>
            </Card>

            <Card
              size="small"
              title="云朵任务清单"
              extra={
                <Space wrap>
                  {task522 && cfg.enable_task_522 && (
                    <Button
                      size="small"
                      icon={<CloudUploadOutlined />}
                      disabled={busySelected}
                      onClick={() => void run('task_522')}
                    >
                      100 文件任务 (522)
                    </Button>
                  )}
                  {task118 && (
                    <Button
                      size="small"
                      icon={<FormOutlined />}
                      disabled={busySelected}
                      onClick={() => void openSurvey()}
                    >
                      填写调查问卷 (118)
                    </Button>
                  )}
                  <Tag className="tabular-nums">
                    {doneCount}/{tasks.length}
                  </Tag>
                </Space>
              }
            >
              <List
                size="small"
                dataSource={sortedTasks}
                locale={{
                  emptyText: active
                    ? '刷新后显示当前账号的官方云朵任务清单。'
                    : '请先在账号管理恢复登录。',
                }}
                renderItem={(task) => {
                  const tag = categoryMeta(task);
                  const meta = [
                    task.cloud_num ? `奖励 ${task.cloud_num} AI 豆` : '',
                    task.reason || (task.state ? `官方状态：${task.state}` : ''),
                  ]
                    .filter(Boolean)
                    .join(' · ');
                  return (
                    <List.Item
                      extra={<Tag color={tag.color}>{tag.text}</Tag>}
                    >
                      <List.Item.Meta
                        title={
                          <Flex gap={8} align="baseline" wrap>
                            <Text strong style={{ fontSize: 13 }}>
                              {task.name || `任务 ${task.id}`}
                            </Text>
                            <Text type="secondary" className="tabular-nums" style={{ fontSize: 11.5 }}>
                              #{task.id}
                              {task.limit_type ? ` · ${task.limit_type}` : ''}
                            </Text>
                          </Flex>
                        }
                        description={
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {meta || '—'}
                          </Text>
                        }
                      />
                    </List.Item>
                  );
                }}
              />
            </Card>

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
                      dataSource={(account?.records ?? []).slice(0, 20)}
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
              ]}
            />

            <Text type="secondary" style={{ fontSize: 12 }}>
              {obs
                ? `官方记录核对于 ${formatDate(obs.queried_at)} · 北京时间`
                : '北京时间 · 页面定时刷新本地记录'}
            </Text>
          </Flex>
        </div>
      </Flex>

      <Modal
        title="移动云盘自动设置"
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
              <Text strong>每日自动签到、执行云盘任务并领取 AI 豆</Text>
              <Text type="secondary" style={{ fontSize: 11.5 }}>
                覆盖全部有效共享账号；晚启动或恢复登录后先核对官方进度再补做。
              </Text>
            </Flex>
            <Switch checked={enabled} onChange={setEnabled} />
          </Flex>
          <div>
            <Text strong style={{ display: 'block', marginBottom: 6 }}>
              每日开始执行时间（北京时间）
            </Text>
            <Input
              type="time"
              step="1"
              value={runTime}
              onChange={(event) => setRunTime(event.target.value)}
            />
          </div>
          <Flex align="center" justify="space-between" gap={12}>
            <Text strong>启用月度 100 文件上传任务（522）</Text>
            <Switch checked={enable522} onChange={setEnable522} />
          </Flex>
          <Flex align="center" justify="space-between" gap={12}>
            <Flex vertical>
              <Text strong>启用访问全球通星动日任务（620）</Text>
              <Text type="secondary" style={{ fontSize: 11.5 }}>
                使用独立会话防冲突，默认关闭。
              </Text>
            </Flex>
            <Switch checked={enable620} onChange={setEnable620} />
          </Flex>
        </Flex>
      </Modal>

      <Modal
        title="移动云盘调查问卷（任务 118）"
        open={surveyOpen}
        onCancel={() => setSurveyOpen(false)}
        onOk={() => void submitSurvey()}
        okText="确认提交真实问卷"
        cancelText="取消"
        confirmLoading={surveySubmitting}
        okButtonProps={{ disabled: surveyLoading || Boolean(surveyError && !survey) }}
        width={560}
      >
        {surveyLoading && <Text type="secondary">正在加载官方实时问卷题目…</Text>}
        {surveyError && <Alert type="error" showIcon title={surveyError} style={{ marginBottom: 12 }} />}
        {!surveyLoading && survey && (
          <Flex vertical gap={16}>
            {q1 && (
              <div>
                <Text strong style={{ display: 'block', marginBottom: 6 }}>
                  1. {q1.name}（1～10 分）
                </Text>
                <Radio.Group
                  value={score}
                  onChange={(event) => {
                    const next = Number(event.target.value);
                    setScore(next);
                    if (next > 6) {
                      setImprovements([]);
                      setOther('');
                    }
                  }}
                  optionType="button"
                  buttonStyle="solid"
                  options={Array.from({ length: 10 }, (_, index) => ({
                    label: `${index + 1} 分`,
                    value: index + 1,
                  }))}
                />
              </div>
            )}
            {showImprovements && q2 && (
              <div>
                <Text strong style={{ display: 'block', marginBottom: 6 }}>
                  2. {q2.name}（评分 1～6 分时必填）
                </Text>
                <Checkbox.Group
                  value={improvements}
                  onChange={(values) => {
                    const next = values as string[];
                    setImprovements(next);
                    if (!next.includes('其他')) setOther('');
                  }}
                  options={(q2.tags ?? []).map((tag) => ({ label: tag, value: tag }))}
                />
                {showOther && (
                  <Input
                    style={{ marginTop: 8 }}
                    maxLength={250}
                    placeholder="请填写其他改进意见"
                    value={other}
                    onChange={(event) => setOther(event.target.value)}
                  />
                )}
              </div>
            )}
            {q3 && (
              <div>
                <Text strong style={{ display: 'block', marginBottom: 6 }}>
                  3. {q3.name}
                  {q3.required ? '（必填）' : '（选填）'}
                </Text>
                <Input.TextArea
                  rows={3}
                  maxLength={250}
                  placeholder="可选填写您的真实建议"
                  value={suggestion}
                  onChange={(event) => setSuggestion(event.target.value)}
                />
              </div>
            )}
            {q4 && (
              <div>
                <Text strong style={{ display: 'block', marginBottom: 6 }}>
                  4. {q4.name}
                </Text>
                <Radio.Group
                  value={followUp === null ? null : String(followUp)}
                  onChange={(event) => setFollowUp(event.target.value === 'true')}
                  options={[
                    { label: '是', value: 'true' },
                    { label: '否', value: 'false' },
                  ]}
                />
              </div>
            )}
          </Flex>
        )}
      </Modal>
    </WorkspaceShell>
  );
}
