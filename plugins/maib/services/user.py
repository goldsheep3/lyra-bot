from typing import Optional
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from ..utils.constants import DEFAULT_DATETIME, DEFAULT_PROVIDER
from ..utils.enums import Server
from ..utils.models import MaiUser
from ._b50_cache import _lock_b50_cache_user, refresh_locked_cache
from ._provider import default_provider_expr, provider_column, validate_provider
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


async def get_default_provider(*, aid: int, server: Server) -> str:
    async with get_session() as session:
        provider = await session.scalar(select(default_provider_expr(aid, server)))
        assert provider is not None
        return provider


async def list_providers(*, aid: int) -> dict[Server, list[str]]:
    """每服可切换至初始来源或本人已有成绩的来源。"""
    choices = {server: {source} for server, source in DEFAULT_PROVIDER.items()}
    ach = db.MaiChartAch
    async with get_session() as session:
        stmt = select(ach.server, ach.provider).where(ach.aid == aid).distinct()
        for server, source in await session.execute(stmt):
            if source and source == source.strip():
                choices[Server(server)].add(source)
    return {server: sorted(sources) for server, sources in choices.items()}


async def set_default_provider(*, aid: int, server: Server, provider: str) -> MaiUser:
    """仅切换指定服的查询来源，在同一事务内重建该服汇总。"""
    if type(aid) is not int or aid <= 0:
        raise ValueError("Invalid AID")
    validate_provider(provider)
    key = provider_column(server).key
    async with get_session() as session, session.begin():
        user = await _lock_b50_cache_user(aid=aid, server=server, session=session, create_if_empty=True)
        assert user is not None
        if getattr(user, key) != provider:
            setattr(user, key, provider)
            await refresh_locked_cache(user, server, session)
        return user.to_utils()


async def get_diving_fish_check_at(*, aid: int) -> datetime:
    async with get_session() as session:
        checked_at = await session.scalar(select(db.MaiUser.diving_check_at).where(db.MaiUser.aid == aid))
    if checked_at is None:
        return DEFAULT_DATETIME
    return (
        checked_at.astimezone(timezone.utc) if checked_at.tzinfo else checked_at.replace(tzinfo=timezone.utc)
    )
