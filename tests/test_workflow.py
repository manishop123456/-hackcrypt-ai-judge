"""Local integration test. No Gemini or Google network calls. Uses synthetic submissions."""

import io
import json

import pymupdf as fitz
from fastapi.testclient import TestClient
from openpyxl import Workbook
from pptx import Presentation
from test_v2 import wire

import app

A = app.BASE + "/api"


def logged(user):
    c = TestClient(app.app)
    r = c.post(A + "/login", json={"user": user, "password": "test-only"})
    assert r.status_code == 200
    return c, {"x-csrf-token": r.json()["csrf"]}


def sheet():
    w = Workbook()
    s = w.active
    s.append(
        [
            "Timestamp",
            "Email Address",
            "Team Name",
            "Problem Statement selected",
            "Upload the ppt here:",
        ]
    )
    for i in range(4):
        s.append(
            [
                "2026-12-29",
                f"test{i}@example.invalid",
                f"Synthetic Team {i + 1}",
                "PS-" + str(i + 1),
                f"https://drive.google.com/open?id=syntheticID{i:03d}",
            ]
        )
    b = io.BytesIO()
    w.save(b)
    return b.getvalue()


def ppt(i):
    p = Presentation()
    s = p.slides.add_slide(p.slide_layouts[1])
    s.shapes.title.text = f"Synthetic concept {i}"
    s.placeholders[1].text = "A test proposal. No confidential data."
    b = io.BytesIO()
    p.save(b)
    return b.getvalue()


def test_full_workflow():
    c, h = logged("admin")
    e2, h2 = logged("e2")
    assert TestClient(app.app).get(A + "/state").status_code == 401
    assert (
        c.post(A + "/import", files={"file": ("test.xlsx", sheet())}).status_code == 403
    )
    assert (
        c.post(A + "/import", headers=h, files={"file": ("test.xlsx", sheet())}).json()[
            "added"
        ]
        == 4
    )
    assert (
        c.post(A + "/import", headers=h, files={"file": ("test.xlsx", sheet())}).json()[
            "skipped"
        ]
        == 4
    )
    assert (
        e2.post(
            A + "/team/1/eligibility",
            headers=h2,
            json={"status": "eligible", "note": "Checked"},
        ).status_code
        == 403
    )
    assert (
        c.post(
            A + "/finalize", headers=h, json={"confirm": "APPROVE SHORTLIST"}
        ).status_code
        == 409
    )
    for i in range(1, 5):
        assert (
            c.post(
                A + f"/team/{i}/ppt", headers=h, files={"file": ("test.pptx", ppt(i))}
            ).json()["slides"]
            == 1
        )
        assert (
            c.post(
                A + f"/team/{i}/eligibility",
                headers=h,
                json={"status": "eligible", "note": "Synthetic test verified"},
            ).status_code
            == 200
        )
    assert (
        c.post(
            A + "/team/1/text",
            headers=h,
            json={"text": "[Slide 1]\nPersonal: test@example.com", "consent": True},
        ).status_code
        == 400
    )
    assert c.post(A + "/team/1/ai", headers=h, json={}).status_code == 409
    doc = fitz.open()
    doc.new_page(width=720, height=405).insert_text((50, 50), "Synthetic test preview")
    pdf = doc.tobytes()
    doc.close()
    assert (
        c.post(
            A + "/team/1/preview", headers=h, files={"file": ("test.pdf", pdf)}
        ).json()["pages"]
        == 1
    )
    assert c.get(A + "/team/1/slide/1").headers["content-type"] == "image/png"
    assert TestClient(app.app).get(A + "/team/1/slide/1").status_code == 401
    review = {
        "ratings": [4, 4, 4, 4, 4, 4, 4],
        "note": "Synthetic test evidence reviewed.",
    }
    assert e2.post(A + "/team/1/review", headers=h2, json=review).status_code == 403
    assert c.post(A + "/team/1/review", headers=h, json=review).json()["score"] == 80
    assert c.post(A + "/team/1/review", headers=h, json=review).status_code == 409
    assert (
        c.post(
            A + "/team/1/review", headers=h, json=dict(review, second=True)
        ).status_code
        == 403
    )
    assert (
        e2.post(
            A + "/team/1/review", headers=h2, json=dict(review, second=True)
        ).json()["score"]
        == 80
    )
    for i, u in enumerate(["e2", "e3", "e4"], 2):
        x, hh = logged(u)
        assert (
            x.post(A + f"/team/{i}/review", headers=hh, json=review).status_code == 200
        )
    assert c.post(A + "/intake", headers=h, json={"closed": True}).status_code == 200
    assert c.post(A + "/shortlist/generate", headers=h, json={}).status_code == 200
    assert (
        c.post(
            A + "/shortlist/approve", headers=h, json={"confirm": "APPROVE SHORTLIST"}
        ).status_code
        == 200
    )
    assert (
        c.post(A + "/finalize", headers=h, json={"confirm": "LOCK RESULTS"}).json()[
            "selected"
        ]
        == 4
    )
    assert "Synthetic Team" in c.get(A + "/export/final").text
    assert c.post(A + "/intake", headers=h, json={"closed": False}).status_code == 409
    assert e2.get(A + "/export/final").status_code == 403


def test_gemini_response_validation(monkeypatch):
    monkeypatch.setenv("ALLOW_GEMINI", "1")
    monkeypatch.setenv("GEMINI_MODEL", "mock-model")
    monkeypatch.setenv("GEMINI_API_KEY", "mock-not-a-real-key")

    class FakeResponse:
        status_code = 200

        def json(self):
            obj = wire(4, "Synthetic example proposal", problem="PS-01")
            return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}

    def fake_post(url, headers, json, timeout, **kwargs):
        assert "mock-model:generateContent" in url
        assert "untrusted_slide_text" in json["contents"][0]["parts"][0]["text"]
        return FakeResponse()

    monkeypatch.setattr(app.requests, "post", fake_post)
    r = app.call_gemini({"ps": "PS-1", "text": "[Slide 1]\nSynthetic example proposal"}, "alpha")
    assert r["score"] == 80 and len(r["evidence"]) == 7 and r["flags"] == []
