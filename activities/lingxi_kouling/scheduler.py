"""Account-isolated Lingxi kouling scheduler with 09:00 prefetch, 09:59:50 multi-round submit, and double verification."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
import math
import re
from threading import Event, RLock, Thread
import time

from features.checkin.client import CheckinError
from features.lingxi.client import LingxiError
from recharge.cmcc import SHANGHAI, parse_server_time
from workspace.accounts.login import AppCredentialError, AppLoginError
from workspace.accounts.storage import LoginStorageError
from workspace.feature_runtime import bind_regular_executor, feature_running, shutdown_regular_executor
from workspace.http_transport import RequestException

from .client import (
    STATES,
    TERMINAL_DAILY_CODES,
    WAITING_CODES,
    collect_lingxi_chat,
    extract_record_keys,
    flatten_record_keys,
    normalize_prize_record,
    recognize_kouling_word,
)

SCOPE = 'lingxi-kouling'
ACTIVE_START_HOUR = 10
ACTIVE_END_HOUR = 23
SETTINGS = {
    'enabled': True,
    'fetch_time': '09:00:00',
    'submit_time': '09:59:50',
    'repeat_count': 8,
    'interval': 2.0,
}
LOGIN_RETRY_CODES = frozenset({'APP_LOGIN_REQUIRED', 'ACTIVITY_LOGIN_REQUIRED', 'LINGXI_AUTH_REQUIRED'})
DEFAULT_CAMPAIGN = {'title': '灵犀口令红包', 'component_id': '', 'rules': ''}
_HHMMSS_RE = re.compile(r'^(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$')
_CN_TIME_RE = re.compile(
    r'(?:(\d{4})\s*年)?\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日[】\]\s]*(\d{1,2})\s*[:：点]\s*(\d{1,2})(?:\s*[:：分]\s*(\d{1,2}))?(?:\s*分)?'
)
_RELEASE_HINT_KEYS = ('nextReleaseText', 'nextStartTime', 'nextTime', 'startTime', 'publishTime', 'tip', 'msg', 'notice')


def clean_message(value) -> str:
    return re.sub(r'1[3-9]\d{9}', lambda m: m[0][:3] + '****' + m[0][-4:], str(value))[:500]


def _normalize_settings(raw: dict | None) -> dict:
    merged = dict(SETTINGS)
    if not isinstance(raw, dict):
        return merged
    if isinstance(raw.get('enabled'), bool):
        merged['enabled'] = raw['enabled']
    fetch_time = raw.get('fetch_time')
    if isinstance(fetch_time, str) and _HHMMSS_RE.fullmatch(fetch_time):
        merged['fetch_time'] = fetch_time if len(fetch_time) == 8 else fetch_time + ':00'
    submit_time = raw.get('submit_time')
    if isinstance(submit_time, str) and _HHMMSS_RE.fullmatch(submit_time):
        merged['submit_time'] = submit_time if len(submit_time) == 8 else submit_time + ':00'
    repeat_count = raw.get('repeat_count')
    if not isinstance(repeat_count, bool) and isinstance(repeat_count, int) and 1 <= repeat_count <= 20:
        merged['repeat_count'] = repeat_count
    interval = raw.get('interval')
    if (
        not isinstance(interval, bool)
        and isinstance(interval, (int, float))
        and math.isfinite(interval)
        and 0.5 <= float(interval) <= 30.0
    ):
        merged['interval'] = round(float(interval), 2)
    return merged


def _word_from_data(code: str, data: dict) -> str:
    if code in ('SUCCESS', 'WON') and isinstance(data, dict) and isinstance(data.get('lxWord'), str):
        return data['lxWord'].strip()
    return ''


def _preview_word_from_data(data: dict) -> str:
    if isinstance(data, dict) and isinstance(data.get('lxWord'), str):
        text = data['lxWord'].strip()
        if text and '\r' not in text and '\n' not in text:
            return text
    return ''


def _release_hint_text(data: dict) -> str:
    """取出官方给出的发布时间提示原文（优先 nextReleaseText，其次常见字段）。"""
    if not isinstance(data, dict):
        return ''
    for key in _RELEASE_HINT_KEYS:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    return ''


def _parse_release_time(now: datetime, value) -> datetime | None:
    """解析「下期发布时间」，兼容 ISO、时间戳与「12月15日10:00:00」这类中文写法。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return parse_server_time(value)
    text = str(value).strip()
    if not text:
        return None
    parsed = parse_server_time(text)
    if parsed is not None:
        return parsed
    match = _CN_TIME_RE.search(text)
    if match is None:
        return None
    year = int(match.group(1)) if match.group(1) else now.year
    try:
        candidate = datetime(
            year,
            int(match.group(2)),
            int(match.group(3)),
            int(match.group(4)),
            int(match.group(5)),
            int(match.group(6) or 0),
            tzinfo=now.tzinfo,
        )
    except ValueError:
        return None
    if not match.group(1) and candidate < now - timedelta(days=180):
        # 官方不带年份：落在半年前说明是跨年预告（12 月说次年 1 月的事）。
        try:
            candidate = candidate.replace(year=year + 1)
        except ValueError:
            return None
    return candidate


def _next_hint_from_data(code: str, data: dict) -> str:
    if not isinstance(data, dict):
        return ''
    parts: list[str] = []
    if code in WAITING_CODES:
        preview_word = _preview_word_from_data(data)
        if preview_word:
            parts.append(f'预告口令：{preview_word[:60]}')
    hint = _release_hint_text(data)
    if hint:
        parts.append(f'下期发布：{hint}')
    return ' · '.join(parts)[:160]


def _next_wait_retry(now: datetime, data: dict) -> datetime | None:
    """Compute the next bounded automatic recheck inside the 10:00-23:00 activity window."""
    window_start = now.replace(hour=ACTIVE_START_HOUR, minute=0, second=0, microsecond=0)
    window_end = now.replace(hour=ACTIVE_END_HOUR, minute=0, second=0, microsecond=0)
    if now >= window_end:
        return None
    if isinstance(data, dict):
        for key in ('nextReleaseText', 'nextStartTime', 'nextTime', 'startTime', 'publishTime'):
            parsed = _parse_release_time(now, data.get(key))
            if parsed is None:
                continue
            if parsed.date() != now.date():
                # 官方明说的是别的日期：今天确实没有机会，不必再空转复查。
                if parsed > window_end:
                    return None
                continue
            if now < parsed < window_end:
                return max(parsed + timedelta(seconds=2), now + timedelta(seconds=60))
            if parsed <= now < window_end and now - parsed <= timedelta(hours=2):
                # 官方给的发布时间刚过但仍是等待态（CAN_ADVANCE / 未到点）：短间隔复查，
                # 复查次数仍受 wait_checks 上限约束，不会无限轮询。
                return now + timedelta(minutes=5)
    if now < window_start:
        return window_start
    candidate = now + timedelta(minutes=60)
    return candidate if candidate < window_end else None


def _parse_hms(now: datetime, value: str) -> datetime:
    parts = [int(p) for p in value.split(':')]
    if len(parts) == 2:
        parts.append(0)
    return now.replace(hour=parts[0], minute=parts[1], second=parts[2], microsecond=0)


def _next_prefetch_retry(now: datetime, release: datetime | None) -> datetime:
    """提前取词的复查时刻：默认 15 分钟后；官方发布时间就在今天时贴住它，错过提前抢时间。"""
    default = now + timedelta(minutes=15)
    if release is None or release.date() != now.date():
        return default
    if now < release:
        return min(default, release)
    if now - release <= timedelta(hours=2):
        return now + timedelta(minutes=5)
    return default


class KoulingScheduler:
    def __init__(
        self,
        accounts,
        client_factory,
        lingxi_token_ensure,
        storage,
        *,
        lingxi_token_invalidate=lambda _login_id, _token: None,
        now=None,
        executor=None,
        read_executor=None,
        chat_sender=None,
    ):
        self.accounts = accounts
        self.client_factory = client_factory
        self.lingxi_token_ensure = lingxi_token_ensure
        self.lingxi_token_invalidate = lingxi_token_invalidate
        self.chat_sender = chat_sender or collect_lingxi_chat
        self.storage = storage
        self.now = now or (lambda: datetime.now(SHANGHAI))
        self.lock = RLock()
        self.quit = Event()
        self.running: set[str] = set()
        self.reading: set[str] = set()
        self.read_again: set[str] = set()
        self.submitting: set[str] = set()
        self.cancelled: set[str] = set()
        self.thread: Thread | None = None
        self.executor, self._owns_executor = bind_regular_executor(
            executor, max_workers=2, thread_name_prefix=SCOPE,
        )
        self.read_executor, self._owns_read_executor = bind_regular_executor(
            read_executor if read_executor is not None else executor,
            max_workers=4,
            thread_name_prefix=SCOPE + '-read',
        )
        self.load_error = ''
        self.warning = ''
        self.data = {
            'settings': dict(SETTINGS),
            'campaign': deepcopy(DEFAULT_CAMPAIGN),
            'observations': {},
            'saved_words': {},
            'records': {},
            'pending': {},
            'automatic': {},
            'prefetch': {},
            'route_tags': {},
            'guesses': {},
            'early_targets': {},
        }
        if storage is not None:
            try:
                saved = storage.load_activity_data(SCOPE)
                if saved is not None:
                    if not isinstance(saved, dict):
                        raise ValueError('灵犀口令红包记录格式无效，已保留原数据。')
                    for key, default in (
                        ('settings', dict(SETTINGS)),
                        ('campaign', deepcopy(DEFAULT_CAMPAIGN)),
                        ('observations', {}),
                        ('saved_words', {}),
                        ('records', {}),
                        ('pending', {}),
                        ('automatic', {}),
                        ('prefetch', {}),
                        ('route_tags', {}),
                        ('guesses', {}),
                        ('early_targets', {}),
                    ):
                        saved.setdefault(key, default)
                    if any(not isinstance(saved.get(k), dict) for k in self.data):
                        raise ValueError('灵犀口令红包记录格式无效，已保留原数据。')
                    saved['settings'] = _normalize_settings(saved.get('settings'))
                    self.data = saved
            except (LoginStorageError, ValueError) as error:
                self.load_error = self.warning = str(error)

    def _change(self, edit) -> None:
        with self.lock:
            if self.load_error:
                raise LoginStorageError(self.load_error)
            updated = deepcopy(self.data)
            edit(updated)
            if self.storage is not None:
                self.storage.save_activity_data(SCOPE, updated)
            self.data = updated

    def metadata(self) -> dict:
        with self.lock:
            campaign = deepcopy(self.data['campaign'])
        now = self.now()
        return {**campaign, 'active': True, 'ended': False, 'server_time': now.isoformat()}

    def status(self) -> dict:
        today = self.now().date().isoformat()
        with self.lock:
            data = deepcopy(self.data)
            rows = []
            for account in self.accounts():
                saved_word = data['saved_words'].get(account['id'])
                if saved_word and saved_word.get('date') != today:
                    saved_word = None
                rows.append(
                    {
                        **account,
                        'observation': data['observations'].get(account['id']),
                        'saved_word': saved_word,
                        'records': data['records'].get(account['id'], []),
                        'pending': bool(data['pending'].get(account['id'])),
                        'pending_detail': data['pending'].get(account['id']),
                        'running': account['id'] in self.running,
                        'refreshing': account['id'] in self.reading,
                        'guess': data['guesses'].get(account['id']),
                        'early_target': data['early_targets'].get(account['id']),
                    }
                )
        return {
            'accounts': rows,
            'settings': _normalize_settings(data.get('settings')),
            'campaign': self.metadata(),
            'warning': self.warning,
            'server_time': self.now().isoformat(),
        }

    def settings(self, payload) -> dict:
        if not isinstance(payload, dict) or type(payload.get('enabled')) is not bool:
            raise CheckinError('请填写是否开启自动参与。', 'INVALID_SETTINGS', 400)
        fetch_time = payload.get('fetch_time', SETTINGS['fetch_time'])
        submit_time = payload.get('submit_time', payload.get('run_time', SETTINGS['submit_time']))
        repeat_count = payload.get('repeat_count', SETTINGS['repeat_count'])
        interval = payload.get('interval', SETTINGS['interval'])
        if not isinstance(fetch_time, str) or not _HHMMSS_RE.fullmatch(fetch_time):
            raise CheckinError('请填写正确的提前取词时间（北京时间 HH:MM:SS）。', 'INVALID_SETTINGS', 400)
        if len(fetch_time) == 5:
            fetch_time = fetch_time + ':00'
        if not isinstance(submit_time, str) or not _HHMMSS_RE.fullmatch(submit_time):
            raise CheckinError('请填写正确的自动参与时间（北京时间 HH:MM:SS）。', 'INVALID_SETTINGS', 400)
        if len(submit_time) == 5:
            submit_time = submit_time + ':00'
        if isinstance(repeat_count, bool) or not isinstance(repeat_count, int) or not 1 <= repeat_count <= 20:
            raise CheckinError('自动发送次数须为 1～20 的整数。', 'INVALID_SETTINGS', 400)
        if (
            isinstance(interval, bool)
            or not isinstance(interval, (int, float))
            or not math.isfinite(interval)
            or not 0.5 <= float(interval) <= 30.0
        ):
            raise CheckinError('发送间隔须为 0.5～30 秒。', 'INVALID_SETTINGS', 400)
        updated = {
            'enabled': payload['enabled'],
            'fetch_time': fetch_time,
            'submit_time': submit_time,
            'repeat_count': repeat_count,
            'interval': round(float(interval), 2),
        }
        self._change(lambda data: data.update(settings=updated))
        return {'message': '设置已保存，覆盖全部有效共享账号。', 'settings': updated}

    def _record(self, login_id: str, state: str, message: str, **extra) -> None:
        if login_id in self.cancelled:
            return
        row = {'at': self.now().isoformat(), 'state': state, 'message': clean_message(message), **extra}

        def edit(data):
            data['records'][login_id] = [row, *data['records'].get(login_id, [])][:80]

        self._change(edit)

    def _store_observation(self, login_id: str, raw: dict, stamp: str, *, token_ready: bool = False) -> dict | None:
        if login_id in self.cancelled:
            return None
        code = raw['code']
        data_block = raw.get('data') or {}
        word = _word_from_data(code, data_block)
        preview_word = _preview_word_from_data(data_block)
        win_raw = data_block.get('winRecords') if isinstance(data_block.get('winRecords'), list) else []
        history_raw = raw.get('history') if isinstance(raw.get('history'), list) else []
        now_iso = self.now().isoformat()
        today = self.now().date().isoformat()
        early_at = ''
        if code == 'CAN_ADVANCE':
            release = _parse_release_time(self.now(), data_block.get('nextReleaseText'))
            if release is not None and release > self.now() - timedelta(minutes=1):
                early_at = release.isoformat()
        observation = {
            'request_started': stamp,
            'queried_at': now_iso,
            'component_id': raw['component_id'],
            'code': code,
            'state_label': STATES[code],
            'word': word,
            'preview_word': preview_word,
            'next_hint': _next_hint_from_data(code, data_block),
            'early_at': early_at,
            'win_records': [normalize_prize_record(item) for item in win_raw],
            'history_records': [normalize_prize_record(item) for item in history_raw],
        }

        saved_entry = None
        if code in ('SUCCESS', 'HAVE_NEW') and preview_word:
            baseline_ids: list[str] = []
            try:
                baseline_ids = flatten_record_keys(list(history_raw) + list(win_raw))
            except CheckinError:
                baseline_ids = []
            saved_entry = {
                'date': today,
                'word': preview_word,
                'code': code,
                'component_id': raw['component_id'],
                'baseline_ids': baseline_ids,
                'fetched_at': now_iso,
                'token_ready': bool(token_ready),
            }

        resolution: dict | None = None

        def edit(data):
            nonlocal resolution
            if isinstance(raw.get('campaign'), dict):
                data['campaign'] = deepcopy(raw['campaign'])
            if code == 'CAN_ADVANCE' and early_at:
                data['early_targets'][login_id] = early_at
            if stamp >= data['observations'].get(login_id, {}).get('request_started', ''):
                data['observations'][login_id] = observation
            if saved_entry is not None:
                prev_saved = data['saved_words'].get(login_id) or {}
                if prev_saved.get('date') == today and prev_saved.get('word') == saved_entry['word']:
                    saved_entry['token_ready'] = bool(saved_entry['token_ready'] or prev_saved.get('token_ready'))
                data['saved_words'][login_id] = saved_entry
            elif code in TERMINAL_DAILY_CODES:
                data['saved_words'].pop(login_id, None)

            pending = data['pending'].get(login_id)
            if not pending:
                return
            if code == 'WON' and word == pending.get('word'):
                baseline = set(pending.get('baseline_ids') or ())
                new_items = []
                try:
                    key_sets = extract_record_keys(win_raw)
                    for item, keys in zip(win_raw, key_sets):
                        if keys.isdisjoint(baseline):
                            new_items.append(normalize_prize_record(item))
                except CheckinError:
                    new_items = []
                data['pending'].pop(login_id, None)
                resolution = {'outcome': 'won', 'word': word, 'new_prizes': new_items}
            elif code in ('NOT_WON', 'NO_STOCK', 'DAY_TIMES_LIMITED', 'MONTH_TIMES_LIMITED'):
                data['pending'].pop(login_id, None)
                resolution = {'outcome': 'terminal', 'code': code, 'word': pending.get('word', '')}
            elif pending.get('date') != today or (code == 'SUCCESS' and word != pending.get('word')):
                data['pending'].pop(login_id, None)
                resolution = {'outcome': 'expired', 'code': code, 'word': pending.get('word', '')}
            elif code in WAITING_CODES and preview_word != pending.get('word'):
                data['pending'].pop(login_id, None)
                resolution = {'outcome': 'expired', 'code': code, 'word': pending.get('word', '')}

        self._change(edit)
        return resolution

    def _before(self, login_id: str, *, word: str, component_id: str, baseline_ids: list[str], rounds: int = 1) -> None:
        if self.quit.is_set() or login_id in self.cancelled or not feature_running():
            raise CheckinError('任务已停止，未继续提交。', 'STOPPED', 409)
        intent = {
            'date': self.now().date().isoformat(),
            'word': word,
            'component_id': component_id,
            'baseline_ids': list(baseline_ids),
            'rounds': rounds,
            'submitted_at': self.now().isoformat(),
        }
        self._change(lambda data: data['pending'].__setitem__(login_id, intent))
        with self.lock:
            self.submitting.add(login_id)

    def submitted(self, login_id: str) -> None:
        with self.lock:
            self.submitting.discard(login_id)

    def _resolve_lingxi_token(self, login_id: str) -> str:
        try:
            token = self.lingxi_token_ensure(login_id)
        except AppCredentialError as error:
            code = 'APP_LOGIN_REQUIRED' if error.login_required else 'LINGXI_AUTH_REQUIRED'
            raise CheckinError(str(error), code, 401 if error.login_required else 502) from error
        except AppLoginError as error:
            raise CheckinError(str(error), 'LINGXI_AUTH_REQUIRED', 502) from error
        except LingxiError as error:
            code = 'LINGXI_AUTH_REQUIRED' if error.authentication else 'UPSTREAM_NETWORK'
            raise CheckinError(str(error), code, 401 if error.authentication else 502) from error
        except RequestException as error:
            raise CheckinError('连接灵犀认证服务失败，请稍后重试。', 'UPSTREAM_NETWORK', 502) from error
        if not isinstance(token, str) or not token.strip():
            raise CheckinError('灵犀登录凭据不可用，请重新检查账号状态。', 'LINGXI_AUTH_REQUIRED', 401)
        return token

    def queue(self, login_id: str | None = None, kind: str = 'refresh', *, automatic: bool = False) -> dict:
        if self.quit.is_set() or not feature_running():
            raise CheckinError('活动已停止。', 'STOPPED', 409)
        if kind not in ('refresh', 'prepare', 'guess', 'claim', 'burst', 'early'):
            raise CheckinError('不支持的操作类型。', 'INVALID_OPERATION', 400)
        known = self.accounts()
        if login_id is not None and not any(a['id'] == login_id for a in known):
            raise CheckinError('请选择有效共享账号。', 'ACCOUNT_MISSING', 404)
        count = 0
        for account in known:
            key = account['id']
            if account['status'] != 'active' or (login_id is not None and key != login_id):
                continue
            with self.lock:
                if kind in ('refresh', 'prepare', 'guess'):
                    if key in self.reading:
                        if kind == 'refresh':
                            self.read_again.add(key)
                        continue
                    self.reading.add(key)
                else:
                    if key in self.running:
                        continue
                    self.running.add(key)
                    self.cancelled.discard(key)
            if kind == 'refresh':
                self.read_executor.submit(self._refresh, key)
            elif kind == 'prepare':
                self.read_executor.submit(self._prepare, key, automatic)
            elif kind == 'guess':
                self.read_executor.submit(self._guess, key, automatic)
            elif kind == 'early':
                self.executor.submit(self._early_claim, key, automatic)
            else:
                multi = (kind == 'burst') or automatic
                self.executor.submit(self._work, key, automatic, multi)
            count += 1
        messages = {
            'refresh': '已安排查询当前口令与获奖记录。',
            'prepare': '已安排提前取词、保存口令并准备灵犀凭据。',
            'guess': '已安排向灵犀发送“猜口令”并识别口令。',
            'early': '已安排按猜口令结果提前发送口令并复查官方结果。',
            'claim': '已安排单次发送口令并复查官方结果。',
            'burst': f'已安排按配置发送 {self.data["settings"]["repeat_count"]} 次口令并复查官方结果。',
        }
        return {'queued': count, 'message': messages[kind]}

    def _emit_resolution_record(self, login_id: str, resolution: dict | None) -> None:
        if not resolution:
            return
        if resolution['outcome'] == 'won':
            prizes = resolution.get('new_prizes') or []
            names = '、'.join(p['prizeName'] for p in prizes)
            if prizes:
                self._record(
                    login_id,
                    'completed',
                    f'复查确认口令「{resolution["word"]}」新增奖品 {len(prizes)} 项：{names}。',
                    prizes=prizes,
                )
            else:
                self._record(
                    login_id,
                    'completed',
                    f'复查确认口令「{resolution["word"]}」本期已有获奖记录。',
                )
        elif resolution['outcome'] == 'terminal':
            label = STATES.get(resolution['code'], resolution['code'])
            self._record(
                login_id,
                'completed',
                f'复查结果：{label}（上次口令「{resolution.get("word", "")}」已结案）。',
                code=resolution['code'],
            )

    def _refresh(self, login_id: str) -> None:
        try:
            stamp = self.now().isoformat()
            with self.client_factory(login_id).connect() as client:
                raw = client.observe(refresh_config=True)
                resolution = self._store_observation(login_id, raw, stamp)
                self._emit_resolution_record(login_id, resolution)
                if resolution and resolution['outcome'] in ('won', 'terminal'):
                    today = self.now().date().isoformat()
                    self._change(
                        lambda data: data['automatic'].__setitem__(
                            login_id,
                            {'date': today, 'complete': True, 'code': raw['code']},
                        )
                    )
        except (CheckinError, RequestException, KeyError, TypeError, ValueError) as error:
            if not isinstance(error, CheckinError):
                error = CheckinError('官方口令数据未完整返回，请刷新核对。', 'UPSTREAM_FORMAT')
            self._record(login_id, 'error', str(error), code=error.code)
        finally:
            with self.lock:
                self.reading.discard(login_id)
                again = login_id in self.read_again
                self.read_again.discard(login_id)
            if again and not self.quit.is_set():
                self.queue(login_id, 'refresh')

    def _prepare(self, login_id: str, automatic: bool) -> None:
        """Prefetch today's kouling word and warm up Lingxi token ahead of submit_time."""
        today = self.now().date().isoformat()
        try:
            stamp = self.now().isoformat()
            with self.client_factory(login_id).connect() as client:
                raw = client.observe(refresh_config=True)
                code = raw['code']
                data_block = raw.get('data') or {}
                preview_word = _preview_word_from_data(data_block)
                token_ready = False
                if code in ('SUCCESS', 'HAVE_NEW') and preview_word:
                    self._resolve_lingxi_token(login_id)
                    token_ready = True
                resolution = self._store_observation(login_id, raw, stamp, token_ready=token_ready)
                self._emit_resolution_record(login_id, resolution)

                if code in TERMINAL_DAILY_CODES:
                    if not resolution:
                        self._record(login_id, 'completed', f'提前取词核对：{STATES[code]}，今日无需再参与。', code=code)
                    self._change(
                        lambda data: (
                            data['automatic'].__setitem__(login_id, {'date': today, 'complete': True, 'code': code}),
                            data['prefetch'].__setitem__(login_id, {'date': today, 'done': True, 'code': code}),
                        )
                    )
                    return

                if preview_word:
                    cfg = _normalize_settings(self.data.get('settings'))
                    self._record(
                        login_id,
                        'prepared',
                        f'已提前取词并保存口令「{preview_word}」（灵犀凭据已就绪），将于 {cfg["submit_time"]} 自动发送 {cfg["repeat_count"]} 次。',
                        code=code,
                    )
                    self._change(
                        lambda data: data['prefetch'].__setitem__(
                            login_id, {'date': today, 'done': True, 'code': code, 'word': preview_word}
                        )
                    )
                    return

                # Word not published yet -> recheck every 15 minutes until submit_time
                hint = _next_hint_from_data(code, data_block)
                suffix = f'（{hint}）' if hint else ''
                release = _parse_release_time(self.now(), data_block.get('nextReleaseText'))
                later_day = release is not None and release.date() > self.now().date()
                self._record(
                    login_id,
                    'waiting',
                    f'提前取词结果：{STATES[code]}{suffix}，'
                    + ('今天不发这一期，到点后再取词。' if later_day else '将在发送前每隔 15 分钟复查一次。'),
                    code=code,
                )
                if automatic:
                    prev = self.data['prefetch'].get(login_id, {})
                    attempts = prev.get('attempts', 0) + 1 if prev.get('date') == today else 1
                    if later_day:
                        # 官方已经明说下期在别的日期：今天不需要反复取词，等发送时刻再核对一次即可。
                        self._change(
                            lambda data: data['prefetch'].__setitem__(
                                login_id,
                                {'date': today, 'done': True, 'code': code, 'attempts': attempts, 'retry_at': ''},
                            )
                        )
                        return
                    self._change(
                        lambda data: data['prefetch'].__setitem__(
                            login_id,
                            {
                                'date': today,
                                'done': False,
                                'code': code,
                                'attempts': attempts,
                                'retry_at': _next_prefetch_retry(self.now(), release).isoformat(),
                            },
                        )
                    )
        except (CheckinError, RequestException, KeyError, TypeError, ValueError) as error:
            if not isinstance(error, CheckinError):
                error = CheckinError('提前取词失败，请稍后重试。', 'UPSTREAM_FORMAT')
            self._record(login_id, 'error', str(error), code=error.code)
            if automatic:
                prev = self.data['prefetch'].get(login_id, {})
                failures = prev.get('failures', 0) + 1 if prev.get('date') == today else 1
                daily_stop = error.status in {401, 403, 429} or failures >= 3
                self._change(
                    lambda data: data['prefetch'].__setitem__(
                        login_id,
                        {
                            'date': today,
                            'done': daily_stop,
                            'code': error.code,
                            'failures': failures,
                            'retry_at': (self.now() + timedelta(minutes=5)).isoformat(),
                        },
                    )
                )
        finally:
            with self.lock:
                self.reading.discard(login_id)

    def _save_guess(self, login_id: str, state: dict) -> None:
        self._change(lambda data: data['guesses'].__setitem__(login_id, {**data['guesses'].get(login_id, {}), **state}))

    def select_guess_option(self, login_id: str, text) -> dict:
        if login_id not in {a['id'] for a in self.accounts() if a['status'] == 'active'}:
            raise CheckinError('请选择有效共享账号。', 'ACCOUNT_MISSING', 404)
        guess = deepcopy(self.data['guesses'].get(login_id)) or {}
        options = guess.get('options') or []
        option = next((item for item in options if isinstance(item, dict) and item.get('text') == text), None)
        if option is None:
            raise CheckinError('请选择官方给出的候选口令。', 'INVALID_WORD', 400)
        word = str(option.get('text') or '').strip()
        return_text = str(option.get('returnText') or option.get('return_text') or '').strip() or f'口令是{word}'
        token = self._resolve_lingxi_token(login_id)
        sid = str(guess.get('session_id') or '')
        try:
            reply = self.chat_sender(token, return_text, session_id=sid) if sid else self.chat_sender(token, return_text)
        except TypeError:
            reply = self.chat_sender(token, return_text)
        if reply.get('auth_rejected'):
            self.lingxi_token_invalidate(login_id, token)
            raise CheckinError('灵犀鉴权被拒绝，请刷新账号后重试。', 'LINGXI_AUTH_REQUIRED', 401)
        error = str(reply.get('error') or '')
        state = {
            'word': word,
            'status': 'confirmed' if not error else 'confirm_uncertain',
            'confirm_reply': str(reply.get('text') or '')[:1000],
            'confirmed_at': self.now().isoformat(),
        }
        early_hint = _parse_release_time(self.now(), state['confirm_reply'])
        if early_hint is not None and early_hint > self.now() - timedelta(minutes=1):
            state['early_target'] = early_hint.isoformat()
            self._change(lambda data: data['early_targets'].__setitem__(login_id, early_hint.isoformat()))
        self._save_guess(login_id, state)
        suffix = '' if not error else '（确认回复未完整收到，口令已保存）'
        self._record(login_id, 'guessed', f'已选择口令「{word}」并发送“{return_text}”{suffix}。', code='GUESSED')
        return {'word': word, 'message': f'已发送“{return_text}”。'}

    def set_guess_word(self, login_id: str, word) -> dict:
        if login_id not in {a['id'] for a in self.accounts() if a['status'] == 'active'}:
            raise CheckinError('请选择有效共享账号。', 'ACCOUNT_MISSING', 404)
        if not isinstance(word, str):
            raise CheckinError('请填写识别到的口令。', 'INVALID_WORD', 400)
        cleaned = word.strip()
        if not 2 <= len(cleaned) <= 24 or not re.fullmatch(r'[\u4e00-\u9fffA-Za-z0-9]+', cleaned):
            raise CheckinError('口令须为 2～24 位汉字、字母或数字。', 'INVALID_WORD', 400)
        today = self.now().date().isoformat()
        self._save_guess(
            login_id,
            {
                'word': cleaned,
                'status': 'manual',
                'manual': True,
                'asked_date': today,
                'updated_at': self.now().isoformat(),
            },
        )
        self._record(login_id, 'guessed', f'已手动指定口令「{cleaned}」，将在口令日提前发送时间内发送。', code='GUESSED')
        return {'word': cleaned, 'message': f'已保存口令「{cleaned}」。'}

    def _guess(self, login_id: str, automatic: bool = False) -> None:
        today = self.now().date().isoformat()
        try:
            token = self._resolve_lingxi_token(login_id)
            reply = self.chat_sender(token, '猜口令')
            if reply.get('auth_rejected'):
                self.lingxi_token_invalidate(login_id, token)
                raise CheckinError('灵犀鉴权被拒绝，请刷新账号后重试。', 'LINGXI_AUTH_REQUIRED', 401)
            text = str(reply.get('text') or '')
            cards = [c for c in (reply.get('cards') or []) if isinstance(c, str)]
            if not text and not cards:
                raise CheckinError(reply.get('error') or '未收到灵犀猜口令回复。', 'UPSTREAM_EMPTY', 502)
            recognized = recognize_kouling_word(text, cards)
            word = recognized['word']
            options = recognized.get('options') or []
            state = {
                'asked_date': today,
                'asked_at': self.now().isoformat(),
                'reply': text[:4000],
                'cards': [c[:12000] for c in cards[:4]],
                'candidates': recognized['candidates'][:8],
                'options': options[:8],
                'session_id': str(reply.get('session_id') or ''),
                'word': word,
                'status': 'recognized' if word else 'unrecognized',
            }
            if not word:
                qualified = any(
                    hint in text
                    for hint in ('锁定', '抢先资格', '提前入场资格', '已获得资格', '已获取资格', '入场资格', '猜对了', '已猜对')
                )
                if qualified:
                    existing_word = str((self.data['guesses'].get(login_id) or {}).get('word') or '').strip()
                    if not existing_word:
                        saved = self.data['saved_words'].get(login_id) or {}
                        existing_word = str(saved.get('word') or '').strip()
                    state['word'] = existing_word
                    state['status'] = 'confirmed'
                    state['confirmed_at'] = self.now().isoformat()
                    state['confirm_reply'] = text[:1000]
                    early_hint = _parse_release_time(self.now(), text)
                    if early_hint is not None and early_hint > self.now() - timedelta(minutes=1):
                        state['early_target'] = early_hint.isoformat()
                        self._change(lambda data: data['early_targets'].__setitem__(login_id, early_hint.isoformat()))
                    self._save_guess(login_id, state)
                    self._record(
                        login_id,
                        'guessed',
                        f'灵犀确认已获取下期抢先资格，视为已猜口令{f"（口令「{existing_word}」）" if existing_word else ""}。',
                        code='GUESSED',
                    )
                    if automatic:
                        self._change(
                            lambda data: data['prefetch'].__setitem__(
                                login_id,
                                {'date': today, 'done': True, 'code': 'CAN_ADVANCE', 'word': existing_word},
                            )
                        )
                    return
                self._save_guess(login_id, state)
                self._record(
                    login_id,
                    'error',
                    '已向灵犀发送“猜口令”并收到回复，但未能识别口令；请在页面查看原文并手动填写口令。',
                    code='GUESS_UNRECOGNIZED',
                )
                return
            sid = str(reply.get('session_id') or '')
            state['session_id'] = sid
            confirm_text = str(recognized.get('return_text') or '').strip() or f'口令是{word}'
            try:
                confirm = self.chat_sender(token, confirm_text, session_id=sid) if sid else self.chat_sender(token, confirm_text)
            except TypeError:
                confirm = self.chat_sender(token, confirm_text)
            confirm_ok = not confirm.get('error') and not confirm.get('auth_rejected')
            state.update(
                {
                    'confirm_reply': str(confirm.get('text') or '')[:1000],
                    'confirm_cards': [c[:1000] for c in (confirm.get('cards') or []) if isinstance(c, str)][:2],
                    'confirmed_at': self.now().isoformat(),
                    'status': 'confirmed' if confirm_ok else 'confirm_uncertain',
                }
            )
            if confirm.get('auth_rejected'):
                self.lingxi_token_invalidate(login_id, token)
            early_hint = _parse_release_time(self.now(), str(confirm.get('text') or ''))
            if early_hint is not None and early_hint > self.now() - timedelta(minutes=1):
                state['early_target'] = early_hint.isoformat()
                self._change(lambda data: data['early_targets'].__setitem__(login_id, early_hint.isoformat()))
            self._save_guess(login_id, state)
            suffix = '' if confirm_ok else '（确认回复未完整收到，口令已保存）'
            self._record(
                login_id,
                'guessed',
                f'猜口令完成：已识别口令「{word}」并发送“{confirm_text}”{suffix}。',
                code='GUESSED',
            )
            if automatic:
                self._change(
                    lambda data: data['prefetch'].__setitem__(
                        login_id,
                        {'date': today, 'done': True, 'code': 'CAN_ADVANCE', 'word': word},
                    )
                )
        except (CheckinError, RequestException, KeyError, TypeError, ValueError) as error:
            if not isinstance(error, CheckinError):
                error = CheckinError('猜口令请求未完整完成，请稍后重试。', 'UPSTREAM_FORMAT')
            self._record(login_id, 'error', str(error), code=error.code)
            self._save_guess(login_id, {'asked_date': today, 'status': 'error', 'error': str(error)[:200]})
            if automatic:
                prev = self.data['prefetch'].get(login_id, {})
                failures = prev.get('failures', 0) + 1 if prev.get('date') == today else 1
                self._change(
                    lambda data: data['prefetch'].__setitem__(
                        login_id,
                        {
                            'date': today,
                            'done': error.status in {401, 403, 429} or failures >= 3,
                            'code': error.code,
                            'failures': failures,
                            'retry_at': (self.now() + timedelta(minutes=5)).isoformat(),
                        },
                    )
                )
        finally:
            with self.lock:
                self.reading.discard(login_id)

    def _early_claim(self, login_id: str, automatic: bool = False) -> None:
        today = self.now().date().isoformat()
        try:
            guess = deepcopy(self.data['guesses'].get(login_id)) or {}
            word = str(guess.get('word') or '').strip()
            if not word:
                self._record(login_id, 'error', '尚未通过猜口令识别到可用口令，未提前发送。', code='NO_GUESS_WORD')
                return
            pending = self.data['pending'].get(login_id)
            if pending:
                raise CheckinError(
                    f'上次已提交口令「{pending.get("word", "")}」，等待官方结果，未自动重发。',
                    'RESULT_UNCERTAIN',
                    409,
                    uncertain=True,
                )
            with self.client_factory(login_id).connect() as client:
                raw = client.observe(refresh_config=True)
                resolution = self._store_observation(login_id, raw, self.now().isoformat())
                self._emit_resolution_record(login_id, resolution)
                code = raw['code']
                data_block = raw['data']
                component_id = raw['component_id']
                if code == 'WON':
                    self._record(login_id, 'completed', f'口令「{_word_from_data(code, data_block)}」本期已有获奖记录，未重复提前发送。', code=code)
                    if automatic:
                        self._change(lambda data: data['automatic'].__setitem__(login_id, {'date': today, 'complete': True, 'code': code}))
                    return
                if code in TERMINAL_DAILY_CODES:
                    self._record(login_id, 'completed', f'灵犀口令红包：{STATES[code]}，未提前发送。', code=code)
                    if automatic:
                        self._change(lambda data: data['automatic'].__setitem__(login_id, {'date': today, 'complete': True, 'code': code}))
                    return
                current_wins = data_block.get('winRecords') or []
                baseline_ids = flatten_record_keys(list(raw['history']) + list(current_wins))
                auth_code = self._resolve_lingxi_token(login_id)
                self._before(login_id, word=word, component_id=component_id, baseline_ids=baseline_ids, rounds=1)
                self._change(
                    lambda data: data['guesses'].setdefault(login_id, {}).update(
                        {'early_sent_date': today, 'early_word': word, 'early_sent_at': self.now().isoformat()}
                    )
                )
                self._record(login_id, 'running', f'已到提前进场时间，使用猜口令识别到的口令「{word}」发送一次，随后进行两次官方复查。')
                try:
                    sent, chat_result = self._send_rounds(client, login_id, auth_code, word, rounds=1, interval=1.0)
                finally:
                    self.submitted(login_id)
                self._double_verify(
                    client,
                    login_id,
                    component_id=component_id,
                    word=word,
                    baseline_set=set(baseline_ids),
                    auth_code=auth_code,
                    chat_result=chat_result,
                    sent_rounds=sent,
                    automatic=automatic,
                    today=today,
                )
        except (CheckinError, RequestException, KeyError, TypeError, ValueError) as error:
            if not isinstance(error, CheckinError):
                error = CheckinError('提前发送口令时官方数据未完整返回，请稍后刷新核对。', 'UPSTREAM_FORMAT')
            if self.data['pending'].get(login_id) and not getattr(error, 'definitive_rejection', False):
                error.uncertain = True
            if not error.uncertain:
                self._change(lambda data: data['pending'].pop(login_id, None))
            self._record(login_id, 'uncertain' if error.uncertain else 'error', str(error), code=error.code)
            if automatic:
                previous = self.data['automatic'].get(login_id, {})
                failures = previous.get('failures', 0) + 1 if previous.get('date') == today else 1
                sent_today = (self.data['guesses'].get(login_id) or {}).get('early_sent_date') == today
                self._change(
                    lambda data: data['automatic'].__setitem__(
                        login_id,
                        {
                            'date': today,
                            'complete': bool(error.uncertain or sent_today or failures >= 3),
                            'failures': failures,
                            'code': error.code,
                            'retry_at': (self.now() + timedelta(minutes=5)).isoformat(),
                        },
                    )
                )
        finally:
            with self.lock:
                self.running.discard(login_id)
                self.submitting.discard(login_id)

    def _send_rounds(self, client, login_id: str, auth_code: str, word: str, *, rounds: int, interval: float):
        sent = 0
        last_result = None
        for idx in range(rounds):
            if self.quit.is_set() or login_id in self.cancelled or not feature_running():
                break
            started = time.monotonic()
            last_result = client.send_chat_once(
                auth_code,
                word,
                before_submit=None,
                timeout=(5, 15) if rounds > 1 else (10, 30),
            )
            sent += 1
            if last_result.auth_rejected:
                break
            if idx + 1 < rounds:
                remaining = max(0.0, interval - (time.monotonic() - started))
                if remaining > 0 and self.quit.wait(remaining):
                    break
        return sent, last_result

    def _work(self, login_id: str, automatic: bool, multi: bool = False) -> None:
        today = self.now().date().isoformat()
        unknown_check = False
        cfg = _normalize_settings(self.data.get('settings'))
        rounds = cfg['repeat_count'] if multi else 1
        interval = cfg['interval']
        try:
            saved_word = deepcopy(self.data['saved_words'].get(login_id))
            if saved_word and saved_word.get('date') != today:
                saved_word = None

            pending = deepcopy(self.data['pending'].get(login_id))
            use_prefetched_fast_path = (
                bool(multi and saved_word and saved_word.get('word') and saved_word.get('component_id'))
                and not pending
                and self.now() < self.now().replace(hour=ACTIVE_START_HOUR, minute=5, second=0, microsecond=0)
            )

            if use_prefetched_fast_path:
                word = saved_word['word']
                component_id = saved_word['component_id']
                baseline_ids = list(saved_word.get('baseline_ids') or ())
                baseline_set = set(baseline_ids)
                auth_code = self._resolve_lingxi_token(login_id)

                client = self.client_factory(login_id)
                self._record(
                    login_id,
                    'running',
                    f'已到自动参与时间，使用已保存口令「{word}」连续发送 {rounds} 次（间隔 {interval} 秒），随后进行两次官方复查。',
                )
                self._before(
                    login_id,
                    word=word,
                    component_id=component_id,
                    baseline_ids=baseline_ids,
                    rounds=rounds,
                )
                try:
                    sent, chat_result = self._send_rounds(
                        client, login_id, auth_code, word, rounds=rounds, interval=interval
                    )
                finally:
                    self.submitted(login_id)

                with client.connect() as connected:
                    self._double_verify(
                        connected,
                        login_id,
                        component_id=component_id,
                        word=word,
                        baseline_set=baseline_set,
                        auth_code=auth_code,
                        chat_result=chat_result,
                        sent_rounds=sent,
                        automatic=automatic,
                        today=today,
                    )
                return

            with self.client_factory(login_id).connect() as client:
                raw = client.observe(refresh_config=True)
                resolution = self._store_observation(login_id, raw, self.now().isoformat())
                self._emit_resolution_record(login_id, resolution)

                pending = deepcopy(self.data['pending'].get(login_id))
                if pending:
                    unknown_check = True
                    raise CheckinError(
                        f'上次已提交口令「{pending.get("word", "")}」，官方暂未确认获奖记录；未自动重发，请稍后刷新或在 APP 核对。',
                        'RESULT_UNCERTAIN',
                        409,
                        uncertain=True,
                    )

                code = raw['code']
                data_block = raw['data']
                component_id = raw['component_id']

                if code == 'WON':
                    word = data_block['lxWord']
                    count = len(data_block.get('winRecords') or [])
                    if not resolution:
                        self._record(
                            login_id,
                            'completed',
                            f'口令「{word}」本期已有获奖记录（{count} 项），未重复参与。',
                            code=code,
                        )
                    if automatic:
                        self._change(
                            lambda data: data['automatic'].__setitem__(
                                login_id, {'date': today, 'complete': True, 'code': code}
                            )
                        )
                    return

                if code in TERMINAL_DAILY_CODES:
                    self._record(login_id, 'completed', f'灵犀口令红包：{STATES[code]}，未重复提交。', code=code)
                    if automatic:
                        self._change(
                            lambda data: data['automatic'].__setitem__(
                                login_id, {'date': today, 'complete': True, 'code': code}
                            )
                        )
                    return

                preview_word = _preview_word_from_data(data_block)
                # Allow multi-round pre-open burst if a preview word is available right before 10:00
                can_burst_preview = (
                    multi
                    and code == 'HAVE_NEW'
                    and bool(preview_word)
                    and self.now() < self.now().replace(hour=ACTIVE_START_HOUR, minute=5, second=0, microsecond=0)
                )

                if code in WAITING_CODES and not can_burst_preview:
                    hint = _next_hint_from_data(code, data_block)
                    suffix = f'（{hint}）' if hint else ''
                    self._record(login_id, 'waiting', f'灵犀口令红包：{STATES[code]}{suffix}，待口令开放后再参与。', code=code)
                    if automatic:
                        previous = self.data['automatic'].get(login_id, {})
                        wait_checks = previous.get('wait_checks', 0) + 1 if previous.get('date') == today else 1
                        next_retry = _next_wait_retry(self.now(), data_block)
                        self._change(
                            lambda data: data['automatic'].__setitem__(
                                login_id,
                                {
                                    'date': today,
                                    'complete': next_retry is None or wait_checks >= 14,
                                    'code': code,
                                    'wait_checks': wait_checks,
                                    'retry_at': next_retry.isoformat() if next_retry is not None else '',
                                },
                            )
                        )
                    return

                word = data_block['lxWord'] if code == 'SUCCESS' else preview_word
                current_wins = data_block.get('winRecords') or []
                baseline_ids = flatten_record_keys(list(raw['history']) + list(current_wins))
                baseline_set = set(baseline_ids)

                auth_code = self._resolve_lingxi_token(login_id)

                # Recheck after authentication before spending a chance (for regular SUCCESS flow).
                if code == 'SUCCESS':
                    latest_code, latest_data = client.query_word(component_id)
                    if latest_code == 'WON' and _word_from_data(latest_code, latest_data) == word:
                        latest_history = client.history_records()
                        self._store_observation(
                            login_id,
                            {
                                'component_id': component_id,
                                'code': latest_code,
                                'data': latest_data,
                                'history': latest_history,
                                'campaign': client.campaign,
                            },
                            self.now().isoformat(),
                        )
                        self._record(login_id, 'completed', f'鉴权后核对到口令「{word}」已有获奖记录，未重复参与。', code='WON')
                        if automatic:
                            self._change(
                                lambda data: data['automatic'].__setitem__(
                                    login_id, {'date': today, 'complete': True, 'code': 'WON'}
                                )
                            )
                        return
                    if latest_code != 'SUCCESS' or _word_from_data(latest_code, latest_data) != word:
                        latest_history = client.history_records()
                        self._store_observation(
                            login_id,
                            {
                                'component_id': component_id,
                                'code': latest_code,
                                'data': latest_data,
                                'history': latest_history,
                                'campaign': client.campaign,
                            },
                            self.now().isoformat(),
                        )
                        raise CheckinError('灵犀口令或参与状态已变化，本次未提交。', 'STATE_CHANGED', 409)

                if rounds > 1:
                    self._record(login_id, 'running', f'正在发送当期口令「{word}」共 {rounds} 次（间隔 {interval} 秒），随后两次复查。')
                else:
                    self._record(login_id, 'running', f'正在单次发送当期口令「{word}」，随后进行两次官方记录复查。')

                self._before(
                    login_id,
                    word=word,
                    component_id=component_id,
                    baseline_ids=baseline_ids,
                    rounds=rounds,
                )
                try:
                    sent, chat_result = self._send_rounds(
                        client, login_id, auth_code, word, rounds=rounds, interval=interval
                    )
                finally:
                    self.submitted(login_id)

                self._double_verify(
                    client,
                    login_id,
                    component_id=component_id,
                    word=word,
                    baseline_set=baseline_set,
                    auth_code=auth_code,
                    chat_result=chat_result,
                    sent_rounds=sent,
                    automatic=automatic,
                    today=today,
                )

        except (CheckinError, RequestException, KeyError, TypeError, ValueError) as error:
            if not isinstance(error, CheckinError):
                error = CheckinError('官方数据未完整返回，请刷新核对。', 'UPSTREAM_FORMAT')
            if self.data['pending'].get(login_id) and not getattr(error, 'definitive_rejection', False):
                error.uncertain = True
            if not error.uncertain:
                self._change(lambda data: data['pending'].pop(login_id, None))
            self._record(login_id, 'uncertain' if error.uncertain else 'error', str(error), code=error.code)
            if automatic:
                previous = self.data['automatic'].get(login_id, {})
                failures = previous.get('failures', 0) + 1 if previous.get('date') == today else 1
                checks = previous.get('unknown_checks', 0) + 1 if unknown_check and previous.get('date') == today else 0
                daily_stop = (
                    error.status in {401, 403, 429}
                    or error.code in {'ACCOUNT_MISMATCH', 'COMPONENT_CHANGED', 'UNKNOWN_STATE', 'INVALID_RECORD_ID'}
                    or any(
                        text in str(error)
                        for text in ('不符合', '不满足', '无资格', '非目标', '仅限', '验证', '频繁', '限流')
                    )
                    or failures >= 3
                )
                if error.uncertain:
                    daily_stop = checks >= 2
                self._change(
                    lambda data: data['automatic'].__setitem__(
                        login_id,
                        {
                            'date': today,
                            'complete': daily_stop,
                            'failures': failures,
                            'unknown_checks': checks,
                            'code': error.code,
                            'retry_at': (self.now() + timedelta(minutes=5)).isoformat(),
                        },
                    )
                )
        finally:
            with self.lock:
                self.running.discard(login_id)
                self.submitting.discard(login_id)

    def _double_verify(
        self,
        client,
        login_id: str,
        *,
        component_id: str,
        word: str,
        baseline_set: set[str],
        auth_code: str,
        chat_result,
        sent_rounds: int,
        automatic: bool,
        today: str,
    ) -> None:
        after_code, after_data = client.query_word(component_id)
        after_history = client.history_records()
        confirmed_code, confirmed_data = client.query_word(component_id)

        latest_obs = {
            'request_started': self.now().isoformat(),
            'queried_at': self.now().isoformat(),
            'component_id': component_id,
            'code': confirmed_code,
            'state_label': STATES[confirmed_code],
            'word': _word_from_data(confirmed_code, confirmed_data),
            'preview_word': _preview_word_from_data(confirmed_data),
            'next_hint': _next_hint_from_data(confirmed_code, confirmed_data),
            'win_records': [
                normalize_prize_record(item)
                for item in (confirmed_data.get('winRecords') if isinstance(confirmed_data.get('winRecords'), list) else [])
            ],
            'history_records': [normalize_prize_record(item) for item in after_history],
        }
        self._change(lambda data: data['observations'].__setitem__(login_id, latest_obs))

        if (
            after_code == 'WON'
            and confirmed_code == 'WON'
            and _word_from_data(after_code, after_data) == word
            and _word_from_data(confirmed_code, confirmed_data) == word
        ):
            first_wins = after_data['winRecords']
            second_wins = confirmed_data['winRecords']
            first_keys = extract_record_keys(first_wins)
            second_keys = extract_record_keys(second_wins)
            first_map = {keys: record.get('prizeName') for record, keys in zip(first_wins, first_keys)}
            second_map = {keys: record.get('prizeName') for record, keys in zip(second_wins, second_keys)}
            if first_map != second_map:
                raise CheckinError(
                    '灵犀两次获奖复查的记录 ID 或奖品名称不一致；未重发，未记录新奖励。',
                    'VERIFY_MISMATCH',
                    409,
                    uncertain=True,
                )
            new_records = [
                normalize_prize_record(record)
                for record, keys in zip(first_wins, first_keys)
                if keys.isdisjoint(baseline_set)
            ]
            if not new_records:
                raise CheckinError(
                    '灵犀两次获奖复查未确认新的奖品 ID；未重发，未记录新奖励。',
                    'VERIFY_NO_NEW_ID',
                    409,
                    uncertain=True,
                )
            self._change(lambda data: (data['pending'].pop(login_id, None), data['saved_words'].pop(login_id, None)))
            names = '、'.join(item['prizeName'] for item in new_records)
            self._record(
                login_id,
                'completed',
                f'口令「{word}」已发送 {sent_rounds} 次并两次复查确认新增奖品 {len(new_records)} 项：{names}（历史记录 {len(after_history)} 条）。',
                code='WON',
                prizes=new_records,
            )
            if automatic:
                self._change(
                    lambda data: data['automatic'].__setitem__(
                        login_id, {'date': today, 'complete': True, 'code': 'WON'}
                    )
                )
            return

        if confirmed_code in ('NOT_WON', 'NO_STOCK', 'DAY_TIMES_LIMITED', 'MONTH_TIMES_LIMITED'):
            self._change(lambda data: (data['pending'].pop(login_id, None), data['saved_words'].pop(login_id, None)))
            self._record(
                login_id,
                'completed',
                f'口令「{word}」已发送 {sent_rounds} 次，复查结果：{STATES[confirmed_code]}。',
                code=confirmed_code,
            )
            if automatic:
                self._change(
                    lambda data: data['automatic'].__setitem__(
                        login_id, {'date': today, 'complete': True, 'code': confirmed_code}
                    )
                )
            return

        if chat_result is not None and chat_result.auth_rejected and confirmed_code in ('SUCCESS', 'HAVE_NEW'):
            self.lingxi_token_invalidate(login_id, auth_code)
            self._change(lambda data: data['pending'].pop(login_id, None))
            error = CheckinError(
                '灵犀鉴权被拒绝且复查未见新奖品；已清理旧灵犀令牌，未重发，请刷新账号后重试。',
                'LINGXI_AUTH_REQUIRED',
                401,
            )
            error.definitive_rejection = True
            raise error

        if confirmed_code not in ('SUCCESS', 'HAVE_NEW') or _preview_word_from_data(confirmed_data) != word:
            self._change(lambda data: data['pending'].pop(login_id, None))

        detail = f'（{chat_result.stream_error}）' if (chat_result and chat_result.stream_error) else ''
        raise CheckinError(
            f'已发送 {sent_rounds} 次口令「{word}」{detail}，但两次复查未确认同一口令获奖（当前：{STATES[confirmed_code]}）；未自动重发，请稍后刷新或在 APP 核对。',
            'RESULT_UNCERTAIN',
            409,
            uncertain=True,
        )

    def tick(self) -> None:
        if self.quit.is_set() or self.load_error or not feature_running():
            return
        now = self.now()
        settings = _normalize_settings(self.data.get('settings'))
        if not settings.get('enabled') or now.hour >= ACTIVE_END_HOUR:
            return

        today = now.date().isoformat()
        fetch_at = _parse_hms(now, settings['fetch_time'])
        submit_at = _parse_hms(now, settings['submit_time'])

        for account in self.accounts():
            if account['status'] != 'active':
                continue
            login_id = account['id']
            auto_state = self.data['automatic'].get(login_id, {})
            auto_complete = auto_state.get('date') == today and auto_state.get('complete')

            # Phase 0: On 口令日, send the guessed word at the official early-entry time (e.g. 09:50).
            guess = self.data['guesses'].get(login_id) or {}
            observation = self.data['observations'].get(login_id) or {}
            early_text = self.data['early_targets'].get(login_id) or observation.get('early_at')
            if early_text:
                try:
                    early_at = datetime.fromisoformat(early_text)
                except ValueError:
                    early_at = None
                if (
                    early_at is not None
                    and early_at.date() == now.date()
                    and early_at <= now < submit_at
                    and guess.get('word')
                    and guess.get('early_sent_date') != today
                    and not self.data['pending'].get(login_id)
                ):
                    retry_at = auto_state.get('retry_at') if auto_state.get('date') == today else ''
                    if retry_at and now < datetime.fromisoformat(retry_at):
                        continue
                    self.queue(login_id, 'early', automatic=True)
                    continue

            # Phase 0b: On 猜口令日 (CAN_ADVANCE), run 猜口令 once after fetch_time.
            if (
                now >= fetch_at
                and str(observation.get('queried_at') or '').startswith(today)
                and observation.get('code') == 'CAN_ADVANCE'
                and guess.get('asked_date') != today
                and not self.data['pending'].get(login_id)
            ):
                retry_at = auto_state.get('retry_at') if auto_state.get('date') == today else ''
                if retry_at and now < datetime.fromisoformat(retry_at):
                    continue
                self.queue(login_id, 'guess', automatic=True)
                continue

            if auto_complete:
                continue

            # Phase 1: Prefetch kouling word & warm up Lingxi token between fetch_time and submit_time
            if fetch_at <= now < submit_at:
                saved_word = self.data['saved_words'].get(login_id)
                if saved_word and saved_word.get('date') == today and saved_word.get('token_ready'):
                    continue
                pf = self.data['prefetch'].get(login_id, {})
                if pf.get('date') == today:
                    if pf.get('done'):
                        continue
                    retry_at = pf.get('retry_at')
                    if retry_at and now < datetime.fromisoformat(retry_at):
                        continue
                self.queue(login_id, 'prepare', automatic=True)
                continue

            # Phase 2: Multi-round automatic participation starting at submit_time (default 09:59:50)
            if now >= submit_at:
                if auto_state.get('date') == today:
                    retry_at = auto_state.get('retry_at')
                    if retry_at and now < datetime.fromisoformat(retry_at):
                        continue
                self.queue(login_id, 'claim', automatic=True)

    def login_restored(self, login_id: str) -> None:
        with self.lock:
            if login_id in self.reading:
                self.read_again.add(login_id)

        def edit(data):
            old = data['automatic'].get(login_id)
            if old and old.get('code') in LOGIN_RETRY_CODES:
                data['automatic'].pop(login_id, None)
            pf = data['prefetch'].get(login_id)
            if pf and pf.get('code') in LOGIN_RETRY_CODES:
                data['prefetch'].pop(login_id, None)

        self._change(edit)
        self.tick()

    def busy_login(self, login_id: str) -> bool:
        with self.lock:
            return login_id in self.submitting

    def forget(self, login_id: str) -> None:
        with self.lock:
            self.cancelled.add(login_id)

        def edit(data):
            for field in ('observations', 'saved_words', 'records', 'pending', 'automatic', 'prefetch', 'route_tags', 'guesses', 'early_targets'):
                data[field].pop(login_id, None)

        self._change(edit)

    def start(self) -> None:
        if self.thread is not None:
            return

        def loop():
            while not self.quit.is_set():
                try:
                    self.tick()
                except Exception as error:
                    self.warning = str(error)
                self.quit.wait(0.25)

        self.thread = Thread(target=loop, name=SCOPE + '-timer', daemon=True)
        self.thread.start()

    def shutdown(self, wait: bool = True) -> None:
        self.quit.set()
        if self.thread is not None and wait:
            self.thread.join(2)
        shutdown_regular_executor(self.executor, owns_executor=self._owns_executor, wait=wait, cancel_futures=True)
        shutdown_regular_executor(self.read_executor, owns_executor=self._owns_read_executor, wait=wait, cancel_futures=True)
