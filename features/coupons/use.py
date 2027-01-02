"""User-confirmed coupon redemption and unpaid recharge orders.

The activity session, redeemable coupon code and SMS exchange stay in memory.
Submission results and the account reference needed to resume payment are encrypted at rest.
"""
import base64
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import hmac
import json
import logging
import re
import socket
from pathlib import Path
from threading import RLock
import time
from types import SimpleNamespace

from cryptography.exceptions import InvalidTag
from workspace.http_transport import requests, CurlHttpVersion

from features.coupons.client import (
    COUPON_PROTOCOLS,
    CouponClient,
    ENTRY,
    ORIGIN,
    _cbc_encrypt,
    _item,
    _payload,
    _unpack,
)
from features.coupons.alipay import CouponAlipay
from features.coupons.cashier_h5 import CouponCashierH5
from features.coupons.device import APP_ID, DOMAIN
from workspace.accounts.login import AppLoginSession
from workspace.accounts.storage import LoginStorageError

logger = logging.getLogger(__name__)
from features.coupons.reminders import CouponReminders
from features.coupons.sms_webhook import extract_verification_code
from features.coupons.recharge_device import RechargeDevices
from ._common import (
    MAX_PREVIOUS_ATTEMPTS,
    PAYMENT_WINDOW_SECONDS,
    RECORD_RETENTION_SECONDS,
    USE_RELOGIN_ERRORS,
    WALLET_LOGIN_ERRORS,
    CouponError,
    CouponUseError,
    _UnknownSubmission,
    _choices,
    _is_expired_terminal,
    _json,
)
from ._orders import CouponOrdersMixin
from ._redemption import CouponRedemptionMixin

DEVICE_SCOPE = 'coupon-wallet-device'

__all__ = (
    'CouponAlipay',
    'CouponCashierH5',
    'CouponClient',
    'CouponError',
    'CouponUseError',
    'CouponUseManager',
    'PAYMENT_WINDOW_SECONDS',
    '_choices',
    'socket',
)


class CouponUseManager(CouponOrdersMixin, CouponRedemptionMixin):
    def __init__(self, credentials_provider_by_id, storage=None, *, payment_credentials_provider_by_id=None,
                 wallet_entry=ENTRY, credential_cache=None, app_session_recover=None, recharge_devices=None,recharge_captcha=None):
        self.credentials = credentials_provider_by_id
        self.payment_credentials = payment_credentials_provider_by_id or credentials_provider_by_id
        self.storage = storage
        self.wallet_entry = wallet_entry
        self.credential_cache = credential_cache
        self.app_session_recover = app_session_recover
        self.lock, self.operations = RLock(), {}
        self.payment_challenges = {}
        self.payment_locks = {}
        self.payment_running = set()
        self.locked_orders = {}
        self.load_error = ''
        saved = None
        if storage is not None:
            try:
                loaded = storage.load_coupon_use_data()
                if loaded is not None and not isinstance(loaded, dict):
                    raise ValueError('卡券使用记录格式无效，已保留原数据库。')
                saved = loaded
            except (LoginStorageError, ValueError) as error:
                self.load_error = str(error)
        self.data = saved or {}
        self.device_states, self.device_load_error = {}, ''
        if storage is not None and callable(getattr(storage, 'load_activity_data', None)):
            try:
                loaded = storage.load_activity_data(DEVICE_SCOPE)
                if loaded is not None:
                    if not isinstance(loaded, dict) or any(
                            not isinstance(key, str) or not isinstance(value, dict)
                            for key, value in loaded.items()):
                        raise ValueError('设备凭据记录格式无效，已保留原数据库。')
                    self.device_states = deepcopy(loaded)
            except Exception as error:
                self.device_states = {}
                self.device_load_error = str(error) or '设备凭据读取失败'
        self.reminders = CouponReminders(storage)
        self.recharge_devices = recharge_devices if recharge_devices is not None else RechargeDevices(storage)
        self.recharge_captcha=recharge_captcha
        if not self.load_error:
            if any(isinstance(record, dict) and record.get('state') == 'submitted' for record in self.data.values()):
                recovered = deepcopy(self.data)
                for record in recovered.values():
                    if isinstance(record, dict) and record.get('state') == 'submitted':
                        record.update(state='unknown', result={'state': 'unknown',
                            'message': '上次提交中断，结果待核实；请在 APP 查询，本程序不会重复提交。'})
                try:
                    self._save(recovered)
                except LoginStorageError as error:
                    self.load_error = str(error)
            if not self.load_error:
                try:
                    self._expire_pending()
                except LoginStorageError as error:
                    self.load_error = str(error)

    @staticmethod
    def _prune_records(data, now=None):
        cutoff = (time.time() if now is None else now) - RECORD_RETENTION_SECONDS
        cleaned = {}
        for key, record in data.items():
            if _is_expired_terminal(record, cutoff):
                continue
            if (isinstance(record, dict) and isinstance(record.get('previous_attempts'), list)
                    and len(record['previous_attempts']) > MAX_PREVIOUS_ATTEMPTS):
                record = {**record, 'previous_attempts': record['previous_attempts'][-MAX_PREVIOUS_ATTEMPTS:]}
            cleaned[key] = record
        return cleaned

    def _save(self, data):
        if self.load_error:
            raise LoginStorageError(self.load_error)
        pruned = self._prune_records(data)
        if self.storage is not None:
            self.storage.save_coupon_use_data(pruned)
        self.data = pruned

    def _device_state(self, login_id):
        with self.lock:
            return deepcopy(self.device_states.get(login_id))

    def _device_fingerprint(self, login_id):
        storage_path = getattr(self.storage, 'path', None)
        if storage_path is None:
            return None, None
        path = Path(storage_path).parent / 'coupon-device-fingerprint.json'
        try:
            data = json.loads(path.read_text('utf-8'))
        except (OSError, ValueError):
            return None, None
        if not isinstance(data, dict) or data.get('login_id') != login_id:
            return None, None
        fields, lid = data.get('fields'), data.get('lid')
        lid_type = data.get('lid_type', 1)
        forbidden = {'lid', 'lidType', 'cache', 'appKey', 'appId'}
        if (not isinstance(fields, dict) or not fields
                or any(key in fields for key in forbidden)
                or not isinstance(lid, str) or not lid
                or type(lid_type) not in (int, str)):
            return None, None
        state = {'account_key': login_id, 'domain': DOMAIN, 'app_id': APP_ID,
                 'lid': lid, 'lid_type': lid_type, 'token': ''}

        def provider():
            return dict(fields)

        return state, provider

    def _write_device_states(self, updated):
        if self.device_load_error:
            return False
        if self.storage is not None and callable(getattr(self.storage, 'save_activity_data', None)):
            try:
                self.storage.save_activity_data(DEVICE_SCOPE, deepcopy(updated))
            except Exception as error:
                logger.warning('coupon_device_state_save_failed %s', type(error).__name__)
                return False
        return True

    def _save_device_state(self, login_id, device):
        if self.device_load_error:
            return False
        state = deepcopy(device.export_state())
        with self.lock:
            updated = deepcopy(self.device_states)
            updated[login_id] = state
            saved = self._write_device_states(updated)
            self.device_states = updated
            return saved

    def _forget_device_state(self, login_id):
        with self.lock:
            if self.device_load_error:
                self.device_states.pop(login_id, None)
                return False
            if login_id not in self.device_states:
                return True
            updated = deepcopy(self.device_states)
            updated.pop(login_id, None)
            saved = self._write_device_states(updated)
            self.device_states = updated
            return saved

    def sms_target(self, operation_id):
        """这个用券操作对应的手机号，给猫池自动接码用。

        只做只读查询，不触碰操作锁和过期逻辑：取不到号就返回空串，
        前端会退化成手动输入验证码。
        """
        if not isinstance(operation_id, str):
            return ''
        with self.lock:
            operation = self.operations.get(operation_id)
        user = getattr(operation, 'user', None) if operation is not None else None
        if not isinstance(user, dict):
            return ''
        return str(user.get('number') or '')

    def _expire_pending(self):
        now = time.time()
        cutoff = now - RECORD_RETENTION_SECONDS
        with self.lock:
            updated = None
            stale_keys = []
            for key, record in self.data.items():
                if not isinstance(record, dict):
                    continue
                if _is_expired_terminal(record, cutoff):
                    stale_keys.append(key)
                    continue
                if (isinstance(record.get('previous_attempts'), list)
                        and len(record['previous_attempts']) > MAX_PREVIOUS_ATTEMPTS):
                    if updated is None:
                        updated = deepcopy(self.data)
                    updated[key]['previous_attempts'] = updated[key]['previous_attempts'][-MAX_PREVIOUS_ATTEMPTS:]
                if record.get('state') != 'payment_required':
                    continue
                deadline = record.get('payment_expires_at')
                if deadline is None and record.get('created_at') is not None:
                    deadline = record['created_at']+PAYMENT_WINDOW_SECONDS
                # Old records without a creation time need the existing official
                # order check; neither order number nor coupon absence proves age.
                if deadline is None:
                    continue
                expired = deadline <= now
                if expired or record.get('payment_expires_at') != deadline:
                    if updated is None:
                        updated = deepcopy(self.data)
                    row = updated[key]
                    row['payment_expires_at'] = deadline
                    if expired:
                        row.update(state='closed',closed_at=now,closed_reason='payment_window_ended',
                            result={'state':'closed','message':'此订单的 30 分钟付款窗口已结束，已移出待支付列表；未付款且未取消的订单可能占用原券最长 48 小时，支付和到账结果以官方订单记录为准。'})
                        row.pop('payment',None)
                        self.payment_challenges.pop((row.get('login_id'),row.get('order_id')),None)
            if stale_keys and updated is None:
                updated = deepcopy(self.data)
            if updated is not None:
                for key in stale_keys:
                    updated.pop(key, None)
                self._save(updated)

    @staticmethod
    def _phone_matches(number, value):
        raw = str(value or '').strip()
        digits = re.sub(r'\D', '', raw)
        if not digits:
            return True
        if len(digits) >= 11:
            return digits == number
        if len(digits) == 7 and '****' in raw:
            return digits[:3] == number[:3] and digits[-4:] == number[-4:]
        return number.endswith(digits[-4:]) if len(digits) >= 4 else False

    def receive_sms(self, content, *, sender='', operation_id=None, phone=None, login_id=None):
        """Match one forwarded SMS to one live coupon operation, never persisting the code."""
        code = extract_verification_code(content)
        if not code:
            raise CouponUseError('未从短信内容中识别到唯一的 6 位验证码。', 'SMS_CODE_MISSING', 400)
        if operation_id is not None and not isinstance(operation_id, str):
            raise CouponUseError('操作 ID 格式不正确。', 'INVALID_OPERATION', 400)
        if phone is not None and not isinstance(phone, str):
            raise CouponUseError('手机号格式不正确。', 'INVALID_OPERATION', 400)
        self._prune()
        now = time.monotonic()
        with self.lock:
            candidates = [
                operation for operation in self.operations.values()
                if operation.context is not None and operation.result is None
                and now < operation.expires and getattr(operation, 'requires_sms', False)
                and (operation.sms_sent or operation.serial)
                and (operation_id is None or operation.id == operation_id)
                and (login_id is None or operation.login_id == login_id)
                and self._phone_matches(operation.user['number'], phone)
            ]
        if not candidates:
            states = []
            for operation in self.operations.values():
                try:
                    states.append((operation.context is not None, operation.result is None,
                                   now < operation.expires, bool(getattr(operation, 'requires_sms', False)),
                                   bool(getattr(operation, 'sms_sent', False) or getattr(operation, 'serial', '')),
                                   self._phone_matches((operation.user or {}).get('number', ''), phone)))
                except Exception:
                    states.append((False, False, False, False, False, False))
            logger.warning(
                'coupon sms unmatched: operations=%d context=%d result=%d live=%d requires_sms=%d sent=%d phone=%d',
                len(states), sum(state[0] for state in states), sum(not state[1] for state in states),
                sum(state[2] for state in states), sum(state[3] for state in states),
                sum(state[4] for state in states), sum(state[5] for state in states),
            )
            raise CouponUseError('没有等待短信验证的卡券操作，验证码未使用。', 'SMS_OPERATION_MISSING', 404)
        if len(candidates) > 1:
            raise CouponUseError('有多个待验证卡券，请让转发程序附带手机号或操作 ID。',
                                 'SMS_OPERATION_AMBIGUOUS', 409)
        operation = candidates[0]
        with operation.lock:
            if (operation.context is None or operation.result is not None
                    or now >= operation.expires or not getattr(operation, 'requires_sms', False)
                    or not (operation.sms_sent or operation.serial)):
                raise CouponUseError('卡券操作已结束，验证码未使用。', 'SMS_OPERATION_MISSING', 409)
            operation.sms_code = code
            operation.sms_received_at = time.time()
            operation.sms_sender = re.sub(r'[^0-9A-Za-z+*_-]', '', str(sender or ''))[:32]
            operation.expires = max(operation.expires, time.monotonic() + 600)
        return {'accepted': True, 'message': 'Code received.'}

    def sms_status(self, operation_id):
        with self._operation(operation_id) as operation:
            code = getattr(operation, 'sms_code', '')
            return {
                'received': bool(code),
                'sms_code': code or '',
                'received_at': getattr(operation, 'sms_received_at', 0.0),
                'sender': getattr(operation, 'sms_sender', ''),
            }

    def _close(self, operation, *, error=None):
        if (error is not None and error.code in WALLET_LOGIN_ERRORS and self.credential_cache is not None
                and hasattr(operation.client, '_credential_binding')):
            self.credential_cache.invalidate(operation.client)
        if operation.context is not None:
            operation.context.__exit__(None, None, None)
            operation.context = None
        operation.verified_sms = None
        operation.risk_token = ''

    def _prune(self):
        with self.lock:
            for key, operation in list(self.operations.items()):
                if time.monotonic() >= operation.expires and operation.lock.acquire(blocking=False):
                    try:
                        self._close(operation)
                        self.operations.pop(key)
                    finally:
                        operation.lock.release()

    def abandon(self, operation_id):
        """Close one live operation without submitting it."""
        if not isinstance(operation_id, str) or not operation_id:
            return False
        with self.lock:
            operation = self.operations.pop(operation_id, None)
        if operation is None:
            return False
        with operation.lock:
            self._close(operation)
            operation.expires = 0
        return True

    def busy_login(self, login_id, *, discard_previews=False):
        """Keep live verification stable. A manual relogin may discard idle previews."""
        with self.lock:
            now = time.monotonic()
            if any(key[0] == login_id for key in self.payment_running):
                return True
            for key, challenge in list(self.payment_challenges.items()):
                if now >= challenge['expires']:
                    self.payment_challenges.pop(key, None)
                elif key[0] == login_id:
                    return True
            for operation in self.operations.values():
                if (operation.login_id != login_id or operation.context is None
                        or operation.result is not None or now >= operation.expires):
                    continue
                if not discard_previews or not operation.lock.acquire(blocking=False):
                    return True
                try:
                    if operation.context is None or operation.result is not None:
                        continue
                    if operation.serial or operation.sms_sent or operation.captcha_required or operation.sdk_bound:
                        return True
                    self._close(operation)
                    operation.expires = 0
                finally:
                    operation.lock.release()
            return False

    def forget(self, login_id):
        with self.lock:
            for key, operation in list(self.operations.items()):
                if operation.login_id == login_id:
                    if operation.lock.acquire(blocking=False):
                        try:
                            self._close(operation)
                            operation.expires = 0
                        finally:
                            operation.lock.release()
                    self.operations.pop(key, None)
            for key in [k for k in self.payment_challenges if k[0] == login_id]:
                self.payment_challenges.pop(key, None)
            for key in [k for k in self.locked_orders if k[0] == login_id]:
                self.locked_orders.pop(key, None)
            for key in [k for k in self.payment_locks if k[0] == login_id and k not in self.payment_running]:
                self.payment_locks.pop(key, None)
            if self.load_error:
                raise LoginStorageError(self.load_error)
            filtered = {
                key: record for key, record in self.data.items()
                if not (isinstance(record, dict) and record.get('login_id') == login_id)
            }
            if len(filtered) != len(self.data):
                self._save(filtered)
            self._forget_device_state(login_id)
        self.reminders.forget(login_id)
        self.recharge_devices.forget(login_id)

    def masked_phone(self, login_id):
        """Return only the display-safe account number for notifications."""
        try:
            snapshot = self.credentials(login_id) or {}
        except Exception:
            return ''
        phone = snapshot.get('phone') if isinstance(snapshot, dict) else ''
        if not isinstance(phone, str) or not re.fullmatch(r'1[3-9][0-9]{9}', phone):
            return ''
        return phone[:3] + '****' + phone[-4:]

    @contextmanager
    def _release_on_relogin(self, operation):
        try:
            yield
        except CouponError as error:
            if error.code in USE_RELOGIN_ERRORS:
                self._close(operation, error=error)
                operation.expires = 0
            raise

    def query(self, login_id, *, state='available', page=1, sort='default'):
        """Do not reauthenticate a wallet while its coupon/SMS flow is live."""
        self._prune()
        client = CouponClient(lambda: self.credentials(login_id),credential_cache=self.credential_cache,
            app_session_recover=(lambda snapshot:self.app_session_recover(login_id,snapshot)) if self.app_session_recover else None)
        def observe(items, rows, http, user, current):
            amount_rule = None
            operation = SimpleNamespace(client=http, user=user, current=current, kind='recharge')
            def quote(row):
                nonlocal amount_rule
                rule = self._post(operation, '/i/v1/pay/ruleinfo/'+user['number'],
                    {'payPhoneNo': user['number'], 'pCardNo': row['pCardNo'], 'homeProv': user['province'], 'channel': '0003'})
                if amount_rule is None:
                    phone = base64.b64encode(_cbc_encrypt(user['number']).encode()).decode()
                    rules = self._post(operation, '/i/v1/pay/payrule/'+phone,
                        {'amountFlag': 1, 'saleFlag': 1, 'enableFlag': 1, 'couponFlag': 1, 'saleQueryType': 2,
                         'cellNum': user['number'], 'phoneNo': base64.b64encode(user['number'].encode()).decode(),
                         'enableType': 0, 'provCode': user['province'], 'channel': '11', 'additionFlag': 1})
                    amount_rule = rules.get('amountRule') or {}
                return _choices(rule, amount_rule)[0]
            self.reminders.observe(login_id, items, rows, state=state, quote=quote, sort=sort)
        with self.lock:
            operation = next((item for item in reversed(self.operations.values())
                if item.login_id == login_id and item.context is not None and item.result is None), None)
        result = None
        recovered = False
        if operation is not None:
            with operation.lock:
                if operation.context is not None and operation.result is None and time.monotonic() < operation.expires:
                    try:
                        result = client.query(state=state, page=page, sort=sort,
                            wallet_session=(operation.client, operation.user, operation.current), observe=observe)
                    except CouponError as error:
                        if error.code not in USE_RELOGIN_ERRORS:raise
                        # An official auth rejection means this OTP session is
                        # already invalid. Close it before the one read recovery.
                        self._close(operation, error=error)
                        operation.expires = 0
                        recovered = True
        if result is None:
            result = client.query(state=state, page=page, sort=sort,recover_login=not recovered, observe=observe)
        with self.lock:
            updated = None
            confirmed = {}
            for item in result['items']:
                if item['status'] != 'used':
                    continue
                key = hashlib.sha256(_json([login_id, item['id']]).encode()).hexdigest()
                record = (updated if updated is not None else self.data).get(key)
                if record and record['state'] == 'unknown':
                    if updated is None:
                        updated = deepcopy(self.data)
                        record = updated[key]
                    accepted = {'state': 'accepted', 'message': ('流量券已兑换，官方卡券记录已确认使用。'
                        if item['category'] == 'flow' else '卡券已使用，官方历史记录已确认。')}
                    record.update(state='accepted', result=accepted, login_id=login_id,
                                  coupon_id=item['id'], coupon_name=item['name'], verified_at=time.time())
                    confirmed[key] = accepted
            if updated is not None:
                self._save(updated)
                for item in self.operations.values():
                    if item.key in confirmed and item.result is not None and item.result['state'] == 'unknown':
                        item.result = confirmed[item.key]
        return result

    def _check_submission(self, key, retry_of=None):
        record = self.data.get(key)
        if retry_of and record and record['state'] == 'unknown' and record.get('operation_id') == retry_of:
            return
        if record and record['state'] in ('submitted', 'unknown', 'accepted', 'payment_required'):
            raise CouponUseError('此卡券已提交，请到 APP 查看兑换或待支付订单；本程序不会重复提交。',
                                 'ALREADY_SUBMITTED', 409)

    def reconcile_unknown(self, login_id, coupon_id):
        if (not isinstance(login_id, str) or not login_id
                or not isinstance(coupon_id, str) or not re.fullmatch(r'[0-9a-f]{24}', coupon_id)):
            raise CouponUseError('请选择账号及卡券。', 'INVALID_SELECTION', 400)
        key = hashlib.sha256(_json([login_id, coupon_id]).encode()).hexdigest()
        with self.lock:
            record = deepcopy(self.data.get(key))
            if record is None:
                record = {'state': 'unknown', 'operation_id': '', 'result': None}
        return self._recheck_submission(login_id, coupon_id, key, record)

    def _recheck_submission(self, login_id, coupon_id, key, record):
        """Reconcile any coupon type through official records, without using it."""
        if record['state'] == 'submitted':
            return {'state':'unconfirmed', 'can_retry':False, 'message':'本次兑换仍在提交，请等待结果后再核实。'}
        client = CouponClient(lambda:self.credentials(login_id), entry=self.wallet_entry, credential_cache=self.credential_cache,
            app_session_recover=(lambda snapshot:self.app_session_recover(login_id,snapshot)) if self.app_session_recover else None)
        found = None
        with client._session() as wallet:
            result = client.query(state='available', wallet_session=wallet)
            found = next((item for item in result['items'] if item['id'] == coupon_id), None)
            page = 1
            while found is None and page <= 20:
                result = client.query(state='history', page=page, wallet_session=wallet)
                found = next((item for item in result['items'] if item['id'] == coupon_id), None)
                if found is not None or not result.get('has_more'):
                    break
                page += 1
        if found is not None and found['status'] == 'used':
            accepted = {'state':'accepted', 'message':'卡券已使用，已核实官方历史记录；不会重复兑换。',
                        'coupon': found}
            with self.lock:
                latest = self.data.get(key)
                if latest and latest.get('operation_id') == record.get('operation_id'):
                    updated = deepcopy(self.data)
                    updated[key].update(state='accepted', result=accepted, login_id=login_id,
                                        coupon_id=coupon_id, coupon_name=found['name'], verified_at=time.time())
                    self._save(updated)
            return accepted
        retryable = bool(found and found['status'] == 'available' and record['state'] == 'unknown'
                         and found['use_kind'] in ('exchange', 'rights', 'flow'))
        message = ('官方当前仍显示此券可用。上次结果未确认；如已核实未兑换，可重新准备，再手动确认提交。'
                   if retryable else '上次兑换结果仍待核实。不会自动重复提交，可再次核实官方记录。')
        return {'state':'unconfirmed', 'can_retry':retryable, 'message':message, 'coupon':found}

    def bind_pending(self, login_id, items):
        """Attach legacy orders only when their original account/coupon digest matches."""
        self._expire_pending()
        with self.lock:
            updated = None
            for item in items:
                key = hashlib.sha256(_json([login_id, item['id']]).encode()).hexdigest()
                record = (updated if updated is not None else self.data).get(key)
                if record and record['state'] == 'payment_required' and not record.get('login_id'):
                    if updated is None:
                        updated = deepcopy(self.data)
                        record = updated[key]
                    record.update(login_id=login_id, coupon_id=item['id'], coupon_name=item['name'])
            if updated is not None:
                self._save(updated)

    def pending(self, login_id):
        self._expire_pending()
        with self.lock:
            return [dict(order_id=record['order_id'], coupon_name=record.get('coupon_name', ''),
                         coupon_id=record.get('coupon_id', ''), amount=record.get('charge_amount'),
                         status_message=(record.get('payment_status') or {}).get('message'),
                         created_at=record.get('created_at'),expires_at=record.get('payment_expires_at'),
                         expires_in=max(0,record['payment_expires_at']-time.time()) if record.get('payment_expires_at') is not None else None)
                    for record in self.data.values()
                    if record.get('login_id') == login_id and record['state'] == 'payment_required']

    @contextmanager
    def _operation(self, operation_id):
        if not isinstance(operation_id, str):
            raise CouponUseError('操作不存在，请重新选择卡券。', 'OPERATION_MISSING', 404)
        with self.lock:
            operation = self.operations.get(operation_id)
        if operation is None:
            raise CouponUseError('操作不存在，请重新选择卡券。', 'OPERATION_MISSING', 404)
        with operation.lock:
            if time.monotonic() >= operation.expires:
                self._close(operation)
                raise CouponUseError('操作已超过十分钟，请重新选择卡券。', 'OPERATION_EXPIRED', 409)
            with self._release_on_relogin(operation):
                yield operation

    @staticmethod
    def _post(operation, path, body, *, plain=False, gcm=False, submitting=False):
        operation.current()
        client, user = operation.client, operation.user
        client.headers.update({'payPhoneNo': base64.b64encode(_cbc_encrypt(user['number']).encode()).decode()+user['number'][5:7],
                               'provcode': user['province'], 'Content-Type': 'application/json; charset=utf-8',
                               'Accept': 'application/json, text/javascript, */*; q=0.01',
                               'X-Requested-With': 'XMLHttpRequest'})
        encoded = (body if plain else _payload(body, user['msg_id']) if gcm else
                   _payload(body, user['msg_id'] if operation.kind != 'recharge' else '', gcm=False))
        if path.startswith(('/i/v1/pay/pcardsms/', '/i/v1/pay/pcardvalid/', '/i/v1/pay/saveorder/',
                            '/i/v1/pay/ruleinfo/', '/i/v1/cust/pcardAndGiftQry/',
                            '/i/v1/cust/pcardInfoQry/', '/i/v1/cust/commonSms/', '/i/v1/cust/rightsCouponsUse/',
                            '/i/v1/cust/flow/coupongive/')):
            # The official F() URL transform is separate from body encryption;
            # its Base64 text is inserted verbatim and keeps the query string.
            phone_path = base64.b64encode(_cbc_encrypt(user['number']).encode()).decode()
            path = path.replace('/'+user['number'], '/'+phone_path, 1)
        try:
            # The recharge gateway rejects otherwise valid HTTP/2 order
            # requests for some accounts. Keep the same cookies and proof,
            # and use its working HTTP/1.1 submission protocol.
            transport={'http_version':CurlHttpVersion.V1_1}if path.startswith('/i/v1/pay/saveorderh5/')else{}
            response = client.post(ORIGIN+path, json=encoded, timeout=(10, 25), allow_redirects=False,**transport)
        except requests.RequestsError as error:
            if submitting:
                raise _UnknownSubmission('提交连接中断，结果待核实；请在 APP 查询，不会自动重发。', 'RESULT_UNKNOWN') from error
            raise CouponUseError('连接卡券服务失败，请稍后重试。', 'UPSTREAM_NETWORK') from error
        error_class = _UnknownSubmission if submitting else CouponUseError
        if response.status_code != 200:
            raise error_class('官方服务暂未返回有效结果，请稍后到 APP 核实。', 'UPSTREAM_HTTP')
        try:
            value = response.json()
            if not isinstance(value, dict):
                raise ValueError('invalid response')
            if value.get('retCode') is None:
                raise ValueError('missing result code')
            code = str(value['retCode'])
            if code not in ('000000', '0'):
                if code == '500002' and path.startswith('/i/v1/pay/saveorder/'):
                    cookies = {cookie.name: len(cookie.value) for cookie in client.cookies.jar}
                    facts = {
                        'account_tail': user['number'][-4:], 'stage': 'saveorder',
                        'fields': {key: {'type': type(item).__name__,
                                        'length': len(item) if isinstance(item, str) else None}
                                   for key, item in body.items()},
                        'controls': {key: body.get(key) for key in ('channel', 'amount', 'numFlag', 'smsCheck')},
                        'msg_id_length': len(encoded.get('msgId', '')),
                        'risk_cookie_lengths': {key: cookies.get(key, 0) for key in ('stc-rrt-token', '_zw_kvani5r')},
                        'risk_callback_matches_c1': operation.risk_callback_matches_c1,
                        'cookie_names': sorted(cookies),
                        'sms_verified': operation.verified_sms == (operation.serial, body.get('smsCode')),
                        'app_user_agent': 'leadeon' in client.headers.get('User-Agent', '').lower(),
                        'app_session_uuid_format': bool(re.fullmatch(
                            r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', body.get('wtAcId', ''))),
                    }
                    logging.getLogger(__name__).warning('coupon_exchange_500002 %s', _json(facts))
                if (operation.kind in COUPON_PROTOCOLS and code in COUPON_PROTOCOLS[operation.kind]['pending_codes']) or (
                        submitting and code in ('571001','571101','550023')):
                    raise _UnknownSubmission('官方正在处理此卡券，请在 APP 核实结果，本程序不会重复提交。', 'RESULT_PENDING')
                messages = {'541008': '卡券状态已变化，请刷新后查看。', '543006': '活动周期内用券次数已达上限。',
                            '543007': '本月用券次数已达上限。', '500003': '卡券会话已失效，请重新校验共享账号。',
                            '510002': '短信验证码已失效，请重新获取。', '510003': '短信验证码错误，请重新输入。',
                            '510004': '验证码错误次数过多，请稍后重新获取。', '510006': '官方已限制短信验证，请在 APP 处理。',
                            '510005': '短信验证码重发次数过多，请稍后再试。', '510007': '操作过于频繁，请稍后再试。',
                            '531015': '下单操作频繁，请稍后再试（531015）。',
                            '531022': '官方检测到充值环境异常（531022），本次未生成支付订单。请在账号管理重新登录，再核对用券方案。'}
                message = messages.get(code, '官方拒绝此操作（'+code[:30]+'），本次未完成。')
                if code in ('400010', '500002', '500004','500021','531022','537023') and isinstance(value.get('retMsg'), str):
                    detail = value['retMsg']
                    for secret in (user['number'], operation.serial, *[body.get(key) for key in
                            ('pCardNo', 'pcardNo', 'pcardPassword', 'smsCode', 'sms_code', 'serialNo', 'serial_no', 'md5', 'wtAcId')]):
                        if isinstance(secret, str) and len(secret) >= 4:
                            detail = detail.replace(secret, '***')
                    if path.startswith('/i/v1/pay/saveorderh5/'):
                        business=json.loads(base64.b64decode(body['param']))
                        for key in ('fkToken','pCardNo','appUid','uid','appImei'):
                            secret=business.get(key)
                            if isinstance(secret,str)and len(secret)>=4:
                                detail=detail.replace(secret,'***')
                                if key=='fkToken':
                                    for part in secret.split(':'):
                                        if len(part)>=4:detail=detail.replace(part,'***')
                    detail = re.sub(r'1[3-9]\d{9}', lambda match: match[0][:3]+'****'+match[0][-4:], detail).strip()[:240]
                    if detail:
                        message += '\n官方说明：'+detail
                raise CouponUseError(message,
                                     code, 401 if code == '500003' else 409)
            if value.get('data') is None:
                return {}
            try:
                # Command callbacks acknowledge by retCode; list/rule/order
                # queries still require their structured data and order number.
                acknowledged = path.startswith(tuple(protocol['submit_path'] for name, protocol in COUPON_PROTOCOLS.items()
                    if name != 'recharge')+('/i/v1/pay/pcardvalid/',))
                return _unpack(value, gcm=gcm, allow_non_object=acknowledged)
            except CouponError as error:
                raise error_class('官方响应无法解析，请到 APP 核实结果。', 'UPSTREAM_FORMAT') from error
        except (ValueError, TypeError, KeyError, InvalidTag) as error:
            raise error_class('官方响应无法解析，请到 APP 核实结果。', 'UPSTREAM_FORMAT') from error

    def _row(self, operation):
        user = operation.user
        data = self._post(operation, '/i/v1/cust/pcardAndGiftQry/'+user['number'],
            {'loginNo': user['number'], 'loginType': user['login_type'], 'channelId': '11',
             'provCode': user['province'], 'busiType': '', 'pcardPasswd': '',
             'status': '1,8,9,21', 'sortType': '2'}, gcm=True)
        groups = data.get('busiData')
        if not isinstance(groups, list):
            raise CouponUseError('官方未返回卡券列表，请重新查询。', 'LIST_MISSING')
        row = next((row for group in groups for row in group.get('batchInfo', [])
                    if _item(row)['id'] == operation.coupon_id), None)
        if row is None or _item(row)['status'] != 'available':
            raise CouponUseError('此卡券尚未生效、已使用或已失效，请刷新卡券列表。', 'COUPON_NOT_AVAILABLE', 409)
        return row

    def _rule(self, operation, row):
        user = operation.user
        if operation.kind == 'recharge':
            self._post(operation, '/i/v1/cust/pcardCheck/'+user['number'],
                       {'phoneNo': user['number'], 'busiType': 'hf01', 'pcardNo': row['pCardNo'], 'channel': '11'})
            phone = base64.b64encode(_cbc_encrypt(user['number']).encode()).decode()
            rules = self._post(operation, '/i/v1/pay/payrule/'+phone,
                {'amountFlag': 1, 'saleFlag': 1, 'enableFlag': 1, 'couponFlag': 1, 'saleQueryType': 2,
                 'cellNum': user['number'], 'phoneNo': base64.b64encode(user['number'].encode()).decode(),
                 'enableType': 0, 'provCode': user['province'], 'channel': '11', 'additionFlag': 1})
            coupons = rules.get('couponRules')
            if not isinstance(coupons, list):
                raise CouponUseError('官方未返回当前充值券规则，本次没有提交。', 'RULE_MISSING', 409)
            rule = next((item for item in coupons if (item.get('pcardNo') or item.get('pCardNo')) == row['pCardNo']), {})
            operation.amount_rule = rules.get('amountRule') or {}
        else:
            rule = self._post(operation, '/i/v1/pay/ruleinfo/'+user['number'],
                {'payPhoneNo': user['number'], 'pCardNo': row['pCardNo'], 'homeProv': user['province'], 'channel': '0003'})
        if not rule.get('operateId'):
            raise CouponUseError('官方未返回有效用券规则，本次没有提交。', 'RULE_MISSING', 409)
        return rule

    def _rights_detail(self, operation):
        user, row = operation.user, operation.row
        return self._post(operation, '/i/v1/cust/pcardInfoQry/'+user['number'],
            {'loginNo': user['number'], 'channelId': '11', 'batchId': '', 'loginType': user['login_type'],
             'pcardPasswd': row['pCardNo'], 'pcardType': row['pCardType'], 'provincode': user['province']}, gcm=True)

    def _initialize_app(self, operation):
        """Use the distinct wallet and recharge APP initialization protocols."""
        operation.current()
        snapshot = self.credentials(operation.login_id)
        uid = re.search(r'(?:^|;)\s*UID=(\w+)', snapshot['cookie'])
        if uid is None:
            raise CouponUseError('APP 凭据未包含充值订单身份，请校验并重连账号。', 'UID_MISSING', 409)
        operation.uid = uid[1]
        profile = snapshot.get('profile') or {}
        operation.recharge_profile = profile
        device = {key: profile.get(key) or '' for key in
                  ('sb', 'sn', 'osType', 'packageName', 'imei', 'loginProvince', 'loginCity')}
        if operation.kind == 'recharge' and (snapshot.get('app_context') or {}).get('device_id'):
            # The profile response contains account data, not the client fields
            # already used to establish this APP identity. Reuse that client's
            # envelope only when its device context was actually persisted.
            login_device = AppLoginSession.from_credentials(snapshot).envelope({})
            for key in ('sb', 'sn', 'packageName', 'imei'):
                if not device[key]:
                    device[key] = login_device[key]
            if not device['osType'] and login_device['st'] == '1':
                device['osType'] = 'android'
            device['loginProvince'] = device['loginProvince'] or profile.get('provinceCode') or ''
            device['loginCity'] = device['loginCity'] or profile.get('cityCode') or ''
        if operation.kind != 'recharge':
            login_device = AppLoginSession.from_credentials(snapshot).envelope({})
            device.update({key: login_device[key] for key in ('sb', 'sn', 'packageName', 'imei')})
            device.update(osType='android', loginProvince=profile.get('provinceCode') or '',
                          loginCity=profile.get('cityCode') or '')
            android_id = (snapshot.get('app_context') or {}).get('device_id', '')[:16]
            device['imei'] = profile.get('imei') or ('AndroidId:'+android_id+'0' if android_id else '')
        if operation.kind == 'recharge':
            operation.recharge_profile = {**profile, **device}
        signed = 'B3A128FA'+operation.uid+'B3A128FA'
        assertion = {'UID': operation.uid, 'sign': hmac.new(b'', signed.encode(), hashlib.md5).hexdigest(),
                     'deviceInfo': device}
        if operation.kind != 'recharge':
            data = self._post(operation, '/i/v1/cust/initMessage?'+str(int(time.time()*1000)),
                {'data': _cbc_encrypt(_json(assertion)), 'channel': '12'}, plain=True)
            if not data.get('msgId'):
                raise CouponUseError('官方未返回 APP 用券会话，请重新打开用券窗口。', 'WALLET_INIT_FAILED', 409)
            operation.user['msg_id'] = data['msgId']
            # appsso2 replaces userBaseInfo together with the native msgId;
            # rightsCouponsUse must not retain loginfo's H5 login type.
            carrier = profile.get('carrierOperator')
            operation.user['login_type'] = '3' if carrier and carrier != '002' else '0'
        else:
            number = operation.user['number']
            shortened = number[:2]+number[3:]
            wel = base64.b64encode(_cbc_encrypt(shortened).encode()).decode()
            data = self._post(operation, '/i/v1/cust/initMessage?wel='+wel,
                              {'data': _cbc_encrypt(_json(assertion)), 'channel': '11'})
        if 'update' in data:
            raise CouponUseError('官方充值服务正在维护，请稍后再试。', 'RECHARGE_MAINTENANCE', 409)

