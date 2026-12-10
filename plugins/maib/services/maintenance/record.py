from nonebot_plugin_datastore import create_session as get_session

from ...utils.models import Server, ChartID
from ...utils.constants import DEFAULT_PROVIDER
from ..achievement import _update_achievements
from .._refactoring._record import backfill_record_shortids
from ..achievement import _get_achs_from_records


async def backfill_and_rebuild_achievements() -> None:
    """回填历史记录的乐曲 ID，并重建受影响用户的成绩。"""
    async with get_session() as session:
        affected_by_user = await backfill_record_shortids(session=session)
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
