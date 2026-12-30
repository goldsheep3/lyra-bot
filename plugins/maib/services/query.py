from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.orm import selectinload, noload
from nonebot_plugin_datastore import create_session as get_session

from ..utils.enums import Server, ServerScope, SLevelSource
from ..utils.models import ChartData, MaiData
from ..utils.constants import DEFAULT_PROVIDER
from .b50 import get_b50
from . import _models as db
from ._catalog import _single_server_filter, _multi_server_filter, _song_load_options


__all__ = [
    "get_b50",  # 从 b50 模块导出

    "get_song_by_genre",
    "get_song_by_version",
    "get_song_by_version_range",
    "get_chart_by_level",
    "get_chart_by_level_range",
    "get_chart_by_achievement_range",
]


def _chart_load_options(
    *,
    aid: Optional[int],
    scope: ServerScope,
    provider: str,
) -> tuple:
    """MaiChart 主查询预加载选项（同时覆盖自身 achs 与 maidata.charts.achs）"""
    maidata_loader = selectinload(db.MaiChart.maidata)
    if aid is None:
        return (
            noload(db.MaiChart.achs),
            maidata_loader.selectinload(db.MaiData.charts).noload(db.MaiChart.achs),
            maidata_loader.selectinload(db.MaiData.aliases),
        )
    if scope == ServerScope.ALL:
        ach_cond = _multi_server_filter(aid=aid)
    else:
        ach_cond = _single_server_filter(aid=aid, server=scope.to_server(), provider=provider)
    return (
        selectinload(db.MaiChart.achs.and_(ach_cond)),
        maidata_loader.selectinload(db.MaiData.charts).selectinload(db.MaiChart.achs.and_(ach_cond)),
        maidata_loader.selectinload(db.MaiData.aliases),
    )


def _extract_dxrating(chart: db.MaiChart, *, aid: Optional[int]) -> int:
    """从已按 scope/provider 过滤预加载的 chart.achs 中提取 dxrating"""
    if aid is None or not chart.achs:
        return 0
    return max((ach.dxrating_cache for ach in chart.achs if ach.aid == aid), default=0)


async def get_song_by_genre(
    genre: int,
    *,
    aid: Optional[int] = None,
    scope: ServerScope = ServerScope.CN,
    provider: Optional[str] = None,
) -> Sequence[MaiData]:
    """通过流派获取乐曲列表"""
    async with get_session() as session:
        stmt = (
            select(db.MaiData)
            .where(db.MaiData.genre == genre)
            .options(*_song_load_options(aid=aid, scope=scope, provider=provider))
        )
        db_maidata_list = (await session.execute(stmt)).scalars().all()
        return [item.to_utils(aid=aid) for item in db_maidata_list]


def _version_stmt(
    allow_utage: bool = False,
    *,
    aid: Optional[int] = None,
    server: Server = Server.CN,
    provider: Optional[str] = None,
):
    stmt = (
        select(db.MaiData)
        .options(*_song_load_options(aid=aid, scope=ServerScope.from_server(server), provider=provider))
        .order_by(getattr(db.MaiData, server.version_field).desc(), db.MaiData.shortid.asc())
    )
    if not allow_utage:
        stmt = stmt.where(db.MaiData.is_utage == False)
    return stmt


async def get_song_by_version(
    version: int,
    server: Server,
    allow_utage: bool = False,
    *,
    aid: Optional[int] = None,
    provider: Optional[str] = None,
) -> Sequence[MaiData]:
    """通过版本获取乐曲列表"""
    async with get_session() as session:
        stmt = (
            _version_stmt(allow_utage=allow_utage, aid=aid, server=server, provider=provider)
            .where(getattr(db.MaiData, server.version_field) == version)
        )
        db_maidata_list = (await session.execute(stmt)).scalars().all()
        return [item.to_utils(aid=aid) for item in db_maidata_list]


async def get_song_by_version_range(
    min_version: int,
    max_version: int,
    server: Server,
    allow_utage: bool = False,
    *,
    aid: Optional[int] = None,
    provider: Optional[str] = None,
) -> Sequence[MaiData]:
    """通过版本范围获取乐曲列表"""
    async with get_session() as session:
        stmt = (
            _version_stmt(allow_utage=allow_utage, aid=aid, server=server, provider=provider)
            .where(getattr(db.MaiData, server.version_field).between(min_version, max_version))
        )
        db_maidata_list = (await session.execute(stmt)).scalars().all()
        return [item.to_utils(aid=aid) for item in db_maidata_list]


def _level_stmt(
    allow_utage: bool = False,
    *,
    aid: Optional[int] = None,
    scope: ServerScope = ServerScope.CN,
    provider: Optional[str] = None,
):
    provider = provider or DEFAULT_PROVIDER[scope.to_server()]
    stmt = (
        select(db.MaiChart)
        .options(*_chart_load_options(aid=aid, scope=scope, provider=provider))
    )
    if not allow_utage:
        stmt = stmt.join(db.MaiChart.maidata).where(db.MaiData.is_utage == False)
    return stmt


async def get_chart_by_level(
    level: float,
    source: SLevelSource,
    allow_utage: bool = False,
    *,
    aid: Optional[int] = None,
    scope: ServerScope = ServerScope.CN,
    provider: Optional[str] = None,
) -> Sequence[ChartData]:
    """通过等级获取谱面列表"""
    level_field = getattr(db.MaiChart, source.lv_field)
    async with get_session() as session:
        stmt = (
            _level_stmt(allow_utage=allow_utage, aid=aid, scope=scope, provider=provider)
            .where(level_field == level)
            .order_by(level_field.desc(), db.MaiChart.shortid.asc(), db.MaiChart.difficulty.asc())
        )
        db_chart_list = (await session.execute(stmt)).scalars().all()
        return [
            ChartData(
                maidata=item.maidata.to_utils(aid=aid),
                difficulty=item.difficulty,
                dxrating=_extract_dxrating(item, aid=aid),
            )
            for item in db_chart_list
        ]


async def get_chart_by_level_range(
    min_level: float,
    max_level: float,
    source: SLevelSource,
    allow_utage: bool = False,
    *,
    aid: Optional[int] = None,
    scope: ServerScope = ServerScope.CN,
    provider: Optional[str] = None,
) -> dict[float, list[ChartData]]:
    """通过等级范围获取谱面列表，按具体定数分组"""
    level_field = getattr(db.MaiChart, source.lv_field)
    async with get_session() as session:
        stmt = (
            _level_stmt(allow_utage=allow_utage, aid=aid, scope=scope, provider=provider)
            .where(level_field.between(min_level, max_level))
            .order_by(level_field.desc(), db.MaiChart.shortid.asc(), db.MaiChart.difficulty.asc())
        )
        db_chart_list = (await session.execute(stmt)).scalars().all()

        grouped: dict[float, list[ChartData]] = {}
        for item in db_chart_list:
            key = round(getattr(item, source.lv_field), 1)
            grouped.setdefault(key, []).append(
                ChartData(
                    maidata=item.maidata.to_utils(aid=aid),
                    difficulty=item.difficulty,
                    dxrating=_extract_dxrating(item, aid=aid),
                )
            )
        return grouped


async def get_chart_by_achievement_range(
    min_achievement: int,
    max_achievement: int,
    server: Server,
    *,
    aid: int,
    provider: Optional[str] = None,
    allow_utage: bool = False,
) -> Sequence[ChartData]:
    """通过完成率范围获取谱面列表"""
    ach_cond = _single_server_filter(aid=aid, server=server, provider=provider)
    async with get_session() as session:
        stmt = (
            select(db.MaiChartAch)
            .options(
                selectinload(db.MaiChartAch.chart)
                .selectinload(db.MaiChart.maidata)
                .selectinload(db.MaiData.charts)
                .selectinload(db.MaiChart.achs.and_(ach_cond))
            )
            .where(
                ach_cond,
                db.MaiChartAch.achievement.between(min_achievement, max_achievement),
            )
            .order_by(
                db.MaiChartAch.achievement.desc(),
                db.MaiChartAch.dxrating_cache.desc(),
                db.MaiChartAch.shortid.asc(),
                db.MaiChartAch.difficulty.asc(),
            )
        )
        if not allow_utage:
            stmt = (
                stmt.join(db.MaiChartAch.chart)
                .join(db.MaiChart.maidata)
                .where(db.MaiData.is_utage == False)
            )
        db_ach_list = (await session.execute(stmt)).scalars().all()
        return [
            ChartData(
                maidata=ach.chart.maidata.to_utils(aid=aid),
                difficulty=ach.difficulty,
                dxrating=ach.dxrating_cache,
            )
            for ach in db_ach_list
        ]
