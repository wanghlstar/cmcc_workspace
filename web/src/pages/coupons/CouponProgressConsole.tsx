import { CloseOutlined } from '@ant-design/icons';
import { Button } from 'antd';
import { createPortal } from 'react-dom';
import type { CouponProgressEvent } from './couponFlowHelpers';

export interface CouponProgressConsoleProps {
  title: string;
  events: CouponProgressEvent[];
  onClose: () => void;
}

export function CouponProgressConsole({ title, events, onClose }: CouponProgressConsoleProps) {
  if (!events.length) return null;
  const content = (
    <section className="ws-coupon-console" aria-live="polite" aria-label="卡券自动兑换进度">
      <header className="ws-coupon-console-head">
        <strong>{title || '卡券自动兑换进度'}</strong>
        <Button
          type="text"
          size="small"
          aria-label="关闭进度窗口"
          icon={<CloseOutlined />}
          onClick={onClose}
        />
      </header>
      <ol className="ws-coupon-console-body">
        {events.map((event) => (
          <li key={event.id} data-tone={event.tone || 'info'}>
            <span className="ws-coupon-console-dot" aria-hidden="true" />
            <span>{event.text}</span>
          </li>
        ))}
      </ol>
    </section>
  );
  return typeof document === 'undefined' ? content : createPortal(content, document.body);
}
