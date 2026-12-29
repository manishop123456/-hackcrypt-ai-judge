import json
import os
import secrets
import sqlite3
import tempfile
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests as requests
from fastapi import File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from starlette.background import BackgroundTask

import calibration
import deadline
import engine
import intake
import judging
import operations
import pipeline
import resolution
import scheduler
import slides
from core import (
    ACCOUNTS,
    BASE,
    CLOUD,
    DATA,
    DB,
    LOCK,
    MAX,
    PS,
    ROOT,
    RUBRIC,
    SECRET,
    USERS,
    WEB,
    all_rows,
    app,
    audit,
    bootstrap,
    connect,
    get,
    guard,
    mutable,
    public_row,
    put,
    reason_text,
    safe_compare,
    setting,
    sign,
)
from engine import call_gemini as call_gemini
from passwords import verify
from tracks import SOURCE, TRACKS, VERIFIED

if CLOUD:
    from cloud import config, storage, tasks

bootstrap()
attempts = defaultdict(list)
# Signed file links open on the private storage address. Only the hosted site needs it.
FILES = " " + config.origin() if CLOUD else ""
CSP = (
    "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
    f"connect-src 'self'{FILES}; frame-src 'self'{FILES}; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'"
)


@app.exception_handler(RequestValidationError)
async def invalid_request(req, exc):
    return JSONResponse({"detail": "Invalid request fields"}, status_code=422)


def auth(req, admin=False, write=False):
    if not SECRET or len(SECRET) < 32 or not ACCOUNTS:
        raise HTTPException(503, "Run python setup.py and restart.")
    try:
        p, s = req.cookies.get("hc_session", "").rsplit(".", 1)
        u, exp, nonce = p.split(":")
        if not safe_compare(s, sign(p)) or int(exp) <= time.time() or u not in ACCOUNTS:
            raise ValueError()
        with connect() as c:
            if not c.execute(
                "SELECT 1 FROM sessions WHERE token=? AND login=?", (sign(nonce), u)
            ).fetchone():
                raise ValueError()
    except Exception:
        raise HTTPException(401, "Sign in required")
    if admin and u != "admin":
        raise HTTPException(403, "Administrator only")
    if write and not safe_compare(
        req.headers.get("x-csrf-token", ""), sign("csrf:" + p)
    ):
        raise HTTPException(403, "Invalid CSRF token")
    return u


@app.middleware("http")
async def headers(req, call_next):
    if req.method == "POST":
        size = req.headers.get("content-length", "")
        if not size.isdigit() or int(size) > (
            MAX + 65536
            if req.headers.get("content-type", "").startswith("multipart/")
            else 200000
        ):
            return JSONResponse(
                {"detail": "Missing length or request too large"}, status_code=413
            )
    r = await call_next(req)
    r.headers["Cache-Control"] = "no-store"
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["X-Frame-Options"] = "DENY"
    r.headers["Referrer-Policy"] = "no-referrer"
    r.headers["Content-Security-Policy"] = CSP
    if os.getenv("VERCEL"):
        r.headers["Strict-Transport-Security"] = "max-age=31536000"
    return r


@app.get("/")
def root():
    return Response(status_code=307, headers={"Location": BASE + "/"})


@app.get(BASE)
@app.get(BASE + "/")
def home():
    return HTMLResponse((ROOT / "static/index.html").read_text(encoding="utf8"))


def client_host(req):
    # Vercel sets this header itself and overwrites any value a visitor sends.
    if os.getenv("VERCEL"):
        return req.headers.get("x-vercel-forwarded-for", "unknown").split(",")[0].strip()
    return req.client.host if req.client else "local"


def count_attempt(c, host):
    """Allow ten failed sign-ins a minute from one address."""
    if CLOUD:
        c.execute("DELETE FROM login_attempts WHERE at<?", (time.time() - 60,))
        used = c.execute(
            "SELECT count(*) FROM login_attempts WHERE host=?", (sign("host:" + host),)
        ).fetchone()[0]
    else:
        attempts[host] = [at for at in attempts[host] if time.time() - at < 60]
        used = len(attempts[host])
    if used >= 10:
        raise HTTPException(429, "Too many failed logins. Wait a minute.")
    if CLOUD:
        c.execute(
            "INSERT INTO login_attempts VALUES(?,?)", (sign("host:" + host), time.time())
        )
    else:
        attempts[host].append(time.time())


def clear_attempts(c, host):
    if CLOUD:
        c.execute("DELETE FROM login_attempts WHERE host=?", (sign("host:" + host),))
    else:
        attempts[host] = []


@app.post(BASE + "/api/login")
def login(body: dict, req: Request):
    if not SECRET or len(SECRET) < 32 or not ACCOUNTS:
        raise HTTPException(503, "Run python setup.py first.")
    u = str(body.get("user", ""))
    pw = str(body.get("password", ""))
    host = client_host(req)
    with LOCK, connect() as c:
        count_attempt(c, host)
        row = c.execute(
            "select password_hash from users where login=?", (u,)
        ).fetchone()
    if not row or u not in ACCOUNTS or not verify(pw, row[0]):
        with connect() as c:
            audit(c, "anonymous", None, "LOGIN_FAILED")
        raise HTTPException(401, "Incorrect credentials")
    nonce = secrets.token_hex(16)
    with LOCK, connect() as c:
        clear_attempts(c, host)
        c.execute("DELETE FROM sessions WHERE expires<=?", (time.time(),))
        c.execute(
            "INSERT INTO sessions VALUES(?,?,?)",
            (sign(nonce), u, int(time.time() + 28800)),
        )
        audit(c, u, None, "LOGIN")
    p = f"{u}:{int(time.time() + 8 * 3600)}:{nonce}"
    r = JSONResponse({"user": u, "csrf": sign("csrf:" + p)})
    r.set_cookie(
        "hc_session",
        p + "." + sign(p),
        httponly=True,
        samesite="strict",
        secure=WEB
        or os.getenv("COOKIE_SECURE") == "1"
        or os.getenv("ENVIRONMENT") == "production",
        max_age=28800,
        path=BASE,
    )
    return r


@app.get(BASE + "/api/me")
def me(req: Request):
    u = auth(req)
    p = req.cookies["hc_session"].rsplit(".", 1)[0]
    return {"user": u, "csrf": sign("csrf:" + p)}


@app.post(BASE + "/api/logout")
def logout(req: Request):
    u = auth(req, write=True)
    with connect() as c:
        c.execute(
            "DELETE FROM sessions WHERE token=?",
            (sign(req.cookies["hc_session"].split(":")[2].split(".")[0]),),
        )
        audit(c, u, None, "LOGOUT")
    r = JSONResponse({"ok": True})
    r.delete_cookie("hc_session", path=BASE)
    return r


@app.post(BASE + "/api/team/{i}/eligibility")
def eligibility(i: int, req: Request, body: dict):
    u = auth(req, admin=True, write=True)
    status = body.get("status")
    note = reason_text(body.get("note"))
    if status not in ["pending", "eligible", "excluded"] or not note:
        raise HTTPException(400, "Choose eligibility and supply a reason.")
    with LOCK, connect() as c:
        t = get(c, i)
        guard(c, t, body)
        if status != "excluded" and t["superseded_by"]:
            raise HTTPException(409, "Restore this replaced record first.")
        if status == "eligible" and t["late"] in (1, 3):
            raise HTTPException(409, "Approve this late entry first.")
        c.execute(
            "UPDATE teams SET revision=revision+1,eligibility=?,eligibility_note=? WHERE id=?",
            (status, note, i),
        )
        audit(c, u, i, "ELIGIBILITY", status + ": " + note)
    return {"ok": True}


@app.get(BASE + "/api/audit")
def logs(req: Request):
    auth(req, admin=True)
    with connect() as c:
        return [
            dict(r) for r in c.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 200")
        ]


app.router.lifespan_context = scheduler.lifespan
# Vercel refuses responses above 4.5 MB.
HOSTED_LIMIT = 4_000_000
API = BASE + "/api"


@app.get(API + "/state")
def state(req: Request):
    u = auth(req)
    with connect() as c:
        rows = judging.items(c)
        if u != "admin":
            for x in rows:
                x["name"] = "Blind review"
        auto = setting(c, "auto") == "1"
        ai_ready, ai_reason = engine.available(c)
        status = dict(
            ai=dict(
                mode=engine.mode(c),
                ready=ai_ready,
                reason=ai_reason,
                locked=setting(c, "evaluation_lock") == "1",
            ),
            deadline=deadline.status(c),
            items=rows,
            workload=judging.workload(rows),
            rubric=RUBRIC,
            ps=PS,
            closed=setting(c, "closed") == "1",
            frozen=setting(c, "frozen") == "1",
            target=100,
            final_count=c.execute("SELECT count(*) FROM final").fetchone()[0],
            gemini=engine.allowed(c) and os.getenv("ALLOW_GEMINI") == "1",
            google=setting(c, "google", "untested"),
            responses=c.execute("SELECT count(*) FROM responses").fetchone()[0],
            usage=engine.usage(c),
            today=(datetime.now(timezone.utc) + timedelta(hours=5, minutes=30))
            .date()
            .isoformat(),
            jobs=dict(c.execute("select status,count(*) from jobs group by status")),
            paused=setting(c, "paused") == "1",
        )
        if WEB:
            remote = tasks.worker(c)
            status["worker"] = dict(online=remote["online"], age=remote["age"])
            status["gemini"] = remote["gemini"]
        if u == "admin":
            status.update(
                mode=intake.source_mode(),
                models=json.loads(setting(c, "models", "[]")),
                model=engine.model_id(c),
                confirmed=engine.allowed(c),
                tested=setting(c, "tested", "Untested"),
                models_at=setting(c, "models_at"),
                auto=auto,
                interval=int(setting(c, "interval", 5)),
                process_auto=setting(c, "process_auto") == "1",
                last_sync=setting(c, "last_sync"),
                next_sync=float(setting(c, "next_sync", 0))
                if auto and not status["frozen"]
                else None,
                local_models=json.loads(setting(c, "local_models", "[]")),
                local_model=setting(c, "local_model"),
                local_at=setting(c, "local_at"),
                local_tested=setting(c, "local_tested", "Untested"),
                new_count=int(setting(c, "new_count", 0)),
                history=[
                    dict(r)
                    for r in c.execute(
                        "select * from sync_history order by id desc limit 25"
                    )
                ],
                office=remote["office"] if WEB else bool(slides.office()),
                storage=CLOUD or os.access(DATA, os.W_OK),
                db_size=c.execute(
                    "SELECT pg_database_size(current_database())"
                ).fetchone()[0]
                if CLOUD
                else DB.stat().st_size,
                queue=[
                    dict(r)
                    for r in c.execute(
                        "SELECT * FROM jobs ORDER BY status='running' DESC,status='queued' DESC,id DESC LIMIT 50"
                    )
                ],
            )
        from collections import Counter

        status["unique_names"] = len({intake.normalize(t["name"]) for t in all_rows(c)})
        status["timeline"] = dict(
            Counter(
                intake.stamp(r[0] or "")[:10]
                for r in c.execute("SELECT submitted FROM responses")
            )
        )
        status["downloaded"] = sum(
            bool(x["has_file"] or pipeline.waiting(x))
            for x in rows
        )
        status["live"] = operations.metrics(c, rows, status["usage"])
        return status


@app.get(API + "/team/{i}")
def detail(i: int, req: Request):
    u = auth(req)
    with connect() as c:
        t = get(c, i)
        s = next(x for x in judging.items(c) if x["id"] == i)
        if u != "admin":
            s["name"] = "Blind review"
        team = public_row(t, u)
        if u == "admin":
            team["suggested"] = engine.redact(t)
        else:
            team.pop("cleared", None)
            team.pop("permission", None)
        images, pdf, fallback = pipeline.preview_state(t)
        return dict(
            team=team,
            summary=s,
            brief=TRACKS.get(t["ps"]),
            brief_source=dict(url=SOURCE, verified=VERIFIED),
            inspected=judging.pages_seen(c, t, u),
            group=resolution.group(c, i) if u == "admin" else [],
            resolutions=resolution.history(c, i) if u == "admin" else [],
            preview=images,
            pdf=pdf,
            fallback=fallback,
            pages=[
                dict(r)
                for r in c.execute(
                    "SELECT * FROM slides WHERE team=? AND version=? ORDER BY page",
                    (i, t["version"]),
                )
            ],
            history=[
                dict(r)
                for r in c.execute(
                    "SELECT * FROM evaluations WHERE team=? ORDER BY id DESC", (i,)
                )
            ],
            flags=[
                dict(r)
                for r in c.execute(
                    "SELECT * FROM flags WHERE team=? ORDER BY id DESC", (i,)
                )
            ],
            versions=[
                r[0]
                for r in c.execute(
                    "SELECT version,snapshot FROM versions WHERE team=? ORDER BY version DESC",
                    (i,),
                )
                if json.loads(r[1])["file_hash"]
            ],
        )


@app.post(API + "/import")
def upload_sheet(req: Request, file: UploadFile = File(...)):
    u = auth(req, True, True)
    b = file.file.read(MAX + 1)
    if len(b) > MAX:
        raise HTTPException(413, "File too large")
    try:
        rows = intake.parse_rows(b, (file.filename or "").lower().endswith(".xlsx"))
    except Exception:
        raise HTTPException(400, "Unreadable or unsafe workbook. Use CSV or XLSX.")
    return intake.synchronize(u, "upload", rows)


@app.post(API + "/sync")
def sync(req: Request):
    return intake.synchronize(auth(req, True, True))


@app.post(API + "/test-google")
def test_google(req: Request):
    return intake.synchronize(auth(req, True, True), "test")


@app.post(API + "/team/{i}/ppt")
def upload(
    i: int, req: Request, file: UploadFile = File(...), version: int | None = None
):
    u = auth(req, True, True)
    data = file.file.read(MAX + 1)
    if WEB:
        return tasks.upload("deck", u, i, data, version)
    return pipeline.process(i, u, data, version)


def large_kind(kind):
    if not WEB or kind not in ("deck", "preview"):
        raise HTTPException(404, "Not found")
    return kind


@app.post(API + "/team/{i}/upload-link/{kind}")
def upload_link(i: int, kind: str, req: Request):
    """A hosted request is limited to 4.5 MB, so larger files go straight to storage."""
    auth(req, True, True)
    with connect() as c:
        mutable(c)
        get(c, i)
        if not tasks.worker(c)["online"]:
            raise HTTPException(503, tasks.OFFLINE)
    key = storage.incoming(i, large_kind(kind))
    return {"key": key, "url": storage.upload_link(storage.DECKS, key)}


@app.post(API + "/team/{i}/uploaded/{kind}")
def uploaded(i: int, kind: str, req: Request, body: dict):
    u = auth(req, True, True)
    if not storage.issued(i, large_kind(kind), body.get("key")):
        raise HTTPException(400, "Unknown upload")
    return tasks.call(kind, u, i=i, key=body["key"], version=body.get("version"))


@app.post(API + "/team/{i}/drive")
def drive(i: int, req: Request, version: int | None = None):
    u = auth(req, True, True)
    if WEB:
        return tasks.call("drive", u, i=i, version=version)
    return pipeline.process(i, u, version=version, refresh=True)


@app.get(API + "/team/{i}/ppt")
def download(i: int, req: Request, version: int | None = None):
    auth(req)
    with connect() as c:
        t = get(c, i)
        if version and version != t["version"]:
            row = c.execute(
                "SELECT snapshot FROM versions WHERE team=? AND version=?", (i, version)
            ).fetchone()
            if not row:
                raise HTTPException(404, "Unknown version")
            t = json.loads(row[0])
        isolated = c.execute(
            "SELECT 1 FROM slides WHERE team=? AND version=? AND (visuals LIKE '%PDF attachment isolated%' OR visuals LIKE '%Embedded workbook%')",
            (i, t["version"]),
        ).fetchone()
        if CLOUD:
            if not t["file_hash"]:
                raise HTTPException(404, "File missing")
            if isolated:
                return RedirectResponse(
                    storage.link(
                        storage.PREVIEWS,
                        storage.page_key(t, 0),
                        f"HC-{i}-safe-preview.pdf",
                    ),
                    302,
                )
            return RedirectResponse(
                storage.link(
                    storage.DECKS,
                    storage.original_key(t),
                    f"HC-{i:03d}-v{t['version']}.{t['kind']}",
                ),
                302,
            )
        if isolated:
            safe = pipeline.previews(t) / "preview.pdf"
            if not safe.is_file():
                raise HTTPException(404, "Safe preview unavailable.")
            return FileResponse(
                safe, filename=f"HC-{i}-safe-preview.pdf", media_type="application/pdf"
            )
        p = pipeline.original(t)
        if not t["file_hash"] or not p.is_file():
            raise HTTPException(404, "File missing")
        return FileResponse(
            p,
            filename=f"HC-{i:03d}-v{t['version']}.{t['kind']}",
            media_type="application/octet-stream",
        )


@app.post(API + "/team/{i}/preview")
def preview(
    i: int, req: Request, file: UploadFile = File(...), version: int | None = None
):
    u = auth(req, True, True)
    data = file.file.read(MAX + 1)
    if WEB:
        return tasks.upload("preview", u, i, data, version)
    return pipeline.upload_preview(i, u, data, version)


@app.get(API + "/team/{i}/slide/{page}")
def slide(i: int, page: int, req: Request, version: int | None = None):
    auth(req)
    with connect() as c:
        t = get(c, i)
    if version and version != t["version"]:
        raise HTTPException(409, "Refresh evidence.")
    if CLOUD:
        if not t["file_hash"] or not 0 <= page <= t["slides"]:
            raise HTTPException(404, "Preview unavailable.")
        if not page:
            return RedirectResponse(
                storage.link(
                    storage.PREVIEWS, storage.page_key(t, 0), f"HC-{i}-preview.pdf"
                ),
                302,
            )
        data = storage.get(storage.PREVIEWS, storage.page_key(t, page))
        if data is None:
            raise HTTPException(404, "Preview unavailable.")
        if len(data) > HOSTED_LIMIT:
            return RedirectResponse(
                storage.link(storage.PREVIEWS, storage.page_key(t, page)), 302
            )
        return Response(data, media_type="image/png")
    p = pipeline.previews(t) / (f"{page}.png" if page else "preview.pdf")
    if not t["file_hash"] or not 0 <= page <= t["slides"] or not p.is_file():
        raise HTTPException(404, "Preview unavailable.")
    return FileResponse(
        p,
        media_type="image/png" if page else "application/pdf",
        filename=None if page else f"HC-{i}-preview.pdf",
    )


@app.post(API + "/team/{i}/text")
def clearance(i: int, req: Request, body: dict):
    u = auth(req, True, True)
    text = str(body.get("text", "")).strip()
    approved = body.get("consent") is True
    with LOCK, connect() as c:
        t = get(c, i)
        guard(c, t, body)
        if t["human"] or t["alpha"] or t["stage"] == "AI_PROCESSING":
            raise HTTPException(409, "Evidence already in review.")
        if not t["file_hash"]:
            raise HTTPException(409, "Load the original file first.")
        if approved:
            engine.check_clearance(t, text)
        permission = reason_text(body.get("permission"), 8) if approved else ""
        c.execute(
            "UPDATE teams SET permission=?,cleared=?,consent=?,stage=?,revision=revision+1 WHERE id=?",
            (
                permission,
                text,
                int(approved),
                "READY_FOR_AI" if approved else "AWAITING_AI_PERMISSION",
                i,
            ),
        )
        audit(
            c,
            u,
            i,
            "TEXT_REVIEW",
            "Version "
            + str(t["version"])
            + " cleared "
            + str(approved)
            + " "
            + permission,
        )
    return {"ok": True}


@app.post(API + "/team/{i}/ai")
def ai(i: int, req: Request, body: dict):
    u = auth(req, True, True)
    if WEB:
        return tasks.call("ai", u, i=i, version=body.get("version"))
    return engine.evaluate(i, u, body.get("version"))


@app.post(API + "/team/{i}/review")
def review(i: int, req: Request, body: dict):
    return judging.review(i, auth(req, write=True), body)


@app.post(API + "/team/{i}/action")
def action(i: int, req: Request, body: dict):
    return judging.action(i, auth(req, write=True), body)


@app.post(API + "/team/{i}/assign")
def assign(i: int, req: Request, body: dict):
    u = auth(req, True, True)
    owner = body.get("owner")
    reason = reason_text(body.get("reason"))
    if owner not in USERS or not reason:
        raise HTTPException(400, "Reviewer and reason required")
    with LOCK, connect() as c:
        t = get(c, i)
        guard(c, t, body)
        if t["human"] or judging.conflicted(c, i, owner):
            raise HTTPException(409, "Reviewed or conflicted assignment")
        c.execute("UPDATE teams SET revision=revision+1,owner=? WHERE id=?", (owner, i))
        audit(c, u, i, "REASSIGNED", owner + " " + reason)
    return {"ok": True}


@app.post(API + "/models")
def models(req: Request):
    u = auth(req, True, True)
    return tasks.call("models", u) if WEB else engine.discover()


@app.post(API + "/test-ai")
def test_ai(req: Request):
    u = auth(req, True, True)
    return tasks.call("test_ai", u) if WEB else engine.test_provider()


@app.post(API + "/usage/external")
def external_usage(req: Request, body: dict):
    return engine.record_external(auth(req, True, True), body)


@app.post(API + "/local-models")
def local_models(req: Request):
    u = auth(req, True, True)
    return tasks.call("local_models", u) if WEB else engine.discover_local()


@app.post(API + "/deadline")
def save_deadline(req: Request, body: dict):
    return intake.set_deadline(auth(req, True, True), body)


@app.post(API + "/team/{i}/late")
def late(i: int, req: Request, body: dict):
    return resolution.decide_late(i, auth(req, True, True), body)


@app.post(API + "/team/{i}/duplicate")
def duplicate(i: int, req: Request, body: dict):
    return resolution.resolve_duplicate(i, auth(req, True, True), body)


@app.post(API + "/team/{i}/second-pass")
def second_pass(i: int, req: Request, body: dict):
    return engine.request_second(i, auth(req, True, True), body)


@app.post(API + "/team/{i}/inspected/{page}")
def inspected(i: int, page: int, req: Request, body: dict):
    return judging.inspect_page(i, page, auth(req, write=True), body)


@app.get(API + "/calibration")
def calibration_view(req: Request):
    u = auth(req)
    with connect() as c:
        return calibration.workspace(c, u)


@app.post(API + "/calibration/guidance")
def calibration_guidance(req: Request, body: dict):
    return calibration.set_guidance(auth(req, True, True), body)


@app.post(API + "/calibration/{n}/vote")
def calibration_vote(n: int, req: Request, body: dict):
    return calibration.vote(n, auth(req, write=True), body)


@app.post(API + "/calibration/{n}/reference")
def calibration_reference(n: int, req: Request, body: dict):
    return calibration.reference(n, auth(req, True, True), body)


@app.post(API + "/calibration/{n}/run")
def calibration_run(n: int, req: Request, body: dict):
    u = auth(req, True, True)
    if WEB:
        return tasks.call("calibration", u, n=n, which=body.get("which"))
    return calibration.run_case(n, body.get("which"), u)


@app.post(API + "/queue/{kind}")
def batch(req: Request, kind: str):
    return scheduler.queue(kind, auth(req, True, True))


@app.post(API + "/settings")
def settings(req: Request, body: dict):
    u = auth(req, True, True)
    # The confirmation is tied to the Gemini key, which only the worker holds.
    confirm = engine.confirmation
    if WEB and "model" in body and body.get("free") is True:
        token = tasks.call("confirm", u, model=str(body["model"]))

        def confirm(_model):
            return token

    with LOCK, connect() as c:
        mutable(c)
        for key, options in [
            ("interval", (5, 10, 15, 30)),
            ("rpm", range(1, 1001)),
            ("daily", range(1, 100001)),
        ]:
            if key in body:
                if type(body[key]) != int or body[key] not in options:
                    raise HTTPException(400, "Invalid " + key)
                put(c, key, body[key])
        for key in ("auto", "process_auto", "evaluation_lock"):
            if key in body:
                put(c, key, int(body[key] is True))
        if "local_model" in body:
            if body["local_model"] not in json.loads(setting(c, "local_models", "[]")):
                raise HTTPException(400, "Choose an installed Ollama model.")
            put(c, "local_model", body["local_model"])
            put(c, "local_tested", "Untested")
        if "mode" in body:
            if body["mode"] not in engine.MODES:
                raise HTTPException(400, "Choose a listed evaluation mode.")
            if body["mode"] == "local" and not setting(c, "local_model"):
                raise HTTPException(409, "Discover and select an Ollama model first.")
            put(c, "mode", body["mode"])
        if "auto" in body or "interval" in body:
            put(c, "next_sync", time.time() + int(setting(c, "interval", 5)) * 60)
        if "model" in body:
            if (
                body["model"] not in json.loads(setting(c, "models", "[]"))
                or body.get("free") is not True
            ):
                raise HTTPException(
                    400, "Choose a listed model and verify zero-cost access."
                )
            put(c, "model", body["model"])
            put(c, "free_model", confirm(body["model"]))
            put(c, "tested", "Untested")
        if "order" in body:
            order = body["order"]
            if (
                not isinstance(order, list)
                or any(type(n) != int for n in order)
                or sorted(order) != [1, 2, 3]
            ):
                raise HTTPException(400, "Select each tie-break once.")
            put(c, "order", json.dumps(order))
        audit(
            c,
            u,
            None,
            "SETTINGS",
            json.dumps(
                {
                    k: body[k]
                    for k in (
                        "daily",
                        "rpm",
                        "model",
                        "free",
                        "order",
                        "interval",
                        "auto",
                        "process_auto",
                        "evaluation_lock",
                        "local_model",
                        "mode",
                    )
                    if k in body
                }
            ),
        )
    return {"ok": True}


@app.post(API + "/intake")
def intake_gate(req: Request, body: dict):
    return intake.set_gate(auth(req, True, True), body)


@app.get(API + "/rankings")
def rankings(req: Request):
    auth(req, True)
    with connect() as c:
        return judging.ranking(c)


@app.post(API + "/shortlist/{action}")
def shortlist(req: Request, action: str, body: dict):
    return judging.shortlist(auth(req, True, True), action, body)


@app.post(API + "/finalize")
def finalize(req: Request, body: dict):
    return judging.shortlist(auth(req, True, True), "lock", body)


@app.get(API + "/backup")
def backup(req: Request):
    u = auth(req, True)
    if CLOUD:
        return hosted_backup(u)
    with tempfile.NamedTemporaryFile(dir=DATA, suffix=".sqlite3", delete=False) as f:
        path = Path(f.name)
    with LOCK, connect() as c:
        dest = sqlite3.connect(path)
        try:
            c.backup(dest)
            with dest:
                dest.execute("DELETE FROM sessions")
            dest.execute("VACUUM")
        finally:
            dest.close()
        audit(c, u, None, "BACKUP")
    return FileResponse(
        path,
        filename="hackcrypt-backup.sqlite3",
        background=BackgroundTask(path.unlink),
    )


def hosted_backup(u):
    """A normal SQLite portal database, so the local portal can take over again."""
    from cloud import copydb, pg

    with tempfile.TemporaryDirectory(dir=DATA) as folder:
        path = Path(folder) / "backup.sqlite3"
        with pg.open_raw() as raw:
            copydb.export(raw, path)
        data = path.read_bytes()
    with connect() as c:
        audit(c, u, None, "BACKUP")
    if len(data) > HOSTED_LIMIT:
        key = f"backups/{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(4)}.sqlite3"
        storage.put(storage.DECKS, key, data)
        return RedirectResponse(
            storage.link(storage.DECKS, key, "hackcrypt-backup.sqlite3"), 302
        )
    return Response(
        data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": "attachment; filename=hackcrypt-backup.sqlite3"},
    )


@app.post(API + "/cron/sync")
def cron_sync(req: Request):
    """Called by Supabase Cron every five minutes. It cannot sign in, so it has its own key."""
    secret = os.getenv("CRON_SECRET", "")
    if not CLOUD or len(secret) < 32:
        raise HTTPException(404, "Not found")
    if not safe_compare(req.headers.get("authorization", ""), "Bearer " + secret):
        raise HTTPException(401, "Sign in required")
    return scheduler.cron()


@app.get(API + "/export/{kind}")
def export(kind: str, req: Request):
    u = auth(req, True)
    from reports import generate

    with connect() as c:
        csv_data = generate(c, kind)
        audit(c, u, None, "EXPORT", kind)
    return Response(
        csv_data,
        media_type="text/csv",
        headers={"Content-Disposition": f"attachment; filename=hackcrypt-{kind}.csv"},
    )


@app.post(API + "/operations/{name}")
def operate(req: Request, name: str):
    u = auth(req, True, True)
    if name == "assign":
        return operations.assign(u)
    if name == "retry":
        return operations.retry(u)
    if name == "rankings":
        return operations.rankings(u)
    if name == "viewer":
        return intake.test_viewer(u)
    raise HTTPException(404, "Unknown operation")


@app.get(API + "/export.xlsx/final")
def export_workbook(req: Request):
    from reports import final_workbook

    u = auth(req, True)
    with connect() as c:
        content = final_workbook(c)
        audit(c, u, None, "EXPORT", "final.xlsx")
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename=hackcrypt-final.xlsx"},
    )


@app.get("/healthz")
def health():
    with connect() as c:
        c.execute("SELECT count(*) FROM jobs").fetchone()
    return {"ok": True}
