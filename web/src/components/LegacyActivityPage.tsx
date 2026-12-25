import { useEffect, useRef } from 'react';
import { WorkspaceShell } from '../shell/WorkspaceShell';
import { ensureAccountsBroadcast } from '../core/events';

export interface LegacyActivityPageProps {
  title: string;
  path: string;
}

export function LegacyActivityPage({ title, path }: LegacyActivityPageProps) {
  const frameRef = useRef<HTMLIFrameElement>(null);
  const src = `${path}?embed=1`;

  useEffect(() => {
    ensureAccountsBroadcast();
    const channel =
      typeof BroadcastChannel === 'function' ? new BroadcastChannel('shared-app-accounts') : null;
    if (channel) {
      channel.onmessage = (event) => {
        if (event.data?.type === 'accounts-changed') {
          frameRef.current?.contentWindow?.postMessage({ type: 'accounts-changed' }, window.location.origin);
        }
      };
    }
    const onAccounts = () => {
      frameRef.current?.contentWindow?.postMessage({ type: 'accounts-changed' }, window.location.origin);
    };
    window.addEventListener('accounts-changed', onAccounts);
    return () => {
      window.removeEventListener('accounts-changed', onAccounts);
      channel?.close();
    };
  }, []);

  return (
    <WorkspaceShell title={title}>
      <iframe
        ref={frameRef}
        src={src}
        title={title}
        className="ws-legacy-activity-frame"
        style={{ border: 0, width: '100%', minHeight: 'calc(100dvh - 140px)', display: 'block', background: 'transparent' }}
      />
    </WorkspaceShell>
  );
}
