"""Checkin, AI beans, partner logins, and team awards domain assembly and HTTP routes."""
from __future__ import annotations

from flask import jsonify, request

from features.checkin.baidu_map import CheckinBaiduMap
from features.checkin.beans import CheckinBeans, query_error_is_task_scoped
from features.checkin.cainiao import CheckinCainiao
from features.checkin.client import CheckinClient, CheckinError
from features.checkin.cloud import CheckinCloud
from features.checkin.migu import CheckinMigu
from features.checkin.partner_logins import register_partner_logins
from features.checkin.scheduler import CheckinScheduler, CheckinTaskError
from features.checkin.taobao import CheckinTaobao
from features.checkin.teams import CheckinTeams
from features.checkin.video import CheckinVideo
from features.information.bills import BillError
from features.information.services import ServicesError
from features.information.usage import UsageError
from workspace.ui_assets import render_ui_page


def register_checkin(app, coordinator, *, database, credential_cache, regular_executor):
    """Assemble CheckinScheduler (dedicated grabbing pool), CheckinBeans (shared pool), and routes."""
    unified = coordinator.unified

    def checkin_credentials(login_id):
        with unified.lock:
            saved = unified.get_id(login_id)
            if saved is None:
                raise CheckinError('共享账号需要重新登录，请在账号管理填写验证码。', 'APP_LOGIN_REQUIRED', 401)
            snapshot = {**unified.credentials(login_id), 'id': login_id, 'primary_status': saved.status}
            if saved.status == 'login_required' and credential_cache.load('qwhdmark:1021122301', snapshot) is None:
                raise CheckinError('APP 及签到活动均需要恢复登录，请在账号管理验证。', 'APP_LOGIN_REQUIRED', 401)
            return snapshot

    def _checkin_accounts():
        result = unified.public()
        for item in result:
            if item['status'] == 'login_required':
                snapshot = unified.credentials(item['id'])
                if snapshot is not None and credential_cache.load('qwhdmark:1021122301', {**snapshot, 'id': item['id']}) is not None:
                    item.update(status='active', activity_session_valid=True, app_login_required=True)
        return result

    checkin_accounts = coordinator.accounts_view(_checkin_accounts)
    checkin_scheduler = CheckinScheduler(
        checkin_credentials,
        checkin_accounts,
        storage=database,
        client_factory=lambda provider: CheckinClient(provider, credential_cache=credential_cache),
    )
    app.extensions['checkin_scheduler'] = checkin_scheduler

    def bean_query(login_id, kind):
        try:
            if kind == 'usage':
                return app.extensions['usage_queries'].query(login_id)
            if kind == 'overview':
                app.extensions['usage_queries'].query(login_id)
                app.extensions['services_queries'].query(login_id)
            queries = app.extensions['bill_queries']
            result = queries.query(login_id, queries.months()[0])
            if kind == 'balance' and result['balance'] is None:
                raise CheckinError('未查到真实余额，未提交任务完成记录。', 'BALANCE_QUERY_FAILED',
                                   task_scoped=True)
            return result
        except (BillError, UsageError, ServicesError) as error:
            # 官方对这一项查询给了明确的业务级拒绝（retCode 原样透传、响应格式异常等）
            # 只影响当前子任务：标成 task_scoped，让豆任务记进 deferred 后继续跑其余项，
            # 而不是整号提前收工。限流、网络类不标，保留整号退避与重试。
            raise CheckinError(str(error), error.code, error.status,
                               task_scoped=query_error_is_task_scoped(error.code)) from error

    checkin_beans = CheckinBeans(
        checkin_scheduler,
        database,
        query=bean_query,
        video_factory=lambda login_id: CheckinVideo(
            lambda: checkin_credentials(login_id),
            credential_cache,
            recover=lambda snapshot: app.extensions['app_identity_recover'](snapshot),
        ),
        cloud_factory=lambda login_id: CheckinCloud(
            lambda: checkin_credentials(login_id),
            credential_cache,
            recover=lambda snapshot: app.extensions['app_identity_recover'](snapshot),
        ),
        migu_factory=lambda login_id: CheckinMigu(lambda: checkin_credentials(login_id), credential_cache),
        baidu_map_factory=lambda login_id: CheckinBaiduMap(lambda: checkin_credentials(login_id), credential_cache),
        taobao_factory=lambda login_id: CheckinTaobao(lambda: checkin_credentials(login_id), credential_cache),
        cainiao_factory=lambda login_id: CheckinCainiao(lambda: checkin_credentials(login_id), credential_cache),
        executor=regular_executor,
    )
    checkin_scheduler.beans = checkin_beans
    app.extensions['checkin_beans'] = checkin_beans

    register_partner_logins(app, unified.public, unified.credentials, credential_cache, checkin_beans)
    checkin_teams = CheckinTeams(checkin_scheduler)
    checkin_scheduler.team_awards = checkin_teams
    app.extensions['checkin_teams'] = checkin_teams

    coordinator.register_logout_busy(
        lambda login_id: checkin_scheduler.busy_login(login_id),
        '该账号正在签到或领取，请完成后退出。',
    )
    coordinator.register_logout_busy(
        lambda login_id: checkin_beans.busy_login(login_id),
        '该账号正在执行 AI 豆任务，请完成后退出。',
    )
    coordinator.register_logout_cleaner(
        lambda login_id, _phone: app.extensions['partner_logins'].forget(login_id)
        if 'partner_logins' in app.extensions
        else None
    )
    coordinator.register_logout_cleaner(lambda login_id, _phone: checkin_scheduler.forget(login_id))
    coordinator.register_logout_cleaner(lambda login_id, phone: checkin_beans.forget(login_id, phone=phone))
    coordinator.register_maintain_busy(lambda login_id: checkin_scheduler.busy_login(login_id))

    @app.get('/checkin')
    def checkin_page():
        return render_ui_page(
            'checkin',
            'checkin.html',
            title='签到有礼 · 本地工具台',
            workspace='checkin',
            feature='checkin',
            page_context={'partnerLoginsEnabled': bool(app.config.get('PARTNER_LOGINS_ENABLED'))},
        )

    @app.errorhandler(CheckinTaskError)
    def checkin_task_error(error):
        return jsonify(error=str(error)), error.status

    @app.get('/api/checkin/status')
    def checkin_status():
        if login_id := request.args.get('login_id'):
            checkin_scheduler.refresh_account(login_id)
        return jsonify(**checkin_scheduler.status(), team_awards=checkin_teams.award_status())

    @app.route('/api/checkin/beans', methods=['GET', 'POST'])
    def checkin_bean_rewards():
        if request.method == 'GET':
            login_id, kind, item_id, cost = request.args.get('login_id'), None, None, None
        else:
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify(error='请提供要操作的任务或奖品。'), 400
            login_id, kind = payload.get('login_id'), payload.get('kind')
            item_id, cost = payload.get('item_id'), payload.get('cost')
            if (
                kind not in ('claim', 'redeem')
                or not isinstance(item_id, str)
                or not item_id
                or kind == 'redeem' and not isinstance(cost, str)
            ):
                return jsonify(error='请选择并确认要操作的任务或奖品。'), 400
        if not isinstance(login_id, str) or not login_id:
            return jsonify(error='请选择共享账号。'), 400
        try:
            return jsonify(checkin_beans.run(login_id, kind=kind, item_id=item_id, cost=cost))
        except CheckinError as error:
            return jsonify(error=str(error), code=error.code, uncertain=error.uncertain), error.status

    @app.route('/api/checkin/beans/settings', methods=['GET', 'POST'])
    def checkin_bean_settings():
        if request.method == 'GET':
            return jsonify(checkin_beans.settings())
        try:
            return jsonify(checkin_beans.update_settings(request.get_json(silent=True)))
        except CheckinError as error:
            return jsonify(error=str(error), code=error.code), error.status

    @app.post('/api/checkin/teams/awards')
    def checkin_team_awards():
        return jsonify(queued=checkin_teams.queue_awards(immediate=True))

    @app.route('/api/checkin/beans/tasks', methods=['GET', 'POST'])
    def checkin_bean_tasks():
        if request.method == 'POST':
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict):
                return jsonify(error='请提供有效的任务执行参数。'), 400
            login_id = payload.get('login_id')
            if login_id is not None and (not isinstance(login_id, str) or unified.get_id(login_id) is None):
                return jsonify(error='请选择有效共享账号。'), 400
            return jsonify(queued=checkin_beans.queue(login_id))
        return jsonify(checkin_beans.task_status())

    @app.post('/api/checkin/teams/preview')
    def preview_checkin_teams():
        return jsonify(checkin_teams.preview())

    @app.post('/api/checkin/teams/join')
    def join_checkin_teams():
        return jsonify(checkin_teams.apply(request.get_json().get('plan_id')))

    @app.post('/api/checkin/settings')
    def save_checkin_settings():
        return jsonify(checkin_scheduler.update_settings(request.get_json()))

    @app.post('/api/checkin/tasks/save')
    def save_checkin_tasks():
        return jsonify(message=checkin_scheduler.save(request.get_json()))

    @app.post('/api/checkin/tasks/stop')
    def stop_checkin_tasks():
        checkin_scheduler.stop(request.get_json().get('ids'))
        return jsonify(message='已停止所选任务，已发出的请求会保留结果')

    @app.post('/api/checkin/run')
    def run_checkin():
        data = request.get_json()
        if data.get('kind') != 'signin':
            return jsonify(error='此入口仅执行每日签到。'), 400
        return jsonify(message=checkin_scheduler.run(data.get('login_ids')))

    @app.post('/api/checkin/awards')
    def claim_checkin_awards():
        data = request.get_json(silent=True) or {}
        return jsonify(message=checkin_scheduler.claim_awards(data.get('login_ids')))

    return checkin_scheduler, checkin_beans
