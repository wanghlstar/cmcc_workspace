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
    'clock': '08:05',
    'flow_cap_mb': 1024,
    'small_max_mb': 100,
    'small_limit': 2,
    'large_limit': 1,
    'fee_amount': '',
    'sms_timeout_seconds': 480,
}

FLOW_KINDS = frozenset(('flow', 'rights'))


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
    try:
        target = Decimal(str(target))
    except InvalidOperation:
        return []
    rows = [
        item for item in items
        if item.get('status') == 'available'
        and item.get('category') == 'fee'
        and item.get('use_kind') == 'exchange'
        and _fee_amount(item) == target
    ]
    return sorted(rows, key=_expiry)


def _fee_amount(item):
    try:
        return Decimal(str(item.get('amount') or ''))
    except InvalidOperation:
        return None
