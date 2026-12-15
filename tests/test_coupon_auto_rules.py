import unittest
from decimal import Decimal

from features.coupons.auto import (
    DEFAULT_SETTINGS,
    fee_coupons,
    flow_amount_mb,
    flow_remaining,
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

    def test_flow_amount_falls_back_to_name_for_non_numeric_amount(self):
        self.assertEqual(flow_amount_mb(item(amount='100MB', unit='')), 100)

    def test_flow_amount_rounds_up_to_at_least_one_mb(self):
        self.assertEqual(flow_amount_mb(item(amount='0.5', unit='MB')), 1)

    def test_flow_remaining_uses_common_domestic_flow_only(self):
        def usage(rows):
            return {'overview': rows}
        common = {'key': 'flow', 'name': '国内通用流量', 'unit': 'MB', 'remaining': '199.5'}
        self.assertEqual(flow_remaining(usage([common])), ('ok', Decimal('199.5')))
        self.assertEqual(
            flow_remaining(usage([{**common, 'unit': 'GB', 'remaining': '1.5'}])),
            ('ok', Decimal('1536')),
        )
        self.assertEqual(
            flow_remaining(usage([{**common, 'unlimited': True}])), ('unlimited', None))
        self.assertEqual(
            flow_remaining(usage([{**common, 'name': '定向流量'}])), ('unknown', None))
        self.assertEqual(
            flow_remaining(usage([{**common, 'remaining': None}])), ('unknown', None))
        self.assertEqual(flow_remaining({}), ('unknown', None))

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
        settings = {**DEFAULT_SETTINGS, 'flow_cap_mb': 1024}
        state = {'flow_used_mb': 900, 'small_count': 0, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, settings, state)['id'], 'b' * 24)
        state = {'flow_used_mb': 800, 'small_count': 2, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, settings, state)['id'], 'a' * 24)

    def test_rights_use_kind_participates(self):
        items = [item(id='a' * 24, use_kind='rights', amount='100')]
        state = {'flow_used_mb': 0, 'small_count': 0, 'large_count': 0}
        self.assertEqual(pick_flow_coupon(items, DEFAULT_SETTINGS, state)['id'], 'a' * 24)

    def test_excluded_and_non_available_flow_are_skipped(self):
        items = [
            item(id='a' * 24, amount='100'),
            item(id='b' * 24, amount='100', status='used'),
            item(id='c' * 24, amount='100'),
        ]
        state = {'flow_used_mb': 0, 'small_count': 0, 'large_count': 0}
        picked = pick_flow_coupon(items, DEFAULT_SETTINGS, state, excluded={'a' * 24})
        self.assertEqual(picked['id'], 'c' * 24)

    def test_large_limit_exhaustion_returns_none(self):
        items = [item(id='a' * 24, amount='200')]
        state = {'flow_used_mb': 0, 'small_count': 0, 'large_count': 1}
        self.assertIsNone(pick_flow_coupon(items, DEFAULT_SETTINGS, state))

    def test_fee_only_matches_exact_exchange_face_value(self):
        items = [
            item(id='a' * 24, name='2元话费兑换券', category='fee', use_kind='exchange', amount='2', unit='元'),
            item(id='b' * 24, name='3元话费兑换券', category='fee', use_kind='exchange', amount='3', unit='元'),
            item(id='c' * 24, name='2元话费满减券', category='fee', use_kind='recharge', amount='2', unit='元'),
        ]
        self.assertEqual([row['id'] for row in fee_coupons(items, Decimal('2'))], ['a' * 24])

    def test_fee_blank_target_matches_all_exchange_coupons(self):
        items = [
            item(id='a' * 24, name='2元话费兑换券', category='fee', use_kind='exchange', amount='2', unit='元',
                 expires_at='2026-12-20T10:00:00+08:00'),
            item(id='b' * 24, name='1元话费满减券', category='fee', use_kind='recharge', amount='1', unit='元',
                 expires_at='2026-12-19T10:00:00+08:00'),
            item(id='c' * 24, name='3元话费兑换券', category='fee', use_kind='exchange', amount='3', unit='元',
                 expires_at='2026-12-21T10:00:00+08:00'),
        ]
        self.assertEqual([row['id'] for row in fee_coupons(items, '')], ['a' * 24, 'c' * 24])

    def test_fee_order_is_by_expiry(self):
        items = [
            item(id='b' * 24, name='2元话费兑换券', category='fee', use_kind='exchange', amount='2', unit='元',
                 expires_at='2026-12-25T10:00:00+08:00'),
            item(id='a' * 24, name='2元话费兑换券', category='fee', use_kind='exchange', amount='2', unit='元',
                 expires_at='2026-12-20T10:00:00+08:00'),
        ]
        self.assertEqual([row['id'] for row in fee_coupons(items, '2')], ['a' * 24, 'b' * 24])

    def test_fee_decimal_equality_ignores_trailing_zeros(self):
        items = [
            item(id='a' * 24, name='2元话费兑换券', category='fee', use_kind='exchange', amount='2.00', unit='元'),
        ]
        self.assertEqual([row['id'] for row in fee_coupons(items, '2')], ['a' * 24])
