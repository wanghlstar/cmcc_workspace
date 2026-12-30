import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { getPageContext, setRuntimePageContext } from '../core/meta';
import { WorkspaceProviders } from '../core/providers';
import { P0SandboxApp } from '../entries/p0-sandbox';
import { WorkspaceApp } from '../shell/WorkspaceApp';
import { WorkspaceShell } from '../shell/WorkspaceShell';

afterEach(() => {
  cleanup();
  document.head.innerHTML = '';
  window.localStorage.clear();
  window.sessionStorage.clear();
  delete document.documentElement.dataset.theme;
  delete document.documentElement.dataset.sidebar;
  setRuntimePageContext(null);
  window.history.replaceState(null, '', '/');
  vi.restoreAllMocks();
});

describe('P0 CSP nonce and theme switching', () => {
  it('propagates per-request CSP nonce to all dynamic <style> tags including Modal/Drawer scroll lock', async () => {
    const user = userEvent.setup();
    const meta = document.createElement('meta');
    meta.name = 'workspace-csp-nonce';
    meta.content = 'test-nonce-xyz123';
    document.head.append(meta);

    render(
      <WorkspaceProviders>
        <P0SandboxApp />
      </WorkspaceProviders>,
    );

    expect(screen.getByText('Nonce：已注入')).toBeInTheDocument();
    expect(screen.getByText('CSP 拦截：0')).toBeInTheDocument();

    // Open Modal and Drawer to trigger @rc-component/portal useScrollLocker updateCSS
    await user.click(screen.getByRole('button', { name: /打开 Modal/ }));
    expect(await screen.findByText('Modal 滚动锁与焦点验证')).toBeInTheDocument();

    const styleTags = [...document.head.querySelectorAll('style')];
    expect(styleTags.length).toBeGreaterThan(0);
    const missing = styleTags
      .filter((styleEl) => (styleEl.nonce || styleEl.getAttribute('nonce')) !== 'test-nonce-xyz123')
      .map((styleEl) => ({
        nonce: styleEl.nonce,
        attr: styleEl.getAttribute('nonce'),
        attrs: [...styleEl.attributes].map((a) => `${a.name}=${a.value}`),
        snippet: (styleEl.textContent ?? '').slice(0, 80),
      }));
    expect(missing).toEqual([]);

    await user.click(screen.getByRole('button', { name: '确 定' }));
    await user.click(screen.getByRole('button', { name: /打开 Drawer/ }));
    expect(await screen.findByText('Drawer 详情抽屉验证')).toBeInTheDocument();

    for (const styleEl of document.head.querySelectorAll('style')) {
      expect(styleEl.nonce || styleEl.getAttribute('nonce')).toBe('test-nonce-xyz123');
    }
  });

  it('switches dark/light theme and syncs localStorage and html[data-theme]', async () => {
    const user = userEvent.setup();
    render(
      <WorkspaceProviders nonce="theme-nonce">
        <P0SandboxApp />
      </WorkspaceProviders>,
    );

    expect(document.documentElement.dataset.theme).toBe('light');

    await user.click(screen.getByText('深色'));
    expect(window.localStorage.getItem('workspace-theme')).toBe('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');

    await user.click(screen.getByText('浅色'));
    expect(window.localStorage.getItem('workspace-theme')).toBe('light');
    expect(document.documentElement.dataset.theme).toBe('light');
  });
});

describe('Persistent shell SPA navigation', () => {
  it('switches between React sidebar routes without remounting Sider and respects disabled/legacy fallbacks', async () => {
    const user = userEvent.setup();
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
      matches: query.includes('min-width'),
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }));
    const pageMeta = document.createElement('meta');
    pageMeta.name = 'workspace-page';
    pageMeta.content = JSON.stringify({
      routeKey: 'home',
      workspace: 'home',
      feature: '',
      spaRoutes: ['home', 'accounts'],
    });
    document.head.append(pageMeta);

    const featuresMeta = document.createElement('meta');
    featuresMeta.name = 'workspace-features';
    featuresMeta.content = JSON.stringify([
      {
        id: 'coupons',
        title: '我的卡券',
        home: '/coupons',
        enabled: false,
        state: 'running',
        temporary: false,
        active: false,
        can_delete: false,
        navigation: 'main',
      },
    ]);
    document.head.append(featuresMeta);

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/features') {
        return new Response(JSON.stringify({ features: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url === '/api/network') {
        return new Response(
          JSON.stringify({
            settings: { ipv4: true, ipv6: false },
            active: { ipv4: true, ipv6: false },
            listening: { ipv4: ['http://127.0.0.1:5500/'], ipv6: [] },
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          },
        );
      }
      if (url === '/api/logins') {
        return new Response(JSON.stringify({ accounts: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url === '/api/navigation/issues') {
        return new Response(JSON.stringify({ counts: {}, coupon_reminders: { total: 0, accounts: {} } }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url === '/api/updates') {
        return new Response(
          JSON.stringify({
            current_version: '2.1.0',
            platform: 'source',
            available: false,
            checking: false,
            checked_at: null,
            retry_after: 0,
            error: '',
            releases_url: '',
            release: null,
            recommended: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    function StubHome() {
      return (
        <WorkspaceShell title="工作台">
          <div>STUB_HOME_CONTENT</div>
        </WorkspaceShell>
      );
    }

    render(
      <WorkspaceProviders nonce="spa-nonce" motion={false}>
        <WorkspaceApp initialRouteKey="home" initialComponent={StubHome} />
      </WorkspaceProviders>,
    );

    expect(screen.getByText('STUB_HOME_CONTENT')).toBeInTheDocument();
    const initialSider = document.querySelector('aside.ant-layout-sider');
    expect(initialSider).not.toBeNull();
    expect(document.querySelector('.ant-menu a[href="/coupons"]')).toBeNull();

    // Navigate via sidebar link to /accounts (in spaRoutes)
    const accountsLink = document.querySelector<HTMLAnchorElement>('.ant-menu a[href="/accounts"]');
    expect(accountsLink).not.toBeNull();
    await user.click(accountsLink!);

    await waitFor(() => {
      expect(window.location.pathname).toBe('/accounts');
      expect(getPageContext().routeKey).toBe('accounts');
      expect(document.body.dataset.workspace).toBe('accounts');
    });
    // The Sider DOM node must be preserved (never unmounted/remounted)
    expect(document.querySelector('aside.ant-layout-sider')).toBe(initialSider);

    // Clicking a route omitted from spaRoutes (rolled back to legacy) must NOT be SPA-intercepted
    const checkinLink = document.querySelector<HTMLAnchorElement>('.ant-menu a[href="/checkin"]');
    expect(checkinLink).not.toBeNull();
    let spaIntercepted: boolean | null = null;
    const stopJsdomNavigation = (event: MouseEvent) => {
      spaIntercepted = event.defaultPrevented;
      event.preventDefault();
    };
    window.addEventListener('click', stopJsdomNavigation, { once: true });
    try {
      const checkinEvent = new MouseEvent('click', { bubbles: true, cancelable: true, button: 0 });
      act(() => {
        checkinLink!.dispatchEvent(checkinEvent);
      });
    } finally {
      window.removeEventListener('click', stopJsdomNavigation);
    }
    expect(spaIntercepted).toBe(false);

    // Browser back via popstate returns to StubHome without remounting Sider
    window.history.replaceState(null, '', '/');
    act(() => {
      window.dispatchEvent(new PopStateEvent('popstate'));
    });
    await waitFor(() => {
      expect(screen.getByText('STUB_HOME_CONTENT')).toBeInTheDocument();
      expect(getPageContext().routeKey).toBe('home');
    });
    expect(document.querySelector('aside.ant-layout-sider')).toBe(initialSider);
  });

  it('omits notification count badges in the sidebar and supports desktop sidebar collapse/expand with persistence', async () => {
    const user = userEvent.setup();
    vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
      matches: query.includes('min-width'),
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }));
    const pageMeta = document.createElement('meta');
    pageMeta.name = 'workspace-page';
    pageMeta.content = JSON.stringify({
      routeKey: 'home',
      workspace: 'home',
      feature: '',
      spaRoutes: ['home', 'accounts'],
    });
    document.head.append(pageMeta);

    vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (url === '/api/features') {
        return new Response(JSON.stringify({ features: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url === '/api/network') {
        return new Response(
          JSON.stringify({
            settings: { ipv4: true, ipv6: false },
            active: { ipv4: true, ipv6: false },
            listening: { ipv4: ['http://127.0.0.1:5500/'], ipv6: [] },
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          },
        );
      }
      if (url === '/api/logins') {
        return new Response(JSON.stringify({ accounts: [] }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url === '/api/navigation/issues') {
        return new Response(
          JSON.stringify({
            counts: {
              '/star-day': 3,
              '/checkin': 2,
              '/monthly-coupon': 1,
              '/coupons': 1,
              '/member-benefits': 4,
              '/net-age': 2,
              accounts: 1,
            },
            coupon_reminders: { total: 5, accounts: {} },
          }),
          {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          },
        );
      }
      if (url === '/api/updates') {
        return new Response(
          JSON.stringify({
            current_version: '2.1.0',
            platform: 'source',
            available: false,
            checking: false,
            checked_at: null,
            retry_after: 0,
            error: '',
            releases_url: '',
            release: null,
            recommended: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(JSON.stringify({}), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    function StubHome() {
      return (
        <WorkspaceShell title="工作台">
          <div>SIDEBAR_COLLAPSE_HOME</div>
        </WorkspaceShell>
      );
    }

    const { unmount } = render(
      <WorkspaceProviders nonce="sider-nonce" motion={false}>
        <WorkspaceApp initialRouteKey="home" initialComponent={StubHome} />
      </WorkspaceProviders>,
    );

    const sider = document.querySelector<HTMLElement>('aside.ant-layout-sider')!;
    expect(sider).not.toBeNull();
    // Wait for /api/navigation/issues to resolve and verify zero count badges inside sidebar
    await waitFor(() => {
      expect(document.querySelector('header .ant-badge-count')).not.toBeNull();
    });
    expect(sider.querySelectorAll('.ant-badge, .ant-badge-count')).toHaveLength(0);

    // Collapse desktop sidebar
    const collapseBtn = screen.getByRole('button', { name: '收起侧边栏' });
    expect(collapseBtn).toHaveAttribute('aria-expanded', 'true');
    await user.click(collapseBtn);

    expect(sider).toHaveClass('ant-layout-sider-collapsed');
    expect(sider.style.width).toBe('64px');
    expect(window.localStorage.getItem('workspace-sidebar-collapsed')).toBe('1');
    expect(document.documentElement.dataset.sidebar).toBe('collapsed');
    const expandBtn = screen.getByRole('button', { name: '展开侧边栏' });
    expect(expandBtn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByRole('button', { name: '切换界面主题' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '访问地址与服务状态' })).toBeInTheDocument();

    // Clicking menu icon in collapsed mode still triggers SPA navigation without expanding Sider
    const accountsMenuItem = sider.querySelector<HTMLElement>('a[href="/accounts"]')?.closest('li');
    expect(accountsMenuItem).not.toBeNull();
    const accountsIcon = accountsMenuItem!.querySelector<HTMLElement>('.ant-menu-item-icon');
    expect(accountsIcon).not.toBeNull();
    await user.click(accountsIcon!);

    await waitFor(() => {
      expect(window.location.pathname).toBe('/accounts');
      expect(getPageContext().routeKey).toBe('accounts');
    });
    expect(document.querySelector('aside.ant-layout-sider')).toBe(sider);
    expect(sider).toHaveClass('ant-layout-sider-collapsed');

    // Persisted collapsed state survives remount
    unmount();
    render(
      <WorkspaceProviders nonce="sider-nonce-2" motion={false}>
        <WorkspaceApp initialRouteKey="home" initialComponent={StubHome} />
      </WorkspaceProviders>,
    );
    const remountedSider = document.querySelector<HTMLElement>('aside.ant-layout-sider')!;
    expect(remountedSider).toHaveClass('ant-layout-sider-collapsed');

    // Expand sidebar again
    await user.click(screen.getByRole('button', { name: '展开侧边栏' }));
    expect(remountedSider).not.toHaveClass('ant-layout-sider-collapsed');
    expect(remountedSider.style.width).toBe('224px');
    expect(window.localStorage.getItem('workspace-sidebar-collapsed')).toBe('0');
    expect(document.documentElement.dataset.sidebar).toBeUndefined();
  });
});
