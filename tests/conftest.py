import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from passwords import password_hash

TMP = tempfile.TemporaryDirectory()
# Hashed once. Plain passwords are covered by test_plain_passwords_are_hashed.
HASHED = password_hash("test-only")
# Neutral material only, so no test can carry a real prompt or calibration answer.
os.environ["JUDGE_SAMPLE_EVALUATION"] = "1"
os.environ.update(
    JUDGE_DATA_DIR=TMP.name,
    SESSION_SECRET="test-" + ("x" * 50),
    ACCOUNTS_JSON=json.dumps({u: HASHED for u in ["admin", "e2", "e3", "e4"]}),
    ALLOW_GEMINI="0",
    GEMINI_API_KEY="",
    GEMINI_MODEL="",
    GOOGLE_APPLICATION_CREDENTIALS="",
    COOKIE_SECURE="0",
    ENVIRONMENT="local",
    GEMINI_RPM="2",
    GEMINI_DAILY_LIMIT="20",
    GOOGLE_SHEET_ID="synthetic-sheet",
)

# The whole suite also runs on PostgreSQL. Example, for a throwaway local server only:
#   JUDGE_TEST_DATABASE=postgresql://postgres:<password>@127.0.0.1:5432/postgres
TEST_DATABASE = os.getenv("JUDGE_TEST_DATABASE")
if TEST_DATABASE:
    from urllib.parse import urlsplit

    from fake_storage import FakeStorage

    # These tests create and drop schemas, so a hosted database is never accepted.
    assert urlsplit(TEST_DATABASE).hostname in ("127.0.0.1", "localhost")
    STORAGE = FakeStorage()
    os.environ.update(
        JUDGE_BACKEND="postgres",
        JUDGE_ROLE="worker",
        JUDGE_PG_SCHEMA=f"test_{os.getpid()}",
        DATABASE_URL=TEST_DATABASE,
        MIGRATION_DATABASE_URL=TEST_DATABASE,
        SUPABASE_URL=STORAGE.url,
        SUPABASE_SECRET_KEY="sb_secret_synthetic",
        CRON_SECRET="synthetic-cron-secret-" + "y" * 24,
    )


@pytest.fixture(autouse=True)
def signed_links(monkeypatch):
    """The test client reaches only the application, so follow links to storage here."""
    if not TEST_DATABASE:
        return
    from urllib.request import urlopen

    from fastapi.testclient import TestClient

    plain = TestClient.get

    def get(self, url, **kwargs):
        r = plain(self, url, **{"follow_redirects": False, **kwargs})
        if r.status_code == 302 and r.headers["location"].startswith(STORAGE.url):
            with urlopen(r.headers["location"]) as file:
                r._content = file.read()
            r.status_code = 200
        return r

    monkeypatch.setattr(TestClient, "get", get)


def fresh_schema():
    from cloud import pg, schema

    with pg.open_raw() as raw:
        raw.execute(f"DROP SCHEMA IF EXISTS {pg.schema()} CASCADE")
        schema.apply(raw)
    pg._teams.clear()


if TEST_DATABASE:
    import atexit

    fresh_schema()

    @atexit.register
    def remove_schema():
        from cloud import pg

        pg.close_idle()
        with pg.open_raw() as raw:
            for name in ("", "_case"):
                raw.execute(f"DROP SCHEMA IF EXISTS test_{os.getpid()}{name} CASCADE")
else:
    os.environ["JUDGE_BACKEND"] = "sqlite"


class OfflineGoogle:
    """Tests never contact the real response sheet. Closing intake runs a sync."""

    status_code = 200
    is_redirect = False
    headers = {"Content-Type": "text/csv"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def get(self, url, **kwargs):
        return self

    def iter_content(self, size):
        yield b"Team name,PPT submission link,Email address,Timestamp,Selected problem statement\n"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    import requests

    monkeypatch.setattr(requests, "Session", OfflineGoogle)


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    import app
    import core
    import pipeline

    monkeypatch.setattr(core, "DB", tmp_path / "judge.sqlite3")
    monkeypatch.setattr(app, "DB", core.DB)
    for m in (core, pipeline, app):
        monkeypatch.setattr(m, "DATA", tmp_path)
    app.attempts.clear()
    if TEST_DATABASE:
        # Tests without this fixture keep the database made at import.
        monkeypatch.setenv("JUDGE_PG_SCHEMA", f"test_{os.getpid()}_case")
        fresh_schema()
        STORAGE.files.clear()
    core.bootstrap()
    yield
    app.attempts.clear()
