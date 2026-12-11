from itertools import islice
from typing import Collection, Iterator, Sequence, TypedDict, NamedTuple, Literal

from ..utils.models import ChartID, MaiRecord
from . import _models as db
from .catalog import _search_maidata_list
from ._config import INSERT_CHUNK_SIZE, UPDATE_CHUNK_SIZE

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

def _new_record(record: MaiRecord) -> db.MaiRecord:
    return db.MaiRecord(
        user_id=record.qq,
        shortid=record.shortid,
        difficulty=record.difficulty,
        server=record.server,
        provider=record.provider,
        title=record.title,
        cabinet=record.cabinet,
        type=record.category,
        achievement=record.achievement,
        dxscore=record.dxscore,
        combo=record.combo,
        sync=record.sync,
        play_at=record.play_at,
        update_at=record.update_at,
        record_hash=record.record_hash
    )

def _new_record_dict(record: MaiRecord) -> dict:
    return {
        "user_id": record.qq,
        "record_hash": record.record_hash,
        "shortid": record.shortid,
        "title": record.title,
        "cabinet": record.cabinet,
        "type": record.category,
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

async def update_records(*, records: Sequence[MaiRecord], qq: int, session: AsyncSession) -> RecordUpdateResult:
    """批量写入 MaiRecord"""
    if not records:
        return RecordUpdateResult(affected_chartids=set(), unmatched=set())
    result = RecordUpdateResult(affected_chartids=set(), unmatched=set())
    titles = {record.title for record in records}
    shortid_map = await _load_unique_shortids(titles, session=session)

    for record in records:
        record.qq = qq
        shortid = shortid_map.get(MaiDataTitleKey(record.title, record.cabinet))
        if shortid is None:
            result["unmatched"].add(
                ChartTitleKey(title=record.title, cabinet=record.cabinet, difficulty=record.difficulty)
            )
        else:
            record.shortid = shortid
            result["affected_chartids"].add(ChartID(shortid, record.difficulty))
    await _persist_records(records, session=session)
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
        for start in range(0, len(rows), INSERT_CHUNK_SIZE):
            stmt = native_insert(db.MaiRecord).values(rows[start:start + INSERT_CHUNK_SIZE])
            await session.execute(stmt.on_conflict_do_nothing(index_elements=["record_hash"]))
        backfill_map = {
            row["record_hash"]: row["shortid"] for row in rows if row["shortid"] is not None
        }
        if backfill_map:
            table = db.MaiRecord.__table__
            assert isinstance(table, Table)
            for chunk in _chunk_dict(backfill_map, UPDATE_CHUNK_SIZE):
                shortid_case = case(
                    chunk,
                    value=db.MaiRecord.record_hash,
                )
                await session.execute(
                    update(table)
                    .where(
                        db.MaiRecord.record_hash.in_(chunk.keys()),
                        db.MaiRecord.shortid.is_(None),
                    )
                    .values(shortid=shortid_case)
                )
    else:
        for record in records:
            stmt = select(db.MaiRecord).where(
                db.MaiRecord.record_hash == record.record_hash
            )
            existing = (await session.execute(stmt)).scalar_one_or_none()
            if existing is None:
                session.add(_new_record(record))
            elif existing.shortid is None and record.shortid is not None:
                existing.shortid = record.shortid

