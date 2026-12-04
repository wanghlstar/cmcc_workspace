import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AccountManagerCore } from '../components/AccountManagerCore';
import { WorkspaceProviders } from '../core/providers';
import { InformationPage } from '../pages/information/InformationPage';

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('P2: AccountManagerCore and InformationPage', () => {
  beforeEach(() => {
    document.head.innerHTML = '';
    const pageMeta = document.createElement('meta');
    pageMeta.name = 'workspace-page';
    pageMeta.content = JSON.stringify({ routeKey: 'information', workspace: 'bills', feature: 'bills' });
    document.head.append(pageMeta);
    const nonceMeta = document.createElement('meta');
    nonceMeta.name = 'workspace-csp-nonce';
    nonceMeta.content = 'p2-test-nonce';
    document.head.append(nonceMeta);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('AccountManagerCore imports a phone device profile and logs in without SMS', async () => {
    const autoCalls: Array<Record<string, unknown>> = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      if (url === '/api/logins') {
        return jsonResponse({ accounts: [], active_id: '', storage: 'sqlite', warning: '' });
      }
      if (url === '/api/logins/auto') {
        autoCalls.push(body);
        return jsonResponse({
          account: {
            id: 'acc-9',
            name: '',
            phone_masked: '136****8927',
            logged_in: true,
            status: 'active',
          },
          message: '已按手机设备身份建立登录，未发送短信，手机 APP 不受影响。',
        });
      }
      return jsonResponse({});
    });

    const onLoginSuccess = vi.fn();
    render(
      <WorkspaceProviders nonce="p2-test-nonce" motion={false}>
        <AccountManagerCore onLoginSuccess={onLoginSuccess} />
      </WorkspaceProviders>,
    );

    fireEvent.change(await screen.findByPlaceholderText('输入 11 位中国移动手机号'), {
      target: { value: '13698528927' },
    });
    fireEvent.click(screen.getByRole('tab', { name: /导入登录/ }));
    const profile = '{"phone":"13698528927","xk":"unit-xk"}';
    fireEvent.change(screen.getByPlaceholderText(/粘贴 cmcc_session_/), { target: { value: profile } });
    fireEvent.click(screen.getByText('无短信登录').closest('button')!);

    await waitFor(() => expect(autoCalls).toHaveLength(1));
    expect(autoCalls[0]).toMatchObject({ phone: '13698528927', device: profile });
    expect(await screen.findByText(/未发送短信/)).toBeInTheDocument();
    expect(onLoginSuccess).toHaveBeenCalled();
  });

  it('AccountManagerCore handles SMS login, 214100 slider challenge postMessage, and submission', async () => {
    const loginCalls: Array<Record<string, unknown>> = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      if (url === '/api/logins') {
        return jsonResponse({
          accounts: [
            {
              id: 'acc-1',
              name: '主号',
              phone_masked: '138****0001',
              logged_in: true,
              status: 'active',
              message: '已维护',
              created_at: 1700000000,
            },
          ],
          active_id: 'acc-1',
          storage: 'sqlite',
          warning: '',
        });
      }
      if (url === '/api/logins/sms') {
        return jsonResponse({
          sms_request_id: 'req-1',
          retry_after: 60,
          expires_in: 600,
          phone_masked: '139****0002',
        });
      }
      if (url === '/api/logins/login') {
        loginCalls.push(body);
        if (!body.risk_token) {
          return jsonResponse(
            {
              error: '需要滑块验证',
              code: '214100',
              challenge: { id: 'chal-99' },
            },
            400,
          );
        }
        return jsonResponse({
          account: {
            id: 'acc-2',
            name: '副号',
            phone_masked: '139****0002',
            logged_in: true,
            status: 'active',
          },
          message: '账号已加入共享账号池',
        });
      }
      return jsonResponse({});
    });

    const onLoginSuccess = vi.fn();
    render(
      <WorkspaceProviders nonce="p2-test-nonce" motion={false}>
        <AccountManagerCore onLoginSuccess={onLoginSuccess} />
      </WorkspaceProviders>,
    );

    expect(await screen.findByText('138****0001')).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText('输入 11 位中国移动手机号'), {
      target: { value: '13900000002' },
    });
    fireEvent.click(screen.getByText('获取验证码').closest('button')!);
    expect(await screen.findByText(/验证码已发送至 139\*\*\*\*0002/)).toBeInTheDocument();

    fireEvent.change(screen.getByPlaceholderText('6 位验证码'), { target: { value: '123456' } });
    fireEvent.click(screen.getByText('登录并加入账号池').closest('button')!);

    const iframe = (await screen.findByTitle('中国移动官方登录滑块')) as HTMLIFrameElement;
    expect(iframe.getAttribute('src')).toContain('challenge_id=chal-99');

    // Spoofed origin or mismatched source must be ignored
    act(() => {
      window.dispatchEvent(
        new MessageEvent('message', {
          origin: 'https://evil.example',
          source: iframe.contentWindow,
          data: { type: 'app-login-captcha-success', challenge_id: 'chal-99', token: 'bad-token' },
        }),
      );
    });
    expect(loginCalls).toHaveLength(1);

    // Valid same-origin + exact iframe source completes login automatically
    await act(async () => {
      window.dispatchEvent(
        new MessageEvent('message', {
          origin: window.location.origin,
          source: iframe.contentWindow,
          data: { type: 'app-login-captcha-success', challenge_id: 'chal-99', token: 'valid-tok' },
        }),
      );
    });

    await waitFor(() => expect(loginCalls).toHaveLength(2));
    expect(loginCalls[1]).toMatchObject({
      phone: '13900000002',
      sms_request_id: 'req-1',
      risk_token: 'valid-tok',
      challenge_id: 'chal-99',
    });
    expect(await screen.findByText(/账号已加入共享账号池/)).toBeInTheDocument();
    await waitFor(() =>
      expect(onLoginSuccess).toHaveBeenCalledWith(expect.objectContaining({ id: 'acc-2' })),
    );
  });

  it('AccountManagerCore supports status filtering, inline remark edit, and relogin mode banner', async () => {
    const renameCalls: Array<Record<string, unknown>> = [];
    let currentName = '主力号';
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      if (url === '/api/logins') {
        return jsonResponse({
          accounts: [
            {
              id: 'acc-1',
              name: currentName,
              phone_masked: '138****0001',
              logged_in: true,
              status: 'active',
              message: '已读取本机登录态，后台自动维护',
              device: '真机档案 · MEIZU 21 · Android 14 · APP 12.5.4',
              created_at: 1700000000,
            },
            {
              id: 'acc-2',
              name: '副卡号',
              phone_masked: '157****6030',
              device: '', 
              logged_in: false,
              status: 'login_required',
              message: '官方要求重新验证账号 (400007)。',
              created_at: 1700100000,
            },
          ],
          active_id: 'acc-1',
          storage: 'sqlite',
          warning: '',
        });
      }
      if (url === '/api/logins/rename') {
        renameCalls.push(body);
        currentName = String(body.name ?? '');
        return jsonResponse({ message: '账号备注已保存。' });
      }
      return jsonResponse({});
    });

    render(
      <WorkspaceProviders nonce="p2-test-nonce" motion={false}>
        <AccountManagerCore />
      </WorkspaceProviders>,
    );

    expect(await screen.findByText('主力号')).toBeInTheDocument();
    expect(screen.getByText('副卡号')).toBeInTheDocument();
    expect(screen.getByText(/真机档案 · MEIZU 21 · Android 14 · APP 12\.5\.4/)).toBeInTheDocument();

    // 现签有防抖：点过一次后一分钟内「校验」按钮禁用，避免重复打官方接口
    const checkButtons = () =>
      screen.getAllByRole('button').filter((btn) => btn.textContent?.trim() === '校验');
    fireEvent.click(checkButtons()[0]!);
    await waitFor(() => expect(checkButtons()[0]).toBeDisabled());

    // Filter to accounts needing re-verification via overview stat card
    fireEvent.click(screen.getByRole('button', { name: /需重新验证/ }));
    expect(screen.queryByText('主力号')).not.toBeInTheDocument();
    expect(screen.getByText('副卡号')).toBeInTheDocument();

    // Reset filter to all
    fireEvent.click(screen.getByRole('button', { name: /共享账号总数/ }));
    expect(screen.getByText('主力号')).toBeInTheDocument();

    // Edit remark inline and save
    fireEvent.click(screen.getByRole('button', { name: '编辑138****0001备注' }));
    const remarkInput = screen.getByLabelText('138****0001的账号备注');
    fireEvent.change(remarkInput, { target: { value: '家庭主号' } });
    fireEvent.click(screen.getByRole('button', { name: '保存138****0001备注' }));
    await waitFor(() => expect(renameCalls).toHaveLength(1));
    expect(renameCalls[0]).toEqual({ id: 'acc-1', name: '家庭主号' });
    expect(await screen.findByText('家庭主号')).toBeInTheDocument();

    // Switch into relogin mode for the second account (acc-2) and verify banner + cancel
    const reloginButtons = screen
      .getAllByRole('button')
      .filter((btn) => btn.textContent?.trim() === '重新登录');
    expect(reloginButtons).toHaveLength(2);
    fireEvent.click(reloginButtons[1]!);
    expect(await screen.findByText('验证码将发送至 157****6030')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '取消重新登录' }));
    expect(screen.queryByText('验证码将发送至 157****6030')).not.toBeInTheDocument();
  });

  it('InformationPage renders usage/bills/services and F-05 effective_options selector in cancel modal', async () => {
    const cancelRequests: Array<{ url: string; body: Record<string, unknown> }> = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = typeof input === 'string' ? input : input.toString();
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      if (url === '/api/features') return jsonResponse({ features: [], default_order: [] });
      if (url === '/api/navigation/issues') {
        return jsonResponse({
          counts: {},
          coupon_reminders: { accounts: {}, total: 0 },
          member_benefit_counts: {},
          net_age_counts: {},
          checked_at: '',
        });
      }
      if (url === '/api/updates') {
        return jsonResponse({
          current_version: '1.0.0',
          platform: 'source',
          available: false,
          checking: false,
          checked_at: 0,
          next_check_at: 0,
          error: '',
          retry_after: 0,
          release: null,
          recommended: null,
          releases_url: '',
        });
      }
      if (url === '/api/bills/accounts') {
        return jsonResponse({
          accounts: [
            {
              id: 'acc-1',
              name: '测试号',
              phone_masked: '138****0001',
              logged_in: true,
              status: 'active',
              credential_revision: 1,
            },
          ],
          months: ['202611', '202610'],
          default_month: '202611',
        });
      }
      if (url.startsWith('/api/usage/query')) {
        return jsonResponse({
          overview: [
            {
              key: 'flow',
              name: '国内通用流量',
              total: '30720',
              used: '10240',
              remaining: '20480',
              unit: 'MB',
              remaining_percent: '66.66',
              display: {
                total: { value: '30', unit: 'GB' },
                used: { value: '10', unit: 'GB' },
                remaining: { value: '20', unit: 'GB' },
              },
            },
          ],
          groups: [],
          notes: [],
          queried_at: '2026-11-26T12:00:00+08:00',
        });
      }
      if (url.startsWith('/api/bills/query')) {
        return jsonResponse({
          month: '202611',
          period: '2026-11-01 至 2026-11-30',
          total: '58.00',
          payable: '48.00',
          original: '68.00',
          discount: '10.00',
          rebate: '10.00',
          balance: '100.00',
          items: [
            { name: '套餐及固定费', original: '68.00', discount: '10.00', amount: '58.00', children: [] },
          ],
          summary: [],
          sections: [],
          notes: [],
          queried_at: '2026-11-26T12:00:00+08:00',
        });
      }
      if (url.startsWith('/api/services/query')) {
        return jsonResponse({
          groups: [
            {
              name: '手机 · 增值业务',
              items: [
                {
                  name: '视频彩铃会员',
                  fee: '6元/月',
                  status: '生效中',
                  fields: [{ name: '订购时间', value: '20260101120000' }],
                  cancel: { available: true, action_id: 'act-1' },
                },
              ],
            },
          ],
          notes: [],
          queried_at: '2026-11-26T12:00:00+08:00',
        });
      }
      if (url === '/api/services/cancel/prepare') {
        cancelRequests.push({ url, body });
        return jsonResponse({
          cancel_id: 'can-1',
          name: '视频彩铃会员',
          phone_masked: '138****0001',
          effective_options: [
            { value: '1', label: '立即失效' },
            { value: '2', label: '下月失效' },
          ],
          warnings: ['退订后不再享有彩铃权益'],
          bound_services: [],
          related_services: [],
          description: '',
          sms_required: true,
        });
      }
      if (url === '/api/services/cancel/sms') {
        cancelRequests.push({ url, body });
        return jsonResponse({ message: '验证码已发送', retry_after: 60 });
      }
      if (url === '/api/services/cancel/confirm') {
        cancelRequests.push({ url, body });
        return jsonResponse({ status: 'success', message: '已成功提交退订申请' });
      }
      return jsonResponse({});
    });

    render(
      <WorkspaceProviders nonce="p2-test-nonce" motion={false}>
        <InformationPage />
      </WorkspaceProviders>,
    );

    expect(await screen.findByText('国内通用流量')).toBeInTheDocument();

    // Switch to 已订业务 tab and open cancel modal
    fireEvent.click(screen.getByText('已订业务'));
    expect(await screen.findByText('视频彩铃会员')).toBeInTheDocument();

    fireEvent.click(screen.getByText(/^退\s*订$/).closest('button')!);
    // F-05: verify multi-option Radio.Group is rendered and selectable
    expect(await screen.findByText('选择失效时间')).toBeInTheDocument();
    fireEvent.click(screen.getByText('下月失效'));
    fireEvent.click(screen.getByText('获取验证码').closest('button')!);

    expect(await screen.findByText('验证码已发送')).toBeInTheDocument();
    expect(cancelRequests.find((r) => r.url === '/api/services/cancel/sms')?.body).toMatchObject({
      cancel_id: 'can-1',
      effective_type: '2',
    });

    fireEvent.change(screen.getByPlaceholderText('输入本次退订验证码'), {
      target: { value: '654321' },
    });
    fireEvent.click(screen.getByText('确认退订').closest('button')!);
    expect(await screen.findByText('已成功提交退订申请')).toBeInTheDocument();
    expect(cancelRequests.find((r) => r.url === '/api/services/cancel/confirm')?.body).toMatchObject({
      cancel_id: 'can-1',
      effective_type: '2',
      sms_code: '654321',
      confirmed: true,
    });
  });
});
