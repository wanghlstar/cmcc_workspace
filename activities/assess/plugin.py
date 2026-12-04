"""评价有礼活动插件：本地页面完成评价、兑换与自动设置。"""
from flask import Blueprint, jsonify, request

from workspace.ui_assets import render_ui_page

from .client import AssessError
from .scheduler import AssessScheduler, SCOPE


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage):
        self.deleted = False
        self.scheduler = AssessScheduler(credentials, accounts, storage=storage)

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
    blueprint = Blueprint('assess', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/assess/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise AssessError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(AssessError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/assess')
    def page():
        return render_ui_page('assess', 'assess.html', title='评价有礼 · 本地工具台',
                             workspace='assess', feature='assess')

    @blueprint.get('/api/assess/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/assess/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/assess/run')
    def run():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise AssessError('请选择要评价的账号。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(payload['id'], manual=True))

    app.register_blueprint(blueprint)
    return controller
