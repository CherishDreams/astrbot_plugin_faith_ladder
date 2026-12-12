"""
储物空间彩蛋：3.10.1 起取消持续窗口，每次查询独立掷骰，命中即回一条内置文案。

命令层跑真实的 `_query_inventory_impl`，覆盖：
- 概率命中 / 未命中
- 开关关闭
- 诸神不参与掷骰
- 普通玩家的查询冷却（与「查询」共用时长、独立窗口）
"""

import pytest

from astrbot_plugin_faith_ladder.commands import query as query_module
from astrbot_plugin_faith_ladder.commands.config import ConfigMixin
from astrbot_plugin_faith_ladder.commands.gate import GateMixin
from astrbot_plugin_faith_ladder.commands.query import QueryCommandsMixin
from astrbot_plugin_faith_ladder.cooldown import CooldownManager
from astrbot_plugin_faith_ladder.messages import INVENTORY_EASTER_EGG_MESSAGES
from astrbot_plugin_faith_ladder.models import Player

EGG = INVENTORY_EASTER_EGG_MESSAGES[0]


class _FixedRandom:
    """替身 random：掷骰结果固定，choice 取第一条。"""

    def __init__(self, roll: float):
        self.roll = roll
        self.rolls = 0

    def random(self):
        self.rolls += 1
        return self.roll

    def choice(self, seq):
        return seq[0]


class _Service:
    """替身 ladder_service：返回可识别的"真实储物空间"。"""

    def __init__(self):
        self.calls = []

    async def get_inventory_text(self, group_id, player_name):
        self.calls.append((group_id, player_name))
        return f"═══ {player_name} 的储物空间 ═══"


class _Event:
    def __init__(self, sender_id="999"):
        self._sender_id = sender_id
        self.stopped = False

    def get_sender_id(self):
        return self._sender_id

    def plain_result(self, text):
        return text

    def stop_event(self):
        self.stopped = True


class _Host(ConfigMixin, GateMixin, QueryCommandsMixin):
    """最小宿主：只实现 `_query_inventory_impl` 走到的那些钩子。"""

    def __init__(self, db_manager, config, has_perm=False, args=None):
        self.config = config
        self.db_manager = db_manager
        self.ladder_service = _Service()
        self.cooldown_manager = CooldownManager()
        self._has_perm = has_perm
        self._args = args

    async def _check_perm(self, event):
        return self._has_perm

    async def _resolve_self_player(self, event):
        return Player(player_id="u1", group_id="100", player_name="Alice")

    def _get_group_id(self, event):
        return "100"

    def _get_args(self, event, name):
        return self._args

    async def _send_forward_text(self, event, group_id, title, text):
        return False  # 让实现体回落到纯文本，便于断言


def _cfg(**overrides):
    config = {
        "inventory_easter_egg_enabled": True,
        "inventory_easter_egg_probability": 0.5,
        "player_cooldown_seconds": 600,
    }
    config.update(overrides)
    return config


async def _run(host):
    return [r async for r in QueryCommandsMixin._query_inventory_impl(host, _Event())]


REAL = "═══ Alice 的储物空间 ═══"


@pytest.mark.asyncio
class TestEasterEggOnRealCommand:
    """命令层：跑真实实现体。"""

    async def test_hit_replies_builtin_egg(self, db_manager, monkeypatch):
        monkeypatch.setattr(query_module, "random", _FixedRandom(0.0))
        host = _Host(db_manager, _cfg())

        assert await _run(host) == [EGG]
        assert host.ladder_service.calls == []

    async def test_miss_returns_real_inventory(self, db_manager, monkeypatch):
        monkeypatch.setattr(query_module, "random", _FixedRandom(0.99))
        host = _Host(db_manager, _cfg())

        assert await _run(host) == [REAL]
        assert host.ladder_service.calls == [("100", "Alice")]

    async def test_disabled_skips_easter_egg(self, db_manager, monkeypatch):
        monkeypatch.setattr(query_module, "random", _FixedRandom(0.0))
        host = _Host(db_manager, _cfg(inventory_easter_egg_enabled=False))
        assert await _run(host) == [REAL]

    async def test_gods_do_not_roll_easter_egg(self, db_manager, monkeypatch):
        fake = _FixedRandom(0.0)
        monkeypatch.setattr(query_module, "random", fake)
        host = _Host(db_manager, _cfg(), has_perm=True, args="Alice")

        assert await _run(host) == [REAL]
        assert fake.rolls == 0

    async def test_no_window_table_anymore(self, db_manager):
        """旧的彩蛋窗口读写接口已删除，避免以后又被接回去。"""
        assert not hasattr(db_manager, "get_active_inventory_easter_egg")
        assert not hasattr(db_manager, "set_inventory_easter_egg")


@pytest.mark.asyncio
class TestInventoryCooldown:
    """普通玩家查储物空间有冷却；诸神与批量查询豁免。"""

    async def test_second_query_is_blocked(self, db_manager):
        host = _Host(db_manager, _cfg(player_cooldown_seconds=600, inventory_easter_egg_probability=0.0))
        assert await _run(host) == [REAL]
        second = await _run(host)
        assert len(second) == 1
        assert "储物空间查询冷却中" in second[0]

    async def test_gods_are_exempt(self, db_manager):
        host = _Host(
            db_manager,
            _cfg(player_cooldown_seconds=600, inventory_easter_egg_probability=0.0),
            has_perm=True, args="Alice",
        )
        assert await _run(host) == [REAL]
        assert await _run(host) == [REAL]

    async def test_cooldown_below_minimum_still_blocks(self, db_manager):
        """0 不再表示不限制；低于 600 一律按 600。"""
        host = _Host(db_manager, _cfg(player_cooldown_seconds=0, inventory_easter_egg_probability=0.0))
        assert await _run(host) == [REAL]
        second = await _run(host)
        assert len(second) == 1
        assert "冷却中" in second[0]
