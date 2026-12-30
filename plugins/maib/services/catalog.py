from typing import Literal, Optional, Sequence, NamedTuple

from .. import config
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from ..utils.enums import ServerScope
from ..utils.models import MaiData
from . import _models as db
from ._catalog import _song_load_options


SearchMode = Literal["smart", "title", "name", "blur"]

class BlurSearchTooManyResultsError(ValueError):
    """模糊搜索结果过多错误"""


def _song_to_utils(
    song: db.MaiData,
    *,
    aid: Optional[int],
    keyword: Optional[str] = None,
) -> MaiData:
    """转换 db 对象为 utils 对象，如有则尝试加载成绩或匹配别名"""
    maidata = song.to_utils(aid=aid)
    if keyword is None or song.title.lower() == keyword.lower():
        return maidata

    normalized = keyword.lower()
    for alias in maidata.aliases:
        if normalized in alias.name.lower():
            maidata._matched_alias = alias.name
            break
    return maidata

async def _get_maidata(
    shortid: int,
    *,
    aid: Optional[int],
    scope: ServerScope,
    provider: Optional[str],
    session: AsyncSession,
) -> Optional[MaiData]:
    """根据 shortid 获取乐曲信息，可选择加载成绩和别名"""
    statement = (
        select(db.MaiData)
        .options(*_song_load_options(aid=aid, scope=scope, provider=provider))
        .where(db.MaiData.shortid == shortid)
    )
    db_song = (await session.execute(statement)).scalar_one_or_none()
    return _song_to_utils(db_song, aid=aid) if db_song is not None else None


async def _search_query(
    session: AsyncSession,
    keyword: str,
    mode: Literal["title", "name", "blur"],
    *,
    aid: Optional[int],
    scope: ServerScope,
    provider: Optional[str],
) -> list[db.MaiData]:
    """执行搜索查询，返回匹配的乐曲列表。"""
    normalized = keyword.lower()
    if mode == "title":
        filters = func.lower(db.MaiData.title) == normalized
    elif mode == "name":
        filters = or_(
            func.lower(db.MaiData.title) == normalized,
            func.lower(db.MaiAlias.name) == normalized,
        )
    else:
        filters = or_(
            func.lower(db.MaiData.title).contains(normalized),
            func.lower(db.MaiAlias.name).contains(normalized),
        )
        count = await session.scalar(
            select(func.count()).select_from(
                select(db.MaiData.shortid)
                .outerjoin(db.MaiAlias)
                .where(filters)
                .distinct()
                .subquery()
            )
        )
        if count is not None and count > config.MAX_BLUR_SEARCH_RESULTS:
            raise BlurSearchTooManyResultsError

    statement = (
        select(db.MaiData)
        .options(*_song_load_options(aid=aid, scope=scope, provider=provider))
        .outerjoin(db.MaiAlias)
        .where(filters)
        .distinct()
    )
    songs = list((await session.execute(statement)).scalars().all())
    return songs


async def _search_maidata(
    keyword: str,
    *,
    aid: Optional[int],
    scope: ServerScope,
    provider: Optional[str],
    mode: SearchMode,
    session: AsyncSession,
) -> list[MaiData]:
    """执行乐曲搜索。"""
    if mode not in {"smart", "title", "name", "blur"}:
        raise KeyError(f"Unknown mode: {mode}")

    query_mode: Literal["title", "name", "blur"]
    if mode == "smart":
        songs = await _search_query(
            session,
            keyword,
            "name",
            aid=aid,
            scope=scope,
            provider=provider,
        )
        if songs:
            query_mode = "name"
        else:
            query_mode = "blur"
            songs = await _search_query(
                session,
                keyword,
                query_mode,
                aid=aid,
                scope=scope,
                provider=provider,
            )
    else:
        query_mode = mode
        songs = await _search_query(
            session,
            keyword,
            query_mode,
            aid=aid,
            scope=scope,
            provider=provider,
        )
        
    return [_song_to_utils(song, aid=aid, keyword=keyword) for song in songs]


async def _search_maidata_wothout_ach(
    keyword: str,
    *,
    mode: SearchMode,
    session: AsyncSession,
) -> list[MaiData]:
    return await _search_maidata(
        keyword,
        aid=None,
        scope=ServerScope.CN,
        provider=None,
        mode=mode,
        session=session,
    )

class MaiDataIDTuple(NamedTuple):
    shortid: int
    title: str
    cabinet: Literal['SD', 'DX']

async def _search_maidata_list(titles: Sequence[str], *, session: AsyncSession) -> Sequence[MaiDataIDTuple]:
    if not titles:
        return []
    stmt = (
        select(db.MaiData.shortid, db.MaiData.title, db.MaiData.cabinet)
        .where(db.MaiData.title.in_({title for title in titles}))
    )
    result = await session.execute(stmt)
    return [
        MaiDataIDTuple(shortid, title, cabinet)
        for shortid, title, cabinet in result.fetchall()
    ]

# ====== Public API ======

__all__ = [
    "get_maidata",      # [函数] 获取乐曲信息
    "search_maidata",   # [函数] 搜索乐曲信息
]

async def get_maidata(
    shortid: int,
    *,
    aid: Optional[int] = None,
    scope: ServerScope = ServerScope.CN,
    provider: Optional[str] = None
) -> Optional[MaiData]:
    """获取乐曲信息。

    Args:
        shortid: 乐曲 shortid。
        aid: 可选的 AID；提供时会加载该用户的成绩。
        scope: 加载成绩时使用的服务器范围。
        provider: 可选的成绩数据提供方。
    """
    async with get_session() as session:
        song = await _get_maidata(
            shortid,
            aid=aid,
            scope=scope,
            provider=provider,
            session=session
        )
    return song


async def search_maidata(
    keyword: str,
    *,
    aid: Optional[int] = None,
    scope: ServerScope = ServerScope.CN,
    provider: Optional[str] = None,
    mode: Literal["smart", "title", "name", "blur"] = "smart"
) -> Sequence[MaiData]:
    """搜索乐曲信息。

    Args:
        keyword: 用于匹配曲名或别名的关键词。
        aid: 可选的 AID；提供时会加载该用户的成绩。
        scope: 加载成绩时使用的服务器范围。
        provider: 可选的成绩数据提供方。
        mode: 搜索模式，可为智能、曲名、别名或模糊搜索。
    """
    async with get_session() as session:
        songs = await _search_maidata(keyword, aid=aid, scope=scope, provider=provider, mode=mode, session=session)
    return songs
