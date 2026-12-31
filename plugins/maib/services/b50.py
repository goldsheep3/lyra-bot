"""不向调用方暴露 ORM 的 B50 聚合查询。"""

from __future__ import annotations

from typing import Sequence

from sqlalchemy import select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from nonebot_plugin_datastore import create_session as get_session

from ..utils.models import (
    LMaiB50Data, LMaiB50LiteData, LMaiMergedB50Data, LMaiDXRatingData, LMaiDXRatingEntry, ChartData, ChartID,
)
from ..utils.constants import DEFAULT_PROVIDER
from ..utils.enums import Server, B50SpecialTag
from ..utils.map import Versions
from . import _models as db
from ._b50_cache import _get_b50_lite, _lock_b50_cache_user, _write_b50_cache
from ._provider import default_provider_expr, provider_column, validate_provider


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

    latest_version = Versions.latest(server)
    standard_cut_version = Versions.b50_cut_version(latest_version)
    current_version = latest_version if current_version is None else current_version
    cut_version = Versions.b50_cut_version(current_version) if cut_version is None else cut_version
    standard = current_version == latest_version and cut_version == standard_cut_version

    async with get_session() as session:
        cache_user = None
        if standard:
            cache_user = await _lock_b50_cache_user(aid=aid, server=server, session=session)
            default = getattr(cache_user, provider_column(server).key) if cache_user else DEFAULT_PROVIDER[server]
            if provider is None:
                provider = default
            elif provider != default:
                cache_user = None
        elif provider is None:
            provider = await session.scalar(select(default_provider_expr(aid, server)))
        assert provider is not None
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


async def get_merged_b50(*, aid: int, server: Server, providers: Sequence[str]) -> LMaiMergedB50Data:
    """只读计算同服多来源 B50。同谱面保留排名最高的一条完整成绩。"""
    if isinstance(providers, str):
        raise ValueError("Expected multiple score providers")
    sources = tuple(dict.fromkeys(providers))
    if len(sources) < 2:
        raise ValueError("Expected at least two distinct score providers")
    for source in sources:
        validate_provider(source)

    version = Versions.latest(server)
    boards = []
    # 每个来源内谱面唯一，单来源榜外的谱面不会进入合并榜。
    async with get_session() as session:
        for source in sources:
            lite = await _get_b50_lite(
                aid=aid, server=server, provider=source, current_version=version, cut_version=None, session=session,
            )
            boards.append(await _get_b50_standard(aid=aid, lite=lite, session=session))

    def rank(item: ChartData):
        chart = item.maidata.get_chart(item.difficulty)
        assert chart is not None
        score = chart.get_ach(server)
        if score is None:
            raise ValueError("B50 entry missing its selected score")
        return -item.dxrating, -score.achievement, score.id

    def best(items: list[ChartData], limit: int):
        selected: dict[ChartID, ChartData] = {}
        for item in sorted(items, key=rank):
            selected.setdefault(ChartID(item.maidata.shortid, item.difficulty), item)
            if len(selected) == limit:
                break
        rows = list(selected.values())
        stats = LMaiDXRatingEntry(
            total=sum(item.dxrating for item in rows),
            max=rows[0].dxrating if rows else 0,
            min=rows[-1].dxrating if rows else 0,
        )
        return rows, stats

    b35, old = best([item for board in boards for item in board.b35], 35)
    b15, new = best([item for board in boards for item in board.b15], 15)
    return LMaiMergedB50Data(
        server=server, providers=sources, current_version=version,
        dxrating=LMaiDXRatingData(total=old["total"] + new["total"], b35=old, b15=new),
        b35=b35, b15=b15,
    )


__all__ = ["get_b50", "get_merged_b50"]
