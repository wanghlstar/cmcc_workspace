"""七日打卡页面 GrowingIO（gdp）埋点状态的纯 Python 实现。

官方页面在 body 里加载 gdp-full-H5.js 并调用
    gdp('init', '9e4e5fa7244c6b6e', 'aa410d5cd21666f5',
        {autotrack: false, host: 'jiguang.coc.10086.cn', scheme: 'https', compress: true})
登录成功后再调 gdp('setUserId', encryptedData)。https 页面下 SDK 用 Cookie 存储（domain=.10086.cn、
path=/），落盘键（已去掉 _gioenc 后缀）与取值规则：

    gdp_user_id                     gioenc-<Ft(uuid v4)>，3650 天
    <pid>_gdp_session_id            uuid v4，30 分钟
    <pid>_gdp_session_id_<sid>      true（本次会话已发 visit）
    <pid>_gdp_sequence_ids          {"globalKey":N,...}
    <pid>_gdp_cs1 / _gdp_gio_id     gioenc-<Ft(encryptedData)>

Ft 是逐字符 XOR 1（'AaZz@{' 保持不变），值写入 document.cookie 前统一过 converter.write
（encodeURIComponent 之后把 # $ & + , / : ; < = > ? @ [ ] ^ ` { | } 还原成字面量）。
这里只生成埋点状态；登录 Cookie、User-Token 仍归账号会话所有。
"""
import json
import re
import time
from urllib.parse import quote, unquote
from uuid import UUID, uuid4

PREFIX = '9e4e5fa7244c6b6e_gdp_'
DATASOURCE_ID = 'aa410d5cd21666f5'
SDK_VERSION = '3.8.3'
SESSION_SECONDS = 1800
VISITOR_SECONDS = 3650 * 86400
# 官方 localStorage 里的过期哨兵：+new Date(9999, 12)，浏览器时区 UTC+8。
FOREVER = 253402272000000
_KEEP = 'AaZz@{'
_WRITE_SAFE = "-_.!~*'()#$&+,/:;=?@[]^`{|}<>"
_UUID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')


def encode(value):
    """官方 Wt/Ft：gioenc- 前缀 + 逐字符 XOR 1。"""
    return 'gioenc-' + ''.join(char if char in _KEEP else chr(ord(char) ^ 1) for char in value)


def decode(value):
    """官方 Mt：去掉 gioenc- 前缀后再跑一次 Ft（XOR 1 是对合）。"""
    if not value.startswith('gioenc-'):
        return ''
    return ''.join(char if char in _KEEP else chr(ord(char) ^ 1) for char in value[7:])


def write(value):
    """官方 converter.write：encodeURIComponent 后保留 #$&+,/:;=?@[]^`{|}<> 字面量。"""
    return quote(value, safe=_WRITE_SAFE)


class SevenDayPageState:
    """按官方 SDK 语义生成页面 Cookie 与 localStorage（登录 Cookie 不动）。"""

    def __init__(self, saved, *, path, query, title, encrypted_data='', screen=(390, 844),
                 domain='dev.coc.10086.cn'):
        now = int(time.time())
        self.now = now
        cookies = {item['name']: item for item in saved or []
                   if isinstance(item, dict) and isinstance(item.get('name'), str)}

        def read(name):
            item = cookies.get(name) or {}
            expires = item.get('expires')
            if isinstance(expires, (int, float)) and expires <= now:
                return ''
            value = item.get('value')
            return unquote(value) if isinstance(value, str) else ''

        device = decode(read('gdp_user_id'))
        self.device = str(UUID(device)) if _UUID.fullmatch(device) else str(uuid4())
        session = read(PREFIX + 'session_id')
        self.new_session = not _UUID.fullmatch(session)
        self.session = str(uuid4()) if self.new_session else session
        sequence = {}
        raw = read(PREFIX + 'sequence_ids')
        if raw:
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict):
                sequence = {key: int(value) for key, value in parsed.items()
                            if isinstance(value, (int, float)) and not isinstance(value, bool)}
        if 'globalKey' not in sequence:
            sequence = {'globalKey': 1}
        if self.new_session:
            sequence['globalKey'] += 1
            sequence['VISIT'] = sequence.get('VISIT', 0) + 1
        sequence['globalKey'] += 1
        sequence['PAGE'] = sequence.get('PAGE', 0) + 1
        self.sequence = sequence
        self.alias = encode(str(encrypted_data)) if encrypted_data else ''
        common = {'appVersion': '1.0.0', 'dataSourceId': DATASOURCE_ID, 'deviceId': self.device,
                  'domain': domain, 'language': 'zh-CN', 'path': path, 'platform': 'web', 'query': query,
                  'screenHeight': int(screen[1]), 'screenWidth': int(screen[0]), 'sdkVersion': SDK_VERSION,
                  'sessionId': self.session, 'timestamp': int(time.time() * 1000), 'title': title}
        self.last_visit = ''
        if self.new_session:
            visit = {'eventType': 'VISIT', **common, 'gioId': self.alias, 'userId': self.alias,
                     'globalSequenceId': sequence['globalKey'], 'eventSequenceId': sequence['VISIT'],
                     'trackingId': 'g0'}
            self.last_visit = json.dumps(
                {'value': encode(json.dumps(visit, ensure_ascii=False, separators=(',', ':'))),
                 'expiredAt': FOREVER}, separators=(',', ':'))
            sequence['globalKey'] += 1
            sequence['VISIT'] += 1

    @property
    def local_storage(self):
        return {self.session + '_gdp_last_vst': self.last_visit} if self.last_visit else {}

    def cookies(self):
        values = [(PREFIX + 'session_id', self.session),
                  ('gdp_user_id', encode(self.device)),
                  (PREFIX + 'sequence_ids', json.dumps(self.sequence, separators=(',', ':'))),
                  (PREFIX + 'session_id_' + self.session, 'true')]
        if self.alias:
            values += [(PREFIX + 'cs1', self.alias), (PREFIX + 'gio_id', self.alias)]
        return [{'name': name, 'value': write(value), 'domain': '.10086.cn', 'path': '/',
                 'secure': False, 'httpOnly': False, 'hostOnly': False,
                 'expires': self.now + (SESSION_SECONDS if name == PREFIX + 'session_id' else VISITOR_SECONDS)}
                for name, value in values]

    @property
    def names(self):
        return {item['name'] for item in self.cookies()}
