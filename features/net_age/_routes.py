"""Flask routes for China Mobile net-age benefits."""
import re

from flask import jsonify, request

from activities.coc_client import CocError
from .surprise_scheduler import SurpriseScheduler
from ._common import RETRY_GROUPS


def register_net_age(app, credentials, accounts, cache, storage, recover, automation=None):
    from .service import NetAge
    service = NetAge(credentials, accounts, cache, storage, recover)
    app.extensions['net_age'] = service
    surprise_scheduler=SurpriseScheduler(service,accounts,storage,automation=automation)
    app.extensions['net_age_surprise_scheduler']=surprise_scheduler
    app.extensions['net_age_surprise_login_restored']=surprise_scheduler.login_restored

    @app.get('/net-age')
    def net_age_page():
        from workspace.ui_assets import render_ui_page
        return render_ui_page(
            'net-age',
            'net_age.html',
            title='网龄 · 本地工具台',
            workspace='net-age',
            feature='net-age',
        )

    @app.get('/api/net-age/accounts')
    def net_age_accounts():
        rows = service.accounts()
        return jsonify(accounts=rows, available_counts=service.available_counts({account['id'] for account in rows
                       if account['status'] == 'active'}))

    @app.get('/api/net-age/availability')
    def net_age_availability():
        login_id = request.args.get('id')
        if not any(account['id'] == login_id and account['status'] == 'active' for account in service.accounts()):
            return jsonify(error='请选择已登录的共享账号。'), 401
        try:
            return jsonify(count=service.check_availability(login_id))
        except CocError as error:
            return jsonify(error=str(error), code=error.code), error.status

    @app.get('/api/net-age/status')
    def net_age_status():
        login_id = request.args.get('id')
        if not login_id:
            return jsonify(error='请选择共享账号。'), 400
        try:
            with service.account_lock(login_id):
                with service.connected(login_id) as client:
                    return jsonify(service.status(login_id, client))
        except CocError as error:
            return jsonify(error=str(error), code=error.code), error.status

    @app.get('/api/net-age/surprise')
    def net_age_surprise():
        login_id = request.args.get('id')
        if not login_id:
            return jsonify(error='请选择共享账号。'), 400
        try:
            return jsonify(service.surprise_details(login_id))
        except CocError as error:
            return jsonify(error=str(error), code=error.code), error.status

    @app.get('/api/net-age/surprise/auto')
    def net_age_surprise_auto_status():
        return jsonify(surprise_scheduler.status())

    @app.post('/api/net-age/surprise/auto')
    def net_age_surprise_auto_run():
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict) or not isinstance(payload.get('id'),str) or not payload['id']:
            return jsonify(error='请选择账号。'),400
        try:
            return jsonify(surprise_scheduler.run(payload['id']))
        except CocError as error:
            return jsonify(error=str(error),code=error.code),error.status

    @app.get('/api/net-age/diagnostic')
    def net_age_diagnostic():
        login_id = request.args.get('id')
        return jsonify(service.diagnostics.get(login_id) or {})

    @app.post('/api/net-age/claim')
    def net_age_claim():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get('group') not in ('flow', 'member', 'ai', 'birthday') or not all(
                isinstance(payload.get(key), str) and payload[key] for key in ('id', 'choice')):
            return jsonify(error='请选择账号和权益。'), 400
        retry = payload.get('retry', False)
        if type(retry) is not bool or retry and payload['group'] not in RETRY_GROUPS:
            return jsonify(error='请选择可重新准备的权益。'), 400
        probe = payload.get('probe', False)
        if type(probe) is not bool or probe and payload['group'] not in ('flow','member','birthday'):
            return jsonify(error='请选择支持的权益验证模式。'), 400
        try:
            return jsonify(service.begin(payload['id'], payload['group'], payload['choice'], retry=retry, probe=probe))
        except CocError as error:
            service.record_diagnostic(payload['id'], 'prepare', error)
            return jsonify(error=str(error), code=error.code), error.status

    @app.post('/api/net-age/verification/<action>')
    def net_age_verification(action):
        payload = request.get_json(silent=True)
        if (action not in ('challenge', 'slider', 'auto-slider', 'sms', 'submit', 'cancel', 'probe') or not isinstance(payload, dict)
                or not all(isinstance(payload.get(key), str) and payload[key] for key in ('id', 'operation'))):
            return jsonify(error='请选择正在领取的权益。'), 400
        if action == 'slider' and (type(payload.get('position')) is not int or not 0 <= payload['position'] <= 360):
            return jsonify(error='请完成官方滑块验证。'), 400
        if action == 'submit' and not re.fullmatch(r'[0-9]{6}', str(payload.get('code', ''))):
            return jsonify(error='请输入 6 位短信验证码。'), 400
        try:
            return jsonify(service.verification(payload['id'], payload['operation'], action, payload))
        except CocError as error:
            service.record_diagnostic(payload['id'], action, error)
            with service.account_lock(payload['id']):
                operation=service.pending.get(payload['id'])
                active=operation is not None and operation.id==payload['operation']
                if active and error.status==401:
                    service.close_verification(payload['id'])
                    active=False
            return jsonify(error=str(error),code=error.code,trace_id=error.trace_id,
                           operation_active=active),error.status
