from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import tempfile
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles

from migrations import migrate, migrate_calls, migrate_v3, migrate_v4
from passwords import password_hash, verify
from tracks import TRACKS

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
BACKEND = os.getenv("JUDGE_BACKEND", "sqlite")
if BACKEND not in ("sqlite", "postgres"):
    raise RuntimeError("JUDGE_BACKEND must be sqlite or postgres.")
if os.getenv("VERCEL") and BACKEND != "postgres":
    raise RuntimeError("Vercel keeps no local files. Set JUDGE_BACKEND=postgres.")
# The local portal ignores every Supabase setting unless JUDGE_BACKEND asks for them.
CLOUD = BACKEND == "postgres"
# The hosted website leaves conversion and AI to the worker on the committee's computer.
WEB = CLOUD and os.getenv("JUDGE_ROLE", "web") != "worker"
DATA = Path(
    os.getenv("JUDGE_DATA_DIR")
    or (Path(tempfile.gettempdir()) / "hackcrypt" if WEB else ROOT / "data")
)
DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
DB = DATA / "judge.sqlite3"
BASE = "/hackcrypt/evaluation"
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.mount(BASE + "/static", StaticFiles(directory=ROOT / "static"), name="static")
ACCOUNTS = json.loads(os.getenv("ACCOUNTS_JSON", "{}"))
SECRET = os.getenv("SESSION_SECRET", "")
USERS = ["admin", "e2", "e3", "e4"]
LOCK = threading.RLock()
MAX = 25 * 1024 * 1024
RUBRIC = [
    ("Problem understanding", 15),
    ("Innovation & creativity", 20),
    ("Technical feasibility", 20),
    ("Proposed solution", 20),
    ("Real-world impact", 10),
    ("Scalability & future scope", 10),
    ("PPT clarity", 5),
]
PS = {k: v["title"] + " — " + v["description"] for k, v in TRACKS.items()}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect():
    """One transaction. Code that holds LOCK is alone, also across hosted copies."""
    if CLOUD:
        from cloud import pg

        return pg.connect(exclusive=LOCK._is_owned())
    return sqlite_connect(DB)


@contextmanager
def sqlite_connect(path):
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    try:
        with c:
            yield c
    finally:
        c.close()


def init():
    if CLOUD:
        from cloud import schema

        schema.require()
    else:
        init_sqlite(DB)


def init_sqlite(path):
    with sqlite_connect(path) as c:
        c.executescript("""CREATE TABLE IF NOT EXISTS teams(id INTEGER PRIMARY KEY, source_id TEXT UNIQUE NOT NULL, submitted TEXT, name TEXT NOT NULL, email_hash TEXT, ps TEXT, drive_url TEXT, repo TEXT, owner TEXT, eligibility TEXT DEFAULT 'pending', eligibility_note TEXT DEFAULT '', text TEXT DEFAULT '', slides INTEGER DEFAULT 0, file_hash TEXT DEFAULT '', consent INTEGER DEFAULT 0, alpha TEXT, beta TEXT, ai_error TEXT DEFAULT '', human TEXT, human_by TEXT, human_note TEXT DEFAULT '', second TEXT, second_by TEXT, second_note TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, at TEXT, actor TEXT, team INTEGER, action TEXT, detail TEXT);
 CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT);
 CREATE TABLE IF NOT EXISTS api_calls(id INTEGER PRIMARY KEY, at TEXT, team INTEGER, pass TEXT);
 CREATE TABLE IF NOT EXISTS final(team INTEGER PRIMARY KEY, rank INTEGER, score REAL, name TEXT, ps TEXT, FOREIGN KEY(team) REFERENCES teams(id));""")
        migrate(c, path, now())
    with sqlite_connect(path) as c:
        migrate_v3(c, path, now())
    with sqlite_connect(path) as c:
        migrate_v4(c, path, now())
    with sqlite_connect(path) as c:
        migrate_calls(c)


def audit(c, u, i, a, d=""):
    c.execute(
        "INSERT INTO audit(at,actor,team,action,detail) VALUES(?,?,?,?,?)",
        (now(), u, i, a, str(d)),
    )


def setting(c, k, default=""):
    if CLOUD:
        # One read per transaction. Each separate query costs a network round trip.
        return c.settings().get(k, default)
    r = c.execute("SELECT value FROM settings WHERE key=?", (k,)).fetchone()
    return r[0] if r else default


def put(c, k, v):
    c.execute(
        "INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (k, str(v)),
    )


def mutable(c):
    if setting(c, "frozen") == "1":
        raise HTTPException(
            409,
            "Results locked. Restore a pre-approval backup only through a documented committee procedure.",
        )


def get(c, i):
    r = c.execute("SELECT * FROM teams WHERE id=?", (i,)).fetchone()
    if not r:
        raise HTTPException(404, "Team not found")
    return dict(r)


def safe_compare(a, b):
    return hmac.compare_digest(str(a).encode(), str(b).encode())


def sign(payload):
    return hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def score(ratings):
    if (
        not isinstance(ratings, list)
        or len(ratings) != 7
        or any(type(x) is not int or not 0 <= x <= 5 for x in ratings)
    ):
        raise ValueError("Seven integer ratings from 0–5 required")
    return sum(x * w for x, (_, w) in zip(ratings, RUBRIC)) / 5


def parsed(v):
    return json.loads(v) if v else None


def dup_ids(rows):
    """Open repeats. Replaced, rejected-late and confirmed-distinct records are settled."""
    groups = {}
    for t in rows:
        if t.get("superseded_by") or t.get("identity_key") or t.get("late") == 3:
            continue
        for k in ["name", "email_hash", "file_hash"]:
            v = str(t[k] or "").strip().casefold()
            if v:
                groups.setdefault((k, v), set()).add(t["id"])
    return set().union(*(v for v in groups.values() if len(v) > 1)) if groups else set()


def all_rows(c):
    """Every team, for lists and grouping. Use get() for the full slide text."""
    if CLOUD:
        from cloud import pg

        return pg.all_teams(c)
    return [dict(r) for r in c.execute("SELECT * FROM teams ORDER BY id")]


def reason_text(value, minimum=1):
    if not isinstance(value, str) or not minimum <= len(value.strip()) <= 5000:
        raise HTTPException(
            400, f"Enter a reason between {minimum} and 5000 characters."
        )
    return value.strip()


def public_row(t, u):
    d = {k: v for k, v in t.items() if k not in ["email_hash", "source_id", "identity_key"]}
    if u != "admin":
        d["name"] = "Blind review"
        d["repo"] = ""
        d["drive_url"] = ""
    return d


def drive_id(v):
    try:
        p = urlparse(str(v))
        if p.scheme != "https" or p.hostname != "drive.google.com":
            return ""
        i = (parse_qs(p.query).get("id") or [""])[0] or (
            re.search(r"/d/([A-Za-z0-9_-]+)", p.path) or [None, ""]
        )[1]
        return i if re.fullmatch(r"[A-Za-z0-9_-]{10,150}", i) else ""
    except Exception:
        return ""


def secret_check():
    return sign("hackcrypt-secret-check")


def check_secret(c):
    """Record hashes depend on SESSION_SECRET. Another value would break duplicate checks."""
    row = c.execute("SELECT value FROM meta WHERE key='secret_check'").fetchone()
    if row and not safe_compare(row[0], secret_check()):
        raise RuntimeError(
            "SESSION_SECRET differs from the one used for the stored records."
        )
    if not row:
        c.execute("INSERT INTO meta VALUES('secret_check',?)", (secret_check(),))


def bootstrap():
    init()
    with LOCK, connect() as c:
        if CLOUD:
            check_secret(c)
        for login, pw in ACCOUNTS.items():
            if login not in USERS or not pw:
                continue
            old = c.execute(
                "select password_hash from users where login=?", (login,)
            ).fetchone()
            encoded = (
                pw
                if pw.startswith("pbkdf2$")
                else old[0]
                if old and verify(pw, old[0])
                else password_hash(pw)
            )
            if not old or old[0] != encoded:
                c.execute("DELETE FROM sessions WHERE login=?", (login,))
                c.execute(
                    "INSERT INTO users VALUES(?,?,?) ON CONFLICT(login) DO UPDATE SET role=excluded.role,password_hash=excluded.password_hash",
                    (
                        login,
                        "Super Admin" if login == "admin" else "Evaluator",
                        encoded,
                    ),
                )


def guard(c, t, body):
    mutable(c)
    if t["version"] > 1 and "version" not in body:
        raise HTTPException(409, "Confirm current version before acting.")
    if (
        body.get("version", t["version"]) != t["version"]
        or body.get("revision", t["revision"]) != t["revision"]
    ):
        raise HTTPException(409, "Submission changed. Refresh before saving.")


def flag(c, t, u, kind, reason):
    c.execute(
        "INSERT INTO flags(team,version,at,actor,kind,reason) VALUES(?,?,?,?,?,?)",
        (t["id"], t["version"], now(), u, kind, reason),
    )
    flags = list(dict.fromkeys(json.loads(t["flagged"]) + [kind]))
    c.execute(
        "UPDATE teams SET flagged=?,revision=revision+1 WHERE id=?",
        (json.dumps(flags), t["id"]),
    )
    audit(c, u, t["id"], kind, reason)


def new_version(c, t, u, reason):
    i = t["id"]
    c.execute(
        "INSERT INTO versions VALUES(?,?,?,?)", (i, t["version"], now(), json.dumps(t))
    )
    c.execute(
        "UPDATE jobs SET status='superseded' WHERE team=? AND status IN ('queued','running')",
        (i,),
    )
    c.execute(
        """UPDATE teams SET superseded_by=NULL,identity_key='',force_beta=0,late=0,permission='',preview_mode='',version=version+1,revision=revision+1,stage='RECEIVED',kind='',problem='',file_hash='',text='',slides=0,consent=0,cleared='',alpha=NULL,beta=NULL,ai_error='',human=NULL,human_note='',human_by=NULL,second=NULL,second_note='',second_by=NULL,priority=0,eligibility='pending',eligibility_note='' WHERE id=?""",
        (i,),
    )
    flag(
        c,
        get(c, i),
        u,
        "Updated after evaluation"
        if t["human"] or t["alpha"] or t["beta"]
        else "Updated submission",
        reason,
    )
    return get(c, i)


def plan(c):
    """Identify the evaluation setup so queued work never runs under another one."""
    mode = setting(c, "mode", "manual")
    model = (
        setting(c, "local_model")
        if mode == "local"
        else setting(c, "model", os.getenv("GEMINI_MODEL", ""))
    )
    return mode + "|" + model + "|" + setting(c, "prompt_revision", "0")


def evaluation_open(c):
    mutable(c)
    if setting(c, "evaluation_lock") == "1":
        raise HTTPException(409, "Evaluation temporarily locked by administrator.")


def enqueue(c, t, kind):
    return c.execute(
        "INSERT INTO jobs(team,version,kind,status,at,plan) VALUES(?,?,?,'queued',?,?) ON CONFLICT DO NOTHING",
        (t["id"], t["version"], kind, now(), plan(c) if kind == "ai" else ""),
    ).rowcount


def record(c, t, u, kind, obj):
    c.execute(
        "INSERT INTO evaluations(team,version,at,actor,kind,result) VALUES(?,?,?,?,?,?)",
        (t["id"], t["version"], now(), u, kind, json.dumps(obj)),
    )
