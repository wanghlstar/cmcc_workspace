import { apiRequest } from '../core/http';
import type { AccountPublic, CouponReminderAccount } from './types';

export interface CouponItem {
  id: string;
  name: string;
  category: 'fee' | 'flow' | 'other' | string;
  amount?: string | number | null;
  unit?: string;
  expires_at?: string;
  status?: string;
  source?: string;
  description?: string;
  use_kind?: 'exchange' | 'recharge' | 'rights' | 'flow' | string;
  worth_recharging?: boolean;
  recharge_discount?: string;
}

export interface PendingCouponOrder {
  order_id: string;
  coupon_id?: string;
  coupon_name?: string;
  amount?: string;
  status_message?: string;
  expires_in?: number;
  _deadline?: number | null;
}

export interface CouponsAccountsResponse {
  accounts: AccountPublic[];
  reminders?: { accounts?: Record<string, CouponReminderAccount>; total?: number };
}

export interface CouponsListResponse {
  items: CouponItem[];
  pending_orders?: PendingCouponOrder[];
  page: number;
  total: number | null;
  has_more: boolean;
  reminder?: CouponReminderAccount;
  account?: AccountPublic;
}

export interface CouponNotice {
  title: string;
  content: string;
  published_at?: string;
  end_at?: string;
}

export interface CouponNoticesResponse {
  notices: CouponNotice[];
  checked_at?: number;
  stale?: boolean;
  message?: string;
}

export interface CouponRechargeChoice {
  value: string;
  label: string;
}

export interface CouponPrepareResponse {
  state?: 'accepted' | 'unconfirmed' | 'payment_required' | 'verification_required' | string;
  operation_id?: string;
  kind?: 'exchange' | 'recharge' | 'rights' | 'flow' | string;
  coupon_name?: string;
  coupon_amount?: string;
  coupon_unit?: string;
  account_masked?: string;
  description?: string;
  requires_sms?: boolean;
  choices?: CouponRechargeChoice[];
  verification?: string;
  challenge?: Record<string, string>;
  message?: string;
  can_retry?: boolean;
  coupon?: CouponItem;
  order?: PendingCouponOrder;
  account?: AccountPublic;
}

export interface CouponSmsWebhookConfig {
  url: string;
  token: string;
  header: string;
  sample: Record<string, string>;
  note: string;
}

export interface CouponSmsStatus {
  received: boolean;
  sms_code?: string;
  received_at?: number;
  sender?: string;
}

export interface CouponAutoSettings {
  enabled: boolean;
  clock: string;
  flow_enabled: boolean;
  fee_enabled: boolean;
  low_flow_enabled: boolean;
  low_flow_threshold_mb: number;
  low_flow_clock_1: string;
  low_flow_clock_2: string;
  low_flow_max_coupons: number;
  flow_cap_mb: number;
  small_max_mb: number;
  small_limit: number;
  large_limit: number;
  fee_amount: string;
  sms_timeout_seconds: number;
}

export interface CouponAutoState {
  date: string;
  flow_used_mb: number;
  small_count: number;
  large_count: number;
  status: string;
  message: string;
  last_run_at?: string | null;
  last_source?: string;
  unknown: string[];
  in_flight: string;
  schedule_date: string;
  history: Array<Record<string, unknown>>;
  progress?: Array<{ at?: string; text: string; tone?: string }>;
}

export interface CouponAutoResponse {
  accounts: Record<string, { settings: CouponAutoSettings; state: CouponAutoState }>;
  wecom: { configured: boolean; masked: string };
}

export interface CouponConfirmResponse {
  state?: 'accepted' | 'risk_required' | 'verification_required' | 'payment_required' | 'unknown' | string;
  sdk_server?: string;
  verification?: string;
  challenge?: Record<string, string>;
  order_id?: string;
  message?: string;
  account?: AccountPublic;
}

export interface CouponPaymentResponse {
  state?: 'verification_required' | 'closed' | 'order_status' | string;
  challenge?: Record<string, string>;
  payable?: boolean;
  amount?: string;
  credit_amount?: string | null;
  payment_url?: string;
  qr_image?: string;
  message?: string;
  account?: AccountPublic;
}

export interface CouponOrderActionResponse {
  state?: 'payment_required' | 'closed' | 'order_status' | string;
  order?: PendingCouponOrder;
  order_id?: string;
  amount?: string;
  credit_amount?: string;
  created_at_text?: string;
  status_description?: string;
  cancellable?: boolean;
  cancelled?: boolean;
  payable?: boolean;
  message?: string;
  account?: AccountPublic;
}

export function fetchCouponsAccounts(): Promise<CouponsAccountsResponse> {
  return apiRequest<CouponsAccountsResponse>('/api/coupons/accounts');
}

export function fetchCouponPending(
  loginId: string,
): Promise<{ pending_orders: PendingCouponOrder[]; account?: AccountPublic }> {
  const qs = new URLSearchParams({ login_id: loginId });
  return apiRequest<{ pending_orders: PendingCouponOrder[]; account?: AccountPublic }>(
    `/api/coupons/pending?${qs}`,
  );
}

export function fetchCouponsList(params: {
  loginId: string;
  state: string;
  page: number;
  sort: string;
}): Promise<CouponsListResponse> {
  const qs = new URLSearchParams({
    login_id: params.loginId,
    state: params.state,
    page: String(params.page),
    sort: params.sort,
  });
  return apiRequest<CouponsListResponse>(`/api/coupons?${qs}`);
}

export function fetchCouponNotices(): Promise<CouponNoticesResponse> {
  return apiRequest<CouponNoticesResponse>('/api/coupons/notices');
}

export function prepareCouponUse(payload: {
  login_id: string;
  coupon_id: string;
  retry?: boolean;
}): Promise<CouponPrepareResponse> {
  return apiRequest<CouponPrepareResponse>('/api/coupons/use/prepare', { body: payload });
}

export function sendCouponUseSms(
  operationId: string,
): Promise<{ message: string; account?: AccountPublic }> {
  return apiRequest<{ message: string; account?: AccountPublic }>('/api/coupons/use/sms', {
    body: { operation_id: operationId },
  });
}

export function confirmCouponUse(payload: {
  operation_id: string;
  sms_code?: string;
  charge_amount?: string;
  captcha_token?: string;
  prepare_risk?: boolean;
  risk_token?: string;
  risk_lid?: string;
}): Promise<CouponConfirmResponse> {
  return apiRequest<CouponConfirmResponse>('/api/coupons/use/confirm', { body: payload });
}

export function fetchCouponPayment(payload: {
  login_id: string;
  order_id: string;
  refresh?: boolean;
  captcha_token?: string;
}): Promise<CouponPaymentResponse> {
  return apiRequest<CouponPaymentResponse>('/api/coupons/use/payment', { body: payload });
}

export function postCouponOrderAction(payload: {
  login_id: string;
  order_id?: string;
  coupon_id?: string;
  action: 'status' | 'locked' | 'cancel';
}): Promise<CouponOrderActionResponse> {
  return apiRequest<CouponOrderActionResponse>('/api/coupons/use/order', { body: payload });
}

export function fetchCouponSmsWebhook(): Promise<CouponSmsWebhookConfig> {
  return apiRequest<CouponSmsWebhookConfig>('/api/coupons/sms-webhook');
}

export function fetchCouponUseSmsStatus(operationId: string): Promise<CouponSmsStatus> {
  const qs = new URLSearchParams({ operation_id: operationId });
  return apiRequest<CouponSmsStatus>(`/api/coupons/use/sms-status?${qs}`);
}

export function fetchCouponAuto(): Promise<CouponAutoResponse> {
  return apiRequest<CouponAutoResponse>('/api/coupons/auto');
}

export function saveCouponAutoSettings(
  payload: Record<string, unknown>,
): Promise<CouponAutoResponse> {
  return apiRequest<CouponAutoResponse>('/api/coupons/auto/settings', { body: payload });
}

export function runCouponAuto(login_id: string): Promise<{ state: string }> {
  return apiRequest<{ state: string }>('/api/coupons/auto/run', {
    body: { login_id },
  });
}

export interface CouponAutoWecomConfigResult {
  configured: boolean;
  masked: string;
}

export interface CouponAutoWecomTestResult {
  ok: boolean;
  error?: string;
}

export function saveCouponAutoWecom(payload: {
  url?: string;
  test?: boolean;
}): Promise<CouponAutoWecomConfigResult | CouponAutoWecomTestResult> {
  return apiRequest<CouponAutoWecomConfigResult | CouponAutoWecomTestResult>(
    '/api/coupons/auto/wecom',
    { body: payload },
  );
}
