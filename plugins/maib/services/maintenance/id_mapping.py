from typing import Sequence, NamedTuple

from sqlalchemy import select
from nonebot_plugin_datastore import create_session as get_session

from .. import _models as db
from .._refactoring import _id_remapper as _idmap


class IDMapping(NamedTuple):
    original_id: int
    mapped_id: int


async def get_pending_mappings() -> Sequence[IDMapping]:
    """返回所有待处理的 shortid 映射。"""
    async with get_session() as session:
        stmt = select(db.MaiIDMap.original_id, db.MaiIDMap.mapped_id).where(
            db.MaiIDMap.mapped_id.is_not(None)
        )
        rows = (await session.execute(stmt)).all()
        return [IDMapping(original_id, mapped_id) for original_id, mapped_id in rows]


async def resolve_mapping(original_id: int, mapped_id: int):
    """执行一条 shortid 映射迁移。

    Args:
        original_id: 待迁移的原始 shortid。
        mapped_id: 原始 shortid 应映射到的目标 shortid。
    """
    return await _idmap.resolve_id_mapping(original_id, mapped_id)
