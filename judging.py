import json
import os

from fastapi import HTTPException

from core import (
    LOCK,
    RUBRIC,
    USERS,
    all_rows,
    audit,
    connect,
    dup_ids,
    evaluation_open,
    flag,
    get,
    guard,
    mutable,
    now,
    parsed,
    put,
    reason_text,
    record,
    setting,
)
from intake import stamp

DEFAULT_ORDER = [2, 3, 1]
LATE = ("", "PENDING", "APPROVED", "REJECTED")


def average(a, b):
    return [(x + y) / 2 for x, y in zip(a["ratings"], b["ratings"])]


def human_score(ratings):
    if (
        not isinstance(ratings, list)
        or len(ratings) != 7
        or any(
            type(v) not in (int, float) or v not in [n / 2 for n in range(11)]
            for v in ratings
        )
    ):
        raise HTTPException(400, "Enter seven ratings in half steps from 0 to 5.")
    return sum(x * w for x, (_, w) in zip(ratings, RUBRIC)) / 5


def summary(t, dups, boundary=None):
    a, b, h, s = map(parsed, (t["alpha"], t["beta"], t["human"], t["second"]))
    flags = json.loads(t["flagged"])
    gap = avg = result = None
    if t["id"] in dups:
        flags.append("Possible repeat submission")
    if a and b:
        gap = abs(a["score"] - b["score"])
        avg = (a["score"] + b["score"]) / 2
        if gap >= 15:
            flags.append("AI disagreement ≥15")
    elif a and engine_complete(t):
        # Quota saving finished after Alpha. There is no second opinion to compare.
        avg = a["score"]
    if avg is not None and h and abs(h["score"] - avg) >= 15:
        flags.append("Human / AI disagreement ≥15")
    for obj in (a, b):
        if obj and obj.get("flags"):
            flags.append("AI evidence flag")
    if t["ai_error"]:
        flags.append("AI processing issue")
    if h:
        result = (h["score"] + s["score"]) / 2 if s else h["score"]
        if boundary is not None and abs(result - boundary) <= 3:
            flags.append("Shortlist boundary ±3")
    flags = list(dict.fromkeys(flags))
    if t["superseded_by"]:
        status = "REPLACED"
    elif t["late"] == 1 and t["eligibility"] != "excluded":
        status = "LATE REVIEW"
    elif t["eligibility"] != "eligible":
        status = t["eligibility"].upper()
    elif not h:
        status = "HUMAN REVIEW" if avg is not None else "AI / MANUAL PENDING"
    elif flags and not s:
        status = "MODERATION"
    else:
        status = "VERIFIED"
    stage = t["stage"]
    if status == "VERIFIED":
        stage = "VERIFIED"
    elif (
        flags
        and not s
        and t["eligibility"] == "eligible"
        and t["file_hash"]
        and stage not in ("AI_PROCESSING", "PROCESSING_FAILED")
    ):
        stage = "MODERATION_REQUIRED"
    elif stage == "AI_COMPLETED" or (
        stage == "AWAITING_AI_PERMISSION"
        and t["eligibility"] == "eligible"
        and os.getenv("ALLOW_GEMINI") != "1"
    ):
        stage = "HUMAN_REVIEW_PENDING"
    return dict(
        id=t["id"],
        code=f"HC-{t['id']:03d}",
        name=t["name"],
        ps=t["ps"],
        owner=t["owner"],
        eligibility=t["eligibility"],
        status=status,
        stage=stage,
        flags=flags,
        ai_a=a["score"] if a else None,
        ai_b=b["score"] if b else None,
        ai_gap=gap,
        ai_avg=avg,
        ai_marks=average(a, b or a) if avg is not None else [],
        ai_single=bool(avg is not None and not b),
        late=LATE[t["late"]],
        superseded_by=t["superseded_by"],
        marks=average(h, s or h) if h else [],
        human=h["score"] if h else None,
        final_score=result if status == "VERIFIED" else None,
        has_file=bool(t["file_hash"]),
        has_text=bool(t["slides"]),
        consent=bool(t["consent"] and t["permission"]),
        preview_mode=t["preview_mode"],
        human_by=t["human_by"],
        second_by=t["second_by"],
        version=t["version"],
        priority=t["priority"],
        submitted=stamp(t["submitted"] or "")[:10],
        failed=bool(t["problem"] or t["ai_error"]),
        recommendation=h.get("recommendation", "") if h else "",
    )


def engine_complete(t):
    from engine import complete

    return complete(t)


def identity(value):
    return " ".join((value or "").casefold().split())


def identity_groups(rows):
    """Link repeat registrations transitively. Every source and evaluation stays intact.

    A record the administrator confirmed as distinct is never linked by name, email
    or file. A replaced record always stays with the one that replaced it.
    """
    leaders = {t["id"]: t["id"] for t in rows}
    matches = {}

    def root(i):
        while leaders[i] != i:
            leaders[i] = leaders[leaders[i]]
            i = leaders[i]
        return i

    def join(x, y):
        a, b = root(x), root(y)
        leaders[max(a, b)] = min(a, b)

    for t in rows:
        if t["superseded_by"]:
            join(t["id"], t["superseded_by"])
        elif not t["identity_key"]:
            for k in ("name", "email_hash", "file_hash"):
                value = identity(t[k])
                if value:
                    join(t["id"], matches.setdefault((k, value), t["id"]))
    return {i: root(i) for i in leaders}


def conflicts(c, groups):
    """Declared conflicts by team group, so a repeat entry cannot bypass one."""
    return {
        (groups[r[0]], r[1])
        for r in c.execute(
            "SELECT team,actor FROM flags WHERE kind='Conflict of interest'"
        )
    }


def conflicted(c, i, u):
    groups = identity_groups(all_rows(c))
    return (groups[i], u) in conflicts(c, groups)


def items(c):
    rows = all_rows(c)
    from collections import Counter

    groups = identity_groups(rows)
    counts = Counter(groups[t["id"]] for t in rows if t["eligibility"] == "eligible")
    blocked = {i for i, g in groups.items() if counts[g] > 1}
    dups = dup_ids(rows) | blocked
    # Include unresolved cases in the provisional cutoff so it cannot oscillate.
    scores = sorted(
        [
            sum(parsed(t[k])["score"] for k in ("human", "second") if t[k])
            / (2 if t["second"] else 1)
            for t in rows
            if t["eligibility"] == "eligible"
            and t["human"]
            and t["id"] not in blocked
            and t["late"] != 1
        ],
        reverse=True,
    )
    result = []
    for t in rows:
        row = summary(t, dups, scores[99] if len(scores) > 100 else None)
        row.update(
            group=groups[t["id"]],
            duplicate_pending=t["id"] in blocked and t["eligibility"] == "eligible",
        )
        if row["duplicate_pending"]:
            row["flags"].append("Resolve multiple eligible entries for this team")
            row.update(
                status="DUPLICATE REVIEW", stage="MODERATION_REQUIRED", final_score=None
            )
        result.append(row)
    return result


def workload(rows):
    result = []
    for u in USERS:
        mine = [x for x in rows if x["owner"] == u]
        result.append(
            dict(
                owner=u,
                assigned=len(mine),
                pending=sum(
                    x["human"] is None and x["eligibility"] != "excluded" for x in mine
                ),
                completed=sum(x["human"] is not None for x in mine),
                flagged=sum(bool(x["flags"]) for x in mine),
                second=sum(x["second_by"] == u for x in rows),
            )
        )
    return result


def ranking(c):
    order = json.loads(setting(c, "order", json.dumps(DEFAULT_ORDER)))
    rows = items(c)

    def tie(s):
        return [-s["final_score"]] + [-s["marks"][k] for k in order] + [-s["priority"]]

    verified = sorted([x for x in rows if x["status"] == "VERIFIED"], key=tie)
    ai = sorted(
        [
            x
            for x in rows
            if x["ai_avg"] is not None
            and x["eligibility"] == "eligible"
            and not x["duplicate_pending"]
        ],
        key=lambda x: -x["ai_avg"],
    )
    for group in (verified, ai):
        for i, x in enumerate(group, 1):
            x["rank" if group is verified else "ai_rank"] = i
    unresolved = len(verified) > 100 and tie(verified[99]) == tie(verified[100])
    d = dict(
        rows=verified,
        ai=ai,
        order=order,
        unresolved=unresolved,
        eligible=len({x["group"] for x in rows if x["eligibility"] == "eligible"}),
        duplicates=sum(x["duplicate_pending"] for x in rows),
        final=[dict(r) for r in c.execute("SELECT * FROM final ORDER BY rank")],
        phase=setting(c, "phase", "draft"),
    )
    d["blockers"] = blockers(c, d)
    return d


def blockers(c, d):
    """Every reason approval is refused, in the order a committee would fix them."""

    def count(sql):
        return c.execute("SELECT count(*) FROM " + sql).fetchone()[0]

    found = []
    if setting(c, "closed") != "1":
        found.append("Intake is open. Close it in System control.")
    late = count("teams WHERE late=1 AND superseded_by IS NULL AND eligibility!='excluded'")
    if late:
        found.append(f"{late} late entries need approval or rejection.")
    pending = count("teams WHERE eligibility='pending'")
    if pending:
        found.append(f"{pending} records have pending eligibility.")
    if d["duplicates"]:
        found.append(f"{d['duplicates']} eligible records need duplicate resolution.")
    missing = d["eligible"] - len(d["rows"])
    if missing > 0 and not d["duplicates"]:
        found.append(f"{missing} eligible teams lack a verified human score.")
    if not d["rows"]:
        found.append("No verified teams yet.")
    if d["unresolved"]:
        found.append("Exact cutoff tie. Record committee priorities and reasons.")
    if count(
        "jobs WHERE kind IN ('file','refresh') AND status IN ('queued','running')"
    ):
        found.append("Document jobs are still running.")
    return found


def shortlist(u, action, body):
    with LOCK, connect() as c:
        mutable(c)
        d = ranking(c)
        rows = d["rows"]
        snapshot = json.dumps(
            [
                d["order"],
                [
                    [
                        r["id"],
                        r["version"],
                        r["final_score"],
                        r["marks"],
                        r["priority"],
                        r["flags"],
                    ]
                    for r in rows
                ],
            ]
        )
        if action != "generate":
            if d["blockers"]:
                raise HTTPException(409, "Not ready. " + " ".join(d["blockers"]))
            if setting(c, "snapshot") != snapshot:
                raise HTTPException(409, "Rankings changed. Generate and review again.")
        if action == "generate":
            phase = "generated"
            put(c, "snapshot", snapshot)
        elif action == "approve":
            if d["phase"] != "generated" or body.get("confirm") != "APPROVE SHORTLIST":
                raise HTTPException(
                    409, "Generate and review, then type APPROVE SHORTLIST."
                )
            phase = "approved"
        elif action == "lock":
            if d["phase"] != "approved" or body.get("confirm") != "LOCK RESULTS":
                raise HTTPException(
                    409, "Committee approval and LOCK RESULTS required."
                )
            for x in rows[:100]:
                c.execute(
                    "INSERT INTO final VALUES(?,?,?,?,?)",
                    (x["id"], x["rank"], x["final_score"], x["name"], x["ps"]),
                )
            phase = "locked"
            put(c, "frozen", 1)
        else:
            raise HTTPException(400, "Invalid action")
        put(c, "phase", phase)
        c.execute(
            "INSERT INTO decisions(at,actor,stage,snapshot) VALUES(?,?,?,?)",
            (now(), u, phase, snapshot),
        )
        audit(c, u, None, "SHORTLIST_" + phase.upper(), min(100, len(rows)))
        return {"selected": min(100, len(rows)), "phase": phase}


def pages_seen(c, t, u):
    return [
        r[0]
        for r in c.execute(
            "SELECT page FROM inspected WHERE team=? AND version=? AND actor=? ORDER BY page",
            (t["id"], t["version"], u),
        )
    ]


def inspect_page(i, page, u, body):
    """Record that this reviewer checked one slide of the current version."""
    with LOCK, connect() as c:
        mutable(c)
        t = get(c, i)
        if body.get("version") != t["version"]:
            raise HTTPException(409, "Submission changed. Refresh before continuing.")
        if not 1 <= page <= t["slides"]:
            raise HTTPException(404, "Unknown slide.")
        if body.get("checked") is False:
            c.execute(
                "DELETE FROM inspected WHERE team=? AND version=? AND actor=? AND page=?",
                (i, t["version"], u, page),
            )
        else:
            c.execute(
                "INSERT INTO inspected VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                (i, t["version"], u, page, now()),
            )
        return {"pages": pages_seen(c, t, u), "slides": t["slides"]}


def review(i, u, body):
    note = reason_text(body.get("note"), 10)
    second = body.get("second") is True

    with LOCK, connect() as c:
        evaluation_open(c)
        t = get(c, i)
        guard(c, t, body)
        if (
            t["eligibility"] != "eligible"
            or t["late"] in (1, 3)
            or t["superseded_by"]
            or not t["file_hash"]
            or t["stage"] == "AI_PROCESSING"
        ):
            raise HTTPException(
                409,
                "Eligible, processed evidence required. Finish any active pass first.",
            )
        if conflicted(c, i, u):
            raise HTTPException(403, "Declared conflict. Another reviewer must score.")
        if not second and u != t["owner"]:
            raise HTTPException(403, "Assigned reviewer only")
        if second and (not t["human"] or t["human_by"] == u):
            raise HTTPException(403, "Second reviewer must be independent")
        col = "second" if second else "human"
        if t[col]:
            raise HTTPException(409, "Review already submitted.")
        a, b = parsed(t["alpha"]), parsed(t["beta"])
        baseline = average(a, b) if a and b else (a or b or {}).get("ratings")
        if body.get("quick") is True:
            current = next(r for r in items(c) if r["id"] == i)
            if (
                second
                or not (a and b)
                or current["flags"]
                or body.get("revision") != t["revision"]
            ):
                raise HTTPException(
                    409,
                    "Quick approval requires a current, unflagged AI pair and primary assignment.",
                )
            ratings = baseline
        else:
            ratings = body.get("ratings")
        val = human_score(ratings)
        reason = reason_text(body.get("override"), 5) if body.get("override") else ""
        if baseline and baseline != ratings and len(reason) < 5:
            raise HTTPException(400, "Explain the change to AI marks.")
        recommendation = body.get("recommendation", "undecided")
        if recommendation not in ("shortlist", "reject", "undecided"):
            raise HTTPException(400, "Invalid recommendation")
        obj = dict(
            ratings=ratings,
            score=val,
            at=now(),
            override=reason,
            quick=body.get("quick") is True,
            recommendation=recommendation,
            note=note,
            inspected=pages_seen(c, t, u),
        )
        record(c, t, u, col, obj)
        c.execute(
            f"UPDATE teams SET revision=revision+1,{col}=?,{col}_by=?,{col}_note=? WHERE id=?",
            (json.dumps(obj), u, note, i),
        )
        audit(c, u, i, col.upper() + "_REVIEW", f"{val}/100 " + note)
    return {"score": val}


def action(i, u, body):
    kind = body.get("kind")
    reason = reason_text(body.get("reason"), 5)

    with LOCK, connect() as c:
        t = get(c, i)
        guard(c, t, body)
        if kind == "priority" and u == "admin":
            n = body.get("priority")
            if type(n) != int or not 0 <= n <= 10000:
                raise HTTPException(400, "Use a priority between 0 and 10000")
            c.execute(
                "UPDATE teams SET priority=?,revision=revision+1 WHERE id=?", (n, i)
            )
            audit(c, u, i, "COMMITTEE_PRIORITY", str(n) + " " + reason)
        elif kind == "reset" and u == "admin":
            if (
                body.get("confirm") != "ARCHIVE AI"
                or t["human"]
                or t["stage"] == "AI_PROCESSING"
            ):
                raise HTTPException(
                    409,
                    "Archive only before human verification, after any active pass.",
                )
            c.execute(
                "UPDATE teams SET permission='',alpha=NULL,beta=NULL,force_beta=0,ai_error='',consent=0,cleared='',stage='AWAITING_AI_PERMISSION',revision=revision+1 WHERE id=?",
                (i,),
            )
            flag(c, t, u, "AI re-evaluation", reason)
        elif kind in (
            "Conflict of interest",
            "Request moderation",
            "Request AI re-evaluation",
        ):
            if t["second"] or (kind == "Conflict of interest" and t["human_by"] == u):
                raise HTTPException(
                    409, "Declare before scoring or completed moderation."
                )
            flag(c, t, u, kind, reason)
        else:
            raise HTTPException(403, "Action unavailable")
    return {"ok": True}
