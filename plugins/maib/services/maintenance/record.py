from ...utils.models import Server
from .._refactoring._record import backfill_record_shortids, add_record_batch, get_record_achs, upd_ach_batch


async def backfill_and_rebuild_achievements() -> None:
    """回填历史记录的乐曲 ID，并重建受影响用户的成绩。"""
    affected_by_user = await backfill_record_shortids()
    for qq, record_keys in affected_by_user.items():
        ach_list = await get_record_achs(qq, list(record_keys))
        if ach_list:
            jp_list = [ach for ach in ach_list if ach.server == Server.JP]
            if jp_list:
                await upd_ach_batch(qq, jp_list, server=Server.JP)
            cn_list = [ach for ach in ach_list if ach.server == Server.CN]
            if cn_list:
                await upd_ach_batch(qq, cn_list, server=Server.CN)
