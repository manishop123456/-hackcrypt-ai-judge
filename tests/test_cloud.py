"""Hosted mode. Database tests need JUDGE_TEST_DATABASE and run on a throwaway server."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest
import requests

import core
from cloud import config

ROOT = Path(__file__).resolve().parents[1]
A = "/hackcrypt/evaluation/api"
hosted_only = pytest.mark.skipif(not core.CLOUD, reason="Needs JUDGE_TEST_DATABASE")


# ------------------------------------------------------------ settings
@pytest.mark.parametrize(
    "value",
    [
        "",
        "https://abc.supabase.co",
        "postgresql://postgres:hidden-pw@db.abc.supabase.co:5432/postgres",
        "postgresql://postgres.abc:hidden-pw@aws-1-eu.pooler.supabase.com:5432/postgres",
        "postgresql://postgres.abc@aws-1-eu.pooler.supabase.com:6543/postgres",
        "postgresql://postgres.abc:hidden-pw@aws-1-eu.pooler.supabase.com:x/postgres",
    ],
)
def test_wrong_database_addresses_are_explained_without_secrets(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", value)
    monkeypatch.setenv("SUPABASE_URL", "https://abc.supabase.co")
    with pytest.raises(config.ConfigError) as error:
        config.web_database()
    assert "postgres.abc:<password>@" in str(error.value)
    assert "hidden-pw" not in str(error.value)


def test_remote_database_needs_a_verified_certificate(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://postgres.abc:p%40ss@aws-1-eu.pooler.supabase.com:6543/postgres",
    )
    args = config.web_database()
    assert args["sslmode"] == "verify-full" and Path(args["sslrootcert"]).is_file()
    assert args["password"] == "p@ss"


def start(code, **env):
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=ROOT,
        env=dict(os.environ, **env),
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_local_portal_ignores_hosted_settings(tmp_path):
    r = start(
        "import app,core,sys;print(core.CLOUD,core.WEB,core.DB.is_file(),any(m.startswith(('cloud','psycopg')) for m in sys.modules))",
        JUDGE_BACKEND="sqlite",
        JUDGE_DATA_DIR=str(tmp_path),
        DATABASE_URL="https://abc.supabase.co",
        SUPABASE_URL="https://abc.supabase.co",
    )
    assert r.stdout.split() == ["False", "False", "True", "False"], r.stderr


def test_vercel_refuses_local_files(tmp_path):
    r = start("import core", JUDGE_BACKEND="sqlite", VERCEL="1", JUDGE_DATA_DIR=str(tmp_path))
    assert r.returncode and "JUDGE_BACKEND=postgres" in r.stderr


def test_plain_passwords_are_hashed(isolated, monkeypatch):
    monkeypatch.setitem(core.ACCOUNTS, "e2", "another-synthetic-one")
    core.bootstrap()
    with core.connect() as c:
        stored = c.execute("SELECT password_hash FROM users WHERE login='e2'").fetchone()[0]
    assert stored.startswith("pbkdf2$") and core.verify("another-synthetic-one", stored)


def test_deployment_excludes_private_files():
    vercel = json.loads((ROOT / "vercel.json").read_text())
    assert vercel["functions"]["app.py"]["maxDuration"] == 300
    lines = (ROOT / ".vercelignore").read_text().splitlines()
    assert lines[0] == "/*"
    assert "!/private" in lines  # The server needs it. The live check proves it is not served.
    allowed = {x.removeprefix("!/") for x in lines if x.startswith("!")}
    assert not {"data", ".env", "tests", "share.py"} & allowed
    for module in ROOT.glob("*.py"):
        if module.name not in ("setup.py", "share.py"):
            assert module.name in allowed, module.name
    ignored = (ROOT / ".gitignore").read_text().split()
    for name in (".env", "data/", "private/", "*.sqlite*", "*.ppt*", "*.csv"):
        assert name in ignored


def test_repository_scan_finds_private_values(tmp_path):
    from cloud import audit

    (tmp_path / "ok.py").write_text("x = 'team@example.invalid'\n")
    assert not audit.scan(tmp_path, ["ok.py"], {})
    (tmp_path / "bad.py").write_text(
        "k='sb_" + "secret_" + "a" * 30 + "'\nphone='+91 98" + "765 43210'\nv='private-value-1'\n"
    )
    found = audit.scan(tmp_path, ["bad.py", "ok.py"], {"SOME_SETTING": "private-value-1"})
    assert len(found) == 3 and "private-value-1" not in str(found)
    assert audit.scan(tmp_path, ["data/x.sqlite3"], {})


# ------------------------------------------------------------ database
@hosted_only
def test_tables_match_sqlite(isolated, tmp_path):
    from cloud import copydb, pg, schema

    core.init_sqlite(tmp_path / "s.sqlite3")
    with closing(sqlite3.connect(tmp_path / "s.sqlite3")) as db, core.connect() as c:
        for table in [*copydb.TABLES, "sessions"]:
            have = [
                r[0]
                for r in c.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_schema=? AND table_name=? ORDER BY ordinal_position",
                    (pg.schema(), table),
                )
            ]
            assert have == [n for n, _ in copydb.columns_sqlite(db, table)], table
    with pg.open_raw() as raw:
        assert schema.apply(raw) == []
        open_tables = raw.execute(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE nspname=%s AND relkind='r' AND NOT relrowsecurity",
            (pg.schema(),),
        ).fetchone()[0]
        assert open_tables == 0


@hosted_only
def test_changed_migration_is_refused(isolated, monkeypatch):
    from cloud import pg, schema

    changed = [(n, name, text + "\n-- edited") for n, name, text in schema.files()]
    monkeypatch.setattr(schema, "files", lambda: changed)
    with pg.open_raw() as raw, pytest.raises(config.ConfigError):
        schema.apply(raw)


@hosted_only
def test_another_session_secret_is_refused(isolated, monkeypatch):
    monkeypatch.setattr(core, "SECRET", "another-" + "z" * 50)
    with pytest.raises(RuntimeError, match="SESSION_SECRET"):
        core.bootstrap()


@hosted_only
def test_ignored_database_error_saves_nothing(isolated):
    import psycopg

    with pytest.raises(RuntimeError, match="Nothing was saved"):
        with core.LOCK, core.connect() as c:
            core.put(c, "marker", 1)
            try:
                c.execute("SELECT * FROM missing_table")
            except psycopg.Error:
                pass
    with core.connect() as c:
        assert core.setting(c, "marker") == ""


@hosted_only
def test_writers_in_separate_processes_do_not_lose_updates(isolated):
    code = (
        "import core\n"
        "for _ in range(25):\n"
        "    with core.LOCK, core.connect() as c:\n"
        "        core.put(c, 'counter', int(core.setting(c, 'counter', 0)) + 1)\n"
    )
    procs = [
        subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=dict(os.environ))
        for _ in range(4)
    ]
    assert [p.wait(60) for p in procs] == [0] * 4
    with core.connect() as c:
        assert core.setting(c, "counter") == "100"


@hosted_only
def test_team_cache_is_never_stale(isolated):
    from test_v4 import seed

    seed()
    with core.connect() as c:
        first = core.all_rows(c)
        first[0]["name"] = "changed only in memory"
        assert core.all_rows(c)[0]["name"] != "changed only in memory"
    with core.LOCK, core.connect() as c:
        c.execute("UPDATE teams SET name='Renamed',text='long text',cleared='' WHERE id=1")
        assert core.all_rows(c)[0]["name"] == "Renamed"
    with core.connect() as c:
        row = core.all_rows(c)[0]
        assert (row["name"], row["text"], row["cleared"]) == ("Renamed", "l", "")
        assert core.get(c, 1)["text"] == "long text"
    with pytest.raises(ZeroDivisionError):
        with core.LOCK, core.connect() as c:
            c.execute("UPDATE teams SET name='Not saved' WHERE id=1")
            core.all_rows(c)
            raise ZeroDivisionError
    with core.connect() as c:
        assert core.all_rows(c)[0]["name"] == "Renamed"


def sample_database(path):
    """A SQLite portal database with rows in every table, gaps in ids and a locked result."""
    core.init_sqlite(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO settings VALUES('synthetic','1')")
        db.execute("INSERT INTO users VALUES('admin','Super Admin','pbkdf2$00$11')")
        for i in (1, 2, 7):
            db.execute(
                "INSERT INTO teams(id,source_id,submitted,name,text,received,human) VALUES(?,?,?,?,?,?,?)",
                (i, f"file{i}", "2026-12-29 10:00:00", f"Tëam 測試 {i}", "50% ? 'q'\n\\N\t", "2026-12-29T10:00:00+00:00", None),
            )
            db.execute("INSERT INTO responses VALUES(?,?,1,'a','b','c','')", (f"fp{9 - i}", i))
            db.execute("INSERT INTO slides VALUES(?,1,1,'c','','[]')", (i,))
        db.execute("DELETE FROM responses WHERE team=2")
        db.execute("INSERT INTO versions VALUES(1,1,'t','{\"file_hash\":\"\"}')")
        db.execute("INSERT INTO evaluations VALUES(5,1,1,'t','admin','human','{}')")
        db.execute("INSERT INTO flags VALUES(3,1,1,'t','e2','Conflict of interest','r')")
        db.execute("INSERT INTO jobs VALUES(9,1,1,'file','done',2,1735400000.25,'','t','')")
        db.execute("INSERT INTO api_calls VALUES(4,'t',NULL,'external','','external',NULL,12)")
        db.execute("INSERT INTO audit VALUES(11,'t','admin',NULL,'LOGIN','')")
        db.execute("INSERT INTO sync_history VALUES(2,'t','sync','ok','{}')")
        db.execute("INSERT INTO sync_issues VALUES(2,'t',4,'r')")
        db.execute("INSERT INTO decisions VALUES(2,'t','admin','locked','[]')")
        db.execute("INSERT INTO calibration_votes VALUES(1,'e2','[]','n','t')")
        db.execute("INSERT INTO calibration_reference VALUES(1,'[]','n','t')")
        db.execute("INSERT INTO calibration_runs VALUES(2,1,'alpha','t','{}')")
        db.execute("INSERT INTO inspected VALUES(1,1,'e2',1,'t')")
        db.execute("INSERT INTO resolutions VALUES(2,1,1,'t','admin','A','{}')")
        db.execute("INSERT INTO final VALUES(7,1,81.25,'x','PS-1')")
        db.execute("INSERT INTO settings VALUES('frozen','1')")
        db.execute("INSERT INTO sessions VALUES('tok','admin',1)")


@hosted_only
def test_copy_is_exact_repeatable_and_reversible(isolated, tmp_path, monkeypatch):
    from cloud import copydb, pg

    path = tmp_path / "source.sqlite3"
    sample_database(path)
    before = path.read_bytes()
    copies = tmp_path / "copies"
    copies.mkdir()
    source = copydb.read_sqlite(copydb.snapshot(path, copies))
    assert all(rows for _, rows in source.values())
    with core.LOCK, core.connect() as c:
        # Someone pressed Sync on the empty hosted portal. That must not block the copy.
        c.execute("INSERT INTO sync_history(at,source,status,detail) VALUES('t','sync','error','x')")
    with pg.open_raw() as raw:
        # A failure halfway changes nothing.
        real = copydb.compare
        monkeypatch.setattr(copydb, "compare", lambda *a: [dict(table="teams", same=False)])
        with pytest.raises(copydb.CopyError, match="Nothing was saved"):
            copydb.copy(raw, source, core.secret_check())
        monkeypatch.setattr(copydb, "compare", real)
        with core.connect() as c:
            assert not c.execute("SELECT 1 FROM teams").fetchone()
        assert copydb.copy(raw, source, core.secret_check()) is True
        assert copydb.copy(raw, source, core.secret_check()) is False
        out = tmp_path / "back.sqlite3"
        copydb.export(raw, out)
    assert path.read_bytes() == before
    assert copydb.digests(copydb.read_sqlite(out)) == copydb.digests(source)
    with core.connect() as c:
        assert not c.execute("SELECT 1 FROM sessions").fetchone()
        row = c.execute("SELECT * FROM teams WHERE id=7").fetchone()
        assert row["name"] == "Tëam 測試 7" and row["received"] == "2026-12-29T10:00:00+00:00"
        assert [r[0] for r in c.execute("SELECT fingerprint FROM responses ORDER BY rowid")] == ["fp8", "fp2"]
        # New ids continue after the copied ones.
        assert c.execute("INSERT INTO teams(source_id,name) VALUES('n','n') RETURNING id").fetchone()[0] == 8
    # Someone has now worked in the hosted portal, so a repeat must not erase it.
    with sqlite3.connect(path) as db:
        db.execute("UPDATE teams SET name='later' WHERE id=1")
    with pg.open_raw() as raw, pytest.raises(copydb.CopyError, match="newer work"):
        copydb.copy(raw, copydb.read_sqlite(path), core.secret_check())


@hosted_only
def test_participant_data_needs_explicit_approval(isolated, tmp_path):
    path = tmp_path / "source.sqlite3"
    sample_database(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM settings WHERE key='synthetic'")
    for module in ("copydb", "copyfiles"):
        r = subprocess.run(
            [sys.executable, "-m", "cloud." + module, "--source", str(path), "--apply"],
            cwd=ROOT, env=dict(os.environ), capture_output=True, text=True, timeout=60,
        )
        assert r.returncode and "approval" in r.stderr, r.stderr
    with core.connect() as c:
        assert not c.execute("SELECT 1 FROM teams").fetchone()


# ------------------------------------------------------------ storage
@hosted_only
def test_storage_is_private_and_links_are_limited(isolated):
    from conftest import STORAGE
    from fastapi import HTTPException

    from cloud import storage

    STORAGE.buckets.clear()
    assert storage.create_buckets() == ["presentations", "previews"]
    assert storage.create_buckets() == []
    assert not any(STORAGE.buckets.values())
    storage.put("presentations", "a/b.pptx", b"deck")
    assert storage.get("presentations", "a/b.pptx") == b"deck"
    assert storage.get("presentations", "a/none") is None
    link = storage.link("presentations", "a/b.pptx", "x y.pptx")
    assert requests.get(link).content == b"deck" and "download=x%20y.pptx" in link
    assert requests.get(link.replace("token=", "token=0")).status_code == 400
    with pytest.raises(ValueError):
        storage.put("presentations", "../x", b"")
    with pytest.raises(HTTPException):
        storage.link("presentations", "a/none")
    key = storage.incoming(3, "deck")
    assert storage.issued(3, "deck", key)
    assert not storage.issued(4, "deck", key) and not storage.issued(3, "preview", key)
    assert not storage.issued(3, "deck", "1-v1/original.pptx")
    STORAGE.buckets["previews"] = True
    with pytest.raises(config.ConfigError):
        storage.create_buckets()
    STORAGE.buckets["previews"] = False
    STORAGE.down = True
    try:
        with pytest.raises(HTTPException) as e:
            storage.get("presentations", "a/b.pptx")
        assert e.value.status_code == 502 and "sb_secret" not in e.value.detail
    finally:
        STORAGE.down = False


@hosted_only
def test_local_files_are_copied_once(isolated, tmp_path):
    import hashlib

    from conftest import STORAGE

    from cloud import copydb, copyfiles

    path = tmp_path / "judge.sqlite3"
    sample_database(path)
    deck = b"synthetic deck"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE teams SET kind='pptx',slides=2,file_hash=? WHERE id=1",
            (hashlib.sha256(deck).hexdigest(),),
        )
        db.execute("UPDATE versions SET snapshot='{\"file_hash\":\"\"}'")
    folder = tmp_path / "1-v1" / "preview"
    folder.mkdir(parents=True)
    (tmp_path / "1-v1" / "original.pptx").write_bytes(deck)
    for name in ("1.png", "2.png", "preview.pdf"):
        (folder / name).write_bytes(name.encode())
    items, problems = copyfiles.plan(copydb.read_sqlite(path), tmp_path)
    assert len(items) == 4 and not problems
    run = [sys.executable, "-m", "cloud.copyfiles", "--source", str(path)]
    options = dict(cwd=ROOT, env=dict(os.environ), capture_output=True, text=True, timeout=60)
    assert "Nothing was uploaded" in subprocess.run(run, **options).stdout and not STORAGE.files
    assert "Uploaded 4, already stored 0" in subprocess.run([*run, "--apply"], **options).stdout
    assert "Uploaded 0, already stored 4" in subprocess.run([*run, "--apply"], **options).stdout
    (tmp_path / "1-v1" / "original.pptx").write_bytes(b"altered")
    r = subprocess.run([*run, "--apply"], **options)
    assert r.returncode and "differs from its recorded hash" in r.stdout


# ------------------------------------------------------------ website and worker
class Site:
    """Real processes: one or more websites and one worker, as in production."""

    def __init__(self, folder):
        self.folder, self.procs = folder, []
        (folder / "decks").mkdir()
        self.env = dict(
            os.environ, HOSTED_TEST_DIR=str(folder), JUDGE_DATA_DIR=str(folder / "scratch"), SOFFICE_PATH="x"
        )

    def launch(self, *args):
        p = subprocess.Popen(
            [sys.executable, str(ROOT / "tests" / "hosted_app.py"), *args],
            cwd=ROOT, env=self.env, stdout=subprocess.DEVNULL, stderr=open(self.folder / (args[0] + ".log"), "a"),
        )
        self.procs.append(p)
        return p

    def web(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        p = self.launch("web", str(port))
        url = f"http://127.0.0.1:{port}"
        until(lambda: requests.get(url + "/healthz", timeout=2).ok)
        return p, url + A

    def worker(self):
        p = self.launch("worker")
        started = time.time()
        until(lambda: self.beat() > started)
        return p

    def beat(self):
        with core.connect() as c:
            row = c.execute("SELECT beat FROM workers WHERE id=1").fetchone()
        return row[0] if row else 0

    def close(self):
        for p in self.procs:
            p.kill()
            p.wait()


def until(check, seconds=40):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if check():
                return
        except (requests.RequestException, OSError):
            pass
        time.sleep(0.2)
    raise AssertionError("Timed out")


class User:
    """The cookie is Secure, so it is attached by hand over plain local HTTP."""

    def __init__(self, url, name="admin", cookie=None, csrf=None):
        self.url = url
        if not cookie:
            r = requests.post(url + "/login", json={"user": name, "password": "test-only"})
            assert r.ok, r.text
            assert "Secure" in r.headers["set-cookie"] and "HttpOnly" in r.headers["set-cookie"]
            cookie, csrf = r.cookies.get("hc_session") or r.headers["set-cookie"].split("=", 1)[1].split(";")[0], r.json()["csrf"]
        self.cookie, self.csrf = cookie.strip('"'), csrf

    def call(self, method, path, **k):
        headers = {"Cookie": "hc_session=" + self.cookie, "x-csrf-token": self.csrf}
        return requests.request(method, self.url + path, headers=headers, timeout=60, **k)

    def get(self, path, **k):
        return self.call("GET", path, **k)

    def post(self, path, body=None, **k):
        return self.call("POST", path, **(k or dict(json=body or {})))


@pytest.fixture
def site(isolated, tmp_path):
    from cloud import storage

    storage.create_buckets()
    s = Site(tmp_path)
    yield s
    s.close()


def sheet(folder, count):
    lines = ["Team name,PPT submission link,Email address,Timestamp,Selected problem statement"]
    lines += [
        f"Synthetic {i},https://drive.google.com/open?id=syntheticID{i:03d},t{i}@example.invalid,2026-12-29 10:00:{i % 60:02d},PS-{i % 5 + 1}"
        for i in range(1, count + 1)
    ]
    (folder / "sheet.csv").write_text("\n".join(lines), encoding="utf8")
    from test_workflow import ppt

    for i in range(1, count + 1):
        (folder / "decks" / f"syntheticID{i:03d}").write_bytes(ppt(i))


@hosted_only
def test_website_without_worker_and_shared_state(site):
    sheet(site.folder, 2)
    first, a = site.web()
    _, b = site.web()
    admin = User(a)
    # Two copies of the website share sessions, data and the sign-in limit.
    other = User(b, cookie=admin.cookie, csrf=admin.csrf)
    assert admin.post("/sync").json()["added"] == 2
    state = other.get("/state").json()
    assert len(state["items"]) == 2 and state["worker"]["online"] is False
    r = admin.post("/team/1/drive")
    assert r.status_code == 503 and "worker is offline" in r.json()["detail"]
    assert admin.post("/team/1/upload-link/deck").status_code == 503
    from conftest import STORAGE

    r = admin.post("/team/1/ppt", files={"file": ("a.pptx", b"x")})
    assert r.status_code == 503 and not STORAGE.files
    # Human work continues without the worker.
    team = other.get("/team/1").json()["team"]
    body = dict(version=team["version"], revision=team["revision"])
    assert other.post("/team/1/eligibility", dict(body, status="eligible", note="ok")).ok
    assert admin.post("/queue/file").json()["queued"] >= 0
    for path in ("/export/complete", "/rankings", "/calibration", "/audit"):
        assert admin.get(path).ok, path
    backup = admin.get("/backup")
    assert backup.content.startswith(b"SQLite format")
    codes = [
        requests.post([a, b][n % 2] + "/login", json={"user": "e3", "password": "wrong"}).status_code
        for n in range(11)
    ]
    assert codes == [401] * 10 + [429]
    # A stopped copy loses nothing.
    first.kill()
    _, d = site.web()
    again = User(d, cookie=admin.cookie, csrf=admin.csrf)
    assert again.get("/state").json()["items"][0]["eligibility"] == "eligible"
    page = requests.get(d.removesuffix("/api") + "/")
    assert "AI Judge V4" in page.text
    assert os.environ["SUPABASE_URL"] in page.headers["content-security-policy"]


@hosted_only
def test_scheduled_sync_is_protected(site):
    sheet(site.folder, 2)
    _, a = site.web()
    key = {"Authorization": "Bearer " + os.environ["CRON_SECRET"]}
    for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer wrong"}):
        assert requests.post(a + "/cron/sync", json={}, headers=headers).status_code == 401
    call = lambda: requests.post(a + "/cron/sync", json={}, headers=key).json()  # noqa: E731
    assert call() == {"synced": False}
    with core.LOCK, core.connect() as c:
        core.put(c, "auto", 1)
    assert call() == {"synced": True}
    assert call() == {"synced": False}
    with core.LOCK, core.connect() as c:
        assert c.execute("SELECT count(*) FROM teams").fetchone()[0] == 2
        assert float(core.setting(c, "next_sync")) > time.time() + 200
        core.put(c, "next_sync", 0)
        core.put(c, "frozen", 1)
    assert call() == {"synced": False}


@hosted_only
def test_worker_converts_uploads_and_survives_a_crash(site):
    from conftest import STORAGE
    from test_workflow import ppt

    sheet(site.folder, 3)
    _, a = site.web()
    admin = User(a)
    admin.post("/sync")
    worker = site.worker()
    assert admin.get("/state").json()["worker"]["online"] is True
    # A second worker is refused.
    extra = start(
        "from cloud import worker; worker.prepare(); worker.Worker(wait=1).run()",
        JUDGE_DATA_DIR=str(site.folder / "second"),
    )
    assert extra.returncode and "already running" in extra.stderr
    # Small file through the website.
    files = {"file": ("x.pptx", ppt(1))}
    assert admin.post("/team/1/ppt?version=1", files=files).json()["slides"] == 1
    assert admin.get("/team/1/slide/1").content[:4] == b"\x89PNG"
    r = admin.get("/team/1/ppt", allow_redirects=False)
    assert r.status_code == 302 and requests.get(r.headers["location"]).content == files["file"][1]
    assert requests.get(a + "/team/1/ppt", allow_redirects=False).status_code == 401
    # Large file straight to storage.
    deck = ppt(2)
    slot = admin.post("/team/2/upload-link/deck").json()
    assert requests.put(slot["url"], data=deck).ok
    assert admin.post("/team/3/uploaded/deck", dict(key=slot["key"])).status_code == 400
    assert admin.post("/team/2/uploaded/deck", dict(key=slot["key"], version=1)).json()["slides"] == 1
    assert not [k for k in STORAGE.files if "incoming/" in k]
    # A corrupt upload reports the normal message and changes nothing.
    bad = admin.post("/team/1/ppt?version=1", files={"file": ("x.pptx", b"corrupt")})
    assert bad.status_code == 400 and "Unsafe or unreadable" in bad.json()["detail"]
    assert admin.get("/team/1").json()["team"]["version"] == 1
    # Kill the worker in the middle of a download, then start another.
    (site.folder / "slow").write_text("x")
    assert admin.post("/queue/file").json()["queued"] == 1
    until((site.folder / "started").exists)
    worker.kill()
    worker.wait()
    (site.folder / "slow").unlink()
    with core.connect() as c:
        assert c.execute("SELECT status FROM jobs WHERE team=3").fetchone()[0] == "running"
    site.worker()
    until(lambda: admin.get("/team/3").json()["team"]["slides"] == 1)
    with core.connect() as c:
        assert c.execute("SELECT count(*) FROM jobs WHERE team=3").fetchone()[0] == 1
    assert admin.get("/state").json()["ai"]["ready"] is False
    assert admin.post("/team/1/ai", {}).status_code == 409


@hosted_only
def test_backup_opens_in_the_local_portal(site, tmp_path):
    sheet(site.folder, 2)
    _, a = site.web()
    admin = User(a)
    admin.post("/sync")
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "judge.sqlite3").write_bytes(admin.get("/backup").content)
    r = start(
        "import app,core\nwith core.connect() as c: print(len(core.all_rows(c)), c.execute('PRAGMA integrity_check').fetchone()[0])",
        JUDGE_BACKEND="sqlite", JUDGE_DATA_DIR=str(tmp_path / "local"),
    )
    assert r.stdout.split() == ["2", "ok"], r.stderr
