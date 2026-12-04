import { GiftOutlined, HistoryOutlined } from '@ant-design/icons';
import { Button, Empty, Flex, Space, Table, Tag, Typography } from 'antd';
import type { TableColumnsType } from 'antd';
import type { ReactNode } from 'react';
import type { RechargeAccountSnapshot, RechargeJobSnapshot } from '../../api/recharge';
import type { AccountPublic } from '../../api/types';
import { openAccountManager } from '../../core/events';
import { formatBeijingTime } from '../../core/format';
import { ACTIVE_JOB_STATES, JOB_LABELS, prizeTitle } from './rechargeModel';

const { Text } = Typography;

export interface RechargeActivityTabProps {
  serverTime?: string;
  loading: boolean;
  scopedLogins: AccountPublic[];
  accounts: RechargeAccountSnapshot[];
  jobs: Record<string, RechargeJobSnapshot>;
  wedWeek: string;
  busyLogins: Set<string>;
  onQueryStatus: (login: AccountPublic) => void;
  onOpenPrizes: (login: AccountPublic) => void;
  onOpenDetail: (accountId: string) => void;
}

export function RechargeActivityTab({
  serverTime,
  loading,
  scopedLogins,
  accounts,
  jobs,
  wedWeek,
  busyLogins,
  onQueryStatus,
  onOpenPrizes,
  onOpenDetail,
}: RechargeActivityTabProps) {
  const linkedAccount = (loginId: string): RechargeAccountSnapshot | undefined =>
    accounts.find((a) => a.login_id === loginId);

  const activityColumns: TableColumnsType<AccountPublic> = [
    {
      title: '账号',
      key: 'account',
      width: 170,
      render: (_, login) => (
        <Flex vertical gap={2}>
          <Text strong>{login.name || login.phone_masked}</Text>
          <Text type="secondary" className="tabular-nums" style={{ fontSize: 12 }}>
            {login.phone_masked}
          </Text>
        </Flex>
      ),
    },
    {
      title: '活动状态',
      key: 'status',
      width: 165,
      render: (_, login) => {
        const acc = linkedAccount(login.id);
        const job = acc ? jobs[acc.id] : undefined;
        const act = acc?.activity;
        const active = ACTIVE_JOB_STATES.has(job?.state ?? '');
        let tag: ReactNode;
        if (login.status !== 'active') {
          tag = <Tag color="warning" variant="filled">需要重新登录</Tag>;
        } else if (active && job) {
          tag = (
            <Tag color="processing" variant="filled">
              {JOB_LABELS[job.state] || job.state}
            </Tag>
          );
        } else if (job?.state === 'failed' && job.failure_code === 'DEVICE_AUTH_FAILED') {
          tag = <Tag color="warning" variant="filled">设备认证未完成</Tag>;
        } else if (act?.state_label) {
          tag = (
            <Tag color={act.prize ? 'success' : 'processing'} variant="filled">
              {act.state_label}
            </Tag>
          );
        } else {
          tag = <Tag color="processing" variant="filled">待周三准备</Tag>;
        }
        return (
          <Flex vertical gap={2}>
            <div>{tag}</div>
            {act?.server_time && (
              <Text type="secondary" style={{ fontSize: 11 }} className="tabular-nums">
                最近查询 {formatBeijingTime(act.server_time, 'dateTimeSeconds')}
              </Text>
            )}
          </Flex>
        );
      },
    },
    {
      title: '周三自动安排',
      key: 'plan',
      width: 175,
      render: (_, login) => {
        const acc = linkedAccount(login.id);
        const job = acc ? jobs[acc.id] : undefined;
        const isSkipped = job?.skip_week === wedWeek;
        return (
          <Flex vertical gap={2}>
            <div>
              {login.status === 'active' ? (
                <Tag color={isSkipped ? 'default' : 'success'} variant="filled">
                  {isSkipped ? '本周已停止' : '自动参与'}
                </Tag>
              ) : (
                <Tag color="warning" variant="filled">登录恢复后自动纳入</Tag>
              )}
            </div>
            <Text type="secondary" style={{ fontSize: 11 }} className="tabular-nums">
              {job?.next_run_at
                ? formatBeijingTime(job.next_run_at, 'dateTimeSeconds')
                : '周三 07:55 准备 → 08:00 领取'}
            </Text>
          </Flex>
        );
      },
    },
    {
      title: '最近结果',
      key: 'result',
      render: (_, login) => {
        const acc = linkedAccount(login.id);
        const job = acc ? jobs[acc.id] : undefined;
        const prizes = job?.result?.prizes ?? [];
        if (prizes.length > 0) {
          return (
            <Space wrap size={4}>
              {prizes.map((p, idx) => (
                <Tag key={idx} color="success" variant="filled">
                  {prizeTitle(p)}
                </Tag>
              ))}
            </Space>
          );
        }
        const msg =
          job?.message
          || acc?.error
          || (login.status === 'active' ? '等待程序执行。' : '请在账号管理恢复登录。');
        return (
          <Text type="secondary" style={{ fontSize: 12 }}>
            {msg === 'success' ? '领取成功' : msg}
          </Text>
        );
      },
    },
    {
      title: '操作',
      key: 'actions',
      width: 230,
      render: (_, login) => {
        const acc = linkedAccount(login.id);
        const job = acc ? jobs[acc.id] : undefined;
        const active = ACTIVE_JOB_STATES.has(job?.state ?? '');
        const isBusy = busyLogins.has(login.id);
        return (
          <Space size={4} wrap>
            {login.status === 'active' ? (
              <>
                <Button
                  size="small"
                  loading={isBusy}
                  disabled={active}
                  onClick={() => void onQueryStatus(login)}
                >
                  查询资格
                </Button>
                <Button
                  size="small"
                  icon={<GiftOutlined />}
                  disabled={isBusy || active}
                  onClick={() => void onOpenPrizes(login)}
                >
                  奖品
                </Button>
              </>
            ) : (
              <Button
                size="small"
                type="primary"
                onClick={() => openAccountManager({ reloginId: login.id })}
              >
                重新登录
              </Button>
            )}
            {acc && job && (
              <Button
                size="small"
                icon={<HistoryOutlined />}
                onClick={() => onOpenDetail(acc.id)}
              >
                记录
              </Button>
            )}
          </Space>
        );
      },
    },
  ];

  return (
    <Flex vertical gap={12}>
      <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums">
        {serverTime
          ? `北京时间 · 最近同步 ${formatBeijingTime(serverTime, 'dateTimeSeconds')}`
          : '正在读取…'}
      </Text>
      <Table
        rowKey="id"
        size="small"
        tableLayout="fixed"
        loading={loading}
        columns={activityColumns}
        dataSource={scopedLogins}
        pagination={false}
        scroll={{ x: 860 }}
        locale={{
          emptyText: (
            <Empty
              image={Empty.PRESENTED_IMAGE_SIMPLE}
              description="账号池为空，登录后会自动加入每周三领取。"
            />
          ),
        }}
      />
    </Flex>
  );
}
