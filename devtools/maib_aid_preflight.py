"""Run from repository root. Read-only report for maib revision c82fc67d44ae."""

import argparse, asyncio, json, os, runpy, sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from zoneinfo import ZoneInfo
import orjson
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

rev = runpy.run_path("plugins/maib/migrations/c82fc67d44ae_.py")
USER, ACH, RECORD, SYNC, LXNS, CARD, ALIAS = rev["TABLES"]


def audit(conn, client, zone, label):
    summary = {
        "ready": False,
        "snapshot": label,
        "naive_timezone": str(zone),
        "dialect": conn.dialect.name,
        "client_fingerprint": sha256(client.encode()).hexdigest()[:16]
        if client
        else None,
        "heads": {},
        "tables": {},
        "blockers": Counter(),
        "warnings": Counter(),
    }
    report = {"summary": summary, "mapping": [], "issues": []}

    def issue(code, warning=False, **data):
        severity = "warnings" if warning else "blockers"
        summary[severity][code] += 1
        report["issues"].append({"code": code, "severity": severity, **data})

    if not client:
        issue("missing_client_id")
    inspector = sa.inspect(conn)
    for plugin, expected in (
        ("maib", rev["down_revision"]),
        ("nonebot_plugin_locales", "90b3e1f31f51"),
    ):
        table = plugin + "_alembic_version"
        heads = (
            list(conn.exec_driver_sql(f"SELECT version_num FROM {table}").scalars())
            if inspector.has_table(table)
            else []
        )
        summary["heads"][plugin] = heads
        if heads != [expected]:
            issue("wrong_head", plugin=plugin)
    if summary["blockers"]["wrong_head"]:
        return report
    if conn.dialect.name == "postgresql":
        summary["db_snapshot"], summary["db_timezone"] = conn.exec_driver_sql(
            "SELECT pg_current_snapshot()::text,current_setting('TimeZone')"
        ).one()
    summary["ownership_digest"] = rev["_ownership_digest"](conn)
    accounts = set(
        conn.exec_driver_sql("SELECT aid FROM locales_user_account").scalars()
    )
    bindings = {
        (p, u): (r, a)
        for p, u, r, a in conn.exec_driver_sql(
            "SELECT platform,user_id,created_aid,aid FROM locales_platform_binding"
        )
    }
    summary["accounts"] = len(accounts)
    summary["platforms"] = Counter(k[0] for k in bindings)
    counts = defaultdict(Counter)
    for t in rev["TABLES"]:
        key = "create_qq" if t == ALIAS else "qq"
        cols = [c["name"] for c in inspector.get_columns(t)]
        summary["tables"][t] = {
            "columns": cols,
            "primary": inspector.get_pk_constraint(t)["constrained_columns"],
            "unique": [i["column_names"] for i in inspector.get_unique_constraints(t)],
            "indexes": [i["column_names"] for i in inspector.get_indexes(t)],
        }
        if t in (USER, LXNS):
            pk = inspector.get_pk_constraint(t)
            if pk["name"] != f"pk_{t}" or pk["constrained_columns"] != ["qq"]:
                issue("unexpected_primary_key", table=t)
        if t == ACH and not any(
            u["name"] == "uq_maib_maichartachs_shortid"
            and set(u["column_names"])
            == {"shortid", "difficulty", "qq", "server", "provider"}
            for u in inspector.get_unique_constraints(t)
        ):
            issue("unexpected_achievement_key", table=t)
        indexes = {i["name"]: i for i in inspector.get_indexes(t)}
        for col in {
            USER: ["tg"],
            RECORD: ["qq", "hash"],
            SYNC: ["qq"],
            CARD: ["qq"],
        }.get(t, []):
            idx = indexes.get(f"ix_{t}_{col}")
            if (
                not idx
                or idx["column_names"] != [col]
                or ((col == "hash" or t == SYNC) and not idx["unique"])
            ):
                issue("unexpected_index", table=t, column=col)
        if t == USER and "diving_fish_sub" not in cols:
            issue("missing_legacy_column", table=t)
        for q, n in conn.exec_driver_sql(
            f"SELECT {key},count(*) FROM {t} GROUP BY {key}"
        ):
            if q and q > 0:
                counts[q][t] = n
    roots = {}
    grouped = defaultdict(list)
    for q in counts:
        r, a = bindings.get(("onebot v11", str(q)), (None, None))
        if r in accounts and a in accounts:
            roots[q] = r
            grouped[r].append(q)
        else:
            issue("invalid_binding", qq=q)
    for r, qs in grouped.items():
        if len(qs) > 1:
            issue("shared_root", aid=r)
            for q in qs:
                del roots[q]
    for q in sorted(counts):
        r, a = bindings.get(("onebot v11", str(q)), (None, None))
        status = (
            "missing_binding"
            if r is None
            else "invalid"
            if q not in roots
            else "redirected"
            if r != a
            else "ok"
        )
        if status == "redirected":
            issue(status, True, qq=q)
        if USER not in counts[q]:
            issue("child_only", True, qq=q)
        report["mapping"].append(
            dict(
                qq=q,
                created_aid=r,
                current_aid=a,
                status=status,
                affected_rows_by_table=counts[q],
            )
        )
    summary["profiles_to_create"] = sum(USER not in counts[q] for q in roots)
    refs = {}
    providers = summary["providers"] = {t: Counter() for t in (ALIAS, ACH, RECORD)}
    for t in rev["TABLES"]:
        fields = {
            USER: "qq,tg",
            ACH: "id,qq,shortid,difficulty,server,provider",
            RECORD: "id,qq,hash,title,cabinet,difficulty,category,server,provider,achievement,dxscore,combo,sync,play_at",
            SYNC: "id,qq",
            LXNS: "qq",
            CARD: "qq",
            ALIAS: "id,shortid,name,create_qq,create_by",
        }[t]
        if t == USER and "diving_fish_ref" in summary["tables"][t]["columns"]:
            fields += ",diving_fish_ref"
        stats = Counter(
            total=0, invalid=0, migratable=0, legal_null=0, duplicate_keys=0
        )
        seen = set()
        for row in conn.exec_driver_sql(f"SELECT {fields} FROM {t}").mappings():
            stats["total"] += 1
            q = row["create_qq" if t == ALIAS else "qq"]
            if q is None or q <= 0:
                stats["null" if q is None else "zero" if not q else "negative"] += 1
            aid = roots.get(q)
            legal = (t == CARD and q is None) or (
                t == ALIAS and (q is None or q <= 0) and row["create_by"] is None
            )
            error = None if legal or aid is not None else "invalid_owner"
            key = aid
            if t == USER:
                if row["tg"] is not None:
                    tg = bindings.get(("telegram", str(row["tg"])))
                    if (
                        not tg
                        or tg[0] not in accounts
                        or tg[1] != aid
                        or bindings.get(("onebot v11", str(q)), (None, None))[1] != aid
                    ):
                        error = "telegram_review"
                if row.get("diving_fish_ref") is not None:
                    refs[q] = row["diving_fish_ref"]
            elif t == CARD:
                key = None
            elif t == ALIAS:
                key = (row["shortid"], row["name"])
                if row["create_by"] is not None and row["create_by"] != aid:
                    error = "alias_conflict"
                if q and q > 0:
                    source = "user"
                elif q == -101:
                    source = "yuzuchan"
                elif q == -102:
                    source = "lxns"
                else:
                    source = "unknown"
                providers[t][source] += 1
                if source == "unknown":
                    issue("unknown_alias", True, row=row["id"])
            elif t == ACH:
                providers[t][row["provider"]] += 1
                key = (
                    aid,
                    row["shortid"],
                    row["difficulty"],
                    row["server"],
                    row["provider"],
                )
            elif t == RECORD:
                providers[t][row["provider"]] += 1
                when = row["play_at"]
                if isinstance(when, str):
                    when = datetime.fromisoformat(when)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=zone)
                payload = {
                    k: row[k]
                    for k in (
                        "difficulty",
                        "category",
                        "server",
                        "achievement",
                        "dxscore",
                        "combo",
                        "sync",
                    )
                }
                payload.update(
                    title=row["title"].strip(),
                    cabinet=row["cabinet"].upper(),
                    provider=row["provider"].strip(),
                    play_at=int(when.timestamp()),
                )

                def digest(field, value):
                    return sha256(
                        orjson.dumps(
                            {**payload, field: value}, option=orjson.OPT_SORT_KEYS
                        )
                    ).hexdigest()

                if digest("qq", q) != row["hash"]:
                    error = "old_hash_mismatch"
                key = digest("aid", aid)
            if error:
                issue(error, table=t, qq=q, row=row.get("id"))
            stats["invalid" if error else "legal_null" if legal else "migratable"] += 1
            if key is not None and key in seen:
                issue("duplicate_key", table=t, row=row.get("id"))
                stats["duplicate_keys"] += 1
            seen.add(key)
        summary["tables"][t].update(stats)
    summary["refs"] = Counter()
    for m in report["mapping"]:
        q = m["qq"]
        expected = sha256(f"{client}:{q}".encode()).hexdigest()
        state = "saved" if q in refs else "to_fill"
        if refs.get(q, expected) != expected:
            issue("ref_mismatch", qq=q)
        if q not in roots or not client or refs.get(q, expected) != expected:
            state = "unresolved"
        m["ref_status"] = state
        summary["refs"][state] += 1
    summary["ready"] = not summary["blockers"]
    return report


async def run(args):
    options = (
        os.getenv("DIVING_FISH_CLIENT_ID", "").strip(),
        ZoneInfo(args.timezone),
        args.snapshot,
    )
    if args.sqlite:
        uri = args.sqlite.resolve(strict=True).as_uri() + "?mode=ro"
        eng = sa.create_engine(
            "sqlite://", creator=lambda: sqlite3.connect(uri, uri=True)
        )
        try:
            with eng.connect() as c:
                c.exec_driver_sql("PRAGMA query_only=ON")
                c.exec_driver_sql("BEGIN")
                return audit(c, *options)
        finally:
            eng.dispose()
    url = sa.engine.make_url(os.environ["DATASTORE_DATABASE_URL"])
    if url.get_backend_name() != "postgresql":
        raise ValueError("Expected PostgreSQL")
    eng = create_async_engine(
        url.set(drivername="postgresql+asyncpg"),
        isolation_level="REPEATABLE READ",
        connect_args={"server_settings": {"default_transaction_read_only": "on"}},
    )
    try:
        async with eng.begin() as c:
            await c.exec_driver_sql("SET TRANSACTION READ ONLY")
            return await c.run_sync(audit, *options)
    finally:
        await eng.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--sqlite", type=Path)
    g.add_argument("--postgres", action="store_true")
    p.add_argument("--timezone", required=True)
    p.add_argument("--snapshot", required=True)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    try:
        report = asyncio.run(run(args))
        args.output.mkdir(mode=0o700, parents=True, exist_ok=False)
        for name, data in report.items():
            with (args.output / (name + ".json")).open("x", encoding="utf8") as f:
                json.dump(data, f, indent=2)
    except Exception as exc:
        raise SystemExit(type(exc).__name__) from None
    print(
        "ready", report["summary"]["ready"], "blockers", report["summary"]["blockers"]
    )
    raise SystemExit(0 if report["summary"]["ready"] else 2)
