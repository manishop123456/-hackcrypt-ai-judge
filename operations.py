"""V3 committee operations. No external calls are made by dashboard polling."""

import json
from collections import Counter

from fastapi import HTTPException

import engine
import judging
from core import LOCK, USERS, all_rows, audit, connect, enqueue, mutable, setting


def assign(u):
    with LOCK, connect() as c:
        mutable(c)
        rows = [t for t in all_rows(c) if t["eligibility"] != "excluded"]
        groups = judging.identity_groups(all_rows(c))
        conflicts = judging.conflicts(c, groups)
        locked = {
            r[0] for r in c.execute("SELECT team FROM audit WHERE action='REASSIGNED'")
        }
        loads = Counter()
        todo = []
        for t in rows:
            if t["human"] or (
                t["id"] in locked and (groups[t["id"]], t["owner"]) not in conflicts
            ):
                loads[t["owner"]] += 1
            else:
                todo.append(t)
        changed = 0
        for t in sorted(
            todo, key=lambda t: -sum((groups[t["id"]], login) in conflicts for login in USERS)
        ):
            options = [login for login in USERS if (groups[t["id"]], login) not in conflicts]
            if not options:
                raise HTTPException(409, "Resolve conflicts before balancing.")
            login = min(options, key=lambda x: (loads[x], x != t["owner"]))
            loads[login] += 1
            if login != t["owner"]:
                changed += 1
                c.execute(
                    "UPDATE teams SET owner=?,revision=revision+1 WHERE id=?",
                    (login, t["id"]),
                )
                audit(c, u, t["id"], "BALANCED_ASSIGNMENT", login)
        audit(c, u, None, "BALANCE", json.dumps(loads))
        return {"changed": changed, "loads": [loads[x] for x in USERS]}


def retry(u):
    with LOCK, connect() as c:
        mutable(c)
        ai = engine.available(c)[0] and setting(c, "evaluation_lock") != "1"
        local = engine.mode(c) == "local"
        queued = 0
        for t in all_rows(c):
            if t["eligibility"] == "excluded":
                continue
            if t["problem"] and not t["file_hash"]:
                queued += enqueue(c, t, "file")
            if ai and t["ai_error"] and engine.ready(t, local):
                queued += enqueue(c, t, "ai")
        for item in latest_jobs(c):
            if item["status"] != "failed":
                continue
            t = dict(
                c.execute("SELECT * FROM teams WHERE id=?", (item["team"],)).fetchone()
            )
            if t["eligibility"] == "excluded":
                continue
            if item["kind"] == "ai" and (not ai or not engine.ready(t, local)):
                continue
            if item["kind"] == "file" and t["file_hash"]:
                continue
            queued += enqueue(c, t, item["kind"])
        audit(c, u, None, "RETRY_FAILED", queued)
        return {"queued": queued}


def latest_jobs(c):
    return c.execute("""SELECT j.* FROM jobs j JOIN teams t ON t.id=j.team AND j.version=t.version
      JOIN (SELECT max(id) last FROM jobs GROUP BY team,version,kind) x ON j.id=x.last""").fetchall()


def metrics(c, rows, usage):
    jobs = latest_jobs(c)
    by_id = {r["id"]: r for r in rows}
    active = {"queued", "running"}
    failed = set()
    for job in jobs:
        row = by_id[job["team"]]
        if job["status"] == "failed" and not (
            job["kind"] == "file"
            and row["has_file"]
            or job["kind"] == "ai"
            and row["ai_avg"] is not None
        ):
            failed.add((job["team"], job["kind"]))
        if job["status"] in active:
            row["job"] = job["kind"].upper() + " / " + job["status"].upper()
            row["attempts"] = job["attempts"]
    eligible = [r for r in rows if r["eligibility"] == "eligible"]
    open_reviews = sum(not x["human_by"] for x in eligible)
    moderation = sum(bool(x["flags"]) and not x["second_by"] for x in eligible)
    pairs = [j for j in jobs if j["kind"] == "ai"]
    ready = sum(
        x["consent"] and not x["human_by"] and x["ai_avg"] is None for x in eligible
    )
    return dict(
        unique_eligible=len({x["group"] for x in eligible}),
        pending_reviews=open_reviews,
        unresolved_duplicates=sum(x["duplicate_pending"] for x in eligible),
        moderation=moderation,
        remaining_reviews=open_reviews + moderation,
        awaiting_eligibility=sum(x["eligibility"] == "pending" for x in rows),
        late_pending=sum(x["status"] == "LATE REVIEW" for x in rows),
        failed=len(failed),
        authorized=ready,
        ai_active=sum(j["status"] in active for j in pairs),
        ai_complete=sum(x["ai_avg"] is not None for x in rows),
        ai_attempted=len(pairs),
        ai_jobs_done=sum(j["status"] == "done" for j in pairs),
        budget=max(0, usage["daily"] - usage["today"]),
        waiting_files=sum(j["kind"] != "ai" and j["status"] in active for j in jobs),
        preview_count=sum(x["preview_mode"] == "slides" for x in rows),
    )


def rankings(u):
    with LOCK, connect() as c:
        d = judging.ranking(c)
        audit(
            c,
            u,
            None,
            "PRELIMINARY_RANKINGS",
            json.dumps(
                {
                    "verified": [r["id"] for r in d["rows"]],
                    "ai": [r["id"] for r in d["ai"]],
                }
            ),
        )
        return {"verified": len(d["rows"]), "ai": len(d["ai"])}
