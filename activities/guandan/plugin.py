"""Discoverable, removable 全民掼蛋挑战赛 activity routes."""
from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from features.checkin.client import CheckinClient, CheckinError
from .client import GuandanClient, clean_message
from .scheduler import GuandanScheduler, SCOPE


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    # 本活动复用签到域的共享 APP 会话，不独占任何凭据域。
    cleanup_credential_scopes = ()

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        source = app.extensions.get('checkin_scheduler')

        def account_list():
            if accounts is not None:
                return accounts()
            return source.accounts() if source is not None else []

        def cred_provider(login_id):
            if credentials is not None:
                return credentials(login_id)
            return source.credentials(login_id) if source is not None else None

        def factory(login_id):
            provider = lambda: cred_provider(login_id)
            # 与签到页共用同一套已验证的 APP 登录域、Cookie 与单飞控制。
            auth = (source.client_factory(provider) if source is not None
                    else CheckinClient(provider, credential_cache=self.cache))
            return GuandanClient(
                provider, auth.credential_cache, auth=auth,
                load_route=lambda: self.scheduler.data['route_tags'].get(login_id),
                save_route=lambda state: self.scheduler._change(
                    lambda data: data['route_tags'].__setitem__(login_id, state)),
                after_submit=lambda: None)

        self.scheduler = GuandanScheduler(account_list, factory, storage,
                                          executor=app.extensions.get('regular_executor'))

    def metadata(self):
        return self.scheduler.metadata()

    def busy_login(self, login_id):
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id):
        # 只清本活动自己的记录；共享 APP 会话不属于本活动包，不在这里失效。
        self.scheduler.forget(login_id)

    def stop(self, wait=True):
        self.scheduler.shutdown(wait=wait)


def register(app, credentials, accounts, storage):
    controller = Controller(app, credentials, accounts, storage)
    blueprint = Blueprint('guandan', __name__, template_folder='templates', static_folder='static',
                          static_url_path='/activities/guandan/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CheckinError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CheckinError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.get('/guandan')
    def page():
        return render_ui_page('guandan', 'guandan.html', title='全民掼蛋挑战赛 · 本地工具台',
                             workspace='guandan', feature='')

    @blueprint.get('/api/guandan/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/guandan/settings')
    def settings():
        return jsonify(controller.scheduler.settings(request.get_json(silent=True)))

    @blueprint.post('/api/guandan/run')
    def run():
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or not isinstance(payload.get('id'), str)
                or payload.get('kind') not in ('refresh', 'draw', 'release')):
            raise CheckinError('请选择账号及操作。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.queue(
            payload['id'], payload['kind'],
            component_id=payload.get('component_id'),
            prize_code=payload.get('prize_code'),
            confirmed=payload.get('confirmed') is True))

    app.register_blueprint(blueprint)
    return controller
