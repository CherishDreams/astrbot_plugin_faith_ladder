"""全群累计抽奖投入、概率档位与重置的测试。"""

import asyncio
import json
import random
from pathlib import Path
from types import SimpleNamespace

import pytest
import pytest_asyncio

from astrbot_plugin_faith_ladder import constants
from astrbot_plugin_faith_ladder import lottery_service as lottery_service_module
from astrbot_plugin_faith_ladder.db_manager import DatabaseManager
from astrbot_plugin_faith_ladder.lottery_service import LotteryService
from astrbot_plugin_faith_ladder.models import VALID_FAITHS


def _write_pool(path: Path) -> dict:
    data = {}
    n = 0
    for faith in VALID_FAITHS:
        groups = {}
        for grade, count in (("C", 2), ("B", 2), ("A", 1)):
            names = []
            for _ in range(count):
                n += 1
                names.append(f"{faith}{grade}{n}")
            groups[grade] = names
        data[faith] = groups
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


class _FakeRandom:
    def __init__(self, rolls=None, pick=0):
        self.rolls = list(rolls) if rolls is not None else [0.5]
        self.pick = pick

    def random(self):
        if len(self.rolls) > 1:
            return self.rolls.pop(0)
        return self.rolls[0]

    def choice(self, seq):
        return seq[self.pick % len(seq)]


@pytest_asyncio.fixture
async def ctx(db_manager, tmp_path):
    pool_path = tmp_path / "lottery_pool.json"
    _write_pool(pool_path)
    svc = LotteryService(db_manager, capacity_getter=lambda: 50, pool_path=pool_path)
    await db_manager.upsert_player("g1", "u1", "Alice")
    await db_manager.upsert_player("g1", "u2", "Bob")
    await db_manager.update_faith_points("g1", "u1", 50000, "test", "seed")
    await db_manager.update_faith_points("g1", "u2", 50000, "test", "seed")
    return db_manager, svc, pool_path


class TestInvestmentRates:
    @pytest.mark.parametrize(
        "invested,steps",
        [
            (0, 0), (9_999, 0), (10_000, 1), (19_999, 1),
            (20_000, 2), (39_999, 3), (40_000, 4), (999_999, 4),
        ],
    )
    def test_steps(self, invested, steps):
        assert LotteryService._invest_steps(invested) == steps

    @pytest.mark.parametrize(
        "invested,a_pct,c_pct",
        [
            (0, 1, 70), (10_000, 2, 69), (20_000, 3, 68),
            (30_000, 4, 67), (40_000, 5, 66), (99_999, 5, 66),
        ],
    )
    def test_rates(self, invested, a_pct, c_pct):
        a_rate, b_rate, c_rate = LotteryService._rates_for_invested(invested)
        assert round(a_rate * 100) == a_pct
        assert round(b_rate * 100) == 25
        assert round(c_rate * 100) == c_pct
        assert round((a_rate + b_rate + c_rate) * 100) == 96

    def test_base_rates_and_derived_bounds(self):
        assert round(constants.LOTTERY_A_RATE * 100) == 1
        assert round(constants.LOTTERY_B_RATE * 100) == 25
        assert round(constants.LOTTERY_C_RATE * 100) == 70
        assert round(constants.LOTTERY_EMPTY_RATE * 100) == 4
        assert round(
            (constants.LOTTERY_A_RATE + constants.LOTTERY_B_RATE
             + constants.LOTTERY_C_RATE + constants.LOTTERY_EMPTY_RATE) * 100
        ) == 100
        assert round(constants.LOTTERY_A_RATE_MAX * 100) == 5
        assert round(constants.LOTTERY_C_RATE_MIN * 100) == 66

    def test_roll_boundaries_at_second_step(self, monkeypatch):
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.019999]))
        assert LotteryService._roll_grade(10_000) == "A"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.02]))
        assert LotteryService._roll_grade(10_000) == "B"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.269999]))
        assert LotteryService._roll_grade(10_000) == "B"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.27]))
        assert LotteryService._roll_grade(10_000) == "C"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.959999]))
        assert LotteryService._roll_grade(10_000) == "C"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.960001]))
        assert LotteryService._roll_grade(10_000) is None

    def test_roll_boundaries_at_cap(self, monkeypatch):
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.049999]))
        assert LotteryService._roll_grade(40_000) == "A"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.05]))
        assert LotteryService._roll_grade(40_000) == "B"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.299999]))
        assert LotteryService._roll_grade(40_000) == "B"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.30]))
        assert LotteryService._roll_grade(40_000) == "C"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.959999]))
        assert LotteryService._roll_grade(40_000) == "C"
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.960001]))
        assert LotteryService._roll_grade(40_000) is None

    def test_empty_rate_seeded_at_base_and_cap(self, monkeypatch):
        for invested in (0, 40_000):
            rng = random.Random(20261212 + invested)
            monkeypatch.setattr(
                lottery_service_module,
                "random",
                SimpleNamespace(random=rng.random),
            )
            rolls = 100_000
            empty = sum(
                1 for _ in range(rolls)
                if LotteryService._roll_grade(invested) is None
            )
            assert abs(empty / rolls - 0.04) < 0.004


@pytest.mark.asyncio
class TestGroupInvestment:
    async def test_single_and_ten_increment(self, ctx, monkeypatch):
        db, svc, _ = ctx
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))
        out = await svc.draw("g1", "u1", "Alice", 1, request_id="s1")
        assert out.ok is True
        assert await db.get_lottery_group_invested("g1") == constants.LOTTERY_SINGLE_COST

        out2 = await svc.draw("g1", "u1", "Alice", 10, request_id="t1")
        assert out2.ok is True
        assert await db.get_lottery_group_invested("g1") == (
            constants.LOTTERY_SINGLE_COST + constants.LOTTERY_TEN_COST
        )

    async def test_group_shared_by_players(self, ctx, monkeypatch):
        db, svc, _ = ctx
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))
        await svc.draw("g1", "u1", "Alice", 1, request_id="a1")
        await svc.draw("g1", "u2", "Bob", 1, request_id="b1")
        assert await db.get_lottery_group_invested("g1") == 320

    async def test_groups_are_isolated(self, ctx, monkeypatch):
        db, svc, _ = ctx
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))
        await svc.draw("g1", "u1", "Alice", 1, request_id="a1")
        assert await db.get_lottery_group_invested("g2") == 0

    async def test_replay_does_not_increment(self, ctx, monkeypatch):
        db, svc, _ = ctx
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))
        await svc.draw("g1", "u1", "Alice", 1, request_id="same")
        replay = await svc.draw("g1", "u1", "Alice", 1, request_id="same")
        assert replay.code == "replay"
        assert await db.get_lottery_group_invested("g1") == 160

    async def test_failure_does_not_increment(self, ctx, monkeypatch):
        db, svc, _ = ctx
        await db.update_faith_points("g1", "u1", -50000, "test", "drain")
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))
        out = await svc.draw("g1", "u1", "Alice", 1, request_id="fail")
        assert out.code == "insufficient"
        assert await db.get_lottery_group_invested("g1") == 0

    async def test_cancelled_after_counter_rolls_back(self, ctx, monkeypatch):
        db, svc, _ = ctx
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))

        async def boom(*args, **kwargs):
            raise asyncio.CancelledError()

        monkeypatch.setattr(db, "save_economy_op", boom)
        with pytest.raises(asyncio.CancelledError):
            await svc.draw("g1", "u1", "Alice", 1, request_id="cancel")
        assert await db.get_lottery_group_invested("g1") == 0
        assert (await db.get_player("g1", "u1")).faith_points == 50000

    async def test_crossing_uses_old_rate_and_next_uses_new(self, ctx, monkeypatch):
        db, svc, _ = ctx
        await db.add_lottery_group_invested("g1", 9_900)
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.015]))
        first = await svc.draw("g1", "u1", "Alice", 1, request_id="c1")
        assert first.rate_crossed is True
        assert "全群累计投入达到 10000 点" in first.reply
        assert await db.get_lottery_group_invested("g1") == 10_060
        assert first.draws[0].grade == "B", "跨档当次仍用旧档"

        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.015]))
        second = await svc.draw("g1", "u1", "Alice", 1, request_id="c2")
        assert second.rate_crossed is False
        assert second.draws[0].grade == "A", "下一次才用 2% 档"

    async def test_cap_notice(self, ctx, monkeypatch):
        db, svc, _ = ctx
        await db.add_lottery_group_invested("g1", 39_900)
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.045]))
        out = await svc.draw("g1", "u1", "Alice", 1, request_id="cap")
        assert out.rate_crossed is True
        assert "达到 40000 点" in out.reply
        assert "A 级基础概率提升至 5%" in out.reply
        assert "C 级降至 66%" in out.reply
        assert "已封顶" in out.reply
        assert await db.get_lottery_group_invested("g1") == 40_060

    async def test_rate_status(self, ctx):
        db, svc, _ = ctx
        await db.add_lottery_group_invested("g1", 12_500)
        info = await svc.rate_status("g1")
        assert info["invested"] == 12_500
        assert info["a_pct"] == 2 and info["c_pct"] == 69
        assert info["empty_pct"] == 4
        assert info["next_threshold"] == 20_000
        assert info["capped"] is False

    async def test_reset_returns_old_and_removes_row(self, ctx):
        db, svc, _ = ctx
        await db.add_lottery_group_invested("g1", 12_500)
        assert await svc.reset_group_invested("g1") == 12_500
        assert await db.get_lottery_group_invested("g1") == 0
        assert await svc.reset_group_invested("g1") == 0

    async def test_empty_group_rejected(self, ctx):
        db, svc, _ = ctx
        for group_id in ("", "None", "null", "  "):
            out = await svc.draw(group_id, "u1", "Alice", 1, request_id="bad")
            assert out.code == "bad_group"
        assert await db.get_lottery_group_invested("g1") == 0

    async def test_delete_all_players_resets_but_delete_player_does_not(self, ctx):
        db, svc, _ = ctx
        await db.add_lottery_group_invested("g1", 12_500)
        await db.delete_player("g1", "u1")
        assert await db.get_lottery_group_invested("g1") == 12_500
        await db.delete_all_players("g1")
        assert await db.get_lottery_group_invested("g1") == 0

    async def test_concurrent_draws_do_not_lose_updates(self, ctx, monkeypatch):
        db, svc, _ = ctx
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))
        first = svc.draw("g1", "u1", "Alice", 1, request_id="p1")
        second = svc.draw("g1", "u2", "Bob", 1, request_id="p2")
        await asyncio.gather(first, second)
        assert await db.get_lottery_group_invested("g1") == 320

    async def test_restart_preserves_group_total(self, temp_data_dir, monkeypatch):
        pool_path = temp_data_dir / "lottery_pool.json"
        _write_pool(pool_path)
        db = DatabaseManager(temp_data_dir)
        await db.initialize()
        await db.upsert_player("g1", "u1", "Alice")
        await db.update_faith_points("g1", "u1", 10000, "test", "seed")
        svc = LotteryService(db, capacity_getter=lambda: 50, pool_path=pool_path)
        monkeypatch.setattr(lottery_service_module, "random", _FakeRandom([0.5]))
        await svc.draw("g1", "u1", "Alice", 1, request_id="r1")
        await db.close()

        db2 = DatabaseManager(temp_data_dir)
        await db2.initialize()
        assert await db2.get_lottery_group_invested("g1") == 160
        await db2.close()
