from typing import Optional, Sequence, Mapping, Any
from datetime import datetime, timezone

from ..utils.models import MaiChartAch, MaiRecord, Server, ChartID, AchKey
from ..utils.report import MaiChartAchDiffReport, MaiChartAchDiff
from ..utils.sync import build_records
from ..utils.constants import DEFAULT_DATETIME, DEFAULT_PROVIDER, UNKNOWN_PROVIDER
from ._refresh import _refresh_user_charts_dxrating
from ._record import _persist_records, update_records
from . import _models as db

from sqlalchemy import select, func, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from nonebot_plugin_datastore import create_session as get_session


def _deduplicate_achs(
    achs: Sequence[MaiChartAch],
    *,
    qq: int,
    server: Server,
    provider: str
) -> Sequence[MaiChartAch]:
    """进行去重"""
    unique: dict[ChartID, MaiChartAch] = {}

    for a in achs:
        ach = a.copy()
        ach.server = server
        ach.provider = provider
        ach.user_id = qq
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
        .options(selectinload(db.MaiChart.maidata))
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
    qq: int,
    shortids: Sequence[int],
    session: AsyncSession,
) -> dict[AchKey, db.MaiChartAch]:
    statement = (
        select(db.MaiChartAch)
        .options(selectinload(db.MaiChartAch.chart))
        .where(
            db.MaiChartAch.shortid.in_(shortids),
            db.MaiChartAch.qq == qq,
            db.MaiChartAch.server == server,
            db.MaiChartAch.provider == provider,
        )
    )
    rows = (await session.execute(statement)).scalars().all()
    return {
        AchKey(ach.shortid, ach.difficulty, ach.server, ach.provider): ach
        for ach in rows
    }

def _new_ach(ach: MaiChartAch, *, chart_id: int) -> db.MaiChartAch:
    default_datetime = DEFAULT_DATETIME
    if ach.update_at.utcoffset() is None:
        default_datetime = default_datetime.replace(tzinfo=None)
    if ach.update_at <= default_datetime:
        ach.update_at = datetime.now(timezone.utc)
    return db.MaiChartAch(
        chart_id=chart_id,  # TODO 未来改为 (shortid, difficulty) 作为 PK，弃用独立数字 chart_id
        shortid=ach.shortid,
        difficulty=ach.difficulty,
        qq=ach.user_id,
        server=ach.server,
        provider=ach.provider,
        achievement=round(ach.achievement * 10000),
        dxscore=ach.dxscore,
        combo=ach.combo,
        sync=ach.sync,
        update_at=ach.update_at,
    )

async def _update_achievements(
    *,
    server: Server,
    provider: str,
    qq: int,
    achs: Sequence[MaiChartAch],
    session: AsyncSession,
    snapshot_at: datetime | None = None,
) -> MaiChartAchDiffReport:
    report = MaiChartAchDiffReport(server=server)
    provider = provider or DEFAULT_PROVIDER.get(server, UNKNOWN_PROVIDER)
    achs = _deduplicate_achs(achs, qq=qq, server=server, provider=provider)
    if not achs:
        return report

    shortids = [ach.shortid for ach in achs]
    chart_map = await _load_chart_map(shortids=shortids, session=session)
    existing_map = await _load_existing_ach_map(
        server=server, provider=provider, qq=qq, shortids=shortids, session=session
    )
    affected_chartids: set[ChartID] = set()
    snapshots: list[MaiRecord] = []

    for ach in achs:
        chartid, achkey = ach.chartid, ach.achkey
        chart = chart_map.get(chartid)
        if chart is None:
            # TODO report 的语义也需要二次确认，并修改为 NamedTuple 而非 tuple
            # 目前看来，是 id + name + difficulty
            # 要改的话可以改成 *chartid + name
            report.no_data_song.append((ach.shortid, f"id{ach.shortid}", ach.difficulty))
            continue

        db_existing_ach = existing_map.get(achkey)
        if db_existing_ach is None:
            # 谱面成绩新增
            persisted_ach = _new_ach(ach, chart_id=chart.id)
            session.add(persisted_ach)
            # TODO Diff 也缺 provider，我真服啦
            report.new_song.append(MaiChartAchDiff(
                shortid=chart.shortid,
                difficulty=chart.difficulty,
                title=chart.maidata.title if chart.maidata else f"id{chart.shortid}",
                server=server,
                new_ach=ach,
                old_ach=None
            ))
        else:
            # 谱面成绩更新
            old_ach = db_existing_ach.to_utils()
            if not old_ach.has_update(ach):
                report.no_update_song_count += 1
                continue
            db_existing_ach.update(ach)
            persisted_ach = db_existing_ach
            report.updated_song.append(MaiChartAchDiff(
                shortid=chart.shortid,
                difficulty=chart.difficulty,
                title=chart.maidata.title if chart.maidata else f"id{chart.shortid}",
                server=server,
                new_ach=db_existing_ach.to_utils(),
                old_ach=old_ach
            ))
        if snapshot_at is not None:
            snapshots.append(MaiRecord.from_ach(
                persisted_ach.to_utils(dxscore_max=chart.dxscore_max),
                title=chart.maidata.title,
                cabinet=chart.maidata.cabinet,
                qq=qq,
                category="best",
                play_at=snapshot_at,
            ))
        affected_chartids.add(chartid)
    await session.flush()
    await _persist_records(snapshots, session=session)

    # 受影响成绩和个人缓存更新
    await _refresh_user_charts_dxrating(
        qq=qq,
        server=server,
        chartids=affected_chartids,
        session=session
    )
    return report


# ---

async def _get_last_diving_fish_hash(*, qq: int, session: AsyncSession) -> Optional[str]:
    stmt = (
        select(db.MaiUser._diving_fish_records_hash_cache)
        .where(db.MaiUser.qq == qq)
    )
    result = await session.execute(stmt)
    return result.scalar_one_or_none()

async def _set_last_diving_fish_hash(*, qq: int, hash: str, session: AsyncSession) -> None:
    stmt = (
        select(db.MaiUser)
        .where(db.MaiUser.qq == qq)
    )
    result = await session.execute(stmt)
    user = result.scalar_one_or_none()
    if user is None:
        user = db.MaiUser(qq=qq, _diving_fish_records_hash_cache=hash)
    else:
        user._diving_fish_records_hash_cache = hash
    session.add(user)


async def is_diving_fish_source_current(*, qq: int, hash: str) -> bool:
    """检查 DivingFish 数据源是否为最新。

    Args:
        qq: 用户 QQ 号。
        hash: 本次获取到的 DivingFish 数据哈希。
    """
    async with get_session() as session:
        old_hash = await _get_last_diving_fish_hash(qq=qq, session=session)
        return old_hash == hash


async def update_achievements(*, achs: Sequence[MaiChartAch], 
                              server: Server, provider: str, qq: int,
                              diving_fish_hash: Optional[str] = None) -> MaiChartAchDiffReport:
    """上传成绩并返回报告，支持自动更新 hash。

    Args:
        achs: 待写入的成绩列表。
        server: 服务器类型。
        provider: 成绩来源。
        qq: 成绩所属用户的 QQ 号。
        diving_fish_hash: 可选的 DivingFish 数据哈希，用于更新缓存。
    """
    async with get_session() as session:
        report = await _update_achievements(
            server=server,
            provider=provider,
            qq=qq,
            achs=achs,
            session=session,
            snapshot_at=datetime.now(timezone.utc),
        )
        if server == Server.CN and provider == "diving-fish" and diving_fish_hash is not None:
            await _set_last_diving_fish_hash(qq=qq, hash=diving_fish_hash, session=session)
        await session.commit()

    return report

async def _get_achs_from_records(
    chartids: set[ChartID],
    *,
    server: Server,
    provider: str,
    qq: int,
    session: AsyncSession
) -> list[MaiChartAch]:
    if not chartids:
        return []

    # 直接取汇总，行内直接可获取每个谱面单行的结果
    stmt_record = (
        select(
            db.MaiRecord.shortid,
            db.MaiRecord.difficulty,
            func.max(db.MaiRecord.achievement).label("max_achievement"),
            func.max(db.MaiRecord.dxscore).label("max_dxscore"),
            func.max(db.MaiRecord.combo).label("max_combo"),
            func.max(db.MaiRecord.sync).label("max_sync"),
            func.max(db.MaiRecord.play_at).label("last_play_at"),
        )
        .where(
            db.MaiRecord.user_id == qq,
            tuple_(db.MaiRecord.shortid, db.MaiRecord.difficulty).in_(chartids),
            db.MaiRecord.server == server,
            db.MaiRecord.provider == provider,
        )
        .group_by(db.MaiRecord.shortid, db.MaiRecord.difficulty)
    )
    aggregated_rows = (await session.execute(stmt_record)).all()

    achs: list[MaiChartAch] = []
    for row in aggregated_rows:
        ach = MaiChartAch(
            shortid=row.shortid,
            difficulty=row.difficulty,
            server=server,
            provider=provider,
            user_id=qq,
            achievement=row.max_achievement / 10000,
            dxscore=row.max_dxscore,
            combo=row.max_combo,
            sync=row.max_sync,
            update_at=row.last_play_at or datetime.now(timezone.utc),
        )
        achs.append(ach)
    return achs

async def _update_achievements_from_records(
    chartids: set[ChartID],
    *,
    server: Server,
    provider: str,
    qq: int,
    session: AsyncSession
) -> MaiChartAchDiffReport:
    report = MaiChartAchDiffReport(server=server)
    if not chartids:
        return report
    achs = await _get_achs_from_records(
        chartids=chartids,
        server=server,
        provider=provider,
        qq=qq,
        session=session
    )
    return await _update_achievements(
        server=server,
        provider=provider,
        qq=qq,
        achs=achs,
        session=session,
    )

async def ingest_records(file_data: Sequence[Mapping[str, Any]], *, qq: int) -> MaiChartAchDiffReport:
    records = build_records(file_data, qq=qq)
    async with get_session() as session:
        result = await update_records(records=records.records, qq=qq, session=session)
        report = await _update_achievements_from_records(
            chartids=result["affected_chartids"],
            server=Server.JP,
            provider=DEFAULT_PROVIDER[Server.JP],
            qq=qq,
            session=session
        )
        await session.commit()
    for title, difficulty in records.invalid_diff_title_diffstr_tuples:
        report.other_error_song.append({"type": "invalid_diff", "msg": f"{title or "unknown"}[{difficulty or "?"}]"})
    for title in records.parse_failed_titles:
        report.other_error_song.append({"type": "parse_failed", "msg": title or "unknown"})
    for title, cabinet, difficulty in result["unmatched"]:
        report.no_data_song.append((0, f"{title}[{cabinet}]", difficulty))
    report.parsed_count = len(records.records)
    return report
