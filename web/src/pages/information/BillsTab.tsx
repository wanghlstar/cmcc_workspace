import { LeftOutlined, RightOutlined } from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Col,
  Collapse,
  Descriptions,
  Empty,
  Flex,
  Modal,
  Row,
  Select,
  Skeleton,
  Space,
  Statistic,
  Table,
  Tag,
  Typography,
} from 'antd';
import type { TableColumnsType } from 'antd';
import { useEffect, useMemo, useState } from 'react';
import type { BillLineItem, BillResponse, BillSection } from '../../api/information';
import type { AccountPublic } from '../../api/types';
import { openAccountManager } from '../../core/events';

const { Text } = Typography;

const LOGIN_REQUIRED_CODES = new Set([
  'APP_LOGIN_REQUIRED',
  'APP_SESSION_EXPIRED',
  'BILL_LOGIN_REQUIRED',
  'BILLS_LOGIN_REQUIRED',
  'USAGE_LOGIN_REQUIRED',
  'SERVICES_LOGIN_REQUIRED',
]);

function formatMonth(value: string): string {
  if (!value || value.length < 6) return '月度账单';
  return `${value.slice(0, 4)} 年 ${Number(value.slice(4))} 月`;
}

function amountText(value?: string | null): string {
  if (value === null || value === undefined || value === '') return '—';
  return String(value);
}

function formatBeijingTime(iso?: string): string {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(date);
}

function hasBillDetails(item: BillLineItem): boolean {
  return Boolean(item.children && item.children.length > 0 && item.compact_details !== true);
}

function isActivityRebate(section: BillSection, item: BillLineItem): boolean {
  return section.name === '代付与返费明细' && item.name === '活动返费';
}

interface BillTreeRow {
  key: string;
  name: string;
  original?: string | null;
  discount?: string | null;
  amount?: string | null;
  children?: BillTreeRow[];
}

function toBillTreeRows(items: BillLineItem[], prefix = ''): BillTreeRow[] {
  return items.map((item, idx) => {
    const key = `${prefix}${idx}`;
    return {
      key,
      name: item.name,
      original: item.original,
      discount: item.discount,
      amount: item.amount,
      children: hasBillDetails(item) ? toBillTreeRows(item.children!, `${key}.`) : undefined,
    };
  });
}

function collectExpandableKeys(rows: BillTreeRow[]): string[] {
  const keys: string[] = [];
  for (const row of rows) {
    if (row.children && row.children.length > 0) {
      keys.push(row.key);
      keys.push(...collectExpandableKeys(row.children));
    }
  }
  return keys;
}

export interface BillsTabProps {
  selectedAccount?: AccountPublic;
  months: string[];
  month: string;
  onChangeMonth: (month: string) => void;
  bill: BillResponse | null;
  loading: boolean;
  refreshingAccounts: boolean;
  errorMessage: string;
  errorCode: string;
}

export function BillsTab({
  selectedAccount,
  months,
  month,
  onChangeMonth,
  bill,
  loading,
  refreshingAccounts,
  errorMessage,
  errorCode,
}: BillsTabProps) {
  const [expandedKeys, setExpandedKeys] = useState<string[]>([]);
  const [rebateModalItem, setRebateModalItem] = useState<BillLineItem | null>(null);

  const treeRows = useMemo(() => toBillTreeRows(bill?.items ?? []), [bill]);
  const allExpandableKeys = useMemo(() => collectExpandableKeys(treeRows), [treeRows]);

  useEffect(() => {
    setExpandedKeys(allExpandableKeys);
    setRebateModalItem(null);
  }, [bill?.month, bill?.queried_at, allExpandableKeys]);

  const monthIdx = months.indexOf(month);
  const quickWindowStart = Math.max(0, Math.min(monthIdx - 2, months.length - 7));
  const quickMonths = months.slice(quickWindowStart, quickWindowStart + 7);

  const needsLogin = Boolean(
    selectedAccount
      && (LOGIN_REQUIRED_CODES.has(errorCode)
        || (!bill && selectedAccount.status === 'login_required')),
  );

  const payments =
    bill?.sections?.find((section) => section.name === '代付与返费明细')?.items ?? [];
  const rebateCents = Math.round(Number(amountText(bill?.rebate)) * 100);
  const firstPayment = payments[0];
  const isSingleActivityRebate =
    payments.length === 1
    && firstPayment?.name === '活动返费'
    && Math.round(Math.abs(Number(amountText(firstPayment.amount))) * 100) === rebateCents;

  const summaryItems = (bill?.summary ?? []).filter((item) => amountText(item.amount) !== '—');
  const savingItem = summaryItems.find((item) => item.name === '本月为您节省');
  const extraSummary = summaryItems.filter((item) => item !== savingItem);
  const savingDetails =
    bill?.sections?.find((section) => section.name === '节省明细')?.items ?? [];

  const columns: TableColumnsType<BillTreeRow> = [
    {
      title: '消费项目',
      dataIndex: 'name',
      key: 'name',
    },
    {
      title: '原价（元）',
      dataIndex: 'original',
      key: 'original',
      align: 'right',
      width: 115,
      render: (value?: string | null) => (
        <Text
          className="tabular-nums"
          type={value && Number(value) < 0 ? 'success' : undefined}
        >
          {amountText(value)}
        </Text>
      ),
    },
    {
      title: '减免（元）',
      dataIndex: 'discount',
      key: 'discount',
      align: 'right',
      width: 115,
      render: (value?: string | null) => (
        <Text
          className="tabular-nums"
          type={value && Math.abs(Number(value)) > 0 ? 'success' : undefined}
        >
          {amountText(value)}
        </Text>
      ),
    },
    {
      title: '实际消费（元）',
      dataIndex: 'amount',
      key: 'amount',
      align: 'right',
      width: 130,
      render: (value?: string | null) => (
        <Text
          strong
          className="tabular-nums"
          type={value && Number(value) < 0 ? 'success' : undefined}
        >
          {amountText(value)}
        </Text>
      ),
    },
  ];

  const syncText = loading
    ? bill
      ? '正在刷新，显示上次查询结果…'
      : '正在查询官方账单…'
    : bill?.queried_at
      ? `北京时间 · 最近查询 ${formatBeijingTime(bill.queried_at)}`
      : errorMessage
        ? '查询未完成'
        : refreshingAccounts
          ? '正在读取共享账号…'
          : '尚未查询账单';

  const rebateDetails = rebateModalItem
    ? rebateModalItem.compact_details
      ? []
      : (rebateModalItem.children ?? []).flatMap((child) =>
          child.children && child.children.length > 0 ? child.children : [child],
        )
    : [];

  return (
    <Flex vertical gap={12}>
      <Flex align="center" justify="space-between" wrap gap={10}>
        <Space size={6} wrap>
          <Button
            size="small"
            icon={<LeftOutlined />}
            aria-label="查看上一个可查月份"
            disabled={monthIdx < 0 || monthIdx === months.length - 1}
            onClick={() => {
              const target = months[monthIdx + 1];
              if (target) onChangeMonth(target);
            }}
          />
          <Select
            size="small"
            style={{ width: 148 }}
            disabled={months.length === 0}
            value={month || undefined}
            placeholder="暂无可查月份"
            options={months.map((value) => ({ value, label: formatMonth(value) }))}
            onChange={onChangeMonth}
          />
          <Button
            size="small"
            icon={<RightOutlined />}
            aria-label="查看下一个可查月份"
            disabled={monthIdx <= 0}
            onClick={() => {
              const target = months[monthIdx - 1];
              if (target) onChangeMonth(target);
            }}
          />
        </Space>
        <Text type="secondary" style={{ fontSize: 12 }} className="tabular-nums">
          {syncText}
        </Text>
      </Flex>

      {quickMonths.length > 1 && (
        <Flex gap={6} wrap>
          {quickMonths.map((value) => (
            <Button
              key={value}
              size="small"
              type={value === month ? 'primary' : 'default'}
              onClick={() => onChangeMonth(value)}
            >
              {value.slice(0, 4)}/{Number(value.slice(4))}月
            </Button>
          ))}
        </Flex>
      )}

      {(errorMessage || needsLogin) && (
        <Alert
          type={needsLogin ? 'warning' : 'error'}
          showIcon
          title={errorMessage || '该账号需要恢复登录，可在账号管理中继续。'}
          action={
            needsLogin && selectedAccount ? (
              <Button
                size="small"
                type="primary"
                onClick={() => openAccountManager({ reloginId: selectedAccount.id })}
              >
                恢复登录
              </Button>
            ) : undefined
          }
        />
      )}

      {loading && !bill ? (
        <Card size="small">
          <Skeleton active paragraph={{ rows: 5 }} />
        </Card>
      ) : !bill ? (
        <Card size="small">
          <Empty
            image={Empty.PRESENTED_IMAGE_SIMPLE}
            description={
              !selectedAccount
                ? refreshingAccounts
                  ? '正在读取共享账号…'
                  : '账号池为空，请先通过账号管理添加账号。'
                : errorMessage
                  ? '本次查询未完成，请点击“刷新信息”重试。'
                  : !month
                    ? '当前没有可查询的账单月份。'
                    : '选择账号和月份后查询账单。'
            }
          />
        </Card>
      ) : (
        <>
          <Row gutter={[12, 12]}>
            <Col xs={12} sm={8} lg={6}>
              <Card size="small">
                <Statistic
                  title="实际应付（元）"
                  value={amountText(bill.payable)}
                  className="tabular-nums"
                />
              </Card>
            </Col>
            <Col xs={12} sm={8} lg={6}>
              <Card size="small">
                <Statistic
                  title="本号码共消费（元）"
                  value={amountText(bill.total)}
                  className="tabular-nums"
                />
              </Card>
            </Col>
            <Col xs={12} sm={8} lg={6}>
              <Card size="small">
                <Statistic
                  title="当前余额（元）"
                  value={amountText(bill.balance)}
                  className="tabular-nums"
                />
              </Card>
            </Col>
            <Col xs={12} sm={24} lg={6}>
              <Card size="small">
                <Flex vertical gap={4}>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    费用构成（元）
                  </Text>
                  <Text className="tabular-nums" style={{ fontSize: 13 }}>
                    原价 {amountText(bill.original)} − 减免 {amountText(bill.discount)} −{' '}
                    {isSingleActivityRebate ? '活动返费' : '返费抵扣'} {amountText(bill.rebate)}
                  </Text>
                  <Text type="secondary" style={{ fontSize: 12 }}>
                    账期：{bill.period || formatMonth(month)}
                  </Text>
                </Flex>
              </Card>
            </Col>
          </Row>

          <Card
            size="small"
            title="账单明细"
            extra={
              allExpandableKeys.length > 0 ? (
                <Space size={6}>
                  <Button size="small" onClick={() => setExpandedKeys(allExpandableKeys)}>
                    展开全部
                  </Button>
                  <Button size="small" onClick={() => setExpandedKeys([])}>
                    收起明细
                  </Button>
                </Space>
              ) : undefined
            }
          >
            {treeRows.length > 0 ? (
              <Table
                rowKey="key"
                size="small"
                tableLayout="fixed"
                pagination={false}
                columns={columns}
                dataSource={treeRows}
                scroll={{ x: 540 }}
                expandable={{
                  expandedRowKeys: expandedKeys,
                  onExpandedRowsChange: (keys) => setExpandedKeys(keys.map(String)),
                }}
                summary={() => (
                  <Table.Summary>
                    {bill.total !== null && bill.total !== undefined && (
                      <Table.Summary.Row>
                        <Table.Summary.Cell index={0}>
                          <Text strong>合计</Text>
                        </Table.Summary.Cell>
                        <Table.Summary.Cell index={1} align="right">
                          <Text className="tabular-nums">{amountText(bill.original)}</Text>
                        </Table.Summary.Cell>
                        <Table.Summary.Cell index={2} align="right">
                          <Text
                            className="tabular-nums"
                            type={Number(bill.discount) > 0 ? 'success' : undefined}
                          >
                            {Number(bill.discount) > 0
                              ? `-${amountText(bill.discount)}`
                              : amountText(bill.discount)}
                          </Text>
                        </Table.Summary.Cell>
                        <Table.Summary.Cell index={3} align="right">
                          <Text strong className="tabular-nums">
                            {amountText(bill.total)}
                          </Text>
                        </Table.Summary.Cell>
                      </Table.Summary.Row>
                    )}
                    {payments
                      .filter((item) => item.name === '活动返费')
                      .map((item, idx) => (
                        <Table.Summary.Row key={`rebate-${idx}`}>
                          <Table.Summary.Cell index={0} colSpan={3}>
                            <Button
                              type="link"
                              size="small"
                              style={{ paddingInline: 0 }}
                              onClick={() => setRebateModalItem(item)}
                            >
                              活动返费明细 ›
                            </Button>
                          </Table.Summary.Cell>
                          <Table.Summary.Cell index={3} align="right">
                            <Text className="tabular-nums" type="success">
                              {amountText(item.amount)}
                            </Text>
                          </Table.Summary.Cell>
                        </Table.Summary.Row>
                      ))}
                    {bill.payable !== null && bill.payable !== undefined && (
                      <Table.Summary.Row>
                        <Table.Summary.Cell index={0} colSpan={3}>
                          <Text strong>实际应付</Text>
                        </Table.Summary.Cell>
                        <Table.Summary.Cell index={3} align="right">
                          <Text strong className="tabular-nums">
                            {amountText(bill.payable)}
                          </Text>
                        </Table.Summary.Cell>
                      </Table.Summary.Row>
                    )}
                  </Table.Summary>
                )}
              />
            ) : (
              <Empty
                image={Empty.PRESENTED_IMAGE_SIMPLE}
                description={bill.message || '该月暂无账单明细。'}
              />
            )}
          </Card>

          {(bill.sections ?? [])
            .filter((section) => !(savingItem && section.name === '节省明细'))
            .map((section, sectionIdx) => {
              const visible = section.items.filter(
                (item) => !(bill.items.length > 0 && isActivityRebate(section, item)),
              );
              if (visible.length === 0) return null;
              return (
                <Card key={`${section.name}-${sectionIdx}`} size="small" title={section.name}>
                  <Flex vertical gap={8}>
                    {visible.map((item, itemIdx) => {
                      const openRebate = isActivityRebate(section, item);
                      return (
                        <Flex
                          key={`${item.name}-${itemIdx}`}
                          align="center"
                          justify="space-between"
                          gap={8}
                          style={{
                            padding: '6px 10px',
                            borderRadius: 6,
                            background: 'var(--theme-raised)',
                          }}
                        >
                          <Space size={8}>
                            <Text strong>{item.name}</Text>
                            {openRebate && (
                              <Button
                                size="small"
                                type="link"
                                style={{ paddingInline: 0 }}
                                onClick={() => setRebateModalItem(item)}
                              >
                                查看明细
                              </Button>
                            )}
                          </Space>
                          <Text className="tabular-nums">
                            {amountText(item.amount)} 元
                          </Text>
                        </Flex>
                      );
                    })}
                  </Flex>
                </Card>
              );
            })}

          {savingItem && (
            <Collapse
              size="small"
              items={[
                {
                  key: 'saving',
                  label: (
                    <Flex align="center" justify="space-between" style={{ width: '100%' }}>
                      <span>本月为您节省</span>
                      <Tag color="success" variant="filled" className="tabular-nums">
                        {amountText(savingItem.amount)} 元
                      </Tag>
                    </Flex>
                  ),
                  children:
                    savingDetails.length > 0 ? (
                      <Descriptions size="small" column={1} bordered>
                        {savingDetails.map((item, idx) => (
                          <Descriptions.Item key={idx} label={item.name}>
                            <span className="tabular-nums">{amountText(item.amount)} 元</span>
                          </Descriptions.Item>
                        ))}
                      </Descriptions>
                    ) : (
                      <Text type="secondary">暂无分项节省明细。</Text>
                    ),
                },
              ]}
            />
          )}

          {extraSummary.length > 0 && (
            <Card size="small" title="更多账单摘要">
              <Descriptions size="small" column={{ xs: 1, sm: 2, lg: 3 }}>
                {extraSummary.map((item, idx) => (
                  <Descriptions.Item key={idx} label={item.name}>
                    <span className="tabular-nums">{amountText(item.amount)} 元</span>
                  </Descriptions.Item>
                ))}
              </Descriptions>
            </Card>
          )}

          {bill.notes.length > 0 && (
            <Collapse
              size="small"
              items={[
                {
                  key: 'bill-notes',
                  label: `官方账单说明（${bill.notes.length}）`,
                  children: (
                    <ul style={{ margin: 0, paddingInlineStart: 18 }}>
                      {bill.notes.map((note, idx) => (
                        <li key={idx}>
                          <Text type="secondary" style={{ fontSize: 12 }}>
                            {note}
                          </Text>
                        </li>
                      ))}
                    </ul>
                  ),
                },
              ]}
            />
          )}
        </>
      )}

      <Modal
        open={rebateModalItem !== null}
        title="活动返费明细"
        footer={
          <Button onClick={() => setRebateModalItem(null)}>关闭</Button>
        }
        onCancel={() => setRebateModalItem(null)}
        destroyOnHidden
      >
        {rebateModalItem && (
          <Flex vertical gap={12}>
            <Text type="secondary">活动返还的话费用于抵扣当月账单。</Text>
            <Statistic
              title="本月使用返费"
              value={
                amountText(rebateModalItem.amount) === '—'
                  ? '—'
                  : `${amountText(rebateModalItem.amount).replace(/^-/, '')} 元`
              }
              className="tabular-nums"
            />
            {rebateDetails.length > 0 ? (
              <Descriptions size="small" column={1} bordered>
                {rebateDetails.map((detail, idx) => (
                  <Descriptions.Item
                    key={idx}
                    label={
                      <span>
                        {detail.name}
                        {detail.date ? (
                          <Text type="secondary" style={{ fontSize: 11, marginInlineStart: 6 }}>
                            {detail.date}
                          </Text>
                        ) : null}
                      </span>
                    }
                  >
                    <span className="tabular-nums">{amountText(detail.amount)} 元</span>
                  </Descriptions.Item>
                ))}
              </Descriptions>
            ) : (
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="该账单未提供返费分项。" />
            )}
          </Flex>
        )}
      </Modal>
    </Flex>
  );
}
