"""
Cooldown manager for query anti-spam.
"""

import time
from typing import Dict, Optional, Tuple

# 常量
CLEANUP_THRESHOLD_SECONDS = 7200  # 2小时
CLEANUP_SIZE_THRESHOLD = 100


class CooldownManager:
    """Manages per-user query cooldowns."""

    def __init__(self):
        """内存态冷却表 {key: 上次触发时间戳}。进程重启即清空，故冷却不跨重启。

        `_notified` 记「本冷却窗口是否已经提示过一次」：值是窗口起点的 last_used。
        冷却窗口内反复触发时只回一次「冷却中」，避免刷屏；`set_cooldown` 开新窗口
        时清掉标记，下一次命中可以再提示一次。
        """
        self._cooldowns: Dict[str, float] = {}
        self._notified: Dict[str, float] = {}

    def check_cooldown(self, user_id: str, cooldown_seconds: int) -> bool:
        """
        Check if a user is still in cooldown.
        Returns True if the user CAN proceed (not in cooldown).
        Returns False if the user is still in cooldown.
        """
        last_used = self._cooldowns.get(user_id, 0)
        return (time.time() - last_used) >= cooldown_seconds

    def claim_notice(self, user_id: str) -> bool:
        """同一冷却窗口内是否还要回一次提示。

        返回 True 表示调用方应发出提示；False 表示这个窗口已经提示过，保持静默。
        只应在 `check_cooldown()` 返回 False 之后调用。
        """
        last_used = self._cooldowns.get(user_id)
        if last_used is None:
            return False
        if self._notified.get(user_id) == last_used:
            return False
        self._notified[user_id] = last_used
        return True

    def set_cooldown(self, user_id: str):
        """Set the cooldown timer for a user to now（同时开启新的提示窗口）。"""
        self._cleanup_if_needed()
        self._cooldowns[user_id] = time.time()
        self._notified.pop(user_id, None)

    def get_remaining(self, user_id: str, cooldown_seconds: int) -> float:
        """Get remaining cooldown time in seconds. Returns 0 if not in cooldown."""
        last_used = self._cooldowns.get(user_id, 0)
        remaining = cooldown_seconds - (time.time() - last_used)
        return max(0, remaining)

    def clear_cooldown(self, user_id: str):
        """Clear cooldown for a user."""
        self._cooldowns.pop(user_id, None)
        self._notified.pop(user_id, None)

    def clear_all(self):
        """Clear all cooldowns."""
        self._cooldowns.clear()
        self._notified.clear()

    def _cleanup_if_needed(self):
        """Periodically purge expired cooldown entries to prevent unbounded memory growth."""
        if len(self._cooldowns) <= CLEANUP_SIZE_THRESHOLD:
            return
        now = time.time()
        expired = [k for k, v in self._cooldowns.items() if now - v > CLEANUP_THRESHOLD_SECONDS]
        for k in expired:
            self._cooldowns.pop(k, None)
            self._notified.pop(k, None)


def cooldown_check(
    manager: CooldownManager,
    key: str,
    seconds: int,
    message: str,
) -> Tuple[bool, Optional[str]]:
    """冷却判定 + 「同一冷却窗口只提示一次」。

    返回 `(是否被拦截, 本次要发的提示文案)`：
    - 未在冷却中 → `(False, None)`，调用方照常执行
    - 冷却中且本窗口还没提示过 → `(True, 文案)`
    - 冷却中但本窗口已提示过 → `(True, None)`，调用方静默跳过

    所有指令的冷却都走这里：各写一份「只提示一次」的状态必然会漏，且文案里的
    剩余秒数只在真正要提示时才计算。
    """
    if seconds <= 0 or manager.check_cooldown(key, seconds):
        return False, None
    if not manager.claim_notice(key):
        return True, None
    remaining = manager.get_remaining(key, seconds)
    return True, message.format(seconds=f"{remaining:.0f}")
