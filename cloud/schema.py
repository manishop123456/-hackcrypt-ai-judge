"""Create or update the PostgreSQL tables: python -m cloud.schema [--apply]"""

import hashlib
import os
import sys
from pathlib import Path

from cloud import config, pg

FOLDER = Path(__file__).with_name("migrations")


def files():
    found = sorted(FOLDER.glob("[0-9]*.sql"))
    return [
        (int(p.name[:4]), p.name, p.read_text(encoding="utf8").replace("\r\n", "\n"))
        for p in found
    ]


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def applied(raw):
    name = pg.schema()
    if not raw.execute("SELECT to_regclass(%s)", (name + ".schema_migrations",)).fetchone()[0]:
        return {}
    return dict(raw.execute(f"SELECT version,checksum FROM {name}.schema_migrations").fetchall())


def pending(raw):
    done = applied(raw)
    for version, name, text in files():
        if version in done and done[version] != digest(text):
            raise config.ConfigError(f"{name} changed after it was applied. Add a new file instead.")
    return [f for f in files() if f[0] not in done]


def apply(raw):
    """All pending files in one transaction. A failure changes nothing."""
    name = pg.schema()
    with raw.transaction():
        raw.execute(f"SELECT pg_advisory_xact_lock({pg.lock_key(pg.WRITE)})")
        raw.execute(f"CREATE SCHEMA IF NOT EXISTS {name}")
        raw.execute(f"SET LOCAL search_path TO {name}")
        raw.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations(version BIGINT PRIMARY KEY,name TEXT,checksum TEXT,applied TIMESTAMPTZ DEFAULT now())"
        )
        todo = pending(raw)
        for version, label, text in todo:
            raw.execute(text)
            raw.execute(
                "INSERT INTO schema_migrations(version,name,checksum) VALUES(%s,%s,%s)",
                (version, label, digest(text)),
            )
        protect(raw, name)
    return [label for _, label, _ in todo]


def protect(raw, name):
    """Only the server's database user may read these tables. No public API role can."""
    for (table,) in raw.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname=%s", (name,)
    ).fetchall():
        raw.execute(f'ALTER TABLE {name}."{table}" ENABLE ROW LEVEL SECURITY')
    roles = ["PUBLIC"] + [
        r[0]
        for r in raw.execute(
            "SELECT rolname FROM pg_roles WHERE rolname IN ('anon','authenticated')"
        ).fetchall()
    ]
    for role in roles:
        raw.execute(f"REVOKE ALL ON SCHEMA {name} FROM {role}")
        raw.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {name} FROM {role}")
        raw.execute(f"REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {name} FROM {role}")


def require():
    """The website never changes tables by itself. It only checks them."""
    with pg.connect() as c:
        ready = c.execute("SELECT to_regclass(?)", (pg.schema() + ".schema_migrations",)).fetchone()[0]
        done = {r[0] for r in c.execute("SELECT version FROM schema_migrations")} if ready else set()
    missing = [label for version, label, _ in files() if version not in done]
    if missing:
        raise config.ConfigError(
            "The PostgreSQL tables are missing. Run: python -m cloud.schema --apply"
        )


def main():
    from cloud.check import load_settings

    load_settings()
    with pg.open_raw(config.session_database()) as raw:
        todo = pending(raw)
        print("Schema:", pg.schema(), "/ pending:", [f[1] for f in todo] or "none")
        if "--apply" in sys.argv:
            print("Applied:", apply(raw) or "nothing new")
        elif todo:
            print("Nothing changed. Add --apply to create them.")


if __name__ == "__main__":
    os.environ.setdefault("JUDGE_BACKEND", "postgres")
    main()
