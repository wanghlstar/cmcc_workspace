"""幸运三日签活动插件：自动核对资格并抽奖。"""
from flask import Blueprint, jsonify, request

from workspace.accounts.storage import LoginStorageError
from workspace.ui_assets import render_ui_page

from .client import Coc3Error
from .scheduler import SCOPE, LuckyThreeScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage, credential_cache=None, executor=None):
        self.deleted = False
        self.scheduler = LuckyThreeScheduler(credentials, accounts, storage=storage,
                                       credential_cache=credential_cache, executor=executor)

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
                            credential_cache=app.extensions.get('credential_cache'),
                            executor=app.extensions.get('regular_executor'))
    blueprint = Blueprint('lucky_three', __name__, template_folder='templates',
                          static_folder='static', static_url_path='/activities/lucky-three/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise Coc3Error('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(Coc3Error)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/lucky-three')
    def page():
        return render_ui_page('lucky-three', 'lucky_three.html', title='幸运三日签 · 本地工具台',
                              workspace='lucky-three', feature='lucky-three')

    @blueprint.errorhandler(LoginStorageError)
    def storage_error_handler(error):
        return jsonify(error=str(error), code='STORAGE_ERROR'), 500

    @blueprint.get('/api/lucky-three/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/lucky-three/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/lucky-three/refresh')
    def refresh():
        payload = request.get_json(silent=True)
        login_id = payload.get('id') if isinstance(payload, dict) else None
        if login_id is not None and not isinstance(login_id, str):
            raise Coc3Error('请选择要查询的账号。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.refresh(login_id))

    @blueprint.post('/api/lucky-three/run')
    def run():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise Coc3Error('请选择要执行的账号。', 'INVALID_OPERATION', 400)
        if payload.get('kind', 'run') not in ('run', 'refresh'):
            raise Coc3Error('不支持的操作类型。', 'INVALID_OPERATION', 400)
        if payload.get('kind') == 'refresh':
            return jsonify(controller.scheduler.refresh(payload['id']))
        return jsonify(controller.scheduler.run(payload['id'], manual=True))

    app.register_blueprint(blueprint)
    return controller
