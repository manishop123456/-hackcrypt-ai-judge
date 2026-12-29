"""Hand work that needs LibreOffice, Ollama or the Gemini key to the local worker.

The website stores the request, waits for the answer and returns it, so every
button keeps its normal behaviour. File and AI queues use the portal's own jobs.
"""

import json
import time

from fastapi import HTTPException

from cloud import storage
from core import LOCK, connect

OFFLINE_AFTER = 75
WAIT = 240
STALE = 300
OFFLINE = "The processing worker is offline. Reviews, scores and rankings still work. Start the worker and try again."


def worker(c):
    """What the worker last reported about itself."""
    row = c.execute("SELECT beat,state,extract(epoch FROM clock_timestamp()) AS clock FROM workers WHERE id=1").fetchone()
    if not row:
        return dict(online=False, age=None, office=False, ai={}, gemini=False, confirmed=False)
    age = max(0, float(row["clock"]) - row["beat"])
    state = json.loads(row["state"])
    return dict(state, online=age < OFFLINE_AFTER and not state.get("stopped"), age=int(age))


def available(c, plan):
    """The worker holds the AI settings, so it decides whether AI may run."""
    ai = worker(c)["ai"]
    if ai.get("plan") != plan:
        return False, "AI disabled. The processing worker has not checked this setting yet."
    return bool(ai.get("ready")), ai.get("reason", "")


def call(name, actor, wait=WAIT, **args):
    with connect() as c:
        if not worker(c)["online"]:
            raise HTTPException(503, OFFLINE)
        task = c.execute(
            "INSERT INTO tasks(at,actor,name,args) VALUES(?,?,?,?) RETURNING id",
            (time.time(), actor, name, json.dumps(args)),
        ).fetchall()[0][0]
    until, pause = time.monotonic() + wait, 0.3
    while time.monotonic() < until:
        time.sleep(pause)
        pause = min(2, pause * 1.3)
        with connect() as c:
            row = c.execute("SELECT status,code,result FROM tasks WHERE id=?", (task,)).fetchone()
        if row["status"] == "done":
            return json.loads(row["result"])
        if row["status"] == "failed":
            raise HTTPException(row["code"], json.loads(row["result"]))
    raise HTTPException(504, "Still running on the processing worker. Refresh in a minute.")


def upload(name, actor, i, data, version):
    """Pass a file through private storage, then remove the temporary copy."""
    from core import MAX

    if len(data) > MAX:
        raise HTTPException(413, "File exceeds 25 MiB")
    # Checked before storing, or a refused upload would leave its file behind.
    with connect() as c:
        if not worker(c)["online"]:
            raise HTTPException(503, OFFLINE)
    key = storage.incoming(i, name)
    storage.put(storage.DECKS, key, data)
    return call(name, actor, i=i, key=key, version=version)


def perform(name, actor, args):
    import calibration
    import engine
    import pipeline

    if name in ("deck", "preview"):
        try:
            data = storage.get(storage.DECKS, args["key"])
            if data is None:
                raise HTTPException(404, "The uploaded file did not arrive. Upload it again.")
            if name == "deck":
                return pipeline.process(args["i"], actor, data, args["version"])
            return pipeline.upload_preview(args["i"], actor, data, args["version"])
        finally:
            storage.delete(storage.DECKS, [args["key"]])
    if name == "drive":
        return pipeline.process(args["i"], actor, version=args["version"], refresh=True)
    if name == "ai":
        return engine.evaluate(args["i"], actor, args["version"])
    if name == "calibration":
        return calibration.run_case(args["n"], args["which"], actor)
    if name == "confirm":
        return engine.confirmation(args["model"])
    if name == "models":
        return engine.discover()
    if name == "local_models":
        return engine.discover_local()
    if name == "test_ai":
        return engine.test_provider()
    raise HTTPException(400, "Unknown task")


def run_next():
    """Worker side. Returns whether a task was handled."""
    with LOCK, connect() as c:
        row = c.execute("SELECT * FROM tasks WHERE status='queued' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return False
        old = time.time() - row["at"] > STALE
        c.execute("UPDATE tasks SET status='running' WHERE id=?", (row["id"],))
        c.execute("DELETE FROM tasks WHERE status IN ('done','failed') AND at<?", (time.time() - 7 * 86400,))
    code, result = 200, None
    try:
        if old:
            raise HTTPException(409, "This request waited too long. Try again.")
        result = perform(row["name"], row["actor"], json.loads(row["args"]))
    except HTTPException as e:
        code, result = e.status_code, e.detail
    except Exception:
        code, result = 500, "Processing failed"
    with LOCK, connect() as c:
        c.execute(
            "UPDATE tasks SET status=?,code=?,result=? WHERE id=?",
            ("done" if code == 200 else "failed", code, json.dumps(result), row["id"]),
        )
    return True


def recover():
    """A task is not repeated after a crash, because the person may have tried again."""
    with LOCK, connect() as c:
        c.execute(
            "UPDATE tasks SET status='failed',code=503,result=? WHERE status='running'",
            (json.dumps("The processing worker restarted. Try again."),),
        )
