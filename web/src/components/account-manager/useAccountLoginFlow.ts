import { useCallback, useEffect, useState } from 'react';
import type { Dispatch, MutableRefObject, SetStateAction } from 'react';
import {
  extractAccountError,
  sendLoginSms,
  sendReloginSms,
  submitDeviceLogin,
  submitLogin,
  submitRelogin,
} from '../../api/accounts';
import type { SmsSendResponse } from '../../api/accounts';
import type { AccountPublic } from '../../api/types';
import { publishAccountsChanged } from '../../core/events';
import { CODE_RE, PHONE_RE } from './types';
import type { FeedbackNotice, SmsAttempt } from './types';

export interface UseAccountLoginFlowOptions {
  visible: boolean;
  working: boolean;
  reloginTarget: AccountPublic | null;
  setReloginTarget: Dispatch<SetStateAction<AccountPublic | null>>;
  runAction: (action: () => Promise<void>) => Promise<void>;
  refreshPool: () => Promise<void>;
  setFeedback: Dispatch<SetStateAction<FeedbackNotice | null>>;
  onLoginSuccessRef: MutableRefObject<((account: AccountPublic) => void) | undefined>;
  onReloginCancelRef: MutableRefObject<((id: string) => void) | undefined>;
}

export function useAccountLoginFlow({
  visible,
  working,
  reloginTarget,
  setReloginTarget,
  runAction,
  refreshPool,
  setFeedback,
  onLoginSuccessRef,
  onReloginCancelRef,
}: UseAccountLoginFlowOptions) {
  const [phone, setPhone] = useState('');
  const [remark, setRemark] = useState('');
  const [code, setCode] = useState('');
  const [deviceProfile, setDeviceProfile] = useState('');
  const [attempts, setAttempts] = useState<Record<string, SmsAttempt>>({});
  const [now, setNow] = useState(() => Date.now());

  const smsKey = reloginTarget ? `id:${reloginTarget.id}` : phone.trim();
  const currentAttempt = attempts[smsKey];

  useEffect(() => {
    if (!visible) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [visible]);

  const resetCode = useCallback(() => setCode(''), []);

  const handlePhoneChange = useCallback((raw: string) => {
    setPhone(raw.replace(/\D/g, '').slice(0, 11));
    setCode('');
  }, []);

  const handleCodeChange = useCallback((raw: string) => {
    setCode(raw.replace(/\D/g, '').slice(0, 6));
  }, []);

  const clearAttempt = useCallback((key: string) => {
    setAttempts((map) => {
      const copy = { ...map };
      delete copy[key];
      return copy;
    });
  }, []);

  const patchAttempt = useCallback(
    (key: string, fallback: SmsAttempt, patch: Partial<SmsAttempt>) => {
      setAttempts((map) => ({
        ...map,
        [key]: { ...(map[key] ?? fallback), ...patch },
      }));
    },
    [],
  );

  const acceptSmsResult = useCallback((key: string, result: SmsSendResponse) => {
    const ts = Date.now();
    setNow(ts);
    setAttempts((prev) => ({
      ...prev,
      [key]: {
        requestId: result.sms_request_id ?? '',
        readyAt: ts + (result.retry_after ?? 60) * 1000,
        expiresAt: ts + (result.expires_in ?? 600) * 1000,
        sliderRequired: result.slider_required === true,
        challenge: result.challenge ?? null,
        captchaConsumed: false,
        paused: false,
        sliderMessage: '',
        loginComplete: result.app_login_complete === true,
      },
    }));
    setCode('');
  }, []);

  const handleSendSms = useCallback(async () => {
    if (!reloginTarget && !PHONE_RE.test(phone.trim())) {
      setFeedback({ type: 'error', text: '请输入正确的 11 位中国移动手机号。' });
      return;
    }
    const key = reloginTarget ? `id:${reloginTarget.id}` : phone.trim();
    const prev = attempts[key];
    const resend = Boolean(prev && prev.expiresAt > Date.now());

    await runAction(async () => {
      setFeedback({ type: 'info', text: '正在获取当前账号的登录验证码…' });
      let result: SmsSendResponse;
      try {
        result = reloginTarget
          ? await sendReloginSms({
              id: reloginTarget.id,
              force: true,
              resend,
              sms_request_id: prev?.requestId,
            })
          : await sendLoginSms({ phone: key, resend, sms_request_id: prev?.requestId });
      } catch (error) {
        const detail = extractAccountError(error);
        if (detail.code === 'SMS_COOLDOWN' && detail.retryAfter > 0) {
          const readyAt = Date.now() + detail.retryAfter * 1000;
          setNow(Date.now());
          setAttempts((map) => ({
            ...map,
            [key]: {
              requestId: prev?.requestId ?? '',
              readyAt,
              expiresAt: prev?.expiresAt ?? Date.now() + 600_000,
              sliderRequired: prev?.sliderRequired ?? false,
              challenge: prev?.challenge ?? null,
              captchaConsumed: prev?.captchaConsumed ?? false,
              paused: prev?.paused ?? false,
              sliderMessage: prev?.sliderMessage ?? '',
              loginComplete: prev?.loginComplete ?? false,
            },
          }));
        } else if (resend) {
          clearAttempt(key);
          setCode('');
        }
        throw error;
      }

      if (result.reused) {
        const wasRelogin = Boolean(reloginTarget);
        clearAttempt(key);
        setCode('');
        if (wasRelogin) setReloginTarget(null);
        setFeedback({
          type: 'success',
          text: wasRelogin
            ? '该账号登录已恢复，无需再次短信验证。'
            : '该手机号已在账号池中，已复用现有登录，无需再次验证码。',
        });
        publishAccountsChanged();
        if (result.account) onLoginSuccessRef.current?.(result.account);
        await refreshPool();
        return;
      }

      acceptSmsResult(key, result);
      if (result.slider_required) {
        setFeedback(null);
        return;
      }
      setFeedback({
        type: 'success',
        text: result.sms_reused
          ? '已有有效验证码，请填写最近收到的短信。'
          : `验证码已发送至 ${result.phone_masked ?? ''}`,
      });
    });
  }, [
    reloginTarget,
    phone,
    attempts,
    runAction,
    clearAttempt,
    acceptSmsResult,
    refreshPool,
    setFeedback,
    setReloginTarget,
    onLoginSuccessRef,
  ]);

  const submitWithOptionalCaptcha = useCallback(
    async (captcha?: { risk_token: string; challenge_id: string }) => {
      const key = reloginTarget ? `id:${reloginTarget.id}` : phone.trim();
      const attempt = attempts[key];
      const relogging = Boolean(reloginTarget);
      if (!attempt || attempt.expiresAt <= Date.now()) {
        setFeedback({ type: 'error', text: '请先获取当前账号的验证码。' });
        return;
      }
      if (!captcha && attempt.sliderRequired && attempt.challenge && attempt.paused) {
        patchAttempt(key, attempt, { paused: false });
        return;
      }
      if (!captcha && !attempt.loginComplete && !CODE_RE.test(code.trim())) {
        setFeedback({ type: 'error', text: '请输入 6 位数字短信验证码。' });
        return;
      }

      await runAction(async () => {
        setFeedback({
          type: 'info',
          text: captcha
            ? '滑块已通过，正在核对登录结果…'
            : relogging
              ? '正在重新登录并更新共享凭据…'
              : '正在登录并加入账号池…',
        });
        const submitCode = captcha || attempt.loginComplete ? '' : code.trim();
        let result;
        try {
          result = relogging && reloginTarget
            ? await submitRelogin({
                id: reloginTarget.id,
                force: true,
                code: submitCode,
                sms_request_id: attempt.requestId,
                ...(captcha ?? {}),
              })
            : await submitLogin({
                phone: key,
                name: remark.trim(),
                code: submitCode,
                sms_request_id: attempt.requestId,
                ...(captcha ?? {}),
              });
        } catch (error) {
          const detail = extractAccountError(error);
          if (detail.code === '214100') {
            patchAttempt(key, attempt, {
              sliderRequired: true,
              challenge: detail.challenge,
              captchaConsumed: false,
              paused: false,
              sliderMessage: detail.challenge ? '' : detail.message,
            });
            setCode('');
            setFeedback(null);
            return;
          }
          if (detail.code === 'SMS_FLOW_CHANGED' || detail.code === 'SMS_EXPIRED') {
            if (detail.sms) {
              acceptSmsResult(key, detail.sms);
            } else {
              clearAttempt(key);
            }
          } else if (detail.appLoginComplete) {
            patchAttempt(key, attempt, {
              sliderRequired: false,
              challenge: null,
              loginComplete: true,
            });
          } else if (captcha && detail.code === '213010') {
            patchAttempt(key, attempt, {
              sliderRequired: false,
              challenge: null,
              captchaConsumed: false,
            });
          } else if (captcha) {
            patchAttempt(key, attempt, {
              sliderRequired: true,
              challenge: null,
              sliderMessage: detail.message,
            });
          }
          if (['213010', 'SMS_FLOW_CHANGED', 'SMS_EXPIRED'].includes(detail.code)) {
            setCode('');
          }
          throw error;
        }

        clearAttempt(key);
        setCode('');
        if (relogging) {
          setReloginTarget(null);
        } else {
          setPhone('');
          setRemark('');
        }
        setFeedback({
          type: 'success',
          text:
            relogging && result.message
              ? result.message
              : '账号已加入账号池，各业务功能可直接选择使用。',
        });
        publishAccountsChanged();
        if (result.account) onLoginSuccessRef.current?.(result.account);
        await refreshPool();
      });
    },
    [
      reloginTarget,
      phone,
      remark,
      code,
      attempts,
      runAction,
      clearAttempt,
      patchAttempt,
      acceptSmsResult,
      refreshPool,
      setFeedback,
      setReloginTarget,
      onLoginSuccessRef,
    ],
  );

  const handleCaptchaSuccess = useCallback(
    (tokenValue: string, challengeId: string) => {
      const key = reloginTarget ? `id:${reloginTarget.id}` : phone.trim();
      setAttempts((map) => {
        const prev = map[key];
        if (!prev) return map;
        return { ...map, [key]: { ...prev, captchaConsumed: true } };
      });
      void submitWithOptionalCaptcha({ risk_token: tokenValue, challenge_id: challengeId });
    },
    [reloginTarget, phone, submitWithOptionalCaptcha],
  );

  const handleCaptchaCancel = useCallback(() => {
    const key = reloginTarget ? `id:${reloginTarget.id}` : phone.trim();
    setAttempts((map) => {
      const prev = map[key];
      if (!prev) return map;
      return { ...map, [key]: { ...prev, paused: true } };
    });
  }, [reloginTarget, phone]);

  const handleDeviceLogin = useCallback(async () => {
    const target = phone.trim();
    if (!PHONE_RE.test(target)) {
      setFeedback({ type: 'error', text: '请先填写 11 位中国移动手机号。' });
      return;
    }
    if (!deviceProfile.trim()) {
      setFeedback({ type: 'error', text: '请上传或粘贴手机设备档案（cmcc_session_<手机号>.json 全文，或含 xk 的 autoLogin HAR）。' });
      return;
    }
    await runAction(async () => {
      setFeedback({ type: 'info', text: '正在按手机设备身份建立登录，不会发送短信…' });
      const result = await submitDeviceLogin({
        phone: target,
        name: remark.trim(),
        device: deviceProfile.trim(),
      });
      setDeviceProfile('');
      setPhone('');
      setRemark('');
      setFeedback({
        type: 'success',
        text: result.message || '已按手机设备身份建立登录，手机 APP 不受影响。',
      });
      publishAccountsChanged();
      if (result.account) onLoginSuccessRef.current?.(result.account);
      await refreshPool();
    });
  }, [phone, remark, deviceProfile, runAction, refreshPool, setFeedback, onLoginSuccessRef]);

  const handleCancelRelogin = useCallback(() => {
    const prevId = reloginTarget?.id ?? '';
    setReloginTarget(null);
    setCode('');
    setFeedback(null);
    if (prevId) onReloginCancelRef.current?.(prevId);
  }, [reloginTarget, setFeedback, setReloginTarget, onReloginCancelRef]);

  const waitSeconds = currentAttempt ? Math.max(0, Math.ceil((currentAttempt.readyAt - now) / 1000)) : 0;
  const attemptExpired = !(currentAttempt && currentAttempt.expiresAt > now);
  const sliderBlocked = Boolean(currentAttempt?.sliderRequired && !attemptExpired);
  const showCaptchaFrame = Boolean(
    visible
      && sliderBlocked
      && currentAttempt?.challenge
      && !currentAttempt.paused
      && !currentAttempt.captchaConsumed,
  );
  const canContinueCaptcha = Boolean(
    sliderBlocked && currentAttempt?.challenge && !currentAttempt.captchaConsumed && currentAttempt.paused,
  );
  const phoneReady = PHONE_RE.test(phone.trim());
  const canSendHighlight = !working && waitSeconds === 0 && (Boolean(reloginTarget) || phoneReady);

  const submitLabel = currentAttempt?.loginComplete
    ? '继续完成登录'
    : sliderBlocked && currentAttempt?.challenge
      ? '继续滑块验证'
      : reloginTarget
        ? '确认重新登录'
        : '登录并加入账号池';

  return {
    phone,
    remark,
    setRemark,
    deviceProfile,
    setDeviceProfile,
    handleDeviceLogin,
    code,
    currentAttempt,
    waitSeconds,
    attemptExpired,
    sliderBlocked,
    showCaptchaFrame,
    canContinueCaptcha,
    phoneReady,
    canSendHighlight,
    submitLabel,
    resetCode,
    handlePhoneChange,
    handleCodeChange,
    handleSendSms,
    submitWithOptionalCaptcha,
    handleCaptchaSuccess,
    handleCaptchaCancel,
    handleCancelRelogin,
  };
}
