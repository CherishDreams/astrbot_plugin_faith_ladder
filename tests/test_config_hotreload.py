"""
配置热生效：改 WebUI 配置后不重载插件也能立刻生效。

3.10.1 起祷词原文与指令名都是代码常量，不再需要热重建；本文件保留：
- 权限判定结果随 admin_ids 变化立即失效
- 祷词缓存按常量构建一次的正确性
"""

from astrbot_plugin_faith_ladder.commands.prayer import PrayerCommandsMixin
from astrbot_plugin_faith_ladder.messages import CMD_NAMES
from astrbot_plugin_faith_ladder.plugin_config import config_snapshot
from astrbot_plugin_faith_ladder.prayer_messages import PRAYER_TEXTS


class _PrayerHost(PrayerCommandsMixin):
    """最小宿主：只需要构建祷词缓存。"""

    def __init__(self):
        self._prayer_cache = {}
        self._command_prefixes = set()


def _host():
    host = _PrayerHost()
    host._build_prayer_cache()
    return host


class TestPrayerCacheFromConstants:
    def test_all_prayers_are_loaded(self):
        host = _host()
        expected = sum(len(v) for v in PRAYER_TEXTS.values())
        assert len(host._prayer_cache) == expected
        assert host._prayer_cache["命若繁星望而不及"] == "命运"

    def test_command_prefixes_come_from_constants(self):
        host = _host()
        assert host._command_prefixes == set(CMD_NAMES.values())
        assert host._is_command_message("天梯榜") is True
        assert host._is_command_message("自由发言") is False


class TestPermissionCacheHotReload:
    async def test_deprecated_config_whitelist_no_longer_grants(self, db_manager):
        """WebUI 的 whitelist 配置已废弃：改它既不授权，也不该刷新权限缓存。"""
        from astrbot_plugin_faith_ladder.permission_service import PermissionService

        config = {"admin_ids": [], "whitelist": []}
        service = PermissionService(db_manager, config_getter=lambda: config)

        assert await service.check_score_permission("10001") is False

        # 这一层已经不再参与判定——权限只认 admin_ids 与 DB 白名单
        config["whitelist"] = [{"type": "user", "id": "10001"}]
        assert await service.check_score_permission("10001") is False

    async def test_admin_ids_change_invalidates_cached_result(self, db_manager):
        from astrbot_plugin_faith_ladder.permission_service import PermissionService

        config = {"admin_ids": [], "whitelist": []}
        service = PermissionService(db_manager, config_getter=lambda: config)

        assert await service.check_score_permission("10002") is False
        config["admin_ids"] = ["10002"]
        assert await service.check_score_permission("10002") is True

    async def test_unchanged_config_still_hits_cache(self, db_manager):
        """配置没变时缓存要继续命中，否则每次指令都打一次 DB。"""
        from astrbot_plugin_faith_ladder.permission_service import PermissionService

        calls = {"n": 0}
        original = db_manager.is_whitelisted

        async def counting(user_id):
            calls["n"] += 1
            return await original(user_id)

        db_manager.is_whitelisted = counting
        config = {"admin_ids": [], "whitelist": []}
        service = PermissionService(db_manager, config_getter=lambda: config)

        await service.check_score_permission("10003")
        await service.check_score_permission("10003")
        assert calls["n"] == 1, "无配置变化时应命中缓存"

    async def test_explicit_invalidate_still_works(self, db_manager):
        """白名单增删路径调用的 invalidate_cache 语义不变。"""
        from astrbot_plugin_faith_ladder.permission_service import PermissionService

        config = {"admin_ids": [], "whitelist": []}
        service = PermissionService(db_manager, config_getter=lambda: config)
        assert await service.check_score_permission("10004") is False

        await db_manager.add_to_whitelist("user", "10004", "tester")
        await db_manager.commit()
        service.invalidate_cache("10004")

        assert await service.check_score_permission("10004") is True


class TestSnapshotHelper:
    def test_snapshot_changes_with_value(self):
        keys = ("admin_ids",)
        assert config_snapshot({}, keys) != config_snapshot({"admin_ids": ["1"]}, keys)

    def test_snapshot_stable_for_same_value(self):
        keys = ("admin_ids", "whitelist")
        a = config_snapshot({"admin_ids": ["1"], "whitelist": [{"id": "2"}]}, keys)
        b = config_snapshot({"admin_ids": ["1"], "whitelist": [{"id": "2"}]}, keys)
        assert a == b

    def test_snapshot_treats_null_as_default(self):
        keys = ("admin_ids",)
        assert config_snapshot({"admin_ids": None}, keys) == config_snapshot({}, keys)
