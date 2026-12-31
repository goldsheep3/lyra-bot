"""用户查询和建档，事务由调用方管理。"""

from sqlalchemy.ext.asyncio import AsyncSession

from . import _models as db


async def _get_maiuser(*, aid: int, session: AsyncSession) -> db.MaiUser | None:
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
