import { Alert, Button, Flex, Input, Select, Space, Spin, Typography } from 'antd';
import type { CouponPrepareResponse } from '../../api/coupons';
import { buildAccountManagerUrl } from '../../core/events';
import type { CouponFlowView, ReloginResumeStep } from './useCouponUseFlow';

const { Text } = Typography;

export interface CouponPreparePanelProps {
  view: CouponFlowView;
  loginId: string;
  busy: boolean;
  submitted: boolean;
  operation: CouponPrepareResponse | null;
  chargeAmount: string;
  smsCode: string;
  smsSent: boolean;
  reloginResume: ReloginResumeStep | null;
  reloginReason: string;
  onChargeAmountChange: (value: string) => void;
  onSmsCodeChange: (value: string) => void;
  onSendSms: () => void;
  onResumeRelogin: () => void;
}

export function CouponPreparePanel({
  view,
  loginId,
  busy,
  submitted,
  operation,
  chargeAmount,
  smsCode,
  smsSent,
  reloginResume,
  reloginReason,
  onChargeAmountChange,
  onSmsCodeChange,
  onSendSms,
  onResumeRelogin,
}: CouponPreparePanelProps) {
  return (
    <>
      {busy && !operation && view === 'prepare' && (
        <Flex justify="center" style={{ padding: 20 }}>
          <Spin />
        </Flex>
      )}

      {reloginResume && (
        <Alert
          type="warning"
          showIcon
          title={reloginResume === 'payment' ? '暂未取得支付链接' : '需要恢复共享账号登录'}
          description={reloginReason}
          action={
            <Space size={6} wrap>
              <Button size="small" type="primary" disabled={busy} onClick={onResumeRelogin}>
                {reloginResume === 'payment' ? '用当前账号重取链接' : '已恢复，继续'}
              </Button>
              <Button
                size="small"
                href={buildAccountManagerUrl({ reloginId: loginId })}
                target="_blank"
                rel="noopener noreferrer"
              >
                前往账号管理
              </Button>
            </Space>
          }
        />
      )}

      {view === 'prepare' && operation && !reloginResume && (
        <>
          {operation.kind === 'recharge' && (
            <div>
              <Text strong style={{ display: 'block', marginBottom: 4 }}>
                充值档位方案
              </Text>
              <Select
                style={{ width: '100%' }}
                disabled={busy || submitted}
                value={chargeAmount || undefined}
                placeholder="暂无可用充值方案"
                options={(operation.choices ?? []).map((c) => ({
                  value: c.value,
                  label: c.label,
                }))}
                onChange={onChargeAmountChange}
              />
            </div>
          )}

          {operation.requires_sms && (
            <div>
              <Text strong style={{ display: 'block', marginBottom: 4 }}>
                短信验证码
              </Text>
              <Space.Compact style={{ width: '100%' }}>
                <Input
                  inputMode="numeric"
                  maxLength={6}
                  placeholder="6 位数字验证码"
                  disabled={busy || submitted}
                  value={smsCode}
                  onChange={(event) =>
                    onSmsCodeChange(event.target.value.replace(/\D/g, '').slice(0, 6))
                  }
                />
                <Button disabled={busy || submitted} onClick={onSendSms}>
                  {smsSent ? '重新获取验证码' : '获取验证码'}
                </Button>
              </Space.Compact>
              {smsSent && (
                <Text type="secondary" style={{ display: 'block', marginTop: 6, fontSize: 12 }}>
                  已发送。若已配置手机短信转发，验证码会自动填入并提交；也可以手动输入。
                </Text>
              )}
            </div>
          )}
        </>
      )}
    </>
  );
}
