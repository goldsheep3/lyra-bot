import time
from itertools import islice
from typing import Collection, Iterator, Sequence, TypedDict, NamedTuple, Literal

from ..utils.models import ChartID, MaiRecord
from . import _models as db
from ._catalog import _search_maidata_list
from ._config import INSERT_CHUNK_SIZE, UPDATE_CHUNK_SIZE
from nonebot import logger

from sqlalchemy import select, update, case, Table
from sqlalchemy.ext.asyncio import AsyncSession


class MaiDataTitleKey(NamedTuple):
    title: str
    cabinet: Literal['SD', 'DX']

class ChartTitleKey(NamedTuple):
    title: str
    cabinet: Literal['SD', 'DX']
    difficulty: int

class RecordUpdateResult(TypedDict):
    affected_chartids: set[ChartID]
    unmatched: set[ChartTitleKey]


async def _load_unique_shortids(
    titles: Collection[str], *, session: AsyncSession,
) -> dict[MaiDataTitleKey, int]:
    candidates: dict[MaiDataTitleKey, set[int]] = {}
    for shortid, title, cabinet in await _search_maidata_list(list(titles), session=session):
        candidates.setdefault(MaiDataTitleKey(title, cabinet), set()).add(shortid)
    return {key: next(iter(ids)) for key, ids in candidates.items() if len(ids) == 1}


def _chunk_dict(data: dict[str, int], size: int) -> Iterator[dict[str, int]]:
    it = iter(data.items())
    while chunk := dict(islice(it, size)):
        yield chunk

def _new_record_dict(record: MaiRecord) -> dict:
    return {
        "aid": record.aid,
        "hash": record.hash,
        "shortid": record.shortid,
        "title": record.title,
        "cabinet": record.cabinet,
        "category": record.category,
        "difficulty": record.difficulty,
        "server": record.server,
        "provider": record.provider,
        "achievement": record.achievement,
        "dxscore": record.dxscore,
        "combo": record.combo,
        "sync": record.sync,
        "play_at": record.play_at,
        "update_at": record.update_at,
    }

async def update_records(*, records: Sequence[MaiRecord], aid: int, session: AsyncSession) -> RecordUpdateResult:
    """批量写入 MaiRecord"""
    if not records:
        return RecordUpdateResult(affected_chartids=set(), unmatched=set())
    result = RecordUpdateResult(affected_chartids=set(), unmatched=set())
    # _t0 = time.perf_counter()
    titles = {record.title for record in records}
    shortid_map = await _load_unique_shortids(titles, session=session)
    # logger.info(f"[PERF]       _load_unique_shortids titles={len(titles)}: {time.perf_counter()-_t0:.3f}s")

    # _t0 = time.perf_counter()
    for record in records:
        if record.aid != aid:
            raise ValueError("Mixed record ownership")
        shortid = shortid_map.get(MaiDataTitleKey(record.title, record.cabinet))
        if shortid is None:
            result["unmatched"].add(
                ChartTitleKey(title=record.title, cabinet=record.cabinet, difficulty=record.difficulty)
            )
        else:
            record.shortid = shortid
            result["affected_chartids"].add(ChartID(shortid, record.difficulty))
    # logger.info(f"[PERF]       map loop n={len(records)}: {time.perf_counter()-_t0:.3f}s")
    # _t0 = time.perf_counter()
    await _persist_records(records, session=session)
    # logger.info(f"[PERF]       _persist_records(records n={len(records)}): {time.perf_counter()-_t0:.3f}s")
    return result


async def _persist_records(records: Sequence[MaiRecord], *, session: AsyncSession) -> None:
    if not records:
        return
    dialect_name = session.get_bind().dialect.name
    if dialect_name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert
        native_insert = sqlite_insert
    elif dialect_name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as postgresql_insert
        native_insert = postgresql_insert
    else:
        native_insert = None

    if native_insert is not None:
        rows = [_new_record_dict(record) for record in records]
        # _t0 = time.perf_counter()
        for start in range(0, len(rows), INSERT_CHUNK_SIZE):
            stmt = native_insert(db.MaiRecord).values(rows[start:start + INSERT_CHUNK_SIZE])
            await session.execute(stmt.on_conflict_do_nothing(index_elements=[db.MaiRecord.hash]))
        # logger.info(f"[PERF]         persist insert n={len(rows)}: {time.perf_counter()-_t0:.3f}s")
        backfill_map = {
            row["hash"]: row["shortid"] for row in rows if row["shortid"] is not None
        }
        if backfill_map:
            # _t0 = time.perf_counter()
            table = db.MaiRecord.__table__
            assert isinstance(table, Table)
            for chunk in _chunk_dict(backfill_map, UPDATE_CHUNK_SIZE):
                shortid_case = case(
                    chunk,
                    value=db.MaiRecord.hash,
                )
                await session.execute(
                    update(table)
                    .where(
                        db.MaiRecord.hash.in_(chunk.keys()),
                        db.MaiRecord.shortid.is_(None),
                    )
                    .values(shortid=shortid_case)
                )
            # logger.info(f"[PERF]         persist backfill n={len(backfill_map)}: {time.perf_counter()-_t0:.3f}s")
    else:
        for record in records:
            stmt = select(db.MaiRecord).where(
                db.MaiRecord.hash == record.hash
            )
            existing = (await session.execute(stmt)).scalar_one_or_none()
            if existing is None:
                session.add(db.MaiRecord(**_new_record_dict(record)))
            elif existing.shortid is None and record.shortid is not None:
                existing.shortid = record.shortid

