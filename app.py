from __future__ import annotations

from pathlib import Path
import secrets

from flask import Flask

import activities
from features.checkin.routes import register_checkin
from features.coupons.routes import register_coupons
from features.information import register_information
from features.lingxi.client import chat, exchange_cookie, verify_token
from features.lingxi.routes import register_lingxi
from features.member_benefits.service import register_member_benefits
from features.mobile_rights import register_mobile_rights
from features.monthly_coupon.routes import register_monthly_coupon
from features.net_age.service import register_net_age
from features.star_day.routes import register_star_day
from workspace.account_automation import AccountAutomation
from runtime_paths import DATA_DIR, RECHARGE_DATA_DIR, prepare_runtime_data
from workspace.access_security import AccessGate, register_access
from workspace.account_routes import register_account_routes
from workspace.accounts.credentials import CredentialCache
from workspace.accounts.login import AppLoginSession
from workspace.accounts.pool import SessionMaintenance, UnifiedLogins
from workspace.accounts.storage import DatabaseLoginStorage
from workspace.feature_control import FeatureControl
from workspace.feature_runtime import create_regular_executor, regular_executor_scope
from workspace.navigation_status import register_navigation_status
from workspace.network_access import register_network
from workspace.platform_manager import PlatformManager
from workspace.recharge_bridge import register_recharge_bridge
from workspace.security_middleware import register_security_middleware
from workspace.session_coordinator import AuthRuntimeBindings, WorkspaceSessionCoordinator
from workspace.sms_forwarder import SmsForwarderManager
from workspace.sms_forwarder_routes import register_sms_forwarder
from workspace.ui_assets import install_ui_assets
from workspace.update_checker import register_updates


def create_app(*, enable_recharge=False, recharge_manager=None, recharge_scheduler=None, database_path=None, recharge_data_dir=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_bytes(32),
        MAX_CONTENT_LENGTH=64 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Strict',
    )

    # Stage 1: Core infrastructure and request security hooks (FeatureControl gate -> UI assets -> CSRF/Origin/CSP).
    database = DatabaseLoginStorage(database_path) if database_path is not None else None
    app.extensions['database'] = database
    regular_executor = create_regular_executor()
    app.extensions['regular_executor'] = regular_executor
    features = FeatureControl(app, database)
    access_security = register_access(app, database)
    network = register_network(app, database)
    register_updates(app, database)
    install_ui_assets(app)
    credential_cache = CredentialCache(database)
    app.extensions['credential_cache'] = credential_cache
    unified = UnifiedLogins(database)
    register_security_middleware(app)
    sms_manager = SmsForwarderManager(Path(database_path).resolve().parent) if database_path is not None else None
    register_sms_forwarder(app, storage=sms_manager)

    # Stage 2: Session coordinator (with test-patchable runtime bindings) and shared account routes.
    bindings = AuthRuntimeBindings(
        app_login_session_cls=lambda: AppLoginSession,
        exchange_cookie=lambda *args, **kwargs: exchange_cookie(*args, **kwargs),
        verify_token=lambda *args, **kwargs: verify_token(*args, **kwargs),
        chat=lambda *args, **kwargs: chat(*args, **kwargs),
    )
    coordinator = WorkspaceSessionCoordinator(app, unified, features, database, credential_cache, bindings=bindings)
    register_account_routes(app, coordinator)

    # Stage 3: Domain registrations, mounted recharge sub-app, and platform plugin manager.
    coupon_uses = register_coupons(app, coordinator, database=database, credential_cache=credential_cache)
    lingxi_scheduler = register_lingxi(app, coordinator, database=database, chat_fn=bindings.chat)
    checkin_scheduler, checkin_beans = register_checkin(
        app, coordinator, database=database, credential_cache=credential_cache, regular_executor=regular_executor,
    )
    monthly_scheduler = register_monthly_coupon(
        app, coordinator, database=database, credential_cache=credential_cache, regular_executor=regular_executor,
    )
    automation = AccountAutomation(database)
    app.extensions['account_automation'] = automation
    star_scheduler = register_star_day(app, coordinator, database=database, automation=automation)

    register_information(
        app, unified.public, unified.credentials,
        recover=coordinator.recover_activity_identity, accept_credentials=coordinator.accept_bill_credentials,
    )
    register_member_benefits(app, unified.credentials, credential_cache, recover=coordinator.recover_activity_identity)
    with regular_executor_scope(regular_executor):
        register_net_age(
            app, lambda login_id: coordinator.activity_credentials(login_id, allow_cached=True),
            unified.public, credential_cache, database, coordinator.recover_activity_identity,
            automation=automation,
        )
    register_mobile_rights(
        app, unified.public, unified.credentials, storage=database, cache=credential_cache,
        recover=coordinator.recover_activity_identity, accept_credentials=coordinator.accept_bill_credentials,
    )

    recharge = (
        register_recharge_bridge(
            app, coordinator, network=network, database=database, database_path=database_path,
            recharge_data_dir=recharge_data_dir, recharge_manager=recharge_manager,
            recharge_scheduler=recharge_scheduler, regular_executor=regular_executor,
        )
        if enable_recharge
        else None
    )

    platforms = PlatformManager(
        app, root_dir=Path(activities.__file__).resolve().parent,
        package_dir=Path(database_path).resolve().parent / 'activity-plugins' if database_path is not None else None,
        storage=database, credentials=coordinator.activity_credentials, accounts=coordinator.accounts_view(),
        features=features, regular_executor=regular_executor,
    )
    app.extensions['platform_manager'] = platforms
    coordinator.register_builtin_domain_hooks(platforms)

    # Stage 4: Scheduler feature gates, navigation issue summary, and background session maintenance.
    features.bind_scheduler('lingxi', lingxi_scheduler, background=('tick',), workers=('_worker', '_send_one', '_run_api_sync'))
    features.bind_scheduler('lingxi', app.extensions['lingxi_batch_runner'], workers=('_run_one',))
    features.bind_scheduler('checkin', checkin_scheduler, background=('tick', 'check_startup', '_enqueue'), workers=('_perform', '_refresh'))
    features.bind_scheduler('checkin', checkin_beans, background=('tick', 'queue'), workers=('_perform_tasks',))
    features.bind_scheduler('monthly-coupon', monthly_scheduler, background=('tick', 'check_startup', '_queue'), workers=('_perform',))
    features.bind_scheduler('star-day', star_scheduler, background=('tick', '_queue'), workers=('_perform', 'calibrate'))
    features.bind_scheduler('net-age', app.extensions['net_age_surprise_scheduler'], background=('tick', 'login_restored'), workers=('_perform',))
    issue_sources = {
        'lingxi': (lingxi_scheduler, 'jobs'),
        'checkin': (checkin_scheduler, 'data'),
        'monthly': (monthly_scheduler, 'data'),
        'star': (star_scheduler, 'data'),
        'coupons': (coupon_uses, 'data'),
        'coupon_reminders': (coupon_uses.reminders, 'data'),
    }
    if recharge is not None:
        features.bind_scheduler('recharge', recharge.extensions['scheduler'], background=('tick', '_sync_automatic'), workers=('_worker', '_run_attempts'))
        issue_sources['recharge'] = (recharge.extensions['scheduler'], 'jobs')
        issue_sources['wed_checkin'] = (recharge.extensions['continuous_checkin'], 'data')
    register_navigation_status(app, unified.public, issue_sources, platforms)
    app.extensions['session_maintenance'] = SessionMaintenance(unified, coordinator.maintain_login)

    # Stage 5: Outermost workspace access gate wrapping both root Flask app and mounted /recharge WSGI app.
    app.wsgi_app = AccessGate(
        app.wsgi_app, access_security, manifest_path_getter=lambda: app.config.get('UI_MANIFEST_PATH'),
    )
    return app


_default_app = None


def get_app():
    global _default_app
    if _default_app is None:
        prepare_runtime_data()
        _default_app = create_app(
            enable_recharge=True,
            database_path=DATA_DIR / 'accounts.sqlite3',
            recharge_data_dir=RECHARGE_DATA_DIR,
        )
    return _default_app


def __getattr__(name):
    if name == 'app':
        return get_app()
    raise AttributeError(f'module {__name__!r} has no attribute {name!r}')


if __name__ == '__main__':
    import signal
    from workspace.lifecycle import start_runtime_services, stop_runtime_services
    from workspace.network_access import create_http_server

    application = get_app()
    server = create_http_server(application)

    def _shutdown_signal(*_):
        server.close()

    for _sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(_sig, _shutdown_signal)
        except (ValueError, OSError):
            pass

    start_runtime_services(application)
    print(f'本地工具台已启动：IPv4 http://127.0.0.1:{server.effective_port}/ · IPv6 http://[::1]:{server.effective_port}/', flush=True)
    try:
        server.run()
    finally:
        stop_runtime_services(application, server=server, label='服务')
