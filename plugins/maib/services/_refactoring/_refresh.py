"""services/refresh.py DXRating 缓存刷新相关 CRUD 操作"""
from typing import Optional, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ... import utils
from ...utils.enums import Server
from ...utils.map import Versions
from ._tool import execute_func
from .._models import MaiChartAch
from ..b50 import _get_b50_lite, _lock_b50_cache_user, _write_b50_cache


__all__ = [
    "rfs_dxra_batch",
    "rfs_mu_dxra_with_mct_batch",
]


def _calc_mca_dxrating(mca: MaiChartAch, current_version: Optional[int] = None) -> int:
    """计算单条成绩当前应缓存的 DXRating"""
    chart = mca.chart
    if chart is None:
        raise ValueError("MaiChartAch.chart is required to calculate DXRating")

    version = current_version if current_version is not None else Versions.latest(mca.server)
    ap_bonus = utils.get_ap_bonus_value(version)

    if mca.server == "JP":
        level = chart.lv_jp
    else:
        level = chart.lv_cn
        if level is None:
            return 0

    return utils.get_dxrating(mca.achievement, level, ap_bonus, combo=mca.combo)


def _normalize_chart_keys(chart_keys: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    return list(dict.fromkeys((shortid, difficulty) for shortid, difficulty in chart_keys))


async def _refresh_single_user_dxrating_cache(
    *,
    qq: int,
    server: Server,
    session: AsyncSession,
) -> None:
    user = await _lock_b50_cache_user(qq=qq, server=server, session=session, create_if_empty=True)
    assert user is not None
    data = await _get_b50_lite(
        qq=qq,
        server=server,
        provider=None,
        current_version=None,
        cut_version=None,
        session=session,
    )
    _write_b50_cache(user, data)


async def rfs_dxra_batch(
    chart_keys: Sequence[tuple[int, int]],
    server: Server,
    *,
    session: Optional[AsyncSession] = None,
) -> None:
    """批量刷新指定谱面的所有成绩及受影响用户缓存。"""
    unique_chart_keys = _normalize_chart_keys(chart_keys)
    if not unique_chart_keys:
        return

    async def _action(session: AsyncSession) -> None:
        target_server = server
        current_version = Versions.latest(target_server)
        shortids = [shortid for shortid, _ in unique_chart_keys]
        difficulties = [difficulty for _, difficulty in unique_chart_keys]
        key_set = set(unique_chart_keys)
        statement = (
            select(MaiChartAch)
            .options(selectinload(MaiChartAch.chart))
            .where(
                MaiChartAch.shortid.in_(shortids),
                MaiChartAch.difficulty.in_(difficulties),
                MaiChartAch.server == target_server,
            )
        )
        mca_list = [
            mca
            for mca in (await session.execute(statement)).scalars().all()
            if (mca.shortid, mca.difficulty) in key_set
        ]
        affected_user_ids: set[int] = set()

        for mca in mca_list:
            mca.dxrating_cache = _calc_mca_dxrating(mca, current_version)
            if mca.qq is not None:
                affected_user_ids.add(mca.qq)

        if mca_list:
            await session.flush()

        for user_id in sorted(affected_user_ids):
            await _refresh_single_user_dxrating_cache(
                qq=user_id,
                server=target_server,
                session=session,
            )

    await execute_func.action(_action, session=session)


async def rfs_mu_dxra_with_mct_batch(
    chart_keys: Sequence[tuple[int, int]],
    server: Server,
    user_id: int,
    *,
    session: Optional[AsyncSession] = None,
) -> None:
    """批量刷新指定用户在指定谱面的 DXRating，并重算该用户汇总缓存。"""
    unique_chart_keys = _normalize_chart_keys(chart_keys)
    if not unique_chart_keys:
        return

    async def _action(session: AsyncSession) -> None:
        current_version = Versions.latest(server)
        shortids = [shortid for shortid, _ in unique_chart_keys]
        difficulties = [difficulty for _, difficulty in unique_chart_keys]
        key_set = set(unique_chart_keys)
        statement = (
            select(MaiChartAch)
            .options(selectinload(MaiChartAch.chart))
            .where(
                MaiChartAch.shortid.in_(shortids),
                MaiChartAch.difficulty.in_(difficulties),
                MaiChartAch.server == server,
                MaiChartAch.qq == user_id,
            )
        )
        mca_list = [
            mca
            for mca in (await session.execute(statement)).scalars().all()
            if (mca.shortid, mca.difficulty) in key_set
        ]

        for mca in mca_list:
            mca.dxrating_cache = _calc_mca_dxrating(mca, current_version)

        if mca_list:
            await session.flush()

        await _refresh_single_user_dxrating_cache(
            qq=user_id,
            server=server,
            session=session,
        )

    await execute_func.action(_action, session=session)
