import time
from typing import Optional, Collection

from ..utils.models import Server, ChartID
from ..utils.map import Versions
from .. import utils

from sqlalchemy import select, tuple_
from sqlalchemy.orm import selectinload, noload, load_only
from sqlalchemy.ext.asyncio import AsyncSession

from . import _models as db
from . import b50
from nonebot import logger


_CHARTID_CHUNK_SIZE = 200


def _chunked(items, size: int = _CHARTID_CHUNK_SIZE) -> list[list]:
    seq = list(items)
    return [seq[i:i + size] for i in range(0, len(seq), size)]


def _calc_mca_dxrating(mca: db.MaiChartAch, current_version: Optional[int] = None) -> int:
    """计算单条成绩当前应缓存的 DXRating"""
    chart = mca.chart
    if chart is None:
        raise ValueError("MaiChartAch.chart is required to calculate DXRating")

    version = current_version if current_version is not None else Versions.latest(mca.server)
    ap_bonus = utils.get_ap_bonus_value(version)

    if mca.server == Server.JP:
        level = chart.lv_jp
    else:
        level = chart.lv_cn
        if level is None:
            return 0

    return utils.get_dxrating(mca.achievement, level, ap_bonus, combo=mca.combo)


async def _refresh_single_user_dxrating_cache(
    *,
    qq: int,
    server: Server,
    session: AsyncSession,
) -> None:
    # _t0 = time.perf_counter()
    user = await b50._lock_b50_cache_user(qq=qq, server=server, session=session, create_if_empty=True)
    # logger.info(f"[PERF]       lock_b50_cache_user: {time.perf_counter()-_t0:.3f}s")
    assert user is not None
    # _t0 = time.perf_counter()
    data = await b50._get_b50_lite(
        qq=qq,
        server=server,
        provider=None,
        current_version=None,
        cut_version=None,
        session=session,
    )
    # logger.info(f"[PERF]       _get_b50_lite: {time.perf_counter()-_t0:.3f}s")
    b50._write_b50_cache(user, data)


async def _refresh_metadata(
    *,
    server: Server,
    shortids: Collection[int] | None = None,
    chartids: Collection[ChartID] | None = None,
    session: AsyncSession,
) -> None:
    """刷新谱面元数据。

    Args:
        server: 服务器。
        shortids: 待刷新的 shortid 列表。
        chartids: 待刷新的谱面标识列表。
        session: 数据库会话。
    """
    if not shortids and not chartids:
        return

    affected_qq: set[int] = set()

    # 1. 定数变更：重算对应谱面的单曲 dxrating_cache，并收集受影响玩家
    if chartids:
        current_version = Versions.latest(server)
        mca_list: list[db.MaiChartAch] = []
        for _chunk in _chunked(chartids):
            stmt = (
                select(db.MaiChartAch)
                .options(
                    selectinload(db.MaiChartAch.chart).options(
                        load_only(
                            db.MaiChart.shortid, db.MaiChart.difficulty,
                            db.MaiChart.lv_jp, db.MaiChart.lv_cn,
                            raiseload=True,
                        ),
                        noload(db.MaiChart.achs),
                        noload(db.MaiChart.maidata),
                    ),
                )
                .where(
                    db.MaiChartAch.server == server,
                    tuple_(db.MaiChartAch.shortid, db.MaiChartAch.difficulty).in_(_chunk),
                )
            )
            mca_list.extend((await session.execute(stmt)).scalars().all())

        for mca in mca_list:
            mca.dxrating_cache = _calc_mca_dxrating(mca, current_version)
            # qq=
            if mca.qq is not None:
                affected_qq.add(mca.qq)

        if mca_list:
            await session.flush()

    # 2. 版本变更：单曲定数未变，但可能影响 B15/B35 归属，仅收集受影响玩家
    if shortids:
        stmt_users = (
            select(db.MaiChartAch.qq)
            .where(
                db.MaiChartAch.server == server,
                db.MaiChartAch.shortid.in_(list(shortids)),
                db.MaiChartAch.qq.is_not(None),
            )
            .distinct()
        )
        version_qq = (await session.execute(stmt_users)).scalars().all()
        affected_qq.update(qq for qq in version_qq if qq is not None)

    # 3. 统一刷新所有受影响玩家的 B50 汇总缓存（已去重）
    for qq in sorted(affected_qq):
        await _refresh_single_user_dxrating_cache(
            qq=qq,
            server=server,
            session=session,
        )

async def _refresh_user_charts_dxrating(
    *,
    qq: int,
    server: Server,
    chartids: Collection[ChartID],
    session: AsyncSession,
) -> None:
    """重算指定谱面成绩的 DXRating 并同步刷新用户分数缓存"""
    if not chartids:
        return

    mca_list: list[db.MaiChartAch] = []
    for _chunk in _chunked(chartids):
        current_version = Versions.latest(server)
        stmt = (
            select(db.MaiChartAch)
            .options(
                selectinload(db.MaiChartAch.chart).options(
                    load_only(
                        db.MaiChart.shortid, db.MaiChart.difficulty,
                        db.MaiChart.lv_jp, db.MaiChart.lv_cn,
                        raiseload=True,
                    ),
                    noload(db.MaiChart.achs),
                    noload(db.MaiChart.maidata),
                ),
            )
            .where(
                db.MaiChartAch.server == server,
                db.MaiChartAch.qq == qq,
                tuple_(db.MaiChartAch.shortid, db.MaiChartAch.difficulty).in_(_chunk),
            )
        )
        # _t0 = time.perf_counter()
        mca_list.extend((await session.execute(stmt)).scalars().all())
    # logger.info(f"[PERF]     refresh query rows={len(mca_list)}: {time.perf_counter()-_t0:.3f}s")

    # _t0 = time.perf_counter()
    for mca in mca_list:
        mca.dxrating_cache = _calc_mca_dxrating(mca, current_version)
    # logger.info(f"[PERF]     refresh calc: {time.perf_counter()-_t0:.3f}s")

    # _t0 = time.perf_counter()
    if mca_list:
        await session.flush()
    # logger.info(f"[PERF]     refresh flush: {time.perf_counter()-_t0:.3f}s")

    # _t0 = time.perf_counter()
    await _refresh_single_user_dxrating_cache(
        qq=qq,
        server=server,
        session=session,
    )
    # logger.info(f"[PERF]     refresh b50 cache: {time.perf_counter()-_t0:.3f}s")
