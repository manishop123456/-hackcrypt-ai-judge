"""Read-only Google transports and repeatable ingestion."""

import csv
import io
import json
import os
import re
import threading
import time
from datetime import datetime
from urllib.parse import quote, urljoin, urlparse

import requests
from fastapi import HTTPException
from openpyxl import load_workbook

import deadline
from core import (
    LOCK,
    MAX,
    USERS,
    audit,
    connect,
    drive_id,
    enqueue,
    flag,
    get,
    mutable,
    new_version,
    now,
    put,
    reason_text,
    setting,
    sign,
)
from slides import check_zip

ALIASES = {
    "timestamp": r"timestamp|submitted at|submission (?:time|date)",
    "email": r"(?:team leader )?email(?: address| id)?",
    "name": r"(?:your )?team name|name of (?:the )?team",
    "leader": r"team leader(?: name)?|leader name",
    "contact": r"(?:team leader )?(?:contact|mobile|phone)(?: number| no)?",
    "ps": r".*problem statement.*|ps(?: id)?",
    "file": r".*\b(?:pptx?|presentation|slide deck|pitch deck)\b.*",
    "repo": r".*(?:github|git |repository).*",
}


def columns(row):
    labels = [re.sub("[^a-z0-9]+", " ", str(x or "").lower()).strip() for x in row]
    cols = {}
    for k, pattern in ALIASES.items():
        matches = [j for j, label in enumerate(labels) if re.fullmatch(pattern, label)]
        if len(matches) > 1:
            raise HTTPException(400, "Ambiguous column for " + k)
        if matches:
            cols[k] = matches[0]
    missing = {"name", "ps", "file", "timestamp"} - cols.keys()
    if missing:
        raise HTTPException(400, "Missing columns " + ", ".join(sorted(missing)))
    return cols


def source_mode():
    return (
        "service"
        if os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
        or os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
        else "public"
    )


def google_session(scope):
    try:
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.service_account import Credentials

        scopes = ["https://www.googleapis.com/auth/" + scope + ".readonly"]
        # A hosted website has no private file, so it may hold the key as a setting.
        inline = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
        creds = (
            Credentials.from_service_account_info(json.loads(inline), scopes=scopes)
            if inline
            else Credentials.from_service_account_file(
                os.environ["GOOGLE_APPLICATION_CREDENTIALS"], scopes=scopes
            )
        )
        return AuthorizedSession(creds)
    except Exception:
        raise HTTPException(503, "Check service account credentials and Viewer access.")


def read_google(url, scope):
    try:
        with (
            google_session(scope) if source_mode() == "service" else requests.Session()
        ) as client:
            for _ in range(5):
                with client.get(
                    url, stream=True, timeout=(8, 40), allow_redirects=False
                ) as r:
                    if r.is_redirect and source_mode() == "public":
                        url = urljoin(url, r.headers["Location"])
                        p = urlparse(url)
                        if p.scheme == "https" and (
                            p.hostname
                            in (
                                "drive.google.com",
                                "drive.usercontent.google.com",
                                "docs.google.com",
                            )
                            or (p.hostname or "").endswith(".googleusercontent.com")
                        ):
                            continue
                    if (
                        r.status_code != 200
                        or "html" in r.headers.get("Content-Type", "").lower()
                    ):
                        raise HTTPException(
                            502,
                            "Google denied access or download. Check sharing, range and download permissions.",
                        )
                    b = bytearray()
                    for part in r.iter_content(65536):
                        b.extend(part)
                        if len(b) > MAX:
                            raise HTTPException(413, "Google file exceeds 25 MiB")
                    return bytes(b)
    except HTTPException:
        raise
    except Exception:
        pass
    raise HTTPException(
        502, "Google request failed. Check permissions and connectivity."
    )


def download_drive(fid):
    if not re.fullmatch(r"[\w-]{10,150}", fid):
        raise HTTPException(400, "Invalid Drive ID")
    url = (
        "https://www.googleapis.com/drive/v3/files/" + fid + "?alt=media"
        if source_mode() == "service"
        else "https://drive.google.com/uc?export=download&id=" + fid
    )
    return read_google(url, "drive")


def sheet_id():
    sheet = os.getenv("GOOGLE_SHEET_ID", "")
    if not sheet:
        raise HTTPException(503, "Set GOOGLE_SHEET_ID to the response sheet.")
    if not re.fullmatch(r"[\w-]+", sheet):
        raise HTTPException(400, "Invalid sheet ID")
    return sheet


def sheet_rows():
    sheet = sheet_id()
    if source_mode() == "service":
        rng = quote(os.getenv("GOOGLE_SHEET_RANGE", "Form Responses 1!A:Z"), safe="")
        return json.loads(
            read_google(
                "https://sheets.googleapis.com/v4/spreadsheets/"
                + sheet
                + "/values/"
                + rng,
                "spreadsheets",
            )
        ).get("values", [])
    gid = quote(os.getenv("GOOGLE_SHEET_GID", ""), safe="")
    raw = read_google(
        "https://docs.google.com/spreadsheets/d/"
        + sheet
        + "/export?format=csv"
        + ("&gid=" + gid if gid else ""),
        "spreadsheets",
    )
    return list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))


def parse_rows(raw, xlsx):
    if not xlsx:
        return csv.reader(io.StringIO(raw.decode("utf-8-sig")))
    check_zip(raw)
    book = load_workbook(
        io.BytesIO(raw), read_only=True, data_only=True, keep_links=False
    )
    if (book.active.max_row or 0) > 10001 or (book.active.max_column or 0) > 200:
        raise HTTPException(400, "Workbook exceeds row/column limits.")
    return book.active.iter_rows(values_only=True, max_col=200)


def normalize(s):
    return " ".join(s.casefold().split())


def stamp(s):
    for fmt in (
        "%m/%d/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(s.split(".")[0], fmt).isoformat(sep=" ")
        except ValueError:
            pass
    return s


def import_rows(rows, u):
    rows = iter(rows)
    cols = columns(next(rows, []))
    counts = dict(added=0, updated=0, skipped=0, invalid=0, duplicates=0, late=0)
    seen = {}
    with LOCK, connect() as c:
        mutable(c)
        # Closing intake freezes the on-time set. Later responses are still recorded.
        limit = deadline.cutoff(c)
        for number, row in enumerate(rows, 2):
            if number > 10001:
                raise HTTPException(400, "Use a maximum of 10,000 responses.")
            if not any(row):
                continue
            d = {
                k: str(row[j] or "").strip() if j < len(row) else ""
                for k, j in cols.items()
            }
            fid = drive_id(d["file"])
            name = d["name"]
            ts = stamp(d["timestamp"])
            match = re.match(r"^(?:PS\s*[-:]?\s*)?0?([1-5])\b", d["ps"], re.I)
            if (
                not match
                or not name
                or not fid
                or not ts
                or len(name) > 160
                or len(ts) > 80
            ):
                c.execute(
                    "INSERT INTO sync_issues(at,row_number,reason) VALUES(?,?,?)",
                    (
                        now(),
                        number,
                        "Missing or invalid name, timestamp, Drive link or problem statement",
                    ),
                )
                counts["invalid"] += 1
                continue
            ps = "PS-" + match[1]
            email = normalize(d.get("email", ""))
            eh = sign(email) if email else ""
            repo = d.get("repo", "")
            if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/?", repo, re.I):
                repo = ""
            fp = sign(json.dumps([ts, normalize(name), eh, ps, fid, repo]))
            seen[fp] = seen.get(fp, 0) + 1
            repeated = seen[fp] > 1
            if repeated:
                fp = sign(fp + "#" + str(seen[fp]))
            old = c.execute(
                "SELECT team FROM responses WHERE fingerprint=?", (fp,)
            ).fetchone()
            if old:
                counts["skipped"] += 1
                if repeated:
                    counts["duplicates"] += 1
                continue
            legacy = c.execute(
                "SELECT team FROM responses WHERE fingerprint=?", ("legacy:" + fid,)
            ).fetchone()
            if legacy:
                t = get(c, legacy[0])
                if normalize(t["name"]) == normalize(name) and t["ps"] == ps:
                    c.execute(
                        "UPDATE responses SET fingerprint=?,submitted=? WHERE fingerprint=?",
                        (fp, ts, "legacy:" + fid),
                    )
                    c.execute("UPDATE teams SET repo=? WHERE id=?", (repo, t["id"]))
                    counts["skipped"] += 1
                    continue
            late = deadline.is_late(limit, ts, now())
            # Prefer the record in force: not replaced, and on time for an on-time row.
            candidates = [
                dict(r)
                for r in c.execute(
                    "SELECT id,name,email_hash,source_id,submitted,late,ps,superseded_by FROM teams ORDER BY superseded_by IS NOT NULL,CASE WHEN late=1 THEN 1 ELSE 0 END!=?,id DESC",
                    (int(late),),
                )
            ]
            candidates = [
                r
                for r in candidates
                if r["source_id"] == fid
                or normalize(r["name"]) == normalize(name)
                or (eh and r["email_hash"] == eh)
            ]
            t = next((r for r in candidates if r["source_id"] == fid), None)
            if not t:
                t = next(
                    (
                        r
                        for r in candidates
                        if normalize(r["name"]) == normalize(name)
                        and (not eh or not r["email_hash"] or r["email_hash"] == eh)
                    ),
                    None,
                )
            if not t and eh:
                t = next(
                    (
                        r
                        for r in candidates
                        if r["email_hash"] == eh and stamp(r["submitted"]) == ts
                    ),
                    None,
                )
            if not t and not eh:
                t = next(
                    (r for r in candidates if normalize(r["name"]) == normalize(name)),
                    None,
                )
            source = fid
            if t and (
                (late and t["late"] != 1 and (fid != t["source_id"] or ps != t["ps"]))
                or (not late and t["late"] == 1 and fid != t["source_id"])
            ):
                # A late change never replaces on-time work. It waits as its own record
                # until the administrator approves or rejects it.
                counts["duplicates"] += 1
                if c.execute(
                    "SELECT 1 FROM teams WHERE source_id=?", (fid,)
                ).fetchone():
                    source = fid + "#" + fp[:12]
                t = None
            if t:
                t = get(c, t["id"])
                counts["duplicates"] += 1
                if fid == t["source_id"] and (
                    normalize(t["name"]) != normalize(name)
                    or (eh and t["email_hash"] and t["email_hash"] != eh)
                ):
                    flag(
                        c,
                        t,
                        u,
                        "Duplicate response",
                        "Conflicting team identity on the same Drive file. Reconcile source row "
                        + str(number),
                    )
                    c.execute(
                        "INSERT INTO responses VALUES(?,?,?,?,?,?,?)",
                        (fp, t["id"], t["version"], ts, now(), fid, eh),
                    )
                    continue
                if fid != t["source_id"] or ps != t["ps"]:
                    # Reached by late rows only when the record itself is still late.
                    t = new_version(c, t, u, "Sheet row " + str(number))
                    c.execute("UPDATE teams SET late=? WHERE id=?", (late, t["id"]))
                    counts["updated"] += 1
                elif "Duplicate response" not in json.loads(t["flagged"]):
                    flag(c, t, u, "Duplicate response", "Same Drive file ID")
                i = t["id"]
                c.execute(
                    "UPDATE teams SET submitted=?,name=?,email_hash=?,ps=?,source_id=?,drive_url=?,repo=? WHERE id=?",
                    (
                        ts,
                        name,
                        eh,
                        ps,
                        fid,
                        "https://drive.google.com/open?id=" + fid,
                        repo,
                        i,
                    ),
                )
            else:
                loads = dict(
                    c.execute("SELECT owner,count(*) FROM teams GROUP BY owner")
                )
                owner = min(USERS, key=lambda x: loads.get(x, 0))
                i = c.execute(
                    "INSERT INTO teams(source_id,submitted,name,email_hash,ps,drive_url,repo,owner,received,late) VALUES(?,?,?,?,?,?,?,?,?,?) RETURNING id",
                    (
                        source,
                        ts,
                        name,
                        eh,
                        ps,
                        "https://drive.google.com/open?id=" + fid,
                        repo,
                        owner,
                        now(),
                        int(late),
                    ),
                ).fetchall()[0][0]
                counts["added"] += 1
                audit(c, u, i, "ASSIGNED", owner)
                if late:
                    counts["late"] += 1
                    audit(c, u, i, "LATE_DETECTED", ts)
            t = get(c, i)
            c.execute(
                "INSERT INTO responses VALUES(?,?,?,?,?,?,?)",
                (fp, i, t["version"], ts, now(), fid, eh),
            )
            if setting(c, "process_auto") == "1" and not t["file_hash"]:
                enqueue(c, t, "file")
        audit(c, u, None, "IMPORT", json.dumps(counts))
    return counts


SYNC = threading.Lock()


def synchronize(u, source="sync", rows=None, wait=0):
    if not (SYNC.acquire(timeout=wait) if wait else SYNC.acquire(False)):
        raise HTTPException(409, "Sync already in progress")
    status = "error"
    detail = "Unable to read spreadsheet."
    try:
        if rows is None:
            rows = sheet_rows()
        if source == "test":
            cols = columns(rows[0] if rows else [])
            result = {"columns": list(cols), "responses": sum(any(r) for r in rows[1:])}
        else:
            result = import_rows(rows, u)
        status = "ok"
        detail = json.dumps(result)
        return result
    except HTTPException as e:
        detail = e.detail
        raise
    except Exception:
        raise HTTPException(400, detail)
    finally:
        try:
            with LOCK, connect() as c:
                c.execute(
                    "INSERT INTO sync_history(at,source,status,detail) VALUES(?,?,?,?)",
                    (now(), source, status, detail),
                )
                if source != "upload":
                    put(c, "google", status)
                    if source != "test":
                        put(
                            c,
                            "next_sync",
                            time.time() + int(setting(c, "interval", "5")) * 60,
                        )
                        if status == "ok":
                            put(c, "last_sync", now())
                            put(c, "new_count", result["added"] + result["updated"])
        finally:
            SYNC.release()


def refresh_late(c, u):
    """Recheck undecided records after the deadline or closure changes.

    Approved and rejected entries keep the administrator's decision.
    """
    limit = deadline.cutoff(c)
    marked = cleared = 0
    for t in c.execute(
        "SELECT id,submitted,received,late FROM teams WHERE late IN (0,1) AND superseded_by IS NULL"
    ).fetchall():
        late = int(deadline.is_late(limit, stamp(t["submitted"] or ""), t["received"]))
        if late == t["late"]:
            continue
        c.execute(
            "UPDATE teams SET late=?,revision=revision+1 WHERE id=?", (late, t["id"])
        )
        audit(c, u, t["id"], "LATE_DETECTED" if late else "LATE_CLEARED")
        marked += late
        cleared += not late
    return {"marked": marked, "cleared": cleared}


def set_deadline(u, body):
    with LOCK, connect() as c:
        mutable(c)
        deadline.save(c, u, body)
        changes = refresh_late(c, u)
        return dict(changes, deadline=deadline.status(c))


def set_gate(u, body):
    """Close after a final sync, or reopen with a reason. Never called by a timer."""
    closing = body.get("closed")
    if type(closing) is not bool:
        raise HTTPException(400, "Choose whether to close or reopen intake.")
    with connect() as c:
        mutable(c)
        already = setting(c, "closed") == "1"
    if already == closing:
        raise HTTPException(
            409, "Intake is already " + ("closed." if closing else "open.")
        )
    reason = str(body.get("reason") or "").strip()
    result = None
    if closing and body.get("force") is True:
        reason = reason_text(reason, 5)
    elif closing:
        try:
            result = synchronize(u, "final", wait=60)
        except HTTPException as e:
            raise HTTPException(
                502, "Final synchronization failed. Intake is still open. " + e.detail
            )
    else:
        reason = reason_text(reason, 5)
    with LOCK, connect() as c:
        mutable(c)
        put(c, "closed", int(closing))
        put(c, "closed_at", now() if closing else "")
        if not closing:
            # Any generated or approved draft predates the reopened intake.
            put(c, "phase", "draft")
            put(c, "snapshot", "")
        detail = {"reason": reason, "final_sync": result}
        if closing and result is None:
            detail["final_sync"] = "skipped"
        audit(
            c, u, None, "INTAKE_CLOSED" if closing else "INTAKE_REOPENED", json.dumps(detail)
        )
        changes = refresh_late(c, u)
    return dict(changes, ok=True, closed=closing, final_sync=result)


def test_viewer(u):
    """Verify the service identity against both sources without changing access."""
    if source_mode() != "service":
        raise HTTPException(
            409, "A service account file is required to test restricted Viewer access."
        )
    rows = sheet_rows()
    cols = columns(rows[0] if rows else [])
    fid = next(
        (
            drive_id(r[cols["file"]])
            for r in rows[1:]
            if len(r) > cols["file"] and drive_id(r[cols["file"]])
        ),
        None,
    )
    if not fid:
        raise HTTPException(409, "No valid file link to check.")
    sheet = sheet_id()
    for item in [sheet, fid]:
        try:
            meta = json.loads(
                read_google(
                    "https://www.googleapis.com/drive/v3/files/"
                    + item
                    + "?supportsAllDrives=true&fields=capabilities(canEdit,canDownload,canShare)",
                    "drive",
                )
            )["capabilities"]
        except (ValueError, KeyError):
            raise HTTPException(502, "Cannot verify Google Viewer capabilities.")
        if (
            meta.get("canEdit") is not False
            or meta.get("canShare") is not False
            or not meta.get("canDownload")
        ):
            raise HTTPException(
                409,
                "Check sharing. Viewer without edit or sharing privileges and with download access required.",
            )
    with LOCK, connect() as c:
        audit(c, u, None, "SERVICE_VIEWER_TEST", "Sheet and one linked file passed")
    return {"viewer": True}
