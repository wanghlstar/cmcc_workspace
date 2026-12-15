"""Unified startup and isolated shutdown lifecycle orchestration across CLI, Desktop, and Android."""
from __future__ import annotations

import logging
from typing import Callable, Iterable

START_COMPONENT_KEYS = (
    'update_checker',
    'session_maintenance',
    'lingxi_scheduler',
    'checkin_scheduler',
    'monthly_coupon_scheduler',
    'coupon_auto_scheduler',
    'star_day_scheduler',
    'net_age_surprise_scheduler',
    'platform_manager',
)

SHUTDOWN_COMPONENTS = (
    ('update_checker', 'shutdown'),
    ('session_maintenance', 'stop'),
    ('lingxi_scheduler', 'shutdown'),
    ('lingxi_batch_runner', 'shutdown'),
    ('checkin_scheduler', 'shutdown'),
    ('monthly_coupon_scheduler', 'shutdown'),
    ('coupon_auto_scheduler', 'shutdown'),
    ('star_day_scheduler', 'shutdown'),
    ('net_age_surprise_scheduler', 'shutdown'),
    ('platform_manager', 'shutdown'),
)


def start_runtime_services(app) -> None:
    """Start all registered background services and the mounted recharge scheduler."""
    extensions = app.extensions
    for key in START_COMPONENT_KEYS:
        component = extensions.get(key)
        if component is not None:
            component.start()
    recharge_app = extensions.get('recharge_app')
    if recharge_app is not None:
        scheduler = recharge_app.extensions.get('scheduler')
        if scheduler is not None:
            scheduler.start()


def stop_runtime_services(
    app,
    *,
    server=None,
    extra_steps: Iterable[tuple[str, Callable[[], object]]] = (),
    label: str = '服务',
    logger: logging.Logger | None = None,
) -> None:
    """Shut down background services, regular pool, HTTP server, database, and platform extras.

    Every step executes in exception-isolated order so one failing component never
    prevents regular_executor, server, database, or lock cleanup from running.
    """
    log = logger or logging.getLogger(__name__)
    steps: list[tuple[str, Callable[[], object]]] = []
    if app is not None:
        extensions = app.extensions
        for key, method in SHUTDOWN_COMPONENTS:
            component = extensions.get(key)
            if component is not None:
                steps.append((key, lambda comp=component, attr=method: getattr(comp, attr)()))
        recharge_app = extensions.get('recharge_app')
        if recharge_app is not None:
            recharge_scheduler = recharge_app.extensions.get('scheduler')
            if recharge_scheduler is not None:
                steps.append(('recharge_scheduler', recharge_scheduler.stop))
        regular_executor = extensions.get('regular_executor')
        if regular_executor is not None:
            steps.append((
                'regular_executor',
                lambda pool=regular_executor: pool.shutdown(wait=False, cancel_futures=True),
            ))
    if server is not None:
        steps.append(('server', server.close))
    if app is not None:
        extensions = app.extensions
        database = extensions.get('database') or getattr(extensions.get('unified_logins'), 'storage', None)
        if database is not None:
            steps.append(('database', database.close))
    steps.extend(extra_steps)
    for name, action in steps:
        try:
            action()
        except Exception:
            log.exception('停止%s组件失败：%s', label, name)
