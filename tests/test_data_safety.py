"""跨业务数据安全回归。"""
import asyncio
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_faith_ladder.ladder_service import LadderService


async def register(db, name, qq):
    return (await LadderService(db).register_player(
        '100', name, '生命', '战士', 1000, 100, 'op', qq_id=qq,
    ))[0]


async def test_nested_rollback(db_manager):
    db = db_manager
    with pytest.raises(RuntimeError):
        async with db.transaction():
            await db.upsert_player('100', 'outer', 'A')
            with pytest.raises(ValueError):
                async with db.transaction():
                    await db.upsert_player('100', 'inner', 'B')
                    raise ValueError
            assert not await db.get_player('100', 'inner')
            assert await db.get_player('100', 'outer')
            raise RuntimeError
    assert not await db.get_all_players_in_group('100')


async def test_cross_group_commit_after_failure(db_manager, monkeypatch):
    db = db_manager
    await register(db, 'A', '101')
    original = db.add_item_capped

    async def fail_second(*args, **kwargs):
        if args[2] == 'Y':
            raise RuntimeError
        return await original(*args, **kwargs)

    monkeypatch.setattr(db, 'add_item_capped', fail_second)
    with pytest.raises(RuntimeError):
        await LadderService(db).give_items('100', 'A', [('X', 1), ('Y', 1)])
    await db.upsert_player('200', 'other', 'B')
    await db.close()
    await db.initialize()
    p = await db.get_player_by_name('100', 'A')
    assert not await db.get_player_items('100', p.player_id)


async def test_cancel_and_commit_failure(db_manager, monkeypatch):
    db = db_manager
    entered = asyncio.Event()

    async def worker():
        async with db.transaction():
            await db.upsert_player('100', '101', 'A')
            entered.set()
            await asyncio.Event().wait()

    task = asyncio.create_task(worker())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with monkeypatch.context() as mp:
        mp.setattr(db._db, 'commit', AsyncMock(side_effect=OSError))
        with pytest.raises(OSError):
            async with db.transaction():
                await db.upsert_player('100', '102', 'B')
    await db.upsert_player('200', '103', 'C')
    assert not await db.get_all_players_in_group('100')
