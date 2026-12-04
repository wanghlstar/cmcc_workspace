"""追剧领福利活动插件：本地页面完成打卡、视频任务与周日抽奖。"""
from flask import Blueprint, jsonify, request

from workspace.ui_assets import render_ui_page

from .client import CmliveError
from .scheduler import SCOPE, CmliveScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage, automation=None):
        self.deleted = False
        self.scheduler = CmliveScheduler(credentials, accounts, storage=storage, automation=automation)

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def register(app, credentials, accounts, storage):
    controller = Controller(credentials, accounts, storage,
                            automation=app.extensions.get('account_automation'))
    blueprint = Blueprint('cmlive', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/cmlive/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CmliveError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CmliveError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/cmlive')
    def page():
        return render_ui_page('cmlive', 'cmlive.html', title='追剧领福利 · 本地工具台',
                             workspace='cmlive', feature='cmlive')

    @blueprint.get('/api/cmlive/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/cmlive/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/cmlive/run')
    def run():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise CmliveError('请选择要执行的账号。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(payload['id'], manual=True))

    app.register_blueprint(blueprint)
    return controller
