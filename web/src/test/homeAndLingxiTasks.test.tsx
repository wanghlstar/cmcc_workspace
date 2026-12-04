import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { LingxiTask } from '../api/lingxi';
import { WorkspaceProviders } from '../core/providers';
import { HomePage } from '../pages/home/HomePage';
import { LingxiTasksPage } from '../pages/lingxi-tasks/LingxiTasksPage';

const MOCK_FEATURES = [
  {
    id: 'lingxi',
    title: '灵犀对话',
    home: '/lingxi',
    enabled: true,
    state: 'running',
    temporary: false,
    active: true,
    can_delete: false,
    navigation: 'main',
  },
  {
    id: 'coupons',
    title: '我的卡券',
    home: '/coupons',
    enabled: true,
    state: 'running',
    temporary: false,
    active: true,
    can_delete: false,
    navigation: 'main',
  },
  {
    id: 'recharge',
    title: '周三充值日',
    home: '/recharge/',
    enabled: false,
    state: 'running',
    temporary: false,
    active: false,
    can_delete: false,
    navigation: 'main',
  },
];

const MOCK_ACCOUNTS = [
  {
    id: 'acc-1',
    name: '测试主号',
    phone_masked: '138****0001',
    logged_in: true,
    status: 'active',
    message: 'APP 会话已维护',
  },
  {
    id: 'acc-2',
    name: '待验证号',
    phone_masked: '138****0002',
    logged_in: false,
    status: 'login_required',
    message: '会话过期，请重新登录',
  },
];

const MOCK_TASKS: LingxiTask[] = [
  {
    id: 'task-1',
    login_id: 'acc-1',
    account_name: '测试主号',
    phone_masked: '138****0001',
    account_status: 'active',
    enabled: true,
    state: 'waiting',
    content: '查询本月话费余额',
    run_at: '2026-12-01T10:00:05+08:00',
    next_run_at: '2026-12-01T10:00:05+08:00',
    repeat_count: 3,
    interval: 1,
    weekly: false,
    sent_count: 0,
    success_count: 0,
    queued_count: 0,
    last_reply: null,
    message: '等待执行',
    attempts: [],
    history: [],
    created_at: '2026-11-26T10:00:00+08:00',
    updated_at: '2026-11-26T10:00:00+08:00',
  },
  {
    id: 'task-2',
    login_id: 'acc-2',
    account_name: '待验证号',
    phone_masked: '138****0002',
    account_status: 'login_required',
    enabled: false,
    state: 'completed',
    content: '查询已订购业务',
    run_at: '2026-11-25T10:00:00+08:00',
    next_run_at: '2026-11-25T10:00:00+08:00',
    repeat_count: 1,
    interval: 1,
    weekly: true,
    sent_count: 1,
    success_count: 1,
    queued_count: 0,
    last_reply: {
      text: '已完成查询：当前共有 2 项在用套餐。',
      index: 1,
      finished_at: '2026-11-25T10:00:03+08:00',
    },
    message: '已完成',
    attempts: [
      {
        index: 1,
        status: 'success',
        planned_at: '2026-11-25T10:00:00+08:00',
        sent_at: '2026-11-25T10:00:00.120+08:00',
        text: '已完成查询：当前共有 2 项在用套餐。',
      },
    ],
    history: [],
    created_at: '2026-11-25T09:00:00+08:00',
    updated_at: '2026-11-25T10:00:03+08:00',
  },
];

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

function installMeta(workspace: string, feature = '') {
  document.head.innerHTML = '';
  const featuresMeta = document.createElement('meta');
  featuresMeta.name = 'workspace-features';
  featuresMeta.content = JSON.stringify(MOCK_FEATURES);
  const pageMeta = document.createElement('meta');
  pageMeta.name = 'workspace-page';
  pageMeta.content = JSON.stringify({ routeKey: workspace, workspace, feature });
  const networkMeta = document.createElement('meta');
  networkMeta.name = 'workspace-network';
  networkMeta.content = JSON.stringify({
    active: { ipv4: true, ipv6: false },
    listening: { ipv4: ['http://192.168.1.10:5500/'], ipv6: [] },
  });
  document.head.append(featuresMeta, pageMeta, networkMeta);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  document.head.innerHTML = '';
  window.history.replaceState({}, '', '/');
});

describe('P1 HomePage and LingxiTasksPage workflows', () => {
  it('renders HomePage KPIs, priority relogin banner, dynamic features, and task preview drawer', async () => {
    installMeta('home');
    const calls: string[] = [];
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input);
      calls.push(url);
      if (url === '/api/logins') {
        return jsonResponse({ accounts: MOCK_ACCOUNTS, active_id: 'acc-1', storage: 'sqlite', warning: '' });
      }
      if (url === '/api/lingxi/tasks') {
        return jsonResponse({
          tasks: MOCK_TASKS,
          warning: '',
          server_time: '2026-11-26T20:00:00+08:00',
          settings: { concurrency: 256, running: 0, queued: 0 },
        });
      }
      if (url === '/api/lingxi/tasks/task-2') {
        return jsonResponse({ task: MOCK_TASKS[1] });
      }
      if (url === '/recharge/api/accounts') {
        return jsonResponse({ error: '周三充值日已关闭' }, 423);
      }
      if (url === '/api/navigation/issues') {
        return jsonResponse({
          counts: { '/lingxi/tasks': 0, accounts: 1 },
          coupon_reminders: { accounts: {}, total: 2 },
          member_benefit_counts: {},
          net_age_counts: {},
          checked_at: '2026-11-26T20:00:00+08:00',
        });
      }
      if (url === '/api/updates') {
        return jsonResponse({
          current_version: '1.9.0',
          platform: 'source',
          available: false,
          checking: false,
          checked_at: 1795680000,
          next_check_at: 1795700000,
          error: '',
          retry_after: 0,
          release: null,
          recommended: null,
          releases_url: 'https://github.com/x-dr/cmcc_workspace/releases',
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    render(
      <WorkspaceProviders nonce="home-nonce">
        <HomePage />
      </WorkspaceProviders>,
    );

    expect(await screen.findByText('有 1 个登录账号需要重新验证')).toBeInTheDocument();
    expect(screen.getByText('1 / 2')).toBeInTheDocument();
    expect(screen.getByText('查询本月话费余额')).toBeInTheDocument();

    // Opening reply preview drawer loads full detail without mutating anything
    await user.click(screen.getByLabelText('查看 待验证号 回复'));
    expect(await screen.findByText('执行记录与回复详情')).toBeInTheDocument();
    expect(await screen.findByText('本轮执行明细（1）')).toBeInTheDocument();
    expect(calls.filter((u) => u.includes('/save') || u.includes('/delete'))).toHaveLength(0);
  });

  it('handles ?new=1 deep link, zero submits on cancel, single submit on save, and delete flow on /lingxi/tasks', async () => {
    installMeta('lingxi-tasks', 'lingxi');
    window.history.replaceState({}, '', '/lingxi/tasks?new=1');

    let tasksState = structuredClone(MOCK_TASKS);
    const posts: Array<{ url: string; body: unknown }> = [];

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      const body = init?.body ? JSON.parse(String(init.body)) : undefined;
      if (method === 'POST') posts.push({ url, body });

      if (url === '/api/lingxi/tasks') {
        return jsonResponse({
          tasks: tasksState,
          warning: '',
          server_time: '2026-11-26T20:00:00+08:00',
          settings: { concurrency: 256, running: 0, queued: 0 },
        });
      }
      if (url === '/api/logins') {
        return jsonResponse({ accounts: MOCK_ACCOUNTS, active_id: 'acc-1', storage: 'sqlite', warning: '' });
      }
      if (url === '/api/lingxi/tasks/save') {
        return jsonResponse({ ids: ['task-new'], message: '已保存灵犀定时发送任务' });
      }
      if (url === '/api/lingxi/tasks/delete-batch') {
        const ids = (body as { ids: string[] }).ids;
        tasksState = tasksState.filter((item) => !ids.includes(item.id));
        return jsonResponse({ ids, message: `已删除 ${ids.length} 项任务及执行记录` });
      }
      if (url === '/api/navigation/issues') {
        return jsonResponse({
          counts: {},
          coupon_reminders: { accounts: {}, total: 0 },
          member_benefit_counts: {},
          net_age_counts: {},
          checked_at: '2026-11-26T20:00:00+08:00',
        });
      }
      if (url === '/api/updates') {
        return jsonResponse({
          current_version: '1.9.0',
          platform: 'source',
          available: false,
          checking: false,
          checked_at: 0,
          next_check_at: 0,
          error: '',
          retry_after: 0,
          release: null,
          recommended: null,
          releases_url: 'https://github.com/x-dr/cmcc_workspace/releases',
        });
      }
      return jsonResponse({});
    });

    const user = userEvent.setup();
    render(
      <WorkspaceProviders nonce="tasks-nonce" motion={false}>
        <LingxiTasksPage />
      </WorkspaceProviders>,
    );

    // ?new=1 automatically opens editor modal
    expect(await screen.findByText('新建定时发送')).toBeInTheDocument();
    const modal = document.querySelector<HTMLElement>('.ant-modal')!;
    expect(modal).not.toBeNull();
    // Closing without submitting sends 0 POSTs
    await user.click(within(modal).getByText('取 消'));
    await waitFor(() => {
      const wrap = document.querySelector<HTMLElement>('.ant-modal-wrap');
      expect(!wrap || wrap.style.display === 'none').toBe(true);
    });
    expect(posts).toHaveLength(0);

    // Reopen, fill content, submit once
    await user.click(screen.getByText('新建任务'));
    const contentField = await screen.findByLabelText('定制内容');
    await user.type(contentField, '测试定时发送内容');
    await user.click(screen.getByText('保存预约'));

    await waitFor(() => expect(posts.filter((p) => p.url === '/api/lingxi/tasks/save')).toHaveLength(1));
    const saveCall = posts.find((p) => p.url === '/api/lingxi/tasks/save')!;
    expect(saveCall.body).toMatchObject({
      login_ids: ['acc-1'],
      content: '测试定时发送内容',
      repeat_count: 3,
      interval: 1,
      weekly: false,
    });
    expect((saveCall.body as { run_at: string }).run_at).toMatch(/\+08:00$/);

    // Delete completed task-2 via confirm modal
    const rowDeleteBtn = screen.getByText('删除');
    await user.click(rowDeleteBtn);
    expect(await screen.findByText('删除 1 项任务？')).toBeInTheDocument();
    await user.click(screen.getByText('确认删除 1 项'));

    await waitFor(() =>
      expect(posts.filter((p) => p.url === '/api/lingxi/tasks/delete-batch')).toHaveLength(1),
    );
    expect(posts.find((p) => p.url === '/api/lingxi/tasks/delete-batch')!.body).toEqual({
      ids: ['task-2'],
    });
  });
});
