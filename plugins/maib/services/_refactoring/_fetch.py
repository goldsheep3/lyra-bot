"""services/fetch.py 定数、版本等 fetch 相关 CRUD 操作"""
from typing import Optional, cast

from sqlalchemy import Table, select, update, bindparam
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from ._tool import execute_func
from .._models import MaiData, MaiChart
from ...utils.enums import SLevelSource


__all__ = [
    # 设置谱面对象定数
    "set_mct_level_batch",
    # 同步曲目列表
    "sync_mdt_list",
]


async def set_mct_level_batch(data: list[dict], source: SLevelSource,
                              *, session: Optional[AsyncSession] = None):
    """批量设置谱面定数"""
    if not data:
        return

    async def _action(session: AsyncSession):
        table = cast(Table, MaiChart.__table__)
        value = getattr(table.c, source.lv_field)

        stmt = (
            update(table)
            .where(table.c.shortid == bindparam("b_shortid"))
            .where(table.c.difficulty == bindparam("b_diff"))
            .values({value: bindparam("b_level")})
            .execution_options(synchronize_session=False)
        )

        await session.execute(
            stmt,
            [
                {
                    "b_shortid": int(d["shortid"]),
                    "b_diff": int(d["difficulty"]),
                    "b_level": float(d["level"]),
                }
                for d in data
            ]
        )

    await execute_func.action(_action, session=session)


async def sync_mdt_list(mdt_list: list[MaiData],
                        *, session: Optional[AsyncSession] = None):
    """高效同步曲目列表：自动处理新增与更新"""
    if not mdt_list:
        return
    async def _action(session: AsyncSession):
        sids = [m.shortid for m in mdt_list]
        existing_map = {
            m.shortid: m for m in
            (await session.execute(
                select(MaiData).where(MaiData.shortid.in_(sids)).options(selectinload(MaiData.charts))
            )).scalars().all()
        }
        for new_mdt in mdt_list:
            existing = existing_map.get(new_mdt.shortid)
            if not existing:
                session.add(new_mdt)
            else:
                for f in ['title', 'bpm', 'artist', 'genre', 'cabinet',
                          'version_jp', 'version_cn', 'provider', 'img_path', 'zip_path',
                          'jp_is_plate_required', 'cn_is_plate_required',
                          'is_utage', 'utage_tag', 'buddy']:
                    setattr(existing, f, getattr(new_mdt, f))
                existing_charts = {c.difficulty: c for c in existing.charts}
                for new_mct in new_mdt.charts:
                    ec = existing_charts.get(new_mct.difficulty)
                    if ec:
                        for f in ['lv_jp', 'lv_cn', 'lv_fit', 'designer', 'inote']:
                            setattr(ec, f, getattr(new_mct, f))
                        ec.notes = new_mct.notes
                    else:
                        existing.charts.append(new_mct)

    await execute_func.action(_action, session=session)
