from typing import Optional
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from ..utils.models import MaiUser
from ..utils.constants import DEFAULT_DATETIME
from . import _models as db


async def _get_maiuser(*, aid: int, session: AsyncSession) -> Optional[db.MaiUser]:
    return await session.get(db.MaiUser, aid)


async def _get_or_create(*, aid: int, session: AsyncSession) -> db.MaiUser:
    if type(aid) is not int or aid <= 0:
        raise ValueError("Invalid AID")
    user = await _get_maiuser(aid=aid, session=session)
    if user is None:
        # SQLite legacy mode can commit an outermost SAVEPOINT before the caller commits.
        dialect = session.get_bind().dialect.name
        if dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert
        elif dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert
        else:
            raise NotImplementedError(f"Unsupported database dialect: {dialect}")
        stmt = insert(db.MaiUser).values(aid=aid).on_conflict_do_nothing(index_elements=["aid"])
        await session.execute(stmt)
        user = await _get_maiuser(aid=aid, session=session)
        if user is None:
            raise RuntimeError("User creation failed")
    return user


async def get_or_create(*, aid: int) -> MaiUser:
    async with get_session() as session, session.begin():
        user = await _get_or_create(aid=aid, session=session)
        return user.to_utils()


async def get_diving_fish_check_at(*, aid: int) -> datetime:
    async with get_session() as session:
        checked_at = await session.scalar(select(db.MaiUser.diving_check_at).where(db.MaiUser.aid == aid))
    if checked_at is None:
        return DEFAULT_DATETIME
    return (
        checked_at.astimezone(timezone.utc) if checked_at.tzinfo else checked_at.replace(tzinfo=timezone.utc)
    )
