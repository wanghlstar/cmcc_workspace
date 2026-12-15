import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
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
          flow_enabled: true,
          fee_enabled: true,
          low_flow_enabled: true,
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
          flow_enabled: true,
          fee_enabled: true,
          low_flow_enabled: false,
          low_flow_threshold_mb: 300,
          low_flow_clock_1: '07:20',
          low_flow_clock_2: '12:20',
          low_flow_max_coupons: 1,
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

function ClosablePanel() {
  const [open, setOpen] = useState(true);
  return (
    <WorkspaceProviders nonce="coupon-auto-nonce" motion={false}>
      <CouponAutoPanel open={open} accounts={accounts} onClose={() => setOpen(false)} />
    </WorkspaceProviders>
  );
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
    expect(screen.getByRole('switch', { name: '低余量触发' })).not.toBeChecked();
    expect(screen.queryByLabelText('低余量阈值(MB)')).not.toBeInTheDocument();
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
    expect(screen.getByRole('switch', { name: '低余量触发' })).toBeChecked();
    expect(screen.getByLabelText('低余量阈值(MB)')).toHaveValue('200');
    expect(screen.getByLabelText('低余量单次张数')).toHaveValue('2');
    expect(screen.getByLabelText('低余量检查时间1')).toHaveValue('07:10');
    expect(screen.getByLabelText('低余量检查时间2')).toHaveValue('12:10');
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
      flow_enabled: true,
      fee_enabled: true,
      low_flow_enabled: true,
      low_flow_threshold_mb: 200,
      low_flow_clock_1: '07:10',
      low_flow_clock_2: '12:10',
      low_flow_max_coupons: 2,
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
        return jsonResponse({ configured: true, masked });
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

  it('polls queued post-run snapshots until running completes', async () => {
    let autoGets = 0;
    let phase: 'queued' | 'running' | 'success' = 'queued';
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/run') return jsonResponse({ state: 'queued' });
      if (call.url === '/api/coupons/auto') {
        autoGets += 1;
        if (autoGets === 1) return jsonResponse(makeSnapshot({ status: 'idle', message: '等待执行' }));
        if (phase === 'queued') return jsonResponse(makeSnapshot({ status: 'queued', message: '等待执行' }));
        if (phase === 'running') return jsonResponse(makeSnapshot({ status: 'running', message: '执行中' }));
        return jsonResponse(makeSnapshot({ status: 'success', message: '手动执行完成' }));
      }
      return jsonResponse({});
    });

    renderPanel();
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
    expect(autoGets).toBe(2);
    expect(screen.getByText(/状态：queued/)).toBeInTheDocument();

    phase = 'running';
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
      await flushPromises();
    });
    expect(autoGets).toBe(3);
    expect(screen.getByText(/状态：running/)).toBeInTheDocument();

    phase = 'success';
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3000);
      await flushPromises();
    });
    expect(autoGets).toBe(4);
    expect(screen.getByText(/状态：success/)).toBeInTheDocument();
    expect(screen.getByText(/手动执行完成/)).toBeInTheDocument();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
      await flushPromises();
    });
    expect(autoGets).toBe(4);
  });

  it('does not schedule polling after the modal closes while a run status fetch is in flight', async () => {
    let autoGets = 0;
    let resolvePendingAuto!: (response: Response) => void;
    const pendingAuto = new Promise<Response>((resolve) => {
      resolvePendingAuto = resolve;
    });
    let runTriggered = false;
    mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/run') {
        runTriggered = true;
        return jsonResponse({ state: 'queued' });
      }
      if (call.url === '/api/coupons/auto') {
        autoGets += 1;
        if (runTriggered) return pendingAuto;
        return jsonResponse(makeSnapshot({ status: 'idle', message: '等待执行' }));
      }
      return jsonResponse({});
    });

    render(<ClosablePanel />);
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });

    vi.useFakeTimers();
    fireEvent.click(screen.getByRole('button', { name: '立即执行' }));
    await act(async () => {
      await flushPromises();
    });
    expect(autoGets).toBe(2);

    fireEvent.click(screen.getByRole('button', { name: '关闭' }));
    await act(async () => {
      await flushPromises();
    });

    await act(async () => {
      resolvePendingAuto(jsonResponse(makeSnapshot({ status: 'running', message: '执行中' })));
      await flushPromises();
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(9000);
      await flushPromises();
    });
    expect(autoGets).toBe(2);
  });

  it('reports a failed WeCom test push as an error instead of a success notice', async () => {
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/wecom') {
        return jsonResponse({ ok: false, error: '企业微信推送失败' });
      }
      if (call.url === '/api/coupons/auto') return jsonResponse(makeSnapshot());
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });

    fireEvent.click(screen.getByRole('button', { name: '测试推送' }));
    expect(await screen.findByText('企业微信推送失败')).toBeInTheDocument();
    expect(screen.queryByText('测试推送已发送')).not.toBeInTheDocument();
    const testCall = calls.find((call) => call.url === '/api/coupons/auto/wecom')!;
    expect(testCall.body).toEqual({ test: true });
  });

  it('clears the WeCom input after saving even when the refetch fails', async () => {
    const fullUrl = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRET-FULL-KEY-456';
    const masked = 'https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=****-456';
    let autoGets = 0;
    mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/wecom') {
        return jsonResponse({ configured: true, masked });
      }
      if (call.url === '/api/coupons/auto') {
        autoGets += 1;
        if (autoGets === 1) return jsonResponse(makeSnapshot());
        throw new Error('刷新快照失败');
      }
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('执行时间')).toHaveValue('08:00');
    });

    const urlInput = screen.getByLabelText('企业微信地址');
    fireEvent.change(urlInput, { target: { value: fullUrl } });
    fireEvent.click(screen.getByRole('button', { name: '保存企业微信地址' }));

    expect(await screen.findByText('刷新快照失败')).toBeInTheDocument();
    expect(urlInput).toHaveValue('');
    expect(screen.queryByDisplayValue(fullUrl)).not.toBeInTheDocument();
    expect(screen.queryByText(fullUrl)).not.toBeInTheDocument();
    expect(
      screen.getByText((content) => content.includes('当前企业微信：') && content.includes(masked)),
    ).toBeInTheDocument();
  });

  it('blocks invalid settings before calling the API', async () => {
    let settingsPosts = 0;
    mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/settings') {
        settingsPosts += 1;
        return jsonResponse(makeSnapshot());
      }
      if (call.url === '/api/coupons/auto') return jsonResponse(makeSnapshot());
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('流量上限(MB)')).toHaveValue('500');
    });

    const flowCap = screen.getByLabelText('流量上限(MB)');
    fireEvent.change(flowCap, { target: { value: '' } });
    fireEvent.blur(flowCap);
    await waitFor(() => {
      expect(flowCap).toHaveValue('');
    });
    fireEvent.click(screen.getByRole('button', { name: '保存设置' }));
    expect(await screen.findByText(/流量上限需为/)).toBeInTheDocument();
    expect(settingsPosts).toBe(0);

    fireEvent.change(flowCap, { target: { value: '500' } });
    fireEvent.blur(flowCap);
    const clock = screen.getByLabelText('执行时间');
    fireEvent.change(clock, { target: { value: '25:00' } });
    await waitFor(() => {
      expect(flowCap).toHaveValue('500');
    });
    fireEvent.click(screen.getByRole('button', { name: '保存设置' }));
    expect(await screen.findByText('执行时间格式无效，请使用 HH:MM')).toBeInTheDocument();
    expect(settingsPosts).toBe(0);

    fireEvent.change(clock, { target: { value: '08:00' } });
    const smallMax = screen.getByLabelText('小流量阈值(MB)');
    fireEvent.change(smallMax, { target: { value: '600' } });
    fireEvent.blur(smallMax);
    await waitFor(() => {
      expect(smallMax).toHaveValue('600');
    });
    fireEvent.click(screen.getByRole('button', { name: '保存设置' }));
    expect(await screen.findByText('小流量阈值不能大于流量上限')).toBeInTheDocument();
    expect(settingsPosts).toBe(0);

    fireEvent.change(smallMax, { target: { value: '100' } });
    fireEvent.blur(smallMax);
    fireEvent.change(screen.getByLabelText('话费面额'), { target: { value: '1.2.3' } });
    fireEvent.click(screen.getByRole('button', { name: '保存设置' }));
    expect(await screen.findByText('话费面额格式无效')).toBeInTheDocument();
    expect(settingsPosts).toBe(0);
  });

  it('saves valid boundary settings with exact numeric values', async () => {
    const calls = mockFetch((call) => {
      if (call.url === '/api/csrf') return jsonResponse({ csrf_token: 'csrf-auto' });
      if (call.url === '/api/coupons/auto/settings') return jsonResponse(makeSnapshot());
      if (call.url === '/api/coupons/auto') return jsonResponse(makeSnapshot());
      return jsonResponse({});
    });

    renderPanel();
    await screen.findByText('自动兑换');
    await waitFor(() => {
      expect(screen.getByLabelText('流量上限(MB)')).toHaveValue('500');
    });

    const setNumber = async (label: string, value: number) => {
      const input = screen.getByLabelText(label);
      fireEvent.change(input, { target: { value: String(value) } });
      fireEvent.blur(input);
      await waitFor(() => {
        expect(input).toHaveValue(String(value));
      });
    };

    await setNumber('流量上限(MB)', 10240);
    await setNumber('小流量阈值(MB)', 10240);
    await setNumber('小流量张数', 20);
    await setNumber('大流量张数', 20);
    await setNumber('短信超时(秒)', 900);
    fireEvent.change(screen.getByLabelText('执行时间'), { target: { value: '23:59' } });
    fireEvent.change(screen.getByLabelText('话费面额'), { target: { value: '0.01' } });
    fireEvent.click(screen.getByRole('button', { name: '保存设置' }));

    await waitFor(() => {
      expect(calls.some((call) => call.url === '/api/coupons/auto/settings')).toBe(true);
    });
    const saveCall = calls.find((call) => call.url === '/api/coupons/auto/settings')!;
    expect(saveCall.body).toMatchObject({
      login_id: 'acc-1',
      enabled: true,
      clock: '23:59',
      flow_enabled: true,
      fee_enabled: true,
      low_flow_enabled: true,
      low_flow_threshold_mb: 200,
      low_flow_clock_1: '07:10',
      low_flow_clock_2: '12:10',
      low_flow_max_coupons: 2,
      flow_cap_mb: 10240,
      small_max_mb: 10240,
      small_limit: 20,
      large_limit: 20,
      fee_amount: '0.01',
      sms_timeout_seconds: 900,
    });
  });
});
