"""Monthly coupon domain assembly, coordinator hooks, and Flask HTTP routes."""
from __future__ import annotations

from flask import jsonify, request

from features.monthly_coupon.auth import MonthlyCouponAuthError, PLATFORM as MONTHLY_PLATFORM
from features.monthly_coupon.client import MonthlyCouponClient
from features.monthly_coupon.scheduler import MonthlyCouponScheduler, MonthlyTaskError
from workspace.ui_assets import render_ui_page


def register_monthly_coupon(app, coordinator, *, database, credential_cache, regular_executor):
    """Assemble MonthlyCouponScheduler, wire coordinator hooks, and register routes."""
    unified = coordinator.unified

    def monthly_credentials(login_id):
        with unified.lock:
            saved = unified.get_id(login_id)
            if saved is None:
                raise MonthlyCouponAuthError('共享账号需要重新登录，请在账号管理填写验证码。', 'APP_LOGIN_REQUIRED', 401)
            snapshot = {**unified.credentials(login_id), 'id': login_id, 'primary_status': saved.status}
            if saved.status == 'login_required' and credential_cache.load(MONTHLY_PLATFORM, snapshot) is None:
                raise MonthlyCouponAuthError('共享账号需要重新登录，请在账号管理填写验证码。', 'APP_LOGIN_REQUIRED', 401)
            return snapshot

    def _monthly_accounts():
        result = unified.public()
        for item in result:
            if item['status'] == 'login_required':
                snapshot = unified.credentials(item['id'])
                if snapshot is not None and credential_cache.load(MONTHLY_PLATFORM, {**snapshot, 'id': item['id']}) is not None:
                    item.update(status='active', activity_session_valid=True, app_login_required=True)
        return result

    monthly_accounts = coordinator.accounts_view(_monthly_accounts)
    monthly_scheduler = MonthlyCouponScheduler(
        monthly_credentials,
        monthly_accounts,
        lambda provider, **kwargs: MonthlyCouponClient(provider, credential_cache=credential_cache, **kwargs),
        storage=database,
        executor=regular_executor,
    )
    app.extensions['monthly_coupon_scheduler'] = monthly_scheduler

    coordinator.register_recover_busy(lambda login_id: monthly_scheduler.busy_login(login_id))
    coordinator.register_logout_busy(
        lambda login_id: monthly_scheduler.busy_login(login_id),
        '该账号正在执行每月话费券，请完成后退出。',
    )
    coordinator.register_logout_cleaner(lambda login_id, _phone: monthly_scheduler.forget(login_id))
    coordinator.register_maintain_busy(lambda login_id: monthly_scheduler.busy_login(login_id))

    @app.get('/monthly-coupon')
    def monthly_coupon_page():
        return render_ui_page(
            'monthly-coupon',
            'monthly_coupon.html',
            title='每月话费券 · 本地工具台',
            workspace='monthly-coupon',
            feature='monthly-coupon',
        )

    @app.errorhandler(MonthlyTaskError)
    @app.errorhandler(MonthlyCouponAuthError)
    def monthly_coupon_error(error):
        return jsonify(error=str(error)), error.status

    @app.get('/api/monthly-coupon/status')
    def monthly_coupon_status():
        return jsonify(monthly_scheduler.status())

    @app.post('/api/monthly-coupon/run')
    def run_monthly_coupon():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error='请求格式应为 JSON 对象。'), 400
        return jsonify(message=monthly_scheduler.run(payload.get('login_ids')))

    @app.post('/api/monthly-coupon/settings')
    def save_monthly_coupon_settings():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error='请求格式应为 JSON 对象。'), 400
        return jsonify(message=monthly_scheduler.settings(payload))

    @app.post('/api/monthly-coupon/page')
    def save_monthly_coupon_page():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error='请求格式应为 JSON 对象。'), 400
        return jsonify(monthly_scheduler.update_page(payload))

    return monthly_scheduler
