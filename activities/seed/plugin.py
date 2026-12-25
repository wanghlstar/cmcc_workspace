"""AI豆苗养成记活动插件：本地页面完成签到、任务与自动设置。"""
from flask import Blueprint, jsonify, request

from workspace.ui_assets import render_ui_page

from .client import SeedError
from .scheduler import KINDS, SCOPE, SeedScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.scheduler = SeedScheduler(
            credentials, accounts, storage=storage,
            automation=app.extensions.get('account_automation'),
            credential_cache=app.extensions.get('credential_cache'),
        )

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
    blueprint = Blueprint('seed', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/seed/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise SeedError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(SeedError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/seed')
    def page():
        return render_ui_page('seed', 'seed.html', title='AI豆苗养成记 · 本地工具台',
                             workspace='seed', feature='seed')

    @blueprint.get('/api/seed/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/seed/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/seed/run')
    def run():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise SeedError('请选择要执行的账号。', 'INVALID_OPERATION', 400)
        kind = payload.get('kind', 'run')
        if kind not in KINDS:
            raise SeedError('请选择有效的操作。', 'INVALID_OPERATION', 400)
        if kind == 'sign' and payload.get('confirmed') is not True:
            raise SeedError('签到提交会消耗当日机会，请确认后再提交。', 'CONFIRM_REQUIRED', 400)
        return jsonify(controller.scheduler.run(
            payload['id'], manual=True, kind=kind,
            confirmed=payload.get('confirmed') is True))

    app.register_blueprint(blueprint)
    return controller
