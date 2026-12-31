from typing import Literal, NamedTuple, Optional, Sequence

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..utils.enums import Server, ServerScope
from ._provider import default_provider_expr
from . import _models as db


__all__ = [
    "_search_maidata_list",
    "_single_server_filter",
    "_multi_server_filter",
    "_song_load_options",
]


def _single_server_filter(*, aid: int, server: Server, provider: Optional[str]):
    """构建单服务器过滤条件"""
    selected_provider = default_provider_expr(aid, server) if provider is None else provider
    return and_(
        db.MaiChartAch.aid == aid,
        db.MaiChartAch.server == server,
        db.MaiChartAch.provider == selected_provider,
    )

def _multi_server_filter(*, aid: int, provider: Optional[str]):
    """双服各自解析目标用户的偏好，显式指定时对两服生效。"""
    return or_(*(
        _single_server_filter(aid=aid, server=server, provider=provider) for server in Server
    ))


def _song_load_options(
    *,
    aid: Optional[int],
    scope: ServerScope,
    provider: Optional[str],
) -> tuple:
    """仅在指定目标 AID 时加载对应成绩"""
    chart_loader = selectinload(db.MaiData.charts)
    if aid is None:
        return (
            chart_loader.noload(db.MaiChart.achs),
            selectinload(db.MaiData.aliases),
        )

    if scope == ServerScope.ALL:
        return (
            chart_loader.selectinload(
                db.MaiChart.achs.and_(_multi_server_filter(aid=aid, provider=provider))
            ),
            selectinload(db.MaiData.aliases),
        )
    else:
        return (
            chart_loader.selectinload(
                db.MaiChart.achs.and_(_single_server_filter(aid=aid, server=scope.to_server(), provider=provider))
            ),
            selectinload(db.MaiData.aliases),
        )


class MaiDataIDTuple(NamedTuple):
    shortid: int
    title: str
    cabinet: Literal['SD', 'DX']


async def _search_maidata_list(titles: Sequence[str], *, session: AsyncSession) -> Sequence[MaiDataIDTuple]:
    if not titles:
        return []
    stmt = (
        select(db.MaiData.shortid, db.MaiData.title, db.MaiData.cabinet)
        .where(db.MaiData.title.in_({title for title in titles}))
    )
    result = await session.execute(stmt)
    return [
        MaiDataIDTuple(shortid, title, cabinet)
        for shortid, title, cabinet in result.fetchall()
    ]
