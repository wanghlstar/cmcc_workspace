import {
  ArrowLeftOutlined,
  CheckCircleOutlined,
  ExclamationCircleOutlined,
  ReloadOutlined,
  TeamOutlined,
} from '@ant-design/icons';
import { Button, Flex, Space, Typography, theme as antdTheme } from 'antd';
import type { PoolFilter } from './types';

const { Text, Title } = Typography;

export interface AccountStatsHeaderProps {
  totalCount: number;
  activeCount: number;
  attentionCount: number;
  storageMode: string;
  poolFilter: PoolFilter;
  loading: boolean;
  returnUrl?: string;
  onRefresh: () => void;
  onSelectFilter: (filter: PoolFilter) => void;
  onToggleFilter: (filter: PoolFilter) => void;
}

export function AccountStatsHeader({
  totalCount,
  activeCount,
  attentionCount,
  storageMode,
  poolFilter,
  loading,
  returnUrl,
  onRefresh,
  onSelectFilter,
  onToggleFilter,
}: AccountStatsHeaderProps) {
  const { token } = antdTheme.useToken();

  return (
    <>
      <Flex align="center" justify="space-between" wrap gap={12}>
        <Flex align="center" gap={12} style={{ minWidth: 0 }}>
          <span
            aria-hidden="true"
            className="ws-acct-icon-badge"
            style={{
              background: token.colorPrimaryBg,
              color: token.colorPrimary,
              border: `1px solid ${token.colorPrimaryBorder}`,
            }}
          >
            <TeamOutlined />
          </span>
          <div style={{ minWidth: 0 }}>
            <Title level={3} style={{ margin: 0, lineHeight: '28px' }}>
              登录账号管理
            </Title>
            <Text type="secondary" style={{ fontSize: 13 }}>
              统一管理登录态、备注与会话校验，工作台各业务模块与定时任务直接复用。
            </Text>
          </div>
        </Flex>
        <Space wrap>
          {returnUrl && (
            <Button icon={<ArrowLeftOutlined />} href={returnUrl}>
              返回原页面
            </Button>
          )}
          <Button icon={<ReloadOutlined />} loading={loading} onClick={onRefresh}>
            刷新列表
          </Button>
        </Space>
      </Flex>

      <div className="ws-acct-stats" role="group" aria-label="账号状态概览">
        <button
          type="button"
          className="ws-acct-stat-card"
          data-active={poolFilter === 'all'}
          aria-pressed={poolFilter === 'all'}
          onClick={() => onSelectFilter('all')}
        >
          <span
            aria-hidden="true"
            className="ws-acct-icon-badge"
            style={{
              background: token.colorPrimaryBg,
              color: token.colorPrimary,
            }}
          >
            <TeamOutlined />
          </span>
          <Flex vertical gap={2} style={{ minWidth: 0 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              登录账号总数
            </Text>
            <Flex align="baseline" gap={4}>
              <Text strong className="tabular-nums" style={{ fontSize: 22, lineHeight: '26px' }}>
                {totalCount}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                个
              </Text>
            </Flex>
            <Text type="secondary" className="ws-clamp-1 ws-acct-stat-caption" style={{ fontSize: 11.5 }}>
              {storageMode === 'memory' ? '仅本次内存会话' : '本机加密保存 · 全功能复用'}
            </Text>
          </Flex>
        </button>

        <button
          type="button"
          className="ws-acct-stat-card"
          data-active={poolFilter === 'active'}
          aria-pressed={poolFilter === 'active'}
          onClick={() => onToggleFilter('active')}
        >
          <span
            aria-hidden="true"
            className="ws-acct-icon-badge"
            style={{
              background: token.colorSuccessBg,
              color: token.colorSuccess,
            }}
          >
            <CheckCircleOutlined />
          </span>
          <Flex vertical gap={2} style={{ minWidth: 0 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              正常可用
            </Text>
            <Flex align="baseline" gap={4}>
              <Text
                strong
                className="tabular-nums"
                style={{
                  fontSize: 22,
                  lineHeight: '26px',
                  color: activeCount > 0 ? token.colorSuccessText : undefined,
                }}
              >
                {activeCount}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                个
              </Text>
            </Flex>
            <Text type="secondary" className="ws-clamp-1 ws-acct-stat-caption" style={{ fontSize: 11.5 }}>
              {totalCount > 0 && activeCount === totalCount
                ? '全部账号在线，任务正常调度'
                : '自动参与每日任务与会话复用'}
            </Text>
          </Flex>
        </button>

        <button
          type="button"
          className="ws-acct-stat-card"
          data-active={poolFilter === 'attention'}
          aria-pressed={poolFilter === 'attention'}
          onClick={() => onToggleFilter('attention')}
        >
          <span
            aria-hidden="true"
            className="ws-acct-icon-badge"
            style={{
              background: attentionCount > 0 ? token.colorErrorBg : token.colorFillTertiary,
              color: attentionCount > 0 ? token.colorError : token.colorTextTertiary,
            }}
          >
            <ExclamationCircleOutlined />
          </span>
          <Flex vertical gap={2} style={{ minWidth: 0 }}>
            <Text type="secondary" style={{ fontSize: 12 }}>
              需重新验证
            </Text>
            <Flex align="baseline" gap={4}>
              <Text
                strong
                className="tabular-nums"
                style={{
                  fontSize: 22,
                  lineHeight: '26px',
                  color: attentionCount > 0 ? token.colorErrorText : undefined,
                }}
              >
                {attentionCount}
              </Text>
              <Text type="secondary" style={{ fontSize: 12 }}>
                个
              </Text>
            </Flex>
            <Text type="secondary" className="ws-clamp-1 ws-acct-stat-caption" style={{ fontSize: 11.5 }}>
              {attentionCount > 0 ? '点击账号右侧「重新登录」恢复' : '所有账号会话状态健康'}
            </Text>
          </Flex>
        </button>
      </div>
    </>
  );
}
