"""Copy the SQLite portal database to PostgreSQL, or back to a SQLite file.

  python -m cloud.copydb --source FILE              compare only, changes nothing
  python -m cloud.copydb --source FILE --apply      copy and verify
  python -m cloud.copydb --export FILE              write PostgreSQL to a new SQLite file

Every id and timestamp is kept. The copy is one transaction, so a failure leaves
PostgreSQL as it was. It can be repeated until someone works in the hosted portal;
after that it refuses, because repeating it would erase their work.
"""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from cloud import config, pg, schema

# Parents first. Settings last, because a locked result refuses new shortlist rows.
TABLES = {
    "users": "login",
    "teams": "id",
    "responses": "rowid",
    "versions": "team,version",
    "slides": "team,version,page",
    "evaluations": "id",
    "flags": "id",
    "jobs": "id",
    "api_calls": "id",
    "audit": "id",
    "sync_history": "id",
    "sync_issues": "id",
    "decisions": "id",
    "calibration_votes": "sample,actor",
    "calibration_reference": "sample",
    "calibration_runs": "id",
    "inspected": "team,version,actor,page",
    "resolutions": "id",
    "final": "team",
    "settings": "key",
}
CONFIRM = "I-HAVE-APPROVAL-TO-UPLOAD-PARTICIPANT-DATA"


class CopyError(RuntimeError):
    pass


def snapshot(source, folder):
    """A consistent private copy. The live portal keeps running and is only read."""
    path = Path(folder) / "source.sqlite3"
    uri = Path(source).resolve().as_uri() + "?mode=ro"
    with (
        closing(sqlite3.connect(uri, uri=True)) as live,
        closing(sqlite3.connect(path)) as copy,
    ):
        live.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise CopyError("The SQLite file failed its integrity check.")
        if copy.execute("PRAGMA foreign_key_check").fetchone():
            raise CopyError("The SQLite file has broken references.")
        if copy.execute("PRAGMA user_version").fetchone()[0] != 4:
            raise CopyError("Open the database with the current portal first. Version 4 is required.")
    return path


def clean(v):
    return v.replace("\0", "") if isinstance(v, str) else v


def plain(row, floats):
    return [
        float(v) if n in floats and v is not None else clean(v) for n, v in enumerate(row)
    ]


def digest(rows):
    h = hashlib.sha256()
    for r in rows:
        h.update(json.dumps(r, ensure_ascii=False).encode("utf8", "surrogatepass") + b"\n")
    return h.hexdigest()


def columns_sqlite(db, table):
    cols = [(r[1], r[2]) for r in db.execute(f"PRAGMA table_info({table})")]
    return cols + ([("rowid", "INTEGER")] if table == "responses" else [])


def read_sqlite(path):
    data = {}
    with closing(sqlite3.connect(path)) as db:
        known = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        unknown = known - set(TABLES) - {"sessions"}
        if unknown:
            raise CopyError("Unknown tables: " + ", ".join(sorted(unknown)))
        for table, key in TABLES.items():
            cols = columns_sqlite(db, table)
            floats = {n for n, (_, kind) in enumerate(cols) if kind == "REAL"}
            names = [n for n, _ in cols]
            rows = [
                plain(r, floats)
                for r in db.execute(f"SELECT {','.join(names)} FROM {table} ORDER BY {key}")
            ]
            data[table] = names, rows
    return data


def read_postgres(raw, shape):
    """`shape` gives the column order, so both sides are compared alike."""
    data = {}
    for table, key in TABLES.items():
        names = shape[table]
        have = {
            r[0]: r[1]
            for r in raw.execute(
                "SELECT column_name,data_type FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
                (pg.schema(), table),
            ).fetchall()
        }
        if set(have) != set(names):
            raise CopyError(f"Table {table} has different columns: {sorted(set(have) ^ set(names))}")
        text = {n for n, kind in have.items() if kind == "text"}
        order = ",".join(k + (' COLLATE "C"' if k in text else "") for k in key.split(","))
        floats = {n for n, name in enumerate(names) if have[name] == "double precision"}
        rows = raw.execute(f"SELECT {','.join(names)} FROM {table} ORDER BY {order}").fetchall()
        data[table] = names, [plain(r, floats) for r in rows]
    return data


def digests(data):
    return {t: digest(rows) for t, (_, rows) in data.items()}


def begin(raw):
    raw.execute(pg.opening(True))


def meta(raw, key):
    row = raw.execute("SELECT value FROM meta WHERE key=%s", (key,)).fetchone()
    return row[0] if row else None


def put_meta(raw, key, value):
    raw.execute(
        "INSERT INTO meta VALUES(%s,%s) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


def untouched(raw, target):
    """Nobody has worked in this database since it was created or last copied."""
    last = meta(raw, "copied")
    if last:
        return json.loads(last) == digests(target)
    # Signing in, or a sync attempt that brought no submissions, is not work to protect.
    logs = ("settings", "users", "audit", "sync_history")
    return not any(target[t][1] for t in TABLES if t not in logs)


def compare(source, target):
    a, b = digests(source), digests(target)
    return [
        dict(table=t, source=len(source[t][1]), target=len(target[t][1]), same=a[t] == b[t])
        for t in TABLES
    ]


def copy(raw, source, secret_check):
    """Replace the hosted rows with the source rows, verify, then commit."""
    shape = {t: names for t, (names, _) in source.items()}
    begin(raw)
    try:
        target = read_postgres(raw, shape)
        if digests(source) == digests(target):
            put_meta(raw, "copied", json.dumps(digests(source)))
            put_meta(raw, "secret_check", secret_check)
            raw.execute("COMMIT")
            return False
        if not untouched(raw, target):
            raise CopyError(
                "The hosted database contains newer work. Nothing was copied. Export it first if you need to compare."
            )
        raw.execute("TRUNCATE " + ",".join([*TABLES, "sessions", "tasks", "login_attempts"]))
        with raw.cursor() as cursor:
            for table, (names, rows) in source.items():
                with cursor.copy(f"COPY {table}({','.join(names)}) FROM STDIN") as out:
                    for row in rows:
                        out.write_row(row)
        for table, key in TABLES.items():
            if key in ("id", "rowid"):
                raw.execute(
                    f"SELECT setval(pg_get_serial_sequence('{pg.schema()}.{table}','{key}'),(SELECT coalesce(max({key}),0)+1 FROM {table}),false)"
                )
        result = read_postgres(raw, shape)
        wrong = [r["table"] for r in compare(source, result) if not r["same"]]
        if wrong:
            raise CopyError("Verification failed for " + ", ".join(wrong) + ". Nothing was saved.")
        put_meta(raw, "copied", json.dumps(digests(source)))
        put_meta(raw, "secret_check", secret_check)
        raw.execute("COMMIT")
        return True
    except BaseException:
        if not raw.closed:
            raw.execute("ROLLBACK")
        raise


def export(raw, path):
    """Write a normal portal database, usable by the local portal as a way back."""
    import core

    path = Path(path)
    if path.exists():
        raise CopyError("The export file already exists.")
    core.init_sqlite(path)
    with closing(sqlite3.connect(path)) as db:
        shape = {t: [n for n, _ in columns_sqlite(db, t)] for t in TABLES}
        raw.execute(pg.opening(False))
        try:
            data = read_postgres(raw, shape)
        finally:
            raw.execute("ROLLBACK")
        with db:
            for table, (names, rows) in data.items():
                if table == "settings":
                    db.execute("DELETE FROM settings")
                marks = ",".join("?" * len(names))
                db.executemany(f"INSERT INTO {table}({','.join(names)}) VALUES({marks})", rows)
    back = read_sqlite(path)
    if digests(back) != digests(data):
        raise CopyError("The exported file differs from the hosted database.")
    return {t: len(rows) for t, (_, rows) in data.items()}


def synthetic(source):
    """Test databases carry this setting. Anything else counts as participant data."""
    return ["synthetic", "1"] in source["settings"][1]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--source")
    parser.add_argument("--export")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default="")
    a = parser.parse_args()
    if bool(a.source) == bool(a.export):
        parser.error("Choose --source or --export.")
    from cloud.check import load_settings

    load_settings()
    import core

    if not core.SECRET:
        raise CopyError("SESSION_SECRET is required.")
    with pg.open_raw(config.session_database()) as raw:
        if schema.pending(raw):
            raise CopyError("Create the tables first: python -m cloud.schema --apply")
        if a.export:
            print(json.dumps(export(raw, a.export)))
            return
        with tempfile.TemporaryDirectory() as folder:
            source = read_sqlite(snapshot(a.source, folder))
        if a.apply:
            if not synthetic(source) and a.confirm != CONFIRM:
                raise CopyError(
                    "This file holds participant data. Get the organisers' approval, then add --confirm " + CONFIRM
                )
            print("Copied and verified." if copy(raw, source, core.secret_check()) else "Already identical.")
        raw.execute(pg.opening(False))
        table = compare(source, read_postgres(raw, {t: n for t, (n, _) in source.items()}))
        raw.execute("ROLLBACK")
        for r in table:
            print(f"{r['table']:24}{r['source']:>7}{r['target']:>7}  {'same' if r['same'] else 'different'}")
        if not a.apply:
            print("Compared only. Nothing was changed. Sign-in sessions are never copied.")


if __name__ == "__main__":
    os.environ["JUDGE_BACKEND"] = "postgres"
    try:
        main()
    except (CopyError, config.ConfigError) as error:
        sys.exit(str(error))
