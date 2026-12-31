from datetime import datetime, timezone
from typing import Optional, Sequence

from nonebot_plugin_datastore import create_session as get_session
from sqlalchemy.ext.asyncio import AsyncSession

from ..utils.constants import DIVING_FISH_PROVIDER, LYRASYNC_PROVIDER
from ..utils.models import MaiChartAch, Server
from ..utils.report import AchUpdateReport
from ..utils.sync import build_records
from ._achievement import _update_achievements, _update_achievements_from_records
from ._record import update_records
from ._user import _get_maiuser, _get_or_create


async def _set_last_diving_fish_hash(*, aid: int, hash: str, checked_at: datetime, session: AsyncSession) -> None:
    user = await _get_or_create(aid=aid, session=session)
    user._diving_fish_records_hash = hash
    user.diving_check_at = checked_at


async def check_diving_fish(*, aid: int, hash: str) -> bool:
    """确认水鱼数据未变时刷新检查时间。"""
    async with get_session() as session:
        maiuser = await _get_maiuser(aid=aid, session=session)
        if maiuser is None or maiuser._diving_fish_records_hash != hash:
            return False

        maiuser.diving_check_at = datetime.now(timezone.utc)
        await session.commit()
    return True


async def update_achievements(*, achs: Sequence[MaiChartAch], 
                              server: Server, provider: str, aid: int,
                              diving_fish_hash: Optional[str] = None) -> AchUpdateReport:
    """上传成绩并返回报告，支持自动更新 hash。

    Args:
        achs: 待写入的成绩列表。
        server: 服务器类型。
        provider: 成绩来源。
        aid: 成绩所属用户的 AID。
        diving_fish_hash: 可选的 DivingFish 数据哈希，用于更新缓存。
    """
    # _t_all = time.perf_counter()
    submitted_at = datetime.now(timezone.utc)
    async with get_session() as session:
        # _t0 = time.perf_counter()
        report = await _update_achievements(
            server=server,
            provider=provider,
            aid=aid,
            achs=achs,
            session=session,
            submitted_at=submitted_at,
            save_snapshots=True,
        )
        # logger.info(f"[PERF] update_achievements _update_achievements: {time.perf_counter()-_t0:.3f}s")
        if server == Server.CN and provider == DIVING_FISH_PROVIDER and diving_fish_hash is not None and not report.has_unexpected:
            await _set_last_diving_fish_hash(aid=aid, hash=diving_fish_hash, checked_at=submitted_at, session=session)
        # _t0 = time.perf_counter()
        await session.commit()
        # logger.info(f"[PERF] update_achievements commit: {time.perf_counter()-_t0:.3f}s")

    # logger.info(f"[PERF] update_achievements TOTAL: {time.perf_counter()-_t_all:.3f}s")
    return report


async def ingest_records(file_data: Sequence[object], *, aid: int) -> AchUpdateReport:
    submitted_at = datetime.now(timezone.utc)
    if type(aid) is not int or aid <= 0:
        raise ValueError("Invalid AID")
    records = build_records(file_data, aid=aid, submitted_at=submitted_at)
    if any(r.server != Server.JP for r in records.records):
        raise ValueError("LyraSync currently supports JP only")
    async with get_session() as session:
        result = await update_records(records=records.records, aid=aid, session=session)
        report = await _update_achievements_from_records(
            chartids=result["affected_chartids"],
            server=Server.JP,
            provider=LYRASYNC_PROVIDER,
            aid=aid,
            session=session,
            submitted_at=submitted_at,
        )
        for title, difficulty in records.invalid_diff_title_diffstr_tuples:
            report.new_warn_exception(f"{title or 'unknown'}[{difficulty or '?'}]")
        report.new_failed(len(records.parse_failed_titles))
        for title, cabinet, difficulty in result["unmatched"]:
            report.new_warn_not_exists(title, difficulty, cabinet)
        report.set_count(len(file_data))
        await session.commit()
    return report
