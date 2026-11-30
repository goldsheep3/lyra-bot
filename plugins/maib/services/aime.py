from typing import Optional, TypedDict
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from nonebot_plugin_datastore import create_session as get_session

from . import _models as db
from .user import _get_or_create_from_qq, _get_maiuser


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

_DEFAULT_HINT = "Target QQ: {qq}"

class AimeFoundInfo(TypedDict):
    access: str
    qq: int
    hint: str


class AimeInfo(TypedDict):
    access: str
    create_at: datetime


def _normalize_access(access: str) -> str:
    """将输入的 Aime Access 处理为 20 位数字字符串"""
    normalized = access.replace(" ", "").replace("-", "")
    if len(normalized) != 20 or not normalized.isascii() or not normalized.isdigit():
        raise AimeAccessFormatError
    return normalized

async def link(access: str, *, qq: int) -> None:
    """绑定 Aime 卡片。

    Args:
        access: 完整 Aime 卡号。
        qq: 要绑定的用户 QQ 号。
    """
    access_code = _normalize_access(access)

    async with get_session() as session:
        aime = await session.get(db.Maime, access_code)
        if aime is not None and aime.user_id is not None:
            if aime.user_id == qq:
                raise AimeAlreadyLinkedSelfError
            raise AimeAlreadyLinkedError

        try:
            await _get_or_create_from_qq(qq=qq, session=session)
        except IntegrityError:
            await session.rollback()

        now = datetime.now(timezone.utc)
        if aime is None:
            session.add(db.Maime(
                access=access_code,
                access4=access_code[-4:],
                user_id=qq,
                create_at=now))
        else:
            result = await session.execute(
                update(db.Maime)
                .where(
                    db.Maime.access == access_code,
                    db.Maime.user_id.is_(None)
                )
                .values(user_id=qq, create_at=now)
                .returning(db.Maime.access)
            )
            if result.scalar_one_or_none() is None:
                await session.rollback()
                if aime := await session.get(db.Maime, access_code):
                    if aime.user_id == qq:
                        raise AimeAlreadyLinkedSelfError
                    raise AimeAlreadyLinkedError
                raise AimeError
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            if aime := await session.get(db.Maime, access_code):
                if aime.user_id == qq:
                    raise AimeAlreadyLinkedSelfError
                raise AimeAlreadyLinkedError
            raise AimeError
            


async def unlink(access: str, *, qq: int) -> None:
    """解绑 Aime 卡片。

    Args:
        access: 要解绑的完整 Aime 卡号。
        qq: 请求解绑的用户 QQ 号。
    """
    access_code = _normalize_access(access)

    async with get_session() as session:
        aime = await session.get(db.Maime, access_code)
        if aime is None:
            raise AimeNotFoundError
        if aime.user_id is None:
            raise AimeNotLinkedError
        if aime.user_id != qq:
            raise AimeNotOwnerError

        result = await session.execute(
            update(db.Maime)
            .where(
                db.Maime.access == access_code,
                db.Maime.user_id == qq
            )
            .values(user_id=None)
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
        if aime is None or aime.user_id is None:
            return None
        qq = aime.user_id
        user = await _get_maiuser(qq=qq, session=session)
        # TODO
        hint = getattr(user, 'hint', None) or _DEFAULT_HINT.format(qq=qq)
        return AimeFoundInfo(
            access=aime.access,
            qq=aime.user_id,
            hint=hint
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
            .where(db.Maime.access4 == access4, db.Maime.user_id.is_not(None))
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
            assert aime.user_id is not None
            qq = aime.user_id
            user = await _get_maiuser(qq=qq, session=session)
            # TODO
            hint = getattr(user, 'hint', None) or _DEFAULT_HINT.format(qq=qq)
            return AimeFoundInfo(
                access=aime.access,
                qq=aime.user_id,
                hint=hint
            )


async def list_for_user(*, qq: int) -> list[AimeInfo]:
    """列出用户绑定的所有 Aime 卡片。

    Args:
        qq: 要查询的用户 QQ 号。
    """
    async with get_session() as session:
        rows = (
            await session.execute(
                select(db.Maime.access, db.Maime.create_at)
                .where(db.Maime.user_id == qq)
                .order_by(db.Maime.create_at, db.Maime.access)
            )
        ).all()
        return [
            AimeInfo(access=access, create_at=create_at)
            for access, create_at in rows
        ]
