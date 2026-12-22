"""灵犀福利官：每周打卡满 3 次领取 0.5 元话费兑换券（仅首档）。"""
from __future__ import annotations

from activities.diy.client import DiyClient, DiyError, read_code

ENTRY = ('https://wx.10086.cn/qwhdhub/diy-client/1126095600'
         '?A_C_CODE=2klZWiQDtZ&channelId=P00000119582&yx=1608082001')
API = '/qwhdhub/api/diyLxWelfareOfficer'
LEVELS = ((1, 3, '0.5元话费兑换券'),)


class WelfareOfficerError(DiyError):
    pass


class WelfareOfficerClient(DiyClient):
    def run(self, entry=ENTRY):
        with self.session(entry) as (client, referer):
            clock = read_code(self._call(client, referer,
                API + '/diyQueryClockInRecordList', method='POST', body={}),
                stage='福利官打卡记录')
            catalog = read_code(self._call(client, referer, API + '/diyQueryAllPrize'),
                stage='福利官奖品目录')
            mine = read_code(self._call(client, referer, API + '/diyQueryPrizeList',
                method='POST', body={}), stage='福利官已领奖品')
            rows = clock if isinstance(clock, list) else []
            count = sum(1 for row in rows if isinstance(row, dict) and row.get('status'))
            mine_rows = [row for row in (mine if isinstance(mine, list) else [])
                         if isinstance(row, dict)]
            claimed = {int(str(row.get('level'))) for row in mine_rows
                       if str(row.get('level', '')).isdigit()}
            claimed_status = {int(str(row.get('level'))): str(row.get('couponStatus') or '').upper()
                              for row in mine_rows if str(row.get('level', '')).isdigit()}
            prizes = catalog if isinstance(catalog, list) else []
            messages, claimed_now = [], []
            for level, threshold, default_name in LEVELS:
                name = next((str(row.get('name') or '') for row in prizes
                             if isinstance(row, dict) and row.get('level') == level), default_name)
                if level in claimed:
                    status = claimed_status.get(level)
                    if status == 'NO_STOCK':
                        messages.append('%s：已抢光' % name)
                    elif status == 'EXPIRED':
                        messages.append('%s：已过期' % name)
                    elif status == 'USED':
                        messages.append('%s：已使用' % name)
                    else:
                        messages.append('%s：已领取' % name)
                    continue
                if count < threshold:
                    continue
                try:
                    result = read_code(self._call(client, referer, API + '/diyLotterySafely',
                        method='POST', body={'level': level, 'batchFlag': False}, writing=True),
                        stage='领取福利官奖品', writing=True)
                except DiyError as error:
                    if error.code in ('NOT_WON', 'EXPIRED', 'SOLD_OUT'):
                        messages.append('%s：%s' % (name, error))
                        continue
                    raise
                first = result[0] if isinstance(result, list) and result and isinstance(result[0], dict) else {}
                if first.get('claimStatus') == 'NO_STOCK':
                    messages.append('%s：已抢光' % name)
                    continue
                after = read_code(self._call(client, referer, API + '/diyQueryPrizeList',
                    method='POST', body={}), stage='福利官领取复查')
                verified = any(isinstance(row, dict) and str(row.get('level')) == str(level)
                               and str(row.get('couponStatus') or '').upper() != 'NO_STOCK'
                               for row in (after if isinstance(after, list) else []))
                if not verified:
                    messages.append('%s：领取接口已返回，但复查未查到，请稍后刷新确认' % name)
                    continue
                claimed_now.append(level)
                prize = str(first.get('prizeName') or first.get('name') or '')
                messages.append('%s：领取成功%s' % (name, '（%s）' % prize if prize else ''))
            if not messages:
                messages.append('本周打卡 %d 次，满 %d 次可领 0.5 元话费兑换券'
                                % (count, LEVELS[0][1]))
            return {'state': 'done', 'count': count, 'claimed_levels': sorted(claimed | set(claimed_now)),
                    'message': '；'.join(messages)}
