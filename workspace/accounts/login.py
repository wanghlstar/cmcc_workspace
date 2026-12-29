"""China Mobile login protocol recovered from the supplied APK.

AES, token and signature formulas match an observed APP request. Standalone
initialization, SMS, OTP login and Cookie-to-Lingxi exchange are live verified.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
from math import ceil
from pathlib import Path
import secrets
import re
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.asymmetric import padding as rsa_padding, rsa
try:
    from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
except ImportError:
    TripleDES = algorithms.TripleDES
from workspace.http_transport import requests, CurlHttpVersion
from workspace.http_transport import RequestException

REQUEST_KEY = b"bAIgvwAuA4tbDr9d"
RESPONSE_KEY = b"GS7VelkJl5IT1uwQ"
IV = b"9791027341711819"
REQUEST_KEY_14 = b"tVkdaRWRY0ZkV1Vr"
RESPONSE_KEY_14 = b"RYV0hCV1lV25KYVJ"
IV_14 = b"VjFSQ1ZtVkQxRTlQ"
APP_HOST = "https://client.app.coc.10086.cn"
APP_IT_HOST = "https://clientaccess.10086.cn"
APP_CLIENT_VERSION_NAME = '12.5.6'
APP_CLIENT_VERSION_CODE = 125600
APP_CLIENT_ANDROID_RELEASE = '16'
APP_CLIENT_ANDROID_API = 36
APP_CLIENT_APP_NAME = '中国移动'
APP_CLIENT_LEGACY_SIGN_MD5 = 'e0bcb95cdaf4777715e4fa5989a4446c'
APP_CLIENT_APK_BYTES = 230290259
SEND_SMS_PATH = "/biz-orange/LN/uamrandcode/sendMsgLoginNew"
LOGIN_PATH = "/biz-orange/LN/uamsmscode/login"
INIT_PATH = "/biz-orange/DN/init/startInit"
AUTO_LOGIN_PATH = "/biz-orange/LN/uamonekeylogin/autoLogin"
# 手机设备档案里可覆盖外层信封的字段：同一台手机的固定指纹，官方按这些认设备
DEVICE_ENVELOPE_KEYS = ('ak', 'cid', 'ctid', 'cv', 'en', 'imei', 'nt', 'sb', 'sn', 'sp', 'st', 'sv', 'tel', 'xc', 'prov', 'city')
REFRESH_PATH = "/biz-orange/DN/refreshSession"
AUTH_REFRESH_PATH = "/biz-orange/LN/newuamauthlogin/login"
SMS_COOLDOWN_SECONDS = 60
AUTO_LOGIN_REUSE_SECONDS = 60
# 现签结果按号码复用一小段时间：误连点、多个模块同时要凭据时不必重复打官方接口
_AUTO_LOGIN_CACHE: dict[str, tuple[float, str]] = {}
SMS_VALID_SECONDS = 600
SLIDER_REQUIRED_CODE = '214100'
# 会话已不可用的返回码：410000 空闲超时、420000 会话失效（常被手机重新登录顶掉）、
# 210000 会话已失效、213245 登录已过期。这些都不是"设备身份"失效，可以就地现签。
SESSION_DEAD_CODES = ('410000', '420000', '210000', '213245')
# 现签被官方拒过的账号，短时间内不再重试：合成设备必然一直 420000，
# 每轮维护都撞一次只会加重风控。到期后再试，成功后自然解除。
RESIGN_BLOCK_SECONDS = 6 * 3600
_RESIGN_BLOCKED: dict[str, float] = {}
# 现签命中官方风控码后静默一段时间：继续重试只会把封控窗口拖长。
RISK_SILENCE_SECONDS = {
    '233031': 600, '214100': 2 * 3600, '214103': 24 * 3600, '213245': 2 * 3600,
}
_RISK_SILENCE: dict[str, tuple[float, str]] = {}
# 官方返回码的处置提示（只放通用建议，不含任何账号信息）
DEAD_CODE_HINTS = {
    '420000': '该号码正在另一台设备（通常是手机 App）登录，官方拒绝签发新会话；'
              '请在手机上退出移动 App，或导入该手机的真机档案。',
    '233031': '登录过于频繁，稍后会自动重试。',
    '210000': '会话已失效，请导入该手机的真机档案或重新验证一次。',
    '213245': '登录已过期，请导入该手机的真机档案或重新验证一次。',
}
LOGIN_CAPTCHA_APP_ID = '02aecbb71abe2113e42a602056797e09'
SLIDER_REQUIRED_MESSAGE = '中国移动要求完成官方滑块验证（214100，中风险）。请在当前页面手动完成验证后继续登录。'


class AppLoginError(Exception):
    def __init__(self, message, *, code='', retry_after=0, challenge=None):
        super().__init__(message)
        self.code = code
        self.retry_after = retry_after
        self.challenge = challenge


class AppCredentialError(AppLoginError):
    def __init__(self, message, *, code='', login_required=False):
        super().__init__(message)
        self.code, self.login_required = code, login_required


def merge_app_cookie(previous: str, headers: list[str]) -> str:
    """Preserve the APP's embedded UID/ticketID when only JSESSIONID rotates."""
    parts = {}
    for value in [previous, *headers]:
        for part in value.split(';'):
            key, sep, content = part.strip().partition('=')
            if sep and key and '\r' not in part and '\n' not in part:
                parts[key.lower()] = (key, content)
    return '; '.join(key + '=' + value for key, value in parts.values())


def aes_encrypt(text: str, key: bytes = REQUEST_KEY, iv: bytes = IV) -> str:
    padder = padding.PKCS7(128).padder()
    data = padder.update(text.encode()) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return base64.b64encode(enc.update(data) + enc.finalize()).decode()


def aes_decrypt(text: str, key: bytes = RESPONSE_KEY, iv: bytes = IV) -> str:
    dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    data = dec.update(base64.b64decode(text)) + dec.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    return (unpadder.update(data) + unpadder.finalize()).decode()


def encrypt_phone(phone: str, now: datetime | None = None) -> str:
    config = json.loads(Path(__file__).with_name("app_login_public_key.json").read_text())
    key = rsa.RSAPublicNumbers(config["e"], int(config["n"])).public_key()
    stamp = (now or datetime.now(timezone(timedelta(hours=8)))).strftime("%Y%m%d%H%M%S")
    value = ("leadeon" + phone + stamp).encode()
    return base64.b64encode(key.encrypt(value, rsa_padding.PKCS1v15())).decode()


def md5(text: str) -> str:
    return hashlib.md5(text.encode()).hexdigest()


def client_id(android_id: str, mac: str = "02:00:00:00:00:00") -> str:
    # AppUtils.getClientId / Constant.commcon_keyByte. These labels are literal
    # strings in the shipped method, as confirmed against its DEX instructions.
    plain = ("oaid|#$deviceId|#$" + android_id + "|#$" + mac + "|#$null").encode()
    key = bytes((64,120,105,39,97,110,37,108,118,100,105,97,110,35,120,105,116,111,110,103,98,117,126,38))
    padder = padding.PKCS7(64).padder()
    plain = padder.update(plain) + padder.finalize()
    enc = Cipher(TripleDES(key), modes.CBC(b"01234567")).encryptor()
    return base64.b64encode(enc.update(plain) + enc.finalize()).decode()


def wire_request(url: str, envelope: dict, *, xk: str = "null", cookie: str = "", millis: int | None = None, nonce: str = "", version: int = 14) -> tuple[str, dict]:
    body = json.dumps(envelope, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    stamp = str(millis if millis is not None else int(time.time() * 1000))
    nonce = nonce or str(secrets.randbelow(90_000_000) + 10_000_000)
    token = aes_encrypt("_".join((xk or "null", urlsplit(url).path, stamp, nonce)))
    session_id = "null"
    for part in cookie.split(";"):
        k, sep, v = part.strip().partition("=")
        if sep and k.lower() == "jsessionid":
            session_id = v.strip()
            break
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "x-qen": str(version), "x-time": stamp, "x-nonce": nonce, "x-token": token,
        "xs": md5(url + "_" + body + "_Leadeon/SecurityOrganization"),
        "x-sign": md5("_".join((token, stamp, nonce, session_id))),
        "User-Agent": "okhttp/3.14.9 ChinaMobile/" + envelope["cv"] + " (Linux; Android " + envelope["sv"] + "; " + envelope["sn"] + ")",
    }
    if cookie:
        headers["Cookie"] = cookie
    return (aes_encrypt(body, REQUEST_KEY_14, IV_14) if version == 14 else aes_encrypt(body)), headers


@dataclass
class AppLoginSession:
    device_id: str = field(default_factory=lambda: secrets.token_hex(8))
    xk: str = field(default="null", repr=False)
    cookie: str = field(default="", repr=False)
    phone: str = field(default="", repr=False)
    device: dict = field(default_factory=dict, repr=False)
    sms_sent_at: float = 0
    sms_request_id: str = field(default='', repr=False)
    slider_required: bool = False
    slider_challenge_id: str = field(default='', repr=False)
    slider_login_body: dict = field(default_factory=dict, repr=False)
    initialized_at: float = 0
    app_authenticated: bool = False
    user_info: dict = field(default_factory=dict, repr=False)
    refresh_token: str = field(default='', repr=False)
    validity_term: str | int = field(default='')
    refreshed_at: float = 0
    transport: object = field(default=None, repr=False, compare=False)
    gateway_host: str = field(default=APP_HOST, repr=False, compare=False)
    request_version: int = field(default=14, repr=False, compare=False)

    @classmethod
    def from_credentials(cls, credentials):
        context = credentials.get('app_context') or {}
        return cls(device_id=context.get('device_id') or secrets.token_hex(8),
                   xk=context.get('xk') or 'null', cookie=credentials['cookie'], phone=credentials['phone'],
                   user_info=dict(credentials.get('profile') or {}), app_authenticated=True,
                   refresh_token=context.get('refreshToken') or '', validity_term=context.get('validityTerm') or '',
                   refreshed_at=context.get('refreshed_at') or 0,
                   device=dict(context.get('device') or {}))

    def export_context(self):
        return {'device_id':self.device_id, 'xk':self.xk, 'refreshToken':self.refresh_token,
                'validityTerm':self.validity_term, 'refreshed_at':self.refreshed_at,
                'device':dict(self.device)}

    def capture_profile(self, value):
        profile = value.get('rspBody') or {}
        if isinstance(profile, str):
            try:
                profile = json.loads(profile)
            except ValueError as exc:
                raise AppCredentialError('APP 会话响应格式异常，将自动重试。') from exc
        if isinstance(profile, dict):
            self.user_info.update({key:profile[key] for key in ('provinceCode','cityCode','carrierOperator') if key in profile})
            if profile.get('refreshToken'):
                self.refresh_token = profile['refreshToken']
            if profile.get('validityTerm'):
                self.validity_term = profile['validityTerm']
            if profile.get('cookie') and 'JSESSIONID=' in profile['cookie']:
                self.cookie = merge_app_cookie(self.cookie, [profile['cookie']])

    def envelope(self, body: dict, *, login_component: bool = False) -> dict:
        authenticated = self.gateway_host == APP_IT_HOST and self.app_authenticated and bool(self.phone)
        value = {
            "ak": "F4AA34B89513F0D087CA0EF11A3277469DC74905", "cid": client_id(self.device_id), "ctid": client_id(self.device_id),
            "city": str(self.user_info.get('cityCode') or '') if authenticated else '',
            "prov": str(self.user_info.get('provinceCode') or '') if authenticated else '', "cv": APP_CLIENT_VERSION_NAME, "en": "0",
            "imei": "", "nt": "3", "packageName": "com.greenpoint.android.mc10086.activity",
            "reqBody": body, "sb": "Xiaomi", "sn": "2210132C", "sp": "1080x2250",
            "st": "1", "sv": APP_CLIENT_ANDROID_RELEASE, "t": md5(self.cookie) if self.cookie else "", "tel": self.phone if authenticated else '99999999999', "xc": "A2081", "xk": self.xk,
        }
        if login_component:
            value.update(appKey="00000159", baseFrameVersion="0.0.1", componentID="BI2021SA000055", componentVersion="2.0.0")
        # 设备档案优先：沿用手机自己的指纹，官方才认作同一台设备，不挤掉手机 APP
        value.update({key:self.device[key] for key in DEVICE_ENVELOPE_KEYS if self.device.get(key) not in (None, '')})
        return value

    @contextmanager
    def _scoped_transport(self):
        if self.transport is not None:
            yield self.transport
            return
        with requests.Session() as session:
            self.transport = session
            try:
                yield session
            finally:
                self.transport = None

    def call(self, path: str, body: dict) -> tuple[int, dict, dict]:
        url = self.gateway_host + path
        data, headers = wire_request(url, self.envelope(body, login_component="/LN/" in path), xk=self.xk, cookie=self.cookie, version=self.request_version)
        with (nullcontext(self.transport) if self.transport is not None else requests.Session()) as client:
            try:
                response = client.post(url, data=data, headers=headers, timeout=(10, 25), allow_redirects=False, http_version=CurlHttpVersion.V2_0)
            except RequestException as exc:
                raise AppLoginError("连接中国移动登录网关失败，请稍后重试。") from exc
            text = response.text
            pen = response.headers.get("x-pen", "")
            if response.status_code != 200:
                error = AppLoginError(f"APP 登录网关返回 HTTP {response.status_code}。")
                error.response = response
                raise error
            try:
                if pen == "2":
                    text = aes_decrypt(text)
                elif pen == "14":
                    text = aes_decrypt(text, RESPONSE_KEY_14, IV_14)
                value = json.loads(text)
            except ValueError as exc:
                raise AppLoginError("APP 登录网关响应无法解析，请稍后重试。") from exc
            if not isinstance(value, dict):
                raise AppLoginError("APP 登录网关响应格式不正确。")
            cookies = response.headers.get_list("set-cookie")
            if cookies and str(value.get("retCode")) == "000000":
                # The APP uses the complete Set-Cookie value, including its
                # embedded UID/ticketID fields, for its SSO exchange.
                self.cookie = merge_app_cookie(self.cookie, cookies)
            return response.status_code, value, {"x-pen": pen, "content-type": response.headers.get("content-type", "")}

    def initialization_body(self):
        return {
            "ssk": client_id(self.device_id), "imei": "", "provinceCode": "", "cityCode": "",
            "channelCode": "A2081", "pkgName": "com.greenpoint.android.mc10086.activity",
            "appName": APP_CLIENT_APP_NAME, "androidId": self.device_id[:16], "oaid": "",
            "supportAppStore": 1, "supportDeepLink": 1, "supportQuickApp": 1,
            "mac": "00:00:00:00:00:00", "deviceType": "1", "deviceWidth": "1080",
            "deviceHeight": "2400", "density": "440", "deviceId": "6694594664447",
            "appVersion": APP_CLIENT_VERSION_NAME, "cellNums": "99999999999", "cellNum": "99999999999",
            "reqNumber": "1", "networkType": "3", "preloadNetworkType": "2", "recordFrequency": [],
        }

    def initialize(self):
        # 已经握着设备身份（导入的档案或上次登录留下的 xk）时绝不调用 startInit：
        # 那会给本机发一张新设备票，官方据此把手机端的会话判成其他设备并挤下线。
        if self.xk not in ('null', '', None):
            self.initialized_at = self.initialized_at or time.monotonic()
            return {}
        # Initialization may issue an anonymous Cookie; it must never replace
        # the authenticated session being renewed.
        authenticated_cookie = self.cookie if self.app_authenticated else ''
        try:
            _, value, _ = self.call(INIT_PATH, self.initialization_body())
        finally:
            if authenticated_cookie:
                self.cookie = authenticated_cookie
            cookies = getattr(self.transport, "cookies", None)
            clear = getattr(cookies, "clear", None)
            if callable(clear):
                clear()
        self.require_success(value, "初始化")
        body = value.get("rspBody") or {}
        if isinstance(body, str):
            body = json.loads(body)
        if isinstance(body, dict) and body.get("ssv"):
            self.xk = body["ssv"]
        if self.xk == "null":
            raise AppLoginError("登录初始化缺少凭据，请稍后重试。")
        self.initialized_at = time.monotonic()
        return value

    def adopt_device_identity(self):
        """登录成功后固化这台设备自己的指纹：以后掉线就地现签，不再走凭证登录顶掉手机。"""
        if self.device or self.xk in ('null', '', None):
            return
        envelope = self.envelope({})
        self.device = {key:envelope[key] for key in DEVICE_ENVELOPE_KEYS
                       if key in ('ak', 'cid', 'ctid', 'cv', 'en', 'imei', 'nt', 'sb', 'sn', 'sp', 'st', 'sv', 'xc')
                       and envelope.get(key) not in (None, '')}
        self.device.update({'xk':self.xk, 'tel':self.phone, 'source':'local'})
        if self.user_info.get('provinceCode'):
            self.device['prov'] = str(self.user_info['provinceCode'])
        if self.user_info.get('cityCode'):
            self.device['city'] = str(self.user_info['cityCode'])

    def auto_login(self):
        """用已有设备身份现签一张新会话：不发送短信，也不新建官方设备。"""
        if not self.phone or self.xk in ('null', '', None):
            raise AppCredentialError('该账号缺少设备身份，请先导入手机设备档案。', login_required=True)
        silence = _RISK_SILENCE.get(self.phone)
        if silence and silence[0] > time.time():
            code = silence[1]
            raise AppLoginError(f'官方登录风控静默中（{code}），请稍后再试。', code=code,
                                retry_after=ceil(silence[0] - time.time()))
        cached = _AUTO_LOGIN_CACHE.get(self.phone)
        if cached and time.time() - cached[0] < AUTO_LOGIN_REUSE_SECONDS:
            self.cookie = cached[1]
            return self.cookie
        previous, self.cookie = self.cookie, 'JSESSIONID=import-device-placeholder; UID=placeholder'
        try:
            _, value, _ = self.call(self.device.get('autoLoginPath') or AUTO_LOGIN_PATH, {
                'cellNum':encrypt_phone(self.phone), 'sysTime':str(int(time.time() * 1000)),
                'imei':self.device.get('imei') or '', 'pageUrl':'ZF10000', 'reqSource':'init',
                'channelId':'1', 'sendSmsFlag':'0',
            })
            self.require_success(value, '续期')
        except AppLoginError as error:
            self.cookie = previous
            code = str(getattr(error, 'code', ''))
            if code in RISK_SILENCE_SECONDS:
                _RISK_SILENCE[self.phone] = (time.time() + RISK_SILENCE_SECONDS[code], code)
            raise
        if 'JSESSIONID=' not in self.cookie:
            self.cookie = previous
            raise AppLoginError('官方未返回 APP 会话，请稍后主动重试。')
        self.capture_profile(value)
        self.app_authenticated = True
        self.adopt_device_identity()
        self.refreshed_at = time.time()
        _AUTO_LOGIN_CACHE[self.phone] = (self.refreshed_at, self.cookie)
        return self.cookie

    def re_sign(self):
        """按设备身份就地现签；被拒时交给上层退回凭证续期，不再重试。"""
        blocked = _RESIGN_BLOCKED.get(self.phone)
        if blocked and time.time() - blocked < RESIGN_BLOCK_SECONDS:
            raise AppCredentialError('该账号的设备身份此前被官方拒绝，已改用凭证续期。',
                                     code='RESIGN_BLOCKED', login_required=False)
        try:
            return self.auto_login()
        except AppLoginError as error:
            if str(getattr(error, 'code', '')) not in SESSION_DEAD_CODES:
                raise
            _RESIGN_BLOCKED[self.phone] = time.time()
            hint = DEAD_CODE_HINTS.get(str(error.code), '该账号的设备身份被官方拒绝现签（%s）。')
            raise AppCredentialError(hint % error.code if '%s' in hint else hint,
                                     code=error.code, login_required=False) from error

    def refresh(self, *, force_identity=False):
        """APP 90000 keepalive, then bounded token auth after server timeout.

        No OTP endpoint is called. Provider business errors remain retryable;
        only the APP's documented termination/token codes require login.
        """
        if not self.cookie or not self.phone:
            raise AppCredentialError('账号缺少 APP 凭据，请重新验证。', login_required=True)
        with self._scoped_transport() as client:
            if self.xk == 'null' or not self.xk:
                self.initialize()
            _, value, _ = self.call(REFRESH_PATH, {'cellNum':self.phone})
            code = str(value.get('retCode','unknown'))
            if code == '410000' or code in SESSION_DEAD_CODES:
                _AUTO_LOGIN_CACHE.pop(self.phone, None)
            renew = code == '410000' or (force_identity and code == '000000')
            if (renew or code in SESSION_DEAD_CODES) and self.xk not in ('null', '', None):
                # 会话被超时、或被手机重新登录作废：先按设备身份就地现签——
                # 现签不是登录事件，不会把手机的活会话顶掉。
                try:
                    return self.re_sign()
                except AppCredentialError as error:
                    if not self.refresh_token:
                        if error.login_required:
                            raise
                        raise AppCredentialError('账号会话已失效，且设备身份被官方拒绝，请重新验证一次。',
                                                 code=error.code, login_required=True) from error
                    renew = True  # 设备身份不被接受时，退回 refreshToken 续期
            if renew:
                if not self.refresh_token:
                    message = '账号缺少身份续期凭据，请重新验证一次。' if force_identity and code == '000000' else '旧 APP 会话已超时，且旧版记录缺少续期凭据，请重新验证一次。'
                    raise AppCredentialError(message, code=code, login_required=True)
                cookies = getattr(client, "cookies", None)
                clear = getattr(cookies, "clear", None)
                if callable(clear):
                    clear()
                _, value, _ = self.call(AUTH_REFRESH_PATH, {
                    'cellNum':encrypt_phone(self.phone), 'imei':'', 'devToken':'', 'sendSmsFlag':'0',
                    'loginType':'80028' if 'sessiontype=' in self.cookie.lower() else '60028',
                    'refreshToken':self.refresh_token, 'pageUrl':'ZF10000', 'channelId':'1', 'reqSource':'appStart',
                })
                code = str(value.get('retCode','unknown'))
            elif code in SESSION_DEAD_CODES and self.xk not in ('null', '', None):
                # 会话被官方作废（常见原因：手机重新登录把本会话顶掉）：
                # 用这台设备的身份就地现签，不做凭证登录、不发短信，就不会反顶手机。
                _AUTO_LOGIN_CACHE.pop(self.phone, None)
                return self.re_sign()
        if code != '000000':
            required = code in {'410000','420000','400007','220230','214265','214100','214101','214102'}
            safe_code = code if re.fullmatch(r'[A-Za-z0-9_-]{1,32}',code) else 'unknown'
            message = DEAD_CODE_HINTS.get(safe_code) or ('官方要求重新验证账号' if required else 'APP 自动续期暂未完成，将自动重试')
            raise AppCredentialError(f'{message}（{safe_code}）。',code=safe_code,login_required=required)
        self.capture_profile(value)
        self.refreshed_at = time.time()
        self.app_authenticated = True
        return self.cookie

    @staticmethod
    def require_success(value: dict, action: str):
        code = str(value.get("retCode", "unknown"))
        if code != "000000":
            # Provider descriptions can contain account information. Do not
            # pass them to the browser or logs; retain only a bounded code.
            safe_code = code if re.fullmatch(r"[A-Za-z0-9_-]{1,32}", code) else "unknown"
            if code == '213010' and action == '登录':
                raise AppLoginError('短信验证码校验未通过（213010），请核对最近收到的验证码。', code=safe_code)
            if code == SLIDER_REQUIRED_CODE:
                message = (SLIDER_REQUIRED_MESSAGE if action == '登录' else
                           f'中国移动{action}要求额外安全验证（214100），本次操作未完成，请稍后主动重试。')
                raise AppLoginError(message, code=safe_code)
            if code in ("214101", "214102"):
                raise AppLoginError(f"中国移动 APP {action}未通过（{safe_code}），请在官方 APP 核对账号及验证提示后再试。", code=safe_code)
            raise AppLoginError(f"中国移动{action}未通过（{safe_code}）。请检查输入，勿连续重试。", code=safe_code)

    def sms_status(self, *, reused=False):
        age = time.monotonic() - self.sms_sent_at
        return {'sent': True, 'phone_masked': self.phone[:3]+'****'+self.phone[-4:],
                'sms_request_id': self.sms_request_id, 'sms_reused': reused,
                'slider_required': self.slider_required,
                'challenge': self.slider_challenge(),
                'app_login_complete': self.app_authenticated,
                'retry_after': max(0, ceil(SMS_COOLDOWN_SECONDS-age)),
                'expires_in': max(0, ceil(SMS_VALID_SECONDS-age))}

    def slider_challenge(self):
        if self.slider_challenge_id and time.monotonic() - self.sms_sent_at < SMS_VALID_SECONDS:
            return {'id': self.slider_challenge_id, 'app_id': LOGIN_CAPTCHA_APP_ID}
        return None

    def send_sms(self, phone: str):
        if not isinstance(phone, str) or not re.fullmatch(r"1[3-9][0-9]{9}", phone):
            raise AppLoginError("请输入正确的 11 位手机号。")
        retry_after = ceil(SMS_COOLDOWN_SECONDS - (time.monotonic()-self.sms_sent_at))
        if self.sms_sent_at and retry_after > 0:
            raise AppLoginError('验证码发送间隔为 60 秒，请稍候。', code='SMS_COOLDOWN', retry_after=retry_after)
        # Record the attempt before sending: a network timeout may still have
        # delivered the SMS, so never automatically retry a send request.
        self.sms_sent_at = time.monotonic()
        if phone != self.phone or self.app_authenticated:
            self.cookie = ""
        self.app_authenticated = False
        self.phone = ""
        self.sms_request_id = ''
        self.slider_required = False
        self.slider_challenge_id = ''
        self.slider_login_body = {}
        with self._scoped_transport():
            if not self.initialized_at or time.monotonic() - self.initialized_at > 600:
                self.initialize()
            _, value, _ = self.call(SEND_SMS_PATH, {"cellNum": phone, "pageUrl": "LL0001", "channelId": "1"})
        self.require_success(value, "发送验证码")
        self.phone = phone
        self.sms_request_id = secrets.token_urlsafe(18)
        return self.sms_status()

    def login(self, phone: str, code: str, *, risk_token='', challenge_id='') -> str:
        if not self.phone or phone != self.phone:
            raise AppLoginError("请先向该手机号发送验证码。")
        if self.app_authenticated and self.cookie:
            return self.cookie
        if time.monotonic() - self.sms_sent_at >= SMS_VALID_SECONDS:
            self.phone = ""
            self.slider_challenge_id = ''
            self.slider_login_body = {}
            raise AppLoginError("验证码已超过 10 分钟，请重新获取。", code='SMS_EXPIRED')
        if not isinstance(risk_token, str) or len(risk_token) > 4096 or not isinstance(challenge_id, str):
            raise AppLoginError('滑块验证参数无效，请重新完成验证。', code='INVALID_CAPTCHA')
        if risk_token:
            if not self.slider_challenge_id or challenge_id != self.slider_challenge_id:
                raise AppLoginError('这次滑块验证已失效，请使用当前账号的验证。', code='CAPTCHA_FLOW_CHANGED')
            body = {**self.slider_login_body, 'riskToken': risk_token}
            # Consume before sending. A timeout must not replay this login.
            self.slider_challenge_id = ''
            self.slider_login_body = {}
        else:
            if self.slider_required:
                message = SLIDER_REQUIRED_MESSAGE if self.slider_challenge_id else '本次滑块登录已停止，请稍后主动重新获取验证码。'
                raise AppLoginError(message, code=SLIDER_REQUIRED_CODE, challenge=self.slider_challenge())
            if not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
                raise AppLoginError("请输入 6 位短信验证码。")
            body = {"cellNum": encrypt_phone(phone), "verifyCode": code, "imei": "", "sendSmsFlag": "0", "devToken": "", "pageUrl": "LL0001", "channelId": "1"}
        try:
            _, value, _ = self.call(LOGIN_PATH, body)
        except AppLoginError as exc:
            if risk_token:
                raise AppLoginError('验证后的登录结果未确认，已停止重复提交。请稍后主动重新获取验证码再登录。', code='LOGIN_RESULT_UNKNOWN') from exc
            raise
        self.slider_required = str(value.get('retCode')) == SLIDER_REQUIRED_CODE
        if self.slider_required:
            if not risk_token:
                self.slider_challenge_id = secrets.token_urlsafe(24)
                self.slider_login_body = body
            message = SLIDER_REQUIRED_MESSAGE if not risk_token else '官方未通过本次滑块验证，已停止继续提交。请稍后主动重新获取验证码。'
            raise AppLoginError(message, code=SLIDER_REQUIRED_CODE, challenge=self.slider_challenge())
        self.require_success(value, "登录")
        if not self.cookie or "JSESSIONID=" not in self.cookie:
            if risk_token:
                self.slider_required = True
                raise AppLoginError('官方已处理验证后的登录，但未返回可核对的 APP 会话，已停止重复提交。', code='LOGIN_RESULT_UNKNOWN')
            raise AppLoginError("登录响应缺少 APP 会话，无法连接灵犀。")
        self.app_authenticated = True
        self.capture_profile(value)
        self.adopt_device_identity()
        self.refreshed_at = time.time()
        return self.cookie
