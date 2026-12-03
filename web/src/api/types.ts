import type { FeatureItem, NetworkSidebarSnapshot } from '../core/meta';

export type { FeatureItem, NetworkSidebarSnapshot };

export type AccountStatus = 'active' | 'restoring' | 'retry' | 'login_required' | string;

export interface AccountPublic {
  id: string;
  name: string;
  phone_masked: string;
  logged_in: boolean;
  created_at?: number;
  status: AccountStatus;
  checked_at?: number | string | null;
  message?: string;
  device?: string;
  credential_revision?: number;
}

export interface LoginsResponse {
  accounts: AccountPublic[];
  active_id: string;
  storage: 'sqlite' | 'memory' | string;
  warning: string;
}

export interface FeaturesResponse {
  features: FeatureItem[];
  default_order: string[];
}

export interface CouponReminderAccount {
  count: number;
  unpriced?: number;
  checked_at?: string;
}

export interface NavigationIssuesResponse {
  counts: Record<string, number>;
  coupon_reminders: {
    accounts: Record<string, CouponReminderAccount>;
    total: number;
  };
  member_benefit_counts: Record<string, number>;
  net_age_counts: Record<string, number>;
  checked_at: string;
}

export interface ReleaseAsset {
  name: string;
  platform: string;
  url: string;
  size: number;
}

export interface ReleaseInfo {
  version: string;
  tag: string;
  title: string;
  notes: string;
  published_at: string | null;
  url: string;
  assets: ReleaseAsset[];
  source_url: string;
}

export interface UpdateStatus {
  current_version: string;
  platform: 'windows' | 'android' | 'source' | string;
  available: boolean;
  checking: boolean;
  checked_at: number;
  next_check_at: number;
  error: string;
  retry_after: number;
  release: ReleaseInfo | null;
  recommended: { platform: string; name: string; url: string } | null;
  releases_url: string;
}

export interface NetworkStatus extends NetworkSidebarSnapshot {
  port: number;
  managed: boolean;
  port_editable: boolean;
  restart_required: boolean;
  applying: boolean;
  dynamic: boolean;
  warning: string;
  address_warning?: string;
  local: string[];
  ipv4: string[];
  ipv6: string[];
}

export interface RechargeJobSummary {
  enabled: boolean;
  state: string;
  next_run_at?: string;
  updated_at?: string;
}

export interface RechargeAccountsSummary {
  accounts: Array<{ id: string; name: string; phone?: string; authenticated?: boolean }>;
  jobs: Record<string, RechargeJobSummary>;
  warning?: string;
  automatic?: boolean;
  prepare_time?: string;
  run_time?: string;
  server_time?: string;
}
