import { apiRequest } from '../core/http';

export interface AutomationFeature {
  id: string;
  title: string;
}

export interface AutomationAccount {
  id: string;
  name: string;
  phone_masked: string;
  status: string;
  switches: Record<string, boolean>;
}

export interface AutomationResponse {
  features: AutomationFeature[];
  accounts: AutomationAccount[];
}

export function fetchAutomation(): Promise<AutomationResponse> {
  return apiRequest<AutomationResponse>('/api/automation');
}

export function switchAutomation(payload: {
  id: string;
  feature: string;
  enabled: boolean;
}): Promise<{ message: string; account: AutomationAccount }> {
  return apiRequest<{ message: string; account: AutomationAccount }>('/api/automation/switch', {
    body: payload,
  });
}
