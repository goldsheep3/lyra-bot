from typing import Optional, Sequence

from ..utils.models import MaiChartAch, Server
from ..utils.report import MaiChartAchDiffReport
from ..utils.sync import LyraRecordV3
from ._refactoring._record import add_record_batch, get_record_achs, upd_ach_batch
from . import _models as db

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from nonebot_plugin_datastore import create_session as get_session


async def _get_last_diving_fish_hash(*, qq: int, session: AsyncSession) -> Optional[str]:
    stmt = (
        select(db.MaiUser._diving_fish_records_hash_cache)
        .where(db.MaiUser.qq == qq)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()

async def _set_last_diving_fish_hash(*, qq: int, hash: str, session: AsyncSession) -> None:
    stmt = (
        select(db.MaiUser)
        .where(db.MaiUser.qq == qq)
    )
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if user is None:
        user = db.MaiUser(qq=qq, _diving_fish_records_hash_cache=hash)
    else:
        user._diving_fish_records_hash_cache = hash
    session.add(user)


async def is_diving_fish_source_current(*, qq: int, hash: str) -> bool:
    """检查 DivingFish 数据源是否为最新。

    Args:
        qq: 用户 QQ 号。
        hash: 本次获取到的 DivingFish 数据哈希。
    """
    async with get_session() as session:
        old_hash = await _get_last_diving_fish_hash(qq=qq, session=session)
        return old_hash == hash


async def update_achievements(*, qq: int, ach_list: Sequence[MaiChartAch], server: Server,
                              diving_fish_hash: Optional[str] = None) -> MaiChartAchDiffReport:
    """上传成绩并返回报告，支持自动更新 hash。

    Args:
        qq: 成绩所属用户的 QQ 号。
        ach_list: 待写入的成绩列表。
        server: 服务器类型。
        diving_fish_hash: 可选的 DivingFish 数据哈希，用于更新缓存。
    """
    async with get_session() as session:
        report = await upd_ach_batch(qq=qq, ach_list=ach_list, server=server, session=session)
        if server == Server.CN and diving_fish_hash is not None:
            await _set_last_diving_fish_hash(qq=qq, hash=diving_fish_hash, session=session)
        await session.commit()

    return report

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
