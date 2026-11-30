from typing import TypedDict, NamedTuple, Sequence, Literal, Mapping

from ...utils.models import MaiData, Server, SLevelSource
from .._refactoring import _fetch

from sqlalchemy import Table, select, update, bindparam
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession
from nonebot_plugin_datastore import create_session as get_session
from .. import _models as db


_PAYLOAD_MAIDATA_SKIP = {"charts", "_identity"}

# TODO `ChartID` NamedTuple 考虑全局推广
class ChartID(NamedTuple):
    shortid: int
    difficulty: int

class MaiChartDict(TypedDict):
    chartid: ChartID
    lv_jp: float
    designer: str
    inote: str
    note_count_tap: int
    note_count_hold: int
    note_count_slide: int
    note_count_touch: int
    note_count_break: int

class MaiDataDict(TypedDict):
    shortid: int
    title: str
    bpm: int
    artist: str
    genre: int
    cabinet: Literal['SD', 'DX']
    version_jp: int
    provider: str
    zip_path: str
    is_utage: bool
    utage_tag: str
    buddy: bool
    charts: list[MaiChartDict]
    _identity: str

# Payload TypedDict -> ORM Model 预防性检查
_MAIDATA_ORM_COLS = {c.name for c in db.MaiData.__table__.columns}
_EXPECTED_MAIDATA_KEYS = set(MaiDataDict.__annotations__) - _PAYLOAD_MAIDATA_SKIP
assert _EXPECTED_MAIDATA_KEYS <= _MAIDATA_ORM_COLS, (
    f"MaiDataDict 的 key（去掉 skip 后）不是 ORM 列: {_EXPECTED_MAIDATA_KEYS - _MAIDATA_ORM_COLS}"
)
_MAICHART_ORM_COLS = {c.name for c in db.MaiChart.__table__.columns}
_EXPECTED_CHART_KEYS = set(MaiChartDict.__annotations__) - {"chartid"}
assert _EXPECTED_CHART_KEYS <= _MAICHART_ORM_COLS, (
    f"MaiChartDict 的 key（去掉 chartid）不是 ORM 列: {_EXPECTED_CHART_KEYS - _MAICHART_ORM_COLS}"
)


async def sync_song_library_old(songs: Sequence[MaiData]) -> None:
    """
    同步乐曲数据库。

    Args:
        songs: 用于覆盖同步的乐曲 DTO 列表。
    """
    if not songs:
        return

    orm_songs = [db.MaiData.from_utils(song) for song in songs]
    async with get_session() as session:
        await _fetch.sync_mdt_list(orm_songs, session=session)
        await session.commit()

def _payload_to_maidata(payload: MaiDataDict) -> db.MaiData:
    p = payload.copy()
    for key in _PAYLOAD_MAIDATA_SKIP:
        p.pop(key, None)
    img_path = p["zip_path"] + "/bg.png"
    maidata = db.MaiData(**p, img_path=img_path)
    return maidata

def _payload_to_maicharts(payload: MaiChartDict) -> db.MaiChart:
    p = payload.copy()
    chartid = p.pop("chartid")
    assert isinstance(chartid, ChartID)
    shortid, difficulty = chartid
    maichart = db.MaiChart(shortid=shortid, difficulty=difficulty, **p)
    return maichart

async def sync_song_library(songs: Mapping[int, MaiDataDict]) -> None:
    """
    同步乐曲数据库。

    Args:
        songs: 用于覆盖同步的乐曲 DTO Mapping，key 为 shortid。
    """
    # 根据 MaiDataDict 重写 sync_mdt_list 方法。
    if not songs:
        return
    exs_ids = list(songs.keys())

    async with get_session() as session:
        stmt = (
            select(db.MaiData)
            .where(db.MaiData.shortid.in_(exs_ids))
            .options(selectinload(db.MaiData.charts))
        )
        result = (await session.execute(stmt)).scalars().all()
        exs_map: dict[int, db.MaiData] = {m.shortid: m for m in result}

        for shortid, payload in songs.items():
            existing = exs_map.get(shortid)

            # 构造和获取 db.MaiData
            if existing is None:
                maidata = _payload_to_maidata(payload)
                session.add(maidata)
                existing_charts: dict[int, db.MaiChart] = {}
                target = maidata
            else:
                if existing.zip_path != payload["zip_path"]:
                    existing.img_path = payload["zip_path"] + "/bg.png"
                for k, v in payload.items():
                    if k in {"shortid", *_PAYLOAD_MAIDATA_SKIP}:
                        continue
                    setattr(existing, k, v)
                existing_charts = {c.difficulty: c for c in existing.charts}
                target = existing

            # 逐个构造和获取 db.MaiChart
            for chart_payload in payload["charts"]:
                diff = chart_payload["chartid"].difficulty
                exs_chart = existing_charts.get(diff)
                if exs_chart is None:
                    exs_chart = _payload_to_maicharts(chart_payload)
                    target.charts.append(exs_chart)
                    existing_charts[diff] = exs_chart
                else:
                    for ck, cv in chart_payload.items():
                        if ck == "chartid":
                            continue
                        setattr(exs_chart, ck, cv)
        await session.commit()
            


class LevelUpdate(TypedDict):
    chartid: ChartID
    level: float

class VersionUpdate(TypedDict):
    shortid: int
    version: int


async def _apply_versions(updates: Sequence[VersionUpdate], server: Server, session: AsyncSession) -> None:
    if not updates:
        return

    table = db.MaiData.__table__
    assert isinstance(table, Table)
    value = table.c[server.version_field]
    
    stmt = (
        update(table)
        .where(table.c.shortid == bindparam("b_shortid"))
        .values({value: bindparam("b_version")})
        .execution_options(synchronize_session=False)
    )
    
    params = [
        {
            "b_shortid": u["shortid"],
            "b_version": u["version"],
        }
        for u in updates
    ]
    await session.execute(stmt, params)

async def _apply_levels(updates: Sequence[LevelUpdate], source: SLevelSource, session: AsyncSession) -> None:
    if not updates:
        return

    table = db.MaiChart.__table__
    assert isinstance(table, Table)
    value = table.c[source.lv_field]

    stmt = (
        update(table)
        .where(table.c.shortid == bindparam("b_shortid"))
        .where(table.c.difficulty == bindparam("b_diff"))
        .values({value: bindparam("b_level")})
        .execution_options(synchronize_session=False)
    )

    params = [
        {
            "b_shortid": u["chartid"].shortid,
            "b_diff": u["chartid"].difficulty,
            "b_level": u["level"],
        }
        for u in updates
    ]
    await session.execute(stmt, params)


async def apply_cn_metadata(version_updates: Sequence[VersionUpdate], level_updates: Sequence[LevelUpdate]) -> None:
    """应用国服版本和定数更新。

    Args:
        version_updates: 国服版本更新。
        level_updates: 含谱面标识及定数的国服定数更新。
    """
    if (not version_updates) and (not level_updates):
        return

    from .._refactoring._refresh import rfs_dxra_batch
    async with get_session() as session:
        if version_updates:
            await _apply_versions(version_updates, Server.CN, session=session)
        if level_updates:
            await _apply_levels(level_updates, SLevelSource.CN, session=session)
            # version 变更也可能影响，但这个函数只能 chart_id 筛选，TODO
            await rfs_dxra_batch(
                server=Server.CN,
                chart_keys=[u["chartid"] for u in level_updates],
                session=session,
            )
        await session.commit()


async def apply_fit_levels(data: list[dict]) -> None:
    """应用拟合定数更新。

    Args:
        data: 拟合定数数据列表。
    """
    return await _fetch.set_mct_level_batch(data=data, source=SLevelSource.FIT)


async def has_song_library() -> bool:
    """检查乐曲数据库是否存在数据。"""
    async with get_session() as session:
        shortid = await session.scalar(select(db.MaiData.shortid).limit(1))
    return shortid is not None
