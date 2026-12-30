import {
  AppstoreOutlined,
  CalendarOutlined,
  CheckSquareOutlined,
  ClockCircleOutlined,
  CrownOutlined,
  FileSearchOutlined,
  GiftOutlined,
  MessageOutlined,
  SettingOutlined,
  StarOutlined,
  TeamOutlined,
  WalletOutlined,
} from '@ant-design/icons';
import { Menu } from 'antd';
import type { MenuProps } from 'antd';
import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import type { FeatureItem } from '../api/types';
import { navigateWorkspace } from '../core/events';

export interface NavigationMenuProps {
  currentPath: string;
  currentWorkspace: string;
  features: FeatureItem[];
  collapsed?: boolean;
  onNavigate?: () => void;
}

interface BuiltinNavEntry {
  key: string;
  featureId?: string;
  label: string;
  href?: string;
  icon: ReactNode;
  children?: Array<{
    key: string;
    label: string;
    href: string;
    featureId: string;
  }>;
}

const BUILTIN_ITEMS: BuiltinNavEntry[] = [
  {
    key: 'lingxi-group',
    featureId: 'lingxi',
    label: '灵犀对话',
    icon: <MessageOutlined />,
    children: [
      { key: '/lingxi', label: '即时对话', href: '/lingxi', featureId: 'lingxi' },
      { key: '/lingxi/tasks', label: '定时发送', href: '/lingxi/tasks', featureId: 'lingxi' },
    ],
  },
  {
    key: '/star-day',
    featureId: 'star-day',
    label: '星动日',
    href: '/star-day',
    icon: <StarOutlined />,
  },
  {
    key: '/net-age',
    featureId: 'net-age',
    label: '网龄',
    href: '/net-age',
    icon: <CalendarOutlined />,
  },
  {
    key: '/recharge/',
    featureId: 'recharge',
    label: '周三充值日',
    href: '/recharge/',
    icon: <ClockCircleOutlined />,
  },
  {
    key: '/checkin',
    featureId: 'checkin',
    label: '签到有礼',
    href: '/checkin',
    icon: <CheckSquareOutlined />,
  },
  {
    key: '/monthly-coupon',
    featureId: 'monthly-coupon',
    label: '每月话费券',
    href: '/monthly-coupon',
    icon: <GiftOutlined />,
  },
  {
    key: '/coupons',
    featureId: 'coupons',
    label: '我的卡券',
    href: '/coupons',
    icon: <WalletOutlined />,
  },
  {
    key: 'rights-group',
    featureId: 'mobile-rights',
    label: '我的权益',
    icon: <CrownOutlined />,
    children: [
      { key: '/mobile-rights', label: '权益领取', href: '/mobile-rights', featureId: 'mobile-rights' },
      {
        key: '/member-benefits',
        label: '会员领取',
        href: '/member-benefits',
        featureId: 'member-benefits',
      },
    ],
  },
  {
    key: '/information',
    featureId: 'bills',
    label: '信息查询',
    href: '/information',
    icon: <FileSearchOutlined />,
  },
];

function renderMenuLabel(
  text: string,
  href: string | undefined,
  onNavigate?: () => void,
): ReactNode {
  if (!href) return text;
  return (
    <a
      href={href}
      onClick={onNavigate}
      style={{ color: 'inherit', textDecoration: 'none' }}
    >
      {text}
    </a>
  );
}

export function NavigationMenu({
  currentPath,
  currentWorkspace,
  features,
  collapsed = false,
  onNavigate,
}: NavigationMenuProps) {
  const featureById = new Map(features.map((item) => [item.id, item]));
  const positionByHome = new Map(features.map((item, idx) => [item.home, idx]));
  const hrefByKey = new Map<string, string>([
    ['/', '/'],
    ['/accounts', '/accounts'],
    ['/platforms', '/platforms'],
  ]);

  const dynamicPlatforms = features.filter(
    (item) => item.can_delete && item.active && item.navigation !== 'checkin',
  );

  const sortableEntries: Array<{ order: number; item: NonNullable<MenuProps['items']>[number] }> =
    [];

  for (const entry of BUILTIN_ITEMS) {
    const firstHome = entry.href ?? entry.children?.[0]?.href ?? '';
    const order = positionByHome.get(firstHome) ?? positionByHome.size;

    if (entry.children) {
      const enabledChildren = entry.children.filter((child) => {
        const feat = featureById.get(child.featureId);
        return !feat || feat.enabled;
      });
      if (enabledChildren.length === 0) continue;
      const subItems: NonNullable<MenuProps['items']> = enabledChildren.map((child) => {
        hrefByKey.set(child.key, child.href);
        return {
          key: child.key,
          label: renderMenuLabel(child.label, child.href, onNavigate),
        };
      });
      sortableEntries.push({
        order,
        item: {
          key: entry.key,
          icon: entry.icon,
          label: entry.label,
          children: subItems,
        },
      });
    } else {
      const feat = entry.featureId ? featureById.get(entry.featureId) : undefined;
      if (feat && !feat.enabled) continue;
      if (entry.href) {
        hrefByKey.set(entry.key, entry.href);
      }
      sortableEntries.push({
        order,
        item: {
          key: entry.key,
          icon: entry.icon,
          label: renderMenuLabel(entry.label, entry.href, onNavigate),
        },
      });
    }
  }

  for (const platform of dynamicPlatforms) {
    hrefByKey.set(platform.home, platform.home);
    const order = positionByHome.get(platform.home) ?? positionByHome.size;
    sortableEntries.push({
      order,
      item: {
        key: platform.home,
        icon: <GiftOutlined />,
        label: renderMenuLabel(platform.title, platform.home, onNavigate),
      },
    });
  }

  sortableEntries.sort((a, b) => a.order - b.order);

  const selectedKey =
    currentWorkspace === 'home'
      ? '/'
      : currentWorkspace === 'accounts'
        ? '/accounts'
        : currentWorkspace === 'lingxi-tasks'
          ? '/lingxi/tasks'
          : currentWorkspace === 'bills'
            ? '/information'
            : currentWorkspace === 'recharge' || currentPath === '/recharge'
              ? '/recharge/'
              : currentPath;

  const activeGroupKey =
    selectedKey === '/lingxi' || selectedKey === '/lingxi/tasks'
      ? 'lingxi-group'
      : selectedKey === '/mobile-rights' || selectedKey === '/member-benefits'
        ? 'rights-group'
        : null;

  const [expandedOpenKeys, setExpandedOpenKeys] = useState<string[]>(() =>
    activeGroupKey ? [activeGroupKey] : [],
  );
  const [popupOpenKeys, setPopupOpenKeys] = useState<string[]>([]);

  useEffect(() => {
    if (!activeGroupKey) return;
    setExpandedOpenKeys((prev) => (prev.includes(activeGroupKey) ? prev : [...prev, activeGroupKey]));
  }, [activeGroupKey]);

  useEffect(() => {
    setPopupOpenKeys([]);
  }, [collapsed, selectedKey]);

  const items: MenuProps['items'] = [
    {
      key: '/',
      icon: <AppstoreOutlined />,
      label: renderMenuLabel('工作台', '/', onNavigate),
    },
    ...sortableEntries.map((entry) => entry.item),
    { type: 'divider' },
    {
      key: '/accounts',
      icon: <TeamOutlined />,
      label: renderMenuLabel('登录账号管理', '/accounts', onNavigate),
    },
    {
      key: '/platforms',
      icon: <SettingOutlined />,
      label: renderMenuLabel('平台管理', '/platforms', onNavigate),
    },
  ];

  const handleMenuClick: MenuProps['onClick'] = ({ key, domEvent }) => {
    if (collapsed) {
      setPopupOpenKeys([]);
    }
    const target = domEvent.target as HTMLElement | null;
    if (target?.closest('a[href]')) return;
    const href = hrefByKey.get(key);
    if (!href) return;
    if ('metaKey' in domEvent && (domEvent.metaKey || domEvent.ctrlKey)) {
      window.open(href, '_blank', 'noopener');
      return;
    }
    onNavigate?.();
    navigateWorkspace(href, { skipViewTransition: true });
  };

  return (
    <Menu
      theme="dark"
      mode="inline"
      selectedKeys={[selectedKey]}
      openKeys={collapsed ? popupOpenKeys : expandedOpenKeys}
      onOpenChange={collapsed ? setPopupOpenKeys : setExpandedOpenKeys}
      onClick={handleMenuClick}
      items={items}
      style={{ borderInlineEnd: 0, background: 'transparent' }}
    />
  );
}
