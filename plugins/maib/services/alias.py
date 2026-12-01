from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from . import _models as db

class AliasError(Exception):
    """Alias 用例的公开异常基类。"""

class AliasExistsError(AliasError):
    """尝试添加已存在的别名。"""

class AliasNotExistsError(AliasError):
    """尝试删除不存在的别名。"""

class AliasNotFoundSongError(AliasError):
    """尝试操作不存在的乐曲的别名。"""

class AliasNotOwnerError(AliasError):
    """尝试删除非本人创建的别名。"""


async def _song_exists(session: AsyncSession, shortid: int) -> bool:
    return await session.scalar(
        select(db.MaiData.shortid)
        .where(db.MaiData.shortid == shortid)
    ) is not None


async def add_alias(shortid: int, alias: str, *, qq: int) -> None:
    """添加曲目别名。

    Args:
        shortid: 要添加别名的乐曲 shortid。
        alias: 要添加的别名。
        qq: 创建该别名的用户 QQ 号。
    """
    async with get_session() as session:
        if not await _song_exists(session, shortid):
            raise AliasNotFoundSongError

        existing = await session.scalar(
            select(db.MaiAlias.id).where(
                db.MaiAlias.shortid == shortid,
                db.MaiAlias.name == alias,
            )
        )
        if existing is not None:
            raise AliasExistsError

        session.add(db.MaiAlias(
            shortid=shortid,
            name=alias,
            create_qq=qq
        ))
        try:
            await session.commit()
        except IntegrityError as e:
            # 并发添加由数据库唯一约束裁决；回查以避免吞掉其他完整性错误。
            await session.rollback()
            existing = await session.scalar(
                select(db.MaiAlias.id).where(
                    db.MaiAlias.shortid == shortid,
                    db.MaiAlias.name == alias,
                )
            )
            if existing is not None:
                raise AliasExistsError
            if not await _song_exists(session, shortid):
                raise AliasNotFoundSongError
            raise AliasError from e
        except SQLAlchemyError as e:
            await session.rollback()
            raise AliasError from e
        return


async def remove_alias(shortid: int, alias: str, *, qq: int) -> None:
    """删除曲目别名。

    Args:
        shortid: 别名所属乐曲的 shortid。
        alias: 要删除的别名。
        qq: 请求删除的用户 QQ 号；仅允许删除本人创建的别名。
    """
    async with get_session() as session:
        if not await _song_exists(session, shortid):
            raise AliasNotFoundSongError

        existing = await session.scalar(
            select(db.MaiAlias).where(
                db.MaiAlias.shortid == shortid,
                db.MaiAlias.name == alias,
            )
        )
        if existing is None:
            raise AliasNotExistsError
        if existing.create_qq != qq:
            raise AliasNotOwnerError

        await session.delete(existing)
        try:
            await session.commit()
        except SQLAlchemyError as e:
            await session.rollback()
            raise AliasError from e
        return
