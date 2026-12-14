import type {
  CouponItem,
  CouponOrderActionResponse,
  CouponPaymentResponse,
  CouponPrepareResponse,
} from '../../api/coupons';
import type { AccountPublic } from '../../api/types';
import { ApiError } from '../../core/http';
import { ALIPAY_URL_RE, USE_NAMES } from './couponConstants';
import type { CouponModalMode } from './couponConstants';

export type CouponFlowView = 'prepare' | 'payment' | 'locked';
export type ReloginResumeStep = 'prepare' | 'payment' | 'status' | 'locked' | 'cancel';
export type CouponProgressTone = 'info' | 'ok' | 'bad';
export interface CouponProgressEvent {
  id: number;
  text: string;
  tone?: CouponProgressTone;
}
export interface CouponProgressNotice extends CouponProgressEvent {
  reset?: boolean;
  title?: string;
}

export interface CouponPaymentData {
  amount?: string;
  creditAmount?: string | null;
  paymentUrl?: string;
  qrImage?: string;
}

export interface UseCouponUseFlowParams {
  mode: CouponModalMode | null;
  loginId: string;
  onClose: (refreshNeeded: boolean) => void;
  onSuccessToast: (prefix: string, message: string) => void;
  onApplyAccount: (account: AccountPublic | undefined, accountId: string) => void;
  onOrderClosed: (orderId: string) => void;
  onOrderStatusUpdated: (orderId: string, statusMessage: string) => void;
  onProgress?: (event: CouponProgressNotice) => void;
}

export const INITIAL_FLOW = {
  view: 'prepare' as CouponFlowView,
  title: '使用卡券',
  busy: false,
  confirming: false,
  submitted: false,
  operation: null as CouponPrepareResponse | null,
  recheck: null as { expired?: boolean; canRetry?: boolean } | null,
  smsCode: '',
  smsSent: false,
  chargeAmount: '',
  captchaChallenge: null as Record<string, string> | null,
  captchaRequired: false,
  paymentOrderId: '',
  orderPayable: true,
  paymentData: null as CouponPaymentData | null,
  lockedOrderId: '',
  lockedMeta: [] as Array<[string, string]>,
  confirmCancelOpen: false,
  reloginResume: null as ReloginResumeStep | null,
  reloginReason: '',
  infoMessage: '',
  errorMessage: '',
};

export type CouponFlowState = typeof INITIAL_FLOW;

export interface FlowRequestConfig<T> {
  gen: number;
  resume: ReloginResumeStep;
  start: Partial<CouponFlowState>;
  request: () => Promise<T>;
  onSuccess: (res: T) => void | Promise<void>;
  errorFallback: string;
  errorPatch?: Partial<CouponFlowState>;
  beforeCatch?: Partial<CouponFlowState>;
  onError?: (error: unknown) => void;
}

const RETRYABLE_CONFIRM_CODES = new Set([
  'SMS_REQUIRED',
  '510002',
  '510003',
  'INVALID_AMOUNT',
  'RISK_INITIALIZATION_FAILED',
]);

export function errMsg(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}

export function buildLockedMeta(res: CouponOrderActionResponse): Array<[string, string]> {
  const rows: Array<[string, string]> = [];
  if (res.order_id) rows.push(['关联订单', res.order_id]);
  if (res.amount) {
    const amountLabel =
      res.credit_amount && res.credit_amount !== res.amount
        ? `面额 ${res.amount} 元（到账 ${res.credit_amount} 元）`
        : `${res.amount} 元`;
    rows.push(['订单金额', amountLabel]);
  }
  if (res.created_at_text) rows.push(['下单时间', res.created_at_text]);
  if (res.status_description) rows.push(['官方状态', res.status_description]);
  return rows;
}

export function buildModeInitState(mode: CouponModalMode): CouponFlowState {
  if (mode.kind === 'use') {
    return {
      ...INITIAL_FLOW,
      view: 'prepare',
      title: USE_NAMES[mode.item.use_kind ?? ''] || '使用卡券',
    };
  }
  if (mode.kind === 'payment') {
    return {
      ...INITIAL_FLOW,
      view: 'payment',
      title: '支付宝付款',
      paymentOrderId: mode.order.order_id,
      orderPayable: !mode.order.status_message,
      submitted: true,
    };
  }
  return { ...INITIAL_FLOW, view: 'locked', title: '核对原订单', submitted: true };
}

export function buildReloginPatch(
  resume: ReloginResumeStep,
  hasPaymentOrder: boolean,
  reason: string,
): Partial<CouponFlowState> {
  return {
    reloginResume: resume,
    reloginReason: reason,
    captchaRequired: false,
    captchaChallenge: null,
    errorMessage: '',
    paymentData: null,
    ...(resume === 'prepare' ? { operation: null, smsCode: '', smsSent: false } : {}),
    infoMessage: hasPaymentOrder
      ? resume === 'payment'
        ? '订单已保留，可用当前账号重新获取这笔订单的支付宝链接。'
        : '订单已保留。恢复登录后继续当前操作。'
      : '恢复登录后重新读取此券，核对后再确认用券。',
  };
}

export function buildOrderOutcomePatch(res: {
  state?: string;
  payable?: boolean;
  message?: string;
}): Partial<CouponFlowState> {
  const payable = res.payable === true;
  return {
    orderPayable: payable,
    ...(payable ? {} : { captchaRequired: false, captchaChallenge: null, paymentData: null }),
    ...(res.state === 'closed' ? { paymentOrderId: '' } : {}),
    infoMessage: res.message || '',
  };
}

export function buildVerificationPatch(
  challenge: Record<string, string> | undefined,
  infoMessage: string,
  extra?: Partial<CouponFlowState>,
): Partial<CouponFlowState> {
  return {
    captchaRequired: true,
    captchaChallenge: challenge ?? null,
    infoMessage,
    ...extra,
  };
}

export function buildPaymentDataPatch(res: CouponPaymentResponse): Partial<CouponFlowState> {
  const paymentUrl =
    res.payment_url && ALIPAY_URL_RE.test(res.payment_url) ? res.payment_url : '';
  return {
    paymentData: {
      amount: res.amount,
      creditAmount: res.credit_amount,
      paymentUrl,
      qrImage: res.qr_image,
    },
    infoMessage: '',
  };
}

export function buildLockedResultPatch(res: CouponOrderActionResponse): Partial<CouponFlowState> {
  return {
    lockedOrderId: res.cancellable ? res.order_id || '' : '',
    lockedMeta: buildLockedMeta(res),
    infoMessage: res.message || '',
  };
}

export function buildUnconfirmedPatch(prepared: CouponPrepareResponse): Partial<CouponFlowState> {
  return {
    operation: null,
    recheck: { canRetry: Boolean(prepared.can_retry) },
    infoMessage: prepared.message || '上次提交结果待核实。',
  };
}

export function buildPrepareReadyPatch(
  prepared: CouponPrepareResponse,
  item: CouponItem,
): Partial<CouponFlowState> {
  return {
    operation: prepared,
    title: USE_NAMES[prepared.kind ?? ''] || USE_NAMES[item.use_kind ?? ''] || '使用卡券',
    chargeAmount: prepared.choices?.[0]?.value ?? '',
    infoMessage: prepared.message || '核对后点击确认才会提交用券。',
    ...(prepared.state === 'verification_required' && prepared.verification === 'captcha'
      ? { captchaRequired: true, captchaChallenge: prepared.challenge ?? null }
      : {}),
  };
}

export function buildConfirmErrorPatch(error: unknown): Partial<CouponFlowState> {
  const apiErr = error instanceof ApiError ? error : null;
  if (apiErr?.code === 'OPERATION_MISSING' || apiErr?.code === 'OPERATION_EXPIRED') {
    return {
      operation: null,
      submitted: false,
      confirming: false,
      captchaRequired: false,
      captchaChallenge: null,
      smsCode: '',
      smsSent: false,
      recheck: { expired: true },
      infoMessage: '原用券会话已结束，请重新准备并核对当前方案后再确认。',
      errorMessage: apiErr.message,
    };
  }
  if (apiErr?.code === 'CAPTCHA_REQUIRED') {
    return {
      submitted: false,
      captchaRequired: true,
      captchaChallenge: null,
      infoMessage: '正在等待中国移动官方验证，通过后会自动继续。',
    };
  }
  return {
    ...(apiErr && RETRYABLE_CONFIRM_CODES.has(apiErr.code) ? { submitted: false } : {}),
    errorMessage:
      apiErr && (apiErr.status || apiErr.code === 'RISK_INITIALIZATION_FAILED')
        ? apiErr.message
        : '提交结果待核实，请先在中国移动 APP 中查看，本页不会自动重试。',
  };
}
