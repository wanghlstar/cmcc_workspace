"""Discoverable 咪咕视频「冰雪绽FUN」activity routes."""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from features.checkin.client import CheckinError
from .client import clean_message
from .scheduler import KINDS, SCOPE, MiguVideoScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.scheduler = MiguVideoScheduler(accounts, credentials, storage, cache=self.cache)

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
    blueprint = Blueprint('migu_video', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/migu-video/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CheckinError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CheckinError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.get('/migu-video')
    def page():
        return render_ui_page('migu-video', 'migu_video.html', title='咪咕视频冰雪绽FUN · 本地工具台',
                             workspace='migu-video', feature='')

    @blueprint.get('/api/migu-video/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/migu-video/run')
    def run():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not isinstance(payload.get('id'), str)
                or payload.get('kind') not in KINDS):
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(
            payload['id'], payload['kind'], confirmed=payload.get('confirmed') is True))

    app.register_blueprint(blueprint)
    return controller
