"""移动云盘活动包：趣玩AI 与 会员宠爱礼（mCloudDay），纯 Python 协议。"""

from .client import CloudPlayClient
from .scheduler import CloudPlayScheduler

__all__ = ['CloudPlayClient', 'CloudPlayScheduler']
