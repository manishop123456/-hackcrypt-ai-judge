"""Single-host durable worker. One application process owns the queue."""

import os
import threading
import time
from contextlib import asynccontextmanager, contextmanager

from fastapi import HTTPException

import core
import engine
import intake
import pipeline
import slides
from core import (
    LOCK,
    all_rows,
    audit,
    connect,
    enqueue,
    evaluation_open,
    mutable,
    now,
    plan,
    put,
    setting,
)


def recover():
    with LOCK, connect() as c:
        if setting(c, "frozen") == "1":
            return
        c.execute("UPDATE jobs SET status='queued' WHERE status='running'")
        local = engine.mode(c) == "local"
        for t in all_rows(c):
            if engine.complete(t):
                # The marks were saved just before the interruption.
                c.execute(
                    "UPDATE jobs SET status='done',error='' WHERE team=? AND version=? AND kind='ai' AND status='queued'",
                    (t["id"], t["version"]),
                )
            if t["eligibility"] == "excluded":
                continue
            if t["stage"] in ("EXTRACTING", "DOWNLOADING") and not t["file_hash"]:
                enqueue(c, t, "file")
            if t["stage"] == "AI_PROCESSING" and engine.ready(t, local):
                enqueue(c, t, "ai")
            if (
                t["stage"] == "RECEIVED"
                and setting(c, "process_auto") == "1"
                and not t["file_hash"]
            ):
                enqueue(c, t, "file")
            if (
                t["preview_mode"] == "text"
                and slides.office()
                and not t["human"]
                and not c.execute(
                    "SELECT 1 FROM jobs WHERE team=? AND version=? AND kind='preview'",
                    (t["id"], t["version"]),
                ).fetchone()
            ):
                enqueue(c, t, "preview")
        c.execute(
            "UPDATE teams SET stage='PROCESSING_FAILED',problem='Interrupted extraction' WHERE stage IN ('EXTRACTING','DOWNLOADING')"
        )
        c.execute(
            "UPDATE teams SET stage='PROCESSING_FAILED',ai_error='Interrupted pass' WHERE stage='AI_PROCESSING'"
        )


def queue(kind, u):
    with LOCK, connect() as c:
        mutable(c)
        if kind in ("pause", "resume"):
            put(c, "paused", int(kind == "pause"))
            audit(c, u, None, kind.upper())
            return {"paused": kind == "pause"}
        if kind not in ("file", "retry_file", "pending", "ai", "retry_ai", "refresh"):
            raise HTTPException(400, "Unknown batch")
        ai = kind in ("ai", "retry_ai")
        if ai:
            evaluation_open(c)
            ok, why = engine.available(c)
            if not ok:
                raise HTTPException(409, why)
        local = engine.mode(c) == "local"
        count = 0
        for t in all_rows(c):
            if t["eligibility"] == "excluded":
                continue
            if ai:
                if not engine.ready(t, local) or (
                    kind == "retry_ai" and not t["ai_error"]
                ):
                    continue
            elif kind == "refresh":
                if not t["file_hash"]:
                    continue
            elif (
                t["file_hash"]
                or (kind == "retry_file" and not t["problem"])
                or (kind == "pending" and t["problem"])
            ):
                continue
            count += enqueue(
                c, t, "ai" if ai else "refresh" if kind == "refresh" else "file"
            )
        audit(c, u, None, "QUEUE_" + kind.upper(), count)
        return {"queued": count}


def tick(check_sync=True):
    """Run one job. Returns whether there was one."""
    with LOCK, connect() as c:
        if setting(c, "frozen") == "1":
            return False
        sync = (
            setting(c, "auto") == "1"
            and float(setting(c, "next_sync", "0")) <= time.time()
        )
        # Work queued under another provider, model or prompt needs a new decision.
        c.execute(
            "UPDATE jobs SET status='needs approval',error='Evaluation setup changed' WHERE kind='ai' AND status='queued' AND plan!=?",
            (plan(c),),
        )
        ai = engine.dispatchable(c)
        job = c.execute(
            "SELECT * FROM jobs WHERE status='queued' AND due<=? AND (kind!='ai' OR ?=1) ORDER BY due,id LIMIT 1",
            (time.time(), int(ai)),
        ).fetchone()
        if job:
            c.execute("UPDATE jobs SET status='running' WHERE id=?", (job["id"],))
    if check_sync and sync:
        try:
            intake.synchronize("scheduler", "scheduled")
        except HTTPException:
            pass
    if not job:
        return False
    error = ""
    status = "done"
    due = 0
    attempts = job["attempts"]
    try:
        i = job["team"]
        v = job["version"]
        if job["kind"] == "ai":
            result = engine.evaluate(i, "scheduler", v)
            if not result["complete"]:
                status = "queued"
                attempts = 0
        elif job["kind"] == "preview":
            pipeline.rebuild_preview(i, v)
        else:
            pipeline.process(
                i, "scheduler", version=v, refresh=job["kind"] == "refresh"
            )
    except Exception as e:
        error = e.detail if isinstance(e, HTTPException) else "Processing failed"
        attempts += 1
        status = "failed"
        if getattr(e, "status_code", 0) == 409 and job["kind"] == "ai":
            with connect() as c:
                if (
                    setting(c, "paused") == "1"
                    or setting(c, "evaluation_lock") == "1"
                ):
                    status = "queued"
        # A decision saved during a download or conversion is not a file problem.
        changed = job["kind"] != "ai" and error.startswith("Submission changed. Refresh")
        if (
            getattr(e, "status_code", 0) in (429, 502, 504) or changed
        ) and attempts < 5:
            status = "queued"
            due = time.time() + (5 if changed else min(900, 30 * 2**attempts))
    with LOCK, connect() as c:
        c.execute(
            "UPDATE jobs SET status=?,error=?,attempts=?,due=?,at=? WHERE id=? AND status='running'",
            (status, error, attempts, due, now(), job["id"]),
        )
    return True


def loop(stop):
    while not stop.wait(2):
        try:
            tick(check_sync=False)
        except Exception:
            with connect() as c:
                audit(
                    c,
                    "scheduler",
                    None,
                    "WORKER_ERROR",
                    "Check database or configuration",
                )
            stop.wait(15)


def cron():
    """Scheduled sync started from outside. Safe when two calls arrive together."""
    with LOCK, connect() as c:
        wait = int(setting(c, "interval", 5)) * 60
        # The caller's clock may run slightly early.
        if (
            setting(c, "auto") != "1"
            or setting(c, "frozen") == "1"
            or float(setting(c, "next_sync", "0")) > time.time() + 45
        ):
            return {"synced": False}
        put(c, "next_sync", time.time() + wait)
    intake.synchronize("scheduler", "scheduled")
    return {"synced": True}


def schedule(stop):
    # The sync clock must not wait for a long conversion or model call.
    while not stop.wait(2):
        try:
            with connect() as c:
                due = (
                    setting(c, "auto") == "1"
                    and setting(c, "frozen") != "1"
                    and float(setting(c, "next_sync", "0")) <= time.time()
                )
            if due:
                intake.synchronize("scheduler", "scheduled")
        except HTTPException:
            stop.wait(5)
        except Exception:
            with connect() as c:
                audit(
                    c,
                    "scheduler",
                    None,
                    "SYNC_WORKER_ERROR",
                    "Check storage or configuration",
                )
            stop.wait(15)


@contextmanager
def sole_server():
    """Two servers on one data folder would restart each other's running jobs."""
    with open(core.DATA / "server.lock", "a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError(
                "Another HackCrypt server already uses this data folder. Stop it first."
            )
        yield


@asynccontextmanager
async def lifespan(app):
    if core.WEB:
        # Hosted copies come and go. The local worker owns the queue.
        yield
        return
    with sole_server():
        async with workers():
            yield


@asynccontextmanager
async def workers():
    recover()
    stop = threading.Event()
    thread = threading.Thread(target=loop, args=(stop,), daemon=True)
    timer = threading.Thread(target=schedule, args=(stop,), daemon=True)
    timer.start()
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=130)
        timer.join(timeout=60)
