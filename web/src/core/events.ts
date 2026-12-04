import type { AccountPublic } from '../api/types';

export interface OpenAccountManagerDetail {
  loginId?: string;
  reloginId?: string;
  message?: string;
}

export const WORKSPACE_EVENTS = {
  accountsChanged: 'accounts-changed',
  sharedAccountsChanged: 'shared-accounts-changed',
  featuresChanged: 'features-changed',
  platformsChanged: 'platforms-changed',
  memberBenefitsChanged: 'member-benefits-changed',
  netAgeCountsChanged: 'net-age-counts-changed',
  couponRemindersChanged: 'coupon-reminders-changed',
  openAccountManager: 'open-account-manager',
} as const;

declare global {
  interface Window {
    publishAccountsChanged?: () => void;
    requestSharedRelogin?: (id: string) => Promise<AccountPublic | null>;
    __LINGXI_ACCOUNT_BRIDGE_MOUNTED__?: boolean;
    __LINGXI_ACCOUNT_BRIDGE__?: {
      openAccountManager: (detail?: OpenAccountManagerDetail) => Promise<void>;
      requestSharedRelogin: (id: string) => Promise<AccountPublic | null>;
    };
  }
}

let sharedAccountChannel: BroadcastChannel | null = null;
let broadcastInitialized = false;

export function ensureAccountsBroadcast(): void {
  if (broadcastInitialized) return;
  broadcastInitialized = true;
  if (typeof BroadcastChannel === 'function') {
    sharedAccountChannel = new BroadcastChannel('shared-app-accounts');
    sharedAccountChannel.onmessage = (event) => {
      if (event.data?.type === 'accounts-changed') {
        window.dispatchEvent(new Event(WORKSPACE_EVENTS.accountsChanged));
      }
    };
  }
  window.publishAccountsChanged = () => {
    sharedAccountChannel?.postMessage({ type: 'accounts-changed' });
    window.dispatchEvent(new Event(WORKSPACE_EVENTS.accountsChanged));
  };
}

export function publishAccountsChanged(): void {
  ensureAccountsBroadcast();
  window.publishAccountsChanged?.();
}

export function buildAccountManagerUrl(detail: OpenAccountManagerDetail = {}): string {
  const params = new URLSearchParams();
  if (detail.reloginId) {
    params.set('relogin', detail.reloginId);
  } else if (detail.loginId) {
    params.set('focus', detail.loginId);
  }
  if (detail.message) {
    params.set('message', detail.message);
  }
  const pathname = window.location.pathname || '/';
  if (pathname !== '/accounts') {
    params.set('return', `${pathname}${window.location.search}${window.location.hash}`);
  }
  const qs = params.toString();
  return qs ? `/accounts?${qs}` : '/accounts';
}

export interface SpaNavigateOptions {
  skipViewTransition?: boolean;
}

let spaNavigator: ((url: string, options?: SpaNavigateOptions) => boolean) | null = null;

export function registerSpaNavigator(
  handler: ((url: string, options?: SpaNavigateOptions) => boolean) | null,
): void {
  spaNavigator = handler;
}

export function navigateWorkspace(url: string, options?: SpaNavigateOptions): void {
  if (spaNavigator?.(url, options)) return;
  window.location.assign(url);
}

export function openAccountManager(detail: OpenAccountManagerDetail = {}): void {
  navigateWorkspace(buildAccountManagerUrl(detail));
}

export function subscribeWindowEvents(
  events: readonly string[],
  handler: () => void,
): () => void {
  for (const name of events) {
    window.addEventListener(name, handler);
  }
  return () => {
    for (const name of events) {
      window.removeEventListener(name, handler);
    }
  };
}
