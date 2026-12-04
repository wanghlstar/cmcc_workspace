import { apiRequest } from '../core/http';

export interface CloudRecord {
  at?: string;
  state?: string;
  message?: string;
}

export interface CloudTaskItem {
  id: number;
  name?: string;
  category?: string;
  done?: boolean;
  cloud_num?: number;
  reason?: string;
  state?: string;
  limit_type?: string;
}

export interface CloudObservation {
  total?: number;
  month_days?: number;
  sign_count?: number;
  today_signed?: boolean;
  pending_rewards?: unknown[];
  queried_at?: string;
  tasks?: CloudTaskItem[];
}

export interface CloudAccount {
  id: string;
  name?: string;
  phone_masked?: string;
  status?: string;
  observation?: CloudObservation;
  device_ready?: boolean;
  device_summary?: { prefix?: string; created_at?: string } | null;
  records?: CloudRecord[];
  pending?: boolean;
  pending_keys?: string[];
  running?: boolean;
  refreshing?: boolean;
}

export interface CloudSettings {
  enabled: boolean;
  run_time: string;
  enable_task_522: boolean;
  enable_task_620: boolean;
}

export interface CloudStatus {
  accounts: CloudAccount[];
  settings: CloudSettings;
  campaign?: Record<string, unknown>;
  warning?: string;
  server_time?: string;
}

export interface CloudSurveyQuestion {
  index: number;
  id: string;
  type: string;
  name: string;
  required: boolean;
  tags: string[];
}

export interface CloudSurveySchema {
  qnrId?: string;
  title?: string;
  questions: CloudSurveyQuestion[];
}

export interface CloudSurveyAnswers {
  score: number;
  improvements: string[];
  other: string;
  suggestion: string;
  follow_up: boolean;
}

export type CloudRunKind =
  | 'refresh'
  | 'device'
  | 'sign'
  | 'tasks'
  | 'all'
  | 'task_522'
  | 'cleanup';

export function fetchCloudStatus() {
  return apiRequest<CloudStatus>('/api/cloud-tasks/status');
}

export function runCloudTasks(kind: CloudRunKind, id: string | null) {
  return apiRequest<{ message?: string }>('/api/cloud-tasks/run', {
    body: { kind, id },
  });
}

export function saveCloudSettings(payload: CloudSettings) {
  return apiRequest<{ message?: string }>('/api/cloud-tasks/settings', {
    body: payload,
  });
}

export function fetchCloudSurvey() {
  return apiRequest<CloudSurveySchema>('/api/cloud-tasks/survey');
}

export function submitCloudSurvey(id: string, answers: CloudSurveyAnswers) {
  return apiRequest<{ message?: string }>('/api/cloud-tasks/survey', {
    body: { id, answers },
  });
}
