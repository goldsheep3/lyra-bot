from typing import NamedTuple

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from ...utils.models import Server, ChartID
from ...utils.constants import DEFAULT_PROVIDER
from ..achievement import _update_achievements, _get_achs_from_records
from ...utils.enums import Server
from .. import _models as db
from .._record import MaiDataTitleKey, _load_unique_shortids


# TODO 缺 provider
class AchKey(NamedTuple):
    shortid: int
    difficulty: int
    server: Server


async def _backfill_record_shortids(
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


async def backfill_and_rebuild_achievements() -> None:
    """回填历史记录的乐曲 ID，并重建受影响用户的成绩。"""
    async with get_session() as session:
        affected_by_user = await _backfill_record_shortids(session=session)
        for qq, record_keys in affected_by_user.items():
            for server in Server:
                chartids = {
                    ChartID(record.shortid, record.difficulty)
                    for record in record_keys
                    if record.server == server
                }
                provider = DEFAULT_PROVIDER[server]
                server_achs = await _get_achs_from_records(
                    chartids=chartids,
                    server=server,
                    provider=provider,
                    qq=qq,
                    session=session,
                )
                if server_achs:
                    await _update_achievements(
                        server=server,
                        provider=provider,
                        qq=qq,
                        achs=server_achs,
                        session=session,
                    )
        await session.commit()
