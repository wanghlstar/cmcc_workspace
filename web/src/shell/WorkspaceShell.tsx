import {
  CheckCircleOutlined,
  CloseOutlined,
  DesktopOutlined,
  GlobalOutlined,
  LogoutOutlined,
  MenuFoldOutlined,
  MenuOutlined,
  MenuUnfoldOutlined,
  MoonOutlined,
  SafetyCertificateOutlined,
  SunOutlined,
  TeamOutlined,
} from '@ant-design/icons';
import {
  App,
  Badge,
  Breadcrumb,
  Button,
  ConfigProvider,
  Divider,
  Drawer,
  Flex,
  Grid,
  Layout,
  Popover,
  Space,
  Tag,
  Tooltip,
  Typography,
  theme as antdTheme,
} from 'antd';
import type { ThemeConfig } from 'antd';
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import type { ReactNode } from 'react';
import { fetchFeatures, fetchNavigationIssues, postAccessLogout } from '../api/shell';
import type { FeatureItem, NavigationIssuesResponse } from '../api/types';
import { getInitialFeatures, getPageContext } from '../core/meta';
import { useThemeContext } from '../core/providers';
import {
  WORKSPACE_EVENTS,
  buildAccountManagerUrl,
  ensureAccountsBroadcast,
  subscribeWindowEvents,
} from '../core/events';
import { safeStorageGet, safeStorageSet } from '../core/storage';
import { useRefreshQueue } from './hooks/useRefreshQueue';
import { useVisibilityPoll } from './hooks/useVisibilityPoll';
import { NavigationMenu } from './NavigationMenu';
import { NetworkEndpoints } from './NetworkEndpoints';
import { ThemeSegmented } from './ThemeSegmented';
import { UpdateNotifier } from './UpdateNotifier';

const { Sider, Header, Content } = Layout;
const { Text } = Typography;
const { useBreakpoint } = Grid;

export interface WorkspaceShellProps {
  title: string;
  parentTitle?: string;
  children: ReactNode;
  onIssuesChange?: (issues: NavigationIssuesResponse) => void;
  onFeaturesChange?: (features: FeatureItem[]) => void;
}

interface ShellOutletRegistration {
  setHeaderMeta: (meta: { title: string; parentTitle?: string }) => void;
  registerCallbacks: (callbacks: {
    onIssuesChange?: (issues: NavigationIssuesResponse) => void;
    onFeaturesChange?: (features: FeatureItem[]) => void;
  }) => () => void;
}

const ShellOutletContext = createContext<ShellOutletRegistration | null>(null);

const LOCAL_HOSTS = new Set(['localhost', '127.0.0.1', '[::1]']);
const ISSUES_CACHE_KEY = 'workspace-nav-issues-cache';
const SIDEBAR_COLLAPSED_KEY = 'workspace-sidebar-collapsed';

function applySidebarDataset(collapsed: boolean): void {
  if (collapsed) {
    document.documentElement.dataset.sidebar = 'collapsed';
  } else {
    delete document.documentElement.dataset.sidebar;
  }
}

function readCachedIssues(): NavigationIssuesResponse | null {
  const raw = safeStorageGet('session', ISSUES_CACHE_KEY);
  if (!raw) return null;
  try {
    return JSON.parse(raw) as NavigationIssuesResponse;
  } catch {
    return null;
  }
}

function writeCachedIssues(value: NavigationIssuesResponse): void {
  safeStorageSet('session', ISSUES_CACHE_KEY, JSON.stringify(value));
}

const SIDEBAR_DARK_THEME: ThemeConfig = {
  algorithm: antdTheme.darkAlgorithm,
  token: {
    colorBgContainer: '#0d1726',
    colorBgElevated: '#132033',
    colorText: '#f1f5fc',
    colorTextSecondary: '#b4c4d8',
    colorBorder: 'rgba(226, 236, 250, 0.14)',
  },
  components: {
    Segmented: {
      trackBg: 'rgba(6, 12, 22, 0.72)',
      trackPadding: 2,
      itemColor: '#9fb3cb',
      itemHoverColor: '#f1f5fc',
      itemHoverBg: 'rgba(130, 160, 198, 0.16)',
      itemSelectedBg: '#223654',
      itemSelectedColor: '#ffffff',
    },
  },
};

export interface PersistentWorkspaceShellProps {
  currentPath: string;
  currentLocationKey?: string;
  currentWorkspace: string;
  currentFeature: string;
  defaultTitle: string;
  defaultParentTitle?: string;
  onFeaturesSnapshot?: (features: FeatureItem[]) => void;
  children: ReactNode;
}

export function PersistentWorkspaceShell({
  currentPath,
  currentLocationKey,
  currentWorkspace,
  currentFeature,
  defaultTitle,
  defaultParentTitle,
  onFeaturesSnapshot,
  children,
}: PersistentWorkspaceShellProps) {
  const [headerMeta, setHeaderMeta] = useState<{ title: string; parentTitle?: string }>({
    title: defaultTitle,
    parentTitle: defaultParentTitle,
  });
  const pageIssuesCbRef = useRef<((issues: NavigationIssuesResponse) => void) | undefined>(undefined);
  const pageFeaturesCbRef = useRef<((features: FeatureItem[]) => void) | undefined>(undefined);
  const latestIssuesRef = useRef<NavigationIssuesResponse | null>(null);
  const latestFeaturesRef = useRef<FeatureItem[]>([]);
  const onFeaturesSnapshotRef = useRef(onFeaturesSnapshot);
  onFeaturesSnapshotRef.current = onFeaturesSnapshot;

  const handleIssuesChange = useCallback((next: NavigationIssuesResponse) => {
    latestIssuesRef.current = next;
    pageIssuesCbRef.current?.(next);
  }, []);

  const handleFeaturesChange = useCallback((next: FeatureItem[]) => {
    latestFeaturesRef.current = next;
    onFeaturesSnapshotRef.current?.(next);
    pageFeaturesCbRef.current?.(next);
  }, []);

  const registration = useMemo<ShellOutletRegistration>(
    () => ({
      setHeaderMeta: (meta) => {
        setHeaderMeta((prev) =>
          prev.title === meta.title && prev.parentTitle === meta.parentTitle ? prev : meta,
        );
      },
      registerCallbacks: (callbacks) => {
        pageIssuesCbRef.current = callbacks.onIssuesChange;
        pageFeaturesCbRef.current = callbacks.onFeaturesChange;
        if (latestFeaturesRef.current.length > 0) {
          callbacks.onFeaturesChange?.(latestFeaturesRef.current);
        }
        if (latestIssuesRef.current) {
          callbacks.onIssuesChange?.(latestIssuesRef.current);
        }
        return () => {
          if (pageIssuesCbRef.current === callbacks.onIssuesChange) {
            pageIssuesCbRef.current = undefined;
          }
          if (pageFeaturesCbRef.current === callbacks.onFeaturesChange) {
            pageFeaturesCbRef.current = undefined;
          }
        };
      },
    }),
    [],
  );

  return (
    <ShellOutletContext.Provider value={registration}>
      <WorkspaceShellFrame
        title={headerMeta.title}
        parentTitle={headerMeta.parentTitle}
        currentPath={currentPath}
        currentLocationKey={currentLocationKey}
        currentWorkspace={currentWorkspace}
        currentFeature={currentFeature}
        onIssuesChange={handleIssuesChange}
        onFeaturesChange={handleFeaturesChange}
      >
        {children}
      </WorkspaceShellFrame>
    </ShellOutletContext.Provider>
  );
}

interface WorkspaceShellFrameProps extends WorkspaceShellProps {
  currentPath: string;
  currentLocationKey?: string;
  currentWorkspace: string;
  currentFeature: string;
}

function WorkspaceShellFrame({
  title,
  parentTitle,
  currentPath,
  currentLocationKey,
  currentWorkspace,
  currentFeature,
  children,
  onIssuesChange,
  onFeaturesChange,
}: WorkspaceShellFrameProps) {
  void currentLocationKey;
  const { message } = App.useApp();
  const { preference: themePreference } = useThemeContext();
  const screens = useBreakpoint();
  const isCompact = screens.md === false;
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [siderCollapsed, setSiderCollapsed] = useState<boolean>(
    () => safeStorageGet('local', SIDEBAR_COLLAPSED_KEY) === '1',
  );
  const [features, setFeatures] = useState<FeatureItem[]>(() => getInitialFeatures() ?? []);
  const [issues, setIssues] = useState<NavigationIssuesResponse | null>(() => readCachedIssues());
  const [loggingOut, setLoggingOut] = useState(false);
  const seasonalTimerRef = useRef<number | null>(null);
  const lastVisibilityRefreshAtRef = useRef(0);

  useEffect(() => {
    applySidebarDataset(siderCollapsed);
  }, [siderCollapsed]);

  useEffect(() => {
    const onStorage = (event: StorageEvent) => {
      if (event.key === SIDEBAR_COLLAPSED_KEY) {
        setSiderCollapsed(event.newValue === '1');
      }
    };
    window.addEventListener('storage', onStorage);
    return () => window.removeEventListener('storage', onStorage);
  }, []);

  const toggleSiderCollapsed = useCallback(() => {
    setSiderCollapsed((prev) => {
      const next = !prev;
      safeStorageSet('local', SIDEBAR_COLLAPSED_KEY, next ? '1' : '0');
      applySidebarDataset(next);
      return next;
    });
  }, []);

  const onIssuesRef = useRef(onIssuesChange);
  onIssuesRef.current = onIssuesChange;
  const onFeaturesRef = useRef(onFeaturesChange);
  onFeaturesRef.current = onFeaturesChange;
  const currentFeatureRef = useRef(currentFeature);
  currentFeatureRef.current = currentFeature;

  const isLocalHost = LOCAL_HOSTS.has(window.location.hostname);

  const refreshFeatures = useRefreshQueue(async () => {
    try {
      const data = await fetchFeatures();
      const activeFeature = currentFeatureRef.current;
      const current = activeFeature
        ? data.features.find((item) => item.id === activeFeature)
        : undefined;
      if (current && !current.enabled) {
        window.location.reload();
        return;
      }
      setFeatures(data.features);
      onFeaturesRef.current?.(data.features);
    } catch {
      // Retain last confirmed navigation while service reconnects.
    }
  });

  const refreshIssues = useRefreshQueue(async () => {
    if (document.hidden) return;
    try {
      const data = await fetchNavigationIssues();
      setIssues(data);
      writeCachedIssues(data);
      onIssuesRef.current?.(data);
      if (data.member_benefit_counts) {
        window.dispatchEvent(
          new CustomEvent('member-benefit-counts-updated', { detail: data.member_benefit_counts }),
        );
      }
      if (data.net_age_counts) {
        window.dispatchEvent(
          new CustomEvent('net-age-counts-updated', { detail: data.net_age_counts }),
        );
      }
    } catch {
      // Retain last confirmed issue counts.
    }
  });

  useEffect(() => {
    ensureAccountsBroadcast();
    if (features.length === 0) {
      void refreshFeatures();
    } else {
      onFeaturesRef.current?.(features);
    }
    if (issues) {
      onIssuesRef.current?.(issues);
    }
    void refreshIssues();
  }, []); // Run once on mount

  const prevPathRef = useRef(currentPath);
  useEffect(() => {
    if (prevPathRef.current !== currentPath) {
      prevPathRef.current = currentPath;
      setDrawerOpen(false);
      void refreshIssues();
    }
  }, [currentPath, refreshIssues]);

  useEffect(() => {
    if (seasonalTimerRef.current !== null) {
      window.clearTimeout(seasonalTimerRef.current);
      seasonalTimerRef.current = null;
    }
    const remaining = features
      .filter((item) => item.can_delete && item.active && item.end_at && item.server_time)
      .map((item) => Date.parse(item.end_at as string) - Date.parse(item.server_time as string))
      .filter(Number.isFinite);
    if (remaining.length > 0) {
      const delay = Math.min(Math.max(1000, Math.min(...remaining)), 2147483647);
      seasonalTimerRef.current = window.setTimeout(() => {
        void refreshFeatures();
      }, delay);
    }
    return () => {
      if (seasonalTimerRef.current !== null) {
        window.clearTimeout(seasonalTimerRef.current);
      }
    };
  }, [features, refreshFeatures]);

  useEffect(() => {
    const unsubFeatures = subscribeWindowEvents(
      [WORKSPACE_EVENTS.featuresChanged, WORKSPACE_EVENTS.platformsChanged, 'focus'],
      () => void refreshFeatures(),
    );
    const unsubIssues = subscribeWindowEvents(
      [
        WORKSPACE_EVENTS.accountsChanged,
        WORKSPACE_EVENTS.sharedAccountsChanged,
        WORKSPACE_EVENTS.couponRemindersChanged,
        WORKSPACE_EVENTS.memberBenefitsChanged,
        WORKSPACE_EVENTS.netAgeCountsChanged,
      ],
      () => void refreshIssues(),
    );
    const onFocus = () => {
      if (Date.now() - lastVisibilityRefreshAtRef.current < 500) return;
      void refreshIssues();
    };
    const onVisibility = () => {
      if (!document.hidden) {
        lastVisibilityRefreshAtRef.current = Date.now();
        void refreshIssues();
      }
    };
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      unsubFeatures();
      unsubIssues();
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [refreshFeatures, refreshIssues]);

  useVisibilityPoll(() => {
    void refreshFeatures();
  }, 30000);

  useVisibilityPoll(() => {
    void refreshIssues();
  }, 20000);

  const handleLogout = useCallback(async () => {
    if (loggingOut) return;
    setLoggingOut(true);
    try {
      await postAccessLogout();
      window.location.replace('/access');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '退出失败，请重试。');
      setLoggingOut(false);
    }
  }, [loggingOut, message]);

  const accountIssueCount = issues?.counts?.accounts ?? 0;
  const themeIcon =
    themePreference === 'dark' ? (
      <MoonOutlined />
    ) : themePreference === 'system' ? (
      <DesktopOutlined />
    ) : (
      <SunOutlined />
    );

  const renderSidebarBody = (collapsed = false, onNavigate?: () => void) => {
    const brandBadge = (
      <span aria-hidden="true" className="ws-brand-mark">
        灵
      </span>
    );

    const brandLink = (
      <a
        href="/"
        aria-label={collapsed ? '本地工具台首页' : undefined}
        onClick={onNavigate}
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: collapsed ? 'center' : 'flex-start',
          gap: 10,
          color: 'var(--ws-sider-ink)',
          textDecoration: 'none',
          minWidth: 0,
          flex: 1,
        }}
      >
        {brandBadge}
        {!collapsed && (
          <Flex vertical style={{ minWidth: 0 }}>
            <Text strong style={{ color: 'var(--ws-sider-ink)', fontSize: 15.5, lineHeight: 1.3 }}>
              本地工具台
            </Text>
            <Text style={{ color: 'var(--ws-sider-muted)', fontSize: 11, lineHeight: 1.35 }}>
              账号与自动化管理
            </Text>
          </Flex>
        )}
      </a>
    );

    return (
      <Flex vertical style={{ height: '100%' }}>
        <Flex
          align="center"
          justify={collapsed ? 'center' : 'space-between'}
          gap={8}
          style={{
            padding: collapsed ? '14px 0 12px' : '14px 12px 12px 16px',
            borderBottom: '1px solid var(--ws-sider-border)',
            flexShrink: 0,
          }}
        >
          {collapsed ? (
            <Tooltip title="本地工具台" placement="right">
              {brandLink}
            </Tooltip>
          ) : (
            brandLink
          )}
          {!collapsed && onNavigate && (
            <Button
              size="small"
              type="text"
              icon={<CloseOutlined />}
              aria-label="关闭导航"
              onClick={onNavigate}
              style={{ color: 'var(--ws-sider-muted)', flexShrink: 0 }}
            />
          )}
        </Flex>

        <nav
          aria-label="主功能"
          className={
            collapsed
              ? 'ws-sider-scroll ws-sider-scroll-collapsed ws-scroll-shadows'
              : 'ws-sider-scroll ws-scroll-shadows'
          }
          style={{
            flex: 1,
            minHeight: 0,
            overflowY: 'auto',
            padding: collapsed ? '8px 0' : '8px 8px',
          }}
        >
          <NavigationMenu
            currentPath={currentPath}
            currentWorkspace={currentWorkspace}
            features={features}
            collapsed={collapsed}
            onNavigate={onNavigate}
          />
        </nav>

        <ConfigProvider theme={SIDEBAR_DARK_THEME}>
          <div className="ws-sider-footer-panel" data-collapsed={collapsed}>
            {collapsed ? (
              <Flex vertical align="center" gap={6}>
                <Popover
                  placement="rightBottom"
                  trigger="click"
                  title="界面主题"
                  content={
                    <div style={{ width: 204 }}>
                      <ThemeSegmented block size="small" />
                    </div>
                  }
                >
                  <Button
                    size="small"
                    type="text"
                    icon={themeIcon}
                    aria-label="切换界面主题"
                    title="界面主题"
                    style={{ color: '#b4c4d8', minWidth: 32, minHeight: 32 }}
                  />
                </Popover>
                <Popover
                  placement="rightBottom"
                  trigger="click"
                  title="访问地址与服务状态"
                  content={
                    <div style={{ width: 224 }}>
                      <Flex vertical gap={8}>
                        <NetworkEndpoints />
                        <Divider style={{ margin: '2px 0', borderColor: 'var(--ws-sider-border)' }} />
                        <Flex align="center" justify="space-between" gap={8}>
                          <Flex align="center" gap={6} style={{ minWidth: 0 }}>
                            <span aria-hidden="true" className="ws-live-dot" />
                            <Text style={{ fontSize: 11, color: '#f1f5fc' }} className="ws-clamp-1">
                              {window.location.host}
                            </Text>
                          </Flex>
                          <Text style={{ fontSize: 11, color: 'var(--ws-sider-muted)', flexShrink: 0 }}>
                            {isLocalHost ? '本机运行' : '远程访问'}
                          </Text>
                        </Flex>
                      </Flex>
                    </div>
                  }
                >
                  <Button
                    size="small"
                    type="text"
                    icon={<GlobalOutlined />}
                    aria-label="访问地址与服务状态"
                    title="访问地址与服务状态"
                    style={{ color: '#b4c4d8', minWidth: 32, minHeight: 32 }}
                  />
                </Popover>
                <Tooltip title="退出" placement="right">
                  <Button
                    size="small"
                    type="text"
                    loading={loggingOut}
                    icon={<LogoutOutlined />}
                    aria-label="退出"
                    onClick={() => void handleLogout()}
                    style={{ color: '#b4c4d8', minWidth: 32, minHeight: 32 }}
                  />
                </Tooltip>
              </Flex>
            ) : (
              <Flex vertical gap={8}>
                <ThemeSegmented block size="small" />
                <NetworkEndpoints />
                <div className="ws-sider-host-card">
                  <Flex align="center" justify="space-between" gap={8}>
                    <Flex vertical style={{ minWidth: 0 }}>
                      <Flex align="center" gap={6} style={{ minWidth: 0 }}>
                        <span aria-hidden="true" className="ws-live-dot" />
                        <Text
                          style={{ fontSize: 11.5, color: 'var(--ws-sider-ink)', lineHeight: 1.35 }}
                          className="ws-clamp-1 tabular-nums"
                        >
                          {window.location.host}
                        </Text>
                      </Flex>
                      <Text
                        style={{
                          fontSize: 11,
                          color: 'var(--ws-sider-muted)',
                          lineHeight: 1.35,
                          paddingInlineStart: 13,
                        }}
                      >
                        {isLocalHost ? '本机运行' : '远程访问'}
                      </Text>
                    </Flex>
                    <Button
                      size="small"
                      type="text"
                      loading={loggingOut}
                      icon={<LogoutOutlined />}
                      onClick={() => void handleLogout()}
                      style={{ color: '#b4c4d8', flexShrink: 0 }}
                    >
                      退出
                    </Button>
                  </Flex>
                </div>
              </Flex>
            )}
          </div>
        </ConfigProvider>
      </Flex>
    );
  };

  const isNarrowPhone = screens.sm === false;
  const breadcrumbItems = isNarrowPhone
    ? [{ title }]
    : isCompact
      ? [...(parentTitle ? [{ title: parentTitle }] : []), { title }]
      : [
          { title: <a href="/">工作空间</a> },
          ...(parentTitle ? [{ title: parentTitle }] : []),
          { title },
        ];

  return (
    <Layout hasSider={!isCompact} style={{ minHeight: '100dvh' }}>
      <a href="#workspace-main" className="ws-skip-link ws-visually-hidden">
        跳至主要内容
      </a>

      {!isCompact && (
        <Sider
          width={224}
          collapsedWidth={64}
          collapsible
          collapsed={siderCollapsed}
          trigger={null}
          theme="dark"
          className="ws-sider-surface ws-shell-sider-vt"
          style={{
            position: 'sticky',
            top: 0,
            height: '100dvh',
            overflow: 'hidden',
          }}
        >
          {renderSidebarBody(siderCollapsed)}
        </Sider>
      )}

      {isCompact && (
        <Drawer
          placement="left"
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          size={248}
          closable={false}
          styles={{
            body: { padding: 0, background: 'var(--ws-sider-bg)' },
          }}
        >
          {renderSidebarBody(false, () => setDrawerOpen(false))}
        </Drawer>
      )}

      <Layout className="ws-shell-main-col">
        <div className="ws-shell-header-wrap">
          <Header
            className="ws-shell-header"
            style={{
              padding: isCompact ? '0 14px 0 10px' : '0 24px 0 14px',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 10,
            }}
          >
            <Flex align="center" gap={8} style={{ minWidth: 0, flex: 1, overflow: 'hidden' }}>
              {isCompact ? (
                <Button
                  type="text"
                  icon={<MenuOutlined />}
                  aria-label="展开导航"
                  onClick={() => setDrawerOpen(true)}
                  style={{ flexShrink: 0 }}
                />
              ) : (
                <Tooltip title={siderCollapsed ? '展开侧边栏' : '收起侧边栏'}>
                  <Button
                    type="text"
                    icon={siderCollapsed ? <MenuUnfoldOutlined /> : <MenuFoldOutlined />}
                    aria-label={siderCollapsed ? '展开侧边栏' : '收起侧边栏'}
                    aria-expanded={!siderCollapsed}
                    onClick={toggleSiderCollapsed}
                    style={{ flexShrink: 0 }}
                  />
                </Tooltip>
              )}
              <Breadcrumb aria-label="当前位置" items={breadcrumbItems} style={{ minWidth: 0 }} />
            </Flex>

            <Space size={8} style={{ flexShrink: 0 }}>
              {!isCompact && (
                <Tag
                  color="success"
                  variant="filled"
                  icon={isLocalHost ? <CheckCircleOutlined /> : <SafetyCertificateOutlined />}
                  style={{ marginInlineEnd: 0 }}
                >
                  {isLocalHost ? '本地运行' : '远程已鉴权'}
                </Tag>
              )}
              <UpdateNotifier />
              <Badge
                count={accountIssueCount}
                size="small"
                color="#dc4c58"
                offset={[-2, 2]}
                className="tabular-nums"
              >
                <Button icon={<TeamOutlined />} href={buildAccountManagerUrl()}>
                  {isCompact ? '账号' : '登录账号'}
                </Button>
              </Badge>
            </Space>
          </Header>
        </div>

        <Content id="workspace-main" tabIndex={-1} style={{ minWidth: 0 }}>
          <div className="ws-page-container ws-page-stage">{children}</div>
        </Content>
      </Layout>
    </Layout>
  );
}

export function WorkspaceShell({
  title,
  parentTitle,
  children,
  onIssuesChange,
  onFeaturesChange,
}: WorkspaceShellProps) {
  const outlet = useContext(ShellOutletContext);
  const onIssuesRef = useRef(onIssuesChange);
  onIssuesRef.current = onIssuesChange;
  const onFeaturesRef = useRef(onFeaturesChange);
  onFeaturesRef.current = onFeaturesChange;

  useLayoutEffect(() => {
    outlet?.setHeaderMeta({ title, parentTitle });
  }, [outlet, title, parentTitle]);

  useEffect(() => {
    if (!outlet) return undefined;
    return outlet.registerCallbacks({
      onIssuesChange: (next) => onIssuesRef.current?.(next),
      onFeaturesChange: (next) => onFeaturesRef.current?.(next),
    });
  }, [outlet]);

  if (outlet) {
    return <>{children}</>;
  }

  const pageContext = getPageContext();
  return (
    <WorkspaceShellFrame
      title={title}
      parentTitle={parentTitle}
      currentPath={window.location.pathname}
      currentWorkspace={pageContext.workspace}
      currentFeature={pageContext.feature}
      onIssuesChange={onIssuesChange}
      onFeaturesChange={onFeaturesChange}
    >
      {children}
    </WorkspaceShellFrame>
  );
}
