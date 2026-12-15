import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Flex, Input, InputNumber, Modal, Select, Space, Switch, Typography } from 'antd';
import {
  fetchCouponAuto,
  runCouponAuto,
  saveCouponAutoSettings,
  saveCouponAutoWecom,
} from '../../api/coupons';
import type { CouponAutoResponse } from '../../api/coupons';
import type { AccountPublic } from '../../api/types';

const { Text } = Typography;

export interface CouponAutoPanelProps {
  open: boolean;
  accounts: AccountPublic[];
  onClose: () => void;
}

function errorMessage(error: unknown): string {
  return error instanceof Error && error.message ? error.message : '操作失败，请重试。';
}

function numberValue(value: number | string | null): number | null {
  if (value === null || value === undefined || value === '') return null;
  const parsed = typeof value === 'number' ? value : Number(value);
  return Number.isFinite(parsed) ? parsed : null;
}

const AUTO_CLOCK_PATTERN = /^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/;
const AUTO_FEE_PATTERN = /^[0-9]+(?:\.[0-9]+)?$/;

interface CouponAutoSettingsInput {
  enabled: boolean;
  clock: string;
  flowCapMb: number | null;
  smallMaxMb: number | null;
  smallLimit: number | null;
  largeLimit: number | null;
  feeAmount: string;
  smsTimeoutSeconds: number | null;
}

interface CouponAutoSettingsPayload {
  enabled: boolean;
  clock: string;
  flow_cap_mb: number;
  small_max_mb: number;
  small_limit: number;
  large_limit: number;
  fee_amount: string;
  sms_timeout_seconds: number;
}

function isIntegerInRange(value: number | null, low: number, high: number): value is number {
  return typeof value === 'number' && Number.isInteger(value) && value >= low && value <= high;
}

function validateAutoSettings(
  input: CouponAutoSettingsInput,
): { error: string } | { payload: CouponAutoSettingsPayload } {
  const {
    enabled,
    clock,
    flowCapMb,
    smallMaxMb,
    smallLimit,
    largeLimit,
    feeAmount,
    smsTimeoutSeconds,
  } = input;
  if (!AUTO_CLOCK_PATTERN.test(clock)) {
    return { error: '执行时间格式无效，请使用 HH:MM' };
  }
  if (!isIntegerInRange(flowCapMb, 1, 10240)) {
    return { error: '流量上限需为 1-10240 的整数' };
  }
  if (!isIntegerInRange(smallMaxMb, 1, 10240)) {
    return { error: '小流量阈值需为 1-10240 的整数' };
  }
  if (!isIntegerInRange(smallLimit, 0, 20)) {
    return { error: '小流量张数需为 0-20 的整数' };
  }
  if (!isIntegerInRange(largeLimit, 0, 20)) {
    return { error: '大流量张数需为 0-20 的整数' };
  }
  if (!isIntegerInRange(smsTimeoutSeconds, 30, 900)) {
    return { error: '短信超时需为 30-900 的整数' };
  }
  if (smallMaxMb > flowCapMb) {
    return { error: '小流量阈值不能大于流量上限' };
  }
  if (feeAmount && (!AUTO_FEE_PATTERN.test(feeAmount) || Number(feeAmount) <= 0)) {
    return { error: '话费面额格式无效' };
  }
  return {
    payload: {
      enabled,
      clock,
      flow_cap_mb: flowCapMb,
      small_max_mb: smallMaxMb,
      small_limit: smallLimit,
      large_limit: largeLimit,
      fee_amount: feeAmount,
      sms_timeout_seconds: smsTimeoutSeconds,
    },
  };
}

export function CouponAutoPanel({ open, accounts, onClose }: CouponAutoPanelProps) {
  const [autoData, setAutoData] = useState<CouponAutoResponse | null>(null);
  const [selectedLoginId, setSelectedLoginId] = useState('');
  const [enabled, setEnabled] = useState(false);
  const [clock, setClock] = useState('');
  const [flowCapMb, setFlowCapMb] = useState<number | null>(0);
  const [smallMaxMb, setSmallMaxMb] = useState<number | null>(0);
  const [smallLimit, setSmallLimit] = useState<number | null>(0);
  const [largeLimit, setLargeLimit] = useState<number | null>(0);
  const [feeAmount, setFeeAmount] = useState('');
  const [smsTimeoutSeconds, setSmsTimeoutSeconds] = useState<number | null>(0);
  const [wecomUrl, setWecomUrl] = useState('');
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const pollTimerRef = useRef<number | null>(null);
  const pollSeqRef = useRef(0);
  const selectedLoginIdRef = useRef('');
  const openRef = useRef(open);
  selectedLoginIdRef.current = selectedLoginId;
  openRef.current = open;

  const clearPoll = () => {
    if (pollTimerRef.current !== null) {
      window.clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    pollSeqRef.current += 1;
  };

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError('');
    setNotice('');
    void fetchCouponAuto()
      .then((res) => {
        if (cancelled) return;
        setAutoData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (!open) clearPoll();
  }, [open]);

  useEffect(() => {
    clearPoll();
  }, [selectedLoginId]);

  useEffect(() => {
    return () => {
      clearPoll();
    };
  }, []);

  useEffect(() => {
    if (!open || selectedLoginId) return;
    const firstAccount = accounts[0];
    if (!firstAccount) return;
    setSelectedLoginId(firstAccount.id);
  }, [open, accounts, selectedLoginId]);

  useEffect(() => {
    if (!autoData || !selectedLoginId) return;
    const entry = autoData.accounts[selectedLoginId];
    if (!entry) return;
    const { settings } = entry;
    setEnabled(settings.enabled);
    setClock(settings.clock);
    setFlowCapMb(settings.flow_cap_mb);
    setSmallMaxMb(settings.small_max_mb);
    setSmallLimit(settings.small_limit);
    setLargeLimit(settings.large_limit);
    setFeeAmount(settings.fee_amount);
    setSmsTimeoutSeconds(settings.sms_timeout_seconds);
  }, [autoData, selectedLoginId]);

  const handleSaveSettings = async () => {
    if (!selectedLoginId) return;
    const validation = validateAutoSettings({
      enabled,
      clock,
      flowCapMb,
      smallMaxMb,
      smallLimit,
      largeLimit,
      feeAmount,
      smsTimeoutSeconds,
    });
    if ('error' in validation) {
      setError(validation.error);
      setNotice('');
      return;
    }
    setSaving(true);
    setError('');
    setNotice('');
    try {
      await saveCouponAutoSettings({ login_id: selectedLoginId, ...validation.payload });
      if (!openRef.current) return;
      const res = await fetchCouponAuto();
      if (!openRef.current) return;
      setAutoData(res);
      setNotice('设置已保存');
    } catch (err) {
      if (openRef.current) setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const schedulePoll = (loginId: string) => {
    if (!openRef.current || selectedLoginIdRef.current !== loginId) return;
    clearPoll();
    const seq = pollSeqRef.current;
    pollTimerRef.current = window.setTimeout(() => {
      void (async () => {
        try {
          const res = await fetchCouponAuto();
          if (!openRef.current || seq !== pollSeqRef.current) return;
          setAutoData(res);
          const status = res.accounts[loginId]?.state.status;
          if (status === 'running' || status === 'queued') {
            schedulePoll(loginId);
          }
        } catch (err) {
          if (openRef.current && seq === pollSeqRef.current) setError(errorMessage(err));
        }
      })();
    }, 3000);
  };

  const handleRun = async () => {
    const loginId = selectedLoginId;
    if (!loginId) return;
    setRunning(true);
    setError('');
    setNotice('');
    try {
      await runCouponAuto(loginId);
      if (!openRef.current) return;
      const res = await fetchCouponAuto();
      if (!openRef.current) return;
      setAutoData(res);
      const status = res.accounts[loginId]?.state.status;
      if (status !== 'running' && status !== 'queued') {
        setNotice('已提交执行');
      }
      schedulePoll(loginId);
    } catch (err) {
      if (openRef.current) setError(errorMessage(err));
    } finally {
      setRunning(false);
    }
  };

  const handleSaveWecom = async () => {
    const url = wecomUrl.trim();
    if (!url) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const result = await saveCouponAutoWecom({ url });
      setWecomUrl('');
      if ('configured' in result) {
        setAutoData((prev) =>
          prev
            ? { ...prev, wecom: { configured: result.configured, masked: result.masked } }
            : prev,
        );
      }
      if (!openRef.current) return;
      const res = await fetchCouponAuto();
      if (!openRef.current) return;
      setAutoData(res);
      setNotice('企业微信地址已保存');
    } catch (err) {
      if (openRef.current) setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  const handleTestWecom = async () => {
    setError('');
    setNotice('');
    try {
      const result = await saveCouponAutoWecom({ test: true });
      if ('ok' in result && result.ok === false) {
        setError(result.error || '测试推送失败');
        return;
      }
      setNotice('测试推送已发送');
    } catch (err) {
      setError(errorMessage(err));
    }
  };

  const selectedEntry = selectedLoginId ? autoData?.accounts[selectedLoginId] : undefined;
  const state = selectedEntry?.state;
  const wecom = autoData?.wecom;

  return (
    <Modal
      open={open}
      title="自动兑换"
      width={640}
      onCancel={onClose}
      footer={<Button onClick={onClose}>关闭</Button>}
    >
      <Flex vertical gap={12}>
        <div>
          <Text strong style={{ display: 'block', marginBottom: 4 }}>
            账号
          </Text>
          <Select
            style={{ width: '100%' }}
            value={selectedLoginId || undefined}
            placeholder="选择账号"
            loading={loading}
            options={accounts.map((account) => ({
              value: account.id,
              label: `${account.name} (${account.phone_masked})`,
            }))}
            onChange={setSelectedLoginId}
          />
        </div>

        {error && <Alert type="error" showIcon title={error} />}
        {notice && <Alert type="success" showIcon title={notice} />}

        {selectedEntry && (
          <>
            <Flex align="center" justify="space-between">
              <Text strong>启用自动兑换</Text>
              <Switch
                aria-label="启用自动兑换"
                checked={enabled}
                onChange={setEnabled}
              />
            </Flex>

            <div>
              <Text style={{ display: 'block', marginBottom: 4 }}>执行时间（HH:MM）</Text>
              <Input
                aria-label="执行时间"
                placeholder="HH:MM"
                value={clock}
                onChange={(event) => setClock(event.target.value)}
              />
            </div>

            <Space wrap size={12}>
              <div>
                <Text style={{ display: 'block', marginBottom: 4 }}>流量上限（MB）</Text>
                <InputNumber
                  aria-label="流量上限(MB)"
                  min={1}
                  max={10240}
                  precision={0}
                  value={flowCapMb}
                  onChange={(value) => setFlowCapMb(numberValue(value))}
                />
              </div>
              <div>
                <Text style={{ display: 'block', marginBottom: 4 }}>小流量阈值（MB）</Text>
                <InputNumber
                  aria-label="小流量阈值(MB)"
                  min={1}
                  max={10240}
                  precision={0}
                  value={smallMaxMb}
                  onChange={(value) => setSmallMaxMb(numberValue(value))}
                />
              </div>
              <div>
                <Text style={{ display: 'block', marginBottom: 4 }}>小流量张数</Text>
                <InputNumber
                  aria-label="小流量张数"
                  min={0}
                  max={20}
                  precision={0}
                  value={smallLimit}
                  onChange={(value) => setSmallLimit(numberValue(value))}
                />
              </div>
              <div>
                <Text style={{ display: 'block', marginBottom: 4 }}>大流量张数</Text>
                <InputNumber
                  aria-label="大流量张数"
                  min={0}
                  max={20}
                  precision={0}
                  value={largeLimit}
                  onChange={(value) => setLargeLimit(numberValue(value))}
                />
              </div>
              <div>
                <Text style={{ display: 'block', marginBottom: 4 }}>话费面额</Text>
                <Input
                  aria-label="话费面额"
                  value={feeAmount}
                  onChange={(event) => setFeeAmount(event.target.value)}
                />
              </div>
              <div>
                <Text style={{ display: 'block', marginBottom: 4 }}>短信超时（秒）</Text>
                <InputNumber
                  aria-label="短信超时(秒)"
                  min={30}
                  max={900}
                  precision={0}
                  value={smsTimeoutSeconds}
                  onChange={(value) => setSmsTimeoutSeconds(numberValue(value))}
                />
              </div>
            </Space>

            <Space wrap>
              <Button type="primary" loading={saving} onClick={() => void handleSaveSettings()}>
                保存设置
              </Button>
              <Button type="primary" loading={running} onClick={() => void handleRun()}>
                立即执行
              </Button>
            </Space>

            <div>
              <Text strong style={{ display: 'block', marginBottom: 4 }}>
                当天用量与最近状态
              </Text>
              <Text style={{ display: 'block' }}>
                今日流量：{state?.flow_used_mb ?? 0} / {selectedEntry.settings.flow_cap_mb ?? 0} MB
              </Text>
              <Text style={{ display: 'block' }}>
                今日小流量：{state?.small_count ?? 0} 张
              </Text>
              <Text style={{ display: 'block' }}>
                今日大流量：{state?.large_count ?? 0} 张
              </Text>
              <Text style={{ display: 'block' }}>状态：{state?.status ?? 'unknown'}</Text>
              <Text style={{ display: 'block' }}>{state?.message || '暂无执行结果'}</Text>
              <Text style={{ display: 'block' }}>
                最近执行：{state?.last_run_at || '—'}
              </Text>
            </div>

            <div>
              <Text strong style={{ display: 'block', marginBottom: 4 }}>
                最近结果
              </Text>
              {state && state.history.length > 0 ? (
                <Flex vertical gap={2}>
                  {state.history.slice(-5).map((item, index) => (
                    <Text key={index} style={{ fontSize: 12 }}>
                      {Object.values(item)
                        .filter((value) => value !== null && value !== undefined && value !== '')
                        .map((value) => String(value))
                        .join(' · ')}
                    </Text>
                  ))}
                </Flex>
              ) : (
                <Text type="secondary">暂无记录</Text>
              )}
            </div>
          </>
        )}

        <div>
          <Text strong style={{ display: 'block', marginBottom: 4 }}>
            企业微信通知
          </Text>
          <Text style={{ display: 'block', marginBottom: 6 }}>
            当前企业微信：{wecom?.configured ? wecom.masked : '未配置'}
          </Text>
          <Space.Compact style={{ width: '100%' }}>
            <Input
              aria-label="企业微信地址"
              placeholder="企业微信机器人 Webhook 地址"
              value={wecomUrl}
              onChange={(event) => setWecomUrl(event.target.value)}
            />
            <Button loading={saving} onClick={() => void handleSaveWecom()}>
              保存企业微信地址
            </Button>
            <Button onClick={() => void handleTestWecom()}>测试推送</Button>
          </Space.Compact>
        </div>
      </Flex>
    </Modal>
  );
}
