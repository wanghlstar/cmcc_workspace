import { useCallback, useEffect, useRef, useState } from 'react';
import * as couponsApi from '../../api/coupons';
import type { CouponItem } from '../../api/coupons';
import type { AccountPublic } from '../../api/types';
import { ApiError } from '../../core/http';
import { LOGIN_REQUIRED_CODES, REDEMPTION_KINDS } from './couponConstants';
import * as helpers from './couponFlowHelpers';
import type {
  CouponFlowState,
  FlowRequestConfig,
  ReloginResumeStep,
  UseCouponUseFlowParams,
} from './couponFlowHelpers';
import { prepareExchangeRisk } from './couponRiskBridge';

export type { CouponFlowView, CouponPaymentData, ReloginResumeStep, UseCouponUseFlowParams } from './couponFlowHelpers';

export function useCouponUseFlow(params: UseCouponUseFlowParams) {
  const { mode, loginId } = params;
  const [flow, setFlow] = useState<CouponFlowState>(helpers.INITIAL_FLOW);
  const patchFlow = useCallback((patch: Partial<CouponFlowState>) => {
    setFlow((prev) => ({ ...prev, ...patch }));
  }, []);

  const generationRef = useRef(0);
  const riskAbortRef = useRef<AbortController | null>(null);
  const smsConfirmRef = useRef<(captchaToken?: string, smsCode?: string) => Promise<void>>(async () => {});
  const autoSmsAttemptRef = useRef('');
  const reloginResumeRef = useRef(flow.reloginResume);
  reloginResumeRef.current = flow.reloginResume;
  const paymentOrderRef = useRef(flow.paymentOrderId);
  paymentOrderRef.current = flow.paymentOrderId;
  const itemRef = useRef<CouponItem | undefined>(mode?.item);
  itemRef.current = mode?.item;
  const loginIdRef = useRef(loginId);
  loginIdRef.current = loginId;
  const callbacksRef = useRef(params);
  callbacksRef.current = params;
  const progressIdRef = useRef(0);

  const notifyProgress = useCallback((text: string, tone: 'info' | 'ok' | 'bad' = 'info',
                                      options: { reset?: boolean; title?: string } = {}) => {
    const notify = callbacksRef.current.onProgress;
    if (!notify) return;
    progressIdRef.current += 1;
    notify({ ...options, id: progressIdRef.current, text, tone });
  }, []);

  const openPaymentView = useCallback(
    (orderId: string, payable: boolean, extra?: Partial<CouponFlowState>) => {
      paymentOrderRef.current = orderId;
      patchFlow({ view: 'payment', title: '支付宝付款', paymentOrderId: orderId, orderPayable: payable, ...extra });
    },
    [patchFlow],
  );

  const applyOrderOutcome = useCallback(
    (orderId: string, res: { state?: string; payable?: boolean; message?: string }) => {
      if (res.state === 'closed') callbacksRef.current.onOrderClosed(orderId);
      else callbacksRef.current.onOrderStatusUpdated(orderId, res.payable === true ? '' : res.message || '');
      patchFlow(helpers.buildOrderOutcomePatch(res));
    },
    [patchFlow],
  );

  const resumeStep = useCallback(
    async (step: ReloginResumeStep, gen: number, cancelMessage: string) => {
      if (step === 'payment') {
        await loadersRef.current.loadPaymentInternal(paymentOrderRef.current, gen, true);
      } else if (step === 'status') {
        await loadersRef.current.loadOrderStatusInternal(paymentOrderRef.current, gen);
      } else if (step === 'locked' && itemRef.current) {
        await loadersRef.current.loadLockedInternal(itemRef.current, gen);
      } else if (step === 'cancel') {
        patchFlow({ confirmCancelOpen: true, infoMessage: cancelMessage });
      } else if (itemRef.current) {
        patchFlow({ submitted: false });
        await loadersRef.current.runPrepare(itemRef.current, gen, false);
      }
    },
    [patchFlow],
  );

  const handleApiRelogin = useCallback(
    (error: unknown, resume: ReloginResumeStep, beforeRelogin?: () => void): boolean => {
      if (!(error instanceof ApiError)) return false;
      callbacksRef.current.onApplyAccount(error.data.account as AccountPublic | undefined, loginIdRef.current);
      if (!LOGIN_REQUIRED_CODES.has(error.code)) return false;
      beforeRelogin?.();
      reloginResumeRef.current = resume;
      patchFlow(helpers.buildReloginPatch(resume, Boolean(paymentOrderRef.current), error.message));
      return true;
    },
    [patchFlow],
  );

  const runFlowRequest = useCallback(
    async <T extends { account?: AccountPublic }>(cfg: FlowRequestConfig<T>) => {
      patchFlow({ busy: true, errorMessage: '', ...cfg.start });
      try {
        const res = await cfg.request();
        if (cfg.gen !== generationRef.current) return;
        callbacksRef.current.onApplyAccount(res.account, loginIdRef.current);
        await cfg.onSuccess(res);
      } catch (error) {
        if (cfg.gen !== generationRef.current) return;
        if (cfg.beforeCatch) patchFlow(cfg.beforeCatch);
        cfg.onError?.(error);
        if (handleApiRelogin(error, cfg.resume)) return;
        patchFlow({ ...cfg.errorPatch, errorMessage: helpers.errMsg(error, cfg.errorFallback) });
      } finally {
        if (cfg.gen === generationRef.current) patchFlow({ busy: false });
      }
    },
    [handleApiRelogin, patchFlow],
  );

  const loadOrderStatusInternal = useCallback(
    async (orderId: string, gen: number) => {
      if (!orderId) return;
      await runFlowRequest({
        gen,
        resume: 'status',
        start: { infoMessage: '正在核对官方订单状态…' },
        request: () => couponsApi.postCouponOrderAction({ login_id: loginIdRef.current, order_id: orderId, action: 'status' }),
        onSuccess: (res) => applyOrderOutcome(orderId, res),
        errorFallback: '订单状态查询失败。',
        errorPatch: { infoMessage: '待支付订单已保留。' },
      });
    },
    [applyOrderOutcome, runFlowRequest],
  );

  const loadPaymentInternal = useCallback(
    async (orderId: string, gen: number, refreshLink = false, captchaToken = '') => {
      if (!orderId) return;
      await runFlowRequest({
        gen,
        resume: 'payment',
        start: { ...(refreshLink ? {} : { paymentData: null }), infoMessage: '正在核对订单并获取官方支付链接…' },
        request: () => couponsApi.fetchCouponPayment({ login_id: loginIdRef.current, order_id: orderId, refresh: refreshLink, captcha_token: captchaToken }),
        onSuccess: (res) => {
          if (res.state === 'verification_required') {
            patchFlow(helpers.buildVerificationPatch(res.challenge, res.message || '请完成官方验证以获取支付宝付款链接。'));
            return;
          }
          patchFlow({ captchaRequired: false, captchaChallenge: null });
          if (res.state === 'closed' || res.state === 'order_status') applyOrderOutcome(orderId, res);
          else patchFlow(helpers.buildPaymentDataPatch(res));
        },
        errorFallback: '支付链接获取失败。',
        errorPatch: { infoMessage: '订单已保留，获取链接不会重新下单。' },
        beforeCatch: { captchaRequired: false, captchaChallenge: null },
      });
    },
    [applyOrderOutcome, patchFlow, runFlowRequest],
  );

  const loadLockedInternal = useCallback(
    async (item: CouponItem, gen: number) => {
      await runFlowRequest({
        gen,
        resume: 'locked',
        start: { confirmCancelOpen: false, infoMessage: '正在向官方订单服务核对关联充值订单…' },
        request: () => couponsApi.postCouponOrderAction({ login_id: loginIdRef.current, coupon_id: item.id, action: 'locked' }),
        onSuccess: async (res) => {
          if (res.state === 'payment_required' && res.order) {
            openPaymentView(res.order.order_id, true, { submitted: true });
            await loadPaymentInternal(res.order.order_id, gen, false);
            return;
          }
          patchFlow(helpers.buildLockedResultPatch(res));
        },
        errorFallback: '读取官方订单失败。',
        errorPatch: { infoMessage: '本次未能读取官方订单，请稍后点击“重新核对原订单”再试。' },
      });
    },
    [loadPaymentInternal, openPaymentView, patchFlow, runFlowRequest],
  );

  const runPrepare = useCallback(
    async (item: CouponItem, gen: number, retry = false) => {
      await runFlowRequest({
        gen,
        resume: 'prepare',
        start: { recheck: null, infoMessage: '正在核对官方用券条件…' },
        request: () => couponsApi.prepareCouponUse({ login_id: loginIdRef.current, coupon_id: item.id, ...(retry ? { retry: true } : {}) }),
        onSuccess: async (prepared) => {
          if (prepared.state === 'accepted') {
            callbacksRef.current.onSuccessToast('兑换成功', prepared.message || '已兑换完成。');
            callbacksRef.current.onClose(true);
            return;
          }
          if (prepared.state === 'unconfirmed') {
            patchFlow(helpers.buildUnconfirmedPatch(prepared));
            return;
          }
          if (prepared.state === 'payment_required' && prepared.order) {
            const payable = !prepared.order.status_message;
            openPaymentView(prepared.order.order_id, payable, { submitted: true });
            if (payable) await loadPaymentInternal(prepared.order.order_id, gen, false);
            else await loadOrderStatusInternal(prepared.order.order_id, gen);
            return;
          }
          patchFlow(helpers.buildPrepareReadyPatch(prepared, item));
        },
        errorFallback: '用券准备失败。',
        errorPatch: { operation: null, infoMessage: '' },
      });
    },
    [loadOrderStatusInternal, loadPaymentInternal, openPaymentView, patchFlow, runFlowRequest],
  );

  const loaders = { runPrepare, loadPaymentInternal, loadOrderStatusInternal, loadLockedInternal };
  const loadersRef = useRef(loaders);
  loadersRef.current = loaders;

  useEffect(() => {
    const gen = ++generationRef.current;
    riskAbortRef.current?.abort();
    riskAbortRef.current = null;
    paymentOrderRef.current = '';
    reloginResumeRef.current = null;

    if (!mode) {
      setFlow((prev) => ({ ...helpers.INITIAL_FLOW, view: prev.view, title: prev.title }));
      return;
    }
    setFlow(helpers.buildModeInitState(mode));
    if (mode.kind === 'use') {
      void loadersRef.current.runPrepare(mode.item, gen, false);
    } else if (mode.kind === 'payment') {
      paymentOrderRef.current = mode.order.order_id;
      if (!mode.order.status_message) void loadersRef.current.loadPaymentInternal(mode.order.order_id, gen, false);
      else void loadersRef.current.loadOrderStatusInternal(mode.order.order_id, gen);
    } else if (mode.kind === 'locked') {
      void loadersRef.current.loadLockedInternal(mode.item, gen);
    }
    return () => {
      generationRef.current += 1;
      riskAbortRef.current?.abort();
      riskAbortRef.current = null;
    };
  }, [mode]);

  const handleSendSms = async () => {
    const operationId = flow.operation?.operation_id;
    if (!operationId || flow.busy || flow.submitted) return;
    notifyProgress('正在发送短信验证码…');
    await runFlowRequest({
      gen: generationRef.current,
      resume: 'prepare',
      start: {},
      request: () => couponsApi.sendCouponUseSms(operationId),
      onSuccess: (res) => {
        patchFlow({ smsCode: '', smsSent: true, infoMessage: res.message });
        notifyProgress('验证码已发送，正在等待短信转发…');
      },
      errorFallback: '验证码发送失败。',
      onError: (error) => notifyProgress('验证码发送失败：' + helpers.errMsg(error, '请稍后重试。'), 'bad'),
    });
  };

  const handleConfirmSubmit = async (captchaToken = '', smsCodeOverride?: string) => {
    const { operation, busy, submitted, reloginResume, smsCode, chargeAmount } = flow;
    if (!operation?.operation_id || busy || submitted || reloginResume) return;
    const submittedCode = (smsCodeOverride ?? smsCode).trim();
    if (operation.requires_sms && !/^\d{6}$/.test(submittedCode)) {
      patchFlow({ errorMessage: '请输入 6 位数字短信验证码。' });
      return;
    }
    const gen = generationRef.current;
    patchFlow({ busy: true, confirming: true, submitted: true, errorMessage: '' });
    try {
      const payload: Parameters<typeof couponsApi.confirmCouponUse>[0] = {
        operation_id: operation.operation_id,
        sms_code: submittedCode,
        charge_amount: chargeAmount,
        captcha_token: captchaToken,
      };
      if (REDEMPTION_KINDS.has(operation.kind ?? '')) {
        patchFlow({ infoMessage: '正在获取官方用券校验凭据…' });
        notifyProgress('正在获取官方风控校验凭据…');
        const verified = await couponsApi.confirmCouponUse({ ...payload, prepare_risk: true });
        if (gen !== generationRef.current) return;
        callbacksRef.current.onApplyAccount(verified.account, loginIdRef.current);
        if (verified.state !== 'risk_required' || !verified.sdk_server) {
          throw new Error('官方用券步骤未完成，请重新打开用券窗口。');
        }
        notifyProgress('正在浏览器执行官方风控校验…');
        riskAbortRef.current?.abort();
        const riskController = new AbortController();
        riskAbortRef.current = riskController;
        const risk = await prepareExchangeRisk(verified.sdk_server, riskController.signal);
        if (riskAbortRef.current === riskController) riskAbortRef.current = null;
        if (gen !== generationRef.current) return;
        payload.risk_token = risk.token;
        payload.risk_lid = risk.lid;
      }

      notifyProgress('正在提交卡券兑换…');
      const result = await couponsApi.confirmCouponUse(payload);
      if (gen !== generationRef.current) return;
      callbacksRef.current.onApplyAccount(result.account, loginIdRef.current);
      if (result.state === 'accepted') {
        notifyProgress('兑换成功：' + (result.message || '已完成卡券兑换。'), 'ok');
        callbacksRef.current.onSuccessToast('兑换成功', result.message || '已完成卡券兑换。');
        callbacksRef.current.onClose(true);
        return;
      }
      if (result.state === 'verification_required' && result.verification === 'captcha') {
        notifyProgress('需要完成官方验证，完成后将自动继续。');
        patchFlow(helpers.buildVerificationPatch(result.challenge, result.message || '请完成官方验证。', { submitted: false }));
        return;
      }
      patchFlow({ captchaRequired: false, captchaChallenge: null });
      if (result.state === 'payment_required' && result.order_id) {
        notifyProgress('已生成充值订单，等待支付。', 'ok');
        openPaymentView(result.order_id, true, { confirming: false });
        await loadPaymentInternal(result.order_id, gen, false);
        return;
      }
      notifyProgress((result.state === 'unknown' ? '结果待核实：' : '兑换结果：') + (result.message || ''), result.state === 'unknown' ? 'bad' : 'info');
      patchFlow({ infoMessage: `${result.state === 'unknown' ? '结果待核实 · ' : ''}${result.message || ''}` });
    } catch (error) {
      if (gen !== generationRef.current) return;
      if (handleApiRelogin(error, 'prepare', () => patchFlow({ confirming: false, submitted: false }))) return;
      notifyProgress('提交未完成：' + helpers.errMsg(error, '结果待核实。'), 'bad');
      patchFlow(helpers.buildConfirmErrorPatch(error));
    } finally {
      if (gen === generationRef.current) patchFlow({ busy: false, confirming: false });
    }
  };

  const handleAutoRedeem = async () => {
    const { operation, busy, submitted, reloginResume, smsSent } = flow;
    if (!operation?.operation_id || busy || submitted || reloginResume) return;
    notifyProgress('开始自动兑换：核对卡券与用券条件…', 'info', {
      reset: true,
      title: `${operation.coupon_name || '卡券'} · 自动兑换`,
    });
    if (operation.requires_sms && !smsSent) {
      await handleSendSms();
      return;
    }
    await handleConfirmSubmit();
  };

  smsConfirmRef.current = handleConfirmSubmit;

  useEffect(() => {
    const operationId = flow.operation?.operation_id;
    if (!operationId || !flow.operation?.requires_sms || !flow.smsSent
        || flow.busy || flow.submitted || flow.confirming || flow.reloginResume) return;
    let stopped = false;
    let timer = 0;
    let checks = 0;
    const poll = async () => {
      if (stopped) return;
      try {
        const status = await couponsApi.fetchCouponUseSmsStatus(operationId);
        if (stopped) return;
        const code = status.sms_code || '';
        const key = operationId + ':' + code;
        if (status.received && /^\d{6}$/.test(code) && autoSmsAttemptRef.current !== key) {
          autoSmsAttemptRef.current = key;
          notifyProgress('已收到短信验证码，开始自动提交…');
          patchFlow({ smsCode: code, infoMessage: '已通过短信转发收到验证码，正在自动提交…' });
          await smsConfirmRef.current('', code);
          return;
        }
      } catch {
        // Keep waiting for the forwarder; manual input remains available.
      }
      checks += 1;
      if (!stopped && checks < 100) timer = window.setTimeout(poll, 3000);
    };
    timer = window.setTimeout(poll, 5000);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [flow.operation?.operation_id, flow.operation?.requires_sms, flow.smsSent,
      flow.busy, flow.submitted, flow.confirming, flow.reloginResume, patchFlow, notifyProgress]);

  const handleCancelOrder = async () => {
    const orderId = flow.paymentOrderId && flow.orderPayable ? flow.paymentOrderId : flow.lockedOrderId;
    if (flow.busy || !orderId) return;
    await runFlowRequest({
      gen: generationRef.current,
      resume: 'cancel',
      start: { infoMessage: '正在向官方提交取消订单并核对结果…' },
      request: () => couponsApi.postCouponOrderAction({ login_id: loginIdRef.current, order_id: orderId, action: 'cancel' }),
      onSuccess: (res) => {
        patchFlow({ confirmCancelOpen: false, lockedOrderId: '' });
        callbacksRef.current.onOrderClosed(orderId);
        if (res.cancelled) {
          callbacksRef.current.onSuccessToast('已取消订单', res.message || '订单已取消。');
          callbacksRef.current.onClose(true);
          return;
        }
        patchFlow({ orderPayable: res.payable === true, infoMessage: res.message || '' });
      },
      errorFallback: '取消订单失败。',
      errorPatch: { infoMessage: '订单尚未确认取消，请先核对官方订单状态。' },
      beforeCatch: { confirmCancelOpen: false },
    });
  };

  const handleCaptchaSuccess = (token: string) => {
    patchFlow({ captchaRequired: false, captchaChallenge: null, infoMessage: '验证已完成，正在自动继续…' });
    if (flow.view === 'payment' && flow.paymentOrderId) {
      void loadPaymentInternal(flow.paymentOrderId, generationRef.current, true, token);
    } else {
      void handleConfirmSubmit(token);
    }
  };

  const handleResumeRelogin = () => {
    const step = reloginResumeRef.current;
    if (!step || flow.busy) return;
    reloginResumeRef.current = null;
    patchFlow({ reloginResume: null, reloginReason: '' });
    void resumeStep(step, generationRef.current, '请再次确认是否取消此订单。');
  };

  return {
    ...flow,
    activeCancelOrderId: flow.paymentOrderId && flow.orderPayable ? flow.paymentOrderId : flow.lockedOrderId,
    terminal: flow.submitted && !flow.confirming,
    setChargeAmount: (chargeAmount: string) => patchFlow({ chargeAmount }),
    setSmsCode: (smsCode: string) => patchFlow({ smsCode }),
    setConfirmCancelOpen: (confirmCancelOpen: boolean) => patchFlow({ confirmCancelOpen }),
    handleSendSms,
    handleConfirmSubmit,
    handleAutoRedeem,
    handleCancelOrder,
    handleCaptchaSuccess,
    handleResumeRelogin,
    handleRecheckOrder: () =>
      flow.view === 'locked' && mode?.item
        ? void loadLockedInternal(mode.item, generationRef.current)
        : void loadOrderStatusInternal(flow.paymentOrderId, generationRef.current),
    handleRetryPrepare: (retry: boolean) => {
      if (mode?.item) void runPrepare(mode.item, generationRef.current, retry);
    },
    handleRefreshPaymentLink: () => void loadPaymentInternal(flow.paymentOrderId, generationRef.current, true),
  };
}
