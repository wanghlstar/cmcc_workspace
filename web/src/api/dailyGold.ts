import { apiRequest } from '../core/http';

export interface DailyGoldPrize {
  name?: string;
  status?: string;
  received_at?: string;
}

export interface DailyGoldRecord {
  at?: string;
  state?: string;
  message?: string;
  prizes?: DailyGoldPrize[];
}

export interface DailyGoldObservation {
  date?: string;
  signed?: boolean;
  remaining?: number;
  eligible?: boolean;
  prizes?: DailyGoldPrize[];
}

export interface DailyGoldAccount {
  id: string;
  name?: string;
  phone_masked?: string;
  status?: string;
  observation?: DailyGoldObservation;
  running?: boolean;
  next_run?: string | null;
  last_result?: DailyGoldRecord;
  records?: DailyGoldRecord[];
  activity_login_required?: boolean;
}

export interface DailyGoldSettings {
  enabled: boolean;
  start_time: string;
  repeat_count: number;
  interval_seconds: number;
}

export interface DailyGoldCampaign {
  active?: boolean;
  ended?: boolean;
  end_at?: string | null;
  rules_text?: string;
  [key: string]: unknown;
}

export interface DailyGoldStatus {
  accounts: DailyGoldAccount[];
  settings: DailyGoldSettings;
  campaign: DailyGoldCampaign;
  server_time?: string;
  warning?: string;
}

export type DailyGoldRunKind = 'refresh' | 'signin';

export function fetchDailyGoldStatus() {
  return apiRequest<DailyGoldStatus>('/api/daily-gold/status');
}

export function refreshDailyGold() {
  return apiRequest<{ message?: string }>('/api/daily-gold/refresh', { body: {} });
}

export function runDailyGold(id: string, kind: DailyGoldRunKind) {
  return apiRequest<{ message?: string }>('/api/daily-gold/run', {
    body: { id, kind },
  });
}

export function saveDailyGoldSettings(payload: DailyGoldSettings) {
  return apiRequest<{ message?: string }>('/api/daily-gold/settings', {
    body: payload,
  });
}
