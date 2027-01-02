"""灵犀福利官活动插件：自动打卡并按周累计领取话费券。"""
from flask import Blueprint, jsonify, request

from features.lingxi.client import LingxiError, exchange_cookie, verify_token
from workspace.accounts.login import AppCredentialError
from workspace.ui_assets import render_ui_page

from .client import WelfareOfficerError
from .diy import DiyError
from .scheduler import SCOPE, WelfareOfficerScheduler


class Controller:
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, credentials, accounts, storage, automation=None, lingxi_token_provider=None,
                 credential_cache=None):
        self.deleted = False

        def lingxi_token_for(login_id):
            try:
                if lingxi_token_provider is not None:
                    return lingxi_token_provider.ensure(login_id)
                snapshot = credentials(login_id)
                if not isinstance(snapshot, dict) or not isinstance(snapshot.get('cookie'), str):
                    raise WelfareOfficerError('共享 APP 登录不可用，请在账号管理重新登录。',
                                              'APP_LOGIN_REQUIRED', 401)
                token = exchange_cookie(snapshot['cookie'])
                verify_token(token)
                return token
            except (LingxiError, AppCredentialError) as error:
                raise WelfareOfficerError(str(error), 'LINGXI_AUTH_REQUIRED', 401) from error

        self.scheduler = WelfareOfficerScheduler(credentials, accounts, storage=storage,
                                                 automation=automation,
                                                 credential_cache=credential_cache,
                                                 lingxi_token_for=lingxi_token_for)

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
                            automation=app.extensions.get('account_automation'),
                            lingxi_token_provider=app.extensions.get('lingxi_token_provider'),
                            credential_cache=app.extensions.get('credential_cache'))
    blueprint = Blueprint('welfare_officer', __name__, template_folder='templates',
                          static_folder='static', static_url_path='/activities/welfare-officer/static')

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise WelfareOfficerError('该活动已永久移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(WelfareOfficerError)
    @blueprint.errorhandler(DiyError)
    def error_handler(error):
        return jsonify(error=str(error), code=error.code, uncertain=bool(getattr(error, 'uncertain', False))), error.status

    @blueprint.get('/welfare-officer')
    def page():
        return render_ui_page('welfare-officer', 'welfare_officer.html',
                              title='灵犀福利官 · 本地工具台', workspace='welfare-officer',
                              feature='welfare-officer')

    @blueprint.get('/api/welfare-officer/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/welfare-officer/settings')
    def settings():
        return jsonify(controller.scheduler.update_settings(request.get_json(silent=True)))

    @blueprint.post('/api/welfare-officer/run')
    def run():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or not isinstance(payload.get('id'), str):
            raise WelfareOfficerError('请选择要执行的账号。', 'INVALID_OPERATION', 400)
        return jsonify(controller.scheduler.run(payload['id'], manual=True))

    app.register_blueprint(blueprint)
    return controller
