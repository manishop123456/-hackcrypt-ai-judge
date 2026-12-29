import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path

from fastapi import HTTPException

from core import (
    CLOUD,
    DATA,
    LOCK,
    MAX,
    ROOT,
    audit,
    connect,
    flag,
    get,
    guard,
    mutable,
    new_version,
    setting,
)
from intake import download_drive

PROCESS = threading.BoundedSemaphore(2)


def storage(t):
    return DATA / f"{t['id']}-v{t['version']}"


def original(t):
    path = storage(t) / ("original." + t["kind"])
    return path if path.is_file() else DATA / f"{t['id']}.pptx"


def previews(t):
    path = storage(t) / "preview"
    return path if path.exists() else DATA / f"{t['id']}-preview"


@contextmanager
def converted(data, count=0):
    if len(data) > MAX:
        raise HTTPException(413, "File exceeds 25 MiB")
    with PROCESS, tempfile.TemporaryDirectory(dir=DATA) as temp:
        work = Path(temp).resolve()
        (work / "input").write_bytes(data)
        env = {
            k: v
            for k, v in os.environ.items()
            if k.upper()
            in (
                "PATH",
                "SYSTEMROOT",
                "WINDIR",
                "LANG",
                "PROGRAMFILES",
                "SOFFICE_PATH",
                "SYSTEMDRIVE",
            )
        }
        env.update(
            {
                k: str(work)
                for k in (
                    "HOME",
                    "TMP",
                    "TEMP",
                    "TMPDIR",
                    "APPDATA",
                    "LOCALAPPDATA",
                    "USERPROFILE",
                )
            }
        )
        try:
            subprocess.run(
                [sys.executable, "-I", str(ROOT / "slides.py"), str(count)],
                cwd=work,
                env=env,
                timeout=120,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            result = json.loads((work / "result.json").read_text(encoding="utf8"))
        except Exception:
            raise HTTPException(
                400,
                "Unsafe or unreadable file, mismatched PDF or timeout. Legacy PPT needs LibreOffice. Limit 60 slides.",
            )
        yield work, result


def original_bytes(t):
    if CLOUD:
        from cloud import storage as files

        data = files.get(files.DECKS, files.original_key(t))
        if data is None:
            raise HTTPException(404, "File missing")
        return data
    return original(t).read_bytes()


def preview_state(t):
    """Whether slide images, a PDF and only a text preview exist."""
    if CLOUD:
        ready = bool(t["file_hash"] and t["preview_mode"])
        return ready, ready, t["preview_mode"] == "text"
    folder = previews(t)
    return (
        (folder / "1.png").exists(),
        (folder / "preview.pdf").exists(),
        (folder / "mode").exists() and (folder / "mode").read_text() == "text",
    )


def waiting(t):
    """A downloaded file that is not converted yet. The hosted worker keeps its own copy."""
    return not CLOUD and (storage(t) / "pending").exists()


def save_preview(t, work, fallback):
    dest = storage(t) / "preview"
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    for p in list(work.glob("*.png")) + [work / "preview.pdf"]:
        p.replace(dest / p.name)
    (dest / "mode").write_text("text" if fallback else "slides")


def process(i, u, data=None, version=None, refresh=False):
    with LOCK, connect() as c:
        mutable(c)
        t = get(c, i)
        if version and t["version"] != version:
            raise HTTPException(409, "Submission changed.")
        if t["file_hash"] and data is None and not refresh:
            return {"slides": t["slides"]}
        pending = storage(t) / "pending"
        stored = data is None and pending.exists() and not refresh
        if stored:
            data = pending.read_bytes()
        if not t["file_hash"]:
            c.execute(
                "UPDATE teams SET stage=? WHERE id=?",
                ("EXTRACTING" if data else "DOWNLOADING", i),
            )
    try:
        if data is None:
            # A late change to a known file has a suffix after the Drive ID.
            data = download_drive(t["source_id"].split("#")[0])
        if len(data) > MAX:
            raise HTTPException(413, "File exceeds 25 MiB")
        digest = hashlib.sha256(data).hexdigest()
        if digest == t["file_hash"]:
            return {"slides": t["slides"], "unchanged": True}
        with LOCK, connect() as c:
            guard(c, get(c, i), t)
            if not t["file_hash"]:
                pending.parent.mkdir(mode=0o700, exist_ok=True)
                pending.write_bytes(data)
                c.execute("UPDATE teams SET stage='EXTRACTING' WHERE id=?", (i,))
        with converted(data) as (work, (kind, pages, fallback)):
            text = "\n\n".join(
                f"[Slide {n}]\n" + body + ("\nSpeaker notes: " + notes if notes else "")
                for n, (body, notes, _) in enumerate(pages, 1)
            )
            if CLOUD:
                from cloud import storage as files

                # Upload before saving, so a saved record never points to a missing file
                # and no reviewer waits for the network transfer.
                files.publish(
                    dict(
                        id=i,
                        version=t["version"] + bool(t["file_hash"]),
                        file_hash=digest,
                        kind=kind,
                    ),
                    work,
                )
            with LOCK, connect() as c:
                current = get(c, i)
                guard(c, current, t)
                if current["file_hash"]:
                    current = new_version(c, current, u, "Changed file contents")
                if not CLOUD:
                    path = storage(current)
                    path.mkdir(mode=0o700, exist_ok=True)
                    (work / "input").replace(path / ("original." + kind))
                    save_preview(current, work, fallback)
                c.executemany(
                    "INSERT INTO slides VALUES(?,?,?,?,?,?)",
                    [
                        (i, current["version"], n, body, notes, json.dumps(visual))
                        for n, (body, notes, visual) in enumerate(pages, 1)
                    ],
                )
                c.execute(
                    """UPDATE teams SET revision=revision+1,permission='',preview_mode=?,text=?,slides=?,file_hash=?,kind=?,stage='AWAITING_AI_PERMISSION',problem='',consent=0,cleared='' WHERE id=?""",
                    (
                        "text" if fallback else "slides",
                        text,
                        len(pages),
                        digest,
                        kind,
                        i,
                    ),
                )
                if any("PDF attachment isolated" in visual for _, _, visual in pages):
                    flag(
                        c,
                        get(c, i),
                        u,
                        "PDF attachment isolated",
                        "Attachment skipped. Use rasterized pages only.",
                    )
                if any(
                    "Embedded workbook" in v for _, _, visual in pages for v in visual
                ):
                    flag(
                        c,
                        get(c, i),
                        u,
                        "Chart cache needs review",
                        "Embedded workbook omitted from rendering",
                    )
                if any(not body.strip() for body, _, _ in pages):
                    flag(
                        c,
                        get(c, i),
                        u,
                        "Incomplete extraction",
                        "Slide lacks readable text",
                    )
                audit(c, u, i, "FILE_EXTRACTED", f"{len(pages)} slides / {kind}")
            pending.unlink(missing_ok=True)
            return {"slides": len(pages), "characters": len(text)}
    except Exception as exc:
        error = (
            exc
            if isinstance(exc, HTTPException)
            else HTTPException(500, "File storage or conversion failed")
        )
        if stored and error.status_code == 400:
            # The stored copy failed again. The team may have replaced the file.
            pending.unlink(missing_ok=True)
            return process(i, u, version=version)
        with LOCK, connect() as c:
            if not t["file_hash"] and setting(c, "frozen") != "1":
                c.execute(
                    "UPDATE teams SET problem=?,stage='PROCESSING_FAILED' WHERE id=? AND version=? AND file_hash=''",
                    (error.detail, i, t["version"]),
                )
            audit(c, u, i, "FILE_ERROR", error.detail)
        raise error


def rebuild_preview(i, version):
    """Render using the immutable local original without downloading or resetting reviews."""
    with connect() as c:
        mutable(c)
        t = get(c, i)
    if t["version"] != version or t["human"] or not t["file_hash"]:
        raise HTTPException(409, "Check version or completed review.")
    data = original_bytes(t)
    if hashlib.sha256(data).hexdigest() != t["file_hash"]:
        raise HTTPException(409, "Original hash mismatch.")
    with converted(data) as (work, (_, pages, fallback)):
        if fallback or len(pages) != t["slides"]:
            raise HTTPException(
                400, "Layout conversion unavailable. Supply a matching PDF."
            )
        store_preview(i, t, work, "scheduler", "LAYOUT_RENDERED", version)


def store_preview(i, t, work, u, action, detail=""):
    """Replace the slide images of one version. Marks and evidence stay as they are."""
    if CLOUD:
        from cloud import storage as files

        with connect() as c:
            guard(c, get(c, i), t)
        files.publish(t, work, original=False)
    with LOCK, connect() as c:
        guard(c, get(c, i), t)
        if not CLOUD:
            save_preview(t, work, False)
        c.execute(
            "UPDATE teams SET preview_mode='slides',revision=revision+1 WHERE id=?",
            (i,),
        )
        audit(c, u, i, action, detail)


def upload_preview(i, u, data, version=None):
    with connect() as c:
        t = get(c, i)
    if not t["slides"] or t["human"] or version and version != t["version"]:
        raise HTTPException(409, "Check evidence version and reviews first.")
    with converted(data, t["slides"]) as (work, _result):
        store_preview(i, t, work, u, "PREVIEW_UPLOADED")
    return {"pages": t["slides"]}
