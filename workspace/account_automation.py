"""Per-account automation switches shared by the timed modules.

The scheduled work of 星动日 / 天天转金喜 / 网龄惊喜礼 covers every active account
by design. Some accounts should stay usable manually without joining the
automation, so each module asks this store before queuing automatic work;
manual runs never consult it.
"""
from copy import deepcopy
from threading import RLock

from workspace.accounts.storage import LoginStorageError

PLATFORM_ID = 'account-automation'
FEATURES = {'star-day': '星动日', 'daily-gold': '天天转金喜', 'net-age': '网龄惊喜礼',
            'seed': 'AI豆苗养成记', 'cmlive': '追剧领福利', 'he-equity': '河北周三权益日',
            'welfare-officer': '灵犀福利官', 'zhouzhou': '周周有权益',
            'xyzz': '幸运转转赚', 'huashi': '花式宠你季', 'lucky-three': '幸运三日签'}


class AccountAutomation:
    def __init__(self, storage=None):
        self.storage, self.lock, self.disabled, self.warning = storage, RLock(), {}, ''
        if storage is not None:
            try:
                saved = storage.load_activity_data(PLATFORM_ID)
            except LoginStorageError as error:
                self.warning, saved = str(error), None
            if isinstance(saved, dict) and isinstance(saved.get('off'), dict):
                self.disabled = {feature: {item for item in ids if isinstance(item, str)}
                                 for feature, ids in saved['off'].items()
                                 if feature in FEATURES and isinstance(ids, list)}

    def enabled(self, feature, login_id) -> bool:
        with self.lock:
            return login_id not in self.disabled.get(feature, ())

    def switch(self, feature, login_id, enabled: bool) -> bool:
        with self.lock:
            changed = deepcopy(self.disabled)
            bucket = set(changed.get(feature, ()))
            bucket.discard(login_id) if enabled else bucket.add(login_id)
            changed[feature] = bucket
            if self.storage is not None:
                self.storage.save_activity_data(PLATFORM_ID, {
                    'off': {key: sorted(value) for key, value in changed.items() if value}})
            self.disabled = changed
            return enabled

    def public(self, accounts):
        with self.lock:
            return [{'id': account['id'], 'name': account.get('name', ''),
                     'phone_masked': account.get('phone_masked', ''), 'status': account.get('status', ''),
                     'switches': {feature: account['id'] not in self.disabled.get(feature, ())
                                  for feature in FEATURES}}
                    for account in accounts]
