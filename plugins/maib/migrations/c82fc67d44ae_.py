"""Move maib ownership to frozen locales roots. Run offline with writers stopped."""

import os
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo

import orjson
import sqlalchemy as sa
from alembic import op

revision = "c82fc67d44ae"
down_revision = "835a2b88c9d1"
branch_labels = None
depends_on = None

USER, ACH, RECORD, SYNC, LXNS, CARD, ALIAS = (
    "maib_maiusers",
    "maib_maichartachs",
    "maib_mairecords",
    "maib_maisync",
    "maib_mailxns",
    "maib_maimes",
    "maib_maialiases",
)
TABLES = (USER, ACH, RECORD, SYNC, LXNS, CARD, ALIAS)


def _require(ok, message):
    if not ok:
        raise RuntimeError(f"AID migration stopped: {message}")


def _ownership_digest(conn):
    """Bind the report to individual owners, even if per-user totals stay constant."""
    digest = sha256()
    for name, fields in (
        (USER, "qq,tg"),
        (ACH, "id,qq,shortid,difficulty,server,provider"),
        (RECORD, "id,qq,shortid"),
        (SYNC, "id,qq"),
        (LXNS, "qq"),
        (CARD, "access,qq"),
        (ALIAS, "id,create_qq,create_by,shortid,name"),
        ("locales_platform_binding", "id,platform,user_id,created_aid,aid"),
    ):
        digest.update(name.encode())
        sql = f"SELECT {fields} FROM {name} ORDER BY 1"
        # asyncpg streaming portals keep tables busy until transaction end, blocking ALTER TABLE.
        for row in conn.exec_driver_sql(sql):
            digest.update(orjson.dumps(tuple(row)))
    return digest.hexdigest()


def _snapshot(conn, totals):
    if not any(totals.values()):
        return {}, "", UTC
    directory = Path(os.environ["MAIB_AID_PREFLIGHT"])
    summary = orjson.loads((directory / "summary.json").read_bytes())
    mapping = orjson.loads((directory / "mapping.json").read_bytes())
    client = os.environ["DIVING_FISH_CLIENT_ID"].strip()
    _require(summary["ready"] and not summary["blockers"], "preflight blocked")
    _require(
        summary["heads"]["maib"] == [down_revision] and summary["dialect"] == conn.dialect.name,
        "preflight baseline mismatch",
    )
    _require(
        client and sha256(client.encode()).hexdigest()[:16] == summary["client_fingerprint"],
        "migration client changed",
    )
    accounts = set(conn.exec_driver_sql("SELECT aid FROM locales_user_account").scalars())
    bindings = {
        (p, uid): (root, current)
        for p, uid, root, current in conn.exec_driver_sql(
            "SELECT platform, user_id, created_aid, aid FROM locales_platform_binding"
        )
    }
    roots = {}
    for item in mapping:
        qq, root, current = item["qq"], item["created_aid"], item["current_aid"]
        _require(
            qq > 0
            and root in accounts
            and current in accounts
            and qq not in roots
            and bindings.get(("onebot v11", str(qq))) == (root, current),
            "QQ binding changed",
        )
        roots[qq] = root
    _require(len(set(roots.values())) == len(roots), "shared root")
    seen = set()
    for table in TABLES:
        field = "create_qq" if table == ALIAS else "qq"
        counts = {
            qq: count
            for qq, count in conn.exec_driver_sql(
                f"SELECT {field}, count(*) FROM {table} WHERE {field} > 0 GROUP BY {field}"
            )
        }
        expected = {
            m["qq"]: m["affected_rows_by_table"][table]
            for m in mapping
            if table in m["affected_rows_by_table"]
        }
        _require(
            totals[table] == summary["tables"][table]["total"] and counts == expected,
            f"{table} ownership changed",
        )
        seen.update(counts)
    _require(seen == roots.keys(), "unexpected mapping")
    for qq, tg in conn.exec_driver_sql(f"SELECT qq, tg FROM {USER} WHERE tg IS NOT NULL"):
        target = bindings.get(("telegram", str(tg)))
        _require(
            target
            and target[0] in accounts
            and target[1] == roots[qq]
            and target[1] == bindings["onebot v11", str(qq)][1],
            "Telegram binding changed",
        )
    _require(summary["ownership_digest"] == _ownership_digest(conn), "ownership snapshot changed")
    return roots, client, ZoneInfo(summary["naive_timezone"])


def _profiles(conn, roots, client):
    columns = {c["name"] for c in sa.inspect(conn).get_columns(USER)}
    if "diving_fish_ref" not in columns:
        op.add_column(USER, sa.Column("diving_fish_ref", sa.CHAR(64)))
    existing = {qq: ref for qq, ref in conn.exec_driver_sql(f"SELECT qq, diving_fish_ref FROM {USER}")}
    _require(existing.keys() <= roots.keys(), "unmapped profile")
    missing = roots.keys() - existing.keys()
    if missing:
        users = sa.Table(USER, sa.MetaData(), autoload_with=conn)
        defaults: dict[str, int | str | datetime] = {
            name: 0 for name in columns if "_dxra_" in name or name.endswith("_current_version")
        }
        defaults.update(username="", default_server="CN")
        for name in ("jp_update_at", "cn_update_at", "diving_check_at"):
            defaults[name] = datetime(1970, 11, 1, tzinfo=UTC)
        conn.execute(users.insert(), [dict(defaults, qq=qq) for qq in missing])
    expected = {roots[q]: sha256(f"{client}:{q}".encode()).hexdigest() for q in roots}
    updates = [{"q": q, "ref": expected[aid]} for q, aid in roots.items() if existing.get(q) is None]
    if updates:
        conn.execute(
            sa.text(f"UPDATE {USER} SET diving_fish_ref=:ref WHERE qq=:q AND diving_fish_ref IS NULL"),
            updates,
        )
    return expected


def _rehash(conn, zone):
    op.add_column(RECORD, sa.Column("aid_hash", sa.String(64)))
    op.create_index("ix_maib_aid_staged_hash", RECORD, ["aid_hash"], unique=True)
    records = sa.Table(RECORD, sa.MetaData(), autoload_with=conn)
    last = None
    while True:
        stmt = sa.select(records).order_by(records.c.id).limit(1000)
        if last is not None:
            stmt = stmt.where(records.c.id > last)
        rows = conn.execute(stmt).mappings().all()
        if not rows:
            break
        updates = []
        for row in rows:
            when = row["play_at"]
            if isinstance(when, str):
                when = datetime.fromisoformat(when)
            if when.tzinfo is None:
                when = when.replace(tzinfo=zone)
            payload = {
                k: row[k]
                for k in ("difficulty", "category", "server", "achievement", "dxscore", "combo", "sync")
            }
            payload.update(
                title=row["title"].strip(),
                cabinet=row["cabinet"].upper(),
                provider=row["provider"].strip(),
                play_at=int(when.timestamp()),
            )
            old = orjson.dumps({**payload, "qq": row["qq"]}, option=orjson.OPT_SORT_KEYS)
            _require(sha256(old).hexdigest() == row["hash"], f"old hash mismatch at record {row['id']}")
            new = orjson.dumps({**payload, "aid": row["aid"]}, option=orjson.OPT_SORT_KEYS)
            updates.append({"row_id": row["id"], "digest": sha256(new).hexdigest()})
        conn.execute(sa.text(f"UPDATE {RECORD} SET aid_hash=:digest WHERE id=:row_id"), updates)
        last = rows[-1]["id"]


def _stage(conn, roots):
    # Separate columns avoid collisions when a QQ happens to equal another user's AID.
    lookup = sa.Table(
        "_maib_aid_roots",
        sa.MetaData(),
        sa.Column("qq", sa.BigInteger, primary_key=True, autoincrement=False),
        sa.Column("aid", sa.Integer, nullable=False, unique=True),
        prefixes=["TEMPORARY"],
    )
    lookup.create(conn)
    if roots:
        conn.execute(lookup.insert(), [{"qq": q, "aid": a} for q, a in roots.items()])
    for table in TABLES[:-1]:
        op.add_column(table, sa.Column("aid", sa.Integer(), comment="用户 AID"))
        conn.exec_driver_sql(
            f"UPDATE {table} SET aid=(SELECT r.aid FROM _maib_aid_roots r WHERE r.qq={table}.qq)"
        )
        where = "aid IS NULL" if table != CARD else "qq IS NOT NULL AND aid IS NULL"
        _require(
            not conn.exec_driver_sql(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1").first(),
            f"invalid owner in {table}",
        )
    op.add_column(ALIAS, sa.Column("provider", sa.String(16), comment="别名来源"))
    conn.exec_driver_sql(f"""
        UPDATE {ALIAS} SET provider = CASE WHEN create_qq > 0 THEN 'user'
            WHEN create_qq = -101 THEN 'yuzuchan' WHEN create_qq = -102 THEN 'lxns' ELSE 'unknown' END,
            create_by = coalesce(create_by, (SELECT aid FROM _maib_aid_roots WHERE qq=create_qq))
    """)
    _require(
        not conn.exec_driver_sql(f"""
        SELECT 1 FROM {ALIAS} a LEFT JOIN _maib_aid_roots r ON a.create_qq=r.qq
        WHERE (a.provider='user' AND (r.aid IS NULL OR a.create_by IS NULL OR a.create_by<>r.aid))
           OR (a.provider<>'user' AND a.create_by IS NOT NULL) LIMIT 1
    """).first(),
        "alias author conflict",
    )
    lookup.drop(conn)


def _finish(conn):
    for table in TABLES[:-1]:
        with op.batch_alter_table(table) as batch:
            if table in (USER, LXNS):
                batch.drop_constraint(op.f(f"pk_{table}"), type_="primary")
            if table == USER:
                batch.drop_index(op.f("ix_maib_maiusers_tg"))
                batch.drop_column("tg")
                batch.drop_column("diving_fish_sub")
                unique = sa.inspect(conn).get_unique_constraints(USER)
                if not any(u["column_names"] == ["diving_fish_ref"] for u in unique):
                    batch.create_unique_constraint(
                        op.f("uq_maib_maiusers_diving_fish_ref"), ["diving_fish_ref"]
                    )
            if table == ACH:
                batch.drop_constraint(op.f("uq_maib_maichartachs_shortid"), type_="unique")
            if table in (RECORD, SYNC, CARD):
                batch.drop_index(op.f(f"ix_{table}_qq"))
            if table == RECORD:
                batch.drop_index(op.f("ix_maib_mairecords_hash"))
                batch.drop_index(op.f("ix_maib_aid_staged_hash"))
                batch.drop_column("hash")
                batch.alter_column(
                    "aid_hash", new_column_name="hash", existing_type=sa.String(64), nullable=False
                )
            if table != CARD:
                batch.alter_column("aid", existing_type=sa.Integer(), nullable=False)
            batch.drop_column("qq")
            if table in (USER, LXNS):
                batch.create_primary_key(op.f(f"pk_{table}"), ["aid"])
            if table == ACH:
                batch.create_unique_constraint(
                    op.f("uq_maib_maichartachs_shortid"),
                    ["shortid", "difficulty", "aid", "server", "provider"],
                )
        if table in (RECORD, SYNC, CARD):
            op.create_index(op.f(f"ix_{table}_aid"), table, ["aid"], unique=table == SYNC)
    op.create_index(op.f("ix_maib_mairecords_hash"), RECORD, ["hash"], unique=True)
    with op.batch_alter_table(ALIAS) as batch:
        batch.alter_column("provider", existing_type=sa.String(16), nullable=False)
        batch.drop_column("create_qq")


def upgrade():
    conn = op.get_bind()
    if conn.dialect.name == "postgresql":
        conn.exec_driver_sql("SET LOCAL lock_timeout = '10s'")
        conn.exec_driver_sql("LOCK TABLE " + ", ".join(TABLES) + " IN ACCESS EXCLUSIVE MODE")
    elif conn.dialect.name == "sqlite":
        # sqlite3 legacy transaction mode does not start a transaction for DDL.
        conn.exec_driver_sql(f"UPDATE {USER} SET qq=qq WHERE 0")
    else:
        raise NotImplementedError(conn.dialect.name)
    totals = {t: conn.exec_driver_sql(f"SELECT count(*) FROM {t}").scalar_one() for t in TABLES}
    if any(totals.values()) and conn.dialect.name == "postgresql":
        conn.exec_driver_sql("LOCK TABLE locales_user_account, locales_platform_binding IN SHARE MODE")
    roots, client, zone = _snapshot(conn, totals)
    refs = _profiles(conn, roots, client)
    totals[USER] = len(roots)
    _stage(conn, roots)
    _rehash(conn, zone)

    def verify():
        actual = {aid: ref for aid, ref in conn.exec_driver_sql(f"SELECT aid, diving_fish_ref FROM {USER}")}
        _require(actual == refs and len(set(actual.values())) == len(refs), "ref validation failed")
        for table, count in totals.items():
            _require(
                conn.exec_driver_sql(f"SELECT count(*) FROM {table}").scalar_one() == count,
                f"row count mismatch in {table}",
            )

    verify()
    _finish(conn)
    verify()


def downgrade():
    raise NotImplementedError("Restore maib and locales from the same backup before reopening writes.")
