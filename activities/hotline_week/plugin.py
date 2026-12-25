"""Discoverable 热线七日礼 activity routes."""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from features.checkin.client import CheckinError
from .client import clean_message
from .scheduler import SCOPE, HotlineWeekScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.scheduler = HotlineWeekScheduler(accounts, credentials, storage, cache=self.cache)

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
    blueprint = Blueprint('hotline_week', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/hotline-week/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CheckinError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CheckinError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.get('/hotline-week')
    def page():
        return render_ui_page('hotline-week', 'hotline_week.html', title='热线七日礼 · 本地工具台',
                             workspace='hotline-week', feature='')

    @blueprint.get('/api/hotline-week/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/hotline-week/run')
    def run():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not isinstance(payload.get('id'), str)
                or payload.get('kind') not in ('check', 'claim')):
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(
            payload['id'], payload['kind'], confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/hotline-week/claim-catpool')
    def claim_catpool():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise CheckinError('请确认领取操作。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.claim_catpool(confirmed=payload.get('confirmed') is True))

    app.register_blueprint(blueprint)
    return controller

