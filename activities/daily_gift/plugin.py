"""日日领好礼活动插件：自动签到、抽奖并显示结果。"""
from flask import Blueprint, jsonify, request

from workspace.ui_assets import render_ui_page

from .client import DailyGiftError
from .scheduler import SCOPE, DailyGiftScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage, automation=None):
        self.deleted = False
        self.scheduler = DailyGiftScheduler(credentials, accounts, storage=storage,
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
    blueprint = Blueprint('daily_gift', __name__, template_folder='templates',
                          static_folder='static', static_url_path='/activities/daily-gift/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise DailyGiftError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(DailyGiftError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/daily-gift')
    def page():
        return render_ui_page('daily-gift', 'daily_gift.html',
                              title='日日领好礼 · 本地工具台', workspace='daily-gift',
                              feature='daily-gift')

    @blueprint.get('/api/daily-gift/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/daily-gift/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/daily-gift/run')
    def run():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise DailyGiftError('请选择要执行的账号。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(payload['id'], manual=True))

    app.register_blueprint(blueprint)
    return controller
