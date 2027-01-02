"""Discoverable 2026 年度通信人设（act-bill26）activity routes."""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from .client import Bill26Error, clean_message
from .scheduler import SCOPE, Bill26Scheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.scheduler = Bill26Scheduler(accounts, credentials, storage, cache=self.cache)

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def _payload():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise Bill26Error('请求格式无效。', 'INVALID_OPERATION', 400)
    return payload


def _login_id(payload):
    login_id = payload.get('id')
    if not isinstance(login_id, str) or not login_id:
        raise Bill26Error('请选择账号。', 'INVALID_OPERATION', 400)
    return login_id


def register(app, credentials, accounts, storage):
    controller = Controller(app, credentials, accounts, storage)
    blueprint = Blueprint('bill26', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/bill26/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise Bill26Error('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(Bill26Error)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.get('/bill26')
    def page():
        return render_ui_page('bill26', 'bill26.html', title='年度通信人设 · 本地工具台',
                             workspace='bill26', feature='')

    @blueprint.get('/api/bill26/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/bill26/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(_payload()))

    @blueprint.post('/api/bill26/authorize')
    def authorize():
        payload = _payload()
        return jsonify(controller.scheduler.authorize(_login_id(payload),
                                                      confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/bill26/refresh')
    def refresh():
        payload = _payload()
        return jsonify(controller.scheduler.refresh(_login_id(payload),
                                                   recheck=payload.get('recheck') is True))

    @blueprint.post('/api/bill26/answer')
    def answer():
        payload = _payload()
        return jsonify(controller.scheduler.answer(
            _login_id(payload), payload.get('qid'), payload.get('answer'),
            confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/bill26/match')
    def match():
        payload = _payload()
        return jsonify(controller.scheduler.match(
            _login_id(payload), payload.get('report_id'), confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/bill26/ack')
    def ack():
        payload = _payload()
        return jsonify(controller.scheduler.ack(
            _login_id(payload), payload.get('event_id'), confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/bill26/draw')
    def draw():
        payload = _payload()
        return jsonify(controller.scheduler.draw(_login_id(payload),
                                                confirmed=payload.get('confirmed') is True))

    @blueprint.post('/api/bill26/clear-pending')
    def clear_pending():
        payload = _payload()
        return jsonify(controller.scheduler.clear_pending(_login_id(payload),
                                                         confirmed=payload.get('confirmed') is True))

    app.register_blueprint(blueprint)
    return controller
