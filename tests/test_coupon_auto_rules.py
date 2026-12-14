import unittest
from decimal import Decimal

from features.coupons.auto import (
    DEFAULT_SETTINGS,
    fee_coupons,
    flow_amount_mb,
    pick_flow_coupon,
)


def item(**overrides):
    base = {
        'id': 'a' * 24,
        'name': '100MB流量日包券',
        'category': 'flow',
        'use_kind': 'flow',
        'status': 'available',
        'amount': '100',
        'unit': 'MB',
        'expires_at': '2026-12-20T10:00:00+08:00',
    }
    base.update(overrides)
    return base


class CouponAutoRulesTests(unittest.TestCase):
    def test_flow_amount_supports_mb_gb_and_unknown(self):
        self.assertEqual(flow_amount_mb(item(amount='100', unit='MB')), 100)
        self.assertEqual(flow_amount_mb(item(amount='1.5', unit='GB')), 1536)
        self.assertIsNone(flow_amount_mb(item(amount='', unit='')))

    def test_flow_order_is_expiry_then_smallest(self):
        items = [
            item(id='b' * 24, amount='200', expires_at='2026-12-21T10:00:00+08:00'),
            item(id='a' * 24, amount='100', expires_at='2026-12-20T10:00:00+08:00'),
            item(id='c' * 24, amount='50', expires_at='2026-12-20T10:00:00+08:00'),
        ]
        state = {'flow_used_mb': 0, 'small_count': 0, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, DEFAULT_SETTINGS, state)['id'], 'c' * 24)

    def test_flow_respects_total_cap_and_size_quotas_without_going_over(self):
        items = [
            item(id='a' * 24, amount='200', expires_at='2026-12-20T10:00:00+08:00'),
            item(id='b' * 24, amount='100', expires_at='2026-12-21T10:00:00+08:00'),
        ]
        state = {'flow_used_mb': 900, 'small_count': 0, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, DEFAULT_SETTINGS, state)['id'], 'b' * 24)
        state = {'flow_used_mb': 800, 'small_count': 2, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, DEFAULT_SETTINGS, state)['id'], 'a' * 24)

    def test_fee_only_matches_exact_exchange_face_value(self):
        items = [
            item(id='a' * 24, category='fee', use_kind='exchange', amount='2', unit='元'),
            item(id='b' * 24, category='fee', use_kind='exchange', amount='3', unit='元'),
            item(id='c' * 24, category='fee', use_kind='recharge', amount='2', unit='元'),
        ]
        self.assertEqual([row['id'] for row in fee_coupons(items, Decimal('2'))], ['a' * 24])
