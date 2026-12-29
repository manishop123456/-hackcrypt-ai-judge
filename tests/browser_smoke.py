"""Headless local test with synthetic accounts and data only."""

import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

import pymupdf
import uvicorn
from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
with tempfile.TemporaryDirectory() as temp:
    os.environ.update(
        JUDGE_DATA_DIR=temp,
        ACCOUNTS_JSON=json.dumps({"admin": "test-only", "e2": "test-only"}),
        SESSION_SECRET="x" * 48,
        GEMINI_API_KEY="",
        ALLOW_GEMINI="0",
        ENVIRONMENT="local",
        COOKIE_SECURE="0",
        GOOGLE_APPLICATION_CREDENTIALS="",
    )
    import app
    import core
    import engine
    import intake

    intake.import_rows(
        [
            [
                "Team Name",
                "Timestamp",
                "Selected problem statement",
                "PPT submission link",
            ],
            [
                "Demo",
                "2026-12-28",
                "PS-1",
                "https://drive.google.com/open?id=testfixture1111",
            ],
        ],
        "admin",
    )
    with pymupdf.open() as doc:
        for i in range(2):
            doc.new_page(width=720, height=405).insert_text(
                (50, 100), f"Example deck slide {i + 1}"
            )
        app.pipeline.process(1, "admin", doc.tobytes())
    intake.sheet_rows = lambda: [
        ["Team Name", "Timestamp", "Selected problem statement", "PPT submission link"],
        [
            "Demo",
            "2026-12-28",
            "PS-1",
            "https://drive.google.com/open?id=testfixture1111",
        ],
        [
            "Second",
            "2026-12-28",
            "PS-2",
            "https://drive.google.com/open?id=testfixture2222",
        ],
    ]
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 50), "Second synthetic PDF")
        sample = doc.tobytes()
    app.pipeline.download_drive = lambda _: sample
    engine.discover = lambda: []
    engine.synthetic = lambda: {"validated": True, "criteria": 7}

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app.app, log_level="error"))
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(0.05)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                executable_path=os.getenv("CHROME"), headless=True
            )
            p = browser.new_page(viewport={"width": 1440, "height": 940})
            p.set_default_timeout(15000)
            errors = []
            p.on("pageerror", lambda e: errors.append(str(e)))
            p.on("dialog", lambda d: d.accept())
            p.goto(f"http://127.0.0.1:{port}/hackcrypt/evaluation/")
            p.fill("#pw", "test-only")
            p.click("#login button")
            p.wait_for_selector(".nav")

            def idle():
                p.wait_for_selector("body:not([aria-busy])")

            def nav(key):
                idle()
                p.click('[data-nav="' + key + '"]')
                idle()
                assert p.locator(".nav .active").get_attribute("data-nav") == key
                assert p.evaluate("document.documentElement.scrollWidth<=innerWidth"), (
                    key
                )

            idle()
            assert p.locator(".ops button").count() == 10
            for n in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9):
                p.click("#op" + str(n))
                idle()
                if n == 3:
                    assert "disabled" in p.locator("#toast").inner_text()
                if n == 8:
                    assert p.locator("#rtable").count()
                    nav("overview")
                if n == 9:
                    assert p.locator("#generate").count()
                    nav("overview")
            with core.connect() as c:
                assert c.execute("select count(*) from teams").fetchone()[0] == 2
                assert core.setting(c, "phase") == "generated"
            if os.getenv("SCREEN"):
                p.screenshot(path=os.environ["SCREEN"])
            for key in (
                "engine",
                "people",
                "audit",
                "rankings",
                "final",
                "settings",
                "moderation",
                "queue",
                "submissions",
            ):
                nav(key)
            p.click('[data-team="1"]')
            p.click("#nextteam")
            idle()
            assert "HC-002" in p.locator("h1").inner_text()
            p.click("#prevteam")
            idle()
            p.click("#slidenext")
            p.wait_for_function(
                "document.querySelector('#slidecontent').innerText.includes('slide 2')"
            )
            p.click("#zoomin")
            p.select_option("#eligibility", "eligible")
            p.fill("#eligreason", "Verified synthetic fixture")
            p.click("#eligsave")
            p.wait_for_selector("#reviewform")
            for i in range(7):
                p.select_option("#rate" + str(i), "4")
            p.fill("#reviewnote", "Evidence on both slides reviewed.")
            p.click("#reviewform button[type=submit]")
            idle()
            assert "80.0 / 100" in p.locator(".workspace").inner_text()
            p.set_viewport_size({"width": 390, "height": 844})
            assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")
            for key in ("overview", "settings", "engine", "rankings", "submissions"):
                nav(key)
            p.click("#logout")
            p.wait_for_selector("#login")
            assert not errors, errors
            browser.close()
            print("Desktop, mobile, ten views, PDF controls, review and logout passed.")
    finally:
        server.should_exit = True
        thread.join(timeout=5)
