from typing import Optional, TypedDict
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from nonebot_plugin_datastore import create_session as get_session
from nonebot_plugin_locales import find_user_id

from . import _models as db
from ._user import _get_or_create


class AimeError(Exception):
    """Aime 用例的公开异常基类。"""

class AimeAlreadyLinkedError(AimeError):
    """卡片已经绑定到其他用户。"""

class AimeAlreadyLinkedSelfError(AimeError):
    """卡片已经绑定到当前用户。"""

class AimeNotFoundError(AimeError):
    """没有符合条件的卡片记录。"""

class AimeNotLinkedError(AimeError):
    """卡片有历史记录，但当前未绑定。"""

class AimeNotOwnerError(AimeError):
    """卡片不属于当前用户。"""

class AimeMultipleFoundError(AimeError):
    """后四位对应多张历史卡片。"""

class AimeAccessFormatError(AimeError, ValueError):
    """Aime Access 格式不正确。"""


class AimeFoundInfo(TypedDict):
    access: str
    aid: int


class AimeInfo(TypedDict):
    access: str
    create_at: datetime


def _normalize_access(access: str) -> str:
    """将输入的 Aime Access 处理为 20 位数字字符串"""
    normalized = access.replace(" ", "").replace("-", "")
    if len(normalized) != 20 or not normalized.isascii() or not normalized.isdigit():
        raise AimeAccessFormatError
    return normalized

async def link(access: str, *, aid: int) -> None:
    """绑定 Aime 卡片。

    Args:
        access: 完整 Aime 卡号。
        aid: 要绑定的用户 AID。
    """
    access_code = _normalize_access(access)

    async with get_session() as session:
        aime = await session.get(db.Maime, access_code)
        if aime is not None and aime.aid is not None:
            if aime.aid == aid:
                raise AimeAlreadyLinkedSelfError
            raise AimeAlreadyLinkedError

        await _get_or_create(aid=aid, session=session)

        now = datetime.now(timezone.utc)
        if aime is None:
            session.add(db.Maime(
                access=access_code,
                access4=access_code[-4:],
                aid=aid,
                create_at=now))
        else:
            result = await session.execute(
                update(db.Maime)
                .where(
                    db.Maime.access == access_code,
                    db.Maime.aid.is_(None)
                )
                .values(aid=aid, create_at=now)
                .returning(db.Maime.access)
            )
            if result.scalar_one_or_none() is None:
                await session.rollback()
                if aime := await session.get(db.Maime, access_code, populate_existing=True):
                    if aime.aid == aid:
                        raise AimeAlreadyLinkedSelfError
                    raise AimeAlreadyLinkedError
                raise AimeError
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            if aime := await session.get(db.Maime, access_code, populate_existing=True):
                if aime.aid == aid:
                    raise AimeAlreadyLinkedSelfError
                raise AimeAlreadyLinkedError
            raise AimeError
            


async def unlink(access: str, *, aid: int) -> None:
    """解绑 Aime 卡片。

    Args:
        access: 要解绑的完整 Aime 卡号。
        aid: 请求解绑的用户 AID。
    """
    access_code = _normalize_access(access)

    async with get_session() as session:
        aime = await session.get(db.Maime, access_code)
        if aime is None:
            raise AimeNotFoundError
        if aime.aid is None:
            raise AimeNotLinkedError
        if aime.aid != aid:
            raise AimeNotOwnerError

        result = await session.execute(
            update(db.Maime)
            .where(
                db.Maime.access == access_code,
                db.Maime.aid == aid
            )
            .values(aid=None)
            .returning(db.Maime.access)
        )
        if result.scalar_one_or_none() is None:
            await session.rollback()
            raise AimeError
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            raise AimeError


async def find(access: str) -> Optional[AimeFoundInfo]:
    """查找 Aime 卡片绑定信息。

    Args:
        access: 要查询的完整 Aime 卡号。
    """
    access_code = _normalize_access(access)

    async with get_session() as session:
        aime = await session.get(db.Maime, access_code)
        if aime is None or aime.aid is None:
            return None
        return AimeFoundInfo(
            access=aime.access,
            aid=aime.aid,
        )


async def find_by_access4(access4: str) -> AimeFoundInfo:
    """使用 Aime 卡片后四位查找绑定信息。

    Args:
        access4: Aime 卡号后四位。
    """
    if len(access4) != 4 or not access4.isascii() or not access4.isdigit():
        raise AimeAccessFormatError

    async with get_session() as session:
        stmt = (
            select(db.Maime)
            .where(db.Maime.access4 == access4, db.Maime.aid.is_not(None))
            .limit(2)
        )
        result = await session.execute(stmt)
        aimes = result.scalars().all()
        if len(aimes) == 0:
            raise AimeNotFoundError
        elif len(aimes) > 1:
            raise AimeMultipleFoundError
        else:
            aime = aimes[0]
            assert aime.aid is not None
            return AimeFoundInfo(
                access=aime.access,
                aid=aime.aid,
            )


async def list_for_user(*, aid: int) -> list[AimeInfo]:
    """列出用户绑定的所有 Aime 卡片。

    Args:
        aid: 要查询的用户 AID。
    """
    async with get_session() as session:
        rows = (
            await session.execute(
                select(db.Maime.access, db.Maime.create_at)
                .where(db.Maime.aid == aid)
                .order_by(db.Maime.create_at, db.Maime.access)
            )
        ).all()
        return [
            AimeInfo(access=access, create_at=create_at)
            for access, create_at in rows
        ]


async def owner_hint(*, aid: int) -> str:
    """暂未提供自定义留言，直接查询卡主当前绑定的 QQ。"""
    qq = await find_user_id(aid, "onebot v11")
    if qq is None:
        return "……他好像忘记写了（"
    return f"我的QQ是{qq}，你可以直接添加好友。"
