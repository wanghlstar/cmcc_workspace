"""QWHD 好礼活动（qwhdhub 4 个新活动）页面与接口。"""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from features.checkin.client import CheckinError
from .client import ACTIVITIES, clean_message
from .scheduler import SCOPE, QwhdGiftsScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = (SCOPE,)

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.scheduler = QwhdGiftsScheduler(accounts, credentials, storage, cache=self.cache)

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def _payload(required):
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise CheckinError('请求参数无效。', 'INVALID_OPERATION', 400)
    for key in required:
        if not isinstance(payload.get(key), str) or not payload[key]:
            raise CheckinError('请选择账号与活动。', 'INVALID_OPERATION', 400)
    return payload


def register(app, credentials, accounts, storage):
    controller = Controller(app, credentials, accounts, storage)
    blueprint = Blueprint('qwhd_gifts', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/qwhd-gifts/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CheckinError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CheckinError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.get('/qwhd-gifts')
    def page():
        return render_ui_page('qwhd-gifts', 'qwhd_gifts.html', title='QWHD 活动好礼 · 本地工具台',
                             workspace='qwhd-gifts', feature='')

    @blueprint.get('/api/qwhd-gifts/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/qwhd-gifts/run')
    def run():
        payload = _payload(('id', 'activity'))
        if payload.get('kind') not in ('check', 'claim'):
            raise CheckinError('请选择账号、活动及操作。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(
            payload['id'], payload['activity'], payload['kind'],
            confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/qwhd-gifts/sms/send')
    def sms_send():
        payload = _payload(('id', 'activity'))
        if payload['activity'] not in ACTIVITIES:
            raise CheckinError('请选择有效的活动。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.sms_send(
            payload['id'], payload['activity'], confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/qwhd-gifts/sms/verify')
    def sms_verify():
        payload = _payload(('id', 'activity', 'code'))
        return jsonify(controller.scheduler.sms_verify(
            payload['id'], payload['activity'], payload['code']))

    app.register_blueprint(blueprint)
    return controller
