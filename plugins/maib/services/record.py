from typing import Sequence

from ..utils.models import Server
from ..utils.report import MaiChartAchDiffReport
from ..utils.sync import LyraRecordV3
from ._refactoring._record import add_record_batch, get_record_achs, upd_ach_batch
from nonebot_plugin_datastore import create_session as get_session


# [Deprecated]
async def ingest_records(records: Sequence[LyraRecordV3], *, qq: int) -> MaiChartAchDiffReport:
    """批量上传 LyraRecordV3 成绩记录并返回报告。

    Args:
        records: 待导入的原始游玩记录。
        qq: 记录所属用户的 QQ 号。
    """
    async with get_session() as session:
        record_keys, unmatched_items = await add_record_batch(qq=qq, records=records, session=session)
        record_keys = list(record_keys)
        ach_list = await get_record_achs(qq=qq, record_keys=record_keys, session=session)
        if ach_list:
            report = await upd_ach_batch(qq=qq, ach_list=ach_list, session=session, server=Server.JP)
        else:
            report = MaiChartAchDiffReport(server=Server.JP)
        for title, difficulty in unmatched_items:
            report.no_data_song.append((0, title, difficulty))
        await session.commit()
        return report
