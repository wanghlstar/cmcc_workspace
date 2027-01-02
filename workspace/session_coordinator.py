"""Shared APP session coordination, credential rotation, logout cleanup, and maintenance."""
from __future__ import annotations

from dataclasses import dataclass
import logging
import secrets
from threading import Lock, RLock
import time
from types import SimpleNamespace
from typing import Callable

from flask import request, session

from features.lingxi.client import Account, LingxiError, chat as default_chat, exchange_cookie as default_exchange_cookie, verify_token as default_verify_token
from recharge.cmcc import ActivityError, forget_device_state
from workspace.accounts.login import AppCredentialError, AppLoginError, AppLoginSession as DefaultAppLoginSession
from workspace.accounts.storage import LoginStorageError
from workspace.http_transport import RequestException

logger = logging.getLogger(__name__)

# 保活被「业务正忙」挡住的宽限：连续被挡超过这个时间就强行刷新一次。
# 忙标记一旦卡死（挂起的请求、没复位的 writing 标志），账号的 APP 会话就会在
# 无人察觉的情况下自然超时，表现为「登录一会就掉了」。
MAINTAIN_BUSY_GRACE_SECONDS = 1800.0


@dataclass(frozen=True)
class AuthRuntimeBindings:
    """Late-lookup runtime bindings preserving test monkeypatch seams without importing app."""
    app_login_session_cls: Callable[[], type] = lambda: DefaultAppLoginSession
    exchange_cookie: Callable[..., str] = default_exchange_cookie
    verify_token: Callable[..., object] = default_verify_token
    chat: Callable[..., object] = default_chat


class AccountsView:
    """Callable account-list provider that forwards unified.load_error to schedulers."""

    def __init__(self, unified, provider=None):
        self._unified = unified
        self._provider = provider or unified.public

    @property
    def load_error(self):
        return self._unified.load_error

    def __call__(self, *, include_phone=False):
        if not include_phone:
            return self._provider()
        try:
            return self._provider(include_phone=True)
        except TypeError:
            # 自定义 provider 不认这个关键字时退回脱敏视图，不让列表接口 500。
            return self._provider()


class WorkspaceSessionCoordinator:
    """Coordinates shared APP credentials, ephemeral browser chat sessions, logout, and maintenance."""

    def __init__(self, app, unified, features, database, credential_cache, *, bindings: AuthRuntimeBindings | None = None):
        self.app = app
        self.unified = unified
        self.features = features
        self.database = database
        self.credential_cache = credential_cache
        self.bindings = bindings or AuthRuntimeBindings()

        self.accounts: dict[str, Account] = {}
        self.accounts_seen: dict[str, float] = {}
        self.accounts_lock = RLock()
        self.chat_states: dict[tuple[str, str], Account] = {}
        self.management_locks: dict[str, Lock] = {}
        self.lingxi_auth_locks: dict[str, RLock] = {}
        self.login_flows: dict[str, object] = {}

        self._verification_busy_checkers: list[Callable[[str, bool], bool]] = []
        self._verification_busy_tail: list[Callable[[str, bool], bool]] = []
        self._recover_busy_checkers: list[Callable[[str], bool]] = []
        self._logout_busy_before_verification: list[tuple[Callable[[str], bool], str, str]] = []
        self._logout_busy_checkers: list[tuple[Callable[[str], bool], str, str]] = []
        self._logout_cleaners: list[Callable[[str, str], None]] = []
        self._maintain_busy_checkers: list[Callable[[str], bool]] = []
        self._login_restored_hooks: list[Callable[[str], None]] = []
        self._maintain_blocked: dict[str, float] = {}
        self._maintain_block_lock = Lock()

        self._recharge_logout_handler: Callable | None = None
        self._recharge_restore_sessions: Callable | None = None
        self._recharge_login_required: Callable | None = None

        app.extensions['lingxi_accounts'] = self.accounts
        app.extensions['unified_logins'] = self.unified
        app.extensions['lingxi_chat_states'] = self.chat_states
        app.extensions['app_identity_recover'] = self.recover_activity_identity
        app.extensions['lingxi_token_provider'] = SimpleNamespace(
            ensure=self.ensure_activity_lingxi_token,
            invalidate=self.invalidate_activity_lingxi_token,
        )

        self._scoped_ensure_token = self.features.scoped('lingxi', skip_disabled=True)(self._ensure_token)

    def accounts_view(self, provider=None) -> AccountsView:
        return AccountsView(self.unified, provider)

    # -- Hook registration (unidirectional DAG: domain modules register onto coordinator) --

    def register_verification_busy(self, checker: Callable[[str, bool], bool], *, last: bool = False) -> None:
        if last:
            self._verification_busy_tail.append(checker)
        else:
            self._verification_busy_checkers.append(checker)

    def register_recover_busy(self, checker: Callable[[str], bool]) -> None:
        self._recover_busy_checkers.append(checker)

    def register_logout_busy(
        self,
        checker: Callable[[str], bool],
        message: str,
        code: str = 'ACCOUNT_BUSY',
        *,
        before_verification: bool = False,
    ) -> None:
        entry = (checker, message, code)
        if before_verification:
            self._logout_busy_before_verification.append(entry)
        else:
            self._logout_busy_checkers.append(entry)

    def register_logout_cleaner(self, cleaner: Callable[[str, str], None]) -> None:
        self._logout_cleaners.append(cleaner)

    def register_maintain_busy(self, checker: Callable[[str], bool]) -> None:
        self._maintain_busy_checkers.append(checker)

    def register_login_restored_hook(self, hook: Callable[[str], None]) -> None:
        self._login_restored_hooks.append(hook)

    def register_recharge_hooks(
        self,
        *,
        logout_handler: Callable | None = None,
        restore_sessions: Callable | None = None,
        on_login_required: Callable | None = None,
    ) -> None:
        if logout_handler is not None:
            self._recharge_logout_handler = logout_handler
        if restore_sessions is not None:
            self._recharge_restore_sessions = restore_sessions
        if on_login_required is not None:
            self._recharge_login_required = on_login_required

    def register_builtin_domain_hooks(self, platforms) -> None:
        """Register hooks for pre-modularized built-in domains (R-H07/R-H09/R-H12)."""
        app = self.app
        self.register_verification_busy(
            lambda login_id, _relogin=False: app.extensions['services_queries'].cancellations.busy_login(login_id)
        )
        self.register_verification_busy(lambda login_id, _relogin=False: app.extensions['net_age'].busy_login(login_id))
        self.register_verification_busy(
            lambda login_id, _relogin=False: app.extensions['member_benefits'].busy_login(login_id)
        )
        self.register_verification_busy(
            lambda login_id, _relogin=False: app.extensions['mobile_rights'].verification_busy(login_id)
        )

        self.register_logout_busy(
            lambda login_id: app.extensions['mobile_rights'].busy_login(login_id),
            '该账号正在连接权益会话、领取权益或发送活动验证码，请完成后退出。',
            before_verification=True,
        )
        self.register_logout_busy(
            lambda login_id: app.extensions['net_age_surprise_scheduler'].busy_login(login_id),
            '该账号正在执行网龄惊喜盲盒任务，请完成后退出。',
        )
        self.register_logout_busy(
            lambda login_id: platforms.busy_login(login_id),
            '该账号正在执行活动或短信验证，请完成后退出。',
        )

        self.register_logout_cleaner(lambda login_id, _phone: app.extensions['mobile_rights'].forget(login_id))
        self.register_logout_cleaner(
            lambda login_id, phone: app.extensions['member_benefits'].forget(login_id, phone=phone)
        )
        self.register_logout_cleaner(lambda login_id, phone: app.extensions['net_age'].forget(login_id, phone=phone))
        self.register_logout_cleaner(
            lambda login_id, _phone: app.extensions['net_age_surprise_scheduler'].forget(login_id)
        )
        self.register_logout_cleaner(
            lambda login_id, _phone: app.extensions['services_queries'].cancellations.forget(login_id)
        )
        self.register_logout_cleaner(lambda login_id, _phone: platforms.forget(login_id))

        self.register_maintain_busy(lambda login_id: platforms.busy_login(login_id))
        self.register_maintain_busy(lambda login_id: app.extensions['mobile_rights'].busy_login(login_id))

        self.register_login_restored_hook(lambda login_id: platforms.login_restored(login_id))
        self.register_login_restored_hook(
            lambda login_id: app.extensions['net_age_surprise_login_restored'](login_id)
            if app.extensions.get('net_age_surprise_login_restored')
            else None
        )

    # -- Runtime binding proxies --

    def new_login_session(self):
        return self.bindings.app_login_session_cls()()

    def exchange_cookie(self, cookie: str) -> str:
        return self.bindings.exchange_cookie(cookie)

    def verify_token(self, token: str):
        return self.bindings.verify_token(token)

    def notify_login_restored(self, login_id: str) -> None:
        for hook in self._login_restored_hooks:
            try:
                hook(login_id)
            except Exception:  # noqa: BLE001  单个活动的恢复失败不能阻断其它活动
                logger.exception('Login restore hook failed for %s', login_id)

    # -- Ephemeral browser chat session state --

    def all_chat_accounts(self) -> list[Account]:
        with self.accounts_lock:
            return list({id(a): a for a in [*self.accounts.values(), *self.chat_states.values()]}.values())

    def _prune_ephemeral_sessions(self) -> None:
        now_ts = time.monotonic()
        cutoff = now_ts - 7200
        idle_sids = [
            sid for sid, seen in list(self.accounts_seen.items())
            if seen < cutoff and sid in self.accounts and not self.accounts[sid].lock.locked()
            and not (sid in self.management_locks and self.management_locks[sid].locked())
        ]
        if len(self.accounts) - len(idle_sids) > 256:
            remaining = sorted(
                (seen, sid) for sid, seen in self.accounts_seen.items()
                if sid not in idle_sids and sid in self.accounts
                and not self.accounts[sid].lock.locked()
                and not (sid in self.management_locks and self.management_locks[sid].locked())
            )
            idle_sids.extend(sid for _, sid in remaining[:len(self.accounts) - len(idle_sids) - 256])
        for sid in idle_sids:
            self.accounts.pop(sid, None)
            self.accounts_seen.pop(sid, None)
            self.management_locks.pop(sid, None)
            self.login_flows.pop(sid, None)
            for key in [k for k in self.chat_states if k[0] == sid and not self.chat_states[k].lock.locked()]:
                self.chat_states.pop(key, None)

    def account(self) -> Account:
        sid = session.get('sid')
        with self.accounts_lock:
            if sid not in self.accounts:
                self._prune_ephemeral_sessions()
                sid = secrets.token_hex(24)
                session['sid'] = sid
                self.accounts[sid] = Account()
            self.accounts_seen[sid] = time.monotonic()
            return self.accounts[sid]

    def state_for(self, saved) -> Account:
        self.account()
        key = (session['sid'], saved.id)
        with self.accounts_lock:
            if key not in self.chat_states:
                target = Account(
                    auth_code=saved.token,
                    verified=bool(saved.token),
                    app_cookie=saved.cookie,
                    app_phone=saved.phone,
                    app_profile=dict(saved.profile),
                )
                self.chat_states[key] = target
            target = self.chat_states[key]
            target.app_cookie, target.app_profile = saved.cookie, dict(saved.profile)
            target.auth_code, target.verified = saved.token, bool(saved.token)
            return target

    def apply_login(self, current, record) -> Account:
        target = self.state_for(record)
        # Updating credentials never resets this phone's conversation session.
        target.auth_code, target.verified = record.token, True
        target.app_cookie, target.app_phone = record.cookie, record.phone
        target.app_profile = dict(record.profile)
        with self.accounts_lock:
            self.accounts[session['sid']] = target
        session['login_id'] = record.id
        return target

    def sync_chat_credentials(self, saved) -> None:
        for logged in self.all_chat_accounts():
            if logged.app_phone == saved.phone and not logged.lock.locked():
                logged.auth_code, logged.verified = saved.token, bool(saved.token)
                logged.app_cookie, logged.app_profile = saved.cookie, dict(saved.profile)

    def request_chat_account(self) -> Account | None:
        data = request.get_json(silent=True) if request.is_json else {}
        login_id = request.args.get('login_id') or (data.get('login_id') if isinstance(data, dict) else None)
        if login_id:
            saved = self.unified.get_id(login_id)
            return self.state_for(saved) if saved else None
        return self.account()

    def login_operation_lock(self, current, manage: bool):
        if not manage:
            return current.lock
        with self.accounts_lock:
            return self.management_locks.setdefault(session['sid'], Lock())

    def login_flow(self):
        self.account()
        sid = session['sid']
        with self.accounts_lock:
            if sid not in self.login_flows:
                self.login_flows[sid] = self.new_login_session()
            return self.login_flows[sid]

    def set_login_flow(self, sid: str, flow) -> None:
        with self.accounts_lock:
            self.login_flows[sid] = flow

    def clear_login_flow(self, sid: str) -> None:
        with self.accounts_lock:
            self.login_flows.pop(sid, None)

    # -- Shared APP credential access, refresh, and Lingxi token exchange --

    def shared_credentials(self, login_id: str):
        # Business consumers never acquire a phone lock while holding their
        # operation lock. Rotation is committed atomically in the pool.
        with self.unified.lock:
            saved = self.unified.get_id(login_id)
            if saved is not None and saved.status == 'login_required':
                raise ActivityError('APP 会话需要重新验证，请打开账号管理', 'APP_LOGIN_REQUIRED', 401)
            value = self.unified.credentials(login_id)
            return {**value, 'id': login_id} if value is not None else None

    def activity_credentials(self, login_id: str, *, allow_cached: bool = False):
        with self.unified.lock:
            saved = self.unified.get_id(login_id)
            if saved is None or not allow_cached and saved.status != 'active':
                return None
            return {**self.unified.credentials(login_id), 'id': login_id, 'primary_status': saved.status}

    def app_verification_busy(self, login_id: str, *, relogin: bool = False) -> bool:
        for checker in (*self._verification_busy_checkers, *self._verification_busy_tail):
            if checker(login_id, relogin):
                return True
        return False

    def refresh_app_credentials(self, saved, *, force: bool = False, expired_cookie: str | None = None) -> None:
        with self.unified.phone_lock(saved.phone):
            if self.app_verification_busy(saved.id):
                return
            snapshot = self.unified.credentials(saved.id)
            if snapshot is None:
                raise AppCredentialError('账号已退出，请重新选择账号。', login_required=True)
            if expired_cookie is not None and snapshot['cookie'] != expired_cookie:
                return  # Another request already replaced the rejected primary session.
            if not force and time.time() - snapshot['app_context'].get('refreshed_at', 0) < 600:
                return
            revision = snapshot['credential_revision']
            flow = self.bindings.app_login_session_cls().from_credentials(snapshot)
            try:
                if expired_cookie is not None:
                    flow.refresh(force_identity=True)
                else:
                    flow.refresh()
            except AppLoginError as exc:
                required = isinstance(exc, AppCredentialError) and exc.login_required
                self.unified.mark(saved, 'login_required' if required else 'active', str(exc), expected_revision=revision)
                raise
            updated = self.unified.rotate_credentials(
                saved.phone,
                expected_revision=revision,
                cookie=flow.cookie,
                app_context=flow.export_context(),
                profile=flow.user_info,
            )
            if updated is None:
                raise AppCredentialError('账号凭据已变更，请重试。')
            self.app.extensions['session_maintenance'].due.pop(saved.id, None)

    def ensure_token(self, saved, *, refresh: bool = False):
        return self._scoped_ensure_token(saved, refresh=refresh)

    def ensure_activity_lingxi_token(self, login_id: str, *, refresh: bool = False) -> str:
        """Reuse or refresh the shared Lingxi H5 authCode for activity plugins without coupling to the lingxi UI switch."""
        with self.unified.lock:
            saved = self.unified.get_id(login_id)
            if saved is None:
                raise AppCredentialError('共享账号已退出，请重新选择账号。', login_required=True)
            if saved.status == 'login_required':
                raise AppCredentialError('共享账号需要重新验证，请在账号管理恢复登录。', login_required=True)
        self._ensure_token(saved, refresh=refresh)
        with self.unified.lock:
            current = self.unified.get_id(login_id)
            if current is None or current.status == 'login_required':
                raise AppCredentialError('共享账号需要重新验证，请在账号管理恢复登录。', login_required=True)
            if not current.token:
                raise LingxiError('灵犀会话暂不可用，请稍后重试。', authentication=True)
            return current.token

    def invalidate_activity_lingxi_token(self, login_id: str, bad_token: str) -> None:
        """Clear a rejected shared Lingxi authCode only if it has not already been rotated."""
        if not bad_token:
            return
        with self.unified.lock:
            saved = self.unified.get_id(login_id)
            if saved is None or saved.token != bad_token:
                return
            saved.token = ''
            saved.app_context['lingxi_verified_at'] = 0
            self.unified.save()
            maintenance = self.app.extensions.get('session_maintenance')
            if maintenance is not None and hasattr(maintenance, 'due'):
                maintenance.due.pop(saved.id, None)
        self.sync_chat_credentials(saved)

    def _ensure_token(self, saved, *, refresh: bool = False) -> None:
        # Only APP renewal needs the shared phone lock. Slow Lingxi verification
        # uses its own lock so wallet/OTP operations remain independent.
        if refresh or saved.app_context.get('device_id'):
            self.refresh_app_credentials(saved, force=refresh)
        with self.accounts_lock:
            token_lock = self.lingxi_auth_locks.setdefault(saved.id, RLock())
        for attempt in range(2):
            retry = False
            with token_lock:
                snapshot = self.unified.credentials(saved.id)
                if snapshot is None:
                    raise AppCredentialError('账号已退出。', login_required=True)
                revision = snapshot['credential_revision']
                with self.unified.lock:
                    token = saved.token
                try:
                    if not token:
                        token = self.exchange_cookie(snapshot['cookie'])
                        self.verify_token(token)
                        verified_at = time.time()
                    elif refresh or time.time() - saved.app_context.get('lingxi_verified_at', 0) >= 600:
                        try:
                            self.verify_token(token)
                        except LingxiError as exc:
                            if not exc.authentication:
                                raise
                            token = self.exchange_cookie(snapshot['cookie'])
                            self.verify_token(token)
                        verified_at = time.time()
                    else:
                        verified_at = saved.app_context.get('lingxi_verified_at', 0)
                except LingxiError as exc:
                    if exc.authentication and attempt == 0 and not refresh:
                        retry = True
                    else:
                        self.unified.mark(
                            saved,
                            'active',
                            '灵犀会话将在使用时重连，其他功能可继续使用',
                            expected_revision=revision,
                        )
                        raise
                if not retry:
                    with self.unified.lock:
                        if self.unified.get(saved.phone) is not saved:
                            raise AppCredentialError('账号已退出。', login_required=True)
                        if saved.credential_revision != revision:
                            continue
                        changed = saved.token != token
                        saved.token = token
                        changed = changed or saved.app_context.get('lingxi_verified_at') != verified_at
                        saved.app_context['lingxi_verified_at'] = verified_at
                        self.unified.mark(
                            saved,
                            'active',
                            'APP 会话已维护，业务使用最新凭据',
                            expected_revision=revision,
                        )
                        if changed:
                            self.unified.save()
                    self.sync_chat_credentials(saved)
                    return
            if retry:
                self.refresh_app_credentials(saved, force=True)
        raise AppCredentialError('账号凭据更新中，请稍后重试。')

    def reuse_login(self, current, saved, activate: bool = True) -> Account:
        self.ensure_token(saved)
        return self.apply_login(current, saved) if activate else current

    def recover_activity_identity(self, snapshot: dict) -> None:
        saved = self.unified.get(snapshot['phone'])
        if saved is None:
            raise AppCredentialError('账号已退出，请重新选择账号。', login_required=True)
        with self.unified.phone_lock(saved.phone):
            if self.app_verification_busy(saved.id) or any(c(saved.id) for c in self._recover_busy_checkers):
                raise AppCredentialError('该账号正在用券或短信验证中，请完成后再恢复 APP 会话。')
            self.refresh_app_credentials(saved, force=True, expired_cookie=snapshot['cookie'])

    def accept_bill_credentials(self, snapshot: dict, flow) -> None:
        updated = self.unified.rotate_credentials(
            snapshot['phone'],
            expected_revision=snapshot['credential_revision'],
            cookie=flow.cookie,
            app_context=flow.export_context(),
            profile=flow.user_info,
        )
        if updated is not None:
            self.sync_chat_credentials(updated)

    def restore_activity_sessions(self, saved) -> None:
        if self._recharge_restore_sessions is not None:
            self._recharge_restore_sessions(saved)

    # -- Logout busy checks and full 14-domain cleanup --

    def clear_login_states(self, phone: str) -> None:
        with self.unified.phone_lock(phone):
            saved = self.unified.get(phone)
            try:
                if saved is not None:
                    login_id = saved.id
                    for cleaner in self._logout_cleaners:
                        cleaner(login_id, phone)
                    forget_device_state(self.database, phone, login_id=login_id)
                    self.credential_cache.forget(login_id)
                else:
                    forget_device_state(self.database, phone)
                self.unified.forget(phone)
            except ActivityError:
                raise
            except LoginStorageError as exc:
                raise ActivityError(str(exc), 'STORAGE_ERROR', 503) from exc
            except Exception as exc:
                if getattr(exc, 'status', None) == 409:
                    code = getattr(exc, 'code', None)
                    raise ActivityError(
                        str(exc),
                        code if isinstance(code, str) and code else 'ACCOUNT_BUSY',
                        409,
                    ) from exc
                raise
            if saved is not None:
                with self.accounts_lock:
                    self.lingxi_auth_locks.pop(login_id, None)
                    for key in [k for k in self.chat_states if k[1] == login_id]:
                        self.chat_states.pop(key).clear()
        for logged in self.all_chat_accounts():
            if logged.app_phone == phone:
                logged.clear()

    def logout_busy_error(self, saved) -> tuple[str, str] | None:
        for checker, message, code in self._logout_busy_before_verification:
            if checker(saved.id):
                return message, code
        if self.app_verification_busy(saved.id):
            return '该账号正在用券、会员领取、网龄或业务退订验证中，请完成后退出。', 'ACCOUNT_BUSY'
        for checker, message, code in self._logout_busy_checkers:
            if checker(saved.id):
                return message, code
        if any(a.app_phone == saved.phone and a.lock.locked() for a in self.all_chat_accounts()):
            return '该账号正在接收回复，请稍后退出。', 'ACCOUNT_BUSY'
        return None

    def forget_app_login(self, phone: str) -> None:
        with self.unified.phone_lock(phone):
            self.forget_locked_app_login(phone)

    def forget_locked_app_login(self, phone: str) -> None:
        saved = self.unified.get(phone)
        if saved is not None:
            busy = self.logout_busy_error(saved)
            if busy is not None:
                raise ActivityError(busy[0], busy[1], 409)
        elif any(a.app_phone == phone and a.lock.locked() for a in self.all_chat_accounts()):
            # The caller's own logout holds no account lock.
            raise ActivityError('该账号正在接收回复或登录，请完成后退出。', 'ACCOUNT_BUSY', 409)
        if self._recharge_logout_handler is None:
            self.clear_login_states(phone)
            return
        self._recharge_logout_handler(phone, saved, self.clear_login_states)

    # -- Background session maintenance --

    def maintain_login(self, saved) -> bool:
        blocked = False
        with self.unified.phone_lock(saved.phone):
            if self.unified.get(saved.phone) is not saved:
                return True
            if (any(checker(saved.id) for checker in self._maintain_busy_checkers)
                    or self.app_verification_busy(saved.id)
                    or any(a.app_phone == saved.phone and a.lock.locked() for a in self.all_chat_accounts())):
                blocked = True
        if blocked:
            # 忙状态不能永久挡住保活：连续被挡超过宽限就放行一次，宁可打断业务
            # 也不让 APP 会话在无人察觉的情况下超时掉线。
            now = time.monotonic()
            with self._maintain_block_lock:
                since = self._maintain_blocked.setdefault(saved.id, now)
                overdue = now - since >= MAINTAIN_BUSY_GRACE_SECONDS
            if not overdue:
                return False
        else:
            with self._maintain_block_lock:
                self._maintain_blocked.pop(saved.id, None)
        # Only the primary APP refresh takes the phone lock. Business SSO
        # checks use their own sessions and cannot hold up another feature.
        errors = []
        app_ok = True
        try:
            # 保活必须真发一次 refreshSession：这里的 600 秒守卫和 SessionMaintenance
            # 的 600 秒间隔撞在一起，会让实际刷新悄悄退化成 20/30 分钟一次。
            self.refresh_app_credentials(saved, force=True)
        except (LingxiError, AppLoginError, RequestException) as error:
            app_ok = False
            errors.append(error)
        if app_ok and self.features.enabled('lingxi'):
            try:
                self.ensure_token(saved)
            except (LingxiError, AppLoginError, RequestException) as error:
                errors.append(error)
        if not any(isinstance(e, AppCredentialError) and e.login_required for e in errors):
            try:
                self.restore_activity_sessions(saved)
            except ActivityError as error:
                errors.append(error)
        if errors:
            required = next((e for e in errors if isinstance(e, AppCredentialError) and e.login_required), None)
            if not required:
                self.unified.mark(saved, 'active', '后台维护暂未完成，将自动重试；其他功能可继续使用')
            if required and self._recharge_login_required is not None:
                self._recharge_login_required(saved, required)
            # APP 会话已经刷新成功时，保活目标已达成：灵犀/活动侧的失败不该把
            # 账号打成 60 秒重试，那只会白白多打官方接口。
            return app_ok and not required
        return True
