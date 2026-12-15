from flask import jsonify, request

from features.coupons._common import CouponUseError
from features.coupons.auto_notify import WeComNotifier
from features.coupons.auto_scheduler import CouponAutoError, CouponAutoScheduler


def register_coupon_auto(app, coordinator, coupon_uses, *, database):
    unified = coordinator.unified

    def usage_query(login_id):
        queries = app.extensions.get('usage_queries')
        if queries is None:
            raise CouponAutoError('余量查询服务未就绪')
        return queries.query(login_id)

    scheduler = CouponAutoScheduler(
        coupon_uses, storage=database, notifier=WeComNotifier(),
        usage_query=usage_query,
    )
    app.extensions['coupon_auto_scheduler'] = scheduler

    @app.errorhandler(CouponAutoError)
    def coupon_auto_error(error):
        return jsonify(error=str(error)), 400

    @app.get('/api/coupons/auto')
    def coupon_auto_snapshot():
        return jsonify(scheduler.snapshot([row['id'] for row in unified.public()]))

    @app.post('/api/coupons/auto/settings')
    def coupon_auto_settings():
        payload = request.get_json()
        login_id = payload.get('login_id', '')
        if unified.get_id(login_id) is None:
            raise CouponUseError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        scheduler.save_settings(login_id, payload)
        return jsonify(scheduler.snapshot([login_id]))

    @app.post('/api/coupons/auto/run')
    def coupon_auto_run():
        payload = request.get_json()
        login_id = payload.get('login_id', '')
        if unified.get_id(login_id) is None:
            raise CouponUseError('请选择共享账号池中的账号。', 'ACCOUNT_NOT_FOUND', 404)
        scheduler.run_now(login_id)
        return jsonify(state='queued')

    @app.post('/api/coupons/auto/wecom')
    def coupon_auto_wecom():
        payload = request.get_json()
        if payload.get('url'):
            scheduler.save_wecom_url(payload['url'])
        if payload.get('test'):
            return jsonify(scheduler.test_wecom())
        return jsonify(scheduler.wecom_config())
