import {
  CheckCircleFilled,
  ImportOutlined,
  KeyOutlined,
  LoginOutlined,
  MobileOutlined,
  UploadOutlined,
  SafetyCertificateOutlined,
  SafetyOutlined,
  TagOutlined,
  UserAddOutlined,
} from '@ant-design/icons';
import { Alert, Button, Card, Flex, Input, Tabs, Typography, theme as antdTheme } from 'antd';
import { useEffect, useRef, useState } from 'react';
import type { ChangeEvent, RefObject } from 'react';
import type { AccountPublic } from '../../api/types';
import { LoginCaptchaFrame } from '../LoginCaptchaFrame';
import { AccountStatusTag } from '../StatusBadge';
import { parseDeviceHar } from '../../api/accounts';
import { extractDeviceProfile } from './har';
import { getPhoneTail } from './types';
import type { FeedbackNotice, SmsAttempt } from './types';

const { Text } = Typography;

export interface AccountLoginFormProps {
  embedded: boolean;
  cardRef: RefObject<HTMLDivElement | null>;
  working: boolean;
  reloginTarget: AccountPublic | null;
  phone: string;
  remark: string;
  code: string;
  phoneReady: boolean;
  currentAttempt?: SmsAttempt;
  waitSeconds: number;
  attemptExpired: boolean;
  sliderBlocked: boolean;
  showCaptchaFrame: boolean;
  canContinueCaptcha: boolean;
  canSendHighlight: boolean;
  submitLabel: string;
  feedback: FeedbackNotice | null;
  deviceProfile: string;
  onDeviceProfileChange: (value: string) => void;
  onDeviceLogin: () => void;
  onPhoneChange: (raw: string) => void;
  onRemarkChange: (value: string) => void;
  onCodeChange: (raw: string) => void;
  onSendSms: () => void;
  onSubmit: () => void;
  onCancelRelogin: () => void;
  onCaptchaSuccess: (tokenValue: string, challengeId: string) => void;
  onCaptchaCancel: () => void;
  onDismissFeedback: () => void;
}

export function AccountLoginForm({
  embedded,
  cardRef,
  working,
  reloginTarget,
  phone,
  remark,
  code,
  phoneReady,
  currentAttempt,
  waitSeconds,
  attemptExpired,
  sliderBlocked,
  showCaptchaFrame,
  canContinueCaptcha,
  canSendHighlight,
  submitLabel,
  feedback,
  deviceProfile,
  onDeviceProfileChange,
  onDeviceLogin,
  onPhoneChange,
  onRemarkChange,
  onCodeChange,
  onSendSms,
  onSubmit,
  onCancelRelogin,
  onCaptchaSuccess,
  onCaptchaCancel,
  onDismissFeedback,
}: AccountLoginFormProps) {
  const { token } = antdTheme.useToken();
  const [loginMode, setLoginMode] = useState<'sms' | 'device'>('sms');
  const [deviceFileName, setDeviceFileName] = useState('');
  const [deviceFileError, setDeviceFileError] = useState('');
  const deviceFileRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!deviceProfile.trim()) {
      setDeviceFileName('');
      setDeviceFileError('');
    }
  }, [deviceProfile]);

  const handleDeviceFile = async (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (!file) return;
    setDeviceFileError('');
    try {
      const text = await file.text();
      try {
        const parsed = extractDeviceProfile(text);
        onDeviceProfileChange(parsed.device);
      } catch (error) {
        try {
          const parsed = await parseDeviceHar(text);
          onDeviceProfileChange(parsed.device);
        } catch {
          throw error;
        }
      }
      setDeviceFileName(file.name);
    } catch (error) {
      setDeviceFileName('');
      setDeviceFileError(error instanceof Error ? error.message : '读取 HAR 失败。');
    }
  };

  const renderAccountFields = () => (
    <>
      <div>
        <Flex align="center" justify="space-between" style={{ marginBottom: 6 }}>
          <Text strong style={{ fontSize: 13 }}>
            账号备注
          </Text>
          <Text type="secondary" style={{ fontSize: 11.5 }}>
            可选
          </Text>
        </Flex>
        <Input
          size="large"
          allowClear
          prefix={<TagOutlined style={{ color: token.colorTextTertiary }} />}
          maxLength={40}
          placeholder="例如：常用号码"
          disabled={working}
          value={remark}
          onChange={(event) => onRemarkChange(event.target.value)}
        />
      </div>
      <div>
        <Text strong style={{ display: 'block', fontSize: 13, marginBottom: 6 }}>
          手机号
        </Text>
        <Input
          size="large"
          allowClear
          className="tabular-nums"
          prefix={<MobileOutlined style={{ color: token.colorTextTertiary }} />}
          suffix={
            phoneReady ? (
              <CheckCircleFilled style={{ color: token.colorSuccess }} />
            ) : undefined
          }
          type="tel"
          inputMode="numeric"
          autoComplete="tel-national"
          maxLength={11}
          placeholder="输入 11 位中国移动手机号"
          disabled={working}
          value={phone}
          onChange={(event) => onPhoneChange(event.target.value)}
        />
      </div>
    </>
  );

  const renderSmsFields = () => (
    <>
      <div>
        <Text strong style={{ display: 'block', fontSize: 13, marginBottom: 6 }}>
          短信验证码
        </Text>
        <Flex gap={8}>
          <Input
            size="large"
            className="tabular-nums"
            prefix={<SafetyOutlined style={{ color: token.colorTextTertiary }} />}
            inputMode="numeric"
            autoComplete="one-time-code"
            maxLength={6}
            placeholder="6 位验证码"
            disabled={
              working
              || Boolean(currentAttempt?.sliderRequired && !attemptExpired)
              || Boolean(currentAttempt?.loginComplete)
            }
            value={code}
            style={{ flex: 1, minWidth: 0 }}
            onChange={(event) => onCodeChange(event.target.value)}
            onPressEnter={onSubmit}
          />
          <Button
            size="large"
            color={canSendHighlight ? 'primary' : 'default'}
            variant={canSendHighlight ? 'filled' : 'outlined'}
            disabled={working || waitSeconds > 0}
            style={{ flexShrink: 0, paddingInline: 14 }}
            onClick={onSendSms}
          >
            {waitSeconds > 0
              ? `${waitSeconds} 秒后重发`
              : reloginTarget || sliderBlocked
                ? '重新发送验证码'
                : '获取验证码'}
          </Button>
        </Flex>
      </div>

      {sliderBlocked && !showCaptchaFrame && (
        <Alert
          type="warning"
          showIcon
          title={
            currentAttempt?.sliderMessage
            || (currentAttempt?.paused
              ? '已取消验证。点击“继续滑块验证”可继续本次登录。'
              : '本次验证已停止，请稍后主动重新获取验证码。')
          }
        />
      )}

      {showCaptchaFrame && currentAttempt?.challenge && (
        <LoginCaptchaFrame
          challengeId={currentAttempt.challenge.id}
          disabled={working}
          onSuccess={onCaptchaSuccess}
          onCancel={onCaptchaCancel}
        />
      )}

      <Button
        type="primary"
        size="large"
        block
        icon={<LoginOutlined />}
        loading={working}
        disabled={working || attemptExpired || (sliderBlocked && !canContinueCaptcha)}
        onClick={onSubmit}
      >
        {submitLabel}
      </Button>
    </>
  );

  const renderDeviceImport = () => (
    <Flex vertical gap={10}>
      <div>
        <Text strong style={{ display: 'block', fontSize: 13, marginBottom: 6 }}>
          手机设备档案 / HAR
        </Text>
        <input
          ref={deviceFileRef}
          type="file"
          accept=".har,.json,application/json"
          hidden
          disabled={working}
          onChange={handleDeviceFile}
        />
        <Button
          block
          icon={<UploadOutlined />}
          disabled={working}
          onClick={() => deviceFileRef.current?.click()}
        >
          上传 HAR / 设备档案
        </Button>
        <Input.TextArea
          style={{ marginTop: 8 }}
          rows={5}
          spellCheck={false}
          disabled={working}
          placeholder='粘贴 cmcc_session_<手机号>.json 全文，或上传 autoLogin HAR：{"phone":"138…","xk":"…","template":{…}}'
          value={deviceProfile}
          onChange={(event) => onDeviceProfileChange(event.target.value)}
        />
        {deviceFileName && (
          <Text type="secondary" style={{ display: 'block', fontSize: 11.5, marginTop: 6 }}>
            已读取：{deviceFileName}
          </Text>
        )}
        {deviceFileError && (
          <Alert type="error" showIcon title={deviceFileError} style={{ marginTop: 8 }} />
        )}
      </div>
      <Button block icon={<LoginOutlined />} disabled={working} onClick={onDeviceLogin}>
        无短信登录
      </Button>
      <Text type="secondary" style={{ fontSize: 11.5, lineHeight: '16px' }}>
        官方认作手机同一台设备：只续会话、不新建设备，所以不会把手机 APP 挤下线；之后凭据到期也会自动现签，不再需要短信。
      </Text>
    </Flex>
  );

  return (
    <div ref={cardRef} className={embedded ? undefined : 'ws-acct-login-sticky'}>
      <Card
        size="small"
        style={reloginTarget ? { borderColor: token.colorPrimaryBorder } : undefined}
        styles={{
          header: { padding: '12px 16px' },
          body: { padding: 16 },
        }}
        title={
          <Flex align="center" gap={10}>
            <span
              aria-hidden="true"
              style={{
                width: 30,
                height: 30,
                borderRadius: 8,
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: 15,
                background: reloginTarget ? token.colorWarningBg : token.colorPrimaryBg,
                color: reloginTarget ? token.colorWarning : token.colorPrimary,
                flexShrink: 0,
              }}
            >
              {reloginTarget ? <KeyOutlined /> : <UserAddOutlined />}
            </span>
            <Flex vertical style={{ minWidth: 0 }}>
              <Text strong style={{ fontSize: 14, lineHeight: '20px' }}>
                {reloginTarget ? '重新登录账号' : '添加登录账号'}
              </Text>
              <Text type="secondary" style={{ fontSize: 11.5, fontWeight: 400, lineHeight: '16px' }}>
                {reloginTarget ? '短信验证后自动更新全部关联会话' : '验证码登录或导入设备档案，两种方式都可用'}
              </Text>
            </Flex>
          </Flex>
        }
        extra={
          reloginTarget ? (
            <Button size="small" disabled={working} onClick={onCancelRelogin}>
              取消重新登录
            </Button>
          ) : undefined
        }
      >
        <Flex vertical gap={14}>
          {reloginTarget && (
            <div className="ws-acct-relogin-banner">
              <Flex align="center" gap={10} style={{ minWidth: 0 }}>
                <span
                  aria-hidden="true"
                  className="ws-acct-avatar tabular-nums"
                  style={{
                    width: 34,
                    height: 34,
                    fontSize: 12,
                    background: token.colorPrimaryBg,
                    color: token.colorPrimary,
                    border: `1px solid ${token.colorPrimaryBorder}`,
                  }}
                >
                  {getPhoneTail(reloginTarget.phone_masked) || <MobileOutlined />}
                </span>
                <Flex vertical style={{ minWidth: 0 }}>
                  <Text strong className="ws-clamp-1 tabular-nums" style={{ fontSize: 13 }}>
                    {reloginTarget.name || reloginTarget.phone_masked}
                  </Text>
                  <Text type="secondary" className="tabular-nums" style={{ fontSize: 11.5 }}>
                    验证码将发送至 {reloginTarget.phone_masked}
                  </Text>
                </Flex>
              </Flex>
              <AccountStatusTag status={reloginTarget.status} />
            </div>
          )}

          {reloginTarget ? (
            <Flex vertical gap={14}>{renderSmsFields()}</Flex>
          ) : (
            <Tabs
              activeKey={loginMode}
              onChange={(key) => setLoginMode(key as 'sms' | 'device')}
              tabBarStyle={{ marginBottom: 14 }}
              items={[
                {
                  key: 'sms',
                  label: (
                    <span>
                      <SafetyOutlined /> 验证码登录
                    </span>
                  ),
                  disabled: working,
                  children: (
                    <Flex vertical gap={14}>
                      {renderAccountFields()}
                      {renderSmsFields()}
                    </Flex>
                  ),
                },
                {
                  key: 'device',
                  label: (
                    <span>
                      <ImportOutlined /> 导入登录
                    </span>
                  ),
                  disabled: working,
                  children: (
                    <Flex vertical gap={14}>
                      {renderAccountFields()}
                      {renderDeviceImport()}
                    </Flex>
                  ),
                },
              ]}
            />
          )}

          {feedback && (
            <Alert
              type={feedback.type}
              showIcon
              closable={{ onClose: onDismissFeedback }}
              title={feedback.text}
            />
          )}

          <div className="ws-acct-security-note">
            <SafetyCertificateOutlined
              style={{ color: token.colorSuccess, fontSize: 15, marginTop: 2, flexShrink: 0 }}
            />
            <Text type="secondary" style={{ fontSize: 12, lineHeight: '18px' }}>
              同一手机号只登录一次；凭据加密保存在本机，验证码不保存，重启后自动恢复会话。
            </Text>
          </div>
        </Flex>
      </Card>
    </div>
  );
}
