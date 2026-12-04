import { apiRequest } from '../core/http';

export interface PluginAccountRow {
  id: string;
  name?: string;
  phone_masked?: string;
  status?: string;
  state?: string;
  message?: string;
  running?: boolean;
  activity?: string;
}

export interface PluginStatus {
  settings: { enabled?: boolean; start_time?: string; [key: string]: unknown };
  accounts: PluginAccountRow[];
  activities?: Array<Record<string, unknown>>;
  server_time?: string;
  warning?: string;
}

export function fetchPluginStatus(base: string): Promise<PluginStatus> {
  return apiRequest<PluginStatus>(base + '/status');
}

export function savePluginSettings(base: string, payload: Record<string, unknown>) {
  return apiRequest<{ message?: string }>(base + '/settings', { body: payload });
}

export function runPlugin(base: string, payload: Record<string, unknown>) {
  return apiRequest<{ message?: string; state?: string }>(base + '/run', { body: payload });
}
