import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { WorkspaceProviders } from '../core/providers';
import type { CouponAutoResponse } from '../api/coupons';
import type { AccountPublic } from '../api/types';
import { CouponAutoPanel } from '../pages/coupons/CouponAutoPanel';

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const accounts: AccountPublic[] = [
  {
    id: 'acc-1',
    name: '主号',
    phone_masked: '138****0001',
    logged_in: true,
    status: 'active',
  },
  {
    id: 'acc-2',
    name: '副号',
    phone_masked: '139****0002',
    logged_in: true,
    status: 'active',
  },
];

function makeSnapshot(options?: {
  wecom?: { configured: boolean; masked: string };
  status?: string;
  message?: string;
}): CouponAutoResponse {
  return {
    accounts: {
      'acc-1': {
        settings: {
          enabled: true,
          clock: '08:00',
          flow_cap_mb: 500,
          small_max_mb: 100,
          small_limit: 2,
          large_limit: 1,
          fee_amount: '10',
          sms_timeout_seconds: 120,
        },
        state: {
          date: '2026-12-15',
          flow_used_mb: 12.5,
          small_count: 1,
          large_count: 0,
          last_run_at: '2026-12-15 08:00:05',
          last_source: 'auto',
          status: options?.status ?? 'success',
          message: options?.message ?? '已执行',
          history: [{ time: '2026-12-15 08:00:05', message: '自动兑换完成' }],
          unknown: [],
          in_flight: '',
          schedule_date: '2026-12-15',
        },
      },
      'acc-2': {
        settings: {
          enabled: false,
          clock: '09:15',
          flow_cap_mb: 800,
          small_max_mb: 200,
          small_limit: 3,
          large_limit: 2,
          fee_amount: '20',
          sms_timeout_seconds: 90,
        },
        state: {
          date: '2026-12-15',
          flow_used_mb: 40,
          small_count: 0,
          large_count: 0,
          last_run_at: null,
          last_source: '',
          status: 'idle',
          message: '尚未执行',
          history: [],
          unknown: [],
          in_flight: '',
          schedule_date: '2026-12-15',
        },
      },
    },
    wecom: options?.wecom ?? { configured: false, masked: '' },
  };
}

interface FetchCall {
  url: string;
  method: string;
  body: Record<string, unknown> | null;
}

function mockFetch(handler: (call: FetchCall) => Response | Promise<Response>) {
  const calls: FetchCall[] = [];
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = typeof input === 'string' ? input : input.toString();
    const method = init?.method ?? 'GET';
    const body =
      typeof init?.body === 'string' && init.body
        ? (JSON.parse(init.body) as Record<string, unknown>)
        : null;
    const call = { url, method, body };
    calls.push(call);
    return handler(call);
  });
  return calls;
}

async function flushPromises(): Promise<void> {
  for (let i = 0; i < 12; i += 1) {
    await Promise.resolve();
  }
}

function renderPanel(
  overrides?: Partial<{ open: boolean; accounts: AccountPublic[]; onClose: () => void }>,
) {
  const onClose = overrides?.onClose ?? vi.fn();
  const utils = render(
    <WorkspaceProviders nonce="coupon-auto-nonce" motion={false}>
      <CouponAutoPanel
        open={overrides?.open ?? true}
        accounts={overrides?.accounts ?? accounts}
        onClose={onClose}
      />
    </WorkspaceProviders>,
  );
  return { ...utils, onClose };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('CouponAutoPanel', () => {
  it('shows 自动兑换 when opened and calls onClose from close controls', async () => {
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto') return jsonResponse(makeSnapshot());
      return jsonResponse({});
    });

    const { onClose } = renderPanel();

    expect(await screen.findByText('自动兑换')).toBeInTheDocument();
    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/coupons/auto' && call.method === 'GET')).toBe(
        true,
      );
    });

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    expect(onClose).toHaveBeenCalledTimes(1);

    const closeIcon = document.querySelector<HTMLElement>('.ant-modal-close');
    expect(closeIcon).not.toBeNull();
    fireEvent.click(closeIcon!);
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it('shows the selected account settings, usage, status and recent result', async () => {
    mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto') return jsonResponse(makeSnapshot());
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });

    const combobox = document.querySelector<HTMLElement>('.ant-select input[role="combobox"]')!;
    expect(combobox).not.toBeNull();
    fireEvent.mouseDown(combobox);
    const options = [...document.querySelectorAll<HTMLElement>('.ant-select-item-option')];
    const target = options.find((el) => el.textContent?.includes('副号'));
    expect(target).toBeDefined();
    fireEvent.click(target!);

    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('09:15');
    });
    expect(screen.getByRole('switch', { name: '启用自动兑换' })).not.toBeChecked();
    expect(screen.getByLabelText('流量上限(MB)')).toHaveValue('800');
    expect(screen.getByLabelText('小流量阈值(MB)')).toHaveValue('200');
    expect(screen.getByLabelText('小流量张数')).toHaveValue('3');
    expect(screen.getByLabelText('大流量张数')).toHaveValue('2');
    expect(screen.getByLabelText('话费面额')).toHaveValue('20');
    expect(screen.getByLabelText('短信超时(秒)')).toHaveValue('90');
    expect(screen.getByText(/今日流量：40 \/ 800 MB/)).toBeInTheDocument();
    expect(screen.getByText(/今日小流量：0 张/)).toBeInTheDocument();
    expect(screen.getByText(/尚未执行/)).toBeInTheDocument();

    fireEvent.mouseDown(combobox);
    const optionsBack = [...document.querySelectorAll<HTMLElement>('.ant-select-item-option')];
    const first = optionsBack.find((el) => el.textContent?.includes('主号'));
    fireEvent.click(first!);
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });
    expect(screen.getByText(/今日流量：12\.5 \/ 500 MB/)).toBeInTheDocument();
    expect(screen.getByText(/今日小流量：1 张/)).toBeInTheDocument();
    expect(screen.getByText(/今日大流量：0 张/)).toBeInTheDocument();
    expect(screen.getByText(/状态：success/)).toBeInTheDocument();
    expect(screen.getByText(/已执行/)).toBeInTheDocument();
    expect(screen.getByText(/最近执行：2026-12-15 08:00:05/)).toBeInTheDocument();
    expect(screen.getByText(/自动兑换完成/)).toBeInTheDocument();
  });

  it('saves modified flow cap through /api/coupons/auto/settings and refetches', async () => {
    let autoGets = 0;
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/settings') return jsonResponse(makeSnapshot());
      if (call.url === '/api/coupons/auto') {
        autoGets += 1;
        return jsonResponse(
          autoGets === 1
            ? makeSnapshot()
            : makeSnapshot({ message: '设置已保存并刷新', status: 'success' }),
        );
      }
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('流量上限(MB)')).toHaveValue('500');
    });

    const flowCap = screen.getByLabelText('流量上限(MB)');
    fireEvent.change(flowCap, { target: { value: '800' } });
    fireEvent.blur(flowCap);
    await waitFor(() => {
      expect(flowCap).toHaveValue('800');
    });

    fireEvent.click(screen.getByRole('button', { name: '保存设置' }));

    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/coupons/auto/settings')).toBe(true);
    });
    const saveCall = calls.find((call) => call.url === '/api/coupons/auto/settings')!;
    expect(saveCall.method).toBe('POST');
    expect(saveCall.body).toMatchObject({
      login_id: 'acc-1',
      enabled: true,
      clock: '08:00',
      flow_cap_mb: 800,
      small_max_mb: 100,
      small_limit: 2,
      large_limit: 1,
      fee_amount: '10',
      sms_timeout_seconds: 120,
    });

    await waitFor(() => {
      expect(autoGets).toBeGreaterThanOrEqual(2);
    });
    expect(await screen.findByText(/设置已保存并刷新/)).toBeInTheDocument();
  });

  it('runs immediately through /api/coupons/auto/run and refreshes status', async () => {
    let runTriggered = false;
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/run') {
        runTriggered = true;
        return jsonResponse({ state: 'queued' });
      }
      if (call.url === '/api/coupons/auto') {
        return jsonResponse(
          runTriggered
            ? makeSnapshot({ status: 'success', message: '手动执行完成' })
            : makeSnapshot({ status: 'idle', message: '等待执行' }),
        );
      }
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });

    fireEvent.click(screen.getByRole('button', { name: '立即执行' }));

    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/coupons/auto/run')).toBe(true);
    });
    const runCall = calls.find((call) => call.url === '/api/coupons/auto/run')!;
    expect(runCall.method).toBe('POST');
    expect(runCall.body).toEqual({ login_id: 'acc-1' });
    expect(await screen.findByText(/手动执行完成/)).toBeInTheDocument();
  });

  it('saves WeCom url and only displays the masked value afterwards', async () => {
    const fullUrl = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRET-FULL-KEY-123';
    const masked = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=****-123';
    let configured = false;
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/wecom') {
        configured = true;
        return jsonResponse({ ok: true, masked });
      }
      if (call.url === '/api/coupons/auto') {
        return jsonResponse(
          makeSnapshot({
            wecom: configured ? { configured: true, masked } : { configured: false, masked: '' },
          }),
        );
      }
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });
    expect(screen.getByText(/当前企业微信：未配置/)).toBeInTheDocument();

    const urlInput = screen.getByLabelText('企业微信地址');
    fireEvent.change(urlInput, { target: { value: fullUrl } });
    fireEvent.click(screen.getByRole('button', { name: '保存企业微信地址' }));

    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/coupons/auto/wecom')).toBe(true);
    });
    const wecomCall = calls.find((call) => call.url === '/api/coupons/auto/wecom')!;
    expect(wecomCall.method).toBe('POST');
    expect(wecomCall.body).toEqual({ url: fullUrl });

    expect(
      await screen.findByText((content) => content.includes('当前企业微信：') && content.includes(masked)),
    ).toBeInTheDocument();
    expect(screen.queryByText(fullUrl)).not.toBeInTheDocument();
    expect(screen.queryByDisplayValue(fullUrl)).not.toBeInTheDocument();
  });

  it('polls while status is running and clears the timer on unmount', async () => {
    let autoGets = 0;
    let running = false;
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/run') {
        running = true;
        return jsonResponse({ state: 'queued' });
      }
      if (call.url === '/api/coupons/auto') {
        autoGets += 1;
        return jsonResponse(
          running
            ? makeSnapshot({ status: 'running', message: '执行中' })
            : makeSnapshot({ status: 'idle', message: '等待执行' }),
        );
      }
      return jsonResponse({});
    });

    const { unmount } = renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole('button', { name: '立即执行' }));
    await act(async () => {
      await flushPromises();
    });
    expect(calls.filter((call) => call.url === '/api/coupons/auto/run')).toHaveLength(1);
    const getsAfterRun = autoGets;
    expect(getsAfterRun).toBe(2);
    expect(screen.getByText(/状态：running/)).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
      await flushPromises();
    });
    expect(autoGets).toBe(getsAfterRun + 1);

    unmount();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
      await flushPromises();
    });
    expect(autoGets).toBe(getsAfterRun + 1);
  });
});
