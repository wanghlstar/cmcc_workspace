import {
  Component,
  StrictMode,
  Suspense,
  lazy,
  startTransition,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react';
import type { ComponentType, ErrorInfo, LazyExoticComponent, ReactNode } from 'react';
import { flushSync } from 'react-dom';
import { createRoot } from 'react-dom/client';
import type { FeatureItem } from '../api/types';
import { getInitialPageContext, setRuntimePageContext } from '../core/meta';
import type { PageContext } from '../core/meta';
import { WorkspaceProviders } from '../core/providers';
import { registerSpaNavigator } from '../core/events';
import { makeLegacyActivityPage } from '../pages/legacy/LegacyActivityRoutes';
import { PersistentWorkspaceShell } from './WorkspaceShell';

interface SpaRouteSpec {
  routeKey: string;
  paths: readonly string[];
  workspace: string;
  feature: string;
  title: string;
  parentTitle?: string;
  documentTitle: string;
  loader: () => Promise<{ default: ComponentType }>;
}

const SPA_ROUTES: readonly SpaRouteSpec[] = [
  {
    routeKey: 'home',
    paths: ['/'],
    workspace: 'home',
    feature: '',
    title: '工作台',
    documentTitle: '工作台 · 本地工具台',
    loader: () => import('../pages/home/HomePage').then((m) => ({ default: m.HomePage })),
  },
  {
    routeKey: 'accounts',
    paths: ['/accounts'],
    workspace: 'accounts',
    feature: '',
    title: '登录账号管理',
    documentTitle: '登录账号管理 · 本地工具台',
    loader: () => import('../pages/accounts/AccountsPage').then((m) => ({ default: m.AccountsPage })),
  },
  {
    routeKey: 'information',
    paths: ['/information', '/bills'],
    workspace: 'bills',
    feature: 'bills',
    title: '信息查询',
    documentTitle: '信息查询 · 本地工具台',
    loader: () =>
      import('../pages/information/InformationPage').then((m) => ({ default: m.InformationPage })),
  },
  {
    routeKey: 'platforms',
    paths: ['/platforms'],
    workspace: 'platforms',
    feature: '',
    title: '平台管理',
    documentTitle: '平台管理 · 本地工具台',
    loader: () =>
      import('../pages/platforms/PlatformsPage').then((m) => ({ default: m.PlatformsPage })),
  },
  {
    routeKey: 'lingxi-chat',
    paths: ['/lingxi'],
    workspace: 'chat',
    feature: 'lingxi',
    title: '即时对话',
    parentTitle: '灵犀对话',
    documentTitle: '灵犀 · 文字助手',
    loader: () =>
      import('../pages/lingxi-chat/LingxiChatPage').then((m) => ({ default: m.LingxiChatPage })),
  },
  {
    routeKey: 'lingxi-tasks',
    paths: ['/lingxi/tasks'],
    workspace: 'lingxi-tasks',
    feature: 'lingxi',
    title: '定时发送',
    parentTitle: '灵犀对话',
    documentTitle: '定时发送 · 灵犀',
    loader: () =>
      import('../pages/lingxi-tasks/LingxiTasksPage').then((m) => ({ default: m.LingxiTasksPage })),
  },
  {
    routeKey: 'checkin',
    paths: ['/checkin'],
    workspace: 'checkin',
    feature: 'checkin',
    title: '签到有礼',
    documentTitle: '签到有礼 · 本地工具台',
    loader: () =>
      import('../pages/checkin/CheckinPage').then((m) => ({ default: m.CheckinPage })),
  },
  {
    routeKey: 'monthly-coupon',
    paths: ['/monthly-coupon'],
    workspace: 'monthly-coupon',
    feature: 'monthly-coupon',
    title: '每月话费券',
    documentTitle: '每月话费券 · 本地工具台',
    loader: () =>
      import('../pages/monthly-coupon/MonthlyCouponPage').then((m) => ({
        default: m.MonthlyCouponPage,
      })),
  },
  {
    routeKey: 'net-age',
    paths: ['/net-age'],
    workspace: 'net-age',
    feature: 'net-age',
    title: '网龄',
    documentTitle: '网龄 · 本地工具台',
    loader: () => import('../pages/net-age/NetAgePage').then((m) => ({ default: m.NetAgePage })),
  },
  {
    routeKey: 'star-day',
    paths: ['/star-day'],
    workspace: 'star-day',
    feature: 'star-day',
    title: '星动日',
    documentTitle: '星动日 · 本地工具台',
    loader: () =>
      import('../pages/star-day/StarDayPage').then((m) => ({ default: m.StarDayPage })),
  },
  {
    routeKey: 'coupons',
    paths: ['/coupons'],
    workspace: 'coupons',
    feature: 'coupons',
    title: '我的卡券',
    documentTitle: '我的卡券 · 本地工具台',
    loader: () => import('../pages/coupons/CouponsPage').then((m) => ({ default: m.CouponsPage })),
  },
  {
    routeKey: 'mobile-rights',
    paths: ['/mobile-rights'],
    workspace: 'mobile-rights',
    feature: 'mobile-rights',
    title: '权益领取',
    parentTitle: '我的权益',
    documentTitle: '权益领取 · 本地工具台',
    loader: () =>
      import('../pages/mobile-rights/MobileRightsPage').then((m) => ({
        default: m.MobileRightsPage,
      })),
  },
  {
    routeKey: 'member-benefits',
    paths: ['/member-benefits'],
    workspace: 'member-benefits',
    feature: 'member-benefits',
    title: '会员领取',
    parentTitle: '我的权益',
    documentTitle: '会员领取 · 本地工具台',
    loader: () =>
      import('../pages/member-benefits/MemberBenefitsPage').then((m) => ({
        default: m.MemberBenefitsPage,
      })),
  },
  {
    routeKey: 'assess',
    paths: ['/assess'],
    workspace: 'assess',
    feature: 'assess',
    title: '评价有礼',
    documentTitle: '评价有礼 · 本地工具台',
    loader: () => import('../pages/assess/AssessPage').then((m) => ({ default: m.AssessPage })),
  },
  {
    routeKey: 'seed',
    paths: ['/seed'],
    workspace: 'seed',
    feature: 'seed',
    title: 'AI豆苗养成记',
    documentTitle: 'AI豆苗养成记 · 本地工具台',
    loader: () => import('../pages/seed/SeedPage').then((m) => ({ default: m.SeedPage })),
  },
  {
    routeKey: 'diy-activity',
    paths: ['/diy-activity'],
    workspace: 'diy-activity',
    feature: 'diy-activity',
    title: '通用活动任务',
    documentTitle: '通用活动任务 · 本地工具台',
    loader: () => import('../pages/diy/DiyPage').then((m) => ({ default: m.DiyPage })),
  },
  {
    routeKey: 'cmlive',
    paths: ['/cmlive'],
    workspace: 'cmlive',
    feature: 'cmlive',
    title: '追剧领福利',
    documentTitle: '追剧领福利 · 本地工具台',
    loader: () => import('../pages/cmlive/CmlivePage').then((m) => ({ default: m.CmlivePage })),
  },
  {
    routeKey: 'he-equity',
    paths: ['/he-equity'],
    workspace: 'he-equity',
    feature: 'he-equity',
    title: '河北周三权益日',
    documentTitle: '河北周三权益日 · 本地工具台',
    loader: () =>
      import('../pages/he-equity/HeEquityPage').then((m) => ({ default: m.HeEquityPage })),
  },
  {
    routeKey: 'lingxi-kouling',
    paths: ['/lingxi-kouling'],
    workspace: 'lingxi-kouling',
    feature: 'lingxi-kouling',
    title: '灵犀口令红包',
    documentTitle: '灵犀口令红包 · 本地工具台',
    loader: () =>
      import('../pages/kouling/KoulingPage').then((m) => ({ default: m.KoulingPage })),
  },
  {
    routeKey: 'cloud-tasks',
    paths: ['/cloud-tasks'],
    workspace: 'cloud-tasks',
    feature: 'cloud-tasks',
    title: '移动云盘任务',
    documentTitle: '移动云盘任务 · 本地工具台',
    loader: () =>
      import('../pages/cloud-tasks/CloudTasksPage').then((m) => ({
        default: m.CloudTasksPage,
      })),
  },
  {
    routeKey: 'daily-gold',
    paths: ['/daily-gold'],
    workspace: 'daily-gold',
    feature: 'daily-gold',
    title: '天天转金喜',
    documentTitle: '天天转金喜 · 本地工具台',
    loader: () =>
      import('../pages/daily-gold/DailyGoldPage').then((m) => ({ default: m.DailyGoldPage })),
  },
  {
    routeKey: 'welfare-officer',
    paths: ['/welfare-officer'],
    workspace: 'welfare-officer',
    feature: 'welfare-officer',
    title: '灵犀福利官',
    documentTitle: '灵犀福利官 · 本地工具台',
    loader: () =>
      import('../pages/welfare-officer/WelfareOfficerPage').then((m) => ({ default: m.WelfareOfficerPage })),
  },
  {
    routeKey: 'daily-gift',
    paths: ['/daily-gift'],
    workspace: 'daily-gift',
    feature: 'daily-gift',
    title: '日日领好礼',
    documentTitle: '日日领好礼 · 本地工具台',
    loader: () =>
      import('../pages/daily-gift/DailyGiftPage').then((m) => ({ default: m.DailyGiftPage })),
  },
  {
    routeKey: 'zhouzhou',
    paths: ['/zhouzhou'],
    workspace: 'zhouzhou',
    feature: 'zhouzhou',
    title: '周周有权益',
    documentTitle: '周周有权益 · 本地工具台',
    loader: () =>
      import('../pages/zhouzhou/ZhouzhouPage').then((m) => ({ default: m.ZhouzhouPage })),
  },
  {
    routeKey: 'xyzz',
    paths: ['/xyzz'],
    workspace: 'xyzz',
    feature: 'xyzz',
    title: '幸运转转赚',
    documentTitle: '幸运转转赚 · 本地工具台',
    loader: () => import('../pages/xyzz/XyzzPage').then((m) => ({ default: m.XyzzPage })),
  },
  {
    routeKey: 'huashi',
    paths: ['/huashi'],
    workspace: 'huashi',
    feature: 'huashi',
    title: '花式宠你季',
    documentTitle: '花式宠你季 · 本地工具台',
    loader: () => import('../pages/huashi/HuashiPage').then((m) => ({ default: m.HuashiPage })),
  },
  {
    routeKey: 'lucky-three',
    paths: ['/lucky-three'],
    workspace: 'lucky-three',
    feature: 'lucky-three',
    title: '幸运三日签',
    documentTitle: '幸运三日签 · 本地工具台',
    loader: () =>
      import('../pages/lucky_three/LuckyThreePage').then((m) => ({ default: m.LuckyThreePage })),
  },
  {
    routeKey: 'recharge',
    paths: ['/recharge/', '/recharge'],
    workspace: 'recharge',
    feature: 'recharge',
    title: '周三充值日',
    documentTitle: '周三充值日 · 本地工具台',
    loader: () =>
      import('../pages/recharge/RechargePage').then((m) => ({ default: m.RechargePage })),
  },
  {
    routeKey: 'bill26',
    paths: ['/bill26'],
    workspace: 'bill26',
    feature: '',
    title: '年度通信人设',
    documentTitle: '年度通信人设 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '年度通信人设', path: '/bill26' }) }),
  },
  {
    routeKey: 'canvas-lottery',
    paths: ['/canvas-lottery'],
    workspace: 'canvas-lottery',
    feature: '',
    title: '画布抽奖',
    documentTitle: '画布抽奖 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '画布抽奖', path: '/canvas-lottery' }) }),
  },
  {
    routeKey: 'cloud-play',
    paths: ['/cloud-play'],
    workspace: 'cloud-play',
    feature: '',
    title: '移动云盘·趣玩AI与会员宠爱礼',
    documentTitle: '移动云盘·趣玩AI与会员宠爱礼 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '移动云盘·趣玩AI与会员宠爱礼', path: '/cloud-play' }) }),
  },
  {
    routeKey: 'cmread-yuekan',
    paths: ['/cmread-yuekan'],
    workspace: 'cmread-yuekan',
    feature: '',
    title: '咪咕悦看随行',
    documentTitle: '咪咕悦看随行 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '咪咕悦看随行', path: '/cmread-yuekan' }) }),
  },
  {
    routeKey: 'guandan',
    paths: ['/guandan'],
    workspace: 'guandan',
    feature: '',
    title: '全民掼蛋挑战赛',
    documentTitle: '全民掼蛋挑战赛 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '全民掼蛋挑战赛', path: '/guandan' }) }),
  },
  {
    routeKey: 'hebao',
    paths: ['/hebao'],
    workspace: 'hebao',
    feature: '',
    title: '和包活动',
    documentTitle: '和包活动 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '和包活动', path: '/hebao' }) }),
  },
  {
    routeKey: 'hotline-week',
    paths: ['/hotline-week'],
    workspace: 'hotline-week',
    feature: '',
    title: '热线七日礼',
    documentTitle: '热线七日礼 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '热线七日礼', path: '/hotline-week' }) }),
  },
  {
    routeKey: 'migu-video',
    paths: ['/migu-video'],
    workspace: 'migu-video',
    feature: '',
    title: '咪咕视频冰雪绽FUN',
    documentTitle: '咪咕视频冰雪绽FUN · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: '咪咕视频冰雪绽FUN', path: '/migu-video' }) }),
  },
  {
    routeKey: 'qwhd-gifts',
    paths: ['/qwhd-gifts'],
    workspace: 'qwhd-gifts',
    feature: '',
    title: 'QWHD 活动好礼',
    documentTitle: 'QWHD 活动好礼 · 本地工具台',
    loader: () => Promise.resolve({ default: makeLegacyActivityPage({ title: 'QWHD 活动好礼', path: '/qwhd-gifts' }) }),
  },
];

const ROUTE_BY_KEY = new Map<string, SpaRouteSpec>(SPA_ROUTES.map((r) => [r.routeKey, r]));
const ROUTE_BY_PATH = new Map<string, SpaRouteSpec>();
for (const route of SPA_ROUTES) {
  for (const path of route.paths) {
    ROUTE_BY_PATH.set(path, route);
  }
}

const resolvedComponents = new Map<string, ComponentType>();
const lazyComponents = new Map<string, LazyExoticComponent<ComponentType>>();

function getRouteComponent(routeKey: string): ComponentType {
  const ready = resolvedComponents.get(routeKey);
  if (ready) return ready;
  let lazyComp = lazyComponents.get(routeKey);
  if (!lazyComp) {
    const spec = ROUTE_BY_KEY.get(routeKey);
    if (!spec) {
      throw new Error(`Unknown route key: ${routeKey}`);
    }
    lazyComp = lazy(() =>
      spec
        .loader()
        .then((mod) => {
          resolvedComponents.set(routeKey, mod.default);
          lazyComponents.delete(routeKey);
          return mod;
        })
        .catch((error) => {
          lazyComponents.delete(routeKey);
          throw error;
        }),
    );
    lazyComponents.set(routeKey, lazyComp);
  }
  return lazyComp;
}

function applyRouteEnvironment(baseContext: PageContext, spec: SpaRouteSpec): void {
  const nextContext: PageContext = {
    ...baseContext,
    routeKey: spec.routeKey,
    workspace: spec.workspace,
    feature: spec.feature,
  };
  setRuntimePageContext(nextContext);
  document.body.dataset.workspace = spec.workspace;
  document.title = spec.documentTitle;
}

const CHUNK_ERROR_RE =
  /ChunkLoadError|Failed to fetch dynamically imported module|Importing a module script failed|error loading dynamically imported module/i;
const CHUNK_RELOAD_WINDOW_MS = 30_000;

export class ChunkErrorBoundary extends Component<
  { locationKey: string; onRetry?: () => void; children: ReactNode },
  { hasError: boolean; message: string }
> {
  state = { hasError: false, message: '' };

  static getDerivedStateFromError(error: Error): { hasError: boolean; message: string } {
    return {
      hasError: true,
      message: error?.message || '页面渲染出现异常。',
    };
  }

  componentDidCatch(error: Error, _info: ErrorInfo): void {
    if (!CHUNK_ERROR_RE.test(error?.message || '') && error?.name !== 'ChunkLoadError') {
      return;
    }
    const key = `ws:chunk-reload:${window.location.pathname}`;
    try {
      const last = Number(window.sessionStorage.getItem(key) || '0');
      const now = Date.now();
      if (!Number.isFinite(last) || now - last > CHUNK_RELOAD_WINDOW_MS) {
        window.sessionStorage.setItem(key, String(now));
        window.location.assign(window.location.href);
      }
    } catch {
      // Fall back to visible retry UI if sessionStorage is unavailable.
    }
  }

  componentDidUpdate(prevProps: { locationKey: string; onRetry?: () => void }): void {
    if (prevProps.locationKey !== this.props.locationKey && this.state.hasError) {
      this.setState({ hasError: false, message: '' });
    }
  }

  render(): ReactNode {
    if (!this.state.hasError) return this.props.children;
    return (
      <div
        role="alert"
        style={{
          margin: '32px auto',
          maxWidth: 520,
          padding: '20px 24px',
          borderRadius: 12,
          border: '1px solid var(--ws-line, #e2e8f0)',
          background: 'var(--ws-paper, #ffffff)',
          color: 'var(--ws-ink, #0f172a)',
        }}
      >
        <h3 style={{ margin: '0 0 8px', fontSize: 16 }}>当前页面加载失败</h3>
        <p style={{ margin: '0 0 16px', fontSize: 13, color: 'var(--ws-muted, #64748b)' }}>
          {this.state.message}
        </p>
        <div style={{ display: 'flex', gap: 8 }}>
          <button
            type="button"
            onClick={() => {
              this.props.onRetry?.();
              this.setState({ hasError: false, message: '' });
            }}
            style={{
              padding: '6px 14px',
              borderRadius: 8,
              border: 0,
              background: 'var(--ws-brand, #1677ff)',
              color: '#ffffff',
              cursor: 'pointer',
            }}
          >
            重试
          </button>
          <button
            type="button"
            onClick={() => window.location.reload()}
            style={{
              padding: '6px 14px',
              borderRadius: 8,
              border: '1px solid var(--ws-line, #cbd5e1)',
              background: 'transparent',
              color: 'var(--ws-ink, #0f172a)',
              cursor: 'pointer',
            }}
          >
            刷新页面
          </button>
        </div>
      </div>
    );
  }
}

interface LocationState {
  routeKey: string;
  pathname: string;
  search: string;
  hash: string;
  key: string;
  scrollTop: boolean;
}

function focusMainRegion(): void {
  const main = document.getElementById('workspace-main');
  if (!main) return;
  main.focus({ preventScroll: true });
}

function prefersReducedMotion(): boolean {
  return Boolean(window.matchMedia?.('(prefers-reduced-motion: reduce)').matches);
}

function hasActiveOverlay(): boolean {
  const overlays = document.querySelectorAll<HTMLElement>(
    '.ant-drawer-open, .ant-drawer-mask, .ant-modal-mask',
  );
  for (const el of overlays) {
    if (el.offsetParent !== null || window.getComputedStyle(el).display !== 'none') {
      return true;
    }
  }
  return false;
}

export interface WorkspaceAppProps {
  initialRouteKey: string;
  initialComponent: ComponentType;
}

export function WorkspaceApp({ initialRouteKey, initialComponent }: WorkspaceAppProps) {
  resolvedComponents.set(initialRouteKey, initialComponent);

  const baseContextRef = useRef<PageContext>(getInitialPageContext());
  const allowedSpaRoutesRef = useRef<Set<string> | null>(
    Array.isArray(baseContextRef.current.spaRoutes)
      ? new Set(baseContextRef.current.spaRoutes)
      : null,
  );
  const featuresRef = useRef<FeatureItem[]>([]);
  const navSeqRef = useRef(0);

  const makeLocation = (
    routeKey: string,
    pathname: string,
    search: string,
    hash: string,
    scrollTop: boolean,
  ): LocationState => ({
    routeKey,
    pathname,
    search,
    hash,
    key: `${routeKey}:${pathname}${search}${hash}`,
    scrollTop,
  });

  const [committed, setCommitted] = useState<LocationState>(() =>
    makeLocation(
      initialRouteKey,
      window.location.pathname,
      window.location.search,
      window.location.hash,
      false,
    ),
  );
  const [navTarget, setNavTarget] = useState<{
    routeKey: string;
    pathname: string;
    locationKey: string;
  }>(() => ({
    routeKey: initialRouteKey,
    pathname: window.location.pathname,
    locationKey: `${window.location.pathname}${window.location.search}${window.location.hash}`,
  }));
  const [retryNonce, setRetryNonce] = useState(0);

  const committedRef = useRef(committed);
  committedRef.current = committed;
  const activeRouteRef = useRef<{ cacheKey: string; component: ComponentType } | null>(null);

  const commitNavigation = useCallback(
    (spec: SpaRouteSpec, nextLoc: LocationState, skipViewTransition = false) => {
      const seq = ++navSeqRef.current;
      const canViewTransition =
        !skipViewTransition
        && typeof document.startViewTransition === 'function'
        && !prefersReducedMotion()
        && !hasActiveOverlay();

      if (!canViewTransition) {
        startTransition(() => {
          setCommitted(nextLoc);
        });
        window.requestAnimationFrame(() => {
          if (navSeqRef.current === seq) focusMainRegion();
        });
        return;
      }

      const commitWithTransition = () => {
        if (navSeqRef.current !== seq) return;
        if (hasActiveOverlay()) {
          startTransition(() => {
            setCommitted(nextLoc);
          });
          window.requestAnimationFrame(() => {
            if (navSeqRef.current === seq) focusMainRegion();
          });
          return;
        }
        const transition = document.startViewTransition!(() => {
          flushSync(() => {
            setCommitted(nextLoc);
          });
        });
        void transition.finished.finally(() => {
          if (navSeqRef.current === seq) focusMainRegion();
        });
      };

      if (resolvedComponents.has(spec.routeKey)) {
        commitWithTransition();
        return;
      }

      void spec
        .loader()
        .then((mod) => {
          resolvedComponents.set(spec.routeKey, mod.default);
          lazyComponents.delete(spec.routeKey);
          commitWithTransition();
        })
        .catch(() => {
          lazyComponents.delete(spec.routeKey);
          if (navSeqRef.current === seq) {
            startTransition(() => {
              setCommitted(nextLoc);
            });
          }
        });
    },
    [],
  );

  const resolveEligibleRoute = useCallback((pathname: string): SpaRouteSpec | null => {
    const spec = ROUTE_BY_PATH.get(pathname);
    if (!spec) return null;
    const allowed = allowedSpaRoutesRef.current;
    if (allowed && !allowed.has(spec.routeKey)) return null;
    if (spec.feature) {
      const feat = featuresRef.current.find((item) => item.id === spec.feature);
      if (feat && !feat.enabled) return null;
    }
    return spec;
  }, []);

  const navigate = useCallback(
    (rawUrl: string, options?: { skipViewTransition?: boolean }): boolean => {
      let target: URL;
      try {
        target = new URL(rawUrl, window.location.origin);
      } catch {
        return false;
      }
      if (target.origin !== window.location.origin) return false;

      const spec = resolveEligibleRoute(target.pathname);
      if (!spec) return false;

      const normalizedPath = spec.routeKey === 'recharge' ? '/recharge/' : target.pathname;
      const nextHref = `${normalizedPath}${target.search}${target.hash}`;
      const current = committedRef.current;

      if (
        normalizedPath === current.pathname
        && target.search === current.search
        && target.hash === current.hash
      ) {
        return true;
      }

      window.history.pushState(null, '', nextHref);
      applyRouteEnvironment(baseContextRef.current, spec);
      setNavTarget({ routeKey: spec.routeKey, pathname: normalizedPath, locationKey: nextHref });

      const nextLoc = makeLocation(spec.routeKey, normalizedPath, target.search, target.hash, true);
      commitNavigation(spec, nextLoc, Boolean(options?.skipViewTransition));
      return true;
    },
    [commitNavigation, resolveEligibleRoute],
  );

  useEffect(() => {
    registerSpaNavigator((url, options) => navigate(url, options));
    return () => registerSpaNavigator(null);
  }, [navigate]);

  useEffect(() => {
    const onDocumentClick = (event: MouseEvent) => {
      if (
        event.defaultPrevented
        || event.button !== 0
        || event.metaKey
        || event.ctrlKey
        || event.shiftKey
        || event.altKey
      ) {
        return;
      }
      const target = event.target as HTMLElement | null;
      const anchor = target?.closest<HTMLAnchorElement>('a[href]');
      if (!anchor) return;
      if (anchor.target && anchor.target !== '_self') return;
      if (anchor.hasAttribute('download')) return;
      const hrefAttr = anchor.getAttribute('href');
      if (!hrefAttr || hrefAttr.startsWith('#') || hrefAttr.startsWith('javascript:')) return;

      const skipViewTransition = Boolean(
        anchor.closest('.ant-layout-sider, .ant-drawer, .ant-modal'),
      );
      if (navigate(anchor.href, { skipViewTransition })) {
        event.preventDefault();
      }
    };

    const onPopState = () => {
      const spec = resolveEligibleRoute(window.location.pathname);
      if (!spec) {
        window.location.reload();
        return;
      }
      applyRouteEnvironment(baseContextRef.current, spec);
      setNavTarget({
        routeKey: spec.routeKey,
        pathname: window.location.pathname,
        locationKey: `${window.location.pathname}${window.location.search}${window.location.hash}`,
      });
      const nextLoc = makeLocation(
        spec.routeKey,
        window.location.pathname,
        window.location.search,
        window.location.hash,
        false,
      );
      commitNavigation(spec, nextLoc);
    };

    document.addEventListener('click', onDocumentClick);
    window.addEventListener('popstate', onPopState);
    return () => {
      document.removeEventListener('click', onDocumentClick);
      window.removeEventListener('popstate', onPopState);
    };
  }, [commitNavigation, navigate, resolveEligibleRoute]);

  useLayoutEffect(() => {
    if (committed.scrollTop) {
      window.scrollTo(0, 0);
    }
  }, [committed]);

  const activeSpec = ROUTE_BY_KEY.get(navTarget.routeKey) ?? ROUTE_BY_KEY.get(initialRouteKey)!;
  const routeCacheKey = `${committed.key}:${retryNonce}`;
  if (activeRouteRef.current?.cacheKey !== routeCacheKey) {
    activeRouteRef.current = {
      cacheKey: routeCacheKey,
      component: getRouteComponent(committed.routeKey),
    };
  }
  const ActiveComponent = activeRouteRef.current.component;

  return (
    <PersistentWorkspaceShell
      currentPath={navTarget.pathname}
      currentLocationKey={navTarget.locationKey}
      currentWorkspace={activeSpec.workspace}
      currentFeature={activeSpec.feature}
      defaultTitle={activeSpec.title}
      defaultParentTitle={activeSpec.parentTitle}
      onFeaturesSnapshot={(items) => {
        featuresRef.current = items;
      }}
    >
      <ChunkErrorBoundary
        locationKey={committed.key}
        onRetry={() => {
          lazyComponents.delete(committed.routeKey);
          setRetryNonce((n) => n + 1);
        }}
      >
        <Suspense fallback={null}>
          <ActiveComponent key={routeCacheKey} />
        </Suspense>
      </ChunkErrorBoundary>
    </PersistentWorkspaceShell>
  );
}

export function mountWorkspaceApp(routeKey: string, initialComponent: ComponentType): void {
  const root = document.getElementById('workspace-root');
  if (!root) return;
  createRoot(root).render(
    <StrictMode>
      <WorkspaceProviders>
        <WorkspaceApp initialRouteKey={routeKey} initialComponent={initialComponent} />
      </WorkspaceProviders>
    </StrictMode>,
  );
}
