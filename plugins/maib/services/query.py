from typing import Optional, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from ..utils.constants import DEFAULT_PROVIDER
from ..utils.enums import Server, ServerScope, B50SpecialTag
from ..utils.models import MaiChart, MaiChartAch, MaiData, MaiB50Data as mb50, LMaiB50Data, LMaiB50AllData, LMaiDXRatingData, LMaiDXRatingEntry
from ._refactoring import _mlist as _query, b50 as _b50


async def get_b50_all(*, qq: int, providers: Optional[dict[Server, str]] = None) -> dict[Server, LMaiB50AllData]:
    raise NotImplementedError("get_b50_all is not implemented yet. Please use get_b50_data for single server queries.")

def _get_total_max_min_dxrating(entries: Sequence[tuple[MaiData, int]], server: Server) -> tuple[int, int, int]:
    """计算总 DXRating、最大 DXRating、最小 DXRating"""
    dxrating_list = []
    for entry in entries:
        chart = entry[0].get_chart(entry[1])
        if chart is not None:
            dxrating = chart.get_dxrating(server=server)
            dxrating_list.append(dxrating)
    total = sum(dxrating_list)
    max_dxra = max(dxrating_list) if dxrating_list else 0
    min_dxra = min(dxrating_list) if dxrating_list else 0
    return total, max_dxra, min_dxra

async def _get_b50_standard(*, qq: int, server: Server, provider: Optional[str] = None, current_version: Optional[int] = None,
                            session: AsyncSession) -> LMaiB50Data:
    result = await _b50._get_b50_data(qq=qq, server=server, provider=provider, current_version=current_version,
                                      session=session, special_tag=B50SpecialTag.STANDARD)
    dxrating_b35_total, dxrating_b35_max, dxrating_b35_min = _get_total_max_min_dxrating(result.b35, server)
    dxrating_b15_total, dxrating_b15_max, dxrating_b15_min = _get_total_max_min_dxrating(result.b15, server)
    dxrating_data = LMaiDXRatingData(
        total=result.dxrating,
        b35=LMaiDXRatingEntry(total=dxrating_b35_total, max=dxrating_b35_max, min=dxrating_b35_min),
        b15=LMaiDXRatingEntry(total=dxrating_b15_total, max=dxrating_b15_max, min=dxrating_b15_min),
    )
    return LMaiB50Data(
        dxrating=dxrating_data,
        current_version=result.current_version,
        server=server,
        provider=result.provider,
        update_at=datetime.fromisoformat(result.update_at),
        special_tag=B50SpecialTag.STANDARD,
        b35=result.b35,
        b15=result.b15,
    )

async def get_b50(
    *,
    qq: int,
    server: Server,
    provider: Optional[str] = None,
    current_version: Optional[int] = None,
    special_tag: B50SpecialTag = B50SpecialTag.STANDARD,
) -> LMaiB50Data:
    """获取 B50 曲目列表。

    Args:
        qq: 要查询的用户 QQ 号。
        server: 要查询的服务器。
        provider: 可选的成绩数据提供方。
        current_version: 可选的当前版本 ID。
        special_tag: 可选的特殊标签……？
    """
    if special_tag == B50SpecialTag.STANDARD:
        async with get_session() as session:
            return await _get_b50_standard(qq=qq, server=server, provider=provider, current_version=current_version, session=session)
    else:
        raise NotImplementedError(f"Special tag {special_tag} is not implemented yet.")


async def list_maidata_by_genre(genre: int, *, qq: Optional[int] = None) -> Sequence[MaiData]:
    """通过流派获取乐曲列表。

    Args:
        genre: 流派 ID。
        qq: 可选的 QQ 号；提供时会附带该用户的成绩。
    """
    return [item.to_utils() for item in await _query.get_mdt_list.genre(genre, achs_user_id=qq)]


async def list_maidata_by_version(ver: int | tuple[int, int], allow_utage: bool = False, *, qq: Optional[int] = None) -> Sequence[MaiData]:
    """通过版本获取乐曲列表。

    Args:
        ver: 单个版本 ID，或版本 ID 的范围。
        allow_utage: 是否包含宴会场谱面。
        qq: 可选的 QQ 号；提供时会附带该用户的成绩。
    """
    return [item.to_utils() for item in await _query.get_mdt_list.version(ver, achs_user_id=qq, allow_utage=allow_utage)]


async def list_charts_by_level(lv: float | tuple[float, float], server: Server, allow_utage: bool = False, *, qq: Optional[int] = None) -> Sequence[MaiChart]:
    """通过难度获取谱面列表。

    Args:
        lv: 单个等级定数，或等级定数范围。
        server: 查询定数使用的服务器。
        allow_utage: 是否包含宴会场谱面。
        qq: 可选的 QQ 号；提供时会附带该用户的成绩。
    """
    return [item.to_utils() for item in await _query.get_mct_list.level(lv, server, achs_user_id=qq, allow_utage=allow_utage)]


async def list_achievements_by_user(server: Server, allow_utage: bool = False, *, qq: int) -> Sequence[MaiChartAch]:
    """通过用户获取成绩列表。

    Args:
        server: 要查询的服务器。
        allow_utage: 是否包含宴会场谱面成绩。
        qq: 要查询的用户 QQ 号。
    """
    return [item.to_utils() for item in await _query.get_mca_list.user(qq, server, allow_utage=allow_utage)]


async def list_achievements_by_rate(ach: float | tuple[float, float], server: Server, allow_utage: bool = False, *, qq: int) -> Sequence[MaiChartAch]:
    """通过达成率获取成绩列表。

    Args:
        ach: 单个达成率百分比，或达成率范围。
        server: 要查询的服务器。
        allow_utage: 是否包含宴会场谱面成绩。
        qq: 要查询的用户 QQ 号。
    """
    return [item.to_utils() for item in await _query.get_mca_list.achievement(ach, server, qq, allow_utage=allow_utage)]


async def list_achievements_by_dxrating(dxra: float | tuple[float, float], server: Server, *, qq: int) -> Sequence[MaiChartAch]:
    """通过 DX Rating 获取成绩列表。

    Args:
        dxra: 单个 DX Rating，或 DX Rating 范围。
        server: 要查询的服务器。
        qq: 要查询的用户 QQ 号。
    """
    return [item.to_utils() for item in await _query.get_mca_list.dxrating(dxra, server, qq)]
