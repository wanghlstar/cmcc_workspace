import { Alert, Flex, Grid } from 'antd';
import { useCallback, useRef, useState } from 'react';
import type { AccountPublic } from '../api/types';
import { AccountLoginForm } from './account-manager/AccountLoginForm';
import { AccountPoolList } from './account-manager/AccountPoolList';
import { AccountStatsHeader } from './account-manager/AccountStatsHeader';
import type { FeedbackNotice } from './account-manager/types';
import { useAccountLoginFlow } from './account-manager/useAccountLoginFlow';
import { useAccountPool } from './account-manager/useAccountPool';

export interface AccountManagerCoreProps {
  embedded?: boolean;
  visible?: boolean;
  reloginRequest?: { id: string; seq: number } | null;
  focusRequest?: { id: string; message?: string; seq: number } | null;
  returnUrl?: string;
  onLoginSuccess?: (account: AccountPublic) => void;
  onReloginCancel?: (id: string) => void;
}

export function AccountManagerCore({
  embedded = false,
  visible = true,
  reloginRequest = null,
  focusRequest = null,
  returnUrl,
  onLoginSuccess,
  onReloginCancel,
}: AccountManagerCoreProps) {
  const screens = Grid.useBreakpoint();
  const isCompact = screens.md === false;
  const [reloginTarget, setReloginTarget] = useState<AccountPublic | null>(null);
  const [feedback, setFeedback] = useState<FeedbackNotice | null>(null);

  const onLoginSuccessRef = useRef(onLoginSuccess);
  onLoginSuccessRef.current = onLoginSuccess;
  const onReloginCancelRef = useRef(onReloginCancel);
  onReloginCancelRef.current = onReloginCancel;
  const loginCardRef = useRef<HTMLDivElement | null>(null);
  const resetCodeRef = useRef<() => void>(() => undefined);

  const handleReloginResetCode = useCallback(() => {
    resetCodeRef.current();
  }, []);

  const pool = useAccountPool({
    visible,
    reloginRequest,
    focusRequest,
    setReloginTarget,
    setFeedback,
    onReloginResetCode: handleReloginResetCode,
  });

  const loginFlow = useAccountLoginFlow({
    visible,
    working: pool.working,
    reloginTarget,
    setReloginTarget,
    runAction: pool.runAction,
    refreshPool: pool.refreshPool,
    setFeedback,
    onLoginSuccessRef,
    onReloginCancelRef,
  });

  resetCodeRef.current = loginFlow.resetCode;

  const { setFocusedId } = pool;
  const { resetCode } = loginFlow;

  const selectRelogin = useCallback(
    (record: AccountPublic) => {
      setReloginTarget(record);
      setFocusedId(record.id);
      resetCode();
      setFeedback({
        type: 'info',
        text: `已切换到重新登录 ${record.name || record.phone_masked}，点击“获取验证码”继续。`,
      });
      if (window.innerWidth <= 1080) {
        loginCardRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'nearest' });
      }
    },
    [setFocusedId, resetCode],
  );

  return (
    <Flex vertical gap={16}>
      {!embedded && (
        <AccountStatsHeader
          totalCount={pool.accounts.length}
          activeCount={pool.activeCount}
          attentionCount={pool.attentionCount}
          storageMode={pool.storageMode}
          poolFilter={pool.poolFilter}
          loading={pool.loading}
          returnUrl={returnUrl}
          onRefresh={() => void pool.refreshPool()}
          onSelectFilter={pool.setPoolFilter}
          onToggleFilter={pool.toggleFilter}
        />
      )}

      {pool.storageWarning && <Alert type="warning" showIcon title={pool.storageWarning} />}

      <div className="ws-acct-main-grid" data-embedded={embedded}>
        <AccountPoolList
          embedded={embedded}
          isCompact={isCompact}
          loading={pool.loading}
          working={pool.working}
          accountsCount={pool.accounts.length}
          activeCount={pool.activeCount}
          attentionCount={pool.attentionCount}
          filteredAccounts={pool.filteredAccounts}
          poolFilter={pool.poolFilter}
          searchQuery={pool.searchQuery}
          reloginTargetId={reloginTarget?.id ?? ''}
          focusedId={pool.focusedId}
          editingId={pool.editingId}
          checkingId={pool.checkingId}
          checkReadyAt={pool.checkReadyAt}
          nameDrafts={pool.nameDrafts}
          onSearchChange={pool.setSearchQuery}
          onPoolFilterChange={pool.setPoolFilter}
          onResetFilters={pool.resetFilters}
          onRefresh={() => void pool.refreshPool()}
          onSelectRelogin={selectRelogin}
          onCheck={pool.handleCheck}
          onLogout={pool.handleLogout}
          onStartEditRemark={pool.startEditRemark}
          onCancelEditRemark={pool.cancelEditRemark}
          onNameDraftChange={pool.updateNameDraft}
          onRename={pool.handleRename}
        />

        <AccountLoginForm
          embedded={embedded}
          cardRef={loginCardRef}
          working={pool.working}
          reloginTarget={reloginTarget}
          phone={loginFlow.phone}
          remark={loginFlow.remark}
          code={loginFlow.code}
          phoneReady={loginFlow.phoneReady}
          currentAttempt={loginFlow.currentAttempt}
          waitSeconds={loginFlow.waitSeconds}
          attemptExpired={loginFlow.attemptExpired}
          sliderBlocked={loginFlow.sliderBlocked}
          showCaptchaFrame={loginFlow.showCaptchaFrame}
          canContinueCaptcha={loginFlow.canContinueCaptcha}
          canSendHighlight={loginFlow.canSendHighlight}
          submitLabel={loginFlow.submitLabel}
          feedback={feedback}
          deviceProfile={loginFlow.deviceProfile}
          onDeviceProfileChange={loginFlow.setDeviceProfile}
          onDeviceLogin={() => void loginFlow.handleDeviceLogin()}
          onPhoneChange={loginFlow.handlePhoneChange}
          onRemarkChange={loginFlow.setRemark}
          onCodeChange={loginFlow.handleCodeChange}
          onSendSms={() => void loginFlow.handleSendSms()}
          onSubmit={() => void loginFlow.submitWithOptionalCaptcha()}
          onCancelRelogin={loginFlow.handleCancelRelogin}
          onCaptchaSuccess={loginFlow.handleCaptchaSuccess}
          onCaptchaCancel={loginFlow.handleCaptchaCancel}
          onDismissFeedback={() => setFeedback(null)}
        />
      </div>
    </Flex>
  );
}
