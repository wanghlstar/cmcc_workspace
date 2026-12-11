"""灵犀福利官：每周打卡 3/5/7 次领取 0.5/2/3 元话费券。"""
from __future__ import annotations

from activities.diy.client import DiyClient, DiyError, read_code

ENTRY = ('https://wx.10086.cn/qwhdhub/diy-client/1126095600'
         '?A_C_CODE=2klZWiQDtZ&channelId=P00000119582&yx=1608082001')
API = '/qwhdhub/api/diyLxWelfareOfficer'
LEVELS = ((1, 3, '0.5元话费兑换券'), (2, 5, '2元话费加赠券'), (3, 7, '3元话费加赠券'))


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
            claimed = {int(row['level']) for row in (mine if isinstance(mine, list) else [])
                       if isinstance(row, dict) and str(row.get('level', '')).isdigit()}
            prizes = catalog if isinstance(catalog, list) else []
            claimed_names = {str(row.get('name') or '') for row in (mine if isinstance(mine, list) else [])
                             if isinstance(row, dict)}
            messages, claimed_now = [], []
            for level, threshold, default_name in LEVELS:
                if count < threshold or level in claimed:
                    continue
                name = next((str(row.get('name') or '') for row in prizes
                             if isinstance(row, dict) and row.get('level') == level), default_name)
                if name and name in claimed_names:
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
                claimed_now.append(level)
                prize = ''
                if isinstance(result, dict):
                    prize = str(result.get('prizeName') or result.get('name') or '')
                elif isinstance(result, list) and result and isinstance(result[0], dict):
                    prize = str(result[0].get('prizeName') or result[0].get('name') or '')
                messages.append('%s：领取成功%s' % (name, '（%s）' % prize if prize else ''))
            if not messages:
                if count >= 7:
                    messages.append('本周打卡 %d 次，奖励已领完' % count)
                else:
                    messages.append('本周打卡 %d 次，未到下一档奖励' % count)
            return {'state': 'done', 'count': count, 'claimed_levels': sorted(claimed | set(claimed_now)),
                    'message': '；'.join(messages)}
