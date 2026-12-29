"""Additive V2 migration. Run under an exclusive startup transaction."""

import json
import sqlite3
from pathlib import Path

COLUMNS = dict(
    version="INTEGER DEFAULT 1",
    stage="TEXT DEFAULT 'RECEIVED'",
    kind="TEXT DEFAULT ''",
    cleared="TEXT DEFAULT ''",
    problem="TEXT DEFAULT ''",
    flagged="TEXT DEFAULT '[]'",
    priority="INTEGER DEFAULT 0",
    revision="INTEGER DEFAULT 0",
    received="TEXT DEFAULT ''",
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS users(login TEXT PRIMARY KEY, role TEXT, password_hash TEXT);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, login TEXT, expires INTEGER);
CREATE TABLE IF NOT EXISTS responses(fingerprint TEXT PRIMARY KEY,team INTEGER,version INTEGER,submitted TEXT,received TEXT,file_id TEXT,identity TEXT);
CREATE INDEX IF NOT EXISTS response_file ON responses(file_id);
CREATE TABLE IF NOT EXISTS versions(team INTEGER,version INTEGER,at TEXT,snapshot TEXT,PRIMARY KEY(team,version));
CREATE TABLE IF NOT EXISTS slides(team INTEGER,version INTEGER,page INTEGER,content TEXT,notes TEXT,visuals TEXT,PRIMARY KEY(team,version,page));
CREATE TABLE IF NOT EXISTS evaluations(id INTEGER PRIMARY KEY,team INTEGER,version INTEGER,at TEXT,actor TEXT,kind TEXT,result TEXT);
CREATE TABLE IF NOT EXISTS flags(id INTEGER PRIMARY KEY,team INTEGER,version INTEGER,at TEXT,actor TEXT,kind TEXT,reason TEXT);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, team INTEGER,version INTEGER,kind TEXT,status TEXT,attempts INTEGER DEFAULT 0,due REAL DEFAULT 0,error TEXT DEFAULT '',at TEXT);
CREATE UNIQUE INDEX IF NOT EXISTS active ON jobs(team,version,kind) WHERE status IN ('queued','running');
CREATE TABLE IF NOT EXISTS sync_history(id INTEGER PRIMARY KEY,at TEXT,source TEXT,status TEXT,detail TEXT);
CREATE TABLE IF NOT EXISTS decisions(id INTEGER PRIMARY KEY,at TEXT,actor TEXT,stage TEXT,snapshot TEXT);
"""


def migrate(c, db, now):
    if c.execute("PRAGMA user_version").fetchone()[0] >= 2:
        return
    if c.execute("SELECT count(*) FROM teams").fetchone()[0]:
        backup = Path(db).with_name("pre-v2-" + now.replace(":", "-") + ".sqlite3")
        from contextlib import closing

        with closing(sqlite3.connect(backup)) as dest:
            c.backup(dest)
    c.execute("BEGIN IMMEDIATE")
    for stmt in SCHEMA.split(";"):
        if stmt.strip():
            c.execute(stmt)
    existing = {r[1] for r in c.execute("pragma table_info(teams)")}
    for key, typ in COLUMNS.items():
        if key not in existing:
            c.execute(f"ALTER TABLE teams ADD COLUMN {key} {typ}")
    for row in c.execute("SELECT * FROM teams").fetchall():
        t = dict(row)
        c.execute(
            "INSERT OR IGNORE INTO responses VALUES(?,?,1,?,?,?,?)",
            (
                "legacy:" + t["source_id"],
                t["id"],
                t["submitted"],
                now,
                t["source_id"],
                t["email_hash"],
            ),
        )
        c.execute(
            "UPDATE teams SET kind=?,stage=?,received=?,cleared=? WHERE id=?",
            (
                "pptx" if t["file_hash"] else "",
                "AWAITING_AI_PERMISSION" if t["file_hash"] else "RECEIVED",
                now,
                t["text"] if t["consent"] else "",
                t["id"],
            ),
        )
        for k in ("alpha", "beta", "human", "second"):
            if t[k]:
                obj = json.loads(t[k])
                c.execute(
                    "INSERT INTO evaluations(team,version,at,actor,kind,result) VALUES(?,1,?,?,?,?)",
                    (
                        t["id"],
                        obj.get("at", now),
                        t.get(k + "_by") or "legacy",
                        k,
                        t[k],
                    ),
                )
    c.execute("PRAGMA user_version=2")


def migrate_v3(c, db, now):
    """Keep V2 releases for audit. Existing releases require fresh data-use permission."""
    from contextlib import closing

    if c.execute("pragma user_version").fetchone()[0] >= 3:
        return
    if c.execute("SELECT 1 FROM teams LIMIT 1").fetchone():
        path = Path(db).with_name(
            "pre-v3-migration-" + now.replace(":", "-") + ".sqlite3"
        )
        with closing(sqlite3.connect(path)) as backup:
            c.backup(backup)
            if backup.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("Backup failed integrity check")
    c.execute("BEGIN IMMEDIATE")
    c.execute("ALTER TABLE teams ADD COLUMN permission TEXT DEFAULT ''")
    c.execute("ALTER TABLE teams ADD COLUMN preview_mode TEXT DEFAULT ''")
    c.execute("CREATE INDEX IF NOT EXISTS job_dispatch ON jobs(status,due,id)")
    c.execute("CREATE INDEX IF NOT EXISTS call_time ON api_calls(at)")
    c.execute("CREATE INDEX IF NOT EXISTS team_flags ON flags(team,actor,kind)")
    c.execute(
        "CREATE TABLE IF NOT EXISTS sync_issues(id INTEGER PRIMARY KEY,at TEXT,row_number INTEGER,reason TEXT)"
    )
    for i, v in c.execute(
        "SELECT id,version FROM teams WHERE file_hash!=''"
    ).fetchall():
        marker = Path(db).parent / f"{i}-v{v}" / "preview" / "mode"
        if marker.is_file():
            mode = marker.read_text().strip()
            if mode in ("slides", "text"):
                c.execute("UPDATE teams SET preview_mode=? WHERE id=?", (mode, i))
    c.execute("PRAGMA user_version=3")


def migrate_v4(c, db, now):
    """Add deadline, evidence, calibration and resolution storage. Existing rows are kept."""
    from contextlib import closing

    if c.execute("PRAGMA user_version").fetchone()[0] >= 4:
        return
    if c.execute("SELECT 1 FROM teams LIMIT 1").fetchone():
        path = Path(db).with_name(
            "pre-v4-migration-" + now.replace(":", "-") + ".sqlite3"
        )
        with closing(sqlite3.connect(path)) as backup:
            c.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise RuntimeError("Backup verification failed")
    c.execute("BEGIN IMMEDIATE")
    for col, typ in [
        ("identity_key", "TEXT DEFAULT ''"),
        ("superseded_by", "INTEGER"),
        ("late", "INTEGER DEFAULT 0"),
        ("force_beta", "INTEGER DEFAULT 0"),
    ]:
        c.execute(f"ALTER TABLE teams ADD COLUMN {col} {typ}")
    c.execute("ALTER TABLE jobs ADD COLUMN plan TEXT DEFAULT ''")
    for stmt in (
        "CREATE TABLE calibration_votes(sample INTEGER,actor TEXT,ratings TEXT,note TEXT,at TEXT,PRIMARY KEY(sample,actor))",
        "CREATE TABLE calibration_reference(sample INTEGER PRIMARY KEY,ratings TEXT,note TEXT,at TEXT)",
        "CREATE TABLE calibration_runs(id INTEGER PRIMARY KEY,sample INTEGER,kind TEXT,at TEXT,result TEXT)",
        "CREATE TABLE inspected(team INTEGER,version INTEGER,actor TEXT,page INTEGER,at TEXT,PRIMARY KEY(team,version,actor,page))",
        "CREATE TABLE resolutions(id INTEGER PRIMARY KEY,team INTEGER,version INTEGER,at TEXT,actor TEXT,action TEXT,details TEXT)",
        # A locked shortlist cannot be edited, even by a future code path.
        "CREATE TRIGGER final_no_update BEFORE UPDATE ON final BEGIN SELECT RAISE(ABORT,'Final shortlist is locked'); END",
        "CREATE TRIGGER final_no_delete BEFORE DELETE ON final BEGIN SELECT RAISE(ABORT,'Final shortlist is locked'); END",
        "CREATE TRIGGER final_no_insert BEFORE INSERT ON final WHEN (SELECT value FROM settings WHERE key='frozen')='1' BEGIN SELECT RAISE(ABORT,'Final shortlist is locked'); END",
        # AI jobs queued under V3 used another prompt. They need a fresh decision.
        "UPDATE jobs SET status='needs approval' WHERE kind='ai' AND status IN ('queued','running')",
        "INSERT OR IGNORE INTO settings VALUES('deadline_date','2026-12-30')",
        "INSERT OR IGNORE INTO settings VALUES('deadline_time','')",
        "INSERT OR IGNORE INTO settings VALUES('mode','manual')",
    ):
        c.execute(stmt)
    c.execute("PRAGMA user_version=4")


def migrate_calls(c):
    """Store what happened to each Gemini request. Older V4 code ignores these columns."""
    have = {r[1] for r in c.execute("PRAGMA table_info(api_calls)")}
    for col, typ in (
        ("model", "TEXT DEFAULT ''"),
        ("outcome", "TEXT DEFAULT ''"),
        ("tokens_in", "INTEGER"),
        ("tokens_out", "INTEGER"),
    ):
        if col not in have:
            c.execute(f"ALTER TABLE api_calls ADD COLUMN {col} {typ}")
