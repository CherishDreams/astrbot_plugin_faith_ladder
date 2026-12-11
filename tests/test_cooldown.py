"""
Tests for the cooldown manager.
"""

import time
from pathlib import Path

from astrbot_plugin_faith_ladder.cooldown import CooldownManager, cooldown_check


class TestCooldownManager:
    """Tests for the CooldownManager."""

    def test_no_cooldown_initially(self):
        """Test that user has no cooldown initially."""
        cm = CooldownManager()
        assert cm.check_cooldown("u1", 5) is True

    def test_cooldown_after_set(self):
        """Test that cooldown is active after setting."""
        cm = CooldownManager()
        cm.set_cooldown("u1")
        assert cm.check_cooldown("u1", 5) is False

    def test_cooldown_expires(self):
        """Test that cooldown expires after the period."""
        cm = CooldownManager()
        cm.set_cooldown("u1")

        # Manually set the cooldown time to past
        cm._cooldowns["u1"] = time.time() - 10
        assert cm.check_cooldown("u1", 5) is True

    def test_different_users_independent(self):
        """Test that cooldowns are per-user."""
        cm = CooldownManager()
        cm.set_cooldown("u1")
        assert cm.check_cooldown("u1", 5) is False
        assert cm.check_cooldown("u2", 5) is True

    def test_get_remaining(self):
        """Test getting remaining cooldown time."""
        cm = CooldownManager()
        cm.set_cooldown("u1")
        remaining = cm.get_remaining("u1", 5)
        assert 0 < remaining <= 5

    def test_get_remaining_no_cooldown(self):
        """Test remaining is 0 when no cooldown set."""
        cm = CooldownManager()
        assert cm.get_remaining("u1", 5) == 0

    def test_get_remaining_expired(self):
        """Test remaining is 0 when cooldown expired."""
        cm = CooldownManager()
        cm._cooldowns["u1"] = time.time() - 10
        assert cm.get_remaining("u1", 5) == 0

    def test_clear_cooldown(self):
        """Test clearing a user's cooldown."""
        cm = CooldownManager()
        cm.set_cooldown("u1")
        assert cm.check_cooldown("u1", 5) is False

        cm.clear_cooldown("u1")
        assert cm.check_cooldown("u1", 5) is True

    def test_clear_cooldown_nonexistent(self):
        """Test clearing cooldown for user without one doesn't error."""
        cm = CooldownManager()
        cm.clear_cooldown("u1")  # Should not raise

    def test_clear_all(self):
        """Test clearing all cooldowns."""
        cm = CooldownManager()
        cm.set_cooldown("u1")
        cm.set_cooldown("u2")
        cm.set_cooldown("u3")

        cm.clear_all()
        assert cm.check_cooldown("u1", 5) is True
        assert cm.check_cooldown("u2", 5) is True
        assert cm.check_cooldown("u3", 5) is True

    def test_zero_cooldown(self):
        """Test with zero cooldown period."""
        cm = CooldownManager()
        cm.set_cooldown("u1")
        # With 0 second cooldown, should always pass
        assert cm.check_cooldown("u1", 0) is True


class TestNoticeOnce:
    """同一冷却窗口只提示一次：防止冷却中的重复触发刷屏。"""

    def test_claim_requires_active_cooldown(self):
        cm = CooldownManager()
        assert cm.claim_notice("u1") is False

    def test_claim_once_per_window(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        assert cm.claim_notice("u1") is True
        assert cm.claim_notice("u1") is False
        assert cm.claim_notice("u1") is False

    def test_new_window_allows_notice_again(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        assert cm.claim_notice("u1") is True
        cm.set_cooldown("u1")  # 下一次成功执行 → 新窗口
        assert cm.claim_notice("u1") is True

    def test_clear_cooldown_resets_notice(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        assert cm.claim_notice("u1") is True
        cm.clear_cooldown("u1")
        assert cm.claim_notice("u1") is False

    def test_clear_all_resets_notice(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        cm.set_cooldown("u2")
        assert cm.claim_notice("u1") is True
        assert cm.claim_notice("u2") is True
        cm.clear_all()
        assert cm.claim_notice("u1") is False
        assert cm.claim_notice("u2") is False


class TestCooldownCheck:
    """各指令统一走的判定：首次拦截给文案，同一窗口后续静默。"""

    MSG = "冷却中，请 {seconds} 秒后再试。"

    def test_allowed_when_not_in_cooldown(self):
        cm = CooldownManager()
        assert cooldown_check(cm, "u1", 5, self.MSG) == (False, None)

    def test_zero_seconds_allows(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        assert cooldown_check(cm, "u1", 0, self.MSG) == (False, None)

    def test_first_denial_has_message(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        blocked, msg = cooldown_check(cm, "u1", 5, self.MSG)
        assert blocked is True
        assert msg and "秒后再试" in msg

    def test_second_denial_in_same_window_is_silent(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        first = cooldown_check(cm, "u1", 5, self.MSG)
        second = cooldown_check(cm, "u1", 5, self.MSG)
        assert first[0] is True and first[1]
        assert second == (True, None)

    def test_new_window_has_message_again(self):
        cm = CooldownManager()
        cm.set_cooldown("u1")
        cooldown_check(cm, "u1", 5, self.MSG)
        cm.set_cooldown("u1")
        blocked, msg = cooldown_check(cm, "u1", 5, self.MSG)
        assert blocked is True and msg


class TestAllCommandCooldownsUseHelper:
    """静态守卫：指令层不得直接调 check_cooldown，否则「只提示一次」会被绕过。"""

    def test_no_direct_check_cooldown_in_commands(self):
        root = Path(__file__).resolve().parents[1] / "commands"
        offenders = [
            path.name
            for path in sorted(root.glob("*.py"))
            if ".check_cooldown(" in path.read_text(encoding="utf-8")
        ]
        assert not offenders, f"这些模块绕过了 cooldown_check: {offenders}"
