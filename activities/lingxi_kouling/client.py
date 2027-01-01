"""Official Lingxi kouling red-packet protocol client (pure Python, dual-realm reuse).

Activity query realm: wx.10086.cn/qwhdhub (reuses shared qwhdmark:1021122301 cookie).
Lingxi chat submit realm: h.app.coc.10086.cn/lingxi/api/v1/chat (reuses shared authCode).
Award confirmation relies strictly on double-checked official activity records, never SSE text.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import html
import json
import re
import secrets
from urllib.parse import urlsplit
import uuid
import zlib

from features.checkin.client import CheckinClient, CheckinError
from features.lingxi.client import CHAT_URL, Account, LingxiError, chat as lingxi_chat, chat_lines, parse_sse
from workspace.feature_runtime import feature_running
from workspace.http_transport import CurlHttpVersion, RequestException, requests

ORIGIN = 'https://wx.10086.cn'
BASE = ORIGIN + '/qwhdhub'
ACTIVITY = '1126037461'
ENTRY = BASE + '/diy-client/' + ACTIVITY
INFO_PATH = '/diyActivity/info/' + ACTIVITY
API_PREFIX = '/api/diyLxRedPacket/diyLottery/'
SDK_APPKEY = 'zgydAppSDK'
RANDOM_CHARS = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghigklmnopqrstuvwxyz0123456789'
MAX_CONFIG_BYTES = 8 * 1024 * 1024

STATES = {
    'SUCCESS': '当前口令已发布',
    'WON': '本期已有获奖记录',
    'HAVE_NEW': '下期口令预告中',
    'NOT_HAVE_NEW': '当前尚未发布口令',
    'HAVE_NEW_OUT_TIME': '下期口令未到发布时间',
    'NOT_WON': '当前红包已抢完',
    'NO_STOCK': '当前红包已抢完',
    'DAY_TIMES_LIMITED': '今日参与次数已达上限',
    'MONTH_TIMES_LIMITED': '本月机会已达上限',
    # 官方 2026-12 起新增：非周二/周四的「猜口令日」不再发口令，queryLxWord 返回
    # CAN_ADVANCE，并把下一个活动日的提前抢时间放在 data / msg 里（形如 "12月24日09:50:00"）。
    'CAN_ADVANCE': '今日无口令（猜口令日），可先在灵犀参与猜口令',
}
TERMINAL_DAILY_CODES = frozenset({
    'WON',
    'NOT_WON',
    'NO_STOCK',
    'DAY_TIMES_LIMITED',
    'MONTH_TIMES_LIMITED',
})
WAITING_CODES = frozenset({'HAVE_NEW', 'NOT_HAVE_NEW', 'HAVE_NEW_OUT_TIME', 'CAN_ADVANCE'})
# 官方在等待态里把「下期发布时间」塞在 data / msg 里，可能是对象字段，也可能直接是
# "12月15日10:00:00" 这样的字符串；这里统一收拢成候选文本。
_RELEASE_KEYS = ('nextStartTime', 'nextTime', 'startTime', 'publishTime', 'releaseTime', 'outTime')


def release_text(raw: dict) -> str:
    """从官方等待态响应里取出「下期发布时间」的原始文本，取不到返回空串。"""
    if not isinstance(raw, dict):
        return ''
    candidates = []
    data = raw.get('data')
    if isinstance(data, dict):
        candidates.extend(data.get(key) for key in _RELEASE_KEYS)
    elif isinstance(data, str):
        candidates.append(data)
    candidates.extend(raw.get(key) for key in ('msg', 'message'))
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return ''


@dataclass(frozen=True)
class ChatSendResult:
    status_code: int = 0
    auth_rejected: bool = False
    stream_error: str = ''
    reply_preview: str = ''


def _valid_identifier(value, label: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise CheckinError(f'{label}格式不正确。', 'UPSTREAM_FORMAT', 409)
    text = str(value).strip()
    if not text or '\r' in text or '\n' in text:
        raise CheckinError(f'{label}缺失或格式不正确。', 'UPSTREAM_FORMAT', 409)
    return text


def _decompress_config(raw: str) -> dict:
    try:
        config = json.loads(raw)
    except ValueError:
        try:
            compressed = base64.b64decode(raw, validate=True)
            decompressor = zlib.decompressobj()
            expanded = decompressor.decompress(compressed, MAX_CONFIG_BYTES + 1)
            if len(expanded) > MAX_CONFIG_BYTES or not decompressor.eof or decompressor.unconsumed_tail:
                raise CheckinError('灵犀活动页面配置体积超限，已停止解析。', 'CONFIG_TOO_LARGE', 409)
            config = json.loads(expanded.decode('utf-8'))
        except CheckinError:
            raise
        except (ValueError, zlib.error, UnicodeDecodeError):
            raise CheckinError('灵犀活动页面配置无法解析。', 'CONFIG_INVALID', 409) from None
    if not isinstance(config, dict) or not isinstance(config.get('pages'), list):
        raise CheckinError('灵犀活动页面列表格式不正确。', 'CONFIG_INVALID', 409)
    return config


def parse_campaign_config(data: dict) -> dict:
    """Extract the unique diyLxRedPacket elementId and optional rules from activityPageConfigJson."""
    if not isinstance(data, dict) or not isinstance(data.get('activityPageConfigJson'), str):
        raise CheckinError('灵犀活动页面配置格式不正确。', 'CONFIG_INVALID', 409)
    config = _decompress_config(data['activityPageConfigJson'])
    pending = []
    for page in config['pages']:
        if not isinstance(page, dict) or not isinstance(page.get('elements'), list):
            raise CheckinError('灵犀活动页面元素格式不正确。', 'CONFIG_INVALID', 409)
        pending.extend(page['elements'])

    found_ids: list[str] = []
    rules_text = ''
    while pending:
        element = pending.pop()
        if not isinstance(element, dict) or not isinstance(element.get('children', []), list):
            raise CheckinError('灵犀活动页面元素格式不正确。', 'CONFIG_INVALID', 409)
        name = element.get('componentName')
        if name == 'diyLxRedPacket':
            found_ids.append(_valid_identifier(element.get('elementId'), '灵犀口令红包组件 ID'))
        elif name == 'activityRulesWindow' and not rules_text:
            content = (element.get('pluginProps') or {}).get('content')
            if isinstance(content, str) and content.strip():
                cleaned = html.unescape(re.sub(r'<[^>]+>', '\n', content))
                rules_text = re.sub(r'\n\s*\n+', '\n\n', cleaned).strip()
        pending.extend(element.get('children', []))

    if len(found_ids) != 1:
        raise CheckinError('当前页面没有唯一的灵犀口令红包组件，已停止查询。', 'COMPONENT_CHANGED', 409)

    template = data.get('templateActivity') if isinstance(data.get('templateActivity'), dict) else {}
    title = str(template.get('name') or '灵犀口令红包').strip() or '灵犀口令红包'
    return {'title': title, 'component_id': found_ids[0], 'rules': rules_text}


def extract_record_keys(records: list) -> list[frozenset[str]]:
    """Validate win records and return per-record unique id/esId token sets."""
    if not isinstance(records, list) or any(not isinstance(record, dict) for record in records):
        raise CheckinError('灵犀奖品记录格式不正确。', 'UPSTREAM_FORMAT', 409)
    result: list[frozenset[str]] = []
    seen: set[str] = set()
    for record in records:
        keys: set[str] = set()
        for field in ('id', 'esId'):
            value = record.get(field)
            if value is None:
                continue
            token = f'{field}:{_valid_identifier(value, "灵犀奖品记录 ID")}'
            keys.add(token)
        if not keys or keys & seen:
            raise CheckinError('灵犀奖品缺少唯一记录 ID，停止参与或记奖。', 'INVALID_RECORD_ID', 409)
        seen.update(keys)
        result.append(frozenset(keys))
    return result


def flatten_record_keys(records: list) -> list[str]:
    return sorted({token for keys in extract_record_keys(records) for token in keys})


def normalize_prize_record(record: dict) -> dict:
    return {
        'id': str(record.get('id') if record.get('id') is not None else ''),
        'esId': str(record.get('esId') if record.get('esId') is not None else ''),
        'prizeName': str(record.get('prizeName') or record.get('name') or '官方未提供奖品名称'),
        'winTime': str(record.get('winTime') or record.get('winAt') or record.get('createTime') or ''),
        'useStatus': str(record.get('useStatus') or ''),
        'lxWord': str(record.get('lxWord') or ''),
    }


_WORD_PATTERNS = (
    re.compile(r'口令(?:就是|是|为|[:：])\s*[「“"\'『【#＃]*([^\s，。！？、；：,.!?;:"“”\'「」『』（）()【】\[\]{}<>《》#＃]{2,24})'),
    re.compile(r'(?:谜底|答案)(?:就是|是|为|[:：])\s*[「“"\'『【#＃]*([^\s，。！？、；：,.!?;:"“”\'「」『』（）()【】\[\]{}<>《》#＃]{2,24})'),
    re.compile(r'(?:口令|谜底|答案)[^「“"\'『【#＃]{0,16}[「“"\'『【#＃]([^」”"\'』】#＃\r\n]{2,24})'),
    re.compile(r'[#＃]([^\s#＃，。！？、；：,.!?;:"“”\'「」『』（）()【】\[\]{}<>《》]{1,24})[#＃]?'),
)
_ALLOWED_WORD_RE = re.compile(r'^[\u4e00-\u9fffA-Za-z0-9]{1,24}$')
_GENERIC_WORDS = frozenset({'口令', '猜口令', '今日口令', '本期口令', '活动口令', '口令红包', '灵犀口令'})


def _parse_card_dict(card):
    if isinstance(card, dict):
        return card
    if isinstance(card, str) and card.strip():
        try:
            parsed = json.loads(card)
        except ValueError:
            return None
        if isinstance(parsed, str):
            try:
                parsed = json.loads(parsed)
            except ValueError:
                return None
        return parsed if isinstance(parsed, dict) else None
    return None


def kouling_from_card(card) -> dict:
    """Read the official CardPasswordPacket option list, if present."""
    parsed = _parse_card_dict(card)
    if not parsed or str(parsed.get('cardNumber') or '') != 'CardPasswordPacket':
        return {}
    data = parsed.get('data') if isinstance(parsed.get('data'), dict) else {}
    options = data.get('pwdList') if isinstance(data.get('pwdList'), list) else []
    choices, words = [], []
    for option in options:
        if not isinstance(option, dict):
            continue
        text = str(option.get('text') or '').strip()
        return_text = str(option.get('returnText') or '').strip()
        if text and text not in words:
            words.append(text)
            choices.append({'text': text, 'return_text': return_text})
    return {'word': words[0] if words else '',
            'return_text': choices[0]['return_text'] if choices else '',
            'candidates': words, 'options': choices}


def recognize_kouling_word(text: str, cards: list | None = None) -> dict:
    """Extract the kouling password from a Lingxi guess-password reply.

    Official CardPasswordPacket options take priority; plain text/card content
    is scanned as a fallback. Never invents a word when none is present.
    """
    sources = [str(text or '')]
    for card in cards or []:
        if isinstance(card, str) and card.strip():
            sources.append(card)
    candidates: list[str] = []
    seen: set[str] = set()
    return_text = ''
    options: list[dict] = []

    def add(value) -> None:
        word = re.sub(r'\s+', '', str(value or '')).strip('「」『』“”"\'#＃【】[]《》')
        if not (2 <= len(word) <= 24) or word in _GENERIC_WORDS:
            return
        if any(ch in word for ch in ('\r', '\n')) or not _ALLOWED_WORD_RE.fullmatch(word):
            return
        if word not in seen:
            seen.add(word)
            candidates.append(word)

    for card in cards or []:
        card_info = kouling_from_card(card)
        if card_info:
            return_text = card_info['return_text']
            options = card_info.get('options') or []
            for word in card_info['candidates']:
                add(word)
            if candidates:
                return {'word': candidates[0], 'candidates': candidates,
                        'return_text': return_text, 'options': options}

    for source in sources:
        cleaned = re.sub(r'<[^>]+>', ' ', source).replace('\\n', ' ').strip()
        for pattern in _WORD_PATTERNS:
            for match in pattern.finditer(cleaned):
                add(match.group(1))
        if not candidates:
            compact = re.sub(r'\s+', '', cleaned)
            if 2 <= len(compact) <= 12 and _ALLOWED_WORD_RE.fullmatch(compact) and compact not in _GENERIC_WORDS:
                add(compact)
    return {'word': candidates[0] if candidates else '', 'candidates': candidates,
            'return_text': return_text, 'options': options}


def collect_lingxi_chat(auth_code: str, message: str, *, session_id: str = '', max_chars: int = 200_000) -> dict:
    """Send one plain Lingxi chat message and collect its full text/card reply."""
    account = Account(auth_code=auth_code, verified=True, session_id=session_id or secrets.token_hex(16))
    parts: list[str] = []
    cards: list[str] = []
    error = ''
    auth_rejected = False
    total = 0
    try:
        for event in lingxi_chat(account, message):
            kind = event.get('type')
            if kind == 'delta':
                chunk = str(event.get('text', ''))
                if total < max_chars:
                    parts.append(chunk)
                    total += len(chunk)
            elif kind == 'card' and len(cards) < 4:
                cards.append(json.dumps(event.get('content'), ensure_ascii=False)[:12000])
    except LingxiError as exc:
        auth_rejected = bool(exc.authentication)
        error = str(exc)
    except RequestException as exc:
        error = f'灵犀聊天连接中断（{type(exc).__name__}）'
    return {
        'text': ''.join(parts).strip(),
        'cards': cards,
        'session_id': account.session_id,
        'auth_rejected': auth_rejected,
        'error': error,
    }


def _random_id(count: int) -> str:
    return ''.join(secrets.choice(RANDOM_CHARS) for _ in range(count))


def build_chat_payload(word: str, *, session_id: str = '', app_key: str = '') -> dict:
    """Build the official type=100 Auto chat payload for the Lingxi kouling entry."""
    ext = {
        'screenState': '0',
        'entranceType': '前置触点-灵犀口令红包',
        'envClass': '灵犀口令红包首页',
        'pCode': 'P00000146120',
        'userAsk': word,
        'messageType': 'recommend',
    }
    scene = {
        'brand': '',
        'initPageUrl': '',
        'latestPageUrl': '',
        'pageTitle': '',
        'pageType': '',
        'ext': ext,
    }
    if app_key:
        scene['appKey'] = app_key
    return {
        'sessionId': session_id or _random_id(32),
        'msg': word,
        'type': 100,
        'requestId': str(uuid.uuid4()),
        'tokenId': '',
        'extInfo': {
            'callId': 'lingxi' + _random_id(26),
            'device': {
                'netType': '',
                'osType': '',
                'appVersion': '',
                'phoneBrand': '',
            },
            'scene': scene,
            'productExplain': [],
            'orderExplain': [],
            'location': {},
            'uiState': 'FullScreen',
        },
        'videoEnabled': True,
        'inputType': 'Auto',
    }


class KoulingClient:
    """Protocol client for Lingxi kouling discovery, single-shot submission, and double verification."""

    def __init__(
        self,
        provider,
        cache,
        *,
        auth=None,
        load_route=lambda: None,
        save_route=lambda state: None,
        after_submit=lambda: None,
        chat_session_factory=None,
    ):
        self.auth = auth or CheckinClient(provider, credential_cache=cache)
        self.cache = cache
        self.load_route = load_route
        self.save_route = save_route
        self.after_submit = after_submit
        self.chat_session_factory = chat_session_factory or (lambda: requests.Session(impersonate='chrome'))
        self.session = None
        self.snapshot = None
        self.campaign = {'title': '灵犀口令红包', 'component_id': '', 'rules': ''}

    def _ensure_entry(self) -> None:
        session = self.session
        token = next((c.value for c in session.cookies.jar if c.name == 'QWHD_SESSION_TOKEN'), '')
        if not token:
            if self.cache is not None and getattr(session, '_credential_binding', None):
                self.cache.invalidate(session)
            raise CheckinError('活动会话缺少登录凭据，请重新查询或恢复共享账号登录。', 'ACTIVITY_LOGIN_REQUIRED', 401)
        tag = hashlib.sha256(token.encode()).hexdigest()
        previous = self.load_route() or {}
        if previous.get('auth_tag') != tag:
            page = self.auth._follow(session, ENTRY, source='灵犀口令活动入口')
            if urlsplit(page.url).path != '/qwhdhub/diy-client/' + ACTIVITY:
                raise CheckinError('官方口令活动入口暂不可用，请稍后重新查询。', 'ENTRY_UNAVAILABLE', 409)
            current_token = next((c.value for c in session.cookies.jar if c.name == 'QWHD_SESSION_TOKEN'), '')
            if not current_token:
                if self.cache is not None and getattr(session, '_credential_binding', None):
                    self.cache.invalidate(session)
                raise CheckinError('活动会话缺少登录凭据，请重新查询或恢复共享账号登录。', 'ACTIVITY_LOGIN_REQUIRED', 401)
            if current_token != token and self.cache is not None and getattr(session, '_credential_binding', None):
                self.cache.sync(session)
            self.save_route({'auth_tag': hashlib.sha256(current_token.encode()).hexdigest()})

    @contextmanager
    def connect(self):
        with self.auth._session() as (session, snapshot):
            self.session, self.snapshot = session, snapshot
            session.headers['Referer'] = ENTRY
            try:
                self._ensure_entry()
                yield self
            finally:
                self.session = self.snapshot = None

    def _call_raw(self, path: str, body=None, *, method: str = 'POST', allowed_codes=('SUCCESS',), recover: bool = True) -> dict:
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        try:
            response = self.session.request(
                method,
                BASE + path,
                headers={'Content-Type': 'application/json', 'login-check': '1'},
                **({'json': body if body is not None else {}} if method == 'POST' else {'params': body or {}}),
                timeout=(10, 25),
                allow_redirects=False,
            )
            value = {'code': 'GOTO_LOGIN'} if response.status_code == 401 else response.json()
        except (RequestException, ValueError) as error:
            raise CheckinError('连接口令活动服务失败，请稍后刷新。', 'UPSTREAM_NETWORK') from error

        if response.status_code == 401 or (isinstance(value, dict) and value.get('code') == 'GOTO_LOGIN'):
            if recover and self.cache is not None and self.cache.recover(self.session):
                self.session.headers['Referer'] = ENTRY
                self._ensure_entry()
                return self._call_raw(path, body, method=method, allowed_codes=allowed_codes, recover=False)
            raise CheckinError('活动身份需要恢复，请重新查询或恢复共享账号登录。', 'ACTIVITY_LOGIN_REQUIRED', 401)

        if response.status_code != 200 or not isinstance(value, dict):
            raise CheckinError('官方响应格式异常，请稍后刷新核对。', 'UPSTREAM_FORMAT')

        code = value.get('code')
        if code not in allowed_codes:
            if path.endswith('queryLxWord') and isinstance(code, str) and code:
                raise CheckinError(f'灵犀口令状态未知（{code[:48]}），活动协议可能已变化。', 'UNKNOWN_STATE', 409)
            err_code = str(value.get('status') or code or 'UPSTREAM_REJECTED')
            message = str(value.get('msg') or '官方暂未允许此操作')[:350]
            raise CheckinError(message, err_code, 409)
        return value

    def config(self) -> dict:
        result = self._call_raw(INFO_PATH, method='GET', allowed_codes=('SUCCESS',))
        self.campaign = parse_campaign_config(result.get('data'))
        return self.campaign

    def query_word(self, component_id: str) -> tuple[str, dict]:
        result = self._call_raw(
            API_PREFIX + 'queryLxWord',
            {'componentId': component_id},
            method='POST',
            allowed_codes=tuple(STATES),
        )
        code = result['code']
        data = result.get('data')
        if not isinstance(data, dict):
            data = {}
        if code in WAITING_CODES:
            hint = release_text(result)
            if hint:
                data = {**data, 'nextReleaseText': hint}
        if code in ('SUCCESS', 'WON'):
            word = data.get('lxWord') if isinstance(data, dict) else None
            if not isinstance(word, str) or not word.strip() or '\n' in word or '\r' in word:
                raise CheckinError('灵犀当前口令缺失或格式不正确。', 'UPSTREAM_FORMAT', 409)
            if code == 'WON':
                records = data.get('winRecords')
                if not isinstance(records, list) or not records or any(not isinstance(item, dict) for item in records):
                    raise CheckinError('灵犀已中奖状态缺少有效既有记录。', 'UPSTREAM_FORMAT', 409)
            elif data.get('winRecords') is not None:
                records = data.get('winRecords')
                if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
                    raise CheckinError('灵犀当前奖品记录格式不正确。', 'UPSTREAM_FORMAT', 409)
        return code, data if isinstance(data, dict) else {}

    def history_records(self) -> list[dict]:
        result = self._call_raw(API_PREFIX + 'queryHisWinRecord', {}, method='POST', allowed_codes=('SUCCESS',))
        history = result.get('data')
        if not isinstance(history, list) or any(not isinstance(item, dict) for item in history):
            raise CheckinError('灵犀历史获奖记录格式不正确。', 'UPSTREAM_FORMAT', 409)
        return history

    def observe(self, *, refresh_config: bool = True) -> dict:
        if refresh_config or not self.campaign.get('component_id'):
            self.config()
        component_id = self.campaign['component_id']
        code, data = self.query_word(component_id)
        history = self.history_records()
        return {
            'component_id': component_id,
            'code': code,
            'data': data,
            'history': history,
            'campaign': dict(self.campaign),
        }

    def send_chat_once(self, auth_code: str, word: str, *, before_submit=None, timeout=(10, 30)) -> ChatSendResult:
        """Send the kouling word to Lingxi once. Callers always verify via activity APIs."""
        if not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        if not isinstance(auth_code, str) or not auth_code.strip() or '\r' in auth_code or '\n' in auth_code:
            raise CheckinError('灵犀聊天鉴权缺失或格式不正确。', 'LINGXI_AUTH_REQUIRED', 401)
        if not isinstance(word, str) or not word.strip() or '\r' in word or '\n' in word:
            raise CheckinError('灵犀当前口令格式不正确。', 'UPSTREAM_FORMAT', 409)

        if self.snapshot is not None:
            self.auth._current(self.snapshot)
        if before_submit is not None:
            before_submit()

        payload = build_chat_payload(word)
        response = None
        chat_session = self.chat_session_factory()
        try:
            response = chat_session.post(
                CHAT_URL,
                json=payload,
                headers={
                    'Content-Type': 'application/json',
                    'Accept': 'text/event-stream',
                    'authToken': auth_code,
                    'sdkAppkey': SDK_APPKEY,
                    'Origin': 'https://wx.10086.cn/',
                    'Referer': 'https://wx.10086.cn/',
                    'Cache-Control': 'no-cache',
                },
                timeout=timeout,
                http_version=CurlHttpVersion.V1_1,
                allow_redirects=False,
                stream=True,
            )
            if response.status_code in (401, 403):
                return ChatSendResult(status_code=response.status_code, auth_rejected=True)
            if response.status_code != 200:
                return ChatSendResult(
                    status_code=response.status_code,
                    stream_error=f'灵犀聊天服务返回 HTTP {response.status_code}',
                )

            preview_parts: list[str] = []
            auth_rejected = False
            for _event, raw_data in parse_sse(chat_lines(response)):
                if raw_data.strip() == '[DONE]':
                    break
                try:
                    item = json.loads(raw_data)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if str(item.get('code')) in ('401', '403'):
                    auth_rejected = True
                    break
                part = item.get('data')
                if isinstance(part, dict) and part.get('type') == 'Txt' and isinstance(part.get('content'), str):
                    if sum(len(p) for p in preview_parts) < 240:
                        preview_parts.append(part['content'][:120])
            return ChatSendResult(
                status_code=200,
                auth_rejected=auth_rejected,
                reply_preview=''.join(preview_parts).strip()[:240],
            )
        except (RequestException, LingxiError, ValueError, OSError) as error:
            return ChatSendResult(stream_error=f'聊天响应中断（{type(error).__name__}）')
        finally:
            if response is not None:
                try:
                    response.close()
                except Exception:
                    pass
            try:
                chat_session.close()
            except Exception:
                pass
            if before_submit is not None:
                self.after_submit()
