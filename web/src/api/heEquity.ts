import { apiRequest } from '../core/http';

export interface HeEquitySlot {
  time: string;
  state?: string;
  message?: string;
  updated?: string;
  attempts?: number;
}

export interface HeEquityAccount {
  id: string;
  phone_masked: string;
  name?: string;
  status?: string;
  bound?: boolean;
  auto_enabled?: boolean;
  level?: string;
  amount?: number;
  state: string;
  message?: string;
  updated?: string;
  running?: boolean;
  has_credentials?: boolean;
  slots?: HeEquitySlot[];
}

export interface HeEquityStatus {
  settings: { enabled: boolean; times: string[]; lead_seconds?: number };
  accounts: HeEquityAccount[];
  server_time?: string;
  warning?: string;
  batch_running?: boolean;
  today?: string;
  is_wednesday?: boolean;
  date_text?: string;
}

export function fetchHeEquityStatus(): Promise<HeEquityStatus> {
  return apiRequest<HeEquityStatus>('/api/he-equity/status');
}

export function importHeEquityAccounts(text: string, id?: string) {
  return apiRequest<{ message?: string; warning?: string; accounts?: number }>('/api/he-equity/accounts', {
    body: id ? { text, id } : { text },
  });
}

export function deleteHeEquityAccount(id: string) {
  return apiRequest<{ message?: string }>('/api/he-equity/accounts/delete', { body: { id } });
}

export function runHeEquityAccount(id?: string) {
  return apiRequest<{ message?: string; state?: string }>('/api/he-equity/run', {
    body: id ? { id } : {},
  });
}

export function saveHeEquitySettings(payload: { enabled: boolean; times: string[]; lead_seconds?: number }) {
  return apiRequest<{ message?: string; settings?: HeEquityStatus['settings'] }>('/api/he-equity/settings', {
    body: payload,
  });
}
