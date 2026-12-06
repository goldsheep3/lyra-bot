"""services/record.py 成绩记录 CRUD 与聚合操作"""
from __future__ import annotations

from datetime import datetime
from collections import defaultdict
from typing import Optional, Sequence, NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from ... import utils
from ...utils.constants import DEFAULT_PROVIDER, UNKNOWN_PROVIDER
from ...utils.enums import Server
from ...utils.models import ChartID
from ._tool import execute_func
from .. import _models as db
from ._refresh import rfs_mu_dxra_with_mct_batch

__all__ = [
    "add_record_batch",
    "get_record_achs",
    "backfill_record_shortids",
]


# TODO 缺 provider
class AchKey(NamedTuple):
    shortid: int
    difficulty: int
    server: Server


def _merge_ach(target: utils.MaiChartAch, source: db.MaiRecord) -> utils.MaiChartAch:
    candidate = utils.MaiChartAch(
        shortid=source.shortid if source.shortid is not None else -1,
        difficulty=source.difficulty,
        server=source.server,
        achievement=source.achievement / 10000,
        dxscore=source.dxscore,
        combo=source.combo,
        sync=source.sync,
        update_at=source.play_at,
        user_id=source.user_id,
    )
    if candidate > target:
        return target + candidate
    return target


async def _resolve_shortid(title: str, cabinet: str, *, session: AsyncSession) -> tuple[Optional[int], str]:
    from ..catalog import _search_maidata_wothout_ach as search_maidata
    song_list = await search_maidata(title, mode='title', session=session)
    if len(song_list) == 0:
        return None, f"{title}[{cabinet}]"

    filtered = [song for song in song_list if song.cabinet == cabinet]
    if len(filtered) == 1:
        return filtered[0].shortid, title
    return None, f"{title}[{cabinet}]"


async def add_record_batch(
    user_id: int,
    records: Sequence[utils.sync.LyraRecordV3],
    *,
    session: Optional[AsyncSession] = None,
) -> tuple[set[AchKey], list[tuple[str, int]]]:
    """批量写入成绩记录，返回受影响谱面键与未匹配曲目。"""
    if not records:
        return set(), []

    async def _sqlite_postgresql_action(native_insert, session: AsyncSession) -> tuple[set[AchKey], list[tuple[str, int]]]:
        resolved_rows: list[dict[str, object]] = []
        backfill_rows: list[dict[str, object]] = []
        affected_keys: set[AchKey] = set()
        unmatched_items: list[tuple[str, int]] = []
        title_cache: dict[tuple[str, str], tuple[Optional[int], str]] = {}

        for record in records:
            cache_key = (record.title, record.cabinet)
            if cache_key not in title_cache:
                title_cache[cache_key] = await _resolve_shortid(record.title, record.cabinet, session=session)

            shortid, display_title = title_cache[cache_key]
            if shortid is None:
                unmatched = (display_title, record.difficulty)
                if unmatched not in unmatched_items:
                    unmatched_items.append(unmatched)
            else:
                affected_keys.add(AchKey(shortid, record.difficulty, record.server))

            resolved_rows.append({
                "user_id": user_id,
                "record_hash": record.record_hash,
                "shortid": shortid,
                "title": record.title,
                "cabinet": record.cabinet,
                "type": record.record_type,
                "difficulty": record.difficulty,
                "server": record.server,
                # 持久化层统一使用百分比的万分之一，避免浮点精度问题，
                # 并与 MaiChartAch.achievement 保持同一单位。
                "achievement": round(record.achievement * 10000),
                "dxscore": record.dxscore,
                "combo": record.combo,
                "sync": record.sync,
                "play_at": record.play_time,
            })
            if shortid is not None:
                backfill_rows.append({
                    "record_hash": record.record_hash,
                    "shortid": shortid,
                })

        if resolved_rows:
            stmt = native_insert(db.MaiRecord).values(resolved_rows)
            stmt = stmt.on_conflict_do_nothing(index_elements=["record_hash"])
            await session.execute(stmt)

        if backfill_rows:
            for backfill in backfill_rows:
                await session.execute(
                    # 能正常运作，此处忽略错误提示
                    db.MaiRecord.__table__.update()  # type: ignore
                    .where(
                        db.MaiRecord.record_hash == backfill["record_hash"],
                        db.MaiRecord.shortid.is_(None),
                    )
                    .values(shortid=backfill["shortid"])
                )

        return affected_keys, unmatched_items

    async def _action(session: AsyncSession) -> tuple[set[AchKey], list[tuple[str, int]]]:
        bind_engine = session.get_bind()
        dialect_name = bind_engine.dialect.name

        if dialect_name == 'sqlite':
            from sqlalchemy.dialects.sqlite import insert as native_insert
            return await _sqlite_postgresql_action(native_insert, session)
        if dialect_name == 'postgresql':
            from sqlalchemy.dialects.postgresql import insert as native_insert
            return await _sqlite_postgresql_action(native_insert, session)
        raise NotImplementedError(f"当前方案暂不支持数据库: {dialect_name}")

    return await execute_func.action(_action, session=session)


async def get_record_achs(
    user_id: int,
    record_keys: Sequence[AchKey],
    *,
    session: Optional[AsyncSession] = None,
) -> list[utils.MaiChartAch]:
    """按谱面键聚合用户历史成绩记录，生成当前有效成绩。"""
    if not record_keys:
        return []

    key_set = set(record_keys)
    shortids = sorted({shortid for shortid, _, _ in key_set})

    async def _query(session: AsyncSession) -> list[utils.MaiChartAch]:
        stmt = (
            select(db.MaiRecord)
            .where(
                db.MaiRecord.user_id == user_id,
                db.MaiRecord.shortid.in_(shortids),
                db.MaiRecord.shortid.is_not(None),
            )
        )
        rows = (await session.execute(stmt)).scalars().all()

        merged: dict[AchKey, utils.MaiChartAch] = {}
        for row in rows:
            if row.shortid is None:
                continue
            server = Server.parse(row.server)
            key = AchKey(row.shortid, row.difficulty, server)
            if key not in key_set:
                continue

            if key not in merged:
                merged[key] = utils.MaiChartAch(
                    shortid=row.shortid,
                    difficulty=row.difficulty,
                    server=server,
                    achievement=row.achievement / 10000,
                    dxscore=row.dxscore,
                    combo=row.combo,
                    sync=row.sync,
                    update_at=row.play_at,
                    user_id=user_id,
                )
                continue

            merged[key] = _merge_ach(merged[key], row)

        return list(merged.values())

    return await execute_func.select(_query, session=session)


async def backfill_record_shortids(
    *,
    session: Optional[AsyncSession] = None,
) -> dict[int, set[AchKey]]:
    """为曲库已收录的历史记录补填 shortid，并按用户返回受影响谱面。"""

    async def _action(session: AsyncSession) -> dict[int, set[AchKey]]:
        unresolved = (
            await session.execute(
                select(db.MaiRecord).where(db.MaiRecord.shortid.is_(None))
            )
        ).scalars().all()
        if not unresolved:
            return {}

        songs = (await session.execute(select(db.MaiData))).scalars().all()
        song_map = {(song.title, song.cabinet): song.shortid for song in songs}
        affected: dict[int, set[AchKey]] = {}
        for record in unresolved:
            shortid = song_map.get((record.title, record.cabinet))
            if shortid is None:
                continue
            record.shortid = shortid
            affected.setdefault(record.user_id, set()).add(
                AchKey(shortid, record.difficulty, record.server)
            )
        return affected

    return await execute_func.action(_action, session=session)

# ======

async def _new_ach(ach: utils.MaiChartAch, chart_id: int | None, *, session: AsyncSession) -> db.MaiChartAch:
    if chart_id is None:
        stmt = select(db.MaiChart.id).where(
            db.MaiChart.shortid == ach.shortid,
            db.MaiChart.difficulty == ach.difficulty
        )
        result = await session.execute(stmt)
        chart_id = result.scalar_one_or_none()
        if chart_id is None:
            raise ValueError(f"Chart not found for shortid={ach.shortid}, difficulty={ach.difficulty}")
    
    return db.MaiChartAch(
        shortid=ach.shortid,
        chart_id=chart_id,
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


def _normalize_ach(ach: utils.MaiChartAch, user_id: int) -> utils.MaiChartAch:
    """复制输入成绩，避免服务层原地修改调用方对象。"""
    return utils.MaiChartAch(
        shortid=ach.shortid,
        difficulty=ach.difficulty,
        server=ach.server,
        achievement=ach.achievement,
        dxscore=ach.dxscore,
        dxscore_max=ach.dxscore_max,
        combo=ach.combo,
        sync=ach.sync,
        update_at=ach.update_at,
        user_id=user_id,
        provider=ach.provider,
    )


def _deduplicate_achs(
    user_id: int,
    ach_list: Sequence[utils.MaiChartAch],
) -> dict[AchKey, utils.MaiChartAch]:
    unique: dict[AchKey, utils.MaiChartAch] = {}

    for ach in ach_list:
        normalized = _normalize_ach(ach, user_id)
        key = AchKey(normalized.shortid, normalized.difficulty, normalized.server)
        previous = unique.get(key)
        if previous is None:
            unique[key] = normalized
        elif normalized > previous:
            unique[key] = previous + normalized

    return unique


def _build_diff(
    chart: db.MaiChart,
    new_ach: utils.MaiChartAch,
    old_ach: Optional[utils.MaiChartAch],
) -> utils.MaiChartAchDiff:
    title = chart.maidata.title if chart.maidata else f"id{chart.shortid}"
    return utils.MaiChartAchDiff(
        shortid=chart.shortid,
        title=title,
        difficulty=chart.difficulty,
        server=new_ach.server,
        new_ach=new_ach,
        old_ach=old_ach,
    )


def _apply_merged_ach(mca: db.MaiChartAch, merged: utils.MaiChartAch) -> None:
    mca.achievement = round(merged.achievement * 10000)
    mca.dxscore = merged.dxscore
    mca.combo = merged.combo
    mca.sync = merged.sync
    mca.update_at = merged.update_at


async def _load_chart_map(
    shortids: Sequence[int],
    *, session: AsyncSession,
) -> dict[ChartID, db.MaiChart]:
    statement = (
        select(db.MaiChart)
        .options(selectinload(db.MaiChart.maidata))
        .where(db.MaiChart.shortid.in_(shortids))
    )
    charts = (await session.execute(statement)).scalars().all()
    return {ChartID(chart.shortid, chart.difficulty): chart for chart in charts}


async def _load_existing_ach_map(
    user_id: int,
    shortids: Sequence[int],
    *, session: AsyncSession,
) -> dict[AchKey, db.MaiChartAch]:
    statement = (
        select(db.MaiChartAch)
        .options(selectinload(db.MaiChartAch.chart))
        .where(
            db.MaiChartAch.qq == user_id,
            db.MaiChartAch.shortid.in_(shortids),
        )
    )
    rows = (await session.execute(statement)).scalars().all()
    return {
        AchKey(ach.shortid, ach.difficulty, ach.server): ach
        for ach in rows
    }


async def upd_ach_batch(
    user_id: int,
    ach_list: Sequence[utils.MaiChartAch],
    server: Server,
    *, session: Optional[AsyncSession] = None,
) -> utils.MaiChartAchDiffReport:
    """批量上传成绩并返回结构化变更报告。"""
    unique_incoming = _deduplicate_achs(user_id, ach_list)

    async def _action(session: AsyncSession) -> utils.MaiChartAchDiffReport:
        report = utils.MaiChartAchDiffReport(server=server)
        if not unique_incoming:
            return report

        shortids = list(dict.fromkeys(shortid for shortid, _, _ in unique_incoming))
        chart_map = await _load_chart_map(shortids, session=session)
        existing_map = await _load_existing_ach_map(user_id, shortids, session=session)
        affected_chart_keys: dict[Server, set[ChartID]] = defaultdict(set)

        for (shortid, difficulty, target_server), incoming in unique_incoming.items():
            chart = chart_map.get(ChartID(shortid, difficulty))
            if chart is None:
                report.no_data_song.append((shortid, f"id{shortid}", difficulty))
                continue

            existing_mca = existing_map.get(AchKey(shortid, difficulty, target_server))
            if existing_mca is None:
                incoming.update_at = datetime.now()
                if not incoming.provider :
                    incoming.provider = DEFAULT_PROVIDER.get(target_server, UNKNOWN_PROVIDER)
                session.add(await _new_ach(incoming, chart.id, session=session))
                report.new_song.append(_build_diff(chart, incoming, None))
                affected_chart_keys[target_server].add(ChartID(shortid, difficulty))
                continue

            old_ach = existing_mca.to_utils()
            if not (incoming > old_ach):
                report.no_update_song_count += 1
                continue

            merged = old_ach + incoming
            _apply_merged_ach(existing_mca, merged)
            report.updated_song.append(_build_diff(chart, merged, old_ach))
            affected_chart_keys[target_server].add(ChartID(shortid, difficulty))

        await session.flush()

        for target_server, chart_keys in affected_chart_keys.items():
            await rfs_mu_dxra_with_mct_batch(
                chart_keys=list(chart_keys),
                server=target_server,
                user_id=user_id,
                session=session,
            )

        return report

    return await execute_func.action(_action, session=session)
