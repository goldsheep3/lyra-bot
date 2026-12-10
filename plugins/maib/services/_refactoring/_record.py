"""services/record.py 成绩记录 CRUD 与聚合操作"""
from __future__ import annotations

from typing import Sequence, NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ... import utils
from ...utils.constants import UNKNOWN_PROVIDER
from ...utils.enums import Server
from .. import _models as db
from .._record import MaiDataTitleKey, _load_unique_shortids

__all__ = [
    "get_record_achs",
    "backfill_record_shortids",
]


# TODO 缺 provider
class AchKey(NamedTuple):
    shortid: int
    difficulty: int
    server: Server


def _merge_ach(target: utils.MaiChartAch, source: db.MaiRecord) -> utils.MaiChartAch:
    candidate = utils.MaiChartAch(
        shortid=source.shortid if source.shortid is not None else -1,
        difficulty=source.difficulty,
        server=source.server,
        provider=UNKNOWN_PROVIDER,
        user_id=source.user_id,
        achievement=source.achievement / 10000,
        dxscore=source.dxscore,
        combo=source.combo,
        sync=source.sync,
        update_at=source.play_at,
    )
    if candidate > target:
        return target + candidate
    return target


async def get_record_achs(
    *,
    qq: int,
    record_keys: Sequence[AchKey],
    session: AsyncSession,
) -> list[utils.MaiChartAch]:
    """按谱面键聚合用户历史成绩记录，生成当前有效成绩。"""
    if not record_keys:
        return []

    key_set = set(record_keys)
    shortids = sorted({shortid for shortid, _, _ in key_set})

    stmt = (
        select(db.MaiRecord)
        .where(
            db.MaiRecord.user_id == qq,
            db.MaiRecord.shortid.in_(shortids),
            db.MaiRecord.shortid.is_not(None),
        )
    )
    rows = (await session.execute(stmt)).scalars().all()

    merged: dict[AchKey, utils.MaiChartAch] = {}
    for row in rows:
        if row.shortid is None:
            continue
        server = Server.parse(row.server)
        key = AchKey(row.shortid, row.difficulty, server)
        if key not in key_set:
            continue

        if key not in merged:
            merged[key] = utils.MaiChartAch(
                shortid=row.shortid,
                difficulty=row.difficulty,
                server=server,
                provider=UNKNOWN_PROVIDER,
                user_id=qq,
                achievement=row.achievement / 10000,
                dxscore=row.dxscore,
                combo=row.combo,
                sync=row.sync,
                update_at=row.play_at,
            )
            continue

        merged[key] = _merge_ach(merged[key], row)

    return list(merged.values())

async def backfill_record_shortids(
    *,
    session: AsyncSession,
) -> dict[int, set[AchKey]]:
    """为曲库已收录的历史记录补填 shortid，并按用户返回受影响谱面。"""
    unresolved_record = (
        await session.execute(
            select(db.MaiRecord).where(db.MaiRecord.shortid.is_(None))
        )
    ).scalars().all()
    if not unresolved_record:
        return {}

    song_map = await _load_unique_shortids({record.title for record in unresolved_record}, session=session)
    affected: dict[int, set[AchKey]] = {}
    for record in unresolved_record:
        shortid = song_map.get(MaiDataTitleKey(record.title, record.cabinet))
        if shortid is None:
            continue
        record.shortid = shortid
        affected.setdefault(record.user_id, set()).add(
            AchKey(shortid, record.difficulty, record.server)
        )
    return affected
