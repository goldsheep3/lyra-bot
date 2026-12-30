from datetime import datetime, timezone

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from ...utils.enums import Server
from ...utils.models import ChartID
from .. import _models as db
from .._record import MaiDataTitleKey, _load_unique_shortids
from ..achievement import _update_achievements_from_records
from .._refresh import _chunked


async def _backfill_record_shortids(
    *,
    session: AsyncSession,
) -> dict[tuple[int, Server, str], set[ChartID]]:
    """回填已匹配到谱面的记录，并按用户、服务器和来源返回受影响谱面。"""
    unresolved_records = (
        await session.execute(
            select(db.MaiRecord).where(db.MaiRecord.shortid.is_(None))
        )
    ).scalars().all()
    if not unresolved_records:
        return {}

    song_map = await _load_unique_shortids({record.title for record in unresolved_records}, session=session)
    candidates: list[tuple[db.MaiRecord, ChartID]] = []
    for record in unresolved_records:
        shortid = song_map.get(MaiDataTitleKey(record.title, record.cabinet))
        if shortid is not None:
            candidates.append((record, ChartID(shortid, record.difficulty)))
    if not candidates:
        return {}

    existing_chartids: set[ChartID] = set()
    for _chunk in _chunked({chartid for _, chartid in candidates}):
        stmt = select(db.MaiChart.shortid, db.MaiChart.difficulty).where(
            tuple_(db.MaiChart.shortid, db.MaiChart.difficulty).in_(_chunk)
        )
        existing_chartids |= {ChartID(shortid, difficulty) for shortid, difficulty in await session.execute(stmt)}
    affected: dict[tuple[int, Server, str], set[ChartID]] = {}
    for record, chartid in candidates:
        if chartid not in existing_chartids:
            continue
        record.shortid = chartid.shortid
        batch = (record.aid, Server.parse(record.server), record.provider)
        affected.setdefault(batch, set()).add(chartid)
    return affected


async def backfill_and_rebuild_achievements() -> None:
    """回填历史记录的乐曲 ID，并重建受影响用户的成绩。"""
    submitted_at = datetime.now(timezone.utc)
    async with get_session() as session:
        affected = await _backfill_record_shortids(session=session)
        await session.flush()
        for (aid, server, provider), chartids in affected.items():
            await _update_achievements_from_records(
                chartids=chartids,
                server=server,
                provider=provider,
                aid=aid,
                session=session,
                submitted_at=submitted_at,
            )
        await session.commit()
