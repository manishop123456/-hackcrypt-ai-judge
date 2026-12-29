"""Local processing worker for the hosted portal: python -m cloud.worker

Runs LibreOffice conversion, Ollama and Gemini on this computer. It uses its own
folder and the hosted database, never the local portal's data. One worker runs at
a time. The website keeps working while it is off; queued work waits.
"""

import json
import logging
import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
log = logging.getLogger("worker")
BEAT_SECONDS = 20


def prepare():
    os.environ["JUDGE_BACKEND"] = "postgres"
    os.environ["JUDGE_ROLE"] = "worker"
    os.environ.setdefault("JUDGE_DATA_DIR", str(ROOT / "data" / "cloud-worker"))


class Seat:
    """Holds the single worker place on its own database session.

    PostgreSQL releases it when this process or its connection ends, so another
    start can take over after a crash.
    """

    def __init__(self, wait=60):
        self.raw = None
        self.started = time.time()
        self.wait = wait

    def take(self):
        from cloud import config, pg

        until = time.monotonic() + self.wait
        while True:
            self.raw = pg.open_raw(
                dict(
                    config.session_database(),
                    keepalives=1,
                    keepalives_idle=15,
                    keepalives_interval=5,
                    keepalives_count=3,
                )
            )
            if self.raw.execute(f"SELECT pg_try_advisory_lock({pg.lock_key(pg.WORKER)})").fetchone()[0]:
                return
            self.leave()
            if time.monotonic() > until:
                raise RuntimeError("Another processing worker is already running.")
            time.sleep(3)

    def beat(self, state):
        from cloud import pg

        # Sent on the session that holds the place, so a lost place cannot look alive.
        self.raw.execute(
            f"""INSERT INTO {pg.schema()}.workers(id,started,beat,state)
            VALUES(1,%s,extract(epoch FROM clock_timestamp()),%s)
            ON CONFLICT(id) DO UPDATE SET started=excluded.started,beat=excluded.beat,state=excluded.state""",
            (self.started, json.dumps(state)),
        )

    def leave(self):
        if self.raw and not self.raw.closed:
            self.raw.close()


def report():
    """Non-secret facts the website needs to explain what is available."""
    import engine
    import slides
    from core import connect, plan

    with connect() as c:
        ready, reason = engine.available(c)
        return dict(
            office=bool(slides.office()),
            gemini=engine.allowed(c) and os.getenv("ALLOW_GEMINI") == "1",
            confirmed=engine.allowed(c),
            ai=dict(plan=plan(c), ready=ready, reason=reason),
        )


def waiting():
    """One small read without the write lock, so an idle worker never delays a reviewer."""
    from core import connect

    with connect() as c:
        return c.execute(
            "SELECT (SELECT count(*) FROM tasks WHERE status='queued') AS tasks,(SELECT count(*) FROM jobs WHERE status='queued' AND due<=? AND kind!='ai') AS files,(SELECT count(*) FROM jobs WHERE status='queued' AND due<=? AND kind='ai') AS ai,(SELECT md5(string_agg(key||'='||coalesce(value,''),'|' ORDER BY key)) FROM settings WHERE key IN ('mode','model','models','free_model','local_model','local_models','prompt_revision')) AS setup",
            (time.time(), time.time()),
        ).fetchone()


class Worker:
    def __init__(self, pause=2, wait=60):
        self.stop = threading.Event()
        self.seated = threading.Event()
        self.changed = threading.Event()
        self.pause = pause
        self.ai_after = 0
        self.seat = Seat(wait)

    def jobs(self):
        import scheduler

        clean = True
        while not self.stop.wait(self.pause):
            if not self.seated.is_set():
                clean = False
                continue
            try:
                if not clean:
                    # An interrupted job of this worker, or work lost with the connection.
                    scheduler.recover()
                    clean = True
                while not self.stop.is_set() and self.seated.is_set():
                    todo = waiting()
                    if not todo["files"] and (
                        not todo["ai"] or time.monotonic() < self.ai_after
                    ):
                        break
                    if not scheduler.tick(check_sync=False):
                        # AI is paused or out of budget. Do not hold the write lock often.
                        self.ai_after = time.monotonic() + self.pause * 10
                        break
            except Exception as error:
                log.warning("Job loop: %s", type(error).__name__)
                clean = False
                self.stop.wait(5)

    def tasks(self):
        from cloud import tasks

        setup = None
        while not self.stop.wait(self.pause / 2):
            if not self.seated.is_set():
                continue
            try:
                todo = waiting()
                if todo["setup"] != setup:
                    # Tell the website at once whether the new AI setting can run.
                    setup = todo["setup"]
                    self.changed.set()
                if todo["tasks"]:
                    while tasks.run_next():
                        self.changed.set()
            except Exception as error:
                log.warning("Task loop: %s", type(error).__name__)
                self.stop.wait(5)

    def run(self):
        import scheduler
        from cloud import pg, tasks

        self.seat.take()
        tasks.recover()
        scheduler.recover()
        self.seat.beat(report())
        self.seated.set()
        log.info("Worker ready")
        threads = [threading.Thread(target=f, daemon=True) for f in (self.jobs, self.tasks)]
        for t in threads:
            t.start()
        try:
            while not self.stop.is_set():
                self.changed.wait(BEAT_SECONDS)
                self.changed.clear()
                if self.stop.is_set():
                    break
                try:
                    self.seat.beat(report())
                except Exception as error:
                    log.warning("Connection lost (%s). Reconnecting.", type(error).__name__)
                    self.seated.clear()
                    self.seat.leave()
                    self.reconnect()
        finally:
            self.stop.set()
            for t in threads:
                t.join(timeout=130)
            try:
                self.seat.beat(dict(report(), stopped=True))
            except Exception:
                pass
            self.seat.leave()
            pg.close_idle()

    def reconnect(self):
        while not self.stop.wait(5):
            try:
                self.seat.take()
                self.seat.beat(report())
                self.seated.set()
                log.info("Reconnected")
                return
            except RuntimeError:
                raise
            except Exception:
                self.seat.leave()

    def close(self):
        self.stop.set()
        self.changed.set()


def main():
    prepare()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    from cloud import config

    try:
        import core

        config.storage()
        core.bootstrap()
        worker = Worker()
        worker.run()
    except KeyboardInterrupt:
        log.info("Worker stopped")
    except RuntimeError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
