"""Operational readiness tests. Synthetic data and mock replies only."""

import json
import sqlite3
import subprocess
import sys
import time
from datetime import datetime

import pytest
import requests
from fastapi import HTTPException

import calibration
import core
import engine
import evidence
import judging
import operations
import resolution
import scheduler
import share
from test_v2 import A, enable, login, seed, wire

pytestmark = pytest.mark.usefixtures("isolated")
QUOTE = "An example paragraph for slide 2 of the third test deck"


class Reply:
    headers = {}

    def __init__(self, status=200, body=None):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


def good(text, usage=None):
    body = {"candidates": [{"content": {"parts": [{"text": json.dumps(text)}]}}]}
    if usage:
        body["usageMetadata"] = usage
    return Reply(200, body)


def rows(sql, *args):
    with core.connect() as c:
        return [tuple(r) for r in c.execute(sql, args)]


def count():
    with core.connect() as c:
        return engine.usage(c)["today"]


# ------------------------------------------------------------------- quota
def test_every_request_is_counted(monkeypatch):
    seed()
    enable(monkeypatch)
    with core.connect() as c:
        core.put(c, "rpm", 100)
    sent = []
    reply = [good(wire(3, QUOTE, 2), {"promptTokenCount": 900, "candidatesTokenCount": 80, "thoughtsTokenCount": 20})]

    def post(*a, **k):
        # The row exists before the request leaves, so a crash cannot hide it.
        sent.append(count())
        return reply[0]

    monkeypatch.setattr(requests, "post", post)
    calibration.run_case(1, "alpha", "admin")
    calibration.run_case(1, "beta", "admin")
    assert engine.synthetic()["validated"]
    engine.evaluate(1, "admin")
    engine.evaluate(1, "admin")
    # Direct use of the transport is counted too, and a used ticket is not reused.
    request = {"ps": "PS-2", "text": calibration.sample(1)}
    engine._generate(request, "alpha", "m")
    engine._generate(request, "alpha", "m")
    assert sent == list(range(1, 8)) and count() == 7
    with core.connect() as c:
        q = engine.usage(c)
    assert q["kinds"] == {
        "calibration-alpha": 1, "calibration-beta": 1, "test": 1, "alpha": 3, "beta": 1,
    }
    assert q["provider"]["responses"] == 7 and q["provider"]["tokens"] == 7000
    assert q["provider"]["limit"] is None


def test_failed_requests_and_retries_are_counted(monkeypatch):
    seed()
    enable(monkeypatch)
    with core.connect() as c:
        core.put(c, "rpm", 100)

    def fail(*a, **k):
        raise requests.Timeout()

    for post, outcome in (
        (fail, "timeout"),
        (lambda *a, **k: Reply(500), "http 500"),
        (lambda *a, **k: Reply(200, {}), "invalid reply"),
    ):
        monkeypatch.setattr(requests, "post", post)
        with pytest.raises(HTTPException):
            engine.evaluate(1, "admin")
        assert rows("SELECT outcome FROM api_calls ORDER BY id DESC LIMIT 1") == [(outcome,)]
        with core.connect() as c:
            c.execute("UPDATE teams SET stage='READY_FOR_AI'")
    assert count() == 3
    with core.connect() as c:
        core.put(c, "daily", 3)
    with pytest.raises(HTTPException) as e:
        engine.evaluate(1, "admin")
    assert e.value.status_code == 429 and count() == 3


def test_daily_refusal_waits_for_reset(monkeypatch):
    seed()
    enable(monkeypatch)
    details = [
        {"violations": [{"quotaId": "GenerateRequestsPerMinute", "quotaValue": "15"},
                        {"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "quotaValue": "20"}]},
        {"retryDelay": "34.07s"},
    ]
    monkeypatch.setattr(
        requests, "post", lambda *a, **k: Reply(429, {"error": {"details": details}})
    )
    scheduler.queue("ai", "admin")
    scheduler.tick()
    with core.connect() as c:
        q = engine.usage(c)
        reset = datetime.fromisoformat(q["reset"]).timestamp()
        assert abs(q["cooldown"] - (reset - time.time())) < 5
        assert q["provider"]["limit"]["value"] == "20" and q["today"] == 1
        assert not engine.dispatchable(c)
        c.execute("UPDATE jobs SET due=0")
    scheduler.tick()
    assert count() == 1


def test_outside_requests(monkeypatch):
    admin, e2 = login(), login("e2")
    body = {"count": 5, "note": "Synthetic check on a copy"}
    assert e2.post(A + "/usage/external", json=body).status_code == 403
    assert admin.post(A + "/usage/external", json=dict(body, count=0)).status_code == 400
    assert admin.post(A + "/usage/external", json=body).json() == {"today": 5}
    u = admin.get(A + "/state").json()["usage"]
    assert u["kinds"] == {"external": 5} and u["minute"] == 0 and u["failed"] == 0


# ------------------------------------------------------------- calibration
def test_four_evaluators_score_before_ai_marks(monkeypatch):
    enable(monkeypatch)
    monkeypatch.setattr(
        engine, "_generate",
        lambda t, w, m: evidence.validate_result(json.dumps(wire(3, QUOTE, 2)), t, m),
    )
    people = {u: login(u) for u in core.USERS}
    admin = people["admin"]
    url = A + "/calibration/1/"
    assert admin.post(url + "run", json={"which": "alpha"}).json() == {"sealed": True}
    marks = {"admin": 2, "e2": 2, "e3": 1, "e4": 4}
    for u, m in marks.items():
        view = people[u].get(A + "/calibration").json()
        assert not {"others", "runs", "v3"} & view["samples"][0].keys()
        body = {"ratings": [m] * 7, "note": "Slides two and three checked"}
        assert people[u].post(url + "vote", json=body).is_success
        if u != "admin":
            assert "others" not in people[u].get(A + "/calibration").json()["samples"][0]
    admin_view = admin.get(A + "/calibration").json()
    assert "runs" not in admin_view["samples"][0]
    assert not admin_view["report"]["v4_slots"]
    log = [r["detail"] for r in admin.get(A + "/audit").json() if r["action"] == "CALIBRATION_RUN"]
    assert log == ["Sample 1 / alpha"]
    ref = {"ratings": [2] * 7, "note": "Agreed after discussion"}
    assert admin.post(url + "reference", json=ref).json()["score"] == 40
    r = admin.get(A + "/calibration").json()["report"]
    assert r["v4_error"] == 20 and r["criterion_error"] == [1] * 7
    assert r["criterion_spread"] == [3] * 7
    assert r["evaluators"] == {"admin": 0, "e2": 0, "e3": 20, "e4": 40}
    assert len(r["disagreements"]) == 8 and r["disagreements"][0]["gap"] == 20
    assert people["e4"].get(A + "/calibration").json()["samples"][0]["runs"]["alpha"]["score"] == 60


# --------------------------------------------------- conflicts and recovery
def test_conflict_follows_the_team():
    seed(3)
    with core.connect() as c:
        c.execute("UPDATE teams SET name='Same team' WHERE id IN (1,2)")
        c.execute("UPDATE teams SET owner='e2',eligibility='eligible'")
    judging.action(1, "e2", {"kind": "Conflict of interest", "reason": "Relative on the team"})
    resolution.resolve_duplicate(
        1, "admin", {"action": "supersede", "keep": 2, "reason": "Later entry is current"}
    )
    body = {"ratings": [3] * 7, "note": "Checked every slide"}
    with pytest.raises(HTTPException) as e:
        judging.review(2, "e2", body)
    assert e.value.status_code == 403
    admin = login()
    move = {"owner": "e2", "reason": "Balance the load"}
    assert admin.post(A + "/team/2/assign", json=move).status_code == 409
    operations.assign("admin")
    assert rows("SELECT owner FROM teams WHERE id=2") != [("e2",)]
    judging.review(3, rows("SELECT owner FROM teams WHERE id=3")[0][0], body)


def test_saved_marks_survive_a_crash_without_a_second_run(monkeypatch):
    seed()
    enable(monkeypatch)
    calls = []

    def fake(t, w, m):
        calls.append(w)
        return dict(score=60, ratings=[3] * 7, flags=[], model=m)

    monkeypatch.setattr(engine, "call_gemini", fake)
    scheduler.queue("ai", "admin")
    scheduler.tick()
    scheduler.tick()
    with core.connect() as c:
        c.execute("UPDATE jobs SET status='running'")
    scheduler.recover()
    scheduler.tick()
    assert calls == ["alpha", "beta"] and rows("SELECT status FROM jobs") == [("done",)]


def test_second_server_is_refused(tmp_path):
    code = (
        "import sys;sys.path.insert(0,sys.argv[1]);import core,pathlib,scheduler;"
        "core.DATA=pathlib.Path(sys.argv[2]);scheduler.sole_server().__enter__()"
    )
    args = [sys.executable, "-c", code, str(core.ROOT), str(core.DATA)]
    with scheduler.sole_server():
        r = subprocess.run(args, capture_output=True, text=True, timeout=60)
        assert r.returncode and "Stop it first" in r.stderr
    assert subprocess.run(args, capture_output=True, timeout=60).returncode == 0


# ---------------------------------------------------- upgrade and sharing
def test_counter_columns_are_added_once():
    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE api_calls(id INTEGER PRIMARY KEY, at TEXT, team INTEGER, pass TEXT)")
    c.execute("INSERT INTO api_calls(at,pass) VALUES('2026-12-29','test')")
    from migrations import migrate_calls

    migrate_calls(c)
    migrate_calls(c)
    assert c.execute("SELECT * FROM api_calls").fetchall() == [
        (1, "2026-12-29", None, "test", "", "", None, None)
    ]


def test_share_refuses_public_addresses(monkeypatch, tmp_path):
    class Fake:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def connect(self, where):
            pass

        def getsockname(self):
            return (self.ip, 1)

    monkeypatch.setattr(share.socket, "socket", lambda *a: Fake())
    for ip in ("8.8.8.8", "127.0.0.1", "169.254.1.1"):
        Fake.ip = ip
        with pytest.raises(SystemExit):
            share.address()
    Fake.ip = "192.168.0.5"
    assert share.address() == "192.168.0.5"
    cert, key = share.certificate("192.168.0.5", tmp_path)
    first = share.fingerprint(cert)
    assert len(first) == 95 and share.fingerprint(share.certificate("192.168.0.5", tmp_path)[0]) == first
    monkeypatch.setattr(share, "category", lambda ip: "Public")
    monkeypatch.setattr(sys, "argv", ["share.py"])
    with pytest.raises(SystemExit) as e:
        share.main()
    assert "--trusted" in str(e.value)


# --------------------------------------------------------------- security
# Everything a signed-in evaluator may reach. Any other route must be refused.
EVALUATOR = {
    "/me", "/logout", "/state", "/team/{i}", "/team/{i}/ppt", "/team/{i}/slide/{page}",
    "/team/{i}/review", "/team/{i}/action", "/team/{i}/inspected/{page}",
    "/calibration", "/calibration/{n}/vote",
}


def api_routes():
    import app

    for r in app.app.routes:
        path = getattr(r, "path", "")
        if path.startswith(A) and path not in (A + "/login", A + "/cron/sync"):
            for method in r.methods - {"HEAD"}:
                yield method, path[len(A) :]


def send(client, method, path):
    url = A
    for part in path.split("/")[1:]:
        value = {"{kind}": "complete", "{action}": "generate", "{name}": "assign"}
        url += "/" + (value.get(part, "1") if part.startswith("{") else part)
    if method == "GET":
        return client.get(url).status_code
    files = {"file": ("x.csv", b"x")}
    if path in ("/import", "/team/{i}/preview") or path == "/team/{i}/ppt":
        return client.post(url, files=files).status_code
    return client.post(url, json={}).status_code


def test_every_route_checks_the_role(monkeypatch):
    from fastapi.testclient import TestClient

    import app

    seed()
    routes = list(api_routes())
    assert len(routes) > 40
    anonymous, e2 = TestClient(app.app), login("e2")
    for method, path in routes:
        assert send(anonymous, method, path) == 401, (method, path)
        if path in EVALUATOR and (method, path) != ("POST", "/team/{i}/ppt"):
            continue
        assert send(e2, method, path) == 403, (method, path)
    for method, path in routes:
        # No route changes anything without the CSRF header.
        if method == "POST":
            e2.headers.pop("x-csrf-token", None)
            assert send(e2, method, path) == 403, path


def test_responses_hold_no_secret(monkeypatch):
    seed()
    enable(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "key-never-print")
    pages = []
    for u in ("admin", "e2"):
        c = login(u)
        pages += [c.get(A + p).text for p in ("/state", "/team/1", "/calibration", "/me")]
        if u == "admin":
            pages += [
                c.get(A + "/export/" + k).text
                for k in ("complete", "audit", "submissions", "human", "resolutions")
            ]
    text = "".join(pages)
    for secret in ("key-never-print", core.SECRET, "pbkdf2$", "email_hash", "test-only"):
        assert secret not in text, secret
    seen = login("e2").get(A + "/team/1").json()["team"]
    assert seen["name"] == "Blind review" and not seen["drive_url"] and not seen["repo"]


def test_retry_downloads_a_repaired_file(monkeypatch):
    import pymupdf

    import intake
    import pipeline
    from test_v2 import HEADER, row

    intake.import_rows([HEADER, row()], "admin")
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "A synthetic plan for hospital beds")
        whole = doc.tobytes()
    files = [whole[:100], whole]
    monkeypatch.setattr(pipeline, "download_drive", lambda fid: files.pop(0))
    scheduler.queue("file", "admin")
    scheduler.tick()
    assert rows("SELECT stage FROM teams") == [("PROCESSING_FAILED",)]
    assert scheduler.queue("retry_file", "admin")["queued"] == 1
    scheduler.tick()
    assert rows("SELECT problem,slides FROM teams") == [("", 1)]


def test_second_review_needs_another_person():
    seed()
    owner = rows("SELECT owner FROM teams")[0][0]
    body = {"ratings": [3] * 7, "note": "Checked every slide"}
    judging.review(1, owner, body)
    with pytest.raises(HTTPException) as e:
        judging.review(1, owner, dict(body, second=True))
    assert e.value.status_code == 403 and "independent" in e.value.detail
    assert rows("SELECT second FROM teams") == [(None,)]
