import type { theme as antdTheme } from 'antd';
import type { LoginChallenge } from '../../api/accounts';

export const PHONE_RE = /^1[3-9]\d{9}$/;
export const CODE_RE = /^\d{6}$/;

export type PoolFilter = 'all' | 'active' | 'attention';

export interface FeedbackNotice {
  type: 'info' | 'success' | 'error';
  text: string;
}

export interface SmsAttempt {
  requestId: string;
  readyAt: number;
  expiresAt: number;
  sliderRequired: boolean;
  challenge: LoginChallenge | null;
  captchaConsumed: boolean;
  paused: boolean;
  sliderMessage: string;
  loginComplete: boolean;
}

export interface AccountTone {
  accent: string;
  avatarBg: string;
  avatarBorder: string;
  avatarColor: string;
  isError: boolean;
}

export type AccountThemeToken = ReturnType<typeof antdTheme.useToken>['token'];

export function isAttentionStatus(status: string): boolean {
  return status === 'login_required' || status === 'retry' || status === 'missing';
}

export function getPhoneTail(phoneMasked: string): string {
  const match = phoneMasked.match(/(\d{2})$/);
  return match ? match[1]! : '';
}

export function getAccountTone(status: string, token: AccountThemeToken): AccountTone {
  if (status === 'active') {
    return {
      accent: token.colorSuccess,
      avatarBg: token.colorSuccessBg,
      avatarBorder: token.colorSuccessBorder,
      avatarColor: token.colorSuccessText,
      isError: false,
    };
  }
  if (status === 'login_required' || status === 'missing') {
    return {
      accent: token.colorError,
      avatarBg: token.colorErrorBg,
      avatarBorder: token.colorErrorBorder,
      avatarColor: token.colorErrorText,
      isError: true,
    };
  }
  if (status === 'retry') {
    return {
      accent: token.colorWarning,
      avatarBg: token.colorWarningBg,
      avatarBorder: token.colorWarningBorder,
      avatarColor: token.colorWarningText,
      isError: false,
    };
  }
  if (status === 'restoring') {
    return {
      accent: token.colorPrimary,
      avatarBg: token.colorPrimaryBg,
      avatarBorder: token.colorPrimaryBorder,
      avatarColor: token.colorPrimaryText,
      isError: false,
    };
  }
  return {
    accent: token.colorTextQuaternary,
    avatarBg: token.colorFillTertiary,
    avatarBorder: token.colorBorderSecondary,
    avatarColor: token.colorTextSecondary,
    isError: false,
  };
}

// 一次现签后一分钟内不再重复请求（后端同样有 60 秒复用窗口）
export const CHECK_COOLDOWN_MS = 60_000;
