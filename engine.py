"""AI transport and evaluation modes.

manual  no AI. The default.
dual    Gemini Alpha and Beta for every released deck.
saver   Gemini Alpha, then Beta only when Alpha raises a flag or an admin asks.
local   Ollama Alpha and Beta on this computer. Slide text never leaves it.

Gemini sees only numbered text that an administrator released.
"""

import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import requests
from fastapi import HTTPException

import evidence
from baseline import RULES
from core import (
    LOCK,
    WEB,
    audit,
    connect,
    evaluation_open,
    get,
    now,
    parsed,
    plan,
    put,
    record,
    setting,
    sign,
)

URL = "https://generativelanguage.googleapis.com/v1beta/models"
MODES = ("manual", "dual", "saver", "local")
PII = re.compile(
    r"[\w.+-]+@[\w.-]+|(?:\+?\d[\s().-]*){9,}|(?:https?://|www\.|linkedin\.com|github\.com)\S+|(?:team (?:name|leader|members?)|presented by|contact|address|roll no|student id)\s*[:\-]?[^\n]*",
    re.I,
)


def redact(t):
    text = PII.sub("[redacted]", t["text"])
    if t["name"]:
        text = re.sub(r"\b" + re.escape(t["name"]) + r"\b", "[team]", text, flags=re.I)
    return text


def check_clearance(t, text):
    numbers = re.findall(r"\[Slide (\d+)\]", text)
    if (
        not t["file_hash"]
        or len(text) > 35000
        or numbers != list(map(str, range(1, t["slides"] + 1)))
    ):
        raise HTTPException(
            400, "Keep every slide header in order. Limit 35,000 characters."
        )
    if PII.search(text) or (
        len(t["name"]) > 2
        and re.search(r"\b" + re.escape(t["name"]) + r"\b", text, re.I)
    ):
        raise HTTPException(
            400,
            "Remove possible identifiers, names, contacts and URLs before clearance.",
        )


def credentials():
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise HTTPException(503, "Gemini key missing")
    return {"x-goog-api-key": key}


def discover():
    ids = []
    params = {"pageSize": 100}
    try:
        for _ in range(10):
            r = requests.get(
                URL,
                headers=credentials(),
                params=params,
                timeout=20,
                allow_redirects=False,
            )
            if r.status_code != 200:
                raise HTTPException(502, f"Model discovery HTTP {r.status_code}")
            data = r.json()
            for m in data["models"]:
                name = m["name"].removeprefix("models/")
                if (
                    "generateContent" in m.get("supportedGenerationMethods", [])
                    and re.fullmatch(r"gemini-[\w.-]+", name)
                    and not re.search(
                        "image|audio|robotics|tts|live|computer-use|deep-research", name
                    )
                ):
                    ids.append(name)
            if not data.get("nextPageToken"):
                break
            params["pageToken"] = data["nextPageToken"]
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Model discovery unavailable")
    with LOCK, connect() as c:
        put(c, "models", json.dumps(ids))
        put(c, "models_at", now())
    return ids


def model_id(c):
    return setting(c, "model", os.getenv("GEMINI_MODEL", ""))


def mode(c):
    value = setting(c, "mode", "manual")
    return value if value in MODES else "manual"


def active_model(c):
    return setting(c, "local_model") if mode(c) == "local" else model_id(c)


def ollama_url():
    """Only this computer. A remote host would send slides over the network."""
    url = os.getenv("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    p = urlparse(url)
    if p.scheme != "http" or p.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise HTTPException(503, "OLLAMA_URL must point to this computer.")
    return url


def ollama(method, path, timeout, payload=None):
    with requests.Session() as client:
        client.trust_env = False
        return client.request(
            method,
            ollama_url() + path,
            json=payload,
            timeout=timeout,
            allow_redirects=False,
        )


def is_cloud(item):
    """Ollama can forward some models to its hosted service. Those are not local."""
    name = str(item.get("name", ""))
    return bool(
        item.get("remote_host")
        or item.get("remote_model")
        or re.search(r"[:-]cloud$", name)
    )


def discover_local():
    try:
        r = ollama("GET", "/api/tags", (2, 10))
        if r.status_code != 200:
            raise ValueError()
        ids = [
            m["name"]
            for m in r.json()["models"]
            if not is_cloud(m) and re.fullmatch(r"[\w./:-]{1,150}", m["name"])
        ]
    except HTTPException:
        raise
    except Exception:
        with LOCK, connect() as c:
            put(c, "local_models", "[]")
            put(c, "local_at", now())
        raise HTTPException(
            502, "Ollama is not reachable on this computer. Install or start it first."
        )
    with LOCK, connect() as c:
        put(c, "local_models", json.dumps(ids))
        put(c, "local_at", now())
    return ids


def available(c):
    """Whether the selected mode may evaluate participant decks, and why not."""
    current = mode(c)
    if current == "manual":
        return False, "AI disabled. Complete manual evaluation is selected."
    if WEB:
        from cloud import tasks

        return tasks.available(c, plan(c))
    if current == "local":
        chosen = setting(c, "local_model")
        if not chosen or chosen not in json.loads(setting(c, "local_models", "[]")):
            return False, "AI disabled. Discover and select an installed Ollama model."
        return True, "Ollama on this computer / " + chosen
    if os.getenv("ALLOW_GEMINI") != "1":
        return (
            False,
            "AI disabled. Participant Gemini processing awaits data-use permission.",
        )
    if not allowed(c):
        return (
            False,
            "AI disabled. Confirm a listed Gemini model and free access first.",
        )
    return True, "Gemini / " + model_id(c)


def dispatchable(c):
    if (
        not available(c)[0]
        or setting(c, "paused") == "1"
        or setting(c, "evaluation_lock") == "1"
    ):
        return False
    if mode(c) == "local":
        return True
    limits = usage(c)
    return (
        limits["today"] < limits["daily"]
        and limits["minute"] < limits["rpm"]
        and not limits["cooldown"]
    )


def confirmation(model):
    return sign("free-tier:" + model + ":" + os.getenv("GEMINI_API_KEY", ""))


def allowed(c):
    if WEB:
        from cloud import tasks

        return bool(tasks.worker(c)["confirmed"])
    model = model_id(c)
    return bool(
        os.getenv("GEMINI_API_KEY")
        and model
        and model in json.loads(setting(c, "models", "[]"))
        and setting(c, "free_model") == confirmation(model)
    )


def usage(c):
    pacific = datetime.now(ZoneInfo("America/Los_Angeles"))
    start = pacific.replace(hour=0, minute=0, second=0, microsecond=0)
    day = start.astimezone(timezone.utc).isoformat(timespec="seconds")
    minute = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(
        timespec="seconds"
    )
    kinds = {
        r[0]: r[1]
        for r in c.execute(
            "SELECT pass,count(*) FROM api_calls WHERE at>=? GROUP BY pass", (day,)
        )
    }
    reported = c.execute(
        "SELECT count(total),sum(total) FROM (SELECT tokens_in+tokens_out total FROM api_calls WHERE at>=?) t",
        (day,),
    ).fetchone()
    return dict(
        kinds=kinds,
        failed=c.execute(
            "SELECT count(*) FROM api_calls WHERE at>=? AND outcome NOT IN ('','ok','external')",
            (day,),
        ).fetchone()[0],
        # Only what Google returned. The API has no field for requests used today.
        provider=dict(
            responses=reported[0],
            tokens=reported[1] or 0,
            limit=json.loads(setting(c, "provider_limit", "null")),
        ),
        reset=(start + timedelta(days=1))
        .astimezone(timezone.utc)
        .isoformat(timespec="seconds"),
        daily=int(setting(c, "daily", os.getenv("GEMINI_DAILY_LIMIT", "20"))),
        rpm=int(setting(c, "rpm", os.getenv("GEMINI_RPM", "2"))),
        today=c.execute(
            "select count(*) from api_calls where at>=?", (day,)
        ).fetchone()[0],
        minute=c.execute(
            "select count(*) from api_calls where at>? and pass!='external'",
            (minute,),
        ).fetchone()[0],
        cooldown=max(0, int(float(setting(c, "retry_at", "0")) - time.time())),
    )


def reserve(c, i, which):
    """Count one request before it is sent. Returns its id for the transport."""
    if not allowed(c):
        raise HTTPException(
            409, "Discover models and confirm free-tier project and model first."
        )
    return count_call(c, i, which, model_id(c))


def count_call(c, i, which, model):
    if not c.in_transaction:
        c.execute("BEGIN IMMEDIATE")
    limits = usage(c)
    if limits["today"] >= limits["daily"]:
        raise HTTPException(429, "Daily budget reached")
    if limits["minute"] >= limits["rpm"] or limits["cooldown"]:
        raise HTTPException(429, "Minute limit or provider cooldown")
    return c.execute(
        "INSERT INTO api_calls(at,team,pass,model,outcome) VALUES(?,?,?,?,'no reply') RETURNING id",
        (now(), i, which, model),
    ).fetchall()[0][0]


def settle(call, outcome, data=None):
    """Record the result and the token counts Google returned, if any."""
    meta = data.get("usageMetadata") if isinstance(data, dict) else None
    meta = meta if isinstance(meta, dict) else {}

    def number(*keys):
        found = [meta[k] for k in keys if type(meta.get(k)) is int]
        return sum(found) if found else None

    with LOCK, connect() as c:
        c.execute(
            "UPDATE api_calls SET outcome=?,tokens_in=?,tokens_out=? WHERE id=?",
            (
                outcome,
                number("promptTokenCount"),
                number("candidatesTokenCount", "thoughtsTokenCount"),
                call,
            ),
        )


def record_external(u, body):
    """Count requests made with the same Google project outside this portal."""
    from core import reason_text

    count, note = body.get("count"), reason_text(body.get("note"), 5)
    if type(count) is not int or not 1 <= count <= 1000:
        raise HTTPException(400, "Enter 1 to 1000 requests.")
    with LOCK, connect() as c:
        c.executemany(
            "INSERT INTO api_calls(at,team,pass,model,outcome) VALUES(?,NULL,'external','','external')",
            [(now(),)] * count,
        )
        audit(c, u, None, "EXTERNAL_REQUESTS", f"{count} / {note}")
        return {"today": usage(c)["today"]}


def cool_down(response):
    """Respect a provider refusal. A used-up daily quota waits for the Pacific reset."""
    delay = response.headers.get("Retry-After", "")
    wait = int(delay) if delay.isdecimal() else 60
    violation = {}
    try:
        for part in response.json()["error"]["details"]:
            found = re.fullmatch(r"(\d+)(?:\.\d+)?s", str(part.get("retryDelay", "")))
            if found:
                wait = max(wait, int(found[1]) + 1)
            for v in part.get("violations", []):
                if not violation or "PerDay" in str(v.get("quotaId")):
                    violation = v
    except Exception:
        pass
    until = time.time() + max(60, wait)
    with LOCK, connect() as c:
        if "PerDay" in str(violation.get("quotaId")):
            until = max(until, datetime.fromisoformat(usage(c)["reset"]).timestamp())
        put(c, "retry_at", until)
        put(
            c,
            "provider_limit",
            json.dumps(
                dict(
                    at=now(),
                    quota=str(violation.get("quotaId", "not stated"))[:120],
                    value=str(violation.get("quotaValue", "not stated"))[:20],
                )
            ),
        )


def call_gemini(t, which, model=None):
    if which != "test" and os.getenv("ALLOW_GEMINI") != "1":
        raise HTTPException(503, "Participant AI processing disabled.")
    return _generate(t, which, model or os.getenv("GEMINI_MODEL", ""))


def call_local(t, which, model):
    """Run one pass on this computer with the same prompt, schema and checks."""
    system, user = evidence.prompt(t, which, RULES)
    payload = {
        "model": model,
        "stream": False,
        "format": evidence.schema(evidence.TRACKS[t["ps"]]["id"]),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "options": {
            "temperature": 0,
            # Slide text is limited to 35,000 characters. Truncation would hide slides.
            "num_ctx": min(32768, 8192 + (len(system) + len(user)) // 3),
            "num_predict": 6000,
        },
    }
    try:
        r = ollama("POST", "/api/chat", (4, 600), payload)
        if r.status_code != 200:
            raise HTTPException(
                502, f"Ollama HTTP {r.status_code}. Check the installed model."
            )
        data = r.json()
        if data.get("done_reason") == "length":
            raise HTTPException(502, "Ollama stopped early. No marks saved.")
        return evidence.validate_result(data["message"]["content"], t, model)
    except HTTPException:
        raise
    except requests.Timeout:
        raise HTTPException(504, "Ollama timed out")
    except requests.ConnectionError:
        raise HTTPException(502, "Ollama is not running on this computer.")
    except Exception:
        raise HTTPException(502, "Invalid Ollama response. No marks saved.")


def _generate(t, which, model):
    """The only place that sends generateContent. Nothing leaves without being counted."""
    if not re.fullmatch(r"[\w.-]+", model):
        raise HTTPException(400, "Invalid model")
    headers = credentials()
    # A reservation covers one attempt. Every later attempt is counted again.
    call = t.pop("call", None)
    if not call:
        with LOCK, connect() as c:
            call = count_call(c, None, which, model)
    outcome, data = "network error", None
    system, user = evidence.prompt(t, which, RULES)
    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseJsonSchema": evidence.schema(evidence.TRACKS[t["ps"]]["id"]),
            "temperature": 0.2,
        },
    }
    try:
        r = requests.post(
            URL + "/" + model + ":generateContent",
            headers=headers,
            json=payload,
            timeout=(8, 90),
            allow_redirects=False,
        )
        outcome = f"http {r.status_code}"
        if r.status_code == 429:
            cool_down(r)
            raise HTTPException(429, "Provider quota reached")
        if r.status_code != 200:
            raise HTTPException(
                502, f"Gemini HTTP {r.status_code}. Check free access and model."
            )
        outcome = "invalid reply"
        data = r.json()
        raw = "".join(
            p.get("text", "")
            for p in data["candidates"][0]["content"]["parts"]
            if not p.get("thought")
        )
        if headers["x-goog-api-key"] in raw:
            raise ValueError()
        result = evidence.validate_result(raw, t, model)
        outcome = "ok"
        return result
    except HTTPException:
        raise
    except requests.Timeout:
        outcome = "timeout"
        raise HTTPException(504, "Gemini timed out")
    except Exception:
        raise HTTPException(
            502, "Invalid model response or network failure. No marks saved."
        )
    finally:
        settle(call, outcome, data)


AI_LOCK = threading.Lock()


SAMPLE = {
    "ps": "PS-2",
    "text": "[Slide 1]\nSynthetic hospital demo forecasts bed demand from hourly aggregate counts using a moving average.",
}


def synthetic():
    """Check the selected provider with one fixed synthetic slide."""
    request = dict(SAMPLE)
    with AI_LOCK:
        with LOCK, connect() as c:
            local = mode(c) == "local"
            if local:
                model = setting(c, "local_model")
                if not model:
                    raise HTTPException(409, "Select an installed Ollama model first.")
            else:
                request["call"] = reserve(c, None, "test")
                model = model_id(c)
        key = "local_tested" if local else "tested"
        try:
            obj = (call_local if local else call_gemini)(request, "test", model)
        except HTTPException as e:
            with LOCK, connect() as c:
                put(c, key, "Failed / " + e.detail)
            raise
        with LOCK, connect() as c:
            put(c, key, model + " OK / " + now())
            audit(c, "admin", None, "SYNTHETIC_TEST", model)
        return {"validated": True, "criteria": len(obj["ratings"])}


def test_provider():
    """Refresh the list of models, then run the synthetic slide."""
    with connect() as c:
        local = mode(c) == "local"
    if local:
        discover_local()
    else:
        discover()
    return synthetic()


def complete(t):
    """Both passes are done, or quota saving found no reason for a second one."""
    a = parsed(t["alpha"])
    return bool(a and (t["beta"] or (a.get("mode") == "saver" and not t["force_beta"])))


def ready(t, local=False):
    """Local passes skip Gemini clearance because the text stays on this computer."""
    cleared = t["consent"] and t["permission"] and t["cleared"]
    return bool(
        t["eligibility"] == "eligible"
        and t["file_hash"]
        and (cleared or (local and t["slides"]))
        and t.get("late", 0) in (0, 2)
        and not t.get("superseded_by")
        and not t["human"]
        and not complete(t)
    )


def released(t, local):
    return t["cleared"] if t["consent"] and t["cleared"] or not local else redact(t)


def request_for(c, t, text):
    """Keep the untouched extraction beside the released text for validation."""
    pages = c.execute(
        "SELECT page,content,notes,visuals FROM slides WHERE team=? AND version=? ORDER BY page",
        (t["id"], t["version"]),
    ).fetchall()
    return dict(
        ps=t["ps"],
        text=text,
        slides=t["slides"],
        original={
            p["page"]: p["content"] + "\nSpeaker notes: " + (p["notes"] or "")
            for p in pages
        }
        or t["text"],
        visuals=[p["page"] for p in pages if json.loads(p["visuals"] or "[]")],
        guidance=setting(c, "guidance"),
    )


def evaluate(i, u, version=None):
    with AI_LOCK:
        with LOCK, connect() as c:
            evaluation_open(c)
            t = get(c, i)
            chosen = mode(c)
            local = chosen == "local"
            if not ready(t, local) or (version and version != t["version"]):
                raise HTTPException(409, "Check eligibility, version and clearance.")
            ok, why = available(c)
            if not ok or setting(c, "paused") == "1":
                raise HTTPException(409, why if not ok else "AI paused.")
            text = released(t, local)
            if not local:
                check_clearance(t, text)
            model = active_model(c)
            setup = plan(c)
            first = parsed(t["alpha"])
            which = "beta" if first else "alpha"
            if first and (
                first["model"] != model
                or first.get("plan", setup).split("|")[2] != setup.split("|")[2]
            ):
                raise HTTPException(
                    409, "Restore the Alpha model and guidance before running Beta."
                )
            request = request_for(c, t, text)
            if not local:
                request["call"] = reserve(c, i, which)
            c.execute("UPDATE teams SET stage='AI_PROCESSING' WHERE id=?", (i,))
        try:
            obj = (call_local if local else call_gemini)(request, which, model)
        except HTTPException as e:
            with LOCK, connect() as c:
                c.execute(
                    "UPDATE teams SET stage='PROCESSING_FAILED',ai_error=? WHERE id=? AND version=? AND stage='AI_PROCESSING'",
                    (e.detail, i, t["version"]),
                )
                audit(c, u, i, "AI_ERROR", e.detail)
            raise
        obj = dict(obj, at=now(), mode=chosen, plan=setup)
        with LOCK, connect() as c:
            current = get(c, i)
            record(c, t, u, which, obj)
            if (
                current["version"] != t["version"]
                or current["human"]
                or current["cleared"] != t["cleared"]
                or bool(current["consent"]) != bool(t["consent"])
                or current["superseded_by"]
                or setting(c, "frozen") == "1"
            ):
                audit(c, u, i, "AI_ARCHIVED", "Submission changed during pass")
                return {"complete": True, "archived": True}
            second = int(
                which == "alpha" and chosen == "saver" and bool(obj.get("flags"))
            )
            c.execute(
                f"UPDATE teams SET {which}=?,force_beta=CASE WHEN ?=1 THEN 1 ELSE force_beta END,revision=revision+1,ai_error='' WHERE id=?",
                (json.dumps(obj), second, i),
            )
            done = complete(get(c, i))
            c.execute(
                "UPDATE teams SET stage=? WHERE id=?",
                ("AI_COMPLETED" if done else "READY_FOR_AI", i),
            )
            audit(c, u, i, "AI_" + which.upper(), obj["score"])
        return {"pass": which, "score": obj["score"], "complete": done}


def request_second(i, u, body):
    """Ask for a Beta pass on a deck that quota saving finished after Alpha."""
    from core import guard

    with LOCK, connect() as c:
        t = get(c, i)
        guard(c, t, body)
        if not t["alpha"] or t["beta"] or t["force_beta"] or t["human"]:
            raise HTTPException(409, "A second pass is not available for this record.")
        c.execute(
            "UPDATE teams SET force_beta=1,stage='READY_FOR_AI',revision=revision+1 WHERE id=?",
            (i,),
        )
        audit(c, u, i, "BETA_REQUESTED")
    return {"ok": True}
