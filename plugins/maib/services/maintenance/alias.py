from typing import NamedTuple
from datetime import datetime, timezone

from sqlalchemy import select
from nonebot_plugin_datastore import create_session as get_session

from .. import _models as db
from .._config import INSERT_CHUNK_SIZE, SELECT_CHUNK_SIZE


class Alias(NamedTuple):
    shortid: int
    name: str


async def sync_aliases(aliases: set[Alias], *, provider: str) -> None:
    if provider not in {"lxns", "yuzuchan"}:
        raise ValueError("Unsupported alias source")
    if not aliases:
        return
    
    create_at = datetime.now(timezone.utc)
    async with get_session() as session:
        dialect_name = session.get_bind().dialect.name
        if dialect_name == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert
            native_insert = sqlite_insert
        elif dialect_name == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as postgresql_insert
            native_insert = postgresql_insert
        else:
            raise NotImplementedError(f"Unsupported database dialect: {dialect_name}")
    
        # SELECT
        alias_list = list(aliases)
        for i in range(0, len(alias_list), SELECT_CHUNK_SIZE):
            schunk = alias_list[i:i + SELECT_CHUNK_SIZE]
            existing_ids = set(
                (await session.execute(
                    select(db.MaiData.shortid)
                    .where(db.MaiData.shortid
                    .in_({alias.shortid for alias in schunk}))
                )).scalars().all()
            )
            
            for j in range(0, len(schunk), INSERT_CHUNK_SIZE):
                ichunk = [
                    {
                        "shortid": alias.shortid,
                        "name": alias.name,
                        "provider": provider,
                        "create_at": create_at
                    }
                    for alias in schunk[j:j + INSERT_CHUNK_SIZE]
                    if alias.shortid in existing_ids
                ]
                if not ichunk:
                    continue
                
                stmt = (
                    native_insert(db.MaiAlias)
                    .values(ichunk)
                    .on_conflict_do_nothing(index_elements=["shortid", "name"])
                )                
                await session.execute(stmt)

        await session.commit()
