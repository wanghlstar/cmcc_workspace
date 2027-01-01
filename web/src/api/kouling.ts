import { apiRequest } from '../core/http';

export interface KoulingPrize {
  prizeName?: string;
  winTime?: string;
  lxWord?: string;
  useStatus?: string;
}

export interface KoulingRecord {
  at?: string;
  state?: string;
  message?: string;
}

export interface KoulingObservation {
  code?: string;
  state_label?: string;
  word?: string;
  preview_word?: string;
  next_hint?: string;
  early_at?: string;
  queried_at?: string;
  win_records?: KoulingPrize[];
  history_records?: KoulingPrize[];
}

export interface KoulingGuessOption {
  text?: string;
  return_text?: string;
}

export interface KoulingGuess {
  word?: string;
  status?: string;
  reply?: string;
  confirm_reply?: string;
  options?: KoulingGuessOption[];
  asked_at?: string;
  early_sent_date?: string;
  early_word?: string;
  error?: string;
}

export interface KoulingSavedWord {
  word?: string;
  date?: string;
  token_ready?: boolean;
}

export interface KoulingAccount {
  id: string;
  name?: string;
  phone_masked?: string;
  status?: string;
  observation?: KoulingObservation;
  saved_word?: KoulingSavedWord;
  records?: KoulingRecord[];
  pending?: boolean;
  pending_detail?: { word?: string };
  running?: boolean;
  refreshing?: boolean;
  guess?: KoulingGuess;
  early_target?: string;
}

export interface KoulingSettings {
  enabled: boolean;
  fetch_time: string;
  submit_time: string;
  repeat_count: number;
  interval: number;
}

export interface KoulingStatus {
  accounts: KoulingAccount[];
  settings: KoulingSettings;
  campaign?: { rules?: string };
  warning?: string;
  server_time?: string;
}

export type KoulingRunKind = 'refresh' | 'prepare' | 'guess' | 'claim' | 'burst';

export function fetchKoulingStatus() {
  return apiRequest<KoulingStatus>('/api/lingxi-kouling/status');
}

export function runKouling(kind: KoulingRunKind, id: string | null) {
  return apiRequest<{ message?: string }>('/api/lingxi-kouling/run', {
    body: { kind, id },
  });
}

export function saveKoulingSettings(payload: KoulingSettings) {
  return apiRequest<{ message?: string }>('/api/lingxi-kouling/settings', {
    body: payload,
  });
}

export function saveKoulingGuessWord(id: string, word: string) {
  return apiRequest<{ word?: string; message?: string }>('/api/lingxi-kouling/guess-word', {
    body: { id, word },
  });
}

export function selectKoulingGuess(id: string, text: string) {
  return apiRequest<{ message?: string }>('/api/lingxi-kouling/guess-select', {
    body: { id, text },
  });
}
