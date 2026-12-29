"""PostgreSQL behind the small part of the sqlite3 interface the portal uses.

The transaction pooler gives each transaction any server connection, so every
setting is SET LOCAL and prepared statements are off.
"""

import hashlib
import os
import re
import threading
import time
from contextlib import contextmanager
from functools import lru_cache

import psycopg
from psycopg.adapt import Loader
from psycopg.pq import TransactionStatus

from cloud import config

WRITE, WORKER = 4207101, 4207102
IDLE_SECONDS = 25
IDLE_LIMIT = 4


def schema():
    name = os.getenv("JUDGE_PG_SCHEMA", "judge")
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,50}", name):
        raise config.ConfigError("Invalid JUDGE_PG_SCHEMA")
    return name


def lock_key(kind):
    """Locks cover one schema, so a rehearsal never blocks the real portal."""
    return f"{kind},{int.from_bytes(hashlib.sha256(schema().encode()).digest()[:4], signed=True)}"


class Row(tuple):
    """Read by position or by name, like sqlite3.Row."""

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self.names[key])
            except KeyError:
                raise IndexError("No item with that key") from None
        return tuple.__getitem__(self, key)

    def keys(self):
        return list(self.names)


def rows(cursor):
    names = {d.name: n for n, d in enumerate(cursor.description or [])}

    def make(values):
        row = Row(values)
        row.names = names
        return row

    return make


class Number(Loader):
    def load(self, data):
        text = bytes(data).decode()
        return int(text) if re.fullmatch(r"-?\d+", text) else float(text)


@lru_cache(512)
def translate(sql):
    return sql.replace("%", "%%").replace("?", "%s")


def value(v):
    if isinstance(v, bool):
        return int(v)
    return v.replace("\0", "") if isinstance(v, str) else v


class Connection:
    in_transaction = True

    def __init__(self, raw, snapshot=False):
        self.raw = raw
        # One consistent snapshot, so repeated reads in it may be reused.
        self.snapshot = snapshot
        self.forget()

    def forget(self):
        self.all_settings = None
        self.team_rows = None

    def settings(self):
        if self.all_settings is None:
            self.all_settings = dict(self.execute("SELECT key,value FROM settings"))
        return self.all_settings

    def execute(self, sql, params=()):
        if not sql.lstrip()[:6].upper() == "SELECT":
            self.forget()
        return self.raw.execute(translate(sql), tuple(map(value, params)))

    def executemany(self, sql, many):
        self.forget()
        cursor = self.raw.cursor()
        cursor.executemany(translate(sql), [tuple(map(value, p)) for p in many])
        return cursor


def open_raw(args=None):
    raw = psycopg.connect(
        **(args or default_args()),
        autocommit=True,
        prepare_threshold=None,
        row_factory=rows,
        application_name="hackcrypt",
    )
    raw.adapters.register_loader("numeric", Number)
    return raw


def default_args():
    """The worker is one long-lived client. The website uses the transaction pooler."""
    if os.getenv("JUDGE_ROLE") == "worker":
        return config.session_database()
    return config.web_database()


_idle = []
_guard = threading.Lock()
_held = threading.local()


def _take():
    with _guard:
        while _idle:
            raw, since = _idle.pop()
            if time.monotonic() - since < IDLE_SECONDS and not raw.closed:
                return raw, True
            raw.close()
    return open_raw(), False


def _give(raw):
    if raw.closed or raw.info.transaction_status != TransactionStatus.IDLE:
        raw.close()
        return
    with _guard:
        if len(_idle) < IDLE_LIMIT:
            _idle.append((raw, time.monotonic()))
            return
    raw.close()


def close_idle():
    with _guard:
        while _idle:
            _idle.pop()[0].close()


def opening(exclusive):
    if exclusive:
        # Committed work of the previous holder must be visible after the wait.
        return (
            f"BEGIN; SET LOCAL search_path TO {schema()}; SET LOCAL lock_timeout='25s';"
            f" SET LOCAL statement_timeout='90s'; SELECT pg_advisory_xact_lock({lock_key(WRITE)})"
        )
    return (
        f"BEGIN ISOLATION LEVEL REPEATABLE READ; SET LOCAL search_path TO {schema()};"
        " SET LOCAL lock_timeout='25s'; SET LOCAL statement_timeout='90s'"
    )


@contextmanager
def connect(exclusive=False):
    """One transaction. An exclusive one is alone across the website and the worker."""
    if exclusive and getattr(_held, "exclusive", False):
        raise RuntimeError("Nested exclusive transaction")
    raw, reused = _take()
    try:
        try:
            raw.execute(opening(exclusive))
        except psycopg.OperationalError as error:
            if isinstance(error, psycopg.errors.LockNotAvailable) or not reused:
                raise
            # The pooler dropped a resting connection. Nothing was sent yet.
            raw.close()
            raw = open_raw()
            raw.execute(opening(exclusive))
        if exclusive:
            _held.exclusive = True
        try:
            yield Connection(raw, snapshot=not exclusive)
            if raw.info.transaction_status == TransactionStatus.INERROR:
                raise RuntimeError("A database error was ignored. Nothing was saved.")
            raw.execute("COMMIT")
        except BaseException:
            if not raw.closed:
                try:
                    raw.execute("ROLLBACK")
                except psycopg.Error:
                    raw.close()
            raise
        finally:
            if exclusive:
                _held.exclusive = False
    except psycopg.errors.LockNotAvailable:
        raw.execute("ROLLBACK") if not raw.closed else None
        from fastapi import HTTPException

        raise HTTPException(503, "Another change is being saved. Try again.") from None
    finally:
        _give(raw)


# The dashboard refreshes every few seconds. Sending each deck's text and marks
# every time would use up the free transfer allowance, so unchanged rows stay here.
HEAVY = ("text", "cleared")
_teams = {}
_columns = {}


def light_columns(c):
    name = schema()
    if name not in _columns:
        names = [
            r[0]
            for r in c.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema=? AND table_name='teams' ORDER BY ordinal_position",
                (name,),
            )
        ]
        _columns[name] = ",".join(
            f"left({n},1) AS {n}" if n in HEAVY else n for n in names
        )
    return _columns[name]


def all_teams(c):
    """Every team. `text` and `cleared` hold one character, enough to test for presence."""
    if c.snapshot and c.team_rows is not None:
        return [dict(t) for t in c.team_rows]
    cols = light_columns(c)
    cached = _teams.get(schema(), {})
    marks = c.execute(
        f"SELECT id,md5(t::text) FROM (SELECT {cols} FROM teams) t ORDER BY id"
    ).fetchall()
    changed = [i for i, mark in marks if i not in cached or cached[i][0] != mark]
    fresh = {}
    if changed:
        fresh = {
            r["id"]: dict(r)
            for r in c.execute(f"SELECT {cols} FROM teams WHERE id=ANY(?)", (changed,))
        }
    current = {
        i: (mark, fresh[i]) if i in fresh else cached[i] for i, mark in marks
    }
    if c.snapshot:
        # Uncommitted rows of an exclusive transaction never reach the cache.
        _teams[schema()] = current
        c.team_rows = [row for _, row in current.values()]
    return [dict(row) for _, row in current.values()]
