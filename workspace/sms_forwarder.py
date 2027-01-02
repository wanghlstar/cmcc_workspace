"""SmsForwarder webhook receiver: configuration, signature verification and local message store.

配置保存在统一数据目录的 sms-forwarder.json，短信保存在 sms-forwarder.sqlite3。
所有时间游标使用 Unix epoch 秒（UTC 基准，float，与 time.time() 一致），
短信自带的 timestamp 支持秒/毫秒，换算后保存在 sent_at；显示时区由前端决定。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import math
import os
import re
import sqlite3
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import unquote

from runtime_paths import DATA_DIR

DEFAULT_PATH = '/sms/forwarder'
DEFAULT_MAX_SKEW_SECONDS = 300
DEFAULT_RETAIN_HOURS = 24
MIN_SKEW_SECONDS, MAX_SKEW_SECONDS = 30, 86400
MIN_RETAIN_HOURS, MAX_RETAIN_HOURS = 1, 720
MAX_SECRET_LENGTH = 512
MAX_TEXT_LENGTH = 4096
MAX_MESSAGES_PER_PHONE = 200
MAX_RAW_LENGTH = 2048
CONFIG_FILENAME = 'sms-forwarder.json'
DATABASE_FILENAME = 'sms-forwarder.sqlite3'
_SAFE_PATH = re.compile(r'^/[A-Za-z0-9._~/-]{1,120}$')
_RESERVED_PREFIXES = ('/api', '/static', '/access', '/_ui', '/_desktop', '/recharge', '/favicon.ico')
# SmsForwarder 的 {{FROM}} 是短信发件号码（10086、1069…），不是收信本机号，
# 官方模板也没有收信号码变量；本机号必须由 Webhook 模板的 phone 字段或卡槽映射给出。
_PHONE_FALLBACK_FIELDS = (
    'phone', 'number', 'sim_info', 'sim', 'sim1', 'sim2',
    'card', 'card_name', 'sim_slot', 'card_slot', 'slot', 'alias',
)
_last_manager = None
_default_manager = None
_default_manager_dir = None
_default_lock = threading.Lock()


class SmsForwarderError(ValueError):
    def __init__(self, message, *, status=400, code='SMS_FORWARDER_INVALID'):
        super().__init__(message)
        self.status = status
        self.code = code


# ---------------------------------------------------------------- 字段解析与签名

def normalize_phone(value):
    """把 +86/86/空格/连字符号码归一为 11 位；混合文本中尝试提取 11 位手机号。"""
    if value is None or isinstance(value, bool):
        return ''
    text = str(value).strip()
    if not text:
        return ''
    compact = re.sub(r'[\s\-()（）]', '', text)
    if compact.startswith('+'):
        compact = compact[1:]
    if compact.startswith('0086') and len(compact) == 15:
        compact = compact[4:]
    elif compact.startswith('86') and len(compact) == 13:
        compact = compact[2:]
    if re.fullmatch(r'1[3-9]\d{9}', compact):
        return compact
    match = re.search(r'(?<!\d)(?:\+?86)?(1[3-9]\d{9})(?!\d)', compact)
    return match.group(1) if match else ''


def _raw_timestamp_text(value):
    if value is None or isinstance(value, bool):
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _timestamp_epoch(value):
    """秒/毫秒时间戳转为 epoch 秒；无法解析返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    if number >= 1e11:
        number /= 1000.0
    return number


def _signature_digest(secret, raw_timestamp):
    message = f'{raw_timestamp}\n{secret}'.encode('utf-8')
    return hmac.new(str(secret).encode('utf-8'), message, hashlib.sha256).digest()


def build_signature(secret, raw_timestamp):
    """SmsForwarder 官方签名：Base64(HMAC_SHA256(secret, raw_timestamp + "\\n" + secret))。"""
    return base64.b64encode(_signature_digest(secret, raw_timestamp)).decode('ascii')


def verify_signature(secret, raw_timestamp, sign):
    """验签；sign 允许经过一次 URL 编码，标准与 urlsafe base64 视为等价。"""
    if not secret or raw_timestamp in (None, '') or not sign:
        return False
    expected = _signature_digest(secret, raw_timestamp)
    raw_sign = str(sign).strip()
    if not raw_sign:
        return False
    candidates = [raw_sign, unquote(raw_sign)]
    for value in list(candidates):
        if ' ' in value:
            candidates.append(value.replace(' ', '+'))
    for candidate in candidates:
        normalized = candidate.strip().replace('-', '+').replace('_', '/')
        normalized += '=' * (-len(normalized) % 4)
        try:
            decoded = base64.b64decode(normalized.encode('ascii'), validate=True)
        except (binascii.Error, ValueError, UnicodeEncodeError):
            continue
        if hmac.compare_digest(decoded, expected):
            return True
    return False


def _dedupe_key(phone, sender, text, raw_timestamp):
    payload = '\x00'.join((phone, sender, text, raw_timestamp)).encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def _raw_payload_text(raw):
    if raw is None:
        return ''
    if isinstance(raw, dict):
        cleaned = {key: value for key, value in raw.items()
                   if str(key).lower() not in ('secret', 'password', 'token', 'sign')}
        try:
            text = json.dumps(cleaned, ensure_ascii=False, sort_keys=True, default=str)
        except (TypeError, ValueError):
            text = str(cleaned)
    elif isinstance(raw, str):
        text = raw
    else:
        text = str(raw)
    return text[:MAX_RAW_LENGTH]


def _validate_path(value):
    if not isinstance(value, str):
        raise SmsForwarderError('Webhook 路径必须是字符串。')
    path = value.strip()
    if len(path) > 1 and path.endswith('/'):
        path = path[:-1]
    if not path.startswith('/') or not _SAFE_PATH.fullmatch(path):
        raise SmsForwarderError('Webhook 路径只能包含字母、数字和 . _ ~ / -，并以 / 开头。')
    if '//' in path or '..' in path:
        raise SmsForwarderError('Webhook 路径不能包含 .. 或连续斜杠。')
    if path == '/':
        raise SmsForwarderError('Webhook 路径不能是根路径。')
    lowered = path.lower()
    for prefix in _RESERVED_PREFIXES:
        if lowered == prefix or lowered.startswith(prefix + '/'):
            raise SmsForwarderError('Webhook 路径不能与工具台现有路由冲突。')
    return path


def _validate_bool(value, label):
    if not isinstance(value, bool):
        raise SmsForwarderError(f'{label}必须是布尔值。')
    return value


def _validate_int(value, label, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise SmsForwarderError(f'{label}必须是 {low} 至 {high} 的整数。')
    return value


# ---------------------------------------------------------------- 存储

class SmsForwarderStore:
    """配置与短信的线程安全本地存储，可脱离 Flask 独立读取。"""

    def __init__(self, data_dir=None, *, now=None):
        self.data_dir = Path(data_dir) if data_dir is not None else DATA_DIR
        self.now = now or time.time
        self._lock = threading.RLock()
        self.config_path = self.data_dir / CONFIG_FILENAME
        self.db_path = self.data_dir / DATABASE_FILENAME
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._config = self._load_config()
        self._init_database()

    # ---- 配置

    @staticmethod
    def _default_config():
        return {
            'enabled': False,
            'path': DEFAULT_PATH,
            'secret': '',
            'require_signature': True,
            'max_skew_seconds': DEFAULT_MAX_SKEW_SECONDS,
            'retain_hours': DEFAULT_RETAIN_HOURS,
        }

    def _load_config(self):
        config = self._default_config()
        try:
            raw = self.config_path.read_text('utf-8')
            saved = json.loads(raw)
        except (OSError, ValueError):
            return config
        if not isinstance(saved, dict):
            return config
        if isinstance(saved.get('enabled'), bool):
            config['enabled'] = saved['enabled']
        if isinstance(saved.get('path'), str):
            try:
                config['path'] = _validate_path(saved['path'])
            except SmsForwarderError:
                pass
        if isinstance(saved.get('secret'), str):
            config['secret'] = saved['secret'][:MAX_SECRET_LENGTH]
        if isinstance(saved.get('require_signature'), bool):
            config['require_signature'] = saved['require_signature']
        skew = saved.get('max_skew_seconds')
        if isinstance(skew, int) and not isinstance(skew, bool) and MIN_SKEW_SECONDS <= skew <= MAX_SKEW_SECONDS:
            config['max_skew_seconds'] = skew
        retain = saved.get('retain_hours')
        if isinstance(retain, int) and not isinstance(retain, bool) and MIN_RETAIN_HOURS <= retain <= MAX_RETAIN_HOURS:
            config['retain_hours'] = retain
        return config

    def _save_config(self):
        payload = json.dumps(self._config, ensure_ascii=False, indent=2)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix='.sms-forwarder-', suffix='.tmp', dir=str(self.data_dir))
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, self.config_path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    @staticmethod
    def _public_config(config):
        return {
            'enabled': bool(config['enabled']),
            'path': config['path'],
            'configured': bool(config['secret']),
            'require_signature': bool(config['require_signature']),
            'max_skew_seconds': int(config['max_skew_seconds']),
            'retain_hours': int(config['retain_hours']),
        }

    def get_config(self):
        with self._lock:
            return self._public_config(self._config)

    def update_config(self, payload):
        if not isinstance(payload, dict):
            raise SmsForwarderError('配置格式无效。')
        allowed = {'enabled', 'path', 'secret', 'require_signature', 'max_skew_seconds', 'retain_hours', 'clear_secret'}
        unknown = set(payload) - allowed
        if unknown:
            raise SmsForwarderError('包含不支持的配置项：' + '、'.join(sorted(unknown)))
        with self._lock:
            updated = dict(self._config)
            if 'enabled' in payload:
                updated['enabled'] = _validate_bool(payload['enabled'], '启用开关')
            if 'path' in payload:
                updated['path'] = _validate_path(payload['path'])
            if 'require_signature' in payload:
                updated['require_signature'] = _validate_bool(payload['require_signature'], '强制签名')
            if 'max_skew_seconds' in payload:
                updated['max_skew_seconds'] = _validate_int(
                    payload['max_skew_seconds'], '时钟偏差', MIN_SKEW_SECONDS, MAX_SKEW_SECONDS)
            if 'retain_hours' in payload:
                updated['retain_hours'] = _validate_int(
                    payload['retain_hours'], '保留小时', MIN_RETAIN_HOURS, MAX_RETAIN_HOURS)
            clear = payload.get('clear_secret', False)
            if not isinstance(clear, bool):
                raise SmsForwarderError('clear_secret 必须是布尔值。')
            secret = payload.get('secret')
            if clear:
                updated['secret'] = ''
            elif secret is not None:
                if not isinstance(secret, str):
                    raise SmsForwarderError('签名密钥必须是字符串。')
                if len(secret) > MAX_SECRET_LENGTH:
                    raise SmsForwarderError(f'签名密钥不能超过 {MAX_SECRET_LENGTH} 个字符。')
                if secret != '':
                    updated['secret'] = secret
            self._config = updated
            self._save_config()
            return self._public_config(updated)

    @property
    def webhook_path(self):
        with self._lock:
            return self._config['path']

    def is_webhook_path(self, path):
        if not isinstance(path, str):
            return False
        candidate = path.rstrip('/') or '/'
        with self._lock:
            return candidate == self._config['path']

    # ---- 数据库

    def _connect(self):
        connection = sqlite3.connect(str(self.db_path), timeout=15)
        connection.row_factory = sqlite3.Row
        return connection

    def _init_database(self):
        with self._lock, closing(self._connect()) as connection, connection:
            connection.execute(
                'CREATE TABLE IF NOT EXISTS messages ('
                ' id INTEGER PRIMARY KEY AUTOINCREMENT,'
                ' phone TEXT NOT NULL,'
                ' sender TEXT NOT NULL DEFAULT \'\','
                ' text TEXT NOT NULL,'
                ' raw_timestamp TEXT NOT NULL DEFAULT \'\','
                ' sent_at REAL NOT NULL,'
                ' received_at REAL NOT NULL,'
                ' dedupe_key TEXT NOT NULL DEFAULT \'\','
                ' raw TEXT NOT NULL DEFAULT \'\''
                ')')
            connection.execute('CREATE INDEX IF NOT EXISTS idx_messages_phone_received ON messages(phone, received_at)')
            connection.execute('CREATE INDEX IF NOT EXISTS idx_messages_received ON messages(received_at)')
            connection.execute('CREATE INDEX IF NOT EXISTS idx_messages_dedupe ON messages(dedupe_key, received_at)')

    @staticmethod
    def _prune(connection, cutoff):
        connection.execute('DELETE FROM messages WHERE received_at < ?', (cutoff,))

    @staticmethod
    def _prune_phone(connection, phone):
        connection.execute(
            'DELETE FROM messages WHERE id IN ('
            ' SELECT id FROM messages WHERE phone = ? ORDER BY received_at DESC, id DESC LIMIT -1 OFFSET ?'
            ')',
            (phone, MAX_MESSAGES_PER_PHONE))

    @staticmethod
    def _row_to_record(row):
        return {
            'id': row['id'],
            'phone': row['phone'],
            'sender': row['sender'],
            'text': row['text'],
            'timestamp': row['raw_timestamp'],
            'sent_at': row['sent_at'],
            'received_at': row['received_at'],
        }

    def receive(self, phone, sender, text, timestamp='', raw=None):
        """写入一条短信；同一 phone+sender+content+raw timestamp 在保留窗口内幂等。"""
        normalized = normalize_phone(phone) or str(phone or '').strip()
        if not normalized:
            raise SmsForwarderError('无法识别手机号码。')
        sender_text = '' if sender is None else str(sender).strip()[:128]
        body = '' if text is None else str(text)
        if len(body) > MAX_TEXT_LENGTH:
            body = body[:MAX_TEXT_LENGTH]
        raw_timestamp = _raw_timestamp_text(timestamp)
        now_epoch = float(self.now())
        sent_at = _timestamp_epoch(raw_timestamp)
        if sent_at is None:
            sent_at = now_epoch
        # 仅对带原始时间戳的消息做重放去重；无时间戳消息按到达时间自然区分
        dedupe_key = _dedupe_key(normalized, sender_text, body, raw_timestamp) if raw_timestamp else ''
        raw_text = _raw_payload_text(raw)
        with self._lock:
            retain_seconds = int(self._config['retain_hours']) * 3600
            cutoff = now_epoch - retain_seconds
            with closing(self._connect()) as connection, connection:
                self._prune(connection, cutoff)
                existing = None
                if dedupe_key:
                    existing = connection.execute(
                        'SELECT * FROM messages WHERE dedupe_key = ? AND received_at >= ? ORDER BY id DESC LIMIT 1',
                        (dedupe_key, cutoff)).fetchone()
                if existing is not None:
                    record = self._row_to_record(existing)
                    record['duplicate'] = True
                    return record
                cursor = connection.execute(
                    'INSERT INTO messages (phone, sender, text, raw_timestamp, sent_at, received_at, dedupe_key, raw)'
                    ' VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                    (normalized, sender_text, body, raw_timestamp, sent_at, now_epoch, dedupe_key, raw_text))
                message_id = cursor.lastrowid
                self._prune_phone(connection, normalized)
                row = connection.execute('SELECT * FROM messages WHERE id = ?', (message_id,)).fetchone()
                record = self._row_to_record(row)
                record['duplicate'] = False
                return record

    def prune(self):
        with self._lock:
            cutoff = float(self.now()) - int(self._config['retain_hours']) * 3600
            with closing(self._connect()) as connection, connection:
                self._prune(connection, cutoff)

    def recent(self, phone=None, since_epoch=None, limit=50):
        """按到达时间倒序返回记录；since_epoch 为 epoch 秒（与 received_at 比较）。"""
        try:
            limit_value = int(limit)
        except (TypeError, ValueError):
            limit_value = 50
        limit_value = max(1, min(limit_value, MAX_MESSAGES_PER_PHONE))
        clauses, params = [], []
        if phone not in (None, ''):
            clauses.append('phone = ?')
            params.append(normalize_phone(phone) or str(phone).strip())
        if since_epoch is not None:
            try:
                since_value = float(since_epoch)
            except (TypeError, ValueError):
                since_value = None
            if since_value is not None and math.isfinite(since_value):
                clauses.append('received_at >= ?')
                params.append(since_value)
        sql = 'SELECT * FROM messages'
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY received_at DESC, id DESC LIMIT ?'
        params.append(limit_value)
        with self._lock, closing(self._connect()) as connection:
            rows = connection.execute(sql, params).fetchall()
        return [self._row_to_record(row) for row in rows]

    def stats(self):
        with self._lock:
            with closing(self._connect()) as connection:
                total = connection.execute('SELECT COUNT(*) FROM messages').fetchone()[0]
                phones = connection.execute('SELECT COUNT(DISTINCT phone) FROM messages').fetchone()[0]
                latest = connection.execute('SELECT MAX(received_at) FROM messages').fetchone()[0]
            config = self._config
        return {
            'total': int(total or 0),
            'phones': int(phones or 0),
            'latest_received_at': float(latest) if latest is not None else None,
            'enabled': bool(config['enabled']),
            'configured': bool(config['secret']),
            'path': config['path'],
        }


# ---------------------------------------------------------------- Webhook 处理

class SmsForwarderManager(SmsForwarderStore):
    """存储 + webhook 验签/字段解析；路由层只负责从 Flask request 提取字段。"""

    def process_webhook(self, fields, source=''):
        if not isinstance(fields, dict):
            return 400, {'ok': False, 'error': '请求格式无效。'}
        with self._lock:
            config = dict(self._config)
        if not config['enabled']:
            return 403, {'ok': False, 'error': '短信转发接收已关闭。'}
        secret = config['secret']
        requires = bool(config['require_signature'] or secret)
        raw_timestamp = _raw_timestamp_text(fields.get('timestamp'))
        if requires:
            if not secret:
                return 403, {'ok': False, 'error': '已要求签名但尚未配置密钥。'}
            if not raw_timestamp:
                return 403, {'ok': False, 'error': '缺少签名时间戳。'}
            if not verify_signature(secret, raw_timestamp, fields.get('sign')):
                return 403, {'ok': False, 'error': '签名校验失败。'}
            sent_epoch = _timestamp_epoch(raw_timestamp)
            if sent_epoch is None:
                return 400, {'ok': False, 'error': '时间戳格式无效。'}
            if abs(float(self.now()) - sent_epoch) > int(config['max_skew_seconds']):
                return 403, {'ok': False, 'error': '时间戳偏差过大，已拒绝。'}
        sender_raw = fields.get('from')
        if sender_raw is None:
            sender_raw = fields.get('sender', '')
        sender = '' if sender_raw is None else str(sender_raw).strip()[:128]
        phone = ''
        for key in _PHONE_FALLBACK_FIELDS:
            value = fields.get(key)
            if value in (None, ''):
                continue
            phone = normalize_phone(value)
            if phone:
                break
        if not phone and sender:
            # 兼容旧配置：发件人本身就是 11 位手机号时（个人号转发）才回退到 from。
            phone = normalize_phone(sender)
        if not phone:
            return 400, {'ok': False, 'error': '无法识别收信本机号码：请在 Webhook 模板中加入 phone 字段（如 "phone":"13800138000"）；from 是发件人号码，不能作为本机号码。'}
        text = ''
        for key in ('content', 'msg', 'org_content'):
            value = fields.get(key)
            if value is None:
                continue
            if not isinstance(value, str):
                value = str(value)
            if value.strip():
                text = value
                break
        if not text:
            return 400, {'ok': False, 'error': '短信正文为空。'}
        if not sender:
            sender = phone
        try:
            record = self.receive(phone, sender, text, raw_timestamp, raw=fields)
        except SmsForwarderError as error:
            return 400, {'ok': False, 'error': str(error)}
        payload = {
            'ok': True,
            'duplicate': bool(record.get('duplicate')),
            'id': record['id'],
            'phone': record['phone'],
            'sender': record['sender'],
            'received_at': record['received_at'],
        }
        return 200, payload

    def self_test(self, phone=None, text=None):
        """用当前配置构造一条走完整验签/入库流程的测试短信，便于工具台联调。"""
        with self._lock:
            config = dict(self._config)
        if not config['enabled']:
            return 400, {'ok': False, 'error': '请先启用短信转发接收。'}
        target = normalize_phone(phone) or '13800138000'
        raw_timestamp = str(int(float(self.now()) * 1000))
        fields = {
            'phone': target,
            'from': '10086',
            'content': text or '【联调测试】您的验证码是 123456，5 分钟内有效。',
            'timestamp': raw_timestamp,
            'source': 'toolbox-test',
        }
        if config['secret']:
            fields['sign'] = build_signature(config['secret'], raw_timestamp)
        status, payload = self.process_webhook(fields, source='test')
        if status == 200:
            payload['message'] = '测试短信已写入本地记录。' if not payload.get('duplicate') else '测试短信与已有记录重复，未重复写入。'
        return status, payload


def is_public_path(path, app=None):
    """供访问门/CSRF 白名单使用：path 是否为当前配置的 webhook 路径。"""
    manager = None
    if app is not None:
        manager = app.extensions.get('sms_forwarder')
    if manager is None:
        manager = _last_manager
    if manager is not None:
        return manager.is_webhook_path(path)
    return path == DEFAULT_PATH


def validate_path(value):
    """公开的路径校验，供路由层在保存前做冲突检测。"""
    return _validate_path(value)


def set_default_manager(manager):
    """登记当前进程内活跃的 manager，供无 app 上下文的白名单判断复用。"""
    global _last_manager
    _last_manager = manager
    return manager


def open_default():
    """返回进程级共享的默认 manager（DATA_DIR）；路由与 sms_pool 共用同一实例。

    路由注册时已经登记了 app 使用的 manager，这里优先复用它，避免后台改完配置后
    取码或白名单仍读到另一个构造时快照的旧配置。
    """
    global _default_manager, _default_manager_dir
    target = Path(DATA_DIR)
    with _default_lock:
        current = _last_manager
        if isinstance(current, SmsForwarderManager) and Path(current.data_dir) == target:
            return current
        if _default_manager is None or _default_manager_dir != target:
            _default_manager = SmsForwarderManager(target)
            _default_manager_dir = target
        if _last_manager is None:
            set_default_manager(_default_manager)
        return _default_manager


def sign_request(secret, raw_timestamp):
    """返回可直接填进 SmsForwarder 的签名示例（时间戳与 sign）。"""
    timestamp = _raw_timestamp_text(raw_timestamp)
    return {'timestamp': timestamp, 'sign': build_signature(secret, timestamp)}
