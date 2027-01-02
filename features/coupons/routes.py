"""Coupons wallet domain assembly, captcha proxy registration, coordinator hooks, and routes."""
from __future__ import annotations

import base64
import io
import re

from flask import jsonify, request

from features.coupons.captcha import register_coupon_captcha
from features.coupons.client import CouponError, SORTS as COUPON_SORTS
from features.coupons.native_captcha import RechargeCaptcha
from features.coupons.native_device import NativeRechargeDevices
from features.coupons.notices import CouponNotices
from features.coupons.sms_relay import SmsRelay
from features.coupons.sms_webhook import CouponSmsWebhook, masked_phone_from_text
from features.coupons.use import CouponUseError, CouponUseManager
from workspace import sms_pool
from workspace.accounts.login import AppCredentialError, AppLoginError
from workspace.ui_assets import render_ui_page


def register_coupons(app, coordinator, *, database, credential_cache):
    """Assemble coupon notices/uses/captcha proxy, wire coordinator hooks, and register routes."""
    unified = coordinator.unified
    register_coupon_captcha(app)
    sms_webhook = CouponSmsWebhook(database)
    app.extensions['coupon_sms_webhook'] = sms_webhook

    def notice_snapshots():
        with unified.lock:
            return [{**unified.credentials(saved.id), 'id': saved.id} for saved in unified.records.values()]

    coupon_notices = CouponNotices(notice_snapshots, credential_cache, database)
    sms_relay = SmsRelay()
    app.extensions['coupon_sms_relay'] = sms_relay
    app.extensions['coupon_notices'] = coupon_notices

    def coupon_credentials(login_id):
        with unified.lock:
            saved = unified.get_id(login_id)
            if saved is None:
                raise CouponError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
            if saved.status != 'active':
                raise CouponError('此账号尚未就绪，请从左侧账号管理恢复登录。', 'APP_LOGIN_REQUIRED', 401)
            return {**unified.credentials(login_id), 'id': login_id}

    def recover_coupon_app(login_id, snapshot):
        saved = unified.get_id(login_id)
        if saved is None:
            raise CouponError('账号已退出，请重新选择账号。', 'ACCOUNT_NOT_FOUND', 404)
        with unified.phone_lock(saved.phone):
            if coordinator.app_verification_busy(login_id):
                raise CouponError('该账号正在验证码或用券流程中，请完成后再恢复登录。', 'ACCOUNT_BUSY', 409)
            try:
                coordinator.refresh_app_credentials(saved, force=True, expired_cookie=snapshot['cookie'])
            except AppLoginError as error:
                required = isinstance(error, AppCredentialError) and error.login_required
                raise CouponError(
                    str(error),
                    'APP_LOGIN_REQUIRED' if required else 'APP_REFRESH_FAILED',
                    401 if required else 502,
                ) from error

    # The wallet entry's public deep-link channel applies independently of
    # the account's private APP login cookie.
    coupon_recharge_devices = NativeRechargeDevices(coupon_credentials, database)
    coupon_uses = CouponUseManager(
        coupon_credentials,
        storage=database,
        payment_credentials_provider_by_id=unified.credentials,
        wallet_entry='https://touch.10086.cn/i/mobile/mycoupons.html?channelId=P00000004912',
        credential_cache=credential_cache,
        app_session_recover=recover_coupon_app,
        recharge_devices=coupon_recharge_devices,
        recharge_captcha=RechargeCaptcha(devices=coupon_recharge_devices.legacy),
    )
    app.extensions['coupon_uses'] = coupon_uses

    coordinator.register_verification_busy(
        lambda login_id, relogin=False: coupon_uses.busy_login(login_id, discard_previews=relogin),
        last=True,
    )
    coordinator.register_logout_cleaner(lambda login_id, _phone: coupon_uses.forget(login_id))

    def coupon_reminder_summary():
        with coupon_uses.lock:
            submissions = dict(coupon_uses.data)
        return coupon_uses.reminders.summary([row['id'] for row in unified.public()], submissions)

    @app.get('/api/coupons/sms-webhook')
    def coupon_sms_webhook_config():
        if sms_webhook.load_error:
            raise CouponError('短信 Webhook 密钥保存失败，请检查数据库权限后重启服务。',
                              'SMS_WEBHOOK_STORAGE', 503)
        return jsonify(
            url=request.host_url.rstrip('/') + '/api/coupons/sms-hook',
            token=sms_webhook.token,
            header='Authorization: Bearer ' + sms_webhook.token,
            sample={
                'sender': '10086',
                'text': '【中国移动】您的验证码是 123456，请在 5 分钟内使用。',
                'title': '工作台账号备注或手机号',
            },
            note='可在 text、remark 或 title 中带手机号/工作台账号备注；同时有多个卡券等待验证时必须提供手机号、备注或 operation_id。验证码只在内存中等待当前用券窗口使用。',
        )

    @app.post('/api/coupons/sms-hook')
    def coupon_sms_hook():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            payload = request.form.to_dict() or request.args.to_dict()
        token = payload.get('token') if isinstance(payload, dict) else ''
        if not sms_webhook.authenticated(request.headers.get('Authorization', ''), token):
            return jsonify(error='Webhook 鉴权失败。'), 401
        if not isinstance(payload, dict) or not payload:
            return jsonify(error='请使用 JSON 或表单提交短信内容。'), 400
        content = next((payload.get(key) for key in ('content', 'text', 'message', 'body', 'sms', 'msg')
                        if isinstance(payload.get(key), str)), '')
        if not isinstance(content, str) or not content.strip() or len(content) > 4096:
            return jsonify(error='短信内容缺失或过长。'), 400
        operation_id = payload.get('operation_id')
        phone = payload.get('phone', payload.get('to'))
        sender = payload.get('sender', payload.get('from', ''))
        remark = (payload.get('remark') or payload.get('account')
                  or payload.get('name') or payload.get('title') or payload.get('user'))
        login_id = None
        if isinstance(remark, str) and remark.strip():
            digits = re.sub(r'\D', '', remark)
            if len(digits) >= 11:
                phone = remark
            for account in unified.public():
                if remark.strip() in (account.get('name'), account.get('phone_masked')):
                    login_id = account['id']
                    break
        sender = sender if isinstance(sender, str) else ''
        operation_id = operation_id if isinstance(operation_id, str) and operation_id else None
        phone = phone if isinstance(phone, str) else None
        try:
            result = coupon_uses.receive_sms(
                content, sender=sender, operation_id=operation_id, phone=phone,
                login_id=login_id,
            )
        except CouponUseError as error:
            if error.code in ('SMS_OPERATION_MISSING', 'SMS_OPERATION_AMBIGUOUS'):
                body_phone = masked_phone_from_text(content)
                if body_phone and body_phone != phone:
                    try:
                        result = coupon_uses.receive_sms(
                            content, sender=sender, operation_id=operation_id,
                            phone=body_phone, login_id=None,
                        )
                    except CouponUseError:
                        return jsonify(error=str(error), code=error.code), error.status
                    return jsonify(result), 200
            return jsonify(error=str(error), code=error.code), error.status
        return jsonify(result), 200

    @app.get('/api/coupons/use/sms-status')
    def coupon_use_sms_status():
        return jsonify(coupon_uses.sms_status(request.args.get('operation_id', '')))

    @app.get('/coupons')
    def coupons_page():
        return render_ui_page(
            'coupons',
            'coupons.html',
            title='我的卡券 · 本地工具台',
            workspace='coupons',
            feature='coupons',
        )

    @app.errorhandler(CouponError)
    def coupon_error(error):
        result = {'error': str(error), 'code': error.code}
        login_id = request.args.get('login_id') or (request.get_json(silent=True) or {}).get('login_id')
        saved = unified.get_id(login_id)
        if saved is not None:
            if error.code == 'APP_SESSION_EXPIRED':
                unified.mark(saved, 'login_required', str(error), expected_revision=error.credential_revision)
            result['account'] = saved.public()
        return jsonify(result), error.status

    @app.get('/api/coupons/accounts')
    def coupon_accounts():
        return jsonify(accounts=unified.public(), reminders=coupon_reminder_summary())

    @app.get('/api/coupons/notices')
    def notices_status():
        return jsonify(coupon_notices.get())

    @app.post('/api/coupons/use/prepare')
    def coupon_use_prepare():
        payload = request.get_json()
        saved = unified.get_id(payload.get('login_id', ''))
        if saved is None:
            raise CouponError('请选择账号及卡券。', 'INVALID_SELECTION', 400)
        return jsonify(coupon_uses.prepare(saved.id, payload.get('coupon_id', ''), retry=payload.get('retry', False)))

    @app.post('/api/coupons/use/sms')
    def coupon_use_sms():
        payload = request.get_json(silent=True) or {}
        operation_id = payload.get('operation_id', '')
        since = sms_pool.now()
        result = dict(coupon_uses.sms(operation_id))
        relay = sms_relay.watch(operation_id, coupon_uses.sms_target(operation_id), since=since)
        result['sms_relay'] = relay
        if relay == 'waiting':
            result['message'] = '验证码已发送，正在从猫池自动读取…'
        elif relay == 'unsupported':
            result['message'] = '验证码已发送，该号不在猫池，请手动填写。'
        return jsonify(result)

    @app.get('/api/coupons/use/sms-code')
    def coupon_use_sms_code():
        return jsonify(sms_relay.poll(request.args.get('operation_id', '')))

    @app.post('/api/coupons/use/confirm')
    def coupon_use_confirm():
        payload = request.get_json(silent=True) or {}
        operation_id = payload.get('operation_id', '')
        sms_code = payload.get('sms_code', '')
        if not (isinstance(sms_code, str) and sms_code.strip()):
            relayed = sms_relay.poll(operation_id)
            if relayed.get('state') == 'code' and relayed.get('code'):
                sms_code = relayed['code']
        return jsonify(
            coupon_uses.confirm(
                operation_id,
                sms_code=sms_code,
                charge_amount=payload.get('charge_amount', ''),
                captcha_token=payload.get('captcha_token', ''),
                risk_token=payload.get('risk_token', ''),
                risk_lid=payload.get('risk_lid', ''),
                prepare_risk=payload.get('prepare_risk', False),
                browser_user_agent=request.headers.get('User-Agent', ''),
            )
        )

    @app.get('/api/coupons')
    def coupon_list():
        login_id = request.args.get('login_id', '')
        state, sort = request.args.get('state', 'available'), request.args.get('sort', 'default')
        page = request.args.get('page', '1')
        if state not in ('available', 'history') or sort not in COUPON_SORTS or not re.fullmatch(r'[1-9]\d{0,3}', page):
            raise CouponError('卡券筛选或页码无效，请刷新后重试。', 'INVALID_QUERY', 400)
        saved = unified.get_id(login_id)
        if saved is None:
            raise CouponError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        result = coupon_uses.query(login_id, state=state, page=int(page), sort=sort)
        coupon_uses.bind_pending(login_id, result['items'])
        result['pending_orders'] = coupon_uses.pending(login_id)
        result['reminder'] = coupon_reminder_summary()['accounts'].get(login_id)
        return jsonify(result)

    @app.get('/api/coupons/pending')
    def coupon_pending():
        login_id = request.args.get('login_id', '')
        if unified.get_id(login_id) is None:
            raise CouponError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        return jsonify(pending_orders=coupon_uses.pending(login_id))

    @app.post('/api/coupons/use/payment')
    def coupon_payment():
        payload = request.get_json()
        login_id = payload.get('login_id', '')
        saved = unified.get_id(login_id)
        if saved is None:
            raise CouponError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        result = coupon_uses.payment(
            login_id,
            payload.get('order_id', ''),
            refresh=payload.get('refresh', False),
            captcha_token=payload.get('captcha_token', ''),
        )
        if result.get('state') in ('closed', 'verification_required', 'order_status'):
            if result.get('state') == 'verification_required':
                app.extensions['coupon_captcha_app_ids'].add(result['challenge']['app_id'])
            return jsonify(result)
        import qrcode
        from qrcode.image.svg import SvgPathImage
        image = qrcode.make(result['payment_url'], image_factory=SvgPathImage, box_size=8, border=3)
        output = io.BytesIO()
        image.save(output)
        result['qr_image'] = 'data:image/svg+xml;base64,' + base64.b64encode(output.getvalue()).decode()
        return jsonify(result)

    @app.post('/api/coupons/use/order')
    def coupon_order_action():
        payload = request.get_json()
        login_id, action = payload.get('login_id'), payload.get('action')
        if not isinstance(login_id, str) or action not in ('status', 'cancel', 'locked'):
            raise CouponError('请选择有效的订单操作。', 'INVALID_ORDER', 400)
        saved = unified.get_id(login_id)
        if saved is None:
            raise CouponError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        if action == 'status':
            return jsonify(coupon_uses.order_status(login_id, payload.get('order_id', '')))
        if action == 'cancel':
            return jsonify(coupon_uses.cancel_order(login_id, payload.get('order_id', '')))
        return jsonify(coupon_uses.inspect_locked_coupon(login_id, payload.get('coupon_id', '')))

    from features.coupons.auto_routes import register_coupon_auto
    register_coupon_auto(app, coordinator, coupon_uses, database=database)

    return coupon_uses
