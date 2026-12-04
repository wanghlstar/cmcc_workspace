"""通用活动任务插件：配置活动页、跑 diyTask 与 diyLottery。"""
from flask import Blueprint, jsonify, request

from workspace.ui_assets import render_ui_page

from .client import DiyError
from .scheduler import SCOPE, DiyScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage):
        self.deleted = False
        self.scheduler = DiyScheduler(credentials, accounts, storage=storage)

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def register(app, credentials, accounts, storage):
    controller = Controller(credentials, accounts, storage)
    blueprint = Blueprint('diy', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/diy/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise DiyError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(DiyError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/diy-activity')
    def page():
        return render_ui_page('diy-activity', 'diy.html', title='通用活动任务 · 本地工具台',
                             workspace='diy-activity', feature='diy-activity')

    @blueprint.get('/api/diy/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/diy/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/diy/run')
    def run():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not isinstance(payload.get('id'), str)
                or not isinstance(payload.get('activity'), str)):
            raise DiyError('请选择活动和账号。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(payload['activity'], payload['id'], manual=True))

    app.register_blueprint(blueprint)
    return controller
