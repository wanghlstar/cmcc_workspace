"""Pure selection rules for coupon auto-redemption.

``flow_amount_mb`` treats a missing amount as unknown and returns ``None`` so
the coupon is skipped; a non-empty but unparsable amount may fall back to the
coupon name (e.g. ``"100MB"``) to recover its size.
"""
from decimal import Decimal, InvalidOperation
import math
import re

DEFAULT_SETTINGS = {
    'enabled': False,
    'clock': '07:30',
    'flow_enabled': True,
    'fee_enabled': True,
    'low_flow_enabled': False,
    'low_flow_threshold_mb': 200,
    'low_flow_clock_1': '09:10',
    'low_flow_clock_2': '13:10',
    'low_flow_max_coupons': 1,
    'flow_cap_mb': 500,
    'small_max_mb': 100,
    'small_limit': 2,
    'large_limit': 1,
    'fee_amount': '',
    'sms_timeout_seconds': 280,
}

FLOW_KINDS = frozenset(('flow', 'rights'))
COMMON_FLOW_NAME = '国内通用流量'


def flow_amount_mb(item):
    raw = str(item.get('amount') or '').strip()
    unit = str(item.get('unit') or '').strip().upper()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        match = re.search(r'(\d+(?:\.\d+)?)\s*(GB|MB|G|M)', str(item.get('name') or ''), re.I)
        if not match:
            return None
        value, unit = Decimal(match.group(1)), match.group(2).upper()
    if not value.is_finite() or value <= 0:
        return None
    if unit in ('GB', 'G'):
        value *= 1024
    elif unit not in ('MB', 'M'):
        return None
    return math.ceil(value)


def flow_remaining(usage):
    """Return (status, MB) for the common domestic flow remaining amount."""
    if not isinstance(usage, dict) or not isinstance(usage.get('overview'), list):
        return 'unknown', None
    rows = [
        row for row in usage['overview']
        if isinstance(row, dict) and row.get('key') == 'flow'
        and row.get('name') == COMMON_FLOW_NAME
    ]
    if len(rows) != 1:
        return 'unknown', None
    row = rows[0]
    if row.get('unlimited'):
        return 'unlimited', None
    raw = row.get('remaining')
    if raw is None or isinstance(raw, bool):
        return 'unknown', None
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return 'unknown', None
    if not value.is_finite():
        return 'unknown', None
    unit = str(row.get('unit') or '').strip().upper()
    if unit == 'GB':
        value *= 1024
    elif unit == 'KB':
        value /= 1024
    elif unit != 'MB':
        return 'unknown', None
    return 'ok', max(Decimal(0), value)


def _expiry(item):
    # Missing expiry sorts last ('9999' > any ISO date) so a coupon with a
    # known expiry is always considered first.
    return str(item.get('expires_at') or '9999')


def pick_flow_coupon(items, settings, state, excluded=None):
    excluded = excluded or set()
    small_max_mb = int(settings['small_max_mb'])
    flow_cap_mb = int(settings['flow_cap_mb'])
    small_limit = int(settings['small_limit'])
    large_limit = int(settings['large_limit'])
    rows = []
    for item in items:
        if item.get('id') in excluded or item.get('status') != 'available':
            continue
        if item.get('use_kind') not in FLOW_KINDS:
            continue
        amount = flow_amount_mb(item)
        if amount is not None:
            rows.append((_expiry(item), amount, item))
    rows.sort(key=lambda row: (row[0], row[1]))
    for _, amount, item in rows:
        small = amount <= small_max_mb
        if state['flow_used_mb'] + amount > flow_cap_mb:
            continue
        if small and state['small_count'] >= small_limit:
            continue
        if not small and state['large_count'] >= large_limit:
            continue
        return item
    return None


def fee_coupons(items, target):
    text = '' if target is None else str(target).strip()
    wanted = None
    if text:
        try:
            wanted = Decimal(text)
        except InvalidOperation:
            return []
    rows = [
        item for item in items
        if item.get('status') == 'available'
        and item.get('category') == 'fee'
        and '话费兑换券' in str(item.get('name') or '')
        and (wanted is None or _fee_amount(item) == wanted)
    ]
    return sorted(rows, key=_expiry)


def _fee_amount(item):
    try:
        return Decimal(str(item.get('amount') or ''))
    except InvalidOperation:
        return None
