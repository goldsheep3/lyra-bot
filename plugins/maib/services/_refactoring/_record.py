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
from .. import _models as db
from .._refresh import _refresh_user_charts_dxrating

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
        provider=UNKNOWN_PROVIDER,
        user_id=source.user_id,
        achievement=source.achievement / 10000,
        dxscore=source.dxscore,
        combo=source.combo,
        sync=source.sync,
        update_at=source.play_at,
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
    *,
    qq: int,
    records: Sequence[utils.sync.LyraRecordV3],
    session: AsyncSession,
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
                "user_id": qq,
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

    bind_engine = session.get_bind()
    dialect_name = bind_engine.dialect.name

    if dialect_name == 'sqlite':
        from sqlalchemy.dialects.sqlite import insert as native_insert
        return await _sqlite_postgresql_action(native_insert, session)
    if dialect_name == 'postgresql':
        from sqlalchemy.dialects.postgresql import insert as native_insert
        return await _sqlite_postgresql_action(native_insert, session)
    raise NotImplementedError(f"当前方案暂不支持数据库: {dialect_name}")


async def get_record_achs(
    *,
    qq: int,
    record_keys: Sequence[AchKey],
    session: AsyncSession,
) -> list[utils.MaiChartAch]:
    """按谱面键聚合用户历史成绩记录，生成当前有效成绩。"""
    if not record_keys:
        return []

    key_set = set(record_keys)
    shortids = sorted({shortid for shortid, _, _ in key_set})

    stmt = (
        select(db.MaiRecord)
        .where(
            db.MaiRecord.user_id == qq,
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
                provider=UNKNOWN_PROVIDER,
                user_id=qq,
                achievement=row.achievement / 10000,
                dxscore=row.dxscore,
                combo=row.combo,
                sync=row.sync,
                update_at=row.play_at,
            )
            continue

        merged[key] = _merge_ach(merged[key], row)

    return list(merged.values())

async def backfill_record_shortids(
    *,
    session: AsyncSession,
) -> dict[int, set[AchKey]]:
    """为曲库已收录的历史记录补填 shortid，并按用户返回受影响谱面。"""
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
