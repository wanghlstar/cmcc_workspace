"""猫池自动接码：卡券兑换的「发码 → 收码 → 自动填写」。

流程
----
1. 前端点「获取验证码」→ `POST /api/coupons/use/sms` 由官方把短信发到账号手机号
2. 这里同时起一个后台线程，用 `since=发码时刻` 去局域网短信猫池的转发日志里
   找这个号的**新**短信，抠出 6 位验证码
3. 前端轮询 `GET /api/coupons/use/sms-code` 拿到码后自动填表并提交

为什么不用同步等待：猫池日志是轮询型接口，一条短信通常 3~15 秒才落库，
同步等会把 HTTP 请求拖成长连接，前端容易超时。所以发码接口立刻返回，
取码状态单独轮询。

不在猫池里的号（比如手工加的两个号）返回 `unsupported`，前端退化成手动输入。
"""
from __future__ import annotations

import threading
import time

from workspace import sms_pool

WAIT_SECONDS = 150.0
KEEP_SECONDS = 900.0


def _log(message):
    """把接码过程写进数据目录的 sms_relay.log，排查时不用猜。"""
    try:
        from runtime_paths import DATA_DIR
        path = DATA_DIR / 'sms_relay.log'
        if path.exists() and path.stat().st_size > 256 * 1024:
            path.unlink()
        with path.open('a', encoding='utf-8') as handle:
            handle.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), message))
    except Exception:  # noqa: BLE001  日志失败不影响接码
        pass


class SmsRelay:
    """一次兑换 = 一个 operation_id，各存一份取码状态。"""

    def __init__(self):
        self._items = {}
        self._lock = threading.Lock()

    def watch(self, operation_id, phone, *, since=None):
        """发码成功后调用：登记并在后台等这个号的新验证码。"""
        operation_id = str(operation_id or '')
        phone = str(phone or '').strip()
        if not operation_id or not phone:
            _log('watch 跳过：operation_id=%r phone=%r' % (operation_id[-6:], phone[-4:]))
            return 'unsupported'
        if not sms_pool.supports(phone):
            _log('watch 不支持：%s 不在猫池（池内 %d 个号）' % (phone[-4:], len(sms_pool.pool_phones())))
            return 'unsupported'
        since = str(since or '').strip() or sms_pool.now()
        with self._lock:
            self._prune()
            self._items[operation_id] = {
                'state': 'waiting', 'code': '', 'phone': phone,
                'since': since, 'started': time.monotonic(),
            }
        _log('watch 开始：%s since=%s op=%s' % (phone[-4:], since, operation_id[-6:]))
        threading.Thread(target=self._run, args=(operation_id, phone, since),
                         name='coupon-sms-relay', daemon=True).start()
        return 'waiting'

    def _run(self, operation_id, phone, since):
        code = ''
        try:
            # poll=1.0：猫池落库本身要 3~15 秒，服务端再等 3 秒一轮就白等了。
            # 号码所在的那台设备只有 2 个 GET/轮（sms_pool.find_code 定向拉取），1 秒一轮压力很小。
            code = sms_pool.find_code(phone, since=since, timeout=WAIT_SECONDS, poll=1.0, verbose=False)
        except Exception as error:  # noqa: BLE001  猫池掉线不该影响兑换本身
            _log('find_code 异常：%s: %s' % (type(error).__name__, str(error)[:120]))
            code = ''
        with self._lock:
            item = self._items.get(operation_id)
            if item is None or item['state'] != 'waiting':
                _log('结果丢弃：op=%s 状态已被替换' % operation_id[-6:])
                return
            item['state'] = 'code' if code else 'timeout'
            item['code'] = code
        _log('取码结束：%s -> %s' % (phone[-4:], '成功' if code else 'TIMEOUT'))

    def poll(self, operation_id):
        operation_id = str(operation_id or '')
        with self._lock:
            item = self._items.get(operation_id)
            if item is None:
                _log('poll 未登记：op=%r' % operation_id[-6:] if operation_id else 'poll 未登记：空')
                return {'state': 'idle', 'code': '', 'waited': 0.0}
            if not item.get('polled'):
                item['polled'] = True
                _log('poll 首次到达：op=%s state=%s' % (operation_id[-6:], item['state']))
            return {'state': item['state'], 'code': item['code'],
                    'waited': round(time.monotonic() - item['started'], 1)}

    def forget(self, operation_id):
        with self._lock:
            self._items.pop(str(operation_id or ''), None)

    def _prune(self):
        now = time.monotonic()
        for key in [k for k, v in self._items.items() if now - v['started'] > KEEP_SECONDS]:
            self._items.pop(key, None)
