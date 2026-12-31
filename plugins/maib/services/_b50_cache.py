"""标准 B50 读写和锁，复用调用方事务。"""

from typing import Sequence

from sqlalchemy import Table, false, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..utils.constants import DEFAULT_DATETIME, DEFAULT_PROVIDER
from ..utils.enums import B50SpecialTag, Server
from ..utils.map import Versions
from ..utils.models import ChartID, LMaiB50LiteData, LMaiDXRatingData, LMaiDXRatingEntry
from . import _models as db
from ._provider import provider_column


async def _lock_b50_cache_user(
    *,
    aid: int,
    server: Server,
    session: AsyncSession,
    create_if_empty: bool = False,
) -> db.MaiUser | None:
    """在读取用于回写的成绩之前，串行化同一用户的汇总写入。"""
    if session.get_bind().dialect.name == "sqlite":
        # SQLite 无行锁，先开启写事务以避免读到旧快照。
        table = db.MaiUser.__table__
        assert isinstance(table, Table)
        await session.execute(update(table).where(false()).values(aid=table.c.aid))

    stmt = select(db.MaiUser).where(db.MaiUser.aid == aid).with_for_update().execution_options(populate_existing=True)
    user = await session.scalar(stmt)
    if user is not None:
        return user

    if not create_if_empty:
        has_scores = select(db.MaiChartAch.id).where(
            db.MaiChartAch.aid == aid,
            db.MaiChartAch.server == server,
            db.MaiChartAch.provider == DEFAULT_PROVIDER[server],
        ).exists()
        if not await session.scalar(select(has_scores)):
            return None

    try:
        async with session.begin_nested():
            user = db.MaiUser(aid=aid)
            session.add(user)
            await session.flush()
    except IntegrityError:
        user = await session.scalar(stmt)
        if user is None:
            raise
    return user


def _write_b50_cache(user: db.MaiUser, data: LMaiB50LiteData) -> None:
    if data.server == Server.CN:
        user.cn_current_version = data.current_version
        user.cn_update_at = data.update_at
        user.cn_dxra_data = data.dxrating
    else:
        user.jp_current_version = data.current_version
        user.jp_update_at = data.update_at
        user.jp_dxra_data = data.dxrating


async def _get_b50_lite(
    *,
    aid: int,
    server: Server,
    provider: str,
    current_version: int | None,
    cut_version: int | None,
    session: AsyncSession
) -> LMaiB50LiteData:
    def _rating_stats(rows: Sequence[tuple[int, int, int]]) -> LMaiDXRatingEntry:
        return LMaiDXRatingEntry(
            total=sum(rating for _, _, rating in rows),
            max=rows[0][2] if rows else 0,
            min=rows[-1][2] if rows else 0,
        )

    current_version = current_version if current_version is not None else Versions.latest(server)
    cut_version = cut_version if cut_version is not None else Versions.b50_cut_version(current_version)

    filters = (
        db.MaiChartAch.aid == aid,
        db.MaiChartAch.server == server,
        db.MaiChartAch.provider == provider,
    )
    version = getattr(db.MaiData, server.version_field)
    stmt = (
        select(db.MaiChart.shortid, db.MaiChart.difficulty, db.MaiChartAch.dxrating_cache)
        .join_from(db.MaiChartAch, db.MaiChartAch.chart)
        .join(db.MaiData, db.MaiChart.shortid == db.MaiData.shortid)
        .where(*filters, db.MaiData.is_utage.is_(False))
        .order_by(
            db.MaiChartAch.dxrating_cache.desc(),
            db.MaiChartAch.achievement.desc(),
            db.MaiChartAch.id,
        )
    )
    b35 = (await session.execute(stmt.where(version < cut_version).limit(35))).tuples().all()
    b15 = (await session.execute(stmt.where(version >= cut_version).limit(15))).tuples().all()
    b35_stats = _rating_stats(b35)
    b15_stats = _rating_stats(b15)
    update_at = await session.scalar(select(func.max(db.MaiChartAch.update_at)).where(*filters))
    if update_at is None:
        update_at = DEFAULT_DATETIME
    return LMaiB50LiteData(
        dxrating=LMaiDXRatingData(
            total=b35_stats["total"] + b15_stats["total"],
            b35=b35_stats,
            b15=b15_stats,
        ),
        current_version=current_version,
        server=server,
        provider=provider,
        update_at=update_at,
        special_tag=B50SpecialTag.STANDARD,
        b35_ids=[ChartID(shortid, difficulty) for shortid, difficulty, _ in b35],
        b15_ids=[ChartID(shortid, difficulty) for shortid, difficulty, _ in b15],
    )


async def refresh_locked_cache(user: db.MaiUser, server: Server, session: AsyncSession) -> None:
    data = await _get_b50_lite(
        aid=user.aid,
        server=server,
        provider=getattr(user, provider_column(server).key),
        current_version=None,
        cut_version=None,
        session=session,
    )
    _write_b50_cache(user, data)
