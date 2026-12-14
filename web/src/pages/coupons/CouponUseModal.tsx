import { Alert, Button, Collapse, Descriptions, Flex, Modal, Space, Typography } from 'antd';
import type { AccountPublic } from '../../api/types';
import { CouponCaptchaFrame } from '../../components/CouponCaptchaFrame';
import type { CouponModalMode } from './couponConstants';
import type { CouponProgressNotice } from './couponFlowHelpers';
import { CouponCopyButton } from './CouponCopyButton';
import { CouponPaymentPanel } from './CouponPaymentPanel';
import { CouponPreparePanel } from './CouponPreparePanel';
import { useCouponUseFlow } from './useCouponUseFlow';

export type { CouponModalMode } from './couponConstants';

const { Paragraph, Text } = Typography;

export interface CouponUseModalProps {
  mode: CouponModalMode | null;
  loginId: string;
  account?: AccountPublic;
  onClose: (refreshNeeded: boolean) => void;
  onSuccessToast: (prefix: string, message: string) => void;
  onApplyAccount: (account: AccountPublic | undefined, accountId: string) => void;
  onOrderClosed: (orderId: string) => void;
  onOrderStatusUpdated: (orderId: string, statusMessage: string) => void;
  onProgress?: (event: CouponProgressNotice) => void;
}

export function CouponUseModal({
  mode,
  loginId,
  account,
  onClose,
  onSuccessToast,
  onApplyAccount,
  onOrderClosed,
  onOrderStatusUpdated,
  onProgress,
}: CouponUseModalProps) {
  const flow = useCouponUseFlow({
    mode,
    loginId,
    onClose,
    onSuccessToast,
    onApplyAccount,
    onOrderClosed,
    onOrderStatusUpdated,
    onProgress,
  });

  return (
    <Modal
      open={mode !== null}
      title={flow.title}
      width={560}
      mask={{ closable: !flow.confirming }}
      closable={!flow.confirming}
      onCancel={() => {
        if (!flow.confirming) onClose(flow.submitted);
      }}
      footer={
        <Flex align="center" justify="space-between" wrap gap={8}>
          <Space wrap>
            {!flow.reloginResume && (flow.view === 'payment' || flow.view === 'locked') && (
              <Button size="small" disabled={flow.busy} onClick={flow.handleRecheckOrder}>
                {flow.view === 'locked' ? '重新核对原订单' : '核对官方订单状态'}
              </Button>
            )}
            {!flow.reloginResume && flow.activeCancelOrderId && !flow.confirmCancelOpen && (
              <Button
                size="small"
                danger
                disabled={flow.busy}
                onClick={() => flow.setConfirmCancelOpen(true)}
              >
                取消订单
              </Button>
            )}
          </Space>

          <Space>
            <Button disabled={flow.confirming} onClick={() => onClose(flow.submitted)}>
              {flow.terminal ? '关闭' : '取消'}
            </Button>
            {!flow.reloginResume && flow.recheck && mode?.item && (
              <Button disabled={flow.busy} onClick={() => flow.handleRetryPrepare(false)}>
                {flow.recheck.expired ? '重新准备' : '核实上次结果'}
              </Button>
            )}
            {!flow.reloginResume && flow.recheck?.canRetry && mode?.item && (
              <Button
                type="primary"
                disabled={flow.busy}
                onClick={() => flow.handleRetryPrepare(true)}
              >
                重新提交
              </Button>
            )}
            {!flow.reloginResume && flow.view === 'prepare' && !flow.terminal && flow.operation && (
              flow.operation.requires_sms && !flow.smsSent ? (
                <Button
                  type="primary"
                  loading={flow.busy}
                  disabled={flow.busy || flow.captchaRequired}
                  onClick={() => void flow.handleAutoRedeem()}
                >
                  自动发码并兑换
                </Button>
              ) : (
                <Button
                  type="primary"
                  loading={flow.confirming}
                  disabled={
                    flow.busy
                    || flow.captchaRequired
                    || (flow.operation.requires_sms && flow.smsCode.length !== 6)
                    || (flow.operation.kind === 'recharge' && !(flow.operation.choices?.length))
                  }
                  onClick={() => void flow.handleConfirmSubmit()}
                >
                  {flow.operation.kind === 'recharge' ? '生成支付订单' : '确认兑换'}
                </Button>
              )
            )}
          </Space>
        </Flex>
      }
    >
      {mode && (
        <Flex vertical gap={12}>
          <Descriptions size="small" column={1} bordered>
            <Descriptions.Item label="使用账号">
              {flow.operation?.account_masked || account?.phone_masked || '—'}
            </Descriptions.Item>
            {mode.item && (
              <Descriptions.Item label="卡券名称">
                {flow.operation?.coupon_name || mode.item.name}
              </Descriptions.Item>
            )}
            {flow.paymentOrderId && (
              <Descriptions.Item label="订单号">
                <Space wrap size={4}>
                  <Text className="tabular-nums">{flow.paymentOrderId}</Text>
                  <CouponCopyButton key={flow.paymentOrderId} value={flow.paymentOrderId} label="订单号" compact />
                </Space>
              </Descriptions.Item>
            )}
            {flow.lockedMeta.map(([k, v]) => (
              <Descriptions.Item key={k} label={k}>
                {v}
              </Descriptions.Item>
            ))}
          </Descriptions>

          <CouponPreparePanel
            view={flow.view}
            loginId={loginId}
            busy={flow.busy}
            submitted={flow.submitted}
            operation={flow.operation}
            chargeAmount={flow.chargeAmount}
            smsCode={flow.smsCode}
            smsSent={flow.smsSent}
            reloginResume={flow.reloginResume}
            reloginReason={flow.reloginReason}
            onChargeAmountChange={flow.setChargeAmount}
            onSmsCodeChange={flow.setSmsCode}
            onSendSms={() => void flow.handleSendSms()}
            onResumeRelogin={flow.handleResumeRelogin}
          />

          {flow.captchaRequired && (
            <CouponCaptchaFrame
              challenge={flow.captchaChallenge}
              title={flow.view === 'payment' ? '支付宝支付前的官方验证' : '中国移动官方验证'}
              description={
                flow.view === 'payment'
                  ? '官方验证通过后会自动获取付款链接，无需再次点击。'
                  : '官方验证通过后会自动继续，无需再次点击。'
              }
              onSuccess={flow.handleCaptchaSuccess}
            />
          )}

          <CouponPaymentPanel
            view={flow.view}
            busy={flow.busy}
            reloginResume={flow.reloginResume}
            orderPayable={flow.orderPayable}
            paymentData={flow.paymentData}
            captchaRequired={flow.captchaRequired}
            confirmCancelOpen={flow.confirmCancelOpen}
            onRefreshPaymentLink={flow.handleRefreshPaymentLink}
            onDismissCancel={() => flow.setConfirmCancelOpen(false)}
            onConfirmCancelOrder={() => void flow.handleCancelOrder()}
          />

          {flow.infoMessage && <Alert type="info" showIcon title={flow.infoMessage} />}
          {flow.errorMessage && <Alert type="error" showIcon title={flow.errorMessage} />}

          {(flow.operation?.description || mode.item?.description) && (
            <Collapse
              size="small"
              items={[
                {
                  key: 'desc',
                  label: '卡券使用说明',
                  children: (
                    <Paragraph style={{ marginBottom: 0, fontSize: 12 }}>
                      {flow.operation?.description || mode.item?.description}
                    </Paragraph>
                  ),
                },
              ]}
            />
          )}
        </Flex>
      )}
    </Modal>
  );
}
