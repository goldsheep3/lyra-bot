from typing import Sequence, NamedTuple

from nonebot import logger

from sqlalchemy import select, delete, update
from sqlalchemy.orm import selectinload
from nonebot_plugin_datastore import create_session as get_session

from .. import _models as db
from .._refresh import _refresh_user_charts_dxrating
from ...utils.models import ChartID, Server


class IDMapping(NamedTuple):
    original_id: int
    mapped_id: int

def _max(a, b):
    if a is None: return b
    if b is None: return a
    return max(a, b)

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
    if original_id == mapped_id:
        logger.warning(f"ShortID {original_id} mapping to itself, skipped.")
        return
    
    async with get_session() as session:
        select_original_stmt = (
            select(db.MaiData)
            .options(
                selectinload(db.MaiData.charts)
                .selectinload(db.MaiChart.achs),
                selectinload(db.MaiData.aliases),
            )
            .where(db.MaiData.shortid == original_id)
        )
        result = await session.execute(select_original_stmt)
        source = result.scalar_one_or_none()
        if not source:
            await session.execute(
                delete(db.MaiIDMap)
                .where(db.MaiIDMap.original_id == original_id)
            )
            await session.commit()
            logger.info(f"ShortID {original_id} not found, mapping removed.")
            return

        select_target_stmt = (
            select(db.MaiData)
            .options(
                selectinload(db.MaiData.charts)
                .selectinload(db.MaiChart.achs),
                selectinload(db.MaiData.aliases),
            )
            .where(db.MaiData.shortid == mapped_id)
        )
        result = await session.execute(select_target_stmt)
        target = result.scalar_one_or_none()
        target_charts = {tc.difficulty: tc for tc in target.charts} if target else {}

        # MaiData
        if not target:
            target = db.MaiData(shortid=mapped_id)
            session.add(target)
            target.title=source.title
            target.bpm=source.bpm
            target.artist=source.artist
            target.genre=source.genre
            target.cabinet=source.cabinet
            target.version_jp=source.version_jp
            target.version_cn=source.version_cn
            target.provider=source.provider
            target.audio_path=source.audio_path
            target.cover_path=source.cover_path
            target.pv_path=source.pv_path
            target._raw_simai=source._raw_simai
            target.zip_path=source.zip_path
            target.is_utage=source.is_utage
            target.utage_tag=source.utage_tag
            target.buddy=source.buddy
            # tg 文件缓存，不影响谱面文件，依旧可用
            target._tg_adx_id_cache=source._tg_adx_id_cache
            target._tg_zip_id_cache=source._tg_zip_id_cache
            await session.flush()

        for salias in source.aliases:
            # MaiAlias
            result = await session.execute(
                select(db.MaiAlias)
                .where(
                    db.MaiAlias.shortid == mapped_id,
                    db.MaiAlias.name == salias.name
                )
            )
            talias = result.scalar_one_or_none()
            if not talias:
                talias = db.MaiAlias(
                    shortid=mapped_id,
                    name=salias.name,
                    create_by=salias.create_by,
                    provider=salias.provider,
                    create_at=salias.create_at
                )
                session.add(talias)
            # else: 本身是重复的，后面会直接删掉

        affected: dict[tuple[int, Server], set[ChartID]] = {}
        for schart in source.charts:
            # MaiChart
            difficulty = schart.difficulty
            if difficulty in target_charts:
                tchart = target_charts[difficulty]
            else:
                tchart = db.MaiChart(shortid=mapped_id, difficulty=difficulty, achs=[])
                session.add(tchart)
                tchart.lv_jp = schart.lv_jp
                tchart.lv_cn = schart.lv_cn
                tchart.lv_fit = schart.lv_fit
                tchart.designer = schart.designer
                tchart.inote = schart.inote
                tchart.note_count_tap = schart.note_count_tap
                tchart.note_count_hold = schart.note_count_hold
                tchart.note_count_slide = schart.note_count_slide
                tchart.note_count_touch = schart.note_count_touch
                tchart.note_count_break = schart.note_count_break
            target_charts[difficulty] = tchart

            for sach in schart.achs:
                affected.setdefault((sach.aid, Server.parse(sach.server)), set()).add(ChartID(mapped_id, difficulty))
                t_ach = next(
                    (ach for ach in tchart.achs
                    if ach.aid == sach.aid and ach.server == sach.server and sach.provider == ach.provider),
                    None
                )
                if not t_ach:
                    t_ach = db.MaiChartAch(
                        shortid=mapped_id,
                        difficulty=sach.difficulty,
                        server=sach.server,
                        provider=sach.provider,
                        aid=sach.aid,
                        achievement=sach.achievement,
                        dxscore=sach.dxscore,
                        combo=sach.combo,
                        sync=sach.sync,
                        update_at=sach.update_at,
                        dxrating_cache=sach.dxrating_cache,
                    )
                    tchart.achs.append(t_ach)
                else:
                    t_ach.achievement = _max(t_ach.achievement, sach.achievement)
                    t_ach.dxscore = _max(t_ach.dxscore, sach.dxscore)
                    t_ach.combo = _max(t_ach.combo, sach.combo)
                    t_ach.sync = _max(t_ach.sync, sach.sync)
                    t_ach.dxrating_cache = _max(t_ach.dxrating_cache, sach.dxrating_cache)
                    if sach.update_at and (not t_ach.update_at or sach.update_at > t_ach.update_at):
                        t_ach.update_at = sach.update_at

        await session.execute(
            update(db.MaiRecord).where(db.MaiRecord.shortid == original_id).values(shortid=mapped_id)
        )
        # 删除原始数据
        for schart in list(source.charts):
            for sach in list(schart.achs):
                await session.delete(sach)
            await session.delete(schart)
        for salias in list(source.aliases):
            await session.delete(salias)
        await session.delete(source)
        await session.flush()
        for (aid, server), chartids in affected.items():
            await _refresh_user_charts_dxrating(aid=aid, server=server, chartids=chartids, session=session)
        # 删除映射记录
        await session.execute(
            delete(db.MaiIDMap)
            .where(db.MaiIDMap.original_id == original_id)
        )
        await session.commit()
