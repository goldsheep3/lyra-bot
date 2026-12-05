from typing import Optional

from sqlalchemy import and_, or_
from sqlalchemy.orm import selectinload

from ..utils.enums import Server, ServerScope
from ..utils.constants import DEFAULT_PROVIDER
from . import _models as db


__all__ = [
    "_single_server_filter",
    "_multi_server_filter",
    "_song_load_options",
]


def _single_server_filter(*, qq: int, server: Server, provider: Optional[str]):
    """构建单服务器过滤条件"""
    if provider is None:
        selected_provider = DEFAULT_PROVIDER[server]
    else:
        selected_provider = provider
    return and_(
        db.MaiChartAch.qq == qq,
        db.MaiChartAch.server == server,
        db.MaiChartAch.provider == selected_provider,
    )

def _multi_server_filter(*, qq: int):
    """构建 ALL 服务器过滤条件"""
    return and_(
        db.MaiChartAch.qq == qq,
        or_(
            and_(
                db.MaiChartAch.server == Server.JP,
                db.MaiChartAch.provider == DEFAULT_PROVIDER[Server.JP],
            ),
            and_(
                db.MaiChartAch.server == Server.CN,
                db.MaiChartAch.provider == DEFAULT_PROVIDER[Server.CN],
            ),
        ),
    )

def _song_load_options(
    *,
    qq: Optional[int],
    scope: ServerScope,
    provider: Optional[str],
) -> tuple:
    """根据是否提供 qq 号来决定加载成绩或不加载成绩"""
    chart_loader = selectinload(db.MaiData.charts)
    if qq is None:
        return (
            chart_loader.noload(db.MaiChart.achs),
            selectinload(db.MaiData.aliases),
        )

    if scope == ServerScope.ALL:
        return (
            chart_loader.selectinload(
                db.MaiChart.achs.and_(_multi_server_filter(qq=qq))
            ),
            selectinload(db.MaiData.aliases),
        )
    else:
        return (
            chart_loader.selectinload(
                db.MaiChart.achs.and_(_single_server_filter(qq=qq, server=scope.to_server(), provider=provider))
            ),
            selectinload(db.MaiData.aliases),
        )
