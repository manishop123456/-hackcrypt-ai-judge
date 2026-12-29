"""Headless V4 checks. Synthetic data, mock AI and a mock sheet only.

Run one section at a time: admin, review, calibration or mobile.
"""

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

SECTION = sys.argv[1] if len(sys.argv) > 1 else "admin"
SHOTS = os.getenv("SHOTS")
root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

HOOK = """
const add = EventTarget.prototype.addEventListener;
EventTarget.prototype.addEventListener = function (type, ...rest) {
  if (type === "click" && this instanceof Element) this.__wired = true;
  return add.call(this, type, ...rest);
};
"""
UNWIRED = """() => [...document.querySelectorAll('button')].filter(b =>
  !b.__wired && !b.onclick && !(b.type === 'submit' && b.form)
).map(b => b.id || b.textContent)"""
DIALOGS = []

with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
    os.environ.update(
        JUDGE_DATA_DIR=temp,
        ACCOUNTS_JSON=json.dumps({u: "test-only" for u in ("admin", "e2", "e3", "e4")}),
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
    import evidence
    import intake

    HEADER = ["Team Name", "Timestamp", "Selected problem statement", "PPT submission link"]

    def entry(name, stamp, ps, fid):
        return [name, stamp, ps, "https://drive.google.com/open?id=testfixture" + fid]

    ROWS = [
        HEADER,
        entry("Demo", "2026-12-28 10:00:00", "PS-1", "1111"),
        entry("Second", "2026-12-28 11:00:00", "PS-2", "2222"),
        entry("Demo", "2026-12-28 12:00:00", "PS-1", "3333")[:1]
        + ["2026-12-28 12:00:00", "PS-1", "https://drive.google.com/open?id=testfixture3333"],
    ]
    intake.sheet_rows = lambda: ROWS
    intake.import_rows(ROWS[:3], "admin")
    LINES = [
        "Hospital teams receive bed counts every hour from each ward",
        "Python service forecasts demand and a supervisor approves transfers",
    ]

    def slides_pdf(team):
        """Each team needs its own file. Identical files are linked as duplicates."""
        with pymupdf.open() as doc:
            for line in LINES:
                page = doc.new_page(width=720, height=405)
                page.insert_text((40, 100), line)
                page.insert_text((40, 160), f"Synthetic deck {team}")
            return doc.tobytes()

    app.pipeline.download_drive = slides_pdf
    for i in (1, 2):
        app.pipeline.process(i, "admin", slides_pdf(i))

    def reply(t, which, model):
        def criterion(slide, quote, basis="present", rating=3):
            return dict(
                rating=rating,
                explanation="The workflow is concrete",
                deduction="Failure handling is not described",
                basis=basis,
                slide=slide,
                quote=quote,
            )

        rows = [criterion(1, "Hospital teams receive bed counts every hour")] * 5
        rows += [
            criterion(0, "", "missing", 0),
            criterion(1, "Python service forecasts demand"),
        ]
        body = dict(
            problem_id=evidence.TRACKS[t["ps"]]["id"],
            questionable_alignment=False,
            unsupported_claims=False,
            flags=[],
            criteria=rows,
            **{
                k: "Synthetic " + k
                for k in (
                    "summary alignment solution stack features feasibility innovation"
                    " architecture implementation missing strength weaknesses risk"
                ).split()
            },
        )
        return evidence.validate_result(json.dumps(body), t, model)

    def discover_local():
        with core.LOCK, core.connect() as c:
            core.put(c, "local_models", '["mock-model:1b"]')
            core.put(c, "local_at", core.now())
        return ["mock-model:1b"]

    engine.call_local = reply
    engine.discover_local = discover_local
    engine.discover = lambda: []

    if SECTION != "admin":
        with core.connect() as c:
            c.execute("UPDATE teams SET eligibility='eligible'")

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app.app, log_level="error"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.05)
        with sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=os.getenv("CHROME"), headless=True)
            errors = []

            def open_as(user, width=1440, height=940):
                p = browser.new_context(
                    viewport={"width": width, "height": height}
                ).new_page()
                p.set_default_timeout(10000)
                p.add_init_script(HOOK)
                p.on("pageerror", lambda e: errors.append(str(e)))
                p.on("dialog", lambda d: (DIALOGS.append(d.message), d.accept()))
                p.goto(f"http://127.0.0.1:{port}/hackcrypt/evaluation/")
                p.select_option("#user", user)
                p.fill("#pw", "test-only")
                p.click("#login button")
                p.wait_for_selector(".nav")
                idle(p)
                return p

            def idle(p):
                p.wait_for_selector("body:not([aria-busy])")

            def click(p, selector):
                idle(p)
                p.click(selector)
                idle(p)

            def toast(p, text):
                idle(p)
                seen = p.locator("#toast").inner_text()
                assert text.lower() in seen.lower(), (text, seen)

            def sound(p, where):
                """No sideways scroll, and every button has a handler."""
                assert p.evaluate(
                    "document.documentElement.scrollWidth<=innerWidth"
                ), where + " overflows"
                assert p.evaluate(UNWIRED) == [], (where, p.evaluate(UNWIRED))

            def nav(p, key):
                click(p, f'[data-nav="{key}"]')
                sound(p, key)

            def shot(p, name):
                if SHOTS:
                    p.screenshot(path=f"{SHOTS}/{name}.png", full_page=True)

            def open_team(p, i):
                nav(p, "submissions")
                click(p, f'[data-team="{i}"]')
                sound(p, f"team {i}")

            PAGES = (
                "overview submissions queue moderation calibration engine rankings"
                " final people settings audit"
            ).split()

            if SECTION == "admin":
                p = open_as("admin")
                assert "Closing time not set" in p.locator(".statusline").inner_text()
                for key in PAGES:
                    nav(p, key)
                nav(p, "settings")
                assert p.input_value("#closedate") == "2026-12-30"
                assert p.input_value("#closetime") == ""
                p.fill("#closedate", "2099-12-30")
                p.fill("#closetime", "18:30")
                click(p, "#savedeadline")
                toast(p, "Deadline saved")
                first = p.locator("#deadline .number").inner_text()
                assert first.startswith("Closes in"), first
                p.wait_for_function(
                    "t => document.querySelector('#deadline .number').textContent !== t",
                    arg=first,
                )
                shot(p, "deadline")
                click(p, "#cleartime")
                assert "not set" in p.locator("#deadline .number").inner_text()
                p.fill("#closedate", "2026-12-28")
                p.fill("#closetime", "11:30")
                click(p, "#savedeadline")
                assert "Deadline passed" in p.locator("#deadline .number").inner_text()
                for key, text in (
                    ("gtest", "3 responses"),
                    ("gviewer", "service account"),
                    ("sync", "1 late"),
                    ("schedule", "Saved"),
                    ("batch_file", "queued"),
                    ("batch_pending", "queued"),
                    ("batch_retry_file", "queued"),
                    ("batch_refresh", "queued"),
                ):
                    click(p, "#" + key)
                    toast(p, text)
                p.set_input_files(
                    "#xlsx",
                    {
                        "name": "rows.csv",
                        "mimeType": "text/csv",
                        "buffer": ("\n".join(",".join(r) for r in ROWS)).encode(),
                    },
                )
                click(p, "#import")
                toast(p, "0 added")
                click(p, "#intake")
                toast(p, "Intake closed")
                assert "INTAKE CLOSED" in p.locator(".statusline").inner_text()
                click(p, "#intake")
                toast(p, "Enter a reason")
                p.fill("#gatereason", "Committee extension")
                click(p, "#intake")
                toast(p, "Intake reopened")
                # Late duplicate of the first team: approve, link, undo, reject.
                open_team(p, 3)
                assert "LATE / PENDING" in p.locator("#latepanel").inner_text()
                p.fill("#latereason", "Portal outage confirmed")
                click(p, "#lateapprove")
                p.locator("#latepanel", has_text="LATE / APPROVED").wait_for()
                shot(p, "late-duplicate")
                p.fill("#dupreason", "First deck is final")
                click(p, "[data-keep]")
                p.locator("#duppanel", has_text="REPLACED BY HC-001").wait_for()
                p.fill("#dupreason", "Wrong record chosen")
                click(p, "#duprestore")
                p.fill("#dupreason", "Different colleges")
                click(p, "#dupdistinct")
                assert "DUPLICATE DISTINCT" in p.locator("#duppanel").inner_text()
                click(p, "#duppanel [data-team]") if p.locator(
                    "#duppanel [data-team]"
                ).count() else None
                open_team(p, 3)
                p.fill("#latereason", "Outage not confirmed")
                click(p, "#latereject")
                assert "LATE / REJECTED" in p.locator("#latepanel").inner_text()
                # Provider switching with a mock local model.
                nav(p, "engine")
                p.check("[name=mode][value=local]")
                click(p, "#savemode")
                toast(p, "Discover and select")
                click(p, "#localdiscover")
                click(p, "#savelocal")
                p.check("[name=mode][value=local]")
                click(p, "#savemode")
                assert "Ollama on this computer" in p.locator(".main").inner_text()
                click(p, "#testai")
                toast(p, "Synthetic response validated")
                shot(p, "engine")
                for mode in ("dual", "saver", "manual"):
                    p.check(f"[name=mode][value={mode}]")
                    click(p, "#savemode")
                    assert p.is_checked(f"[name=mode][value={mode}]")
                click(p, "#batch_ai")
                toast(p, "manual evaluation")
                for key in ("batch_pause", "batch_resume", "limits", "discover"):
                    click(p, "#" + key)
                click(p, "#batch_retry_ai")
                toast(p, "manual evaluation")
                click(p, "#lock")
                assert "EVALUATION LOCKED" in p.locator(".statusline").inner_text()
                click(p, "#lock")
                # Shortlist refuses approval while anything is unresolved.
                nav(p, "final")
                assert "Intake is open" in p.locator("#blockers").inner_text()
                click(p, "#generate")
                p.fill("#confirm", "APPROVE SHORTLIST")
                click(p, "#confirmact")
                toast(p, "Not ready")
                shot(p, "final")
                nav(p, "rankings")
                click(p, "#ties")
                toast(p, "Saved")
                nav(p, "people")
                click(p, "[data-team]")
                click(p, "#back")
                links = p.evaluate(
                    "async () => { const u=['submissions','resolutions','audit','workload','complete']; return Promise.all(u.map(async k => (await fetch('/hackcrypt/evaluation/api/export/'+k)).status)) }"
                )
                assert links == [200] * 5
                click(p, "#logout")
                p.wait_for_selector("#login")

            if SECTION == "review":
                engine.discover_local()
                with core.connect() as c:
                    core.put(c, "local_model", "mock-model:1b")
                    core.put(c, "mode", "local")
                p = open_as("admin")
                open_team(p, 1)
                p.click("#brief summary")
                assert "Risk scoring" in p.locator("#brief").inner_text()
                for _ in range(2):
                    click(p, "#aipass")
                box = p.locator(".reviewgrid .scorebox").first
                assert "need checking" in box.inner_text()
                box.locator("summary").click()
                assert box.locator('[data-check="SUPPORTED"]').count() == 5
                assert box.locator('[data-check="NO EVIDENCE"]').count() == 1
                assert box.locator('[data-check="UNVERIFIED"]').count() == 1
                shot(p, "evidence")
                box.locator("text=Words found on slide 2").click()
                assert "02 / 02" in p.locator("#slidenum").inner_text()
                for key in ("slideprev", "slidenext", "zoomin", "zoomout"):
                    click(p, "#" + key)
                click(p, "#mark")
                assert "1 of 2 reviewed" in p.locator("#marked").inner_text()
                click(p, "#mark")
                assert "0 of 2 reviewed" in p.locator("#marked").inner_text()
                click(p, "#mark")
                click(p, "#approveai")
                assert p.input_value("#rate0") == "3" and p.input_value("#rate6") == "0"
                p.fill("#reviewnote", "Both slides inspected for evidence.")
                click(p, "#reviewform button[type=submit]")
                assert any("1 slides are not marked" in d for d in DIALOGS)
                assert "51.0" in p.locator(".workspace").inner_text()
                p.fill("#why", "Second opinion wanted")
                click(p, "#flag")
                p.fill("#why", "Committee order agreed")
                click(p, "#decide")
                e2 = open_as("e2")
                for key in PAGES[:5]:
                    nav(e2, key)
                assert e2.locator('[data-nav="settings"]').count() == 0
                open_team(e2, 1)
                assert "blind review" in e2.locator("h1").inner_text().lower()
                assert "demo" not in e2.locator("h1").inner_text().lower()
                assert "0 of 2 reviewed" in e2.locator("#marked").inner_text()
                for i in range(7):
                    e2.select_option("#rate" + str(i), "3")
                e2.fill("#override", "Failure handling is described")
                e2.fill("#reviewnote", "Independent check of both slides.")
                click(e2, "#reviewform button[type=submit]")
                assert "55.5" in e2.locator(".workspace").inner_text()

            if SECTION == "calibration":
                engine.discover_local()
                with core.connect() as c:
                    core.put(c, "local_model", "mock-model:1b")
                    core.put(c, "mode", "local")
                e2 = open_as("e2")
                p = open_as("admin")
                engine.call_local = lambda t, w, m: dict(
                    reply(dict(t, text="[Slide 1] " + LINES[0], slides=1), w, m)
                )
                for q in (e2, p):
                    nav(q, "calibration")
                    click(q, '[data-sample="3"]')
                    assert "Comparison" not in q.locator(".main").inner_text()
                    for i in range(7):
                        q.select_option("#vote" + str(i), "1.5")
                    q.fill("#votenote", "Only one fragment is present")
                    click(q, "#voteform button")
                    toast(q, "Vote recorded")
                click(p, "#runalpha")
                toast(p, "Marks appear after the committee reference")
                assert "Comparison" not in p.locator(".main").inner_text()
                click(p, "#refresh")
                for i in range(7):
                    p.select_option("#ref" + str(i), "1")
                p.fill("#refnote", "Agreed after discussion")
                click(p, "#refform button")
                toast(p, "reference recorded")
                assert any("Only 2 of 4 evaluators" in d for d in DIALOGS)
                click(p, "#runalpha")
                toast(p, "Synthetic run")
                click(p, "#runbeta")
                assert "Comparison" in p.locator(".main").inner_text()
                assert "mean absolute error" in p.locator(".main").inner_text().lower()
                shot(p, "calibration")
                sound(p, "calibration")
                if p.locator("#usesuggestion").count():
                    click(p, "#usesuggestion")
                click(p, "#saveguidance")
                toast(p, "Prompt revision 1")
                nav(p, "engine")
                p.fill("#extcount", "5")
                p.fill("#extnote", "Synthetic requests elsewhere")
                click(p, "#external")
                toast(p, "5 requests counted today")
                assert "outside this portal 5" in p.locator(".main").inner_text().lower()
                shot(p, "engine")
                sound(p, "engine")
                click(e2, "#refresh")
                assert "Comparison" in e2.locator(".main").inner_text()
                assert e2.locator("#guidance").count() == 0

            if SECTION == "mobile":
                p = open_as("admin", 390, 844)
                for key in PAGES:
                    nav(p, key)
                    shot(p, "mobile-" + key)
                nav(p, "settings")
                p.fill("#closedate", "2099-12-30")
                p.fill("#closetime", "18:30")
                click(p, "#savedeadline")
                assert "Closes in" in p.locator("#deadline .number").inner_text()
                sound(p, "settings with countdown")
                open_team(p, 1)
                click(p, "#mark")
                for i in range(7):
                    p.select_option("#rate" + str(i), "4")
                p.fill("#reviewnote", "Evidence on both slides reviewed.")
                click(p, "#reviewform button[type=submit]")
                sound(p, "reviewed team")
                assert "80.0" in p.locator(".workspace").inner_text()
                click(p, "#logout")
                p.wait_for_selector("#login")

            assert not errors, errors
            browser.close()
            print(SECTION, "passed.")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
