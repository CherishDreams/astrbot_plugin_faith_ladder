"""JSON 道具库解析测试。"""

import json
from pathlib import Path

import pytest

from astrbot_plugin_faith_ladder.lottery_service import LotteryService
from astrbot_plugin_faith_ladder.models import VALID_FAITHS


def _pool_dict(complete=True, counts=("C", 2)):
    data = {}
    n = 0
    for index, faith in enumerate(VALID_FAITHS):
        if not complete and index == 0:
            data[faith] = {"C": [], "B": [], "A": []}
            continue
        groups = {}
        for grade, number in (("C", counts[1]), ("B", 2), ("A", 1)):
            names = []
            for _ in range(number):
                n += 1
                names.append(f"{faith}{grade}{n}")
            groups[grade] = names
        data[faith] = groups
    return data


def _write(path: Path, data) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


@pytest.mark.asyncio
class TestPoolJson:
    async def test_complete_pool(self, db_manager, tmp_path):
        path = tmp_path / "pool.json"
        _write(path, _pool_dict())
        svc = LotteryService(db_manager, pool_path=path)
        state = svc.pool_status()
        assert state.complete is True
        assert state.total == 80
        assert state.counts == {"A": 16, "B": 32, "C": 32}
        assert state.errors == []

    async def test_missing_file_copies_example_once(self, db_manager, tmp_path):
        path = tmp_path / "lottery_pool.json"
        svc = LotteryService(db_manager, pool_path=path)
        state = svc.pool_status()
        assert path.exists()
        assert state.complete is False
        assert state.total == 0
        # 手动写成完整池后，下一次按 mtime 生效；不会被模板覆盖
        _write(path, _pool_dict())
        state2 = svc.pool_status()
        assert state2.complete is True

    async def test_existing_invalid_file_is_not_overwritten(self, db_manager, tmp_path):
        path = tmp_path / "lottery_pool.json"
        original = '{"_说明": "manual"}'
        path.write_text(original, encoding="utf-8")
        svc = LotteryService(db_manager, pool_path=path)
        state = svc.pool_status()
        assert state.complete is False
        assert path.read_text(encoding="utf-8") == original

    async def test_missing_faith(self, db_manager, tmp_path):
        data = _pool_dict()
        data.pop(VALID_FAITHS[0])
        path = tmp_path / "pool.json"
        _write(path, data)
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False
        assert any("缺少信仰" in e for e in state.errors)

    async def test_unknown_faith(self, db_manager, tmp_path):
        data = _pool_dict()
        data["不存在"] = {"C": [], "B": [], "A": []}
        path = tmp_path / "pool.json"
        _write(path, data)
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False
        assert any("未知信仰" in e for e in state.errors)

    async def test_wrong_counts(self, db_manager, tmp_path):
        path = tmp_path / "pool.json"
        _write(path, _pool_dict(counts=("C", 1)))
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False
        assert any("需要 2 件" in e for e in state.errors)

    async def test_duplicate_name(self, db_manager, tmp_path):
        data = _pool_dict()
        data[VALID_FAITHS[1]]["C"][0] = data[VALID_FAITHS[0]]["C"][0]
        path = tmp_path / "pool.json"
        _write(path, data)
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False
        assert any("重复" in e for e in state.errors)

    async def test_grade_suffix_rejected(self, db_manager, tmp_path):
        data = _pool_dict()
        data[VALID_FAITHS[0]]["C"][0] = "铁剑（C级）"
        path = tmp_path / "pool.json"
        _write(path, data)
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False
        assert any("非法道具名" in e for e in state.errors)

    async def test_whitespace_name_rejected(self, db_manager, tmp_path):
        data = _pool_dict()
        data[VALID_FAITHS[0]]["C"][0] = "铁 剑"
        path = tmp_path / "pool.json"
        _write(path, data)
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False

    async def test_long_name_rejected(self, db_manager, tmp_path):
        data = _pool_dict()
        data[VALID_FAITHS[0]]["C"][0] = "剑" * 31
        path = tmp_path / "pool.json"
        _write(path, data)
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False

    async def test_invalid_json(self, db_manager, tmp_path):
        path = tmp_path / "pool.json"
        path.write_text("{not json", encoding="utf-8")
        state = LotteryService(db_manager, pool_path=path).pool_status()
        assert state.complete is False
        assert any("JSON" in e for e in state.errors)

    async def test_list_format_a_to_c(self, db_manager, tmp_path):
        from astrbot_plugin_faith_ladder.lottery_messages import format_pool_list

        path = tmp_path / "pool.json"
        _write(path, _pool_dict())
        state = LotteryService(db_manager, pool_path=path).pool_status()
        text = format_pool_list(state)
        assert text.index("A级") < text.index("B级") < text.index("C级")
        assert text.count("\n") >= 80
