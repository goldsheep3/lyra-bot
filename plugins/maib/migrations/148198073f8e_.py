"""Backfill record providers and rebuild achievement Rating caches.

Revision ID: 148198073f8e
Revises: cd1009338f05
Create Date: 2026-12-11 22:38:10.134800

"""
import hashlib
from datetime import datetime, timezone

import orjson
import sqlalchemy as sa
from alembic import op

from plugins.maib.utils.calculator import get_ap_bonus_value, get_dxrating


# revision identifiers, used by Alembic.
revision = '148198073f8e'
down_revision = 'cd1009338f05'
branch_labels = None
depends_on = None


_DEFAULT_PROVIDERS = {"JP": "lyrasync-oto", "CN": "diving-fish"}
# Freeze the versions and B50 boundaries for this revision.
_VERSIONS = {"JP": (26, 25), "CN": (2026, 2026)}
_DEFAULT_DATETIME = datetime(1970, 11, 1, tzinfo=timezone.utc)
_SCORE_FIELDS = ("achievement", "dxscore", "combo", "sync")


def _record_updates(connection, records):
    updates = []
    seen = {}
    for row in connection.execute(sa.select(records)).mappings():
        provider = _DEFAULT_PROVIDERS[row["server"]]
        # Legacy V3 used fromtimestamp() for naive dates. Run the migration
        # in the original ingestion timezone when migrating those values.
        payload = {
            "qq": row["user_id"],
            "title": row["title"].strip(),
            "cabinet": row["cabinet"].upper(),
            "difficulty": row["difficulty"],
            "category": row["type"],
            "server": row["server"],
            "provider": provider,
            "achievement": row["achievement"],
            "dxscore": row["dxscore"],
            "combo": row["combo"],
            "sync": row["sync"],
            "play_at": int(row["play_at"].timestamp()),
        }
        record_hash = hashlib.sha256(orjson.dumps(payload, option=orjson.OPT_SORT_KEYS)).hexdigest()
        if record_hash in seen:
            raise ValueError(f"Record hash collision between records {seen[record_hash]} and {row['id']}")
        seen[record_hash] = row["id"]
        updates.append({"row_id": row["id"], "provider": provider, "record_hash": record_hash})
    return updates


def _merge_scores(target, source):
    for field in _SCORE_FIELDS:
        target[field] = max(target[field], source[field])
    target["update_at"] = max(target["update_at"], source["update_at"], key=datetime.timestamp)


def _rebuild_achievements(connection, records, achievements, charts):
    existing = {}
    scores = []
    delete_rows = []
    statement = sa.select(achievements).order_by(
        achievements.c.provider.in_(("", "unknown")),
        achievements.c.id,
    )
    for row in connection.execute(statement).mappings():
        score = dict(row)
        if score["provider"] in ("", "unknown"):
            score["provider"] = _DEFAULT_PROVIDERS[score["server"]]
        # SQL's unique constraint permits independent rows with a NULL QQ.
        if score["qq"] is None:
            scores.append(score)
            continue
        key = (score["qq"], score["chart_id"], score["server"], score["provider"])
        if key in existing:
            _merge_scores(existing[key], score)
            delete_rows.append({"row_id": score["id"]})
        else:
            existing[key] = score
            scores.append(score)

    grouped_records = (
        sa.select(
            records.c.user_id.label("qq"),
            records.c.shortid,
            records.c.difficulty,
            records.c.server,
            records.c.provider,
            charts.c.id.label("chart_id"),
            *(sa.func.max(records.c[field]).label(field) for field in _SCORE_FIELDS),
            sa.func.max(records.c.play_at).label("update_at"),
        )
        .join(charts, sa.and_(
            charts.c.shortid == records.c.shortid,
            charts.c.difficulty == records.c.difficulty,
        ))
        .group_by(
            records.c.user_id, records.c.shortid, records.c.difficulty,
            records.c.server, records.c.provider, charts.c.id,
        )
    )
    for row in connection.execute(grouped_records).mappings():
        key = (row["qq"], row["chart_id"], row["server"], row["provider"])
        if key in existing:
            _merge_scores(existing[key], row)
        else:
            scores.append(dict(row))

    levels = {
        row.id: {"JP": row.lv_jp, "CN": row.lv_cn}
        for row in connection.execute(sa.select(charts.c.id, charts.c.lv_jp, charts.c.lv_cn))
    }
    updates = []
    inserts = []
    for score in scores:
        server = score["server"]
        level = levels.get(score["chart_id"], {}).get(server)
        rating = 0 if level is None else get_dxrating(
            score["achievement"], level, get_ap_bonus_value(_VERSIONS[server][0]), combo=score["combo"],
        )
        score["dxrating_cache"] = rating
        if "id" in score:
            updates.append({
                "row_id": score["id"],
                **{field: score[field] for field in (
                    *_SCORE_FIELDS, "provider", "update_at", "dxrating_cache",
                )},
            })
        else:
            inserts.append(score)
    if delete_rows:
        connection.execute(achievements.delete().where(achievements.c.id == sa.bindparam("row_id")), delete_rows)
    if updates:
        connection.execute(
            achievements.update().where(achievements.c.id == sa.bindparam("row_id")).values(
                {field: sa.bindparam(field) for field in updates[0] if field != "row_id"}
            ),
            updates,
        )
    if inserts:
        connection.execute(achievements.insert(), inserts)


def _rebuild_user_ratings(connection, achievements, charts, songs, users):
    existing = set(connection.execute(sa.select(users.c.qq)).scalars())
    scored_users = set(connection.execute(
        sa.select(achievements.c.qq).where(achievements.c.qq.is_not(None)).distinct()
    ).scalars())
    ratings = {qq: {} for qq in existing | scored_users}
    for server, (version, cut) in _VERSIONS.items():
        prefix = server.lower()
        song_version = songs.c[f"version_{prefix}"]
        statement = (
            sa.select(
                achievements.c.qq, achievements.c.dxrating_cache, achievements.c.update_at,
                songs.c.is_utage, song_version.label("song_version"),
            )
            .select_from(achievements.join(charts, achievements.c.chart_id == charts.c.id)
                         .join(songs, charts.c.shortid == songs.c.shortid))
            .where(
                achievements.c.qq.is_not(None), achievements.c.server == server,
                achievements.c.provider == _DEFAULT_PROVIDERS[server],
            )
            .order_by(
                achievements.c.qq, achievements.c.dxrating_cache.desc(),
                achievements.c.achievement.desc(), achievements.c.id,
            )
        )
        per_user = {}
        for row in connection.execute(statement):
            b35, b15, last = per_user.setdefault(row.qq, ([], [], None))
            if last is None or row.update_at > last:
                per_user[row.qq] = (b35, b15, row.update_at)
            if row.is_utage or row.song_version is None:
                continue
            target, limit = (b35, 35) if row.song_version < cut else (b15, 15)
            if len(target) < limit:
                target.append(row.dxrating_cache)
        for qq, values in ratings.items():
            b35, b15, last = per_user.get(qq, ([], [], None))
            values[f"{prefix}_current_version"] = version
            values[f"{prefix}_update_at"] = last or _DEFAULT_DATETIME
            values[f"{prefix}_dxra_total"] = sum(b35) + sum(b15)
            for name, scores in (("b35", b35), ("b15", b15)):
                values[f"{prefix}_dxra_{name}_total"] = sum(scores)
                values[f"{prefix}_dxra_{name}_max"] = scores[0] if scores else 0
                values[f"{prefix}_dxra_{name}_min"] = scores[-1] if scores else 0

    updates = []
    inserts = []
    for qq, values in ratings.items():
        if qq not in existing:
            inserts.append({"qq": qq, "username": "", "default_server": "CN", **values})
        else:
            updates.append({"user_qq": qq, **values})
    if inserts:
        connection.execute(users.insert(), inserts)
    if updates:
        connection.execute(
            users.update().where(users.c.qq == sa.bindparam("user_qq")).values(
                {field: sa.bindparam(field) for field in updates[0] if field != "user_qq"}
            ),
            updates,
        )


def upgrade() -> None:
    connection = op.get_bind()
    metadata = sa.MetaData()
    records = sa.Table("maib_mairecords", metadata, autoload_with=connection)
    updates = _record_updates(connection, records)

    op.add_column("maib_mairecords", sa.Column("provider", sa.String(16), nullable=True))
    records.append_column(sa.Column("provider", sa.String(16)))
    if updates:
        index_name = op.f("ix_maib_mairecords_record_hash")
        op.drop_index(index_name, table_name=records.name)
        connection.execute(
            records.update().where(records.c.id == sa.bindparam("row_id")).values(
                provider=sa.bindparam("provider"), record_hash=sa.bindparam("record_hash"),
            ),
            updates,
        )
        op.create_index(index_name, records.name, ["record_hash"], unique=True)
    with op.batch_alter_table(records.name) as batch_op:
        batch_op.alter_column("provider", existing_type=sa.String(16), nullable=False)

    achievements = sa.Table("maib_maichartachs", metadata, autoload_with=connection)
    charts = sa.Table("maib_maicharts", metadata, autoload_with=connection)
    songs = sa.Table("maib_maidatas", metadata, autoload_with=connection)
    users = sa.Table("maib_maiusers", metadata, autoload_with=connection)
    _rebuild_achievements(connection, records, achievements, charts)
    _rebuild_user_ratings(connection, achievements, charts, songs, users)


def downgrade() -> None:
    raise NotImplementedError("Restore the pre-migration backup to undo merged achievements and rewritten hashes.")
