"""移动云盘「趣玩AI / 会员宠爱礼」活动插件：复用 cloud_tasks 的同域会话与签名。"""
from __future__ import annotations

from flask import Blueprint, jsonify, render_template, request
from workspace.ui_assets import render_ui_page

from features.checkin.client import CheckinError

from activities.cloud_tasks.activity import CloudActivityClient
from activities.cloud_tasks.common import clean_message

from .client import CloudPlayClient
from .scheduler import SCOPE, CloudPlayScheduler


class Controller:
    # 只清理本活动自己的记录（设备档案与记录同存一个 scope）；cloud:activity 凭据与 cloud_tasks 共用。
    cleanup_storage_keys = (SCOPE,)
    cleanup_storage_prefixes = ()
    cleanup_credential_scopes = ()

    def __init__(self, app, credentials, accounts, storage):
        self.deleted = False
        self.cache = app.extensions.get('credential_cache')
        self.recover = app.extensions.get('app_identity_recover')
        checkin_source = app.extensions.get('checkin_scheduler')

        def account_list():
            if accounts is not None:
                return accounts()
            return checkin_source.accounts() if checkin_source is not None else []

        def cred_provider(login_id: str):
            if credentials is not None:
                return credentials(login_id)
            return checkin_source.credentials(login_id) if checkin_source is not None else None

        def client_factory(login_id: str) -> CloudPlayClient:
            # 借用 cloud_tasks 的 CloudActivityClient：同一 cloud:activity 凭据域、同一签名与请求头，
            # 不重复 thirdlogin、不重复换票。会员宠爱礼提交所需的数美 deviceId 由调度层按账号
            # 生成并复用（见 CloudPlayScheduler._device），提交前通过 set_device 注入。
            return CloudPlayClient(CloudActivityClient(
                lambda: cred_provider(login_id),
                self.cache,
                recover=self.recover,
            ))

        self.scheduler = CloudPlayScheduler(
            account_list, cred_provider, storage, cache=self.cache, client_factory=client_factory,
        )

    def metadata(self) -> dict:
        return self.scheduler.metadata()

    def busy_login(self, login_id: str) -> bool:
        return self.scheduler.busy_login(login_id)

    def forget(self, login_id: str) -> None:
        self.scheduler.forget(login_id)

    def stop(self, wait: bool = True) -> None:
        self.scheduler.shutdown(wait=wait)


def _payload() -> dict:
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise CheckinError('请求格式不正确。', 'INVALID_OPERATION', 400)
    return payload


def register(app, credentials, accounts, storage):
    controller = Controller(app, credentials, accounts, storage)
    blueprint = Blueprint(
        'cloud_play',
        __name__,
        template_folder='templates',
        static_folder='static',
        static_url_path='/activities/cloud-play/static',
    )

    @blueprint.before_request
    def available():
        if controller.deleted:
            raise CheckinError('该活动已移除。', 'PLATFORM_DELETED', 410)

    @blueprint.errorhandler(CheckinError)
    def error_handler(error):
        return jsonify(error=clean_message(error), code=error.code), error.status

    @blueprint.get('/cloud-play')
    def page():
        return render_ui_page('cloud-play', 'cloud_play.html', title='移动云盘·趣玩AI与会员宠爱礼 · 本地工具台',
                             workspace='cloud-play', feature='')

    @blueprint.get('/api/cloud-play/status')
    def status():
        return jsonify(controller.scheduler.status())

    @blueprint.post('/api/cloud-play/query')
    def query():
        payload = _payload()
        return jsonify(controller.scheduler.query(payload.get('id'), payload.get('target')))

    @blueprint.post('/api/cloud-play/submit')
    def submit():
        payload = _payload()
        return jsonify(controller.scheduler.submit(
            payload.get('id'), payload.get('action'),
            prize_id=payload.get('prize_id'), confirmed=payload.get('confirmed') is True,
            sms_code=payload.get('sms_code'), sms_seq=payload.get('sms_seq'),
            order_id=payload.get('order_id'),
        ))

    @blueprint.post('/api/cloud-play/precheck')
    def precheck():
        payload = _payload()
        return jsonify(controller.scheduler.precheck(
            payload.get('id'), payload.get('prize_id'), confirmed=payload.get('confirmed') is True,
        ))

    @blueprint.post('/api/cloud-play/sms')
    def sms():
        payload = _payload()
        return jsonify(controller.scheduler.send_sms(
            payload.get('id'), payload.get('prize_id'), confirmed=payload.get('confirmed') is True,
        ))

    @blueprint.post('/api/cloud-play/clear-pending')
    def clear_pending():
        payload = _payload()
        return jsonify(controller.scheduler.clear_pending(
            payload.get('id'), payload.get('action'), confirmed=payload.get('confirmed') is True,
        ))

    app.register_blueprint(blueprint)
    return controller
