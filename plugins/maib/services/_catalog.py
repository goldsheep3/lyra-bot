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


def _single_server_filter(*, aid: int, server: Server, provider: Optional[str]):
    """构建单服务器过滤条件"""
    if provider is None:
        selected_provider = DEFAULT_PROVIDER[server]
    else:
        selected_provider = provider
    return and_(
        db.MaiChartAch.aid == aid,
        db.MaiChartAch.server == server,
        db.MaiChartAch.provider == selected_provider,
    )

def _multi_server_filter(*, aid: int):
    """构建 ALL 服务器过滤条件"""
    return and_(
        db.MaiChartAch.aid == aid,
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
                db.MaiChart.achs.and_(_multi_server_filter(aid=aid))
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
