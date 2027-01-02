"""Coupon prepare, SMS, device risk, and confirm redemption mixin."""
import base64
from copy import deepcopy
import hashlib
import hmac
import logging
import re
import secrets
from threading import Lock
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from workspace.http_transport import requests

from features.coupons.client import COUPON_PROTOCOLS, ORIGIN, _cbc_encrypt, _item
from features.coupons.device import CouponDevice, CouponDeviceError
from features.coupons.native_captcha import RechargeCaptchaError
from features.coupons.recharge_device import RechargeDeviceError
from ._common import (
    CAPTCHA_PENDING,
    MAX_PREVIOUS_ATTEMPTS,
    PAYMENT_WINDOW_SECONDS,
    CouponError,
    CouponUseError,
    _UnknownSubmission,
    _choices,
    _decimal_text,
    _json,
    _money,
)


def _u():
    from . import use
    return use


class CouponRedemptionMixin:
    def prepare(self, login_id, coupon_id, *, retry=False):
        if not isinstance(login_id, str) or not login_id or not isinstance(coupon_id, str) or not re.fullmatch(r'[0-9a-f]{24}', coupon_id) or not isinstance(retry, bool):
            raise CouponUseError('请选择账号及卡券。', 'INVALID_SELECTION', 400)
        self._expire_pending()
        self._prune()
        key = hashlib.sha256(_json([login_id, coupon_id]).encode()).hexdigest()
        with self.lock:
            record = deepcopy(self.data.get(key))
            if record and record['state'] == 'payment_required':
                if not record.get('login_id'):
                    updated = deepcopy(self.data)
                    updated[key].update(login_id=login_id, coupon_id=coupon_id)
                    self._save(updated)
                return {'state': 'payment_required', 'order': {'order_id': record['order_id'],
                        'coupon_name': record.get('coupon_name', ''), 'amount': record.get('charge_amount'),
                        'status_message': (record.get('payment_status') or {}).get('message')}}
            if record is None or record['state'] not in ('submitted', 'unknown', 'accepted'):
                self._check_submission(key)
            existing = next((item for item in reversed(self.operations.values())
                if item.login_id == login_id and item.context is not None and item.result is None), None)
        retry_of = None
        if record and record['state'] in ('submitted', 'unknown', 'accepted'):
            checked = self._recheck_submission(login_id, coupon_id, key, record)
            if not (retry and record['state'] == 'unknown' and record.get('operation_id')
                    and checked.get('can_retry')):
                return checked
            retry_of = record['operation_id']
        if existing is not None and existing.key == key:
            with existing.lock, self._release_on_relogin(existing):
                if existing.context is not None and existing.result is None and _u().time.monotonic() < existing.expires:
                    existing.current()
                    preview=deepcopy(existing.preview)
                    if existing.captcha_required:preview.update(CAPTCHA_PENDING)
                    return preview
        client = _u().CouponClient(lambda: self.credentials(login_id), entry=self.wallet_entry,credential_cache=self.credential_cache,
            app_session_recover=(lambda snapshot:self.app_session_recover(login_id,snapshot)) if self.app_session_recover else None)
        context = client._session()
        http, user, current = context.__enter__()
        operation = SimpleNamespace(id=secrets.token_urlsafe(24), login_id=login_id, coupon_id=coupon_id, key=key,
            client=http, user=user, current=current, context=context, expires=_u().time.monotonic()+600,
            lock=Lock(), kind='', row=None, rule=None, choices=[], serial='', md5='', result=None,
            captcha_required=False, verified_sms=None, sdk_bound=False, risk_user_agent='',
            risk_token='', risk_callback_matches_c1=False, sms_sent=False, sms_code='', sms_received_at=0.0,
            sms_sender='', detail={}, retry_of=retry_of,
            recharge_device=None,auto_captcha_attempted=False)
        try:
            app_cookie = self.credentials(login_id)['cookie'].split(';', 1)[0].split('=')
            entry_query = parse_qs(urlsplit(self.wallet_entry).query, keep_blank_values=True)
            channel = entry_query.get('channelId', [''])[0]
            yx = entry_query.get('yx', [''])[0] if channel.startswith('P') else ''
            operation.attribution = {'wtAc': (channel if channel.startswith('P') else '')+'_'+yx,
                                     'wtAcId': app_cookie[1]}
            row = self._row(operation)
            kind = _item(row)['use_kind']
            if not kind:
                raise CouponUseError('此类卡券暂不支持在本程序使用，请前往 APP。', 'TYPE_UNSUPPORTED', 409)
            if row.get('useChannel') and '11' not in str(row['useChannel']).split('|'):
                raise CouponUseError('官方不允许在 APP 渠道使用此券。', 'CHANNEL_UNSUPPORTED', 409)
            operation.kind = kind
            if retry_of and kind == 'recharge':
                raise CouponUseError('上次充值订单结果尚未确认，请先在官方订单中核实，不会重复下单。', 'ALREADY_SUBMITTED', 409)
            self._initialize_app(operation)
            operation.row = row
            if kind == 'rights':
                if not row.get('activityId') or not row.get('stallId'):
                    raise CouponUseError('官方未返回完整兑换信息，请在 APP 查看此券。', 'RULE_MISSING', 409)
                detail = self._rights_detail(operation)
                if detail.get('agreementName') and detail.get('agreementUrl'):
                    raise CouponUseError('此券需要阅读并确认官方协议，请前往 APP 兑换。', 'VERIFICATION_REQUIRED', 409)
                operation.detail, operation.rule = detail, {}
                requires_sms = str(detail.get('smsCheck')) == '1'
                if requires_sms and not detail.get('activityId'):
                    raise CouponUseError('官方未返回完整短信认证信息，请重新查询此券。', 'RULE_MISSING', 409)
            elif kind == 'flow':
                if row.get('agreementName') and row.get('agreementUrl'):
                    raise CouponUseError('此券需要阅读并确认官方协议，请前往 APP 兑换。', 'VERIFICATION_REQUIRED', 409)
                operation.rule = {}
                requires_sms = str(row.get('smsCheck')) == '1'
                if requires_sms and not row.get('activityId'):
                    raise CouponUseError('官方未返回完整短信认证信息，请重新查询此券。', 'RULE_MISSING', 409)
            else:
                operation.rule = self._rule(operation, row)
                requires_sms = str(row.get('smsCheck')) == '1'
            raw_amount = row.get('valueFormat') or row.get('couponValue')
            amount = _money(raw_amount) if kind in ('exchange','recharge') else None
            if kind == 'exchange' and amount > 3:
                requires_sms = True
            if operation.kind == 'recharge':
                if requires_sms:
                    raise CouponUseError('此充值券需要 APP 二次验证，请前往 APP 使用。', 'VERIFICATION_REQUIRED', 409)
                operation.choices = _choices(operation.rule, operation.amount_rule)
            current()
            operation.requires_sms = bool(requires_sms)
            operation.preview = {'operation_id': operation.id, 'kind': operation.kind,
                'coupon_name': _item(row)['name'], 'account_masked': user['number'][:3]+'****'+user['number'][-4:],
                'coupon_amount': _decimal_text(amount) if amount is not None else str(raw_amount or '—'),
                'coupon_unit': str(row.get('unitFormat') or row.get('unitName') or ('元' if amount is not None else '')),
                'description': str(row.get('stallInfo') or ''),
                'requires_sms': operation.requires_sms,
                'choices': [{'value': choice['value'], 'label': choice['label']} for choice in operation.choices],
                'message': '确认后提交兑换申请，无需支付费用。' if operation.kind != 'recharge' else
                    '确认后生成待支付充值订单，并显示官方支付入口。请在 30 分钟内支付；未付且未取消时，原券会占用 48 小时。'}
            if requires_sms:
                operation.preview['message'] = '本次兑换需要短信验证。请获取并填写当前账号的 6 位验证码，再确认兑换。'
            if retry_of:
                operation.preview['message'] = '官方当前显示此券可用，上次结果仍未确认。点击“确认兑换”才会重新提交；本次不会自动重试。'
            with self.lock:
                self.operations[operation.id] = operation
            return deepcopy(operation.preview)
        except BaseException as error:
            self._close(operation, error=error if isinstance(error, CouponError) else None)
            raise

    def sms(self, operation_id):
        with self._operation(operation_id) as operation:
            if not operation.requires_sms or operation.kind == 'recharge':
                raise CouponUseError('此操作无需发送兑换验证码。', 'SMS_NOT_REQUIRED', 400)
            with self.lock:
                self._check_submission(operation.key, operation.retry_of)
            user, row = operation.user, operation.row
            template = COUPON_PROTOCOLS[operation.kind]['sms_template']
            if template:
                source = operation.detail if operation.kind == 'rights' else row
                body = {'phoneNo':user['number'], 'msgType':template, 'pcardName':'', 'pcardNo':'',
                        'busiCode':'', 'busiName':'', 'busiActId':source['activityId'], 'useChannelId':'11'}
                if operation.kind == 'rights':
                    body.update(provPcardId=row['stallId'], ifProvSendMsg='1')
                    if 'marketCode' in row:
                        body['marketCode'] = row['marketCode']
                if 'provPcardType' in source:
                    body['busiType'] = source['provPcardType']
                try:
                    self._post(operation, '/i/v1/cust/commonSms/'+user['number'], body, submitting=True)
                except _UnknownSubmission as error:
                    raise CouponUseError('短信发送请求结果未确认，请检查手机是否已收到验证码；本页不会自动重发。',
                                         'SMS_RESULT_UNKNOWN', 409) from error
                operation.sms_sent = True
            else:
                try:
                    data = self._post(operation, '/i/v1/pay/pcardsms/'+user['number'],
                        {'phoneNo': user['number'], 'pcardName': row['stallName'], 'pcardAmount': row['couponValue'],
                         'pcardNo': row['pCardNo'], 'channel': '02'}, submitting=True)
                except _UnknownSubmission as error:
                    raise CouponUseError('短信发送请求结果未确认，请检查手机是否已收到验证码；本页不会自动重发。',
                                         'SMS_RESULT_UNKNOWN', 409) from error
                if not data.get('serialNo'):
                    raise CouponUseError('官方未返回验证码流水号，请重新获取。', 'SMS_FORMAT')
                operation.serial = str(data['serialNo'])
                operation.md5 = str(data['md5']) if data.get('md5') is not None else None
            operation.verified_sms = None
            operation.sdk_bound = False
            operation.risk_token = ''
            operation.expires = _u().time.monotonic()+600
            return {'message': '验证码已发送到当前账号手机号，请填写收到的验证码。'}

    def wallet_sdk(self, operation_id, method, query, headers, body, risk_lid):
        if not isinstance(risk_lid, str) or not risk_lid or len(risk_lid) > 8192 or any(c in risk_lid for c in '\r\n;'):
            raise CouponUseError('官方设备校验值未就绪，请重试。', 'RISK_INITIALIZATION_FAILED', 400)
        with self._operation(operation_id) as operation:
            operation.current()
            if operation.kind not in ('exchange', 'rights', 'flow') or operation.result is not None:
                raise CouponUseError('请重新打开当前卡券的用券窗口。', 'RISK_STEP_REQUIRED', 409)
            client = operation.client
            client.cookies.set('_zw_kvani5r', risk_lid, domain='touch.10086.cn', path='/', secure=False)
            saved_headers = client.headers
            client.headers = dict(headers)
            try:
                response = client.request(method,
                    ORIGIN+'/i/mobile/tfk/mgt/decision-engine/udid/c1'+('?' + query if query else ''),
                    data=body, timeout=(5, 15), allow_redirects=False)
            finally:
                client.headers = saved_headers
            try:
                result = response.json()
            except ValueError:
                result = {}
            token = result.get('data') if isinstance(result, dict) else None
            success = (response.status_code == 200 and isinstance(result, dict) and result.get('status') in (1, 2)
                       and isinstance(token, str) and bool(token) and len(token) <= 8192
                       and not any(char in token for char in '\r\n;'))
            logging.getLogger(__name__).warning('coupon_sdk_c1_result %s', _json({
                'status': result.get('status') if isinstance(result, dict) else None,
                'data_length': len(token) if isinstance(token, str) else None,
                'data_sha256': hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) else None,
                'accepted': success}))
            if success:
                operation.risk_token = token
            operation.sdk_bound = bool(operation.risk_token)
            operation.risk_user_agent = headers.get('User-Agent', '')
            return response

    def auto_confirm(self, operation_id, sms_code=''):
        with self._operation(operation_id) as operation:
            if operation.result is not None:
                return dict(operation.result)
            kind = operation.kind
        if kind not in ('exchange', 'rights', 'flow'):
            return self.confirm(operation_id, sms_code=sms_code)
        initial = self.confirm(operation_id, sms_code=sms_code, prepare_risk=True)
        if initial.get('state') != 'risk_required':
            return initial
        with self._operation(operation_id) as operation:
            if operation.result is not None:
                return dict(operation.result)
            operation.current()
            try:
                fallback_state, fingerprint_provider = self._device_fingerprint(operation.login_id)
                device = CouponDevice(operation.login_id, operation.client,
                    state=self._device_state(operation.login_id) or fallback_state,
                    fingerprint_provider=fingerprint_provider)
                token = device.prepare()
            except CouponDeviceError as error:
                if error.status == -3:
                    self._forget_device_state(operation.login_id)
                    raise CouponUseError(str(error), 'COUPON_LOGIN_REQUIRED', 401) from error
                if error.code == 'RISK_RATE_LIMITED' or error.status == -800:
                    raise CouponUseError(str(error), 'RATE_LIMITED', 429) from error
                if error.code in ('FINGERPRINT_REQUIRED', 'RISK_TRANSPORT_REQUIRED'):
                    raise CouponUseError(str(error), error.code, 409) from error
                raise CouponUseError(str(error), 'UPSTREAM_HTTP', 502) from error
            except requests.RequestsError as error:
                raise CouponUseError('官方用券校验连接失败，请稍后重试。', 'UPSTREAM_NETWORK', 502) from error
            except Exception as error:
                logging.getLogger(__name__).warning('coupon_device_risk_failed %s', type(error).__name__)
                raise CouponUseError('官方用券校验失败，请稍后重试。', 'UPSTREAM_HTTP', 502) from error
            self._save_device_state(operation.login_id, device)
            operation.risk_token = token
            operation.sdk_bound = True
            operation.risk_user_agent = operation.client.headers.get('User-Agent', '')
            risk_lid = device.lid
        return self.confirm(operation_id, sms_code=sms_code, risk_token=token, risk_lid=risk_lid)

    def _prepare_recharge_device(self, operation):
        if operation.recharge_device is not None:
            return
        with self.lock:
            prior=self.data.get(operation.key)or{}
            previous=prior.get('result')or{}
            completion=(getattr(self.recharge_devices,'complete_registered_client',None)
                if prior.get('state')=='failed'and previous.get('code')=='531022'
                    and(previous.get('device_preparation')or{}).get('provider')=='m1'else None)
        try:
            prepare=completion or self.recharge_devices.prepare
            operation.recharge_device = prepare(operation.login_id,operation.client)
        except RechargeDeviceError as error:
            operation.recharge_device = {'prepared':False,'code':error.code,'remote_status':error.remote_status}
            logging.getLogger(__name__).warning('coupon_recharge_device_result %s',_json({
                'account_tail':operation.user['number'][-4:],**operation.recharge_device}))
            if completion or error.code in ('RISK_RATE_LIMITED','RISK_STORAGE_FAILED','RISK_PREPARATION_CANCELLED'):
                rejected=CouponUseError(str(error),error.code,error.status)
                self._close(operation,error=rejected)
                raise rejected from error

    def confirm(self, operation_id, sms_code='', charge_amount='', captcha_token='', risk_token='', risk_lid='',
                prepare_risk=False, browser_user_agent=''):
        if not isinstance(prepare_risk, bool):
            raise CouponUseError('用券步骤无效，请重新打开用券窗口。', 'INVALID_STEP', 400)
        if not isinstance(captcha_token, str) or len(captcha_token) > 4096:
            raise CouponUseError('验证凭据格式无效，请重新完成官方图形验证。', 'INVALID_CAPTCHA_TOKEN', 400)
        if any(not isinstance(value, str) or len(value) > 8192 or any(char in value for char in '\r\n;')
               for value in (risk_token, risk_lid)):
            raise CouponUseError('官方用券校验值无效，请重新打开用券窗口。', 'INVALID_RISK_TOKEN', 400)
        return self._confirm(operation_id,sms_code=sms_code,charge_amount=charge_amount,captcha_token=captcha_token,
            risk_token=risk_token,risk_lid=risk_lid,prepare_risk=prepare_risk,browser_user_agent=browser_user_agent)

    def _confirm(self,operation_id,sms_code,charge_amount,captcha_token,risk_token,risk_lid,prepare_risk,browser_user_agent):
        with self._operation(operation_id) as operation:
            if operation.result is not None:
                return dict(operation.result)
            with self.lock:
                self._check_submission(operation.key, operation.retry_of)
            if operation.captcha_required and not captcha_token:
                return dict(CAPTCHA_PENDING)
            if operation.requires_sms and (not isinstance(sms_code, str) or not re.fullmatch(r'\d{6}', sms_code)
                    or not (operation.sms_sent if operation.kind in ('rights', 'flow') else operation.serial)):
                raise CouponUseError('请先获取并填写六位短信验证码。', 'SMS_REQUIRED', 400)
            choice = next((choice for choice in operation.choices if choice['value'] == charge_amount), None)
            if operation.kind == 'recharge' and choice is None:
                raise CouponUseError('请选择官方允许的充值档位。', 'INVALID_AMOUNT', 400)
            row, rule = operation.row, operation.rule
            if operation.kind == 'recharge':
                self._prepare_recharge_device(operation)
                row = self._row(operation)
                if any(row.get(key) != operation.row.get(key) for key in
                       ('couponValue', 'valueFormat', 'cardVersion', 'pCardType', 'busiType', 'smsCheck', 'useChannel')):
                    self._close(operation)
                    raise CouponUseError('官方卡券信息已变化，请重新打开用券窗口确认。', 'COUPON_CHANGED', 409)
                quoted_limits = operation.amount_rule
                rule = self._rule(operation, row)
                if any(rule.get(key) != operation.rule.get(key) for key in
                       ('operateId', 'saleType', 'saleCode', 'discountFormat', 'capDiscount', 'pcardType', 'pCardType')) or operation.amount_rule != quoted_limits:
                    self._close(operation)
                    raise CouponUseError('官方用券规则已变化，请重新打开用券窗口确认。', 'RULE_CHANGED', 409)
                if self.recharge_captcha is not None and not captcha_token:
                    operation.auto_captcha_attempted = True
                    try:
                        captcha_token = self.recharge_captcha.solve(operation.client,login_id=operation.login_id)
                    except RechargeCaptchaError as error:
                        failed = {'state':'failed','code':error.code,'message':str(error),
                                  'device_preparation':dict(operation.recharge_device)}
                        self._close(operation);operation.result=failed
                        logging.getLogger(__name__).warning('coupon_auto_captcha_failed %s',_json({
                            'account_tail':operation.user['number'][-4:],'code':error.code,
                            'remote_code':error.remote_code if isinstance(error.remote_code,(int,str))
                                and re.fullmatch(r'[A-Za-z0-9_-]{1,32}',str(error.remote_code))else None}))
                        with self.lock:
                            updated=deepcopy(self.data)
                            prior=updated.get(operation.key)
                            attempts=list(prior.get('previous_attempts',[]))if prior else[]
                            if prior:attempts.append({name:prior.get(name)for name in ('operation_id','state','result','created_at')})
                            attempts=attempts[-MAX_PREVIOUS_ATTEMPTS:]
                            updated[operation.key]={'state':'failed','operation_id':operation.id,'result':failed,
                                'login_id':operation.login_id,'coupon_id':operation.coupon_id,'kind':'recharge',
                                'coupon_name':_item(row)['name'],'created_at':_u().time.time(),'previous_attempts':attempts}
                            self._save(updated)
                        return dict(failed)
            user = operation.user
            verified_sms = (operation.serial, sms_code)
            if operation.kind == 'exchange' and operation.requires_sms and operation.verified_sms != verified_sms:
                self._post(operation, '/i/v1/pay/pcardvalid/'+user['number'],
                    {'sms_code': sms_code, 'serial_no': operation.serial, 'channel': '02'})
                operation.verified_sms = verified_sms
            if operation.kind in ('exchange', 'rights', 'flow'):
                if prepare_risk:
                    operation.risk_token = ''
                    operation.sdk_bound = False
                    return {'state': 'risk_required', 'message': '正在获取官方用券校验凭据。',
                            'sdk_server': '/coupon-verification/wallet/udid/c1?operation_id='+operation.id}
                if not operation.risk_token or not operation.sdk_bound:
                    raise CouponUseError('官方用券校验未完成，请重试；已通过的短信校验会保留。',
                                         'RISK_INITIALIZATION_FAILED', 400)
                operation.risk_callback_matches_c1 = risk_token == operation.risk_token
                if not operation.risk_callback_matches_c1:
                    raise CouponUseError('官方用券回调与本次校验数据不一致，请重试；已通过的短信校验会保留。',
                                         'RISK_INITIALIZATION_FAILED', 400)
                operation.client.cookies.set('stc-rrt-token', operation.risk_token,
                    domain='touch.10086.cn', path='/i', secure=True)
                if operation.kind == 'exchange':
                    operation.client.headers['User-Agent'] = operation.risk_user_agent
            if operation.kind == 'exchange':
                body = {'activityNO': '', 'amount': 0, 'channel': '11', 'chargeMoney': row['couponValue'],
                    'choseMoney': row['couponValue'], 'homeProv': user['province'], 'md5': operation.md5,
                    'numFlag': '0', 'operateId': rule['operateId'], 'pCardNo': row['pCardNo'],
                    'serialNo': operation.serial, 'smsCode': sms_code if operation.requires_sms else '',
                    'source': '', **operation.attribution}
                if operation.requires_sms:
                    body['smsCheck'] = row.get('smsCheck')
                if operation.md5 is None:
                    body.pop('md5')
                path = '/i/v1/pay/saveorder/'+user['number']+'?provinceId='+user['province']
                plain = False
            elif operation.kind == 'rights':
                body = {'customerId': user['number'], 'loginType': user['login_type'],
                        'activityId': row['activityId'], 'pcardPassword': row['pCardNo'],
                        'busiType': row['busiType'], 'pcardType': row['pCardType'], 'channelId': '11',
                        'goodsId': row['stallId'], 'smsCode': sms_code if operation.requires_sms else ''}
                path, plain = '/i/v1/cust/rightsCouponsUse/'+user['number'], False
            elif operation.kind == 'flow':
                body = {'cardVersion':row['cardVersion'], 'channel':'11', 'payPhoneNo':user['number'],
                        'pcardNo':row['pCardNo'], 'phoneNo':user['number'],
                        'smsCode':sms_code if operation.requires_sms else '', **operation.attribution}
                if 'smsCheck' in row:
                    body['smsCheck'] = row['smsCheck']
                path, plain = '/i/v1/cust/flow/coupongive/'+user['number'], False
            else:
                operation.current()
                profile = operation.recharge_profile
                business = {'operateId': rule['operateId'], 'amount': choice['submit_amount'], 'serialNo': '', 'smsCode': '',
                    'chargeMoney': choice['credit'], 'choseMoney': choice['value'], 'pCardNo': row['pCardNo'],
                    'numFlag': '1', 'additionOperateId': '', 'additionAmount': '', 'additionType': '',
                    'reConfirmWay': '', 'fkToken': captcha_token or None, 'lastCharOfName': None, 'channel': '11', 'payWay': 'SDK',
                    'pointId': None, 'pointNum': None, 'pointFee': None, 'invoinceType': '',
                    'appUid': operation.uid, 'uid': operation.uid}
                if choice['special_reduction'] is not None:
                    business.update(newAmount=choice['payment'], jkCardFee=choice['special_reduction'])
                if 'imei' in profile:
                    business['appImei'] = profile['imei']
                business.update(operation.attribution)
                text = _json(business)
                body = {'payhmcc': hmac.new(b'kk9n54Vh2Bc8aXChLHYPTQ==', ('123456'+text+'123456').encode(), hashlib.md5).hexdigest(),
                        'param': base64.b64encode(text.encode()).decode(), 'channel': '11'}
                encrypted_phone = base64.b64encode(_cbc_encrypt(user['number']).encode()).decode()
                path, plain = '/i/v1/pay/saveorderh5/'+encrypted_phone, False
            operation.current()
            with self.lock:
                self._check_submission(operation.key, operation.retry_of)
                updated = deepcopy(self.data)
                prior = updated.get(operation.key)
                attempts = list(prior.get('previous_attempts', [])) if prior else []
                if prior:
                    attempts.append({name:prior.get(name) for name in ('operation_id','state','result','created_at')})
                attempts = attempts[-MAX_PREVIOUS_ATTEMPTS:]
                coupon = _item(row)
                updated[operation.key] = {'state':'submitted', 'operation_id':operation.id, 'result':None,
                    'login_id':operation.login_id, 'coupon_id':operation.coupon_id, 'coupon_name':coupon['name'],
                    'category':coupon['category'],
                    'kind':operation.kind, 'created_at':_u().time.time(), 'previous_attempts':attempts}
                if operation.kind == 'recharge':
                    submitted_at = _u().time.time()
                    updated[operation.key].update(login_id=operation.login_id, coupon_id=operation.coupon_id,
                        coupon_name=coupon['name'],created_at=submitted_at,
                        payment_expires_at=submitted_at+PAYMENT_WINDOW_SECONDS,
                        chose_amount=choice['value'],
                        charge_amount=choice['payment'], credit_amount=choice['credit'])
                self._save(updated)
            challenge = False
            rejection = None
            try:
                data = self._post(operation, path, body, plain=plain, submitting=True)
                if operation.kind == 'recharge':
                    order_id = str(data.get('orderId') or '')
                    if not order_id:
                        raise _UnknownSubmission('订单提交后未返回有效订单号，请在 APP 我的订单中核实；不会重复下单。', 'ORDER_UNKNOWN')
                    result = {'state': 'payment_required', 'order_id': order_id,
                        'message': '充值订单已生成，请通过官方支付入口自行完成付款；付款前尚未充值。'}
                elif operation.kind in ('rights', 'flow'):
                    result = {'state': 'accepted', 'message': '流量兑换申请已受理，官方预计 24 小时内到账，请关注短信通知。'}
                    detail = {}
                    try:
                        detail = self._rights_detail(operation)
                    except CouponError as check_error:
                        logging.getLogger(__name__).warning('coupon_accepted_check_failed %s', check_error.code)
                    if str(detail.get('couponStatus')) == '10':
                        result['message'] = '流量券已兑换，官方卡券记录已确认使用。'
                    if data.get('twiceSmsVerify') or detail.get('twiceSmsVerify'):
                        result['message'] += '请按运营商短信要求回复确认，完成二次验证。'
                else:
                    result = {'state': 'accepted', 'message': '兑换申请已受理，请关注话费到账情况；兑换失败时官方将退还卡券。'}
            except _UnknownSubmission as error:
                result = {'state': 'unknown', 'message': str(error), 'code':error.code}
                if operation.kind in ('rights', 'flow') and error.code == 'RESULT_PENDING':
                    # A processing response can race with successful redemption.
                    # Read the same coupon once; never resubmit the use request.
                    try:
                        detail = self._rights_detail(operation)
                    except CouponError as check_error:
                        logging.getLogger(__name__).warning('coupon_pending_check_failed %s', check_error.code)
                    else:
                        if str(detail.get('couponStatus')) == '10':
                            result = {'state': 'accepted', 'message': '流量券已兑换，官方卡券记录已确认使用。'}
            except CouponError as error:
                if operation.kind == 'recharge' and not operation.auto_captcha_attempted and error.code in ('531023', '531027'):
                    challenge = True
                    result = {**CAPTCHA_PENDING,'code':error.code}
                else:
                    rejection = error
                    result = {'state': 'failed', 'message': str(error), 'code': error.code}
            finally:
                if not challenge:
                    self._close(operation, error=rejection)
            operation.captcha_required = challenge
            if operation.kind == 'recharge':
                result['device_preparation']=dict(operation.recharge_device)
            if not challenge:
                operation.result = result
            with self.lock:
                updated = deepcopy(self.data)
                updated[operation.key] = {**updated[operation.key], 'state': 'failed' if challenge else result['state'], 'operation_id': operation.id,
                                          'result': result, 'order_id': result.get('order_id', '')}
                self._save(updated)
            return dict(result)

