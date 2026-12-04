"""河北移动周三权益日：服务评价官话费券领取。"""
from __future__ import annotations

from flask import Blueprint, jsonify, request

from workspace.ui_assets import render_ui_page

from .client import HeEquityError
from .scheduler import HeEquityScheduler, SCOPE


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage):
        self.deleted = False
        self.scheduler = HeEquityScheduler(storage=storage)

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, phone):
        return self.scheduler.busy_login(phone)

    def forget(self, phone):
        self.scheduler.forget(phone)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def register(app, credentials, accounts, storage):
    controller = Controller(credentials, accounts, storage)
    blueprint = Blueprint('he_equity', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/he-equity/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise HeEquityError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(HeEquityError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code), error.status

    @blueprint.get('/he-equity')
    def page():
        return render_ui_page('he-equity', 'he_equity.html', title='河北周三权益日 · 本地工具台',
                              workspace='he-equity', feature='he-equity')

    @blueprint.get('/api/he-equity/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/he-equity/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/he-equity/accounts')
    def accounts_import():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise HeEquityError('请粘贴河北移动 Cookie。', 'INVALID_ACCOUNTS', 400)
        return jsonify(controller.scheduler.import_accounts(payload.get('text')))

    @blueprint.post('/api/he-equity/accounts/delete')
    def accounts_delete():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('phone'), str):
            raise HeEquityError('请选择要移除的账号。', 'INVALID_ACCOUNTS', 400)
        return jsonify(controller.scheduler.delete_account(payload['phone']))

    @blueprint.post('/api/he-equity/run')
    def run():
        payload = request.get_json(silent=True)
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            raise HeEquityError('请选择要领取的账号。', 'INVALID_OPERATION', 400)
        phone = payload.get('phone')
        if phone is not None and not isinstance(phone, str):
            raise HeEquityError('请选择要领取的账号。', 'INVALID_OPERATION', 400)
        if phone:
            return jsonify(controller.scheduler.run(phone, manual=True))
        return jsonify(controller.scheduler.run_all(manual=True))

    app.register_blueprint(blueprint)
    return controller
