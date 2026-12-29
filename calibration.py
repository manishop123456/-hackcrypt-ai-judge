"""Human and AI calibration on five fixed synthetic decks.

No participant submission is read here. Evaluators score each sample without seeing
other votes, the earlier AI marks or the intended quality. The administrator records
the committee reference after at least two votes. AI runs are compared with it.
"""

import io
import json
import time

from fastapi import HTTPException
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Inches, Pt

import engine
import slides
from baseline import CASES, RATINGS, SAMPLES
from core import (
    LOCK,
    RUBRIC,
    USERS,
    audit,
    connect,
    evaluation_open,
    now,
    plan,
    put,
    reason_text,
    score,
    setting,
)
from judging import human_score

PROBLEM = "PS-2"



def fixture(case):
    deck = Presentation()
    deck.slide_width = Inches(13.333)
    deck.slide_height = Inches(7.5)
    for title, body in CASES[case]:
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = RGBColor(10, 10, 12)
        for msg, top, size, color in [
            (title, 1, 38, (255, 65, 85)),
            (body, 2.4, 24, (244, 244, 244)),
        ]:
            if not msg:
                continue
            frame = slide.shapes.add_textbox(
                Inches(1), Inches(top), Inches(11.2), Inches(4)
            ).text_frame
            frame.word_wrap = True
            frame.text = msg
            font = frame.paragraphs[0].font
            font.size = Pt(size)
            font.bold = top == 1
            font.color.rgb = RGBColor(*color)
    buf = io.BytesIO()
    deck.save(buf)
    data = buf.getvalue()
    pages = slides.extract_ppt(data)
    text = "\n\n".join(
        f"[Slide {n}]\n{body}" for n, (body, _, _) in enumerate(pages, 1)
    )
    return data, text


def sample(n):
    if n not in SAMPLES:
        raise HTTPException(404, "Unknown sample.")
    return "\n\n".join(
        f"[Slide {page}]\n" + "\n".join(x for x in slide if x)
        for page, slide in enumerate(CASES[SAMPLES[n]], 1)
    )


def ratings_of(row):
    return json.loads(row["ratings"])


def has_reference(c, n):
    return bool(
        c.execute("SELECT 1 FROM calibration_reference WHERE sample=?", (n,)).fetchone()
    )


def voters(c, n):
    return {
        r[0]
        for r in c.execute("SELECT actor FROM calibration_votes WHERE sample=?", (n,))
    }


def vote(n, u, body):
    sample(n)
    ratings = body.get("ratings")
    human_score(ratings)
    note = reason_text(body.get("note"), 10)
    with LOCK, connect() as c:
        evaluation_open(c)
        if has_reference(c, n):
            raise HTTPException(409, "The committee reference is already recorded.")
        who = voters(c, n)
        if u == "admin" and u in who and len(who) > 1:
            raise HTTPException(
                409, "Your vote is final because you can now see the other votes."
            )
        c.execute(
            "INSERT INTO calibration_votes VALUES(?,?,?,?,?) ON CONFLICT(sample,actor) DO UPDATE SET ratings=excluded.ratings,note=excluded.note,at=excluded.at",
            (n, u, json.dumps(ratings), note, now()),
        )
        audit(c, u, None, "CALIBRATION_VOTE", f"Sample {n}")
    return {"score": human_score(ratings)}


def reference(n, u, body):
    sample(n)
    ratings = body.get("ratings")
    value = human_score(ratings)
    note = reason_text(body.get("note"), 10)
    with LOCK, connect() as c:
        evaluation_open(c)
        if has_reference(c, n):
            raise HTTPException(
                409, "The reference is final because AI marks are now visible."
            )
        votes = len(voters(c, n))
        if votes < 2:
            raise HTTPException(409, "At least two evaluators must score it first.")
        if votes < len(USERS) and body.get("early") is not True:
            raise HTTPException(
                409,
                f"{votes} of {len(USERS)} evaluators have scored. Recording now ends voting for the others.",
            )
        c.execute(
            "INSERT INTO calibration_reference VALUES(?,?,?,?)",
            (n, json.dumps(ratings), note, now()),
        )
        audit(c, u, None, "CALIBRATION_REFERENCE", f"Sample {n} / {value} / {votes} votes")
    return {"score": value}


def run_case(n, which, u="calibration"):
    """One synthetic pass with the selected provider. Participant gates do not apply."""
    text = sample(n)
    if which not in ("alpha", "beta"):
        raise HTTPException(400, "Choose alpha or beta.")
    with engine.AI_LOCK:
        with LOCK, connect() as c:
            evaluation_open(c)
            chosen = engine.mode(c)
            if chosen == "manual":
                raise HTTPException(409, "AI disabled. Select an AI mode first.")
            model = engine.active_model(c)
            if not model:
                raise HTTPException(409, "Select a model first.")
            setup = plan(c)
            request = {
                "ps": PROBLEM,
                "text": text,
                "guidance": setting(c, "guidance"),
            }
            if chosen != "local":
                request["call"] = engine.reserve(c, None, "calibration-" + which)
        call = engine.call_local if chosen == "local" else engine._generate
        obj = dict(call(request, which, model), at=now(), mode=chosen, plan=setup)
        with LOCK, connect() as c:
            c.execute(
                "INSERT INTO calibration_runs(sample,kind,at,result) VALUES(?,?,?,?)",
                (n, which, now(), json.dumps(obj)),
            )
            # The administrator also votes, so no score may appear here or in the audit log.
            audit(c, u, None, "CALIBRATION_RUN", f"Sample {n} / {which}")
            sealed = not has_reference(c, n)
    if sealed:
        return {"sealed": True}
    return {"score": obj["score"], "raw_score": obj["raw_score"], "flags": obj["flags"]}


def latest(c, n):
    """The newest run of each pass, for the newest setup only."""
    rows = c.execute(
        "SELECT kind,result FROM calibration_runs WHERE sample=? ORDER BY id DESC", (n,)
    ).fetchall()
    result = {}
    for r in rows:
        obj = json.loads(r["result"])
        if not result:
            setup = obj["plan"]
        if obj["plan"] == setup:
            result.setdefault(r["kind"], obj)
    return result


def mean(rows):
    return [sum(x) / len(rows) for x in zip(*rows)]


def report(c):
    """Compare earlier and current AI marks with the committee references."""
    refs = {
        r["sample"]: ratings_of(r)
        for r in c.execute("SELECT * FROM calibration_reference")
    }
    old, new, gaps, issues, slots = [], [], [], 0, 0
    people, spread, disagreements = {}, [], []
    for n in SAMPLES:
        if n not in refs:
            continue
        runs = latest(c, n)
        votes = {
            r["actor"]: ratings_of(r)
            for r in c.execute("SELECT * FROM calibration_votes WHERE sample=?", (n,))
        }
        for u, v in votes.items():
            people.setdefault(u, []).append(abs(score_of(v) - score_of(refs[n])))
        spread.append([max(x) - min(x) for x in zip(*votes.values())])
        for obj in runs.values():
            slots += len(RUBRIC)
            issues += sum(
                x["raw"] > 0 and x["status"] != "SUPPORTED" for x in obj["checks"]
            )
        previous = mean(list(RATINGS[n].values()))
        old.append(abs(score_of(previous) - score_of(refs[n])))
        if runs:
            current = mean([r["ratings"] for r in runs.values()])
            new.append(abs(score_of(current) - score_of(refs[n])))
            gaps.append([a - h for a, h in zip(current, refs[n])])
            total = score_of(current) - score_of(refs[n])
            if abs(total) >= 15:
                disagreements.append(dict(sample=n, criterion="Total / 100", gap=total))
            disagreements += [
                dict(sample=n, criterion=k, gap=d)
                for (k, _), d in zip(RUBRIC, gaps[-1])
                if abs(d) >= 1
            ]
    bias = mean(gaps) if gaps else []
    advice = " ".join(
        f"{k}: earlier marks were {abs(d):.1f} rating points {'above' if d > 0 else 'below'} the committee. "
        + (
            "Require more specific evidence before raising this rating."
            if d > 0
            else "Look for a supporting quote you may have missed. Never raise a rating without one."
        )
        for (k, _), d in zip(RUBRIC, bias)
        if abs(d) >= 0.75
    )
    return dict(
        references=len(refs),
        v3_error=sum(old) / len(old) if old else None,
        v4_error=sum(new) / len(new) if new else None,
        compared=len(new),
        bias=bias,
        # Rating points from 0 to 5. The sign is lost here and kept in bias.
        criterion_error=mean([[abs(d) for d in g] for g in gaps]) if gaps else [],
        criterion_spread=mean(spread) if spread else [],
        disagreements=disagreements,
        evaluators={u: sum(v) / len(v) for u, v in sorted(people.items())},
        suggestion=advice,
        v3_issues=6,
        v3_slots=70,
        v4_issues=issues,
        v4_slots=slots,
    )


def score_of(ratings):
    return sum(x * w for x, (_, w) in zip(ratings, RUBRIC)) / 5


def workspace(c, u):
    """Other votes and AI marks stay hidden until they cannot influence this reviewer."""
    items = []
    for n in SAMPLES:
        votes = c.execute(
            "SELECT * FROM calibration_votes WHERE sample=? ORDER BY actor", (n,)
        ).fetchall()
        ref = c.execute(
            "SELECT * FROM calibration_reference WHERE sample=?", (n,)
        ).fetchone()
        mine = next((v for v in votes if v["actor"] == u), None)
        item = dict(
            id=n,
            text=sample(n),
            votes=len(votes),
            mine=dict(ratings=ratings_of(mine), note=mine["note"]) if mine else None,
            reference=dict(
                ratings=ratings_of(ref),
                note=ref["note"],
                score=score_of(ratings_of(ref)),
            )
            if ref
            else None,
        )
        if ref or (u == "admin" and mine):
            item["others"] = [
                dict(
                    actor=v["actor"],
                    ratings=ratings_of(v),
                    score=score_of(ratings_of(v)),
                    note=v["note"],
                )
                for v in votes
            ]
        if ref:
            item["v3"] = {k: score(v) for k, v in RATINGS[n].items()}
            item["runs"] = {
                k: dict(
                    score=v["score"],
                    raw_score=v["raw_score"],
                    ratings=v["ratings"],
                    model=v["model"],
                    mode=v["mode"],
                    flags=v["flags"],
                )
                for k, v in sorted(latest(c, n).items())
            }
        items.append(item)
    data = dict(samples=items, problem=PROBLEM)
    if u == "admin":
        data["report"] = report(c)
        data["guidance"] = setting(c, "guidance")
        data["run_counts"] = {
            r[0]: r[1]
            for r in c.execute(
                "SELECT sample,count(*) FROM calibration_runs GROUP BY sample"
            )
        }
    return data


def set_guidance(u, body):
    """A new prompt revision. Queued AI work must be approved again."""
    text = str(body.get("text") or "").strip()
    if len(text) > 2000:
        raise HTTPException(400, "Limit guidance to 2,000 characters.")
    with LOCK, connect() as c:
        evaluation_open(c)
        put(c, "guidance", text)
        put(c, "prompt_revision", int(setting(c, "prompt_revision", "0")) + 1)
        audit(c, u, None, "CALIBRATION_GUIDANCE", text or "Cleared")
        return {"revision": int(setting(c, "prompt_revision"))}


def run():
    """Command line: one pass of each kind per sample for the current setup."""
    with connect() as c:
        setup = plan(c)
        done = {
            (r["sample"], r["kind"])
            for r in c.execute("SELECT sample,kind,result FROM calibration_runs")
            if json.loads(r["result"])["plan"] == setup
        }
        local = engine.mode(c) == "local"
    print("Setup", setup, flush=True)
    for n in SAMPLES:
        for which in ("alpha", "beta"):
            if (n, which) in done:
                continue
            while not local:
                with connect() as c:
                    q = engine.usage(c)
                if q["today"] >= q["daily"]:
                    raise HTTPException(429, "Local daily budget reached")
                if q["minute"] < q["rpm"] and not q["cooldown"]:
                    break
                time.sleep(3)
            result = run_case(n, which)
            print(n, which, result, flush=True)


if __name__ == "__main__":
    try:
        run()
    except HTTPException as e:
        raise SystemExit(e.detail)
