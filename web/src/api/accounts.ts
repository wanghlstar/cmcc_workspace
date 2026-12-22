import { ApiError, apiRequest } from '../core/http';
import type { AccountPublic, LoginsResponse } from './types';

export interface LoginChallenge {
  id: string;
  [key: string]: unknown;
}

export interface SmsSendResponse {
  reused?: boolean;
  account?: AccountPublic;
  sms_request_id?: string;
  retry_after?: number;
  expires_in?: number;
  phone_masked?: string;
  sms_reused?: boolean;
  slider_required?: boolean;
  challenge?: LoginChallenge | null;
  app_login_complete?: boolean;
}

export interface LoginActionResponse {
  account?: AccountPublic;
  accounts?: AccountPublic[];
  message?: string;
}

export interface AccountErrorDetail {
  message: string;
  code: string;
  retryAfter: number;
  challenge: LoginChallenge | null;
  sms: SmsSendResponse | null;
  appLoginComplete: boolean;
}

export function extractAccountError(error: unknown): AccountErrorDetail {
  if (error instanceof ApiError) {
    const challenge =
      error.data.challenge && typeof error.data.challenge === 'object'
        ? (error.data.challenge as LoginChallenge)
        : null;
    const sms =
      error.data.sms && typeof error.data.sms === 'object'
        ? (error.data.sms as SmsSendResponse)
        : null;
    return {
      message: error.message,
      code: error.code,
      retryAfter: error.retryAfter,
      challenge,
      sms,
      appLoginComplete: error.data.app_login_complete === true,
    };
  }
  return {
    message: error instanceof Error ? error.message : '操作失败，请重试。',
    code: '',
    retryAfter: 0,
    challenge: null,
    sms: null,
    appLoginComplete: false,
  };
}

export function fetchLogins(): Promise<LoginsResponse> {
  return apiRequest<LoginsResponse>('/api/logins');
}

export function sendLoginSms(payload: {
  phone: string;
  resend?: boolean;
  sms_request_id?: string;
}): Promise<SmsSendResponse> {
  return apiRequest<SmsSendResponse>('/api/logins/sms', { body: payload });
}

export function sendReloginSms(payload: {
  id: string;
  force: true;
  resend?: boolean;
  sms_request_id?: string;
}): Promise<SmsSendResponse> {
  return apiRequest<SmsSendResponse>('/api/logins/relogin/sms', { body: payload });
}

export function parseDeviceHar(har: string): Promise<{ device: string; phone?: string }> {
  return apiRequest<{ device: string; phone?: string }>('/api/logins/parse-har', { body: { har } });
}

export function submitDeviceLogin(payload: {
  phone: string;
  name: string;
  device: string;
}): Promise<LoginActionResponse> {
  return apiRequest<LoginActionResponse>('/api/logins/auto', { body: payload });
}

export function submitLogin(payload: {
  phone: string;
  name: string;
  code: string;
  sms_request_id?: string;
  risk_token?: string;
  challenge_id?: string;
}): Promise<LoginActionResponse> {
  return apiRequest<LoginActionResponse>('/api/logins/login', { body: payload });
}

export function submitRelogin(payload: {
  id: string;
  force: true;
  code: string;
  sms_request_id?: string;
  risk_token?: string;
  challenge_id?: string;
}): Promise<LoginActionResponse> {
  return apiRequest<LoginActionResponse>('/api/logins/relogin', { body: payload });
}

export function renameLogin(id: string, name: string): Promise<LoginActionResponse> {
  return apiRequest<LoginActionResponse>('/api/logins/rename', { body: { id, name } });
}

export function checkLogin(id: string): Promise<LoginActionResponse> {
  return apiRequest<LoginActionResponse>('/api/logins/check', { body: { id } });
}

export function logoutLogin(id: string): Promise<LoginActionResponse> {
  return apiRequest<LoginActionResponse>('/api/logins/logout', { body: { id } });
}
