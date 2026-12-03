import {
  CheckOutlined,
  ClockCircleOutlined,
  CloseOutlined,
  DeleteOutlined,
  EditOutlined,
  ExclamationCircleOutlined,
  InfoCircleOutlined,
  KeyOutlined,
  MobileOutlined,
  ReloadOutlined,
  SearchOutlined,
  SyncOutlined,
} from '@ant-design/icons';
import {
  Button,
  Card,
  Empty,
  Flex,
  Input,
  Popconfirm,
  Segmented,
  Space,
  Spin,
  Tag,
  Tooltip,
  Typography,
  theme as antdTheme,
} from 'antd';
import type { CSSProperties } from 'react';
import type { AccountPublic } from '../../api/types';
import { formatBeijingTime } from '../../core/format';
import { AccountStatusTag } from '../StatusBadge';
import { getAccountTone, getPhoneTail } from './types';
import type { PoolFilter } from './types';

const { Text } = Typography;

export interface AccountPoolListProps {
  embedded: boolean;
  isCompact: boolean;
  loading: boolean;
  working: boolean;
  accountsCount: number;
  activeCount: number;
  attentionCount: number;
  filteredAccounts: AccountPublic[];
  poolFilter: PoolFilter;
  searchQuery: string;
  reloginTargetId: string;
  focusedId: string;
  editingId: string;
  checkingId: string;
  checkReadyAt?: Record<string, number>;
  nameDrafts: Record<string, string>;
  onSearchChange: (value: string) => void;
  onPoolFilterChange: (filter: PoolFilter) => void;
  onResetFilters: () => void;
  onRefresh: () => void;
  onSelectRelogin: (record: AccountPublic) => void;
  onCheck: (record: AccountPublic) => void;
  onLogout: (record: AccountPublic) => void;
  onStartEditRemark: (record: AccountPublic) => void;
  onCancelEditRemark: (record: AccountPublic) => void;
  onNameDraftChange: (id: string, value: string) => void;
  onRename: (record: AccountPublic) => void;
}

export function AccountPoolList({
  embedded,
  isCompact,
  loading,
  working,
  accountsCount,
  activeCount,
  attentionCount,
  filteredAccounts,
  poolFilter,
  searchQuery,
  reloginTargetId,
  focusedId,
  editingId,
  checkingId,
  checkReadyAt = {},
  nameDrafts,
  onSearchChange,
  onPoolFilterChange,
  onResetFilters,
  onRefresh,
  onSelectRelogin,
  onCheck,
  onLogout,
  onStartEditRemark,
  onCancelEditRemark,
  onNameDraftChange,
  onRename,
}: AccountPoolListProps) {
  const { token } = antdTheme.useToken();

  return (
    <Card
      size="small"
      styles={{
        header: { padding: '10px 16px' },
        body: { padding: 0 },
      }}
      title={
        <Flex align="center" gap={8} wrap>
          <Text strong style={{ fontSize: 14 }}>
            共享账号池
          </Text>
          <Tag color="blue" variant="filled" className="tabular-nums" style={{ marginInlineEnd: 0 }}>
            {accountsCount}
          </Tag>
          {embedded && attentionCount > 0 && (
            <Tag color="error" variant="filled" className="tabular-nums" style={{ marginInlineEnd: 0 }}>
              {attentionCount} 个待验证
            </Tag>
          )}
        </Flex>
      }
      extra={
        <Flex align="center" gap={8} wrap>
          {accountsCount > 4 && (
            <Input
              size="small"
              allowClear
              prefix={<SearchOutlined style={{ color: token.colorTextTertiary }} />}
              placeholder="搜索备注或尾号"
              value={searchQuery}
              onChange={(event) => onSearchChange(event.target.value)}
              style={{ width: 164 }}
            />
          )}
          {accountsCount > 0 && (attentionCount > 0 || poolFilter !== 'all') && (
            <Segmented<PoolFilter>
              size="small"
              value={poolFilter}
              onChange={onPoolFilterChange}
              options={[
                { label: `全部 ${accountsCount}`, value: 'all' },
                { label: `正常 ${activeCount}`, value: 'active' },
                { label: `待验证 ${attentionCount}`, value: 'attention' },
              ]}
            />
          )}
          {embedded && (
            <Button size="small" icon={<ReloadOutlined />} loading={loading} onClick={onRefresh}>
              刷新
            </Button>
          )}
        </Flex>
      }
    >
      {loading && accountsCount === 0 ? (
        <Flex justify="center" style={{ padding: '44px 20px' }}>
          <Spin description="正在读取共享账号…" />
        </Flex>
      ) : accountsCount === 0 ? (
        <div style={{ padding: '40px 20px' }}>
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              <Flex vertical gap={4} align="center">
                <Text>账号池还是空的</Text>
                <Text type="secondary" style={{ fontSize: 12 }}>
                  {isCompact
                    ? '请在下方添加第一个中国移动账号'
                    : '请在右侧添加第一个中国移动账号，登录后所有功能自动复用'}
                </Text>
              </Flex>
            }
          />
        </div>
      ) : filteredAccounts.length === 0 ? (
        <div style={{ padding: '32px 20px' }}>
          <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="当前筛选条件下没有匹配的账号">
            <Button size="small" onClick={onResetFilters}>
              显示全部账号
            </Button>
          </Empty>
        </div>
      ) : (
        <div className="ws-acct-list">
          {filteredAccounts.map((record) => {
            const tone = getAccountTone(record.status, token);
            const isSelectedForRelogin = reloginTargetId === record.id;
            const isFocused = focusedId === record.id;
            const isEditing = editingId === record.id;
            const tail = getPhoneTail(record.phone_masked);
            const hasCheckedAt = Boolean(record.checked_at && Number(record.checked_at) > 0);
            const showPrimaryRelogin = tone.isError && !isSelectedForRelogin;

            const actionButtons = (
              <Space size={6} wrap={isCompact}>
                <Button
                  size="small"
                  color={isSelectedForRelogin || showPrimaryRelogin ? 'primary' : 'default'}
                  variant={
                    isSelectedForRelogin
                      ? 'solid'
                      : showPrimaryRelogin
                        ? 'filled'
                        : 'outlined'
                  }
                  icon={<KeyOutlined />}
                  disabled={working}
                  onClick={() => onSelectRelogin(record)}
                >
                  重新登录
                </Button>
                <Tooltip
                  title={
                    (checkReadyAt[record.id] ?? 0) > Date.now()
                      ? '刚刚已现签，一分钟内不重复请求'
                      : '校验登录态；失效会就地现签恢复'
                  }
                >
                  <Button
                    size="small"
                    icon={<SyncOutlined spin={checkingId === record.id} />}
                    disabled={working || (checkReadyAt[record.id] ?? 0) > Date.now()}
                    onClick={() => onCheck(record)}
                  >
                    校验
                  </Button>
                </Tooltip>
                <Popconfirm
                  title="确认退出该账号？"
                  description="退出将同时清除各功能中的对应会话。"
                  okText="确认退出"
                  cancelText="取消"
                  okButtonProps={{ danger: true }}
                  onConfirm={() => onLogout(record)}
                >
                  <Button size="small" type="text" danger icon={<DeleteOutlined />} disabled={working}>
                    退出
                  </Button>
                </Popconfirm>
              </Space>
            );

            return (
              <div
                key={record.id}
                className="ws-acct-item"
                data-selected={isSelectedForRelogin}
                data-focused={isFocused}
                style={
                  {
                    '--acct-accent': isSelectedForRelogin ? token.colorPrimary : tone.accent,
                  } as CSSProperties
                }
              >
                <Flex align="center" justify="space-between" gap={14}>
                  <Flex align="flex-start" gap={12} style={{ minWidth: 0, flex: 1 }}>
                    <div className="ws-acct-avatar-wrap">
                      <span
                        aria-hidden="true"
                        className="ws-acct-avatar tabular-nums"
                        style={{
                          background: tone.avatarBg,
                          color: tone.avatarColor,
                          border: `1px solid ${tone.avatarBorder}`,
                        }}
                      >
                        {tail || <MobileOutlined />}
                      </span>
                      <span
                        aria-hidden="true"
                        className="ws-acct-status-dot"
                        style={{ background: tone.accent }}
                      />
                    </div>

                    <Flex vertical gap={4} style={{ minWidth: 0, flex: 1 }}>
                      {isEditing ? (
                        <Flex align="center" gap={6} wrap>
                          <Input
                            size="small"
                            autoFocus
                            maxLength={40}
                            placeholder="输入账号备注，回车保存"
                            aria-label={`${record.phone_masked}的账号备注`}
                            disabled={working}
                            value={nameDrafts[record.id] ?? record.name ?? ''}
                            style={{ maxWidth: 220 }}
                            onChange={(event) => onNameDraftChange(record.id, event.target.value)}
                            onPressEnter={() => onRename(record)}
                            onKeyDown={(event) => {
                              if (event.key === 'Escape') {
                                onCancelEditRemark(record);
                              }
                            }}
                          />
                          <Button
                            size="small"
                            type="primary"
                            icon={<CheckOutlined />}
                            disabled={working}
                            aria-label={`保存${record.phone_masked}备注`}
                            onClick={() => onRename(record)}
                          />
                          <Button
                            size="small"
                            icon={<CloseOutlined />}
                            disabled={working}
                            aria-label="取消编辑备注"
                            onClick={() => onCancelEditRemark(record)}
                          />
                        </Flex>
                      ) : (
                        <Flex align="center" gap={8} wrap>
                          {record.name ? (
                            <>
                              <Text strong className="tabular-nums" style={{ fontSize: 15, lineHeight: '22px' }}>
                                {record.name}
                              </Text>
                              <span className="ws-acct-phone-chip tabular-nums">
                                {record.phone_masked}
                              </span>
                            </>
                          ) : (
                            <Text strong className="tabular-nums" style={{ fontSize: 15, lineHeight: '22px' }}>
                              {record.phone_masked}
                            </Text>
                          )}
                          <Tooltip title={record.name ? '修改备注' : '添加备注'}>
                            <Button
                              size="small"
                              type="text"
                              className="ws-acct-edit-trigger"
                              icon={<EditOutlined />}
                              disabled={working}
                              aria-label={`编辑${record.phone_masked}备注`}
                              onClick={() => onStartEditRemark(record)}
                              style={{ color: token.colorTextTertiary }}
                            >
                              {record.name ? undefined : '备注'}
                            </Button>
                          </Tooltip>
                          <AccountStatusTag status={record.status} />
                        </Flex>
                      )}

                      {record.message && (
                        <Tooltip title={record.message}>
                          <Flex align="center" gap={6} style={{ minWidth: 0 }}>
                            {tone.isError ? (
                              <ExclamationCircleOutlined
                                style={{ color: token.colorError, fontSize: 12, flexShrink: 0 }}
                              />
                            ) : record.status === 'active' ? (
                              <InfoCircleOutlined
                                style={{ color: token.colorTextTertiary, fontSize: 12, flexShrink: 0 }}
                              />
                            ) : (
                              <InfoCircleOutlined
                                style={{ color: token.colorWarning, fontSize: 12, flexShrink: 0 }}
                              />
                            )}
                            <Text
                              className="ws-clamp-1"
                              style={{
                                fontSize: 12.5,
                                color: tone.isError
                                  ? token.colorErrorText
                                  : token.colorTextSecondary,
                              }}
                            >
                              {record.message}
                            </Text>
                          </Flex>
                        </Tooltip>
                      )}

                      <Flex align="center" gap={12} wrap style={{ fontSize: 11.5, color: token.colorTextTertiary }}>
                        {record.device && (
                          <Tooltip title="该账号当前使用的设备身份；换手机或重装 APP 后需要重新导入档案">
                            <span className="ws-clamp-1">
                              <MobileOutlined style={{ marginInlineEnd: 4 }} />
                              {record.device}
                            </span>
                          </Tooltip>
                        )}
                        <span className="tabular-nums ws-nowrap">
                          <ClockCircleOutlined style={{ marginInlineEnd: 4 }} />
                          加入于 {formatBeijingTime(record.created_at, 'dateTimeMinutes', { epochSeconds: true })}
                        </span>
                        {hasCheckedAt && (
                          <span className="tabular-nums ws-nowrap">
                            最近校验 {formatBeijingTime(record.checked_at, 'dateTimeMinutes', { epochSeconds: true })}
                          </span>
                        )}
                      </Flex>
                    </Flex>
                  </Flex>

                  {!isCompact && <div style={{ flexShrink: 0 }}>{actionButtons}</div>}
                </Flex>

                {isCompact && <div className="ws-acct-item-footer">{actionButtons}</div>}
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}
