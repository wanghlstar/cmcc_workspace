"""bill26 官方风控令牌 constId（页面 ``window._zw.ConstID``）的纯协议获取。

官方页面启动时无条件调用一次
``_zw.ConstID({appId: '9e11b6f9…', server: '…/decision-engine/udid/c1', timeout: 1500}, cb)``，
把结果写进 ``window.__constId``；submit 在其非空时才把 ``constId`` 放进 body。
本模块不启动浏览器、不注入官方页面，只用两条纯协议路径：

1. 官方 ConstID 1.1511.0 的轻量缓存请求：``recharge.device.DeviceSession``，
   其 ``APP_ID`` / ``SERVER`` 与本活动完全一致；
2. 官方固定 SDK ``const-id-1.1511.0.js`` 在内嵌 V8 里执行：
   ``features.member_benefits.risk_runtime.run_dfp``，覆盖官方要求完整环境采集的分支。

两条路径都拿不到令牌时抛 ``RISK_TOKEN_UNAVAILABLE``，绝不本地伪造 constId；
官方前端在风控失败（超时）时同样不带 constId 提交，调度层按同一口径处理。
状态由调用方持久化到加密账号存储，令牌本身不写日志、不进页面响应。
"""
from __future__ import annotations

import time

from recharge import device as device_module

from .client import APP_UA, PAGE, Bill26Error, clean_message

RISK_APP_ID = device_module.APP_ID
RISK_SERVER = device_module.SERVER
RISK_PAGE_URL = PAGE
RISK_TIMEOUT_MS = 1500
FINGERPRINT_REQUIRED = 'DEVICE_FINGERPRINT_REQUIRED'


class ConstIdProvider:
    """一个账号一个认证域的 constId 获取器。

    ``state`` 是 ``DeviceSession.export_state()`` 的原样结构（含 lid 与 const_id），
    跨重启复用有效令牌，不因页面轮询或程序重启重复换票；官方未公布有效期时
    ``expires_at`` 保持 ``None``，只在官方明确判定令牌失效时才调用 ``invalidate()``。
    """

    def __init__(self, account_key, *, state=None, user_agent=APP_UA, session_factory=None,
                 dfp_runner=None, dfp_state_path=None, clock=time.time):
        if not isinstance(account_key, str) or not account_key.strip():
            raise ValueError('风控令牌必须绑定账号')
        self.account_key = account_key
        self.user_agent = user_agent
        self.session_factory = session_factory
        self.dfp_runner = dfp_runner
        self.dfp_state_path = dfp_state_path
        self.clock = clock
        self.state = dict(state) if isinstance(state, dict) else None
        self.source = ''

    def export_state(self):
        return dict(self.state) if isinstance(self.state, dict) else None

    def invalidate(self):
        """官方明确判定令牌失效时调用：保留设备标识，只丢弃令牌。"""
        if isinstance(self.state, dict):
            self.state = {**self.state, 'const_id': '', 'issued_at': None, 'expires_at': None}

    def _session(self, state):
        if self.session_factory is not None:
            return self.session_factory(self.account_key, state, self.user_agent)
        return device_module.DeviceSession(self.account_key, state=state, user_agent=self.user_agent)

    def ensure(self):
        try:
            session = self._session(self.state)
        except ValueError:
            # 存的状态不属于当前账号或认证域：丢弃后按新设备重新取，不沿用他人令牌。
            session = self._session(None)
        try:
            token = session.ensure()
        except device_module.DeviceError as error:
            if error.code != FINGERPRINT_REQUIRED:
                raise Bill26Error(clean_message(error), 'RISK_TOKEN_UNAVAILABLE', 503) from error
            token = self._v8_token()
            self.source = 'v8-sdk'
            self.state = {'account_key': self.account_key, 'app_id': RISK_APP_ID,
                          'server': RISK_SERVER, 'lid': '', 'const_id': token,
                          'issued_at': self.clock(), 'expires_at': None}
            return token
        self.source = 'python-cache'
        self.state = session.export_state()
        return token

    def _v8_token(self):
        runner = self.dfp_runner
        if runner is None:
            try:
                from features.member_benefits.risk_runtime import run_dfp as runner
            except ImportError as error:  # 本机没有内嵌 V8 运行时
                raise Bill26Error('官方要求完整环境采集，本机缺少内嵌 V8 运行时，未取得 constId。',
                                  'RISK_TOKEN_UNAVAILABLE', 503) from error
        extra = {'state_path': self.dfp_state_path} if self.dfp_state_path is not None else {}
        try:
            output = runner(user_agent=self.user_agent, page_url=RISK_PAGE_URL, app_id=RISK_APP_ID,
                            server=RISK_SERVER, timeout_ms=RISK_TIMEOUT_MS, emit_token=True, **extra)
        except Exception as error:
            raise Bill26Error(f'官方固定 SDK 未返回 constId：{clean_message(error)}',
                              'RISK_TOKEN_UNAVAILABLE', 503) from error
        token = str((output.get('result') or {}).get('gr-risk-p3') or '')
        if not token:
            raise Bill26Error('官方固定 SDK 未返回 constId。', 'RISK_TOKEN_UNAVAILABLE', 503)
        return token


__all__ = ['ConstIdProvider', 'FINGERPRINT_REQUIRED', 'RISK_APP_ID', 'RISK_PAGE_URL',
           'RISK_SERVER', 'RISK_TIMEOUT_MS']
