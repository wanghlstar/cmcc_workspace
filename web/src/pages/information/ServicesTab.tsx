import { SearchOutlined } from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Checkbox,
  Collapse,
  Descriptions,
  Empty,
  Flex,
  Input,
  Modal,
  Radio,
  Select,
  Skeleton,
  Space,
  Spin,
  Table,
  Tabs,
  Tag,
  Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
  confirmServiceCancel,
  prepareServiceCancel,
  sendServiceCancelSms,
} from '../../api/information';
import type {
  ServiceCancelPrepareResponse,
  ServiceItem,
  ServicesGroup,
  ServicesResponse,
} from '../../api/information';
import type { AccountPublic } from '../../api/types';
import { ApiError } from '../../core/http';
import { openAccountManager } from '../../core/events';

const { Paragraph, Text } = Typography;

const BASE_CATEGORIES = ['我的套餐', '增值业务', '基础功能', '活动'];
const LOGIN_REQUIRED_CODES = new Set([
  'APP_LOGIN_REQUIRED',
  'APP_SESSION_EXPIRED',
  'BILL_LOGIN_REQUIRED',
  'BILLS_LOGIN_REQUIRED',
  'USAGE_LOGIN_REQUIRED',
  'SERVICES_LOGIN_REQUIRED',
]);

function amountText(value?: string | number | null): string {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

function formatBeijingTime(iso?: string): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(date);
}

function displayTime(value: string | number): string {
  return String(value)
    .trim()
    .replace(
      /^(\d{4})(\d{2})(\d{2})(?:(\d{2})(\d{2})(?:\d{2})?)?$/,
      (_, year, month, day, hour, minute) =>
        `${year}-${month}-${day}${hour ? ` ${hour}:${minute}` : ''}`,
    )
    .replace(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})(?::\d{2})?$/, '$1 $2');
}

function orderKey(item: ServiceItem): string {
  const value = item.fields?.find((field) => field.name === '订购时间')?.value;
  const digits = String(value ?? '')
    .trim()
    .replace(/[-/: T]/g, '');
  return /^\d{8}(?:\d{4}(?:\d{2})?)?$/.test(digits) ? digits.padEnd(14, '0') : '';
}

function summarizePeriod(item: ServiceItem): { ordered: string; validity: string } {
  const map = new Map(
    (item.fields ?? [])
      .filter((field) => amountText(field.value) !== '—')
      .map((field) => [field.name, String(field.value)]),
  );
  const ordered = map.get('订购时间') ? displayTime(map.get('订购时间')!) : '—';
  const period = map.get('有效期限') || map.get('有效期');
  const start = map.get('生效时间');
  const end = map.get('失效时间');
  let validity = '—';
  if (period) {
    validity = period;
  } else if (start && end) {
    const endTime = displayTime(end);
    const rangeEnd = /^至/.test(endTime)
      ? endTime
      : endTime === '长期有效'
        ? `· ${endTime}`
        : `至 ${endTime}`;
    validity = `${displayTime(start)} 起 ${rangeEnd}`;
  } else if (start) {
    validity = `生效 ${displayTime(start)}`;
  } else if (end) {
    validity = `失效 ${displayTime(end)}`;
  }
  return { ordered, validity };
}

interface CancelState {
  loginId: string;
  itemName: string;
  stage: 'preparing' | 'prepared' | 'submitting';
  prepared: ServiceCancelPrepareResponse | null;
  effectiveType: string;
  smsReady: boolean;
  smsCode: string;
  retryAfter: number;
  finished: boolean;
  messageType: 'info' | 'success' | 'warning' | 'error';
  message: string;
}

export interface ServicesTabProps {
  selectedAccount?: AccountPublic;
  services: ServicesResponse | null;
  loading: boolean;
  refreshingAccounts: boolean;
  errorMessage: string;
  errorCode: string;
  onApplyAccount: (account: AccountPublic | undefined, accountId: string) => void;
  onReloadServices: () => void;
}

export function ServicesTab({
  selectedAccount,
  services,
  loading,
  refreshingAccounts,
  errorMessage,
  errorCode,
  onApplyAccount,
  onReloadServices,
}: ServicesTabProps) {
  const [query, setQuery] = useState('');
  const [cancelOnly, setCancelOnly] = useState(false);
  const [sortOrder, setSortOrder] = useState<'default' | 'newest' | 'oldest'>('default');
  const [activeCategory, setActiveCategory] = useState('');
  const [cancelState, setCancelState] = useState<CancelState | null>(null);
  const [cancelBusy, setCancelBusy] = useState(false);

  const cancelVersionRef = useRef(0);
  const smsTimerRef = useRef<number | null>(null);
  const autoCloseTimerRef = useRef<number | null>(null);

  const clearTimers = () => {
    if (smsTimerRef.current !== null) {
      window.clearInterval(smsTimerRef.current);
      smsTimerRef.current = null;
    }
    if (autoCloseTimerRef.current !== null) {
      window.clearTimeout(autoCloseTimerRef.current);
      autoCloseTimerRef.current = null;
    }
  };

  useEffect(() => () => clearTimers(), []);

  const startCountdown = (seconds: number) => {
    if (smsTimerRef.current !== null) window.clearInterval(smsTimerRef.current);
    setCancelState((prev) => (prev ? { ...prev, retryAfter: seconds } : prev));
    smsTimerRef.current = window.setInterval(() => {
      setCancelState((prev) => {
        if (!prev) return null;
        const next = Math.max(0, prev.retryAfter - 1);
        if (next === 0 && smsTimerRef.current !== null) {
          window.clearInterval(smsTimerRef.current);
          smsTimerRef.current = null;
        }
        return { ...prev, retryAfter: next };
      });
    }, 1000);
  };

  const closeCancelModal = () => {
    if (cancelBusy) return;
    clearTimers();
    cancelVersionRef.current += 1;
    setCancelState(null);
  };

  const openCancelModal = async (item: ServiceItem) => {
    if (!selectedAccount || !item.cancel?.action_id) return;
    clearTimers();
    const version = ++cancelVersionRef.current;
    const loginId = selectedAccount.id;
    setCancelBusy(true);
    setCancelState({
      loginId,
      itemName: item.name,
      stage: 'preparing',
      prepared: null,
      effectiveType: '',
      smsReady: false,
      smsCode: '',
      retryAfter: 0,
      finished: false,
      messageType: 'info',
      message: '正在核对官方退订条件和关联影响…',
    });

    try {
      const prepared = await prepareServiceCancel(loginId, item.cancel.action_id);
      if (version !== cancelVersionRef.current) return;
      onApplyAccount(prepared.account, loginId);
      setCancelState((prev) =>
        prev
          ? {
              ...prev,
              stage: 'prepared',
              itemName: prepared.name || prev.itemName,
              prepared,
              effectiveType: prepared.effective_options[0]?.value ?? '',
              message: '',
            }
          : null,
      );
    } catch (error) {
      if (version !== cancelVersionRef.current) return;
      if (error instanceof ApiError) {
        onApplyAccount(error.data.account as AccountPublic | undefined, loginId);
      }
      setCancelState((prev) =>
        prev
          ? {
              ...prev,
              stage: 'prepared',
              messageType: 'error',
              message: error instanceof Error ? error.message : '退订条件查询失败，请重试。',
            }
          : null,
      );
    } finally {
      if (version === cancelVersionRef.current) setCancelBusy(false);
    }
  };

  const handleSendCancelSms = async () => {
    if (!cancelState?.prepared || cancelBusy) return;
    const { loginId, prepared, effectiveType } = cancelState;
    setCancelBusy(true);
    setCancelState((prev) =>
      prev
        ? {
            ...prev,
            smsReady: false,
            messageType: 'info',
            message: '正在发送退订验证码…',
          }
        : null,
    );
    try {
      const result = await sendServiceCancelSms(loginId, prepared.cancel_id, effectiveType);
      setCancelState((prev) =>
        prev
          ? {
              ...prev,
              smsReady: true,
              smsCode: '',
              messageType: 'success',
              message: result.message || '退订验证码已发送，请填写后确认。',
            }
          : null,
      );
      startCountdown(result.retry_after || 60);
    } catch (error) {
      const retry = error instanceof ApiError ? error.retryAfter : 0;
      setCancelState((prev) =>
        prev
          ? {
              ...prev,
              messageType: 'error',
              message: error instanceof Error ? error.message : '退订验证码发送失败。',
            }
          : null,
      );
      if (retry > 0) startCountdown(retry);
    } finally {
      setCancelBusy(false);
    }
  };

  const handleConfirmCancel = async () => {
    if (!cancelState?.prepared || cancelBusy) return;
    const { loginId, prepared, effectiveType, smsCode } = cancelState;
    setCancelBusy(true);
    setCancelState((prev) =>
      prev
        ? {
            ...prev,
            stage: 'submitting',
            messageType: 'info',
            message: '正在提交退订，请等待官方结果…',
          }
        : null,
    );
    try {
      const result = await confirmServiceCancel(
        loginId,
        prepared.cancel_id,
        effectiveType,
        smsCode.trim(),
      );
      onApplyAccount(result.account, loginId);
      setCancelState((prev) =>
        prev
          ? {
              ...prev,
              stage: 'prepared',
              finished: true,
              messageType: result.status === 'success' ? 'success' : 'warning',
              message: result.message,
            }
          : null,
      );
      if (result.status === 'success') {
        if (selectedAccount?.id === loginId) onReloadServices();
        autoCloseTimerRef.current = window.setTimeout(() => {
          setCancelState(null);
        }, 3000);
      }
    } catch (error) {
      const code = error instanceof ApiError ? error.code : '';
      const resetSms = ['312009', 'SERVICES_SMS_EXPIRED', 'SERVICES_SMS_MISMATCH'].includes(code);
      const terminal = ![
        '312008',
        '312009',
        'SERVICES_SMS_EXPIRED',
        'SERVICES_SMS_MISMATCH',
        'INVALID_REQUEST',
      ].includes(code);
      setCancelState((prev) =>
        prev
          ? {
              ...prev,
              stage: 'prepared',
              smsReady: resetSms ? false : prev.smsReady,
              finished: terminal ? true : prev.finished,
              messageType: 'error',
              message: error instanceof Error ? error.message : '退订提交未完成。',
            }
          : null,
      );
    } finally {
      setCancelBusy(false);
    }
  };

  const { categories, counts, totalMatches, currentCategory } = useMemo(() => {
    const list: Array<{ name: string; sections: ServicesGroup[] }> = BASE_CATEGORIES.map((name) => ({
      name,
      sections: [],
    }));
    let firstCategory = '';
    for (const group of services?.groups ?? []) {
      const label = group.name
        .replace(/^手机(?=\s*·|线路)/, '')
        .replace(/^\s*·\s*/, '')
        .trim();
      const catName =
        BASE_CATEGORIES.find((name) => label === name || label.endsWith(` · ${name}`)) || label;
      let category = list.find((entry) => entry.name === catName);
      if (!category) {
        category = { name: catName, sections: [] };
        list.push(category);
      }
      category.sections.push({ ...group, name: label });
      if (!firstCategory) firstCategory = catName;
    }

    const needle = query.trim().toLocaleLowerCase();
    const containsQuery = (item: ServiceItem): boolean =>
      item.name.toLocaleLowerCase().includes(needle)
      || (item.fields ?? []).some(
        (field) =>
          field.name.includes('说明')
          && String(field.value ?? '').toLocaleLowerCase().includes(needle),
      )
      || (item.children ?? []).some(containsQuery);
    const matches = (item: ServiceItem) =>
      (!cancelOnly || Boolean(item.cancel?.available)) && (!needle || containsQuery(item));

    const catCounts = list.map((category) =>
      category.sections.reduce((sum, sec) => sum + sec.items.filter(matches).length, 0),
    );
    const total = catCounts.reduce((a, b) => a + b, 0);

    let chosen = list.some((cat) => cat.name === activeCategory)
      ? activeCategory
      : firstCategory || list[0]?.name || BASE_CATEGORIES[0]!;
    const chosenIdx = list.findIndex((cat) => cat.name === chosen);
    if ((needle || cancelOnly) && (catCounts[chosenIdx] ?? 0) === 0 && total > 0) {
      const firstMatchIdx = catCounts.findIndex((c) => c > 0);
      const matched = firstMatchIdx !== -1 ? list[firstMatchIdx] : undefined;
      if (matched) chosen = matched.name;
    }

    const filteredCategories = list.map((cat) => ({
      ...cat,
      sections: cat.sections.map((sec) => ({
        ...sec,
        items: [...sec.items.filter(matches)].sort((a, b) => {
          const byStatus = Number(b.status === '已退订') - Number(a.status === '已退订');
          if (byStatus !== 0 || sortOrder === 'default') return byStatus;
          const dir = sortOrder === 'newest' ? -1 : 1;
          const k1 = orderKey(a);
          const k2 = orderKey(b);
          if (!k1 || !k2) return Number(Boolean(k2)) - Number(Boolean(k1));
          return dir * k1.localeCompare(k2);
        }),
      })),
    }));

    return {
      categories: filteredCategories,
      counts: catCounts,
      totalMatches: total,
      currentCategory: chosen,
    };
  }, [services, query, cancelOnly, sortOrder, activeCategory]);

  const activeCatObj = categories.find((cat) => cat.name === currentCategory) ?? categories[0] ?? {
    name: currentCategory,
    sections: [],
  };
  const activeIdx = Math.max(
    0,
    categories.findIndex((cat) => cat.name === activeCatObj.name),
  );

  const needsLogin = Boolean(
    selectedAccount
      && (LOGIN_REQUIRED_CODES.has(errorCode)
        || (!services && selectedAccount.status === 'login_required')),
  );

  const syncText = loading
    ? services
      ? '正在刷新，显示上次查询结果…'
      : '正在查询官方已订业务…'
    : services?.queried_at
      ? `北京时间 · 最近查询 ${formatBeijingTime(services.queried_at)}`
      : errorMessage
        ? '查询未完成'
        : refreshingAccounts
          ? '正在读取共享账号…'
          : '尚未查询已订业务';

  interface ServiceRow {
    rowKey: string;
    sectionName: string;
    item: ServiceItem;
    ordered: string;
    validity: string;
  }

  const tableRows: ServiceRow[] = [];
  for (const [secIdx, sec] of activeCatObj.sections.entries()) {
    for (const [itemIdx, item] of sec.items.entries()) {
      const { ordered, validity } = summarizePeriod(item);
      tableRows.push({
        rowKey: `${activeIdx}-${secIdx}-${itemIdx}-${item.name}`,
        sectionName: sec.name !== activeCatObj.name ? sec.name : '',
        item,
        ordered,
        validity,
      });
    }
  }

  const columns: TableColumnsType<ServiceRow> = [
    {
      title: '业务名称',
      key: 'name',
      render: (_, row) => (
        <Flex vertical gap={2}>
          <Space size={6} wrap>
            <Text strong={row.item.status !== '已退订'} type={row.item.status === '已退订' ? 'secondary' : undefined}>
              {row.item.name}
            </Text>
            {row.item.status === '已退订' && <Tag variant="filled">已退订</Tag>}
            {row.sectionName && (
              <Tag color="blue" variant="filled">
                {row.sectionName}
              </Tag>
            )}
          </Space>
        </Flex>
      ),
    },
    {
      title: '订购时间',
      dataIndex: 'ordered',
      key: 'ordered',
      width: 145,
      render: (value: string) => (
        <Text type="secondary" className="tabular-nums" style={{ fontSize: 12 }}>
          {value}
        </Text>
      ),
    },
    {
      title: '有效期限',
      dataIndex: 'validity',
      key: 'validity',
      width: 210,
      render: (value: string) => (
        <Text type="secondary" className="tabular-nums" style={{ fontSize: 12 }}>
          {value}
        </Text>
      ),
    },
    {
      title: '资费',
      key: 'fee',
      width: 110,
      render: (_, row) => (
        <Text className="tabular-nums" style={{ fontSize: 12 }}>
          {amountText(row.item.fee)}
        </Text>
      ),
    },
    {
      title: '操作',
      key: 'actions',
      width: 90,
      align: 'right',
      render: (_, row) =>
        row.item.cancel?.available ? (
          <Button
            size="small"
            danger
            disabled={loading}
            onClick={() => void openCancelModal(row.item)}
          >
            退订
          </Button>
        ) : (
          <Text type="secondary" style={{ fontSize: 12 }}>
            —
          </Text>
        ),
    },
  ];

  const cancelReady = Boolean(cancelState?.prepared?.cancel_id && !cancelState.finished);

  return (
    <Flex vertical gap={12}>
      <Flex align="center" justify="space-between" wrap gap={10}>
        <Space size={8} wrap>
          <Input
            size="small"
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索业务名称或说明"
            style={{ width: 210 }}
            disabled={!services}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <Checkbox
            disabled={!services}
            checked={cancelOnly}
            onChange={(event) => setCancelOnly(event.target.checked)}
          >
            仅看可退订
          </Checkbox>
          <Select
            size="small"
            style={{ width: 155 }}
            disabled={!services}
            value={sortOrder}
            options={[
              { value: 'default', label: '默认排序' },
              { value: 'newest', label: '订购时间从近到远' },
              { value: 'oldest', label: '订购时间从远到近' },
            ]}
            onChange={(value) => setSortOrder(value)}
          />
          {services && (
            <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums">
              {query || cancelOnly
                ? `匹配 ${totalMatches} 项 · 当前 ${counts[activeIdx]} 项`
                : `当前 ${counts[activeIdx]} 项`}
            </Text>
          )}
        </Space>
        <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums">
          {syncText}
        </Text>
      </Flex>

      {(errorMessage || needsLogin) && (
        <Alert
          type={needsLogin ? 'warning' : 'error'}
          showIcon
          title={errorMessage || '该账号需要恢复登录，可在账号管理中继续。'}
          action={
            needsLogin && selectedAccount ? (
              <Button
                size="small"
                type="primary"
                onClick={() => openAccountManager({ reloginId: selectedAccount.id })}
              >
                恢复登录
              </Button>
            ) : undefined
          }
        />
      )}

      <Tabs
        size="small"
        activeKey={currentCategory}
        onChange={setActiveCategory}
        items={categories.map((cat, idx) => ({
          key: cat.name,
          label: `${cat.name} (${services ? counts[idx] : '—'})`,
          disabled: !services,
        }))}
      />

      {loading && !services ? (
        <Card size="small">
          <Skeleton active paragraph={{ rows: 4 }} />
        </Card>
      ) : tableRows.length === 0 ? (
        <Card size="small">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              !selectedAccount
                ? refreshingAccounts
                  ? '正在读取共享账号…'
                  : '账号池为空，请先通过账号管理添加账号。'
                : errorMessage
                  ? '本次已订业务查询未完成，请点击“刷新信息”重试。'
                  : services
                    ? query || cancelOnly
                      ? '当前分类没有匹配的业务，请调整关键词或筛选条件。'
                      : services.message || `${currentCategory}暂无已订业务记录。`
                    : '选择账号后查询已订业务。'
            }
          />
        </Card>
      ) : (
        <Table
          rowKey="rowKey"
          size="small"
          tableLayout="fixed"
          loading={loading}
          columns={columns}
          dataSource={tableRows}
          pagination={false}
          scroll={{ x: 720 }}
          expandable={{
            expandedRowRender: (row) => {
              const fields = [
                { name: '资费', value: row.item.fee },
                { name: '状态', value: row.item.status },
                ...(row.item.fields ?? []),
                ...(row.item.cancel?.reason
                  ? [{ name: '退订说明', value: row.item.cancel.reason }]
                  : []),
              ];
              return (
                <Flex vertical gap={8}>
                  <Descriptions size="small" column={{ xs: 1, sm: 2 }} bordered>
                    {fields.map((field, idx) => (
                      <Descriptions.Item key={`${field.name}-${idx}`} label={field.name}>
                        {amountText(field.value)}
                      </Descriptions.Item>
                    ))}
                  </Descriptions>
                  {row.item.children && row.item.children.length > 0 && (
                    <div>
                      <Text strong style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                        关联业务
                      </Text>
                      <Flex vertical gap={4}>
                        {row.item.children.map((child, idx) => (
                          <Flex
                            key={`${child.name}-${idx}`}
                            justify="space-between"
                            style={{
                              padding: '4px 8px',
                              borderRadius: 4,
                              background: 'var(--theme-raised)',
                            }}
                          >
                            <Text style={{ fontSize: 12 }}>{child.name}</Text>
                            <Text type="secondary" style={{ fontSize: 12 }}>
                              {amountText(child.fee)} · {amountText(child.status)}
                            </Text>
                          </Flex>
                        ))}
                      </Flex>
                    </div>
                  )}
                </Flex>
              );
            },
          }}
        />
      )}

      {(services?.notes?.length ?? 0) > 0 && (
        <Collapse
          size="small"
          items={[
            {
              key: 'service-notes',
              label: `官方说明（${services!.notes.length}）`,
              children: (
                <ul style={{ margin: 0, paddingInlineStart: 18 }}>
                  {services!.notes.map((note, idx) => (
                    <li key={idx}>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {note}
                      </Text>
                    </li>
                  ))}
                </ul>
              ),
            },
          ]}
        />
      )}

      <Modal
        open={cancelState !== null}
        title="业务退订确认"
        onCancel={closeCancelModal}
        mask={{ closable: !cancelBusy }}
        closable={!cancelBusy}
        footer={
          cancelState ? (
            <Space>
              <Button disabled={cancelBusy} onClick={closeCancelModal}>
                {cancelState.finished ? '关闭' : '取消'}
              </Button>
              {!cancelState.finished && (
                <Button
                  type="primary"
                  danger
                  loading={cancelState.stage === 'submitting'}
                  disabled={
                    cancelBusy
                    || !cancelReady
                    || !cancelState.smsReady
                    || !/^\d{6}$/.test(cancelState.smsCode.trim())
                  }
                  onClick={() => void handleConfirmCancel()}
                >
                  确认退订
                </Button>
              )}
            </Space>
          ) : null
        }
      >
        {cancelState && (
          <Flex vertical gap={12}>
            <Flex justify="space-between" align="center" wrap gap={8}>
              <Text strong style={{ fontSize: 15 }}>
                {cancelState.itemName}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                {selectedAccount
                  ? `${selectedAccount.name || selectedAccount.phone_masked} · ${selectedAccount.phone_masked}`
                  : ''}
              </Text>
            </Flex>

            {cancelState.stage === 'preparing' && (
              <Flex align="center" justify="center" style={{ padding: 20 }}>
                <Spin />
              </Flex>
            )}

            {cancelState.prepared && (
              <>
                {cancelState.prepared.warnings.map((warn, idx) => (
                  <Alert key={idx} type="warning" showIcon title={warn} />
                ))}

                {cancelState.prepared.bound_services.length > 0 && (
                  <Alert
                    type="error"
                    showIcon
                    title="以下业务将一同退订"
                    description={
                      <ul style={{ margin: 0, paddingInlineStart: 18 }}>
                        {cancelState.prepared.bound_services.map((name, idx) => (
                          <li key={idx}>{name}</li>
                        ))}
                      </ul>
                    }
                  />
                )}

                {cancelState.prepared.related_services.length > 0 && (
                  <Alert
                    type="warning"
                    showIcon
                    title="退订后将无法享受以下优惠"
                    description={
                      <ul style={{ margin: 0, paddingInlineStart: 18 }}>
                        {cancelState.prepared.related_services.map((name, idx) => (
                          <li key={idx}>{name}</li>
                        ))}
                      </ul>
                    }
                  />
                )}

                {cancelState.prepared.description && (
                  <Paragraph type="secondary" style={{ marginBottom: 0 }}>
                    {cancelState.prepared.description}
                  </Paragraph>
                )}

                {cancelState.prepared.effective_options.length > 1 ? (
                  <div>
                    <Text strong style={{ display: 'block', marginBottom: 6 }}>
                      选择失效时间
                    </Text>
                    <Radio.Group
                      disabled={cancelBusy || cancelState.finished}
                      value={cancelState.effectiveType}
                      onChange={(event) => {
                        const value = event.target.value as string;
                        setCancelState((prev) =>
                          prev ? { ...prev, effectiveType: value, smsReady: false } : null,
                        );
                      }}
                      options={cancelState.prepared.effective_options.map((opt) => ({
                        value: opt.value,
                        label: opt.label,
                      }))}
                    />
                  </div>
                ) : cancelState.prepared.effective_options[0] ? (
                  <Text>
                    失效时间：<Text strong>{cancelState.prepared.effective_options[0].label}</Text>
                  </Text>
                ) : null}

                <div>
                  <Text style={{ display: 'block', marginBottom: 4 }}>短信验证码</Text>
                  <Space.Compact style={{ width: '100%' }}>
                    <Input
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      maxLength={6}
                      placeholder="输入本次退订验证码"
                      disabled={cancelBusy || !cancelReady}
                      value={cancelState.smsCode}
                      onChange={(event) =>
                        setCancelState((prev) =>
                          prev
                            ? {
                                ...prev,
                                smsCode: event.target.value.replace(/\D/g, '').slice(0, 6),
                              }
                            : null,
                        )
                      }
                    />
                    <Button
                      disabled={cancelBusy || !cancelReady || cancelState.retryAfter > 0}
                      onClick={() => void handleSendCancelSms()}
                    >
                      {cancelState.retryAfter > 0
                        ? `${cancelState.retryAfter} 秒后重发`
                        : '获取验证码'}
                    </Button>
                  </Space.Compact>
                  <Text type="secondary" style={{ fontSize: 12, display: 'block', marginTop: 4 }}>
                    验证码有效期 5 分钟；退订生效时间以官方短信通知为准。
                  </Text>
                </div>
              </>
            )}

            {cancelState.message && (
              <Alert type={cancelState.messageType} showIcon title={cancelState.message} />
            )}
          </Flex>
        )}
      </Modal>
    </Flex>
  );
}
