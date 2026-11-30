from typing import Literal

from sqlalchemy import update
from nonebot_plugin_datastore import create_session as get_session

from . import _models as db

async def update_telegram_file_id(shortid: int, tg_file_id: str, endname: Literal["adx", "zip"] = "adx") -> None:
    """更新乐曲谱面包的 Telegram 文件缓存。

    Args:
        shortid: 乐曲 shortid。
        tg_file_id: Telegram 返回的文件 ID。
        endname: 谱面包扩展名类型。
    """
    async with get_session() as session:
        stmt = (
            update(db.MaiData)
            .where(db.MaiData.shortid == shortid)
        )
        if endname == "adx":
            stmt = stmt.values(_tg_adx_id_cache=tg_file_id)
        elif endname == "zip":
            stmt = stmt.values(_tg_zip_id_cache=tg_file_id)
        else:
            raise ValueError(f"Invalid endname: {endname}")
        await session.execute(stmt)
        await session.commit()
