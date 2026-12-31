"""Activate sign-in BUSINESS_COUPON rewards in the 灵犀超级加倍 giftDelivery activity."""
from __future__ import annotations

ENTRY = ('https://wx.10086.cn/qwhdhub/diy-client/1126121356'
         '?A_C_CODE=cobifWncju&channelId=P00000007123')
COMPONENT = 'YhBAT90-0CdD6RFzzk5E'


def activate_super_double(credentials_provider, prize, *, force=False):
    prize = prize if isinstance(prize, dict) else {}
    if not force and str(prize.get('prizeCategory') or '') != 'BUSINESS_COUPON':
        return None
    from activities.diy.client import DiyClient, DiyError, read_code

    entry = str(prize.get('useUrl') or '').strip() or ENTRY
    client = DiyClient(credentials_provider)
    try:
        with client.session(entry) as (session, referer):
            remain = read_code(client._call(session, referer,
                '/qwhdhub/diyLottery/period/remain/' + COMPONENT,
                method='POST', body={}), stage='灵犀超级加倍次数') or {}
            left = remain.get('remain') if isinstance(remain, dict) else None
            if not isinstance(left, (int, float)) or left <= 0:
                return {'state': 'skipped', 'message': '灵犀超级加倍今日无激活次数（可能已激活）'}
            try:
                result = read_code(client._call(session, referer,
                    '/qwhdhub/diyLottery/lotterySafely/' + COMPONENT, writing=True),
                    stage='激活签到奖励', writing=True)
            except DiyError as error:
                if error.code in ('NOT_WON', 'NO_STOCK', 'NO_CHANCE'):
                    return {'state': 'not_won', 'message': '灵犀超级加倍未激活成功：' + str(error)}
                raise
    except DiyError as error:
        return {'state': 'failed', 'message': '签到奖励激活未完成：' + str(error),
                'uncertain': error.uncertain, 'code': error.code}
    names = [str(row.get('prizeName') or row.get('name') or '') for row in (result if isinstance(result, list) else [])
             if isinstance(row, dict)]
    name = next((item for item in names if item), '')
    return {'state': 'activated', 'message': '已自动激活签到奖励' + ('：' + name if name else ''),
            'prize': name}
