import time
from typing import Optional, Sequence
from datetime import datetime, timezone

from ..utils.models import MaiChartAch, MaiRecord, Server, ChartID, AchKey
from ..utils.report import AchUpdateReport
from ..utils.sync import build_records
from ..utils.constants import LYRASYNC_PROVIDER, DIVING_FISH_PROVIDER
from ._provider import validate_provider
from ._refresh import _refresh_user_charts_dxrating, _chunked
from ._record import _persist_records, update_records
from .user import _get_maiuser, _get_or_create
from . import _models as db

from sqlalchemy import select, func, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, noload, load_only
from nonebot_plugin_datastore import create_session as get_session
from nonebot import logger


def _deduplicate_achs(
    achs: Sequence[MaiChartAch],
    *,
    aid: int,
    server: Server,
    provider: str
) -> Sequence[MaiChartAch]:
    """进行去重"""
    if type(aid) is not int or aid <= 0:
        raise ValueError("Invalid AID")
    unique: dict[ChartID, MaiChartAch] = {}

    for a in achs:
        if a.aid is not None and a.aid != aid:
            raise ValueError("Mixed achievement ownership")
        ach = a.copy()
        ach.server = server
        ach.provider = provider
        ach.aid = aid
        key = ach.chartid
        previous = unique.get(key)
        if previous is None:
            unique[key] = ach
        else:
            previous.update(ach)

    return list(unique.values())

async def _load_chart_map(
    *,
    shortids: Sequence[int],
    session: AsyncSession,
) -> dict[ChartID, db.MaiChart]:
    statement = (
        select(db.MaiChart)
        .options(
            load_only(
                db.MaiChart.shortid, db.MaiChart.difficulty,
                db.MaiChart.lv_jp, db.MaiChart.lv_cn,
                db.MaiChart.note_count_tap, db.MaiChart.note_count_hold,
                db.MaiChart.note_count_slide, db.MaiChart.note_count_touch,
                db.MaiChart.note_count_break,
                raiseload=True,
            ),
            selectinload(db.MaiChart.maidata).options(
                noload(db.MaiData.charts),
                noload(db.MaiData.aliases),
            ),
            noload(db.MaiChart.achs),
        )
        .where(db.MaiChart.shortid.in_(shortids))
    )
    charts = (await session.execute(statement)).scalars().all()
    return {
        ChartID(chart.shortid, chart.difficulty): chart
        for chart in charts
    }

async def _load_existing_ach_map(
    *,
    server: Server,
    provider: str,
    aid: int,
    shortids: Sequence[int],
    session: AsyncSession,
) -> dict[AchKey, db.MaiChartAch]:
    statement = (
        select(db.MaiChartAch)
        .options(
            selectinload(db.MaiChartAch.chart).options(
                load_only(
                    db.MaiChart.shortid, db.MaiChart.difficulty,
                    db.MaiChart.note_count_tap, db.MaiChart.note_count_hold,
                    db.MaiChart.note_count_slide, db.MaiChart.note_count_touch,
                    db.MaiChart.note_count_break,
                    raiseload=True,
                ),
                noload(db.MaiChart.achs),
                noload(db.MaiChart.maidata),
            ),
        )
        .where(
            db.MaiChartAch.shortid.in_(shortids),
            db.MaiChartAch.aid == aid,
            db.MaiChartAch.server == server,
            db.MaiChartAch.provider == provider,
        )
    )
    rows = (await session.execute(statement)).scalars().all()
    return {
        AchKey(ach.shortid, ach.difficulty, ach.server, ach.provider): ach
        for ach in rows
    }

def _new_ach(ach: MaiChartAch) -> db.MaiChartAch:
    return db.MaiChartAch(
        shortid=ach.shortid,
        difficulty=ach.difficulty,
        aid=ach.aid,
        server=ach.server,
        provider=ach.provider,
        achievement=ach.achievement,
        dxscore=ach.dxscore,
        combo=ach.combo,
        sync=ach.sync,
        update_at=ach.update_at,
    )

async def _update_achievements(
    *,
    server: Server,
    provider: str,
    aid: int,
    achs: Sequence[MaiChartAch],
    session: AsyncSession,
    submitted_at: datetime,
    save_snapshots: bool = False,
) -> AchUpdateReport:
    # _t_all = time.perf_counter()
    validate_provider(provider)
    report = AchUpdateReport(server=server, provider=provider)

    # _t0 = time.perf_counter()
    achs = _deduplicate_achs(achs, aid=aid, server=server, provider=provider)
    # logger.info(f"[PERF]   _deduplicate_achs n={len(achs)}: {time.perf_counter()-_t0:.3f}s")
    if not achs:
        return report

    shortids = [ach.shortid for ach in achs]
    # _t0 = time.perf_counter()
    chart_map = await _load_chart_map(shortids=shortids, session=session)
    # logger.info(f"[PERF]   _load_chart_map ids={len(shortids)} charts={len(chart_map)}: {time.perf_counter()-_t0:.3f}s")
    # _t0 = time.perf_counter()
    existing_map = await _load_existing_ach_map(
        server=server, provider=provider, aid=aid, shortids=shortids, session=session
    )
    # logger.info(f"[PERF]   _load_existing_ach_map rows={len(existing_map)}: {time.perf_counter()-_t0:.3f}s")
    affected_chartids: set[ChartID] = set()
    snapshots: list[MaiRecord] = []

    # _t0 = time.perf_counter()
    for ach in achs:
        ach.update_at = submitted_at
        chartid, achkey = ach.chartid, ach.achkey
        chart = chart_map.get(chartid)
        if chart is None:
            if ach.shortid >= 100000:
                cabinet = '宴'
            elif ach.shortid >= 10000:
                cabinet = 'DX'
            else:
                cabinet = 'SD'
            report.new_warn_not_exists(f"id{ach.shortid}", ach.difficulty, cabinet)
            continue

        db_existing_ach = existing_map.get(achkey)
        if db_existing_ach is None:
            # 谱面成绩新增
            persisted_ach = _new_ach(ach)
            session.add(persisted_ach)
            report.new_insert(
                shortid=chart.shortid,
                title=chart.maidata.title if chart.maidata else f"id{chart.shortid}",
                difficulty=chart.difficulty,
                server=server,
                new=ach
            )
        else:
            # 谱面成绩更新
            old_ach = db_existing_ach.to_utils()
            if not old_ach.has_update(ach):
                report.new_passed()
                continue
            db_existing_ach.update(ach)
            persisted_ach = db_existing_ach
            report.new_update(
                shortid=chart.shortid,
                difficulty=chart.difficulty,
                title=chart.maidata.title if chart.maidata else f"id{chart.shortid}",
                server=server,
                new=db_existing_ach.to_utils(),
                old=old_ach
            )
        if save_snapshots:
            snapshots.append(MaiRecord.from_ach(
                persisted_ach.to_utils(dxscore_max=chart.dxscore_max),
                title=chart.maidata.title,
                cabinet=chart.maidata.cabinet,
                aid=aid,
                category="best",
                play_at=ach.play_at,
                submitted_at=submitted_at,
            ))
        affected_chartids.add(chartid)
    # logger.info(f"[PERF]   loop {len(achs)}: {time.perf_counter()-_t0:.3f}s new={len(report.new_song)} upd={len(report.updated_song)} noop={report.no_update_song_count}")
    # _t0 = time.perf_counter()
    await session.flush()
    # logger.info(f"[PERF]   session.flush(ach): {time.perf_counter()-_t0:.3f}s")
    # _t0 = time.perf_counter()
    await _persist_records(snapshots, session=session)
    # logger.info(f"[PERF]   _persist_records(snapshots n={len(snapshots)}): {time.perf_counter()-_t0:.3f}s")

    # 受影响成绩和个人缓存更新
    # _t0 = time.perf_counter()
    await _refresh_user_charts_dxrating(
        aid=aid,
        server=server,
        chartids=affected_chartids,
        provider=provider,
        session=session
    )
    # logger.info(f"[PERF]   _refresh_user_charts_dxrating: {time.perf_counter()-_t0:.3f}s")
    # logger.info(f"[PERF]   _update_achievements TOTAL: {time.perf_counter()-_t_all:.3f}s")
    return report


# ---


async def _set_last_diving_fish_hash(*, aid: int, hash: str, checked_at: datetime, session: AsyncSession) -> None:
    user = await _get_or_create(aid=aid, session=session)
    user._diving_fish_records_hash = hash
    user.diving_check_at = checked_at


async def check_diving_fish(*, aid: int, hash: str) -> bool:
    """确认水鱼数据未变时刷新检查时间。"""
    async with get_session() as session:
        maiuser = await _get_maiuser(aid=aid, session=session)
        if maiuser is None or maiuser._diving_fish_records_hash != hash:
            return False

        maiuser.diving_check_at = datetime.now(timezone.utc)
        await session.commit()
    return True


async def update_achievements(*, achs: Sequence[MaiChartAch], 
                              server: Server, provider: str, aid: int,
                              diving_fish_hash: Optional[str] = None) -> AchUpdateReport:
    """上传成绩并返回报告，支持自动更新 hash。

    Args:
        achs: 待写入的成绩列表。
        server: 服务器类型。
        provider: 成绩来源。
        aid: 成绩所属用户的 AID。
        diving_fish_hash: 可选的 DivingFish 数据哈希，用于更新缓存。
    """
    # _t_all = time.perf_counter()
    submitted_at = datetime.now(timezone.utc)
    async with get_session() as session:
        # _t0 = time.perf_counter()
        report = await _update_achievements(
            server=server,
            provider=provider,
            aid=aid,
            achs=achs,
            session=session,
            submitted_at=submitted_at,
            save_snapshots=True,
        )
        # logger.info(f"[PERF] update_achievements _update_achievements: {time.perf_counter()-_t0:.3f}s")
        if server == Server.CN and provider == DIVING_FISH_PROVIDER and diving_fish_hash is not None and not report.has_unexpected:
            await _set_last_diving_fish_hash(aid=aid, hash=diving_fish_hash, checked_at=submitted_at, session=session)
        # _t0 = time.perf_counter()
        await session.commit()
        # logger.info(f"[PERF] update_achievements commit: {time.perf_counter()-_t0:.3f}s")

    # logger.info(f"[PERF] update_achievements TOTAL: {time.perf_counter()-_t_all:.3f}s")
    return report

async def _get_achs_from_records(
    chartids: set[ChartID],
    *,
    server: Server,
    provider: str,
    aid: int,
    session: AsyncSession
) -> list[MaiChartAch]:
    if not chartids:
        return []

    # 直接取汇总，行内直接可获取每个谱面单行的结果
    aggregated_rows = []
    for _chunk in _chunked(chartids):
        stmt_record = (
            select(
                db.MaiRecord.shortid,
                db.MaiRecord.difficulty,
                func.max(db.MaiRecord.achievement).label("max_achievement"),
                func.max(db.MaiRecord.dxscore).label("max_dxscore"),
                func.max(db.MaiRecord.combo).label("max_combo"),
                func.max(db.MaiRecord.sync).label("max_sync"),
            )
            .where(
                db.MaiRecord.aid == aid,
                tuple_(db.MaiRecord.shortid, db.MaiRecord.difficulty).in_(_chunk),
                db.MaiRecord.server == server,
                db.MaiRecord.provider == provider,
            )
            .group_by(db.MaiRecord.shortid, db.MaiRecord.difficulty)
        )
        aggregated_rows.extend((await session.execute(stmt_record)).all())

    achs: list[MaiChartAch] = []
    for row in aggregated_rows:
        ach = MaiChartAch(
            shortid=row.shortid,
            difficulty=row.difficulty,
            server=server,
            provider=provider,
            aid=aid,
            achievement=row.max_achievement,
            dxscore=row.max_dxscore,
            combo=row.max_combo,
            sync=row.max_sync,
        )
        achs.append(ach)
    return achs

async def _update_achievements_from_records(
    chartids: set[ChartID],
    *,
    server: Server,
    provider: str,
    aid: int,
    session: AsyncSession,
    submitted_at: datetime,
) -> AchUpdateReport:
    report = AchUpdateReport(server=server, provider=provider)
    if not chartids:
        return report
    achs = await _get_achs_from_records(
        chartids=chartids,
        server=server,
        provider=provider,
        aid=aid,
        session=session
    )
    return await _update_achievements(
        server=server,
        provider=provider,
        aid=aid,
        achs=achs,
        session=session,
        submitted_at=submitted_at,
    )

async def ingest_records(file_data: Sequence[object], *, aid: int) -> AchUpdateReport:
    submitted_at = datetime.now(timezone.utc)
    if type(aid) is not int or aid <= 0:
        raise ValueError("Invalid AID")
    records = build_records(file_data, aid=aid, submitted_at=submitted_at)
    if any(r.server != Server.JP for r in records.records):
        raise ValueError("LyraSync currently supports JP only")
    async with get_session() as session:
        result = await update_records(records=records.records, aid=aid, session=session)
        report = await _update_achievements_from_records(
            chartids=result["affected_chartids"],
            server=Server.JP,
            provider=LYRASYNC_PROVIDER,
            aid=aid,
            session=session,
            submitted_at=submitted_at,
        )
        for title, difficulty in records.invalid_diff_title_diffstr_tuples:
            report.new_warn_exception(f"{title or 'unknown'}[{difficulty or '?'}]")
        report.new_failed(len(records.parse_failed_titles))
        for title, cabinet, difficulty in result["unmatched"]:
            report.new_warn_not_exists(title, difficulty, cabinet)
        report.set_count(len(file_data))
        await session.commit()
    return report
