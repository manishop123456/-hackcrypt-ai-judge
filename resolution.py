"""Administrator decisions on late entries and repeat registrations.

Nothing here runs automatically. Every decision is stored in resolutions and audit.
"""

import json

from fastapi import HTTPException

import judging
from core import (
    LOCK,
    all_rows,
    audit,
    connect,
    get,
    guard,
    now,
    reason_text,
)

ON_TIME, LATE, LATE_APPROVED, LATE_REJECTED = range(4)


def store(c, t, u, action, details):
    c.execute(
        "INSERT INTO resolutions(team,version,at,actor,action,details) VALUES(?,?,?,?,?,?)",
        (t["id"], t["version"], now(), u, action, json.dumps(details)),
    )
    audit(c, u, t["id"], action, json.dumps(details))


def decide_late(i, u, body):
    decision = body.get("decision")
    reason = reason_text(body.get("reason"), 5)
    if decision not in ("approve", "reject"):
        raise HTTPException(400, "Choose approve or reject.")
    with LOCK, connect() as c:
        t = get(c, i)
        guard(c, t, body)
        if not t["late"]:
            raise HTTPException(409, "This submission is not marked late.")
        if t["superseded_by"]:
            raise HTTPException(409, "Restore this replaced record first.")
        value = LATE_APPROVED if decision == "approve" else LATE_REJECTED
        if t["late"] == value:
            raise HTTPException(409, "This decision is already recorded.")
        eligibility, note = t["eligibility"], t["eligibility_note"]
        if value == LATE_REJECTED:
            eligibility, note = "excluded", "Late entry rejected: " + reason
        elif t["late"] == LATE_REJECTED:
            # Approval reopens the eligibility check. It never grants eligibility.
            eligibility, note = "pending", ""
        c.execute(
            "UPDATE teams SET late=?,eligibility=?,eligibility_note=?,revision=revision+1 WHERE id=?",
            (value, eligibility, note, i),
        )
        store(c, t, u, "LATE_" + decision.upper(), {"reason": reason})
    return {"ok": True, "late": value}


def resolve_duplicate(i, u, body):
    action = body.get("action")
    reason = reason_text(body.get("reason"), 5)
    with LOCK, connect() as c:
        t = get(c, i)
        guard(c, t, body)
        details = {"reason": reason}
        if action == "supersede":
            keep = body.get("keep")
            if type(keep) is not int or keep == i:
                raise HTTPException(400, "Choose the record to keep.")
            kept = get(c, keep)
            groups = judging.identity_groups(all_rows(c))
            if groups[i] != groups[keep]:
                raise HTTPException(409, "These records are not in the same group.")
            if kept["superseded_by"] or t["superseded_by"]:
                raise HTTPException(409, "One of these records is already replaced.")
            if kept["late"] in (LATE, LATE_REJECTED):
                raise HTTPException(409, "Approve the late entry before keeping it.")
            if t["stage"] == "AI_PROCESSING":
                raise HTTPException(409, "Finish the active AI pass first.")
            details["keep"] = keep
            c.execute(
                "UPDATE teams SET superseded_by=? WHERE superseded_by=?", (keep, i)
            )
            c.execute(
                "UPDATE teams SET superseded_by=?,eligibility='excluded',eligibility_note=?,revision=revision+1 WHERE id=?",
                (keep, f"Replaced by HC-{keep:03d}: {reason}", i),
            )
            c.execute(
                "UPDATE jobs SET status='superseded' WHERE team=? AND status='queued'",
                (i,),
            )
            clear_flag(c, keep)
        elif action == "distinct":
            if t["superseded_by"]:
                raise HTTPException(409, "Restore this replaced record first.")
            c.execute(
                "UPDATE teams SET identity_key=?,revision=revision+1 WHERE id=?",
                (f"distinct:{i}", i),
            )
            clear_flag(c, i)
        elif action == "restore":
            if not t["superseded_by"] and not t["identity_key"]:
                raise HTTPException(409, "No duplicate decision to undo.")
            pending = bool(t["superseded_by"]) and t["late"] != LATE_REJECTED
            c.execute(
                "UPDATE teams SET superseded_by=NULL,identity_key='',eligibility=?,eligibility_note=?,revision=revision+1 WHERE id=?",
                (
                    "pending" if pending else t["eligibility"],
                    "" if pending else t["eligibility_note"],
                    i,
                ),
            )
        else:
            raise HTTPException(400, "Unknown duplicate action.")
        store(c, t, u, "DUPLICATE_" + action.upper(), details)
    return {"ok": True}


def clear_flag(c, i):
    """The decision settles the open flag. The flags table keeps the history."""
    flags = [f for f in json.loads(get(c, i)["flagged"]) if f != "Duplicate response"]
    c.execute(
        "UPDATE teams SET flagged=?,revision=revision+1 WHERE id=?",
        (json.dumps(flags), i),
    )


def group(c, i):
    """Every record linked to this one, including replaced entries."""
    rows = all_rows(c)
    groups = judging.identity_groups(rows)
    keys = ("name", "email_hash", "file_hash")
    this = next(t for t in rows if t["id"] == i)
    return [
        dict(
            id=t["id"],
            name=t["name"],
            ps=t["ps"],
            submitted=t["submitted"],
            version=t["version"],
            late=t["late"],
            eligibility=t["eligibility"],
            reviewed=bool(t["human"]),
            superseded_by=t["superseded_by"],
            matches=[
                label
                for key, label in zip(keys, ("name", "email", "file"))
                if judging.identity(t[key])
                and judging.identity(t[key]) == judging.identity(this[key])
            ],
        )
        for t in rows
        if groups[t["id"]] == groups[i] and t["id"] != i
    ]


def history(c, i):
    return [
        dict(r)
        for r in c.execute(
            "SELECT at,actor,version,action,details FROM resolutions WHERE team=? ORDER BY id DESC",
            (i,),
        )
    ]
