"""不向调用方暴露 ORM 的 B50 聚合查询。"""

from __future__ import annotations

import time
from typing import Sequence

from sqlalchemy import false, select, func, tuple_, update, Table
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from nonebot_plugin_datastore import create_session as get_session

from ..utils.models import LMaiB50Data, LMaiB50LiteData, LMaiDXRatingData, LMaiDXRatingEntry, ChartData, ChartID
from ..utils.constants import DEFAULT_PROVIDER, DEFAULT_DATETIME
from ..utils.enums import Server, B50SpecialTag
from ..utils.map import Versions
from . import _models as db
from nonebot import logger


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
    provider: str | None,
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

    provider = provider or DEFAULT_PROVIDER[server]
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
    # _t0 = time.perf_counter()
    b35 = (await session.execute(stmt.where(version < cut_version).limit(35))).tuples().all()
    # _t1 = time.perf_counter()
    b15 = (await session.execute(stmt.where(version >= cut_version).limit(15))).tuples().all()
    # _t2 = time.perf_counter()
    b35_stats = _rating_stats(b35)
    b15_stats = _rating_stats(b15)
    update_at = await session.scalar(select(func.max(db.MaiChartAch.update_at)).where(*filters))
    # logger.info(f"[PERF]         b50 b35={len(b35)}:{_t1-_t0:.3f}s b15={len(b15)}:{_t2-_t1:.3f}s max_update_at:{time.perf_counter()-_t2:.3f}s")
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


async def _chart_id_to_data(
    *,
    session: AsyncSession,
    chart_ids: Sequence[ChartID],
    aid: int,
    server: Server,
    provider: str,
) -> dict[ChartID, ChartData]:
    """批量补齐榜单谱面和所选来源的成绩。"""
    if not chart_ids:
        return {}

    stmt = (
        select(db.MaiChartAch)
        .join(db.MaiChartAch.chart)
        .where(
            tuple_(db.MaiChart.shortid, db.MaiChart.difficulty).in_(chart_ids),
            db.MaiChartAch.aid == aid,
            db.MaiChartAch.server == server,
            db.MaiChartAch.provider == provider,
        )
        .options(
            selectinload(db.MaiChartAch.chart)
            .selectinload(db.MaiChart.maidata)
            .options(
                selectinload(db.MaiData.charts).noload(db.MaiChart.achs),
                selectinload(db.MaiData.aliases),
            )
        )
    )
    entries: dict[ChartID, ChartData] = {}
    for ach in (await session.scalars(stmt)).all():
        chart = ach.chart
        song = chart.maidata.to_utils()
        target_chart = song.get_chart(chart.difficulty)
        assert target_chart is not None
        target_chart.set_ach(ach.to_utils(dxscore_max=chart.dxscore_max))
        entries[ChartID(chart.shortid, chart.difficulty)] = ChartData(
            maidata=song,
            difficulty=chart.difficulty,
            dxrating=ach.dxrating_cache,
        )
    return entries


async def _get_b50_standard(
    *,
    aid: int,
    lite: LMaiB50LiteData,
    session: AsyncSession
) -> LMaiB50Data:
    """返回单服 B50 数据"""

    entries = await _chart_id_to_data(
        session=session,
        chart_ids=[*lite.b35_ids, *lite.b15_ids],
        aid=aid,
        server=lite.server,
        provider=lite.provider,
    )

    return LMaiB50Data(
        dxrating=lite.dxrating,
        current_version=lite.current_version,
        server=lite.server,
        provider=lite.provider,
        update_at=lite.update_at,
        special_tag=lite.special_tag,
        b35=[entries[chart_id] for chart_id in lite.b35_ids],
        b15=[entries[chart_id] for chart_id in lite.b15_ids],
    )

async def get_b50(
    *,
    aid: int,
    server: Server,
    provider: str | None = None,
    current_version: int | None = None,
    cut_version: int | None = None,
    special_tag: B50SpecialTag = B50SpecialTag.STANDARD,
) -> LMaiB50Data:
    """返回单服 B50，并回写当前版本、标准分界和默认来源的用户汇总。"""
    if special_tag != B50SpecialTag.STANDARD:
        raise NotImplementedError(f"Special tag {special_tag} is not implemented yet.")

    default_provider = DEFAULT_PROVIDER[server]
    latest_version = Versions.latest(server)
    standard_cut_version = Versions.b50_cut_version(latest_version)
    provider = provider or default_provider
    current_version = latest_version if current_version is None else current_version
    cut_version = Versions.b50_cut_version(current_version) if cut_version is None else cut_version
    should_cache = (
        provider == default_provider
        and current_version == latest_version
        and cut_version == standard_cut_version
    )

    async with get_session() as session:
        cache_user = await _lock_b50_cache_user(aid=aid, server=server, session=session) if should_cache else None
        lite = await _get_b50_lite(
            aid=aid,
            server=server,
            provider=provider,
            current_version=current_version,
            cut_version=cut_version,
            session=session,
        )
        result = await _get_b50_standard(aid=aid, lite=lite, session=session)
        if cache_user is not None:
            _write_b50_cache(cache_user, lite)
            await session.commit()
        return result


__all__ = ["get_b50"]
