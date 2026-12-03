import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Dispatch, SetStateAction } from 'react';
import {
  checkLogin,
  extractAccountError,
  fetchLogins,
  logoutLogin,
  renameLogin,
} from '../../api/accounts';
import type { AccountPublic } from '../../api/types';
import {
  WORKSPACE_EVENTS,
  ensureAccountsBroadcast,
  publishAccountsChanged,
  subscribeWindowEvents,
} from '../../core/events';
import { useRefreshQueue } from '../../shell/hooks/useRefreshQueue';
import { useVisibilityPoll } from '../../shell/hooks/useVisibilityPoll';
import { isAttentionStatus } from './types';
import { CHECK_COOLDOWN_MS } from './types';
import type { FeedbackNotice, PoolFilter } from './types';

export interface UseAccountPoolOptions {
  visible: boolean;
  reloginRequest: { id: string; seq: number } | null;
  focusRequest: { id: string; message?: string; seq: number } | null;
  setReloginTarget: Dispatch<SetStateAction<AccountPublic | null>>;
  setFeedback: Dispatch<SetStateAction<FeedbackNotice | null>>;
  onReloginResetCode: () => void;
}

export function useAccountPool({
  visible,
  reloginRequest,
  focusRequest,
  setReloginTarget,
  setFeedback,
  onReloginResetCode,
}: UseAccountPoolOptions) {
  const [accounts, setAccounts] = useState<AccountPublic[]>([]);
  const [storageMode, setStorageMode] = useState<string>('sqlite');
  const [storageWarning, setStorageWarning] = useState('');
  const [loading, setLoading] = useState(true);
  const [working, setWorking] = useState(false);
  const [checkingId, setCheckingId] = useState('');
  const [focusedId, setFocusedId] = useState('');
  const [editingId, setEditingId] = useState('');
  const [nameDrafts, setNameDrafts] = useState<Record<string, string>>({});
  const [poolFilter, setPoolFilter] = useState<PoolFilter>('all');
  const [searchQuery, setSearchQuery] = useState('');

  // R-M09: workingRef, editingRemarkRef, and pendingReloadRef stay co-owned here
  // so deferred reloads always flush immediately once working/editing ends.
  const editingRemarkRef = useRef(false);
  const editingIdRef = useRef('');
  const workingRef = useRef(false);
  const pendingReloadRef = useRef(false);
  const visibleRef = useRef(visible);
  visibleRef.current = visible;

  const setEditingState = useCallback((nextId: string) => {
    editingIdRef.current = nextId;
    editingRemarkRef.current = nextId !== '';
    setEditingId(nextId);
  }, []);

  useEffect(() => {
    ensureAccountsBroadcast();
  }, []);

  const refreshPool = useRefreshQueue(async () => {
    try {
      const data = await fetchLogins();
      setAccounts(data.accounts);
      setStorageMode(data.storage || 'sqlite');
      setStorageWarning(data.warning || '');
      setNameDrafts((prev) => {
        const next: Record<string, string> = {};
        for (const item of data.accounts) {
          next[item.id] =
            editingIdRef.current === item.id ? (prev[item.id] ?? item.name ?? '') : (item.name ?? '');
        }
        return next;
      });
      setReloginTarget((prev) => {
        if (!prev) return null;
        return data.accounts.find((item) => item.id === prev.id) ?? null;
      });
    } catch (error) {
      const detail = extractAccountError(error);
      setFeedback({ type: 'error', text: detail.message });
    } finally {
      setLoading(false);
    }
  });

  const reloadWhenIdle = useCallback(() => {
    if (!visibleRef.current) return;
    if (workingRef.current || editingRemarkRef.current) {
      pendingReloadRef.current = true;
      return;
    }
    pendingReloadRef.current = false;
    void refreshPool();
  }, [refreshPool]);

  const flushPendingReload = useCallback(() => {
    if (pendingReloadRef.current && visibleRef.current && !workingRef.current && !editingRemarkRef.current) {
      pendingReloadRef.current = false;
      void refreshPool();
    }
  }, [refreshPool]);

  useEffect(() => {
    if (visible) {
      void refreshPool();
    }
  }, [visible, refreshPool]);

  useEffect(() => {
    return subscribeWindowEvents([WORKSPACE_EVENTS.accountsChanged, 'focus'], reloadWhenIdle);
  }, [reloadWhenIdle]);

  useVisibilityPoll(reloadWhenIdle, 10000);

  useEffect(() => {
    if (!reloginRequest || !visible) return;
    let active = true;
    void (async () => {
      try {
        const data = await fetchLogins();
        if (!active) return;
        setAccounts(data.accounts);
        setStorageMode(data.storage || 'sqlite');
        setStorageWarning(data.warning || '');
        setLoading(false);
        const found = data.accounts.find((item) => item.id === reloginRequest.id);
        if (!found) {
          setFeedback({ type: 'error', text: '该账号已退出，请刷新账号列表。' });
          return;
        }
        setReloginTarget(found);
        setFocusedId(found.id);
        onReloginResetCode();
        setFeedback({
          type: 'info',
          text: `已选定重新登录账号 ${found.name || found.phone_masked}（${found.phone_masked}），请点击“获取验证码”继续。`,
        });
      } catch (error) {
        if (!active) return;
        setFeedback({ type: 'error', text: extractAccountError(error).message });
      }
    })();
    return () => {
      active = false;
    };
  }, [reloginRequest, visible, onReloginResetCode, setFeedback, setReloginTarget]);

  useEffect(() => {
    if (!focusRequest || !visible) return;
    let active = true;
    void (async () => {
      try {
        const data = await fetchLogins();
        if (!active) return;
        setAccounts(data.accounts);
        setStorageMode(data.storage || 'sqlite');
        setStorageWarning(data.warning || '');
        setLoading(false);
        const found = data.accounts.find((item) => item.id === focusRequest.id);
        if (!found) {
          setFeedback({ type: 'error', text: '该账号已退出，请刷新账号列表。' });
          return;
        }
        setFocusedId(found.id);
        if (focusRequest.message) {
          setFeedback({ type: 'info', text: focusRequest.message });
        }
      } catch (error) {
        if (!active) return;
        setFeedback({ type: 'error', text: extractAccountError(error).message });
      }
    })();
    return () => {
      active = false;
    };
  }, [focusRequest, visible, setFeedback]);

  const runAction = useCallback(
    async (action: () => Promise<void>) => {
      if (workingRef.current) return;
      workingRef.current = true;
      setWorking(true);
      try {
        await action();
      } catch (error) {
        setFeedback({ type: 'error', text: extractAccountError(error).message });
      } finally {
        workingRef.current = false;
        setWorking(false);
        flushPendingReload();
      }
    },
    [flushPendingReload, setFeedback],
  );

  const startEditRemark = useCallback(
    (record: AccountPublic) => {
      setEditingState(record.id);
      setNameDrafts((prev) => ({ ...prev, [record.id]: record.name ?? '' }));
    },
    [setEditingState],
  );

  const cancelEditRemark = useCallback(
    (record: AccountPublic) => {
      setEditingState('');
      setNameDrafts((prev) => ({ ...prev, [record.id]: record.name ?? '' }));
      flushPendingReload();
    },
    [flushPendingReload, setEditingState],
  );

  const updateNameDraft = useCallback((id: string, value: string) => {
    setNameDrafts((prev) => ({ ...prev, [id]: value }));
  }, []);

  const handleRename = useCallback(
    (record: AccountPublic) => {
      const nextName = (nameDrafts[record.id] ?? '').trim();
      void runAction(async () => {
        const res = await renameLogin(record.id, nextName);
        setEditingState('');
        setFeedback({ type: 'success', text: res.message || '账号备注已保存。' });
        publishAccountsChanged();
        await refreshPool();
      });
    },
    [nameDrafts, runAction, refreshPool, setEditingState, setFeedback],
  );

  const [checkReadyAt, setCheckReadyAt] = useState<Record<string, number>>({});

  const handleCheck = useCallback(
    (record: AccountPublic) => {
      void runAction(async () => {
        setCheckingId(record.id);
        try {
          const res = await checkLogin(record.id);
          setCheckReadyAt((map) => ({ ...map, [record.id]: Date.now() + CHECK_COOLDOWN_MS }));
          setFeedback({ type: 'success', text: res.message || '登录态有效，关联活动会话已恢复。' });
          publishAccountsChanged();
          await refreshPool();
        } finally {
          setCheckingId('');
        }
      });
    },
    [runAction, refreshPool, setFeedback],
  );

  const handleLogout = useCallback(
    (record: AccountPublic) => {
      void runAction(async () => {
        const res = await logoutLogin(record.id);
        setFeedback({
          type: 'success',
          text: res.message || '该账号已退出，关联会话已清除。',
        });
        setReloginTarget((prev) => (prev?.id === record.id ? null : prev));
        if (editingIdRef.current === record.id) {
          setEditingState('');
        }
        publishAccountsChanged();
        await refreshPool();
      });
    },
    [runAction, refreshPool, setEditingState, setFeedback, setReloginTarget],
  );

  const activeCount = useMemo(
    () => accounts.filter((item) => item.status === 'active').length,
    [accounts],
  );

  const attentionCount = useMemo(
    () => accounts.filter((item) => isAttentionStatus(item.status)).length,
    [accounts],
  );

  const filteredAccounts = useMemo(() => {
    const needle = searchQuery.trim().toLocaleLowerCase();
    return accounts.filter((item) => {
      if (poolFilter === 'active' && item.status !== 'active') return false;
      if (poolFilter === 'attention' && !isAttentionStatus(item.status)) return false;
      if (!needle) return true;
      return `${item.name} ${item.phone_masked} ${item.message ?? ''}`
        .toLocaleLowerCase()
        .includes(needle);
    });
  }, [accounts, poolFilter, searchQuery]);

  const toggleFilter = useCallback((target: PoolFilter) => {
    setPoolFilter((prev) => (prev === target ? 'all' : target));
  }, []);

  const resetFilters = useCallback(() => {
    setPoolFilter('all');
    setSearchQuery('');
  }, []);

  return {
    accounts,
    storageMode,
    storageWarning,
    loading,
    working,
    checkingId,
    focusedId,
    setFocusedId,
    editingId,
    nameDrafts,
    poolFilter,
    setPoolFilter,
    searchQuery,
    setSearchQuery,
    activeCount,
    attentionCount,
    filteredAccounts,
    refreshPool,
    runAction,
    startEditRemark,
    cancelEditRemark,
    updateNameDraft,
    handleRename,
    checkReadyAt,
    handleCheck,
    handleLogout,
    toggleFilter,
    resetFilters,
  };
}
