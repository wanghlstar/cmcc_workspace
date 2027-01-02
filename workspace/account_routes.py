"""Core workbench pages and shared account management HTTP routes."""
from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit

from flask import jsonify, request, send_from_directory, session

from features.coupons.sms_relay import SmsRelay
from features.lingxi.client import LingxiError
from recharge.cmcc import ActivityError
from workspace import sms_pool
from workspace.accounts.har import parse_har_device
from workspace.accounts.login import (DEVICE_ENVELOPE_KEYS, AppCredentialError, AppLoginError,
                                     SMS_VALID_SECONDS)
from workspace.account_automation import FEATURES
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import FeatureLease, feature_scope
from workspace.http_transport import RequestException
from workspace.session_coordinator import WorkspaceSessionCoordinator
from workspace.ui_assets import render_ui_page


def register_account_routes(app, coordinator: WorkspaceSessionCoordinator) -> None:
    """Register home/account pages, storage error handler, and shared login API routes."""
    unified = coordinator.unified
    features = coordinator.features
    database = coordinator.database
    login_relay = SmsRelay()

    @app.errorhandler(LoginStorageError)
    def account_database_error(error):
        return jsonify(error=str(error)), 503

    @app.get('/')
    def index():
        coordinator.account()
        return render_ui_page('home', 'home.html', title='工作台 · 本地工具台', workspace='home')

    @app.get('/favicon.ico')
    def favicon():
        return send_from_directory(app.static_folder, 'app.ico', mimetype='image/x-icon')

    @app.get('/api/logins/sms-pool')
    def login_sms_pool():
        """猫池里有哪些号（脱敏）。前端据此决定「重新登录」是否自动发码。"""
        return jsonify(phones=sorted(phone[:3] + '****' + phone[-4:] for phone in sms_pool.pool_phones()))

    @app.get('/api/logins/relogin/sms-code')
    def login_sms_code():
        """轮询登录验证码：state = waiting / code / timeout / idle / unsupported。"""
        return jsonify(**login_relay.poll(request.args.get('sms_request_id')))

    @app.get('/accounts')
    def account_center():
        coordinator.account()
        return render_ui_page('accounts', 'accounts.html', title='登录账号管理 · 本地工具台', workspace='accounts')

    @app.get('/api/logins')
    def saved_logins():
        selected = unified.get(coordinator.account().app_phone)
        return jsonify(
            accounts=unified.public(),
            active_id=selected.id if selected else '',
            storage='sqlite' if database is not None else 'memory',
            warning=unified.warning,
        )

    @app.post('/api/login/select')
    def select_login():
        data = request.get_json(silent=True) or {}
        saved = unified.get_id(data.get('id'))
        if saved is None:
            return jsonify(error='该账号登录态不存在，请重新短信登录。'), 400
        current = coordinator.state_for(saved)
        held_lock = current.lock
        if not held_lock.acquire(blocking=False):
            return jsonify(error='这个账号正在接收回复，请稍后切换。'), 409
        try:
            with unified.phone_lock(saved.phone):
                current = coordinator.reuse_login(current, saved)
            return jsonify(**current.status(), login_id=saved.id)
        except (LingxiError, AppLoginError) as exc:
            return jsonify(error=str(exc)), 400
        except RequestException:
            return jsonify(error='连接登录验证服务失败，请稍后重试。'), 502
        finally:
            held_lock.release()

    @app.post('/api/logins/sms')
    @app.post('/api/login/sms')
    @app.post('/api/logins/relogin/sms')
    def send_login_sms():
        if unified.load_error:
            raise LoginStorageError(unified.load_error)
        value = request.get_json(silent=True)
        relogin = request.path == '/api/logins/relogin/sms'
        target = unified.get_id(value.get('id')) if relogin else None
        if relogin and target is None:
            return jsonify(error='账号已退出，请重新添加账号。'), 404
        phone = target.phone if relogin else value.get('phone')
        if not relogin and (not isinstance(phone, str) or not re.fullmatch(r'1[3-9][0-9]{9}', phone)):
            return jsonify(error='请输入正确的 11 位手机号。'), 400
        manage = request.path.startswith('/api/logins/')
        force = value.get('force') is True
        request_id = value.get('sms_request_id')
        want_resend = value.get('resend') is True
        current = coordinator.account()
        flow = None
        held_lock = coordinator.login_operation_lock(current, manage)
        if not held_lock.acquire(blocking=False):
            return jsonify(error='正在登录或接收回复，请稍候。'), 409
        try:
            status_code = 200
            with unified.phone_lock(phone):
                saved = unified.get(phone)
                if relogin and saved is not target:
                    response_payload, status_code = {'error': '账号已退出，请重新添加账号。'}, 404
                else:
                    reauthenticate = saved and (saved.status == 'login_required' or relogin and force)
                    if saved and coordinator.app_verification_busy(saved.id, relogin=bool(relogin and reauthenticate)):
                        response_payload, status_code = {
                            'error': '该账号正在用券或业务退订验证中，请完成后再重新登录。',
                            'code': 'ACCOUNT_BUSY',
                        }, 409
                    else:
                        reused_payload = None
                        if saved and not reauthenticate:
                            try:
                                current = coordinator.reuse_login(current, saved, activate=not manage)
                                reused_payload = (
                                    {'reused': True, 'account': saved.public()}
                                    if manage
                                    else {'reused': True, **current.status()}
                                )
                            except LingxiError:
                                raise
                            except AppCredentialError as exc:
                                if not exc.login_required:
                                    raise
                        if reused_payload is not None:
                            response_payload = reused_payload
                        else:
                            with unified.lock:
                                flow = unified.pending.get(phone)
                            if flow is None or time.monotonic() - flow.sms_sent_at >= SMS_VALID_SECONDS:
                                device_id = (
                                    flow.device_id
                                    if flow is not None
                                    else saved.app_context.get('device_id') if saved else None
                                )
                                flow = coordinator.new_login_session()
                                if device_id:
                                    flow.device_id = device_id
                                device = (saved.app_context.get('device') if saved else None)
                                if isinstance(device, dict) and device.get('xk'):
                                    flow.device, flow.xk = dict(device), device['xk']
                                with unified.lock:
                                    unified.pending[phone] = flow
                            coordinator.set_login_flow(session['sid'], flow)
                            resend = want_resend and (request_id is None or request_id == flow.sms_request_id)
                            if flow.phone == phone and not resend:
                                response_payload = flow.sms_status(reused=True)
                            else:
                                since = sms_pool.now()
                                response_payload = flow.send_sms(phone)
                                request_id = str(response_payload.get('sms_request_id') or '')
                                if request_id:
                                    response_payload['pool'] = login_relay.watch(request_id, phone, since=since)
            return jsonify(**response_payload), status_code
        except AppLoginError as exc:
            return jsonify(error=str(exc), code=exc.code, retry_after=exc.retry_after), 400
        except LingxiError as exc:
            return jsonify(error=str(exc)), 400
        except RequestException:
            return jsonify(error='连接登录验证服务失败，请稍后重试。'), 502
        finally:
            held_lock.release()

    @app.post('/api/logins/login')
    @app.post('/api/login')
    @app.post('/api/logins/relogin')
    def login():
        if unified.load_error:
            raise LoginStorageError(unified.load_error)
        app_login_complete = False
        value = request.get_json(silent=True)
        relogin = request.path == '/api/logins/relogin'
        target = unified.get_id(value.get('id')) if relogin else None
        if relogin and target is None:
            return jsonify(error='账号已退出，请重新添加账号。'), 404
        phone, code = target.phone if relogin else value.get('phone'), value.get('code')
        if not isinstance(phone, str) or not isinstance(code, str):
            return jsonify(error='请输入手机号和短信验证码。'), 400
        name = '' if relogin else value.get('name', '')
        if not isinstance(name, str) or len(name.strip()) > 40:
            return jsonify(error='账号备注最多 40 个字。'), 400
        stripped_name = name.strip()
        manage = request.path.startswith('/api/logins/')
        force = value.get('force') is True
        request_id = value.get('sms_request_id')
        captcha = (
            {'risk_token': value.get('risk_token', ''), 'challenge_id': value.get('challenge_id', '')}
            if 'risk_token' in value or 'challenge_id' in value
            else {}
        )
        current = coordinator.account()
        held_lock = coordinator.login_operation_lock(current, manage)
        if not held_lock.acquire(blocking=False):
            return jsonify(error='正在登录或接收回复，请稍候。'), 409
        try:
            restored_id = None
            error_result = None
            with unified.phone_lock(phone):
                saved = unified.get(phone)
                if relogin and saved is not target:
                    error_result = ({'error': '账号已退出，请重新添加账号。'}, 404)
                else:
                    reauthenticate = saved and (saved.status == 'login_required' or relogin and force)
                    if saved and coordinator.app_verification_busy(saved.id, relogin=bool(relogin and reauthenticate)):
                        error_result = ({
                            'error': '该账号正在用券或业务退订验证中，请完成后再重新登录。',
                            'code': 'ACCOUNT_BUSY',
                        }, 409)
                    elif saved and not reauthenticate:
                        current = coordinator.reuse_login(current, saved, activate=not manage)
                    else:
                        with unified.lock:
                            pending = unified.pending.get(phone)
                        if request_id is not None and (pending is None or request_id != pending.sms_request_id):
                            latest = (
                                pending.sms_status(reused=True)
                                if pending is not None and pending.phone == phone
                                and time.monotonic() - pending.sms_sent_at < SMS_VALID_SECONDS
                                else None
                            )
                            message = '验证码已更新，请填写最近收到的验证码。' if latest else '本次验证码已失效，请重新获取。'
                            error_result = ({'error': message, 'code': 'SMS_FLOW_CHANGED', 'sms': latest}, 409)
                        else:
                            flow = pending if pending is not None else coordinator.login_flow()
                            cookie = flow.login(phone, code, **captcha)
                            app_login_complete = True
                            token = ''
                            if features.enabled('lingxi'):
                                with feature_scope(FeatureLease(features, 'lingxi')):
                                    token = coordinator.exchange_cookie(cookie)
                                    coordinator.verify_token(token)
                            profile = dict(flow.user_info) if isinstance(flow.user_info, dict) else {}
                            context = flow.export_context()
                            saved = unified.remember(
                                phone,
                                cookie,
                                profile,
                                token,
                                stripped_name,
                                app_context=context if isinstance(context, dict) else None,
                            )
                            app.extensions['session_maintenance'].due.pop(saved.id, None)
                            restored_id = saved.id
                            if not manage:
                                current = coordinator.apply_login(current, saved)
            if error_result is not None:
                return jsonify(**error_result[0]), error_result[1]
            coordinator.clear_login_flow(session['sid'])
            if restored_id is not None:
                coordinator.notify_login_restored(restored_id)
            if manage:
                return jsonify(
                    account=saved.public(),
                    message='账号已重新登录，任务绑定和备注已保留' if relogin else '账号已加入共享账号池',
                )
            return jsonify(**current.status(), login_id=saved.id)
        except AppLoginError as exc:
            return jsonify(error=str(exc), code=exc.code, challenge=exc.challenge), 400
        except LingxiError as exc:
            return jsonify(error=str(exc), app_login_complete=app_login_complete), 400
        except RequestException:
            return jsonify(error='连接灵犀登录服务失败，请稍后重试。', app_login_complete=app_login_complete), 502
        finally:
            held_lock.release()

    @app.post('/api/logins/parse-har')
    def parse_device_har():
        value = request.get_json(silent=True) or {}
        text = value.get('har')
        if not isinstance(text, str) or len(text) > 8 * 1024 * 1024:
            return jsonify(error='请上传 8MB 以内的 HAR 文件。'), 400
        try:
            raw = json.loads(text)
        except ValueError:
            return jsonify(error='文件不是有效的 HAR。'), 400
        try:
            device = parse_har_device(raw)
        except ValueError as exc:
            return jsonify(error=str(exc)), 400
        return jsonify(device=json.dumps(device, ensure_ascii=False), phone=device.get('phone', ''))

    @app.post('/api/logins/auto')
    def auto_login():
        """无短信登录：用导入的手机设备档案现签会话，不发验证码，也不挤掉手机 APP。"""
        if unified.load_error:
            raise LoginStorageError(unified.load_error)
        value = request.get_json(silent=True) or {}
        phone, name = value.get('phone'), value.get('name', '')
        raw = value.get('device') or value.get('har')
        if isinstance(raw, str) and len(raw) <= 8 * 1024 * 1024:
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = None
        if isinstance(raw, dict) and isinstance(raw.get('log'), dict):
            try:
                raw = parse_har_device(raw)
            except ValueError as exc:
                return jsonify(error=str(exc)), 400
        template = raw.get('template') if isinstance(raw, dict) else None
        template = template if isinstance(template, dict) else (raw or {})
        if not isinstance(phone, str) or not re.fullmatch(r'1[3-9][0-9]{9}', phone):
            return jsonify(error='请输入正确的 11 位手机号。'), 400
        if not isinstance(name, str) or len(name.strip()) > 40:
            return jsonify(error='账号备注最多 40 个字。'), 400
        if isinstance(raw, dict) and isinstance(raw.get('phone'), str) and raw['phone'] and raw['phone'] != phone:
            return jsonify(error='设备档案属于另一个手机号，请确认粘贴的是本账号的档案。'), 400
        xk = (raw.get('xk') or template.get('xk')) if isinstance(raw, dict) else None
        if not isinstance(xk, str) or not xk.strip():
            return jsonify(error='请上传或粘贴手机设备档案：cmcc_session_<手机号>.json 全文，或含 xk 的 autoLogin HAR/请求。'), 400
        device = {key:str(template[key]) for key in DEVICE_ENVELOPE_KEYS if template.get(key) not in (None, '')}
        device['xk'] = xk.strip()
        device['source'] = 'import'
        if isinstance(raw.get('url'), str):
            auto_path = urlsplit(raw['url']).path
            if auto_path.rstrip('/').endswith('/autoLogin'):
                device['autoLoginPath'] = auto_path
        current = coordinator.account()
        held_lock = coordinator.login_operation_lock(current, True)
        if not held_lock.acquire(blocking=False):
            return jsonify(error='正在登录或接收回复，请稍候。'), 409
        try:
            with unified.phone_lock(phone):
                saved = unified.get(phone)
                if saved is not None and saved.status != 'login_required':
                    unified.rotate_credentials(phone, expected_revision=saved.credential_revision,
                                               cookie=saved.cookie,
                                               app_context={'device':device, 'xk':device['xk']})
                    return jsonify(account=unified.get(phone).public(), message='该账号已在账号池中，已更新手机设备档案。')
                flow = coordinator.new_login_session()
                flow.phone = phone
                flow.device, flow.xk = device, device['xk']
                cookie = flow.auto_login()
                token = ''
                if features.enabled('lingxi'):
                    with feature_scope(FeatureLease(features, 'lingxi')):
                        token = coordinator.exchange_cookie(cookie)
                        coordinator.verify_token(token)
                saved = unified.remember(phone, cookie, dict(flow.user_info), token, name.strip(),
                                         app_context=flow.export_context())
                app.extensions['session_maintenance'].due.pop(saved.id, None)
            coordinator.notify_login_restored(saved.id)
            return jsonify(account=saved.public(), message='已按手机设备身份建立登录，未发送短信，手机 APP 不受影响。')
        except AppLoginError as exc:
            return jsonify(error=str(exc), code=exc.code, retry_after=exc.retry_after), 400
        except LingxiError as exc:
            return jsonify(error=str(exc)), 400
        except RequestException:
            return jsonify(error='连接登录验证服务失败，请稍后重试。'), 502
        finally:
            held_lock.release()

    @app.get('/api/automation')
    def automation_switches():
        automation = app.extensions.get('account_automation')
        return jsonify(features=[{'id': key, 'title': title} for key, title in FEATURES.items()],
                       accounts=automation.public(unified.public()) if automation is not None else [])

    @app.post('/api/automation/switch')
    def automation_switch():
        automation = app.extensions.get('account_automation')
        data = request.get_json(silent=True) or {}
        saved = unified.get_id(data.get('id'))
        feature, enabled = data.get('feature'), data.get('enabled')
        if saved is None:
            return jsonify(error='账号已退出，请刷新账号列表。'), 404
        if feature not in FEATURES or not isinstance(enabled, bool):
            return jsonify(error='请指定要切换的定时任务和开关状态。'), 400
        if automation is None:
            return jsonify(error='本机没有可用的定时任务配置，请重启工作台。'), 503
        automation.switch(feature, saved.id, enabled)
        return jsonify(message=FEATURES[feature] + ('自动任务已开启' if enabled else '自动任务已关闭，仅手动可用'),
                       account=automation.public([saved.public()])[0])

    @app.post('/api/logins/rename')
    def rename_login():
        if unified.load_error:
            raise LoginStorageError(unified.load_error)
        data = request.get_json(silent=True) or {}
        saved = unified.get_id(data.get('id'))
        name = data.get('name', '')
        if saved is None or not isinstance(name, str) or len(name.strip()) > 40:
            return jsonify(error='请选择账号，备注最多 40 个字。'), 400
        with unified.lock:
            saved.name = name.strip()
            unified.save()
        return jsonify(account=saved.public())

    @app.post('/api/logins/check')
    def check_login():
        data = request.get_json(silent=True) or {}
        saved = unified.get_id(data.get('id'))
        if saved is None:
            return jsonify(error='账号已退出，请重新登录。'), 400
        try:
            if not features.enabled('lingxi'):
                coordinator.refresh_app_credentials(saved, force=True)
            coordinator.ensure_token(saved, refresh=True)
            coordinator.restore_activity_sessions(saved)
            return jsonify(account=saved.public(), message='登录态有效，关联活动会话已恢复')
        except (LingxiError, AppLoginError) as exc:
            return jsonify(error=str(exc)), 400
        except RequestException:
            return jsonify(error='连接验证服务失败，请稍后重试。'), 502
        except ActivityError as exc:
            return jsonify(error=str(exc)), exc.status

    @app.post('/api/logins/logout')
    def logout_managed_login():
        if unified.load_error:
            raise LoginStorageError(unified.load_error)
        data = request.get_json(silent=True) or {}
        saved = unified.get_id(data.get('id'))
        if saved is None:
            return jsonify(error='账号已退出。'), 400
        try:
            coordinator.forget_app_login(saved.phone)
        except ActivityError as exc:
            return jsonify(error=str(exc), code=exc.code), exc.status
        return jsonify(accounts=unified.public())

    @app.post('/api/logout')
    def logout():
        current = coordinator.account()
        if current.lock.locked():
            return jsonify(error='请先停止接收当前回复。'), 409
        if current.app_phone:
            if unified.load_error:
                raise LoginStorageError(unified.load_error)
            try:
                coordinator.forget_app_login(current.app_phone)
            except ActivityError as exc:
                return jsonify(error=str(exc), code=exc.code), exc.status
        current.clear()
        coordinator.clear_login_flow(session['sid'])
        return jsonify(**current.status())
