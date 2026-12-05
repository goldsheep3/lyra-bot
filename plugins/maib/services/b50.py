"""不向调用方暴露 ORM 的 B50 聚合查询。"""

from __future__ import annotations

from typing import Sequence

from sqlalchemy import select, func, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from nonebot_plugin_datastore import create_session as get_session

from ..utils.models import LMaiB50Data, LMaiB50LiteData, LMaiDXRatingData, LMaiDXRatingEntry, ChartData, ChartID
from ..utils.constants import DEFAULT_PROVIDER, DEFAULT_DATETIME
from ..utils.enums import Server, B50SpecialTag
from ..utils.map import Versions
from ._models import MaiChart, MaiChartAch, MaiData


async def _get_b50_lite(
    *,
    qq: int,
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
        MaiChartAch.qq == qq,
        MaiChartAch.server == server,
        MaiChartAch.provider == provider,
    )
    version = getattr(MaiData, server.version_field)
    stmt = (
        select(MaiChart.shortid, MaiChart.difficulty, MaiChartAch.dxrating_cache)
        .join(MaiChart, MaiChartAch.chart_id == MaiChart.id)
        .join(MaiData, MaiChart.shortid == MaiData.shortid)
        .where(*filters, MaiData.is_utage.is_(False))
        .order_by(
            MaiChartAch.dxrating_cache.desc(),
            MaiChartAch.achievement.desc(),
            MaiChartAch.id,
        )
    )
    b35 = (await session.execute(stmt.where(version < cut_version).limit(35))).tuples().all()
    b15 = (await session.execute(stmt.where(version >= cut_version).limit(15))).tuples().all()
    b35_stats = _rating_stats(b35)
    b15_stats = _rating_stats(b15)
    update_at = await session.scalar(select(func.max(MaiChartAch.update_at)).where(*filters))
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
    qq: int,
    server: Server,
    provider: str,
) -> dict[ChartID, ChartData]:
    """批量补齐榜单谱面和所选来源的成绩。"""
    if not chart_ids:
        return {}

    stmt = (
        select(MaiChartAch)
        .join(MaiChartAch.chart)
        .where(
            tuple_(MaiChart.shortid, MaiChart.difficulty).in_(chart_ids),
            MaiChartAch.qq == qq,
            MaiChartAch.server == server,
            MaiChartAch.provider == provider,
        )
        .options(
            selectinload(MaiChartAch.chart)
            .selectinload(MaiChart.maidata)
            .options(
                selectinload(MaiData.charts).noload(MaiChart.achs),
                selectinload(MaiData.aliases),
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
    qq: int,
    server: Server,
    provider: str | None,
    current_version: int | None,
    cut_version: int | None,
    session: AsyncSession
) -> LMaiB50Data:
    """返回单服 B50 数据"""

    lite = await _get_b50_lite(
        session=session,
        qq=qq,
        server=server,
        provider=provider,
        current_version=current_version,
        cut_version=cut_version,
    )
    entries = await _chart_id_to_data(
        session=session,
        chart_ids=[*lite.b35_ids, *lite.b15_ids],
        qq=qq,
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
    qq: int,
    server: Server,
    provider: str | None = None,
    current_version: int | None = None,
    cut_version: int | None = None,
    special_tag: B50SpecialTag = B50SpecialTag.STANDARD,
) -> LMaiB50Data:
    """返回单服 B50 数据"""
    if special_tag != B50SpecialTag.STANDARD:
        raise NotImplementedError(f"Special tag {special_tag} is not implemented yet.")
    async with get_session() as session:
        return await _get_b50_standard(
            qq=qq,
            server=server,
            provider=provider,
            current_version=current_version,
            cut_version=cut_version,
            session=session
        )


__all__ = ["get_b50"]
