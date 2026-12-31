# type: ignore
"""Offline regression checks. Run with python devtools/check_maib_provider.py."""

import asyncio
import sys
from importlib import import_module
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


def check_migration(conn):
    migration = import_module("offline_maib.migrations.68be52ad71c9_")
    conn.exec_driver_sql("CREATE TABLE maib_maiusers (aid INTEGER PRIMARY KEY)")
    conn.exec_driver_sql("INSERT INTO maib_maiusers VALUES (1)")
    with Operations.context(MigrationContext.configure(conn)):
        migration.upgrade()
        conn.exec_driver_sql("INSERT INTO maib_maiusers (aid) VALUES (2)")
        assert conn.exec_driver_sql("SELECT * FROM maib_maiusers ORDER BY aid").all() == [
            (1, "lyrasync-oto", "diving-fish"), (2, "lyrasync-oto", "diving-fish")
        ]
        migration.downgrade()
        assert conn.exec_driver_sql("SELECT * FROM maib_maiusers ORDER BY aid").all() == [(1,), (2,)]
    conn.exec_driver_sql("DROP TABLE maib_maiusers")


async def check(sessions):
    from offline_maib.services import _models as db, achievement, b50, catalog, query, user
    from offline_maib.utils.enums import Server, ServerScope, SLevelSource
    from offline_maib.utils.models import MaiChartAch

    cn, jp = Server.CN, Server.JP
    async with sessions.begin() as session:
        session.add(db.MaiData(shortid=1, title="sample", bpm=120, genre=1, cabinet="SD",
                               version_jp=1, version_cn=1, cover_path="",
                               charts=[db.MaiChart(difficulty=2, lv_jp=12, lv_cn=12)]))
        for aid, server, source, rating in (
            (1, jp, "lyrasync-oto", 100), (1, cn, "diving-fish", 110),
            (1, cn, "lxns", 120), (2, cn, "diving-fish", 130),
        ):
            session.add(db.MaiChartAch(aid=aid, shortid=1, difficulty=2, server=server,
                                       provider=source, achievement=900000 + rating, dxrating_cache=rating))

    async with sessions.begin() as session:
        session.add(db.MaiAlias(shortid=1, name="demo", provider="user", create_by=1))
        session.add(db.MaiData(shortid=2, title="sample extra", bpm=120, genre=1, cabinet="SD",
                               version_jp=1, version_cn=1, cover_path=""))
    # Smart search must try exact title/alias matches before applying the fuzzy limit.
    assert [s.shortid for s in await catalog.search_maidata("SAMPLE")] == [1]
    assert [s.shortid for s in await catalog.search_maidata("demo", mode="name")] == [1]
    assert not await catalog.search_maidata("demo", mode="title")
    assert [s.shortid for s in await catalog.search_maidata("ext")] == [2]
    assert not await catalog.search_maidata("absent")
    try:
        await catalog.search_maidata("sample", mode="blur")
    except catalog.BlurSearchTooManyResultsError:
        pass
    else:
        raise AssertionError("Fuzzy result limit was ignored")

    assert await user.list_providers(aid=1) == {cn: ["diving-fish", "lxns"], jp: ["lyrasync-oto"]}
    assert await user.list_providers(aid=2) == {cn: ["diving-fish"], jp: ["lyrasync-oto"]}
    assert await user.get_default_provider(aid=1, server=cn) == "diving-fish"
    async with sessions() as session:
        assert await session.get(db.MaiUser, 1) is None
    assert (await b50.get_b50(aid=1, server=jp)).dxrating["total"] == 100
    changed = await user.set_default_provider(aid=1, server=cn, provider="lxns")
    assert changed.cn_dxra_data["total"] == 120 and changed.jp_dxra_data["total"] == 100
    assert (await b50.get_b50(aid=1, server=cn)).provider == "lxns"
    assert (await b50.get_b50(aid=1, server=cn, provider="diving-fish")).dxrating["total"] == 110
    assert (await b50.get_b50(aid=1, server=cn, cut_version=0)).b15
    song = await catalog.get_maidata(1, aid=1, scope=ServerScope.ALL)
    assert song.get_chart(2).get_ach(jp).provider == "lyrasync-oto"
    assert song.get_chart(2).get_ach(cn).provider == "lxns"
    other = await catalog.get_maidata(1, aid=2)
    assert other.get_chart(2).get_ach(cn).achievement == 900130
    charts = await query.get_chart_by_level(12, SLevelSource.JP, aid=1, scope=ServerScope.ALL)
    assert charts[0].dxrating == 120
    assert not await query.get_chart_by_achievement_range(900110, 900110, cn, aid=1)
    assert len(await query.get_chart_by_achievement_range(900110, 900110, cn, aid=1, provider="diving-fish")) == 1

    await achievement.update_achievements(
        aid=1, server=cn, provider="diving-fish",
        achs=[MaiChartAch(aid=1, shortid=1, difficulty=2, server=cn, provider="diving-fish", achievement=990000)],
    )
    merged = await query.get_merged_b50(aid=1, server=cn, providers=["lxns", "diving-fish"])
    assert len(merged.b35) == 1 and merged.dxrating["total"] > 120
    assert merged.b35[0].maidata.get_chart(2).get_ach(cn).provider == "diving-fish"
    current = await user.get_or_create(aid=1)
    assert current.cn_dxra_data == changed.cn_dxra_data
    assert (await b50.get_b50(aid=1, server=cn)).dxrating["total"] == 120
    with patch.object(user, "refresh_locked_cache", side_effect=RuntimeError("injected")):
        try:
            await user.set_default_provider(aid=1, server=cn, provider="empty")
        except RuntimeError as exc:
            assert str(exc) == "injected"
        else:
            raise AssertionError("refresh was skipped")
    assert await user.get_default_provider(aid=1, server=cn) == "lxns"
    empty = await user.set_default_provider(aid=1, server=cn, provider="empty")
    assert empty.cn_dxra_data["total"] == 0 and empty.jp_dxra_data["total"] == 100
    unplayed = await catalog.get_maidata(1, aid=1, scope=ServerScope.ALL)
    chart = unplayed.get_chart(2)
    assert chart.get_ach(cn) is None and chart.get_ach(jp) is not None
    assert chart.get_dxrating(cn) == 0
    assert not (await b50.get_b50(aid=1, server=cn)).b35
    restored = await user.set_default_provider(aid=1, server=cn, provider="diving-fish")
    assert restored.cn_dxra_data["total"] > 120
    await user.set_default_provider(aid=1, server=jp, provider="empty")
    raw = {"title": "sample", "diff": "BASIC", "achievement": 99, "play_time": 1700000000}
    for _ in range(2):
        report = await achievement.ingest_records([{**raw, "provider": "empty"}], aid=1)
        assert report.provider == "lyrasync-oto"
    assert (await user.get_or_create(aid=1)).jp_dxra_data["total"] == 0
    try:
        await achievement.ingest_records([{**raw, "server": "CN"}], aid=1)
    except ValueError as exc:
        assert "JP only" in str(exc)
    else:
        raise AssertionError("CN upload accepted")
    async with sessions() as session:
        assert (await session.scalars(sa.select(db.MaiRecord.provider).where(db.MaiRecord.server == jp))).all() == [
            "lyrasync-oto"
        ]
        assert await session.scalar(sa.select(db.MaiChartAch.achievement).where(
            db.MaiChartAch.server == jp, db.MaiChartAch.aid == 1,
        )) == 990000
    async with sessions() as session:
        assert await session.scalar(sa.select(sa.func.count()).select_from(db.MaiChartAch)) == 4

    # A persisted zero must stay distinguishable from an absent score.
    await achievement.update_achievements(
        aid=1, server=cn, provider="empty",
        achs=[MaiChartAch(aid=1, shortid=1, difficulty=2, server=cn, provider="empty", achievement=0)],
    )
    zero_song = await catalog.get_maidata(1, aid=1, scope=ServerScope.ALL, provider="empty")
    zero_chart = zero_song.get_chart(2)
    zero_score = zero_chart.get_ach(cn)
    assert zero_score is not None and zero_score.achievement == 0
    assert zero_chart.get_ach(jp) is None and zero_chart.get_dxrating(cn) == 0
    board = await b50.get_b50(aid=1, server=cn, provider="empty")
    assert len(board.b35) == 1 and board.dxrating["total"] == 0
    assert len(await query.get_chart_by_achievement_range(0, 0, cn, aid=1, provider="empty")) == 1
    check_score_images(unplayed, zero_song, cn)


def check_score_images(unplayed, zero_song, server):
    from offline_maib.image_gen._components import AchievementBadge, ChartBoxBadge, MiniBoxBadge
    from offline_maib.image_gen.style import get_dxscore_style
    from offline_maib.utils.enums import Server

    assert get_dxscore_style(None, 300).content == "--/300"
    assert get_dxscore_style(0, 300).content == "0/300"
    assert AchievementBadge.achievement(None, 2).tobytes() != AchievementBadge.achievement(0, 2).tobytes()

    def render(song):
        chart = song.get_chart(2)
        return (
            ChartBoxBadge.box(chart, song.cabinet, server, plus=False).tobytes(),
            MiniBoxBadge.box(song, 2, server).tobytes(),
        )

    missing = render(unplayed)
    zero = render(zero_song)
    assert all(a != b for a, b in zip(missing, zero, strict=True))
    # Missing CN levels must not cause the JP score to appear on a CN card.
    chart = unplayed.get_chart(2)
    chart.lv_cn = None
    before = render(unplayed)
    jp_score = chart.get_ach(Server.JP)
    assert jp_score is not None
    jp_score.achievement = 1_005_000
    assert render(unplayed) == before


async def main():
    root = Path(__file__).resolve().parents[1] / "plugins" / "maib"
    engine = create_async_engine("sqlite+aiosqlite://")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    # Skip plugin registration and replace only the bot's storage adapters.
    package = ModuleType("offline_maib")
    package.__path__ = [str(root)]
    package.config = SimpleNamespace(CHART_DATA_DIR=None, MAX_BLUR_SEARCH_RESULTS=1)
    services = ModuleType("offline_maib.services")
    services.__path__ = [str(root / "services")]
    sys.modules.update({
        package.__name__: package, services.__name__: services,
        "nonebot_plugin_datastore": SimpleNamespace(create_session=sessions, get_plugin_data=lambda: SimpleNamespace(Model=Base)),
        "nonebot_plugin_localstore": SimpleNamespace(get_plugin_data_dir=lambda: root),
    })
    try:
        import_module("offline_maib.services._models")
        async with engine.begin() as conn:
            await conn.run_sync(check_migration)
            await conn.run_sync(Base.metadata.create_all)
        await check(sessions)
        print("Provider checks passed")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
