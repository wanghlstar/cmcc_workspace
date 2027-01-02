"""画布抽奖（好运摇一摇 / 新人有好礼）活动路由。"""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from workspace.accounts.storage import LoginStorageError

from .client import CanvasLotteryError, clean_message
from .scheduler import KINDS, SCOPE, CanvasLotteryScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.scheduler = CanvasLotteryScheduler(accounts, credentials, storage, cache=self.cache)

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
    blueprint = Blueprint('canvas_lottery', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/canvas-lottery/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CanvasLotteryError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CanvasLotteryError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.errorhandler(LoginStorageError)
    def storage_error_handler(error):
        return jsonify(error=clean_message(error), code='STORAGE_ERROR'), 500

    @blueprint.get('/canvas-lottery')
    def page():
        return render_ui_page('canvas-lottery', 'canvas_lottery.html', title='画布抽奖 · 本地工具台',
                             workspace='canvas-lottery', feature='')

    @blueprint.get('/api/canvas-lottery/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/canvas-lottery/run')
    def run():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not isinstance(payload.get('id'), str)
                or not isinstance(payload.get('activity'), str)
                or payload.get('kind') not in KINDS):
            raise CanvasLotteryError('请选择该模块支持的活动及操作。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(
            payload['id'], payload['activity'], payload['kind'],
            confirmed=payload.get('confirmed') is True))

    app.register_blueprint(blueprint)
    return controller
