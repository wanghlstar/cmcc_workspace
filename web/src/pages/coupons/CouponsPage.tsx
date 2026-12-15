import { ReloadOutlined, SearchOutlined } from '@ant-design/icons';
import {
  Alert,
  App,
  Button,
  Card,
  Collapse,
  Descriptions,
  Empty,
  Flex,
  Input,
  Modal,
  Segmented,
  Select,
  Skeleton,
  Space,
  Tag,
  Typography,
} from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchCouponNotices,
  fetchCouponPending,
  fetchCouponsAccounts,
  fetchCouponsList,
  fetchCouponSmsWebhook,
} from '../../api/coupons';
import type {
  CouponItem,
  CouponNoticesResponse,
  CouponSmsWebhookConfig,
  PendingCouponOrder,
} from '../../api/coupons';
import type { AccountPublic, CouponReminderAccount } from '../../api/types';
import { AccountRail } from '../../components/AccountRail';
import { formatBeijingTime } from '../../core/format';
import { ApiError } from '../../core/http';
import { WORKSPACE_EVENTS, openAccountManager, subscribeWindowEvents } from '../../core/events';
import { useRefreshQueue } from '../../shell/hooks/useRefreshQueue';
import { WorkspaceShell } from '../../shell/WorkspaceShell';
import { CATEGORIES, LOGIN_REQUIRED_CODES } from './couponConstants';
import {
  CouponSection,
  amountText,
  buildCouponView,
  cleanCouponMultiline,
  cleanCouponText,
} from './CouponSection';
import type { CouponViewModel } from './CouponSection';
import { CouponAutoPanel } from './CouponAutoPanel';
import { CouponUseModal } from './CouponUseModal';
import type { CouponModalMode } from './CouponUseModal';
import { CouponProgressConsole } from './CouponProgressConsole';
import type { CouponProgressEvent, CouponProgressNotice } from './couponFlowHelpers';

const { Paragraph, Text, Title } = Typography;

const SORT_OPTIONS = [
  { value: 'default', label: '综合排序' },
  { value: 'expiring', label: '即将过期优先' },
  { value: 'recent', label: '最近领取' },
  { value: 'oldest', label: '最早领取' },
];

export function CouponsPage() {
  const { message } = App.useApp();
  const [accounts, setAccounts] = useState<AccountPublic[]>([]);
  const [reminderCounts, setReminderCounts] = useState<Record<string, CouponReminderAccount>>({});
  const [loginId, setLoginId] = useState('');
  const [couponState, setCouponState] = useState<'available' | 'history'>('available');
  const [sort, setSort] = useState('default');
  const [availableSort, setAvailableSort] = useState('default');
  const [category, setCategory] = useState<'all' | 'fee' | 'flow' | 'other'>('all');
  const [onlyActionable, setOnlyActionable] = useState(false);
  const [search, setSearch] = useState('');

  const [items, setItems] = useState<CouponItem[]>([]);
  const [pendingOrders, setPendingOrders] = useState<PendingCouponOrder[]>([]);
  const [page, setPage] = useState(0);
  const [total, setTotal] = useState<number | null>(null);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [queryFailed, setQueryFailed] = useState(false);
  const [reloginNeeded, setReloginNeeded] = useState(false);
  const [feedback, setFeedback] = useState('');
  const [syncText, setSyncText] = useState('选择账号后查询卡券。');
  const [notices, setNotices] = useState<CouponNoticesResponse | null>(null);
  const [smsHookOpen, setSmsHookOpen] = useState(false);
  const [autoOpen, setAutoOpen] = useState(false);
  const [smsHook, setSmsHook] = useState<CouponSmsWebhookConfig | null>(null);
  const [smsHookError, setSmsHookError] = useState('');
  const [smsHookLoading, setSmsHookLoading] = useState(false);
  const [progressEvents, setProgressEvents] = useState<CouponProgressEvent[]>([]);
  const [progressTitle, setProgressTitle] = useState('卡券自动兑换进度');

  const [detailItem, setDetailItem] = useState<CouponItem | null>(null);
  const [modalMode, setModalMode] = useState<CouponModalMode | null>(null);

  const loginIdRef = useRef(loginId);
  loginIdRef.current = loginId;
  const accountsRef = useRef(accounts);
  accountsRef.current = accounts;
  const stateRef = useRef(couponState);
  stateRef.current = couponState;
  const sortRef = useRef(sort);
  sortRef.current = sort;
  const mountedRef = useRef(true);
  const requestVersionRef = useRef(0);
  const reminderGenRef = useRef(0);
  const reminderQueriesRef = useRef(
    new Map<string, { revision?: number; loading: boolean }>(),
  );
  const pendingTimerRef = useRef<number | null>(null);
  const modalOpenRef = useRef(false);
  modalOpenRef.current = modalMode !== null;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestVersionRef.current += 1;
      reminderGenRef.current += 1;
      if (pendingTimerRef.current !== null) {
        window.clearTimeout(pendingTimerRef.current);
        pendingTimerRef.current = null;
      }
    };
  }, []);

  const applyAccount = useCallback((acc: AccountPublic | undefined, accountId: string): boolean => {
    if (!acc || acc.id !== accountId) return true;
    const current = accountsRef.current.find((item) => item.id === accountId);
    if (
      current
      && ((acc.credential_revision ?? 0) < (current.credential_revision ?? 0)
        || (acc.credential_revision === current.credential_revision
          && Number(acc.checked_at ?? 0) < Number(current.checked_at ?? 0)))
    ) {
      return false;
    }
    setAccounts((prev) => {
      const idx = prev.findIndex((item) => item.id === accountId);
      if (idx === -1) return prev;
      const item = prev[idx]!;
      if (
        (acc.credential_revision ?? 0) < (item.credential_revision ?? 0)
        || (acc.credential_revision === item.credential_revision
          && Number(acc.checked_at ?? 0) < Number(item.checked_at ?? 0))
      ) {
        return prev;
      }
      if (
        item.credential_revision === acc.credential_revision
        && item.status === acc.status
        && item.checked_at === acc.checked_at
        && item.message === acc.message
        && item.name === acc.name
        && item.phone_masked === acc.phone_masked
        && item.logged_in === acc.logged_in
      ) {
        return prev;
      }
      const next = prev.slice();
      next[idx] = acc;
      return next;
    });
    return true;
  }, []);

  const updateReminder = useCallback(
    (accountId: string, reminder?: CouponReminderAccount) => {
      if (!reminder) return;
      setReminderCounts((prev) => ({ ...prev, [accountId]: reminder }));
      window.dispatchEvent(new CustomEvent(WORKSPACE_EVENTS.couponRemindersChanged));
    },
    [],
  );

  const schedulePendingExpiry = useCallback((orders: PendingCouponOrder[], accountId: string, ver: number) => {
    if (pendingTimerRef.current !== null) {
      window.clearTimeout(pendingTimerRef.current);
      pendingTimerRef.current = null;
    }
    if (!mountedRef.current || ver !== requestVersionRef.current) return;
    const now = Date.now();
    const stamped = orders.map((order) => ({
      ...order,
      _deadline:
        order._deadline !== undefined
          ? order._deadline
          : typeof order.expires_in === 'number'
            ? now + order.expires_in * 1000
            : null,
    }));
    setPendingOrders(stamped);
    const deadlines = stamped
      .map((o) => o._deadline)
      .filter((d): d is number => typeof d === 'number');
    if (deadlines.length === 0) return;
    const delay = Math.max(0, Math.ceil(Math.min(...deadlines) - now));
    pendingTimerRef.current = window.setTimeout(async () => {
      pendingTimerRef.current = null;
      if (!mountedRef.current || accountId !== loginIdRef.current || ver !== requestVersionRef.current) return;
      const alive = stamped.filter((o) => o._deadline == null || o._deadline > Date.now());
      schedulePendingExpiry(alive, accountId, ver);
      try {
        const res = await fetchCouponPending(accountId);
        if (mountedRef.current && accountId === loginIdRef.current && ver === requestVersionRef.current) {
          schedulePendingExpiry(res.pending_orders, accountId, ver);
        }
      } catch {
        // Local expiry already applied
      }
    }, delay);
  }, []);

  const loadNotices = useCallback(async (ver: number) => {
    try {
      const res = await fetchCouponNotices();
      if (!mountedRef.current || ver !== requestVersionRef.current) return;
      setNotices(res);
    } catch {
      // Ignore secondary notice errors
    }
  }, []);

  const handleCouponProgress = useCallback((event: CouponProgressNotice) => {
    setProgressTitle(event.title || '卡券自动兑换进度');
    setProgressEvents((prev) => event.reset ? [event] : [...prev, event].slice(-24));
  }, []);

  const openSmsHook = useCallback(async () => {
    setSmsHookOpen(true);
    setSmsHookLoading(true);
    setSmsHookError('');
    try {
      setSmsHook(await fetchCouponSmsWebhook());
    } catch (error) {
      setSmsHookError(error instanceof Error ? error.message : '短信 Webhook 配置读取失败。');
    } finally {
      setSmsHookLoading(false);
    }
  }, []);

  const loadCards = useCallback(
    async (
      targetId: string,
      opts: { more?: boolean; nextState?: 'available' | 'history'; nextSort?: string; nextPage?: number } = {},
    ) => {
      if (!mountedRef.current) return;
      const more = opts.more ?? false;
      const activeState = opts.nextState ?? stateRef.current;
      const activeSort = opts.nextSort ?? sortRef.current;
      const nextPage = opts.nextPage ?? (more ? page + 1 : 1);
      const selected = accountsRef.current.find((a) => a.id === targetId);
      const ver = ++requestVersionRef.current;
      if (!more) {
        setItems([]);
        schedulePendingExpiry([], targetId, ver);
        setPage(0);
        setTotal(null);
        setHasMore(false);
        setQueryFailed(false);
        setReloginNeeded(false);
        setFeedback('');
        setNotices(null);
      }
      if (!selected) {
        setLoading(false);
        setSyncText('请选择账号后查询卡券。');
        return;
      }
      setLoading(true);
      setSyncText(more ? '正在加载更多卡券…' : '正在查询卡券，请稍候…');
      try {
        if (!more) {
          const pend = await fetchCouponPending(targetId);
          if (!mountedRef.current || ver !== requestVersionRef.current) return;
          applyAccount(pend.account, targetId);
          schedulePendingExpiry(pend.pending_orders, targetId, ver);
        }
        const result = await fetchCouponsList({
          loginId: targetId,
          state: activeState,
          page: nextPage,
          sort: activeSort,
        });
        if (!mountedRef.current || ver !== requestVersionRef.current) return;
        applyAccount(result.account, targetId);
        if (activeState === 'available') {
          reminderQueriesRef.current.set(selected.id, {
            revision: selected.credential_revision,
            loading: false,
          });
        }
        updateReminder(selected.id, result.reminder);
        setItems((prev) => (more ? [...prev, ...result.items] : result.items));
        schedulePendingExpiry(result.pending_orders ?? [], targetId, ver);
        setPage(result.page);
        setTotal(result.total);
        setHasMore(result.has_more);
        setQueryFailed(false);
        setReloginNeeded(false);
        setNotices(null);
        setSyncText(`北京时间 · 最近查询 ${formatBeijingTime(Date.now(), 'dateTimeMinutes')}`);
      } catch (error) {
        if (!mountedRef.current || ver !== requestVersionRef.current) return;
        if (error instanceof ApiError) {
          const applied = applyAccount(
            error.data.account as AccountPublic | undefined,
            targetId,
          );
          if (applied && LOGIN_REQUIRED_CODES.has(error.code) && !modalOpenRef.current) {
            setReloginNeeded(true);
          }
        }
        setQueryFailed(true);
        setFeedback(error instanceof Error ? error.message : '查询失败。');
        if (!more) setSyncText('查询未完成，点击“刷新卡券”重试。');
        void loadNotices(ver);
      } finally {
        if (mountedRef.current && ver === requestVersionRef.current) setLoading(false);
      }
    },
    [applyAccount, loadNotices, page, schedulePendingExpiry, updateReminder],
  );

  const probeOtherReminders = useCallback(
    async (list: AccountPublic[], activeId: string, force: boolean) => {
      if (!mountedRef.current) return;
      const gen = ++reminderGenRef.current;
      const known = new Set(list.map((a) => a.id));
      for (const id of reminderQueriesRef.current.keys()) {
        if (!known.has(id)) reminderQueriesRef.current.delete(id);
      }
      const queue = list.filter((a) => {
        if (a.status !== 'active') return false;
        if (stateRef.current === 'available' && a.id === activeId) return false;
        const rec = reminderQueriesRef.current.get(a.id);
        return force || !rec || rec.loading || rec.revision !== a.credential_revision;
      });
      await Promise.all(
        Array.from({ length: Math.min(3, queue.length) }, async () => {
          while (mountedRef.current && gen === reminderGenRef.current && queue.length > 0) {
            const acc = queue.shift();
            if (!acc) continue;
            const rec = { revision: acc.credential_revision, loading: true };
            reminderQueriesRef.current.set(acc.id, rec);
            try {
              const res = await fetchCouponsList({
                loginId: acc.id,
                state: 'available',
                page: 1,
                sort: 'default',
              });
              if (
                !mountedRef.current
                || gen !== reminderGenRef.current
                || reminderQueriesRef.current.get(acc.id) !== rec
              ) {
                continue;
              }
              if (applyAccount(res.account, acc.id)) {
                updateReminder(acc.id, res.reminder);
              }
            } catch {
              // Keep last confirmed reminder
            } finally {
              rec.loading = false;
            }
          }
        }),
      );
    },
    [applyAccount, updateReminder],
  );

  const refresh = useRefreshQueue<boolean>(async (forceReminders = false) => {
    try {
      const res = await fetchCouponsAccounts();
      if (!mountedRef.current) return;
      accountsRef.current = res.accounts;
      setAccounts(res.accounts);
      setReminderCounts(res.reminders?.accounts ?? {});
      const prev = loginIdRef.current;
      const next = res.accounts.some((a) => a.id === prev)
        ? prev
        : res.accounts.find((a) => a.status === 'active')?.id ?? res.accounts[0]?.id ?? '';
      if (next !== prev) setModalMode(null);
      loginIdRef.current = next;
      setLoginId(next);
      void probeOtherReminders(res.accounts, next, forceReminders);
      await loadCards(next);
    } catch (error) {
      if (mountedRef.current) {
        setFeedback(error instanceof Error ? error.message : '账号读取失败，请刷新重试。');
      }
    }
  });

  useEffect(() => {
    void refresh(false);
    return subscribeWindowEvents([WORKSPACE_EVENTS.accountsChanged], () => {
      void refresh(false);
    });
  }, [refresh]);

  const handleSelectAccount = (id: string) => {
    if (id !== loginIdRef.current) setModalMode(null);
    loginIdRef.current = id;
    setLoginId(id);
    void loadCards(id);
  };

  const handleStateChange = (next: 'available' | 'history') => {
    if (next === couponState) return;
    setCouponState(next);
    stateRef.current = next;
    if (next === 'history') setOnlyActionable(false);
    const nextSort = next === 'history' ? 'default' : availableSort;
    setSort(nextSort);
    sortRef.current = nextSort;
    void loadCards(loginIdRef.current, { nextState: next, nextSort, nextPage: 1 });
  };

  const handleSortChange = (nextSort: string) => {
    setAvailableSort(nextSort);
    setSort(nextSort);
    sortRef.current = nextSort;
    void loadCards(loginIdRef.current, { nextSort, nextPage: 1 });
  };

  const handleModalClose = useCallback(
    (refreshNeeded: boolean) => {
      setModalMode(null);
      if (refreshNeeded) void loadCards(loginIdRef.current);
    },
    [loadCards],
  );

  const handleModalSuccessToast = useCallback(
    (prefix: string, msg: string) => {
      message.success(`${prefix} · ${msg}`);
    },
    [message],
  );

  const handleOrderClosed = useCallback((orderId: string) => {
    setPendingOrders((prev) =>
      prev.some((o) => o.order_id === orderId)
        ? prev.filter((o) => o.order_id !== orderId)
        : prev,
    );
  }, []);

  const handleOrderStatusUpdated = useCallback((orderId: string, statusMessage: string) => {
    setPendingOrders((prev) => {
      let changed = false;
      const next = prev.map((o) => {
        if (o.order_id !== orderId || o.status_message === statusMessage) return o;
        changed = true;
        return { ...o, status_message: statusMessage };
      });
      return changed ? next : prev;
    });
  }, []);

  const handleCouponAction = useCallback((view: CouponViewModel) => {
    if (view.pending) setModalMode({ kind: 'payment', order: view.pending, item: view.item });
    else if (view.lockedFee) setModalMode({ kind: 'locked', item: view.item });
    else if (view.useLabel) setModalMode({ kind: 'use', item: view.item });
    else setDetailItem(view.item);
  }, []);

  const selectedAccount = accounts.find((a) => a.id === loginId);

  const nowMs = useMemo(() => Date.now(), [items, couponState, pendingOrders]);

  const allViews = useMemo(
    () => items.map((item) => buildCouponView(item, couponState, pendingOrders, nowMs)),
    [items, couponState, pendingOrders, nowMs],
  );

  const summaryCounts = useMemo(() => {
    const counts = { fee: 0, flow: 0, other: 0, actionable: 0 };
    for (const view of allViews) {
      const key = view.item.category;
      if (key === 'fee') counts.fee += 1;
      else if (key === 'flow') counts.flow += 1;
      else counts.other += 1;
      if (view.isActionable) counts.actionable += 1;
    }
    return counts;
  }, [allViews]);

  const shownViews = useMemo(() => {
    const needle = search.trim().toLocaleLowerCase();
    return allViews.filter((view) => {
      const catKey =
        view.item.category === 'fee' || view.item.category === 'flow'
          ? view.item.category
          : 'other';
      if (category !== 'all' && catKey !== category) return false;
      if (onlyActionable && !view.isActionable) return false;
      if (!needle) return true;
      const haystack = `${view.name} ${view.description} ${view.source} ${view.amount}${view.unit}`.toLocaleLowerCase();
      return haystack.includes(needle);
    });
  }, [allViews, category, onlyActionable, search]);

  const grouped = useMemo(() => {
    const buckets: Record<'fee' | 'flow' | 'other', CouponViewModel[]> = {
      fee: [],
      flow: [],
      other: [],
    };
    for (const view of shownViews) {
      const key =
        view.item.category === 'fee' || view.item.category === 'flow'
          ? view.item.category
          : 'other';
      buckets[key].push(view);
    }
    return buckets;
  }, [shownViews]);

  const isFiltered = Boolean(search.trim()) || category !== 'all' || onlyActionable;

  const detailView = useMemo(
    () => (detailItem ? buildCouponView(detailItem, couponState, pendingOrders, nowMs) : null),
    [detailItem, couponState, pendingOrders, nowMs],
  );

  const railItems = useMemo(
    () =>
      accounts.map((a) => ({
        id: a.id,
        name: a.name || a.phone_masked,
        phoneMasked: a.phone_masked,
        status: a.status,
        badgeCount: reminderCounts[a.id]?.count || 0,
        badgeTone: 'default' as const,
      })),
    [accounts, reminderCounts],
  );

  const resetFilters = () => {
    setCategory('all');
    setOnlyActionable(false);
    setSearch('');
  };

  const showActionableToggle =
    couponState === 'available'
    && summaryCounts.actionable > 0
    && summaryCounts.actionable < allViews.length;

  return (
    <WorkspaceShell title="我的卡券">
      <Flex vertical gap={16}>
        <Flex align="center" justify="space-between" wrap gap={12}>
          <div>
            <Title level={4} style={{ margin: 0 }}>
              我的卡券
            </Title>
            <Text type="secondary">
              {selectedAccount
                ? `${selectedAccount.name || selectedAccount.phone_masked} · ${selectedAccount.phone_masked}`
                : '选择账号查询话费券、流量券及待支付订单'}
            </Text>
          </div>
          <Space>
            <Button onClick={() => void openSmsHook()}>
              短信自动接收
            </Button>
            <Button onClick={() => setAutoOpen(true)}>自动兑换</Button>
            <Button
              icon={<ReloadOutlined />}
              loading={loading}
              onClick={() => void refresh(true)}
            >
              刷新卡券
            </Button>
          </Space>
        </Flex>

        {feedback && (
          <Alert
            type="error"
            showIcon
            title={feedback}
            action={
              reloginNeeded && loginId ? (
                <Button
                  size="small"
                  type="primary"
                  onClick={() => openAccountManager({ reloginId: loginId })}
                >
                  恢复登录
                </Button>
              ) : undefined
            }
          />
        )}

        {queryFailed && notices && (notices.notices.length > 0 || notices.message) && (
          <Collapse
            size="small"
            items={[
              {
                key: 'notices',
                label: `官方公告${notices.checked_at ? ` · 同步于 ${formatBeijingTime(notices.checked_at * 1000, 'dateTimeMinutes')}` : ''}`,
                children: (
                  <Flex vertical gap={8}>
                    {notices.message && <Text type="secondary">{notices.message}</Text>}
                    {notices.notices.map((n, idx) => (
                      <div key={idx}>
                        <Text strong>{n.title}</Text>
                        <Paragraph type="secondary" style={{ marginBottom: 4, fontSize: 12 }}>
                          {n.content}
                        </Paragraph>
                      </div>
                    ))}
                  </Flex>
                ),
              },
            ]}
          />
        )}

        <div className="ws-account-layout">
          <AccountRail
            items={railItems}
            selectedId={loginId}
            onSelect={handleSelectAccount}
            emptyText="请先通过账号管理登录"
          />

          <Flex vertical gap={12} style={{ minWidth: 0 }}>
            {pendingOrders.length > 0 && (
              <Card size="small" title={`待支付 / 核对订单 (${pendingOrders.length})`}>
                <Flex vertical gap={8}>
                  {pendingOrders.map((order) => (
                    <Flex
                      key={order.order_id}
                      align="center"
                      justify="space-between"
                      wrap
                      gap={8}
                      style={{
                        padding: '8px 10px',
                        borderRadius: 6,
                        background: 'var(--theme-raised)',
                      }}
                    >
                      <Flex vertical gap={2}>
                        <Text strong>{cleanCouponText(order.coupon_name) || '充值订单'}</Text>
                        <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums">
                          订单 {order.order_id}
                          {order.amount ? ` · 实付 ¥${order.amount}` : ''}
                          {order.status_message ? ` · ${order.status_message}` : ''}
                        </Text>
                      </Flex>
                      <Button
                        size="small"
                        type="primary"
                        onClick={() =>
                          setModalMode({
                            kind: 'payment',
                            order,
                            item: items.find((i) => i.id === order.coupon_id),
                          })
                        }
                      >
                        {order.status_message ? '核对订单' : '继续支付'}
                      </Button>
                    </Flex>
                  ))}
                </Flex>
              </Card>
            )}

            <Card size="small">
              <Flex vertical gap={10}>
                <div className="ws-coupon-toolbar-row">
                  <div className="ws-coupon-toolbar-controls">
                    <Segmented
                      size="small"
                      value={couponState}
                      onChange={(v) => handleStateChange(v as 'available' | 'history')}
                      options={[
                        { value: 'available', label: '可使用' },
                        { value: 'history', label: '卡券历史' },
                      ]}
                    />
                    <Select
                      size="small"
                      aria-label="卡券排序"
                      style={{ minWidth: 132 }}
                      disabled={couponState === 'history'}
                      value={sort}
                      onChange={handleSortChange}
                      options={SORT_OPTIONS}
                    />
                    <Input
                      size="small"
                      allowClear
                      aria-label="搜索卡券名称、说明或来源"
                      prefix={<SearchOutlined />}
                      placeholder="搜索名称、说明或来源"
                      className="ws-coupon-search-input"
                      value={search}
                      onChange={(event) => setSearch(event.target.value)}
                    />
                  </div>
                  <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums ws-nowrap">
                    {items.length > 0
                      ? isFiltered
                        ? `匹配 ${shownViews.length} / ${items.length}${total !== null && total !== items.length ? `（共 ${total}）` : ''} 张`
                        : `已加载 ${items.length}${total !== null ? ` / ${total}` : ''} 张`
                      : syncText}
                  </Text>
                </div>

                {items.length > 0 && (
                  <div className="ws-coupon-filter-bar" role="group" aria-label="按卡券分类筛选">
                    {(
                      [
                        { key: 'all', label: '全部', count: allViews.length },
                        { key: 'fee', label: CATEGORIES.fee, count: summaryCounts.fee },
                        { key: 'flow', label: CATEGORIES.flow, count: summaryCounts.flow },
                        { key: 'other', label: CATEGORIES.other, count: summaryCounts.other },
                      ] as const
                    ).map((chip) => {
                      const active = category === chip.key;
                      return (
                        <button
                          key={chip.key}
                          type="button"
                          className="ws-coupon-filter-pill"
                          data-active={active ? 'true' : undefined}
                          data-empty={chip.key !== 'all' && chip.count === 0 ? 'true' : undefined}
                          aria-pressed={active}
                          onClick={() => setCategory(chip.key)}
                        >
                          <span>{chip.label}</span>
                          <span className="ws-coupon-filter-count tabular-nums">{chip.count}</span>
                        </button>
                      );
                    })}

                    {showActionableToggle && (
                      <button
                        type="button"
                        className="ws-coupon-filter-pill ws-coupon-filter-pill-actionable"
                        data-active={onlyActionable ? 'true' : undefined}
                        aria-pressed={onlyActionable}
                        onClick={() => setOnlyActionable((prev) => !prev)}
                      >
                        <span>仅看可直接用</span>
                        <span className="ws-coupon-filter-count tabular-nums">
                          {summaryCounts.actionable}
                        </span>
                      </button>
                    )}
                  </div>
                )}
              </Flex>
            </Card>

            {loading && items.length === 0 ? (
              <Card size="small" aria-label="正在查询该账号卡券">
                <Flex vertical gap={14}>
                  <Skeleton active title={{ width: '28%' }} paragraph={{ rows: 2 }} />
                  <Skeleton active title={{ width: '36%' }} paragraph={{ rows: 2 }} />
                </Flex>
              </Card>
            ) : shownViews.length === 0 ? (
              <Card size="small">
                <Empty
                  image={Empty.PRESENTED_IMAGE_SIMPLE}
                  description={
                    !selectedAccount
                      ? '请先通过账号管理登录账号。'
                      : selectedAccount.status !== 'active'
                        ? '此账号暂不可用，请恢复登录。'
                        : queryFailed
                          ? '本次查询未完成，请点击“刷新卡券”重试。'
                          : isFiltered
                            ? '当前筛选条件下暂无匹配的卡券。'
                            : couponState === 'available'
                              ? '此账号暂无可用卡券。'
                              : '此账号暂无卡券历史。'
                  }
                >
                  {isFiltered && items.length > 0 && (
                    <Button size="small" onClick={resetFilters}>
                      重置筛选
                    </Button>
                  )}
                </Empty>
              </Card>
            ) : (
              <Flex vertical gap={12}>
                {(['fee', 'flow', 'other'] as const).map((key) => {
                  const list = grouped[key];
                  if (category !== 'all' && category !== key) return null;
                  if (list.length === 0) return null;
                  return (
                    <CouponSection
                      key={key}
                      categoryKey={key}
                      views={list}
                      collapsible={key === 'other' && category === 'all'}
                      onAction={handleCouponAction}
                      onDetail={setDetailItem}
                    />
                  );
                })}
              </Flex>
            )}

            {hasMore && (
              <Flex justify="center">
                <Button
                  loading={loading}
                  onClick={() => void loadCards(loginIdRef.current, { more: true })}
                >
                  加载更多
                </Button>
              </Flex>
            )}

            <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums">
              {syncText}
            </Text>
          </Flex>
        </div>
      </Flex>

      <Modal
        open={detailItem !== null}
        title={detailView?.name || '卡券详情'}
        footer={
          <Space>
            <Button onClick={() => setDetailItem(null)}>关闭</Button>
            {detailView?.useLabel && (
              <Button
                type="primary"
                onClick={() => {
                  const current = detailView;
                  setDetailItem(null);
                  handleCouponAction(current);
                }}
              >
                {detailView.useLabel}
              </Button>
            )}
          </Space>
        }
        onCancel={() => setDetailItem(null)}
        destroyOnHidden
      >
        {detailItem && detailView && (
          <Flex vertical gap={12}>
            <Descriptions size="small" column={1} bordered>
              <Descriptions.Item label="分类">
                {CATEGORIES[detailItem.category] || '其他卡券'}
              </Descriptions.Item>
              <Descriptions.Item label="面额">{amountText(detailItem)}</Descriptions.Item>
              <Descriptions.Item label="状态">
                <Tag color={detailView.statusColor} variant="filled" style={{ marginInlineEnd: 0 }}>
                  {detailView.statusLabel}
                </Tag>
              </Descriptions.Item>
              <Descriptions.Item label="所属账号">
                {selectedAccount?.phone_masked || '—'}
              </Descriptions.Item>
              <Descriptions.Item label="来源">{detailView.source || '—'}</Descriptions.Item>
              <Descriptions.Item label="有效期至">
                <span className="tabular-nums">
                  {detailView.expiry.formatted}
                  {detailView.expiry.relativeLabel ? ` · ${detailView.expiry.relativeLabel}` : ''}
                </span>
              </Descriptions.Item>
            </Descriptions>
            <div className="ws-coupon-detail-box">
              <Text type="secondary" style={{ fontSize: 12, display: 'block', marginBottom: 4 }}>
                使用说明
              </Text>
              <Paragraph style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
                {cleanCouponMultiline(detailItem.description)
                  || '官方暂未提供详细使用说明，请在中国移动 APP 中查看。'}
              </Paragraph>
            </div>
          </Flex>
        )}
      </Modal>

      <Modal
        open={smsHookOpen}
        title="短信自动接收"
        width={640}
        footer={<Button onClick={() => setSmsHookOpen(false)}>关闭</Button>}
        onCancel={() => setSmsHookOpen(false)}
        destroyOnHidden
      >
        {smsHookLoading ? (
          <Text type="secondary">正在读取 Webhook 配置…</Text>
        ) : smsHookError ? (
          <Alert type="error" showIcon title={smsHookError} />
        ) : smsHook && (
          <Flex vertical gap={12}>
            <Alert
              type="info"
              showIcon
              title="用券窗口打开并点击“获取验证码”后，短信转发程序把验证码 POST 到下面地址，工作台会自动填入并提交。"
            />
            <div>
              <Text strong>Webhook 地址</Text>
              <Paragraph copyable style={{ marginBottom: 0, wordBreak: 'break-all' }}>
                {smsHook.url}
              </Paragraph>
            </div>
            <div>
              <Text strong>请求头</Text>
              <Paragraph copyable style={{ marginBottom: 0, wordBreak: 'break-all' }}>
                {smsHook.header}
              </Paragraph>
            </div>
            <div>
              <Text strong>请求体示例</Text>
              <Paragraph copyable style={{ marginBottom: 0, whiteSpace: 'pre-wrap' }}>
                {JSON.stringify(smsHook.sample, null, 2)}
              </Paragraph>
            </div>
            <Text type="secondary" style={{ fontSize: 12 }}>
              {smsHook.note} 也支持内容字段 text；短信里的验证码须是唯一的 6 位数字。
            </Text>
            <Text type="secondary" style={{ fontSize: 12 }}>
              SmsForwarder 可用自定义请求体，把短信内容变量放进 text 字段，并在请求头加 Authorization。
            </Text>
          </Flex>
        )}
      </Modal>

      <CouponAutoPanel open={autoOpen} accounts={accounts} onClose={() => setAutoOpen(false)} />

      <CouponUseModal
        mode={modalMode}
        loginId={loginId}
        account={selectedAccount}
        onClose={handleModalClose}
        onSuccessToast={handleModalSuccessToast}
        onApplyAccount={applyAccount}
        onOrderClosed={handleOrderClosed}
        onOrderStatusUpdated={handleOrderStatusUpdated}
        onProgress={handleCouponProgress}
      />

      <CouponProgressConsole
        title={progressTitle}
        events={progressEvents}
        onClose={() => setProgressEvents([])}
      />
    </WorkspaceShell>
  );
}
