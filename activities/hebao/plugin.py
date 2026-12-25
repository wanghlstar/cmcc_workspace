"""和包活动路由（和包是独立凭据域，未授权时页面如实标注“未接通”）。"""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from activities.hebao.client import AUTHORIZATION_MISSING, HebaoError, clean_message
from activities.hebao.scheduler import SCOPE, HebaoScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = (SCOPE,)

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.scheduler = HebaoScheduler(accounts, credentials, storage)

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.stop(wait=wait)


def register(app, credentials, accounts, storage):
    controller = Controller(app, credentials, accounts, storage)
    blueprint = Blueprint('hebao', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/hebao/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise HebaoError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(HebaoError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.get('/hebao')
    def page():
        return render_ui_page(
            'hebao', 'hebao.html', title='和包活动 · 本地工具台', workspace='hebao', feature='',
            legacy_context={'authorization_missing': AUTHORIZATION_MISSING},
        )

    @blueprint.get('/api/hebao/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/hebao/run')
    def run():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not isinstance(payload.get('id'), str)
                or payload.get('action') not in controller.scheduler.metadata()['actions']):
            raise HebaoError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(
            payload['id'], payload['action'], confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/hebao/authorization')
    def authorization():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise HebaoError('请选择账号。', 'INVALID_OPERATION', 400)
        controller.scheduler.save_authorization(payload['id'], payload.get('cookie'),
                                                payload.get('sso_token'), payload.get('login_jrn'))
        return jsonify({'status': 'ok', 'message': '和包授权已保存；提交类操作仍需逐次确认。'})

    app.register_blueprint(blueprint)
    return controller
