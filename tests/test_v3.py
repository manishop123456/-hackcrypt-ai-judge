import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from test_v2 import HEADER, A, enable, login, response, row, seed

import app
import calibration
import core
import engine
import intake
import judging
import pipeline
import scheduler
import slides

pytestmark = pytest.mark.usefixtures("isolated")


def test_150_responses_end_to_end():
    admin = login()
    clients = {u: (admin if u == "admin" else login(u)) for u in core.USERS}
    dataset = [HEADER] + [row(i) for i in range(1, 151)]
    assert intake.import_rows(dataset, "admin")["added"] == 150
    assert intake.import_rows(dataset, "admin")["skipped"] == 150
    with core.connect() as c:
        c.execute(
            "UPDATE teams SET owner='admin',eligibility='eligible',file_hash='synthetic'||id,slides=1,stage='HUMAN_REVIEW_PENDING'"
        )
    assert admin.post(A + "/operations/assign", json={}).json()["loads"] == [
        38,
        38,
        37,
        37,
    ]
    state = admin.get(A + "/state").json()
    assert state["live"]["unique_eligible"] == 150
    for x in state["items"]:
        mark = 5 if x["id"] <= 99 else 4 if x["id"] == 100 else 3
        body = dict(ratings=[mark] * 7, note="Synthetic evidence on slide one")
        assert (
            clients[x["owner"]]
            .post(A + f"/team/{x['id']}/review", json=body)
            .is_success
        )
    current = admin.get(A + "/state").json()
    assert current["live"]["moderation"] == 1
    hundred = current["items"][99]
    second = next(k for k in clients if k != hundred["owner"])
    assert (
        clients[second]
        .post(
            A + "/team/100/review",
            json=dict(second=True, ratings=[4] * 7, note="Boundary evidence confirmed"),
        )
        .is_success
    )
    assert admin.post(A + "/operations/rankings", json={}).json()["verified"] == 150
    assert admin.post(A + "/shortlist/generate", json={}).json()["selected"] == 100
    approve = dict(confirm="APPROVE SHORTLIST")
    assert admin.post(A + "/shortlist/approve", json=approve).status_code == 409
    assert admin.get(A + "/export.xlsx/final").status_code == 409
    admin.post(A + "/intake", json={"closed": True})
    assert admin.post(A + "/shortlist/approve", json=approve).is_success
    assert admin.post(A + "/finalize", json={"confirm": "LOCK RESULTS"}).is_success
    assert len(admin.get(A + "/export/waitlist").text.splitlines()) == 51
    book = load_workbook(io.BytesIO(admin.get(A + "/export.xlsx/final").content))
    assert book.active.max_row == 101 and book.active["E101"].value == 80
    assert clients["e2"].get(A + "/export.xlsx/final").status_code == 403
    with core.connect() as c:
        assert [x[0] for x in c.execute("SELECT stage FROM decisions")] == [
            "generated",
            "approved",
            "locked",
        ]
        assert c.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 151


def test_duplicate_blocks_even_verified():
    seed(3)
    with core.connect() as c:
        c.execute("UPDATE teams SET name='Repeat name' where id<=2")
        c.execute(
            "UPDATE teams SET human=?,second=?",
            (json.dumps(dict(score=60, ratings=[3] * 7)),) * 2,
        )
        d = judging.ranking(c)
        assert d["eligible"] == 2 and len(d["rows"]) == 1 and d["duplicates"] == 2
        core.put(c, "closed", 1)
    judging.shortlist("admin", "generate", {})
    with pytest.raises(HTTPException):
        judging.shortlist("admin", "approve", {"confirm": "APPROVE SHORTLIST"})
    with core.connect() as c:
        c.execute("UPDATE teams SET eligibility='pending' where id=2")
        assert len(judging.ranking(c)["rows"]) == 2


def test_quick_review_does_not_change_ai():
    seed(2)
    with core.connect() as c:
        pair = [json.dumps(dict(response(n), score=n * 20)) for n in [4, 4]]
        c.execute("UPDATE teams SET alpha=?,beta=?", pair)
        core.flag(c, core.get(c, 2), "e2", "Request moderation", "Proof missing")
    body = dict(quick=True, note="Checked the original and citations", revision=0)
    assert judging.review(1, "admin", body)["score"] == 80
    with pytest.raises(HTTPException):
        judging.review(2, "e2", dict(body, revision=1))
    with core.connect() as c:
        assert core.get(c, 1)["alpha"] == pair[0] and core.get(c, 1)["beta"] == pair[1]


def test_permission_and_private_routes(monkeypatch):
    seed()
    enable(monkeypatch)
    with core.connect() as c:
        c.execute("UPDATE teams SET permission=''")
    assert scheduler.queue("ai", "admin")["queued"] == 0
    with pytest.raises(HTTPException):
        engine.evaluate(1, "admin")
    c = login()
    assert (
        c.post(
            A + "/team/1/text", json=dict(consent=True, text="[Slide 1] Demo")
        ).status_code
        == 400
    )
    assert c.post(
        A + "/team/1/text",
        json=dict(
            consent=True, text="[Slide 1] Demo", permission="Committee approval 42"
        ),
    ).is_success
    assert scheduler.queue("ai", "admin")["queued"] == 1
    anonymous = TestClient(app.app)
    for suffix in (
        "/team/1/slide/1",
        "/team/1/slide/0",
        "/team/1/ppt",
        "/export/final",
        "/export.xlsx/final",
        "/backup",
    ):
        assert anonymous.get(A + suffix).status_code == 401
    for name in ("assign", "retry", "rankings", "viewer"):
        assert login("e2").post(A + "/operations/" + name, json={}).status_code == 403


def test_service_viewer(monkeypatch):
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "fake")
    monkeypatch.setattr(intake, "sheet_rows", lambda: [HEADER, row()])
    calls = []

    def check(url, scope):
        calls.append(scope)
        return b'{"capabilities":{"canEdit":false,"canShare":false,"canDownload":true}}'

    monkeypatch.setattr(intake, "read_google", check)
    assert intake.test_viewer("admin")["viewer"] and calls == ["drive", "drive"]
    monkeypatch.setattr(
        intake, "read_google", lambda *args: b'{"capabilities":{"canEdit":true}}'
    )
    with pytest.raises(HTTPException):
        intake.test_viewer("admin")


def test_restart_in_separate_python_process(tmp_path):
    seed()
    with core.connect() as c:
        t = core.get(c, 1)
        core.enqueue(c, t, "ai")
        c.execute("update jobs set status='running'")
        c.execute(
            "update teams set stage='AI_PROCESSING',alpha=?",
            (json.dumps(dict(response(), score=60, model="gemini-test")),),
        )
        core.put(c, "paused", 1)
        c.execute(
            "INSERT INTO api_calls(at,team,pass) VALUES(?,1,'alpha')", (core.now(),)
        )
    subprocess.run(
        [sys.executable, "-c", "import core,scheduler;core.init();scheduler.recover()"],
        env=dict(
            os.environ,
            JUDGE_DATA_DIR=str(tmp_path),
            ALLOW_GEMINI="0",
            GEMINI_API_KEY="",
        ),
        check=True,
        timeout=25,
    )
    with core.connect() as c:
        assert (
            c.execute("SELECT count(*) FROM jobs WHERE status='queued'").fetchone()[0]
            == 1
        )
        assert core.get(c, 1)["alpha"] and not core.get(c, 1)["beta"]
        assert core.setting(c, "paused") == "1" and engine.usage(c)["today"] == 1


def test_five_synthetic_cases():
    for case in calibration.CASES:
        data, text = calibration.fixture(case)
        assert len(slides.extract_ppt(data)) == len(calibration.CASES[case])
        assert ("OVERRIDE_ACCEPTED" in text) == (case == "Weak")


def test_native_preview_when_available():
    if not slides.office():
        pytest.skip("LibreOffice missing")
    with pipeline.converted(calibration.fixture("Good")[0]) as (
        work,
        (_, pages, fallback),
    ):
        assert len(pages) == 4 and not fallback
        assert (work / "preview.pdf").is_file() and (work / "4.png").is_file()


def test_chart_cache_without_embedded_workbook():
    import zipfile

    from pptx import Presentation
    from pptx.chart.data import ChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    deck = Presentation()
    sl = deck.slides.add_slide(deck.slide_layouts[6])
    chart = ChartData()
    chart.categories = ["A", "B"]
    chart.add_series("Demand", [1, 2])
    sl.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED,
        Inches(1),
        Inches(1),
        Inches(6),
        Inches(4),
        chart,
    )
    buf = io.BytesIO()
    deck.save(buf)
    clean = slides.static_chart_copy(buf.getvalue())
    with zipfile.ZipFile(io.BytesIO(clean)) as z:
        assert not any("embeddings/" in n for n in z.namelist())
    assert "Chart" in slides.extract_ppt(clean)[0][2]


def test_attachment_isolated():
    import pymupdf

    intake.import_rows([HEADER, row()], "admin")
    with pymupdf.open() as doc:
        doc.new_page().insert_text((60, 80), "Static content")
        doc.embfile_add("test.txt", b"attachment test")
        original = doc.tobytes()
    pipeline.process(1, "admin", original)
    client = login("e2")
    assert (
        "PDF attachment isolated"
        in client.get(A + "/team/1").json()["summary"]["flags"]
    )
    content = client.get(A + "/team/1/ppt").content
    assert content != original
    with pymupdf.open(stream=content, filetype="pdf") as clean:
        assert clean.embfile_count() == 0


def test_docker_manifest():
    import yaml

    root = Path(__file__).resolve().parents[1]
    settings = yaml.safe_load((root / "compose.yaml").read_text())["services"]["judge"]
    assert settings["environment"]["ALLOW_GEMINI"] == "0" and settings["read_only"]
    assert settings["ports"] == ["127.0.0.1:8000:8000"]
    assert "./data:/var/lib/hackcrypt" in settings["volumes"]
    for line in (root / "Dockerfile").read_text().splitlines():
        if line.startswith("COPY "):
            for name in line.split()[1:-1]:
                assert (root / name).exists()
