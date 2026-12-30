"""幸运三日签（activityId 17451/17452）：核对第二/三天抽奖资格并抽奖。"""
from __future__ import annotations

from datetime import datetime, timezone

from recharge.cmcc import SHANGHAI
from activities.coc3_shop import Coc3Error, Coc3ShopClient

ORIGIN = 'https://dev.coc.10086.cn'
PAGE_URL = (ORIGIN + '/coc3/canvas/rightsmarket-h5-canvas/online/26xysrqtyld'
            '?channelCode=P00000156964')
ACTIVITIES = ((17451, '第二天'), (17452, '第三天'))


def _parse_iso(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)


class LuckyThreeClient(Coc3ShopClient):
    page_url = PAGE_URL

    def __init__(self, credentials_provider, *, credential_cache=None, session_factory=None,
                 sleep=None, now=None):
        super().__init__(credentials_provider, credential_cache=credential_cache,
                         session_factory=session_factory, sleep=sleep)
        self.now = now or (lambda: datetime.now(SHANGHAI))

    def status(self):
        now = self.now().astimezone(timezone.utc)
        rows = []
        with self.connect() as session:
            for activity_id, label in ACTIVITIES:
                data = self.current_lottery(session, activity_id)
                activity = data.get('activity') if isinstance(data.get('activity'), dict) else {}
                end = _parse_iso(activity.get('endTime'))
                rows.append({
                    'activity_id': activity_id, 'label': label,
                    'name': activity.get('name') or ('幸运三日签' + label),
                    'end_time': activity.get('endTime'),
                    'expired': bool(end and now > end),
                    'can_lottery': data.get('lotteryCheck') is True,
                    'sku_id': data.get('skuId'),
                })
        return rows

    def run(self):
        messages, wins = [], []
        failed = uncertain = False
        now = self.now().astimezone(timezone.utc)
        try:
            with self.connect() as session:
                for activity_id, label in ACTIVITIES:
                    data = self.current_lottery(session, activity_id)
                    activity = data.get('activity') if isinstance(data.get('activity'), dict) else {}
                    end = _parse_iso(activity.get('endTime'))
                    if end is not None and now > end:
                        messages.append('%s：该场次已结束' % label)
                        continue
                    if data.get('lotteryCheck') is not True:
                        messages.append('%s：当前未取得抽奖资格' % label)
                        continue
                    try:
                        name = self.draw_lucky_three(
                            session, activity_id=activity_id, sku_id=data.get('skuId'),
                            stage='幸运三日签' + label + '抽奖')
                    except Coc3Error as error:
                        if error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH'):
                            raise
                        messages.append('%s：抽奖未完成（%s）' % (label, error))
                        failed = True
                        uncertain = uncertain or error.uncertain
                        if error.uncertain:
                            break
                        continue
                    if not name:
                        messages.append('%s：抽奖结果未知，奖品待核对，未重复抽奖' % label)
                        failed = uncertain = True
                        continue
                    wins.append(name)
                    messages.append('%s：抽奖获得「%s」' % (label, name))
        except Coc3Error as error:
            messages.append(str(error))
            uncertain = error.uncertain
            if error.code in ('APP_LOGIN_REQUIRED', 'ACCOUNT_MISMATCH'):
                return {'state': 'login_required', 'message': '；'.join(messages),
                        'uncertain': uncertain, 'code': error.code, 'wins': wins}
            failed = True
        if messages:
            messages.insert(0, '幸运三日签')
        return {
            'state': 'failed' if failed or uncertain else 'done',
            'message': '；'.join(messages) or '幸运三日签：当前无可抽奖场次',
            'uncertain': uncertain,
            'wins': wins,
            'code': '' if not failed else 'PARTIAL_FAILED',
        }
