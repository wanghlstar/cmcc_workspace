"""咪咕悦看随行活动路由。"""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from workspace.accounts.storage import LoginStorageError

from .client import CmreadError, clean_message
from .scheduler import KINDS, SCOPE, SESSION_SCOPE, CmreadScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = (SESSION_SCOPE,)

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.scheduler = CmreadScheduler(accounts, credentials, storage, cache=self.cache)

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def register(app, credentials, accounts, storage):
    controller = Controller(app, credentials, accounts, storage)
    blueprint = Blueprint('cmread_yuekan', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/cmread-yuekan/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CmreadError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CmreadError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.errorhandler(LoginStorageError)
    def storage_error_handler(error):
        return jsonify(error=clean_message(error), code='STORAGE_ERROR'), 500

    @blueprint.get('/cmread-yuekan')
    def page():
        return render_ui_page('cmread-yuekan', 'cmread_yuekan.html', title='咪咕悦看随行 · 本地工具台',
                             workspace='cmread-yuekan', feature='')

    @blueprint.get('/api/cmread-yuekan/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/cmread-yuekan/run')
    def run():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not isinstance(payload.get('id'), str)
                or payload.get('kind') not in KINDS):
            raise CmreadError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        plugin = payload.get('plugin')
        if plugin is not None and not isinstance(plugin, str):
            raise CmreadError('请选择有效的活动。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(
            payload['id'], payload['kind'], plugin=plugin,
            confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/cmread-yuekan/settings')
    def settings():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise CmreadError('请提交有效的设置。', 'INVALID_OPERATION', 400)
        enabled, time_text = payload.get('enabled'), payload.get('time')
        if enabled is not None and not isinstance(enabled, bool):
            raise CmreadError('自动任务开关必须是布尔值。', 'INVALID_OPERATION', 400)
        if time_text is not None and not isinstance(time_text, str):
            raise CmreadError('自动任务时间必须是 HH:MM。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.set_settings(enabled=enabled, time_text=time_text))

    app.register_blueprint(blueprint)
    return controller
