import tempfile
import time
import unittest
from pathlib import Path
from threading import Lock
from types import SimpleNamespace

from features.coupons.sms_webhook import CouponSmsWebhook, extract_verification_code, masked_phone_from_text
from workspace.accounts.storage import DatabaseLoginStorage
from features.coupons.use import CouponUseError, CouponUseManager


def live_operation(operation_id='op-1', phone='13800000000', *, requires_sms=True, sms_sent=True,
                   result=None, serial=''):
    return SimpleNamespace(
        id=operation_id, login_id='acc-1', coupon_id='coupon-1', key='key-1', context=object(),
        result=result, expires=time.monotonic() + 600, lock=Lock(), user={'number': phone},
        requires_sms=requires_sms, sms_sent=sms_sent, serial=serial,
        sms_code='', sms_received_at=0, sms_sender='',
    )


class CouponSmsWebhookTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / 'state.sqlite3'
        self.storage = DatabaseLoginStorage(
            path, protect=lambda value: b'enc:' + value,
            unprotect=lambda value: value.removeprefix(b'enc:'),
        )
        self.manager = CouponUseManager(lambda _login_id: {'phone': '13800000000'}, self.storage)

    def test_extracts_only_one_six_digit_code(self):
        self.assertEqual(extract_verification_code('【中国移动】验证码：123456，5分钟内有效'), '123456')
        self.assertEqual(extract_verification_code('动态码 654321，尾号 1234'), '654321')
        self.assertEqual(extract_verification_code('验证码 123456 / 654321'), '')
        self.assertEqual(extract_verification_code('订单 12345678 已完成'), '')
        sms = ('【中国移动】(验证密码)055122。尊敬的客户，您好！您正在中国移动线上渠道为号码136****8927'
               '兑换统一营销流量日包-100MB（编号：25JT206613），资费0元，本产品无合约捆绑，'
               '不涉及违约责任，含100MB通用流量日包(除港澳台地区)，订购成功后立即生效，24小时后自动失效。'
               '验证码有效期5分钟，若非本人操作请勿泄露。')
        self.assertEqual(extract_verification_code(sms), '055122')
        self.assertEqual(extract_verification_code('编号 25JT206613，密码 055122'), '055122')
        self.assertEqual(extract_verification_code('编号 ABC123456XYZ，密码 055122'), '055122')

    def test_matches_single_waiting_operation_and_keeps_code_in_memory(self):
        operation = live_operation()
        self.manager.operations[operation.id] = operation
        result = self.manager.receive_sms('验证码 123456', sender='10086')
        self.assertTrue(result['accepted'])
        self.assertEqual(operation.sms_code, '123456')
        self.assertEqual(self.manager.sms_status(operation.id)['sms_code'], '123456')
        self.assertNotIn('123456', str(self.manager.data))

    def test_status_before_any_forward_is_empty_without_attribute_error(self):
        operation = live_operation()
        del operation.sms_code
        del operation.sms_received_at
        del operation.sms_sender
        self.manager.operations[operation.id] = operation
        self.assertEqual(self.manager.sms_status(operation.id),
                         {'received': False, 'sms_code': '', 'received_at': 0.0, 'sender': ''})

    def test_phone_disambiguates_two_waiting_operations_and_rejects_unknown_operation(self):
        first = live_operation('op-1', '13800000001')
        second = live_operation('op-2', '13800000002')
        self.manager.operations[first.id] = first
        self.manager.operations[second.id] = second
        with self.assertRaises(CouponUseError) as error:
            self.manager.receive_sms('验证码 123456')
        self.assertEqual(error.exception.code, 'SMS_OPERATION_AMBIGUOUS')
        self.manager.receive_sms('验证码 123456', phone='138****0002')
        self.assertEqual(second.sms_code, '123456')
        self.assertEqual(first.sms_code, '')
        with self.assertRaises(CouponUseError) as missing:
            self.manager.receive_sms('验证码 123456', operation_id='missing')
        self.assertEqual(missing.exception.code, 'SMS_OPERATION_MISSING')

    def test_masked_phone_from_text_extracts_forwarded_masked_number(self):
        self.assertEqual(masked_phone_from_text('号码136****8927兑换'), '136****8927')

    def test_masked_phone_from_text_returns_empty_for_multiple_numbers(self):
        self.assertEqual(masked_phone_from_text('号码136****8927 和 139****0002'), '')
        self.assertEqual(masked_phone_from_text('号码136****8927 或 138****8927'), '')

    def test_masked_phone_from_text_ignores_plain_eleven_digit_numbers(self):
        self.assertEqual(masked_phone_from_text('号码13600008927兑换'), '')

    def test_masked_phone_from_text_requires_exactly_four_stars(self):
        self.assertEqual(masked_phone_from_text('136**8927'), '')
        self.assertEqual(masked_phone_from_text('136*****8927'), '')

    def test_requires_a_requested_sms_and_rejects_duplicate_codes_in_text(self):
        operation = live_operation(sms_sent=False)
        self.manager.operations[operation.id] = operation
        with self.assertRaises(CouponUseError) as error:
            self.manager.receive_sms('验证码 123456')
        self.assertEqual(error.exception.code, 'SMS_OPERATION_MISSING')
        operation.sms_sent = True
        with self.assertRaises(CouponUseError) as code_error:
            self.manager.receive_sms('验证码 123456，参考码 654321')
        self.assertEqual(code_error.exception.code, 'SMS_CODE_MISSING')


class CouponSmsWebhookRouteTests(unittest.TestCase):
    def setUp(self):
        from app import create_app
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = create_app(database_path=Path(self.temp.name) / 'accounts.sqlite3')
        self.addCleanup(self.app.extensions['platform_manager'].shutdown)
        self.client = self.app.test_client()
        self.hook = self.app.extensions['coupon_sms_webhook']

    def test_public_hook_requires_bearer_token_and_accepts_text_payload(self):
        denied = self.client.post('/api/coupons/sms-hook', json={'text': '验证码 123456'})
        self.assertEqual(denied.status_code, 401)
        invalid = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '验证码 123456'},
            headers={'Authorization': 'Bearer 中文'},
        )
        self.assertEqual(invalid.status_code, 401)
        missing = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '验证码 123456'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(missing.status_code, 404)

        operation = live_operation()
        self.app.extensions['coupon_uses'].operations[operation.id] = operation
        accepted = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '【中国移动】验证码 123456', 'sender': '10086'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.get_json()['accepted'])
        self.assertEqual(operation.sms_code, '123456')


    def test_remark_or_phone_in_title_matches_the_coupon_account(self):
        record = self.app.extensions['unified_logins'].remember(
            '13800000099', 'JSESSIONID=fixture', {}, '', name='工作台备注',
        )
        operation = live_operation(phone='13800000099')
        operation.login_id = record.id
        self.app.extensions['coupon_uses'].operations[operation.id] = operation
        accepted = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '验证码 123456', 'title': '工作台备注'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(operation.sms_code, '123456')

        second = live_operation('op-2', '13900000099')
        self.app.extensions['coupon_uses'].operations[second.id] = second
        accepted = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '验证码 654321', 'title': '13900000099'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(second.sms_code, '654321')

    def test_masked_phone_in_body_matches_waiting_operation_when_title_is_wrong(self):
        record = self.app.extensions['unified_logins'].remember(
            '13600008927', 'JSESSIONID=fixture', {}, '', name='工作台备注',
        )
        operation = live_operation('op-1', '13600008927')
        operation.login_id = record.id
        self.app.extensions['coupon_uses'].operations[operation.id] = operation
        accepted = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '号码136****8927兑换，验证码 123456', 'title': '13700000000'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertTrue(accepted.get_json()['accepted'])
        self.assertEqual(operation.sms_code, '123456')

    def test_masked_phone_in_body_disambiguates_two_waiting_operations(self):
        first = live_operation('op-1', '13600008927')
        second = live_operation('op-2', '13900000002')
        self.app.extensions['coupon_uses'].operations[first.id] = first
        self.app.extensions['coupon_uses'].operations[second.id] = second
        accepted = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '号码136****8927兑换，验证码 123456'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(first.sms_code, '123456')
        self.assertEqual(second.sms_code, '')

    def test_masked_phone_retry_keeps_original_error_when_retry_fails(self):
        first = live_operation('op-1', '13600008927')
        second = live_operation('op-2', '13600008927')
        self.app.extensions['coupon_uses'].operations[first.id] = first
        self.app.extensions['coupon_uses'].operations[second.id] = second
        denied = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '号码136****8927兑换，验证码 123456', 'title': '13700000000'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(denied.status_code, 404)
        self.assertEqual(denied.get_json()['code'], 'SMS_OPERATION_MISSING')
        denied = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '号码136****8927兑换，验证码 123456'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(denied.status_code, 409)
        self.assertEqual(denied.get_json()['code'], 'SMS_OPERATION_AMBIGUOUS')

    def test_masked_phone_in_body_does_not_retry_other_errors(self):
        first = live_operation('op-1', '13600008927')
        second = live_operation('op-2', '13900000002')
        self.app.extensions['coupon_uses'].operations[first.id] = first
        self.app.extensions['coupon_uses'].operations[second.id] = second
        invalid = self.client.post(
            '/api/coupons/sms-hook',
            json={'text': '号码136****8927兑换'},
            headers={'Authorization': 'Bearer ' + self.hook.token},
        )
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(invalid.get_json()['code'], 'SMS_CODE_MISSING')


if __name__ == '__main__':
    unittest.main()
