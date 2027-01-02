"""SmsForwarder webhook 与登录后管理 API 的路由注册。

webhook 路径随配置变化，因此通过 before_request 动态匹配，不写入固定 url_map；
管理 API 位于 /api/sms-forwarder/*，沿用工具台现有的登录、CSRF 与访问门。
"""
from __future__ import annotations

from urllib.parse import parse_qsl

from flask import jsonify, request
from werkzeug.exceptions import MethodNotAllowed, NotFound

from workspace.sms_forwarder import (
    DEFAULT_PATH,
    SmsForwarderError,
    SmsForwarderManager,
    SmsForwarderStore,
    open_default,
    set_default_manager,
    validate_path,
)

API_PREFIX = '/api/sms-forwarder'


def _extract_fields():
    """从 GET query、POST JSON 或 form-urlencoded 中提取字段字典。"""
    if request.method in ('GET', 'HEAD'):
        return dict(request.args), ''
    if request.is_json:
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return None, 'JSON 请求体必须是对象。'
        return payload, ''
    if request.form:
        return request.form.to_dict(flat=True), ''
    raw = request.get_data(cache=True, as_text=True)
    if raw:
        parsed = dict(parse_qsl(raw, keep_blank_values=True))
        if parsed:
            return parsed, ''
    return {}, ''


def _webhook_response(manager):
    fields, error = _extract_fields()
    if error:
        return jsonify(ok=False, error=error), 400
    status, payload = manager.process_webhook(fields, source=request.method)
    return jsonify(payload), status


def _path_conflicts(app, path):
    """候选路径是否已被工具台其它路由占用。"""
    adapter = app.url_map.bind('localhost')
    try:
        adapter.match(path, method='GET')
        return True
    except MethodNotAllowed:
        return True
    except NotFound:
        return False


def register_sms_forwarder(app, storage=None):
    """注册 webhook 与 /api/sms-forwarder/* 管理接口，manager 挂到 app.extensions。"""
    if storage is None:
        # 与 sms_pool.open_default() 共用同一进程级实例，配置更新即时可见
        manager = open_default()
    elif isinstance(storage, SmsForwarderManager):
        manager = storage
    elif isinstance(storage, SmsForwarderStore):
        manager = SmsForwarderManager(storage.data_dir, now=storage.now)
    else:
        raise TypeError('storage 必须是 SmsForwarderManager 或 SmsForwarderStore 实例。')
    app.extensions['sms_forwarder'] = manager
    set_default_manager(manager)

    @app.before_request
    def sms_forwarder_webhook():
        # SmsForwarder 的「发送方式」除了 POST/GET 也支持 PUT/PATCH，统一按 webhook 处理。
        if request.method not in ('GET', 'HEAD', 'POST', 'PUT', 'PATCH'):
            return None
        # 已被其它真实路由匹配的请求不拦截；webhook 路径不在 url_map 中，匹配失败时 url_rule 为 None
        if request.url_rule is not None:
            return None
        if not manager.is_webhook_path(request.path):
            return None
        return _webhook_response(manager)

    @app.get(f'{API_PREFIX}/settings')
    def sms_forwarder_settings():
        return jsonify(
            settings=manager.get_config(),
            stats=manager.stats(),
            default_path=DEFAULT_PATH,
        )

    @app.put(f'{API_PREFIX}/settings')
    def sms_forwarder_update_settings():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            return jsonify(error='请使用 JSON 对象。'), 400
        if 'path' in payload:
            try:
                candidate = validate_path(payload['path'])
            except SmsForwarderError as error:
                return jsonify(error=str(error), code=error.code), error.status
            if candidate != manager.webhook_path and _path_conflicts(app, candidate):
                return jsonify(error='Webhook 路径与工具台现有路由冲突。'), 400
        try:
            settings = manager.update_config(payload)
        except SmsForwarderError as error:
            return jsonify(error=str(error), code=error.code), error.status
        return jsonify(
            settings=settings,
            stats=manager.stats(),
            message='短信转发设置已保存。',
        )

    @app.get(f'{API_PREFIX}/messages')
    def sms_forwarder_messages():
        phone = request.args.get('phone')
        since_raw = request.args.get('since')
        limit_raw = request.args.get('limit', '50')
        try:
            limit = int(limit_raw)
        except (TypeError, ValueError):
            return jsonify(error='limit 必须是整数。'), 400
        since_epoch = None
        if since_raw not in (None, ''):
            try:
                since_epoch = float(since_raw)
            except ValueError:
                return jsonify(error='since 必须是 epoch 秒。'), 400
        messages = manager.recent(phone=phone, since_epoch=since_epoch, limit=limit)
        return jsonify(
            messages=messages,
            count=len(messages),
            stats=manager.stats(),
        )

    @app.post(f'{API_PREFIX}/test')
    def sms_forwarder_test():
        payload = request.get_json(silent=True)
        if payload is None:
            payload = {}
        if not isinstance(payload, dict):
            return jsonify(error='请使用 JSON 对象。'), 400
        status, result = manager.self_test(payload.get('phone'), payload.get('text'))
        body = dict(result)
        if status != 200:
            body.setdefault('error', '测试短信写入失败。')
        return jsonify(body), status

    return manager
