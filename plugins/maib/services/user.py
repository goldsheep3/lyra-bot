"""TO AID READY!"""
from typing import Optional
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session

from ..utils.models import MaiUser
from ..utils.constants import DEFAULT_DATETIME
from .. import network
from . import _models as db

async def _get_maiuser(*, qq: int, session: AsyncSession) -> Optional[db.MaiUser]:
    stmt = select(db.MaiUser).where(db.MaiUser.qq == qq)
    result = await session.execute(stmt)
    db_maiuser = result.scalar_one_or_none()
    if db_maiuser is not None:
        return db_maiuser
    return None

def _create_maiuser(*, qq: int, session: AsyncSession) -> db.MaiUser:
    db_maiuser = db.MaiUser(qq=qq)
    session.add(db_maiuser)
    return db_maiuser

async def _create_maiuser_with_username(*, qq: int, session: AsyncSession) -> db.MaiUser:
    maiuser = _create_maiuser(qq=qq, session=session)
    diving_fish_data = await network.DivingFish.dev_player_records(qq=qq)
    username = diving_fish_data.get("nickname", "maimai") if isinstance(diving_fish_data, dict) else "maimai"
    maiuser.username = username
    return maiuser

async def _get_or_create_from_qq(*, qq: int, session: AsyncSession) -> db.MaiUser:
    """获取或创建用户。创建新用户会进行提交"""
    maiuser = await _get_maiuser(qq=qq, session=session)
    if not maiuser:
        maiuser = await _create_maiuser_with_username(qq=qq, session=session)
        await session.commit()
        await session.refresh(maiuser)
    return maiuser

async def get_or_create_from_qq(*, qq: int) -> MaiUser:
    """获取或创建 QQ 用户。

    Args:
        qq: 用户 QQ 号。
    """
    async with get_session() as session:
        maiuser = await _get_or_create_from_qq(qq=qq, session=session)
    return maiuser.to_utils()


async def get_diving_fish_check_at(*, qq: int) -> datetime:
    async with get_session() as session:
        checked_at = await session.scalar(select(db.MaiUser.diving_check_at).where(db.MaiUser.qq == qq))
    if checked_at is None:
        return DEFAULT_DATETIME
    return checked_at.astimezone(timezone.utc) if checked_at.tzinfo else checked_at.replace(tzinfo=timezone.utc)


async def _get_qq_from_tg(*, tg_id: int, session: AsyncSession) -> Optional[int]:
    stmt = select(db.MaiUser).where(db.MaiUser.tg == tg_id)
    result = await session.execute(stmt)
    db_maiuser = result.scalar_one_or_none()
    if db_maiuser is not None:
        return db_maiuser.qq
    return None


async def get_qq_from_telegram(*, tg_id: int) -> Optional[int]:
    """查询 Telegram 绑定的 QQ。

    Args:
        telegram_id: Telegram 用户 ID。
    """
    async with get_session() as session:
        qq = await _get_qq_from_tg(tg_id=tg_id, session=session)
    return qq

async def get_or_create_from_telegram(*, tg_id: int) -> MaiUser:
    """获取或创建 Telegram 用户。

    Args:
        telegram_id: Telegram 用户 ID。
    """
    async with get_session() as session:
        qq = await _get_qq_from_tg(tg_id=tg_id, session=session)
        if qq is None:
            raise ValueError("Telegram ID not linked to any QQ account")
        maiuser = await _get_or_create_from_qq(qq=qq, session=session)
    return maiuser.to_utils()


