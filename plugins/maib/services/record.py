from typing import Sequence

from ..utils.models import Server
from ..utils.report import MaiChartAchDiffReport
from ..utils.sync import LyraRecordV3
from ._refactoring._record import add_record_batch, get_record_achs, upd_ach_batch


async def ingest_records(records: Sequence[LyraRecordV3], *, qq: int) -> MaiChartAchDiffReport:
    """批量上传 LyraRecordV3 成绩记录并返回报告。

    Args:
        records: 待导入的原始游玩记录。
        qq: 记录所属用户的 QQ 号。
    """
    record_keys, unmatched_items = await add_record_batch(qq, records)
    ach_list = await get_record_achs(qq, list(record_keys))
    report = await upd_ach_batch(qq, ach_list, server=Server.JP) if ach_list else MaiChartAchDiffReport(server=Server.JP)
    for title, difficulty in unmatched_items:
        report.no_data_song.append((0, title, difficulty))
    return report
