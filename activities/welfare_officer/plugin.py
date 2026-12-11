"""灵犀福利官活动插件：查询本周打卡并领取 3/5/7 档话费券。"""
from flask import Blueprint, jsonify, request

from workspace.ui_assets import render_ui_page

from .client import WelfareOfficerError
from .scheduler import SCOPE, WelfareOfficerScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage, automation=None):
        self.deleted = False
        self.scheduler = WelfareOfficerScheduler(credentials, accounts, storage=storage,
                                                 automation=automation)

    def metadata(self):
        return {'active': not self.deleted, 'ended': False,
                'server_time': self.scheduler.now().isoformat()}

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def register(app, credentials, accounts, storage):
    controller = Controller(credentials, accounts, storage,
                            automation=app.extensions.get('account_automation'))
    blueprint = Blueprint('welfare_officer', __name__, template_folder='templates',
                          static_folder='static', static_url_path='/activities/welfare-officer/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise WelfareOfficerError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(WelfareOfficerError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/welfare-officer')
    def page():
        return render_ui_page('welfare-officer', 'welfare_officer.html',
                              title='灵犀福利官 · 本地工具台', workspace='welfare-officer',
                              feature='welfare-officer')

    @blueprint.get('/api/welfare-officer/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/welfare-officer/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/welfare-officer/run')
    def run():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise WelfareOfficerError('请选择要执行的账号。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(payload['id'], manual=True))

    app.register_blueprint(blueprint)
    return controller
