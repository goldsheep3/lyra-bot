from nonebot_plugin_datastore import create_session as get_session

from ...utils.models import Server
from ...utils.constants import DEFAULT_PROVIDER
from ..achievement import _update_achievements
from .._refactoring._record import backfill_record_shortids, get_record_achs


async def backfill_and_rebuild_achievements() -> None:
    """回填历史记录的乐曲 ID，并重建受影响用户的成绩。"""
    async with get_session() as session:
        affected_by_user = await backfill_record_shortids(session=session)
        for qq, record_keys in affected_by_user.items():
            ach_list = await get_record_achs(qq=qq, record_keys=list(record_keys), session=session)
            for server in Server:
                server_achs = [ach for ach in ach_list if ach.server == server]
                if server_achs:
                    await _update_achievements(
                        server=server,
                        provider=server_achs[0].provider or DEFAULT_PROVIDER[server],
                        qq=qq,
                        achs=server_achs,
                        session=session
                    )
        await session.commit()
