import { useMemo } from 'react';
import { AccountAutomationCard } from '../../components/AccountAutomationCard';
import { AccountManagerCore } from '../../components/AccountManagerCore';
import { parseSafeInternalPath } from '../../core/url';
import { WorkspaceShell } from '../../shell/WorkspaceShell';

export function parseSafeReturnUrl(raw: string | null | undefined): string | undefined {
  return parseSafeInternalPath(raw, ['/accounts']) ?? undefined;
}

export function AccountsPage() {
  const initialParams = useMemo(() => {
    const params = new URLSearchParams(window.location.search);
    const reloginId = params.get('relogin')?.trim() || '';
    const focusId = params.get('focus')?.trim() || '';
    const message = params.get('message')?.trim() || undefined;
    const returnUrl = parseSafeReturnUrl(params.get('return'));
    return {
      reloginRequest: reloginId ? { id: reloginId, seq: 1 } : null,
      focusRequest: !reloginId && focusId ? { id: focusId, message, seq: 1 } : null,
      returnUrl,
    };
  }, []);

  return (
    <WorkspaceShell title="登录账号管理">
      <AccountManagerCore
        reloginRequest={initialParams.reloginRequest}
        focusRequest={initialParams.focusRequest}
        returnUrl={initialParams.returnUrl}
      />
      <AccountAutomationCard />
    </WorkspaceShell>
  );
}
