import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WorkspaceProviders } from '../core/providers';
import { CouponsPage } from '../pages/coupons/CouponsPage';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function commonShellMocks(url: string): Response | null {
  if (url === '/api/csrf') return jsonResponse({ token: 'csrf-coupon-render' });
  if (url === '/api/features') {
    return jsonResponse({
      features: [{ id: 'coupons', title: '我的卡券', path: '/coupons', enabled: true }],
    });
  }
  if (url === '/api/navigation/issues') return jsonResponse({ counts: {} });
  if (url === '/api/network') return jsonResponse({ endpoints: [], access_mode: 'local' });
  if (url === '/api/updates') return jsonResponse({ status: 'up_to_date', current_version: '2.1.0' });
  return null;
}

function installCouponsMeta(): void {
  const existing = document.querySelector('meta[name="workspace-page-context"]');
  if (existing) existing.remove();
  const meta = document.createElement('meta');
  meta.name = 'workspace-page-context';
  meta.content = JSON.stringify({
    routeKey: 'coupons',
    workspace: 'coupons',
    feature: 'coupons',
    spaRoutes: ['coupons'],
  });
  document.head.appendChild(meta);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('CouponsPage rendering optimization', () => {
  it('renders ticket cards for fee coupons, compact cards with visible descriptions for other coupons, hides empty source noise, detects expired items, and supports search & quick filters', async () => {
    installCouponsMeta();
    const now = Date.now();
    const plusDays = (days: number) => new Date(now + days * 86_400_000).toISOString();
    const minusDays = (days: number) => new Date(now - days * 86_400_000).toISOString();

    const otherItems = Array.from({ length: 14 }, (_, idx) => ({
      id: `other-${idx + 1}`,
      name: idx === 0 ? '【抢】5GB好礼\t' : idx === 1 ? '签到有礼活动邀请' : `【福利】${idx + 1}GB通用流量 `,
      category: 'other',
      amount: '',
      unit: '',
      description:
        idx === 0
          ? '享5GB流量+短剧体验包（2元/月，可退）'
          : idx === 1
            ? '月领15GB，再抽至高200元\r\n'
            : `享${idx + 1}GB流量+云盘空间包(10元/月,可退)`,
      expires_at: idx === 0 ? minusDays(1) : plusDays(idx + 2),
      source: idx === 1 ? '签到即领' : '',
      status: 'available',
      use_kind: '',
      worth_recharging: false,
    }));

    const items = [
      {
        id: 'fee-worth',
        name: '9元话费加赠券',
        category: 'fee',
        amount: '9',
        unit: '元',
        description: '充30元及以上可用',
        expires_at: plusDays(4),
        source: '灵犀充值券',
        status: 'available',
        use_kind: 'recharge',
        worth_recharging: true,
      },
      {
        id: 'fee-exchange',
        name: '2元话费兑换券',
        category: 'fee',
        amount: '2',
        unit: '元',
        description: '限客户端内兑换使用',
        expires_at: plusDays(20),
        source: '签到有礼',
        status: 'available',
        use_kind: 'exchange',
        worth_recharging: false,
      },
      {
        id: 'fee-gift',
        name: '充20元额外得2GB（1天）充值券',
        category: 'fee',
        amount: '',
        unit: '元',
        description: '限客户端使用',
        expires_at: plusDays(2),
        source: '',
        status: 'available',
        use_kind: 'recharge',
        worth_recharging: false,
      },
      ...otherItems,
    ];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      const shell = commonShellMocks(url);
      if (shell) return shell;
      if (url === '/api/coupons/accounts') {
        return jsonResponse({
          accounts: [
            {
              id: 'acc-1',
              name: '030',
              phone_masked: '157****6030',
              logged_in: true,
              status: 'active',
              credential_revision: 1,
            },
          ],
          reminders: { accounts: { 'acc-1': { count: 2 } } },
        });
      }
      if (url.startsWith('/api/coupons/pending')) {
        return jsonResponse({ pending_orders: [] });
      }
      if (url.startsWith('/api/coupons?')) {
        return jsonResponse({
          items,
          pending_orders: [],
          page: 1,
          total: items.length,
          has_more: false,
        });
      }
      return jsonResponse({});
    });

    const { container } = render(
      <WorkspaceProviders nonce="coupon-render-nonce" motion={false}>
        <CouponsPage />
      </WorkspaceProviders>,
    );

    // Fee ticket cards show face values, descriptions, fallback worth label, and source when present
    expect(await screen.findByText('9元话费加赠券')).toBeInTheDocument();
    expect(screen.getByText('充30元及以上可用')).toBeInTheDocument();
    expect(screen.getByText('值得充')).toBeInTheDocument();
    expect(screen.getByText('灵犀充值券')).toBeInTheDocument();
    expect(screen.getByText('2元话费兑换券')).toBeInTheDocument();
    expect(screen.getByText('值得兑')).toBeInTheDocument();
    expect(screen.getByText('限客户端使用')).toBeInTheDocument();

    // No "来源未提供" noise anywhere in the list
    expect(screen.queryByText('来源未提供')).not.toBeInTheDocument();

    // Other coupons show cleaned names (trimmed tabs), visible descriptions, source only when present, and expired status
    expect(screen.getByText('【抢】5GB好礼')).toBeInTheDocument();
    expect(screen.getByText('享5GB流量+短剧体验包（2元/月，可退）')).toBeInTheDocument();
    expect(screen.getByText('月领15GB，再抽至高200元')).toBeInTheDocument();
    expect(screen.getByText('签到即领')).toBeInTheDocument();
    expect(screen.getByText('已过期')).toBeInTheDocument();

    // Only below-the-fold chunk (> 12 items) gets deferred rendering class
    const compactGrids = container.querySelectorAll('.ws-coupon-compact-grid');
    expect(compactGrids).toHaveLength(2);
    expect(compactGrids[0]).not.toHaveClass('ws-coupon-chunk-deferred');
    expect(compactGrids[1]).toHaveClass('ws-coupon-chunk-deferred');

    // Search matches description text (not just name)
    const searchInput = screen.getByPlaceholderText('搜索名称、说明或来源');
    fireEvent.change(searchInput, { target: { value: '短剧体验包' } });
    expect(screen.getByText('【抢】5GB好礼')).toBeInTheDocument();
    expect(screen.queryByText('9元话费加赠券')).not.toBeInTheDocument();

    // Clear search and test "仅看可直接用" quick filter
    fireEvent.change(searchInput, { target: { value: '' } });
    expect(screen.getByText('9元话费加赠券')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /仅看可直接用/ }));
    expect(screen.getByText('9元话费加赠券')).toBeInTheDocument();
    expect(screen.queryByText('【抢】5GB好礼')).not.toBeInTheDocument();

    // Clicking "详情" on an actionable voucher opens detail modal with direct action button
    fireEvent.click(screen.getByRole('button', { name: '查看 2元话费兑换券 详情' }));
    await waitFor(() => {
      expect(screen.getByText('使用说明')).toBeInTheDocument();
    });
    expect(screen.getAllByText('兑换话费').length).toBeGreaterThanOrEqual(2);
  });

  it('sends valid backend sort options and never exposes unsupported amount sort', async () => {
    installCouponsMeta();
    const seenSorts: string[] = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      const shell = commonShellMocks(url);
      if (shell) return shell;
      if (url === '/api/coupons/accounts') {
        return jsonResponse({
          accounts: [
            {
              id: 'acc-1',
              name: '主号',
              phone_masked: '138****0001',
              logged_in: true,
              status: 'active',
              credential_revision: 1,
            },
          ],
          reminders: { accounts: {} },
        });
      }
      if (url.startsWith('/api/coupons/pending')) return jsonResponse({ pending_orders: [] });
      if (url.startsWith('/api/coupons?')) {
        const sort = new URL(url, 'http://localhost').searchParams.get('sort') || '';
        seenSorts.push(sort);
        return jsonResponse({ items: [], pending_orders: [], page: 1, total: 0, has_more: false });
      }
      return jsonResponse({});
    });

    render(
      <WorkspaceProviders nonce="coupon-sort-nonce" motion={false}>
        <CouponsPage />
      </WorkspaceProviders>,
    );

    await waitFor(() => expect(seenSorts).toContain('default'));
    expect(screen.queryByText('面额从大到小')).not.toBeInTheDocument();
  });

  it('opens the coupon auto panel from the page header and closes back to the coupons page', async () => {
    installCouponsMeta();

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      const shell = commonShellMocks(url);
      if (shell) return shell;
      if (url === '/api/coupons/auto') {
        return jsonResponse({
          accounts: {
            'acc-1': {
              settings: {
                enabled: false,
                clock: '08:00',
                flow_enabled: true,
                fee_enabled: true,
                low_flow_enabled: false,
                low_flow_threshold_mb: 200,
                low_flow_clock_1: '07:10',
                low_flow_clock_2: '12:10',
                low_flow_max_coupons: 2,
                flow_cap_mb: 500,
                small_max_mb: 100,
                small_limit: 2,
                large_limit: 1,
                fee_amount: '10',
                sms_timeout_seconds: 120,
              },
              state: {
                date: '2026-12-15',
                flow_used_mb: 0,
                small_count: 0,
                large_count: 0,
                last_run_at: null,
                last_source: '',
                status: 'idle',
                message: '尚未执行',
                unknown: [],
                in_flight: '',
                schedule_date: '2026-12-15',
                history: [],
              },
            },
          },
          wecom: { configured: false, masked: '' },
        });
      }
      if (url === '/api/coupons/accounts') {
        return jsonResponse({
          accounts: [
            {
              id: 'acc-1',
              name: '主号',
              phone_masked: '138****0001',
              logged_in: true,
              status: 'active',
              credential_revision: 1,
            },
          ],
          reminders: { accounts: {} },
        });
      }
      if (url.startsWith('/api/coupons/pending')) return jsonResponse({ pending_orders: [] });
      if (url.startsWith('/api/coupons?')) {
        return jsonResponse({ items: [], pending_orders: [], page: 1, total: 0, has_more: false });
      }
      return jsonResponse({});
    });

    render(
      <WorkspaceProviders nonce="coupon-auto-entry-nonce" motion={false}>
        <CouponsPage />
      </WorkspaceProviders>,
    );

    expect(screen.getByRole('button', { name: '短信自动接收' })).toBeInTheDocument();
    const autoButton = screen.getByRole('button', { name: '自动兑换' });
    fireEvent.click(autoButton);

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('自动兑换')).toBeInTheDocument();
    expect(await within(dialog).findByText('企业微信通知')).toBeInTheDocument();
    expect(await within(dialog).findByText('当天用量与最近状态')).toBeInTheDocument();

    fireEvent.click(within(dialog).getByRole('button', { name: '关闭' }));

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    });
    expect(screen.getByRole('button', { name: '自动兑换' })).toBeInTheDocument();
  });
});
