import {
  CloudOutlined,
  IdcardOutlined,
  MessageOutlined,
  PhoneOutlined,
} from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Collapse,
  Empty,
  Flex,
  Segmented,
  Skeleton,
  Space,
  Tag,
  Tooltip,
  Typography,
} from 'antd';
import { useMemo, useState } from 'react';
import type { CSSProperties, ReactNode } from 'react';
import type { UsageGroup, UsageItem, UsageResponse } from '../../api/information';
import type { AccountPublic } from '../../api/types';
import { openAccountManager } from '../../core/events';
import { formatBeijingTime } from '../../core/format';

const { Text } = Typography;

const FLOW_ORDER = ['国内通用流量', '定向流量', '国内其他流量', 'WLAN流量'];
const LOGIN_REQUIRED_CODES = new Set([
  'APP_LOGIN_REQUIRED',
  'APP_SESSION_EXPIRED',
  'BILL_LOGIN_REQUIRED',
  'BILLS_LOGIN_REQUIRED',
  'USAGE_LOGIN_REQUIRED',
  'SERVICES_LOGIN_REQUIRED',
]);

type UsageTone = 'flow' | 'voice' | 'sms' | 'low' | 'exhausted' | 'empty';

function formatAmount(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

function hasAmounts(item: UsageItem): boolean {
  return Boolean(
    item.unlimited
      || (['total', 'used', 'remaining'] as const).some(
        (field) => item[field] !== null && item[field] !== undefined && item[field] !== '',
      ),
  );
}

function resolveResource(item: UsageItem): { resource: UsageItem; collapsed: boolean } {
  const children = item.children ?? [];
  const onlyChild = children.length === 1 ? children[0] : undefined;
  const collapsed = Boolean(
    !hasAmounts(item) && onlyChild && !(onlyChild.children?.length) && hasAmounts(onlyChild),
  );
  return { resource: collapsed && onlyChild ? onlyChild : item, collapsed };
}

function hasDisplayUnitDiff(item: UsageItem): boolean {
  const { resource } = resolveResource(item);
  const display = resource.display;
  if (display) {
    for (const field of ['remaining', 'used', 'total'] as const) {
      const shown = display[field];
      const raw = resource[field];
      if (!shown || raw === null || raw === undefined || raw === '') continue;
      const shownUnit = shown.unit ?? resource.unit ?? '';
      const rawUnit = resource.unit ?? '';
      if (shownUnit !== rawUnit) return true;
      if (Number(shown.value) !== Number(raw)) return true;
    }
  }
  return (item.children ?? []).some(hasDisplayUnitDiff);
}

function formatCompactDate(value?: string | null): string {
  if (!value) return '';
  return value
    .trim()
    .replace(/^(\d{4}-\d{2}-\d{2})[T ]00:00:00$/, '$1')
    .replace(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}):00$/, '$1 $2');
}

function formatDateRange(startAt?: string | null, endAt?: string | null): string {
  const start = formatCompactDate(startAt);
  const end = formatCompactDate(endAt);
  if (start && end) return `${start} ~ ${end}`;
  if (start) return `自 ${start} 起`;
  if (end) return `至 ${end}`;
  return '';
}

function compactScope(scope: string | undefined, groupName: string): string {
  if (!scope) return '';
  const trimmed = scope.trim();
  if (!trimmed || trimmed === groupName) return '';
  const prefix = `${groupName} / `;
  return trimmed.startsWith(prefix) ? trimmed.slice(prefix.length).trim() : trimmed;
}

function splitPlanClauses(description: string): string[] {
  const cleaned = description.replace(/^【套餐说明】\s*/, '').trim();
  if (!cleaned) return [];
  const parts = cleaned
    .replace(/([。；;])\s*(?=[1-9]\d?、)/g, '$1\n')
    .split('\n')
    .map((part) => part.trim())
    .filter(Boolean);
  return parts.length > 1 ? parts : [cleaned];
}

function formatPercentLabel(pct: number | null, remaining: string | number | null | undefined): string {
  if (pct === null) return '';
  if (pct < 1 && Number(remaining) > 0) return '<1%';
  return `${Math.floor(pct)}%`;
}

function resolveTone(
  key: string | undefined,
  pct: number | null,
  exhausted: boolean,
  empty: boolean,
): UsageTone {
  if (empty) return 'empty';
  if (exhausted) return 'exhausted';
  if (pct !== null && pct <= 15) return 'low';
  if (key === 'voice') return 'voice';
  if (key === 'sms') return 'sms';
  return 'flow';
}

function kindIcon(key?: string): ReactNode {
  if (key === 'voice') return <PhoneOutlined aria-hidden="true" />;
  if (key === 'sms') return <MessageOutlined aria-hidden="true" />;
  return <CloudOutlined aria-hidden="true" />;
}

function renderQuantity(
  item: UsageItem,
  field: 'total' | 'used' | 'remaining',
  raw = false,
  hero = false,
) {
  const display = raw ? undefined : item.display?.[field];
  const label =
    item.unlimited && (field === 'total' || field === 'remaining')
      ? '不限量'
      : formatAmount(display?.value ?? item[field]);
  const unit = label !== '不限量' && label !== '—' ? (display?.unit ?? item.unit ?? '') : '';
  const rawVal = formatAmount(item[field]);
  const rawUnit = item.unit ?? '';
  const differsFromRaw = Boolean(
    display
      && label !== '不限量'
      && label !== '—'
      && (unit !== rawUnit || Number(display.value) !== Number(item[field])),
  );

  const node = (
    <span className={hero ? 'ws-usage-hero-qty tabular-nums' : 'tabular-nums'}>
      <strong className={hero ? 'ws-usage-hero-num' : undefined}>{label}</strong>
      {unit ? (
        <span className={hero ? 'ws-usage-hero-unit' : 'ws-usage-inline-unit'}>{unit}</span>
      ) : null}
    </span>
  );

  if (differsFromRaw) {
    return (
      <Tooltip title={`原始值：${rawVal}${rawUnit ? ` ${rawUnit}` : ''}`}>
        {node}
      </Tooltip>
    );
  }
  return node;
}

function UsageProgressRing({
  label,
  percent,
  percentText,
  tone,
}: {
  label: string;
  percent: number;
  percentText: string;
  tone: UsageTone;
}) {
  const clamped = Math.max(0, Math.min(100, percent));
  return (
    <div className="ws-usage-ring-wrap" data-tone={tone}>
      <progress
        className="ws-usage-ring"
        value={clamped}
        max={100}
        aria-label={`${label}剩余比例`}
        aria-valuetext={`剩余 ${percentText}`}
        style={{ '--ring-value': clamped } as CSSProperties}
      />
      <div className="ws-usage-ring-center" aria-hidden="true">
        <span className="ws-usage-ring-pct tabular-nums">{percentText}</span>
        <span className="ws-usage-ring-sub">剩余</span>
      </div>
    </div>
  );
}

function UsageOverviewCard({
  item,
  showRaw,
}: {
  item: UsageItem;
  showRaw: boolean;
}) {
  const quantified = hasAmounts(item);
  const pct =
    item.remaining_percent !== null && item.remaining_percent !== undefined
      ? Number(item.remaining_percent)
      : null;
  const exhausted =
    pct !== null
    && item.remaining !== null
    && item.remaining !== undefined
    && Number(item.remaining) === 0;
  const low = !exhausted && pct !== null && pct <= 15;
  const pctText = formatPercentLabel(pct, item.remaining);
  const tone = resolveTone(item.key, pct, exhausted, !quantified);

  const statusTag = !quantified
    ? { color: 'default', label: '无套餐余量' }
    : exhausted
      ? { color: 'error', label: '已用尽' }
      : low
        ? { color: 'warning', label: '余量偏低' }
        : pct !== null
          ? { color: 'success', label: '使用中' }
          : null;

  return (
    <article className="ws-usage-overview-card" data-tone={tone}>
      <header className="ws-usage-overview-head">
        <div className="ws-usage-overview-title-wrap">
          <span className="ws-usage-kind-icon" data-tone={tone}>
            {kindIcon(item.key)}
          </span>
          <h4 className="ws-usage-overview-title">{item.name}</h4>
        </div>
        {statusTag && (
          <Tag color={statusTag.color} variant="filled" style={{ marginInlineEnd: 0 }}>
            {statusTag.label}
          </Tag>
        )}
      </header>

      {!quantified ? (
        <div className="ws-usage-overview-empty">
          <Text type="secondary" style={{ fontSize: 12.5 }}>
            当前套餐未包含实时{item.name}余量
          </Text>
        </div>
      ) : (
        <div className="ws-usage-overview-body">
          <div className="ws-usage-overview-metrics">
            <div>
              <span className="ws-usage-metric-label">
                {item.used_only ? '已用用量' : '可用余量'}
              </span>
              {renderQuantity(item, item.used_only ? 'used' : 'remaining', showRaw, true)}
            </div>
            {!item.used_only && (
              <div className="ws-usage-submetrics">
                <span>
                  <Text type="secondary">已用 </Text>
                  {renderQuantity(item, 'used', showRaw)}
                </span>
                <span className="ws-usage-dot" aria-hidden="true">·</span>
                <span>
                  <Text type="secondary">总量 </Text>
                  {renderQuantity(item, 'total', showRaw)}
                </span>
              </div>
            )}
          </div>

          {pct !== null && (
            <UsageProgressRing
              label={item.name}
              percent={pct}
              percentText={pctText}
              tone={tone}
            />
          )}
        </div>
      )}
    </article>
  );
}

function UsageDetailItem({
  item,
  groupKey,
  groupName,
  inherited,
  showRaw,
}: {
  item: UsageItem;
  groupKey?: string;
  groupName: string;
  inherited: { scope?: string; start_at?: string | null; end_at?: string | null; description?: string };
  showRaw: boolean;
}) {
  const children = item.children ?? [];
  const { resource, collapsed } = resolveResource(item);
  const resourceName = resource !== item && resource.name !== item.name ? resource.name : '';
  const showScope = item.scope && item.scope !== inherited.scope ? compactScope(item.scope, groupName) : '';
  const dateRange =
    (item.start_at || item.end_at)
    && (item.start_at !== inherited.start_at || item.end_at !== inherited.end_at)
      ? formatDateRange(item.start_at, item.end_at)
      : '';
  const showDesc = item.description && item.description !== inherited.description;

  const pct =
    resource.remaining_percent !== null && resource.remaining_percent !== undefined
      ? Number(resource.remaining_percent)
      : null;
  const exhausted =
    pct !== null
    && resource.remaining !== null
    && resource.remaining !== undefined
    && Number(resource.remaining) === 0;
  const pctText = formatPercentLabel(pct, resource.remaining);
  const barTone = resolveTone(groupKey, pct, exhausted, false);

  return (
    <article
      className="ws-usage-detail-card"
      data-exhausted={exhausted ? 'true' : undefined}
    >
      <header className="ws-usage-detail-head">
        <h5 className="ws-usage-detail-title" title={item.name}>
          {item.name}
        </h5>
        <div className="ws-usage-detail-badges">
          {exhausted ? (
            <Tag color="error" variant="filled" style={{ marginInlineEnd: 0 }}>
              已用尽
            </Tag>
          ) : pct !== null ? (
            <Tag
              color={pct <= 15 ? 'warning' : groupKey === 'voice' ? 'success' : 'blue'}
              variant="filled"
              className="tabular-nums"
              style={{ marginInlineEnd: 0 }}
            >
              余 {pctText}
            </Tag>
          ) : null}
        </div>
      </header>

      {hasAmounts(resource) && (
        <div className="ws-usage-detail-metrics">
          <div className="ws-usage-detail-nums">
            {!resource.used_only && (
              <span>
                <Text type="secondary">剩余 </Text>
                {renderQuantity(resource, 'remaining', showRaw)}
              </span>
            )}
            <span>
              <Text type="secondary">已用 </Text>
              {renderQuantity(resource, 'used', showRaw)}
            </span>
            {!resource.used_only && (
              <span>
                <Text type="secondary">总量 </Text>
                {renderQuantity(resource, 'total', showRaw)}
              </span>
            )}
          </div>

          {pct !== null && (
            <progress
              className="ws-usage-bar"
              data-tone={barTone}
              value={Math.max(0, Math.min(100, pct))}
              max={100}
              aria-label={`${item.name}剩余比例`}
              aria-valuetext={exhausted ? '已用尽 0%' : `剩余 ${pctText}`}
            />
          )}
        </div>
      )}

      {(dateRange || showScope || resourceName || showDesc) && (
        <footer className="ws-usage-detail-meta">
          {dateRange && (
            <span className="ws-usage-meta-pill tabular-nums">有效期 {dateRange}</span>
          )}
          {resourceName && <span className="ws-usage-meta-pill">{resourceName}</span>}
          {showScope && <span className="ws-usage-meta-pill">{showScope}</span>}
          {showDesc && (
            <Text type="secondary" style={{ fontSize: 12, flexBasis: '100%' }}>
              {item.description}
            </Text>
          )}
        </footer>
      )}

      {!collapsed && children.length > 0 && (
        <div className="ws-usage-children-list">
          {children.map((child, idx) => (
            <UsageDetailItem
              key={`${child.name}-${idx}`}
              item={child}
              groupKey={groupKey}
              groupName={groupName}
              inherited={{ ...inherited, ...item }}
              showRaw={showRaw}
            />
          ))}
        </div>
      )}
    </article>
  );
}

function UsageGroupSection({
  group,
  showRaw,
}: {
  group: UsageGroup;
  showRaw: boolean;
}) {
  const shared: { scope?: string; start_at?: string | null; end_at?: string | null } = {};
  const first = group.items[0];
  if (group.items.length > 0 && first) {
    if (first.scope && group.items.every((item) => item.scope === first.scope)) {
      shared.scope = first.scope;
    }
    if (
      group.items.length > 1
      && (first.start_at || first.end_at)
      && group.items.every(
        (item) => item.start_at === first.start_at && item.end_at === first.end_at,
      )
    ) {
      shared.start_at = first.start_at;
      shared.end_at = first.end_at;
    }
  }

  const sharedScopeLabel = compactScope(shared.scope, group.name);
  const sharedDates = formatDateRange(shared.start_at, shared.end_at);
  const exhaustedCount = group.items.filter((item) => {
    const { resource } = resolveResource(item);
    return (
      resource.remaining_percent !== null
      && resource.remaining_percent !== undefined
      && resource.remaining !== null
      && resource.remaining !== undefined
      && Number(resource.remaining) === 0
    );
  }).length;

  return (
    <section aria-label={group.name}>
      <details className="ws-coupon-disclosure" open>
        <summary className="ws-coupon-disclosure-summary">
          <span className="ws-coupon-disclosure-title">{group.name}</span>
          <Tag variant="filled" className="tabular-nums" style={{ marginInlineEnd: 0 }}>
            {group.items.length} 项
          </Tag>
          {exhaustedCount > 0 && (
            <Tag color="error" variant="filled" className="tabular-nums" style={{ marginInlineEnd: 0 }}>
              {exhaustedCount} 项已用尽
            </Tag>
          )}
          {(sharedScopeLabel || sharedDates) && (
            <span className="ws-coupon-disclosure-note tabular-nums">
              {[sharedScopeLabel, sharedDates ? `有效期 ${sharedDates}` : '']
                .filter(Boolean)
                .join(' · ')}
            </span>
          )}
        </summary>
        <div className="ws-coupon-disclosure-body">
          <div className="ws-usage-detail-grid">
            {group.items.map((item, idx) => (
              <UsageDetailItem
                key={`${item.name}-${idx}`}
                item={item}
                groupKey={group.key}
                groupName={group.name}
                inherited={shared}
                showRaw={showRaw}
              />
            ))}
          </div>
        </div>
      </details>
    </section>
  );
}

function PlanBanner({ planItems }: { planItems: UsageItem[] }) {
  if (planItems.length === 0) return null;
  const primary = planItems[0]!;
  const included = primary.children ?? [];
  const clauses = primary.description ? splitPlanClauses(primary.description) : [];
  const extraPlans = planItems.slice(1);

  return (
    <section className="ws-usage-plan-card" aria-label="当前套餐信息">
      <div className="ws-usage-plan-head">
        <div className="ws-usage-plan-title-row">
          <span className="ws-usage-plan-icon" aria-hidden="true">
            <IdcardOutlined />
          </span>
          <div className="ws-usage-plan-titles">
            <span className="ws-usage-plan-kicker">当前套餐</span>
            <strong className="ws-usage-plan-name">{primary.name}</strong>
          </div>
        </div>

        {included.length > 0 && (
          <div className="ws-usage-plan-chips">
            {included.map((child, idx) => {
              const isReserve = child.scope === '预约套餐';
              const hasTotal =
                child.unlimited
                || (child.total !== null && child.total !== undefined && child.total !== '');
              return (
                <Tag
                  key={`${child.name}-${idx}`}
                  color={isReserve ? 'warning' : 'blue'}
                  variant="filled"
                  className="tabular-nums"
                  style={{ marginInlineEnd: 0 }}
                >
                  {isReserve ? `预约：${child.name}` : child.name}
                  {hasTotal ? (
                    <>
                      {' '}
                      {child.unlimited
                        ? '不限量'
                        : `${child.display?.total?.value ?? child.total}${child.display?.total?.unit ?? child.unit ?? ''}`}
                    </>
                  ) : null}
                </Tag>
              );
            })}
          </div>
        )}
      </div>

      {(clauses.length > 0 || extraPlans.length > 0) && (
        <details className="ws-usage-plan-details">
          <summary className="ws-usage-plan-summary">
            查看套餐资费与规则说明
          </summary>
          <div className="ws-usage-plan-clauses">
            {clauses.map((clause, idx) => (
              <p key={idx} className="ws-usage-plan-clause">
                {clause}
              </p>
            ))}
            {extraPlans.map((plan, idx) => (
              <div key={`${plan.name}-${idx}`} className="ws-usage-plan-extra">
                <Text strong style={{ fontSize: 12.5 }}>{plan.name}</Text>
                {plan.description && (
                  <p className="ws-usage-plan-clause">{plan.description}</p>
                )}
              </div>
            ))}
          </div>
        </details>
      )}
    </section>
  );
}

export interface UsageTabProps {
  selectedAccount?: AccountPublic;
  usage: UsageResponse | null;
  loading: boolean;
  refreshingAccounts: boolean;
  errorMessage: string;
  errorCode: string;
}

export function UsageTab({
  selectedAccount,
  usage,
  loading,
  refreshingAccounts,
  errorMessage,
  errorCode,
}: UsageTabProps) {
  const [unitMode, setUnitMode] = useState<'display' | 'raw'>('display');
  const showRaw = unitMode === 'raw';

  const needsLogin = Boolean(
    selectedAccount
      && (LOGIN_REQUIRED_CODES.has(errorCode)
        || (!usage && selectedAccount.status === 'login_required')),
  );

  const planItems = useMemo(
    () =>
      (usage?.groups ?? [])
        .filter((group) => group.name === '套餐信息')
        .flatMap((group) => group.items),
    [usage],
  );

  const detailGroups = useMemo(
    () =>
      (usage?.groups ?? []).filter(
        (group) => group.name !== '其他资源' && group.name !== '套餐信息' && group.items.length > 0,
      ),
    [usage],
  );

  const overviewItems = useMemo(() => {
    const rank = (item: UsageItem) => {
      if (item.key !== 'flow') return FLOW_ORDER.length + 1;
      const idx = FLOW_ORDER.indexOf(item.name);
      return idx === -1 ? FLOW_ORDER.length : idx;
    };
    return [...(usage?.overview ?? [])].sort((a, b) => rank(a) - rank(b));
  }, [usage]);

  const supportsRawToggle = useMemo(
    () =>
      overviewItems.some(hasDisplayUnitDiff)
      || detailGroups.some((group) => group.items.some(hasDisplayUnitDiff)),
    [overviewItems, detailGroups],
  );

  const notes = usage?.notes ?? [];

  const syncText = loading
    ? usage
      ? '正在刷新，显示上次查询结果…'
      : '正在查询官方套餐余量…'
    : usage?.queried_at
      ? `北京时间 · 最近查询 ${formatBeijingTime(usage.queried_at, 'dateTimeSeconds')}`
      : errorMessage
        ? '查询未完成'
        : refreshingAccounts
          ? '正在读取共享账号…'
          : '尚未查询套餐余量';

  return (
    <Flex vertical gap={12}>
      <Flex align="center" justify="space-between" wrap gap={8}>
        <Space size={8} wrap>
          <Text strong className="tabular-nums">
            {selectedAccount?.phone_masked ?? '尚未选择账号'}
          </Text>
          {supportsRawToggle && (
            <Segmented
              size="small"
              aria-label="用量单位显示方式"
              value={unitMode}
              onChange={(value) => setUnitMode(value as 'display' | 'raw')}
              options={[
                { value: 'display', label: '换算单位' },
                { value: 'raw', label: '原始单位' },
              ]}
            />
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

      {loading && !usage ? (
        <div className="ws-usage-overview-grid">
          {[1, 2, 3].map((idx) => (
            <Card key={idx} size="small">
              <Skeleton active paragraph={{ rows: 2 }} />
            </Card>
          ))}
        </div>
      ) : overviewItems.length === 0 && detailGroups.length === 0 && planItems.length === 0 ? (
        <Card size="small">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              !selectedAccount
                ? refreshingAccounts
                  ? '正在读取共享账号…'
                  : '账号池为空，请先通过账号管理添加账号。'
                : errorMessage
                  ? '本次余量查询未完成，请点击“刷新信息”重试。'
                  : usage?.message || '官方暂未提供套餐余量。'
            }
          />
        </Card>
      ) : (
        <>
          <PlanBanner planItems={planItems} />

          {overviewItems.length > 0 && (
            <div className="ws-usage-overview-grid">
              {overviewItems.map((item, idx) => (
                <UsageOverviewCard
                  key={`${item.key ?? 'item'}-${item.name}-${idx}`}
                  item={item}
                  showRaw={showRaw}
                />
              ))}
            </div>
          )}

          {detailGroups.length > 0 && (
            <Flex vertical gap={10}>
              {detailGroups.map((group, idx) => (
                <UsageGroupSection
                  key={`${group.key ?? 'group'}-${group.name}-${idx}`}
                  group={group}
                  showRaw={showRaw}
                />
              ))}
            </Flex>
          )}
        </>
      )}

      {notes.length > 0 && (
        <Collapse
          size="small"
          items={[
            {
              key: 'notes',
              label: `官方说明（${notes.length}）`,
              children: (
                <ul style={{ margin: 0, paddingInlineStart: 18 }}>
                  {notes.map((note, idx) => (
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
    </Flex>
  );
}
