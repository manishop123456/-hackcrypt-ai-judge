"""Copy presentations and previews to private storage.

  python -m cloud.copyfiles --source FILE.sqlite3           list only, uploads nothing
  python -m cloud.copyfiles --source FILE.sqlite3 --apply   upload what is missing

Originals are checked against the hash in the database before upload. Files that
are already stored with the same size are skipped, so it can be repeated.
"""

import argparse
import hashlib
import json
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cloud import config, copydb, storage

LIMIT = 1024**3


def plan(source, data):
    """List (bucket, key, path, size) for every stored version, and any problems."""
    names, rows = source["teams"]
    decks = [dict(zip(names, r)) for r in rows]
    vn, vr = source["versions"]
    decks += [json.loads(dict(zip(vn, r))["snapshot"]) for r in vr]
    items, problems = [], []
    for t in decks:
        if not t["file_hash"]:
            continue
        label = f"HC-{t['id']:03d} v{t['version']}"
        base = data / f"{t['id']}-v{t['version']}"
        first = base / ("original." + t["kind"])
        if not first.is_file():
            first = data / f"{t['id']}.pptx"
        if not first.is_file() or hashlib.sha256(first.read_bytes()).hexdigest() != t["file_hash"]:
            problems.append(label + " original is missing or differs from its recorded hash")
        else:
            items.append((storage.DECKS, storage.original_key(t), first))
        pages = base / "preview" if (base / "preview").exists() else data / f"{t['id']}-preview"
        for page in range(t["slides"] + 1):
            path = pages / (f"{page}.png" if page else "preview.pdf")
            if path.is_file():
                items.append((storage.PREVIEWS, storage.page_key(t, page), path))
            else:
                problems.append(f"{label} lacks {path.name}")
    return [(b, k, p, p.stat().st_size) for b, k, p in items], problems


def existing(items):
    """Sizes already stored. Folders are listed in parallel."""
    folders = sorted({(b, k.rsplit("/", 1)[0]) for b, k, _, _ in items})
    found = {}
    with ThreadPoolExecutor(6) as pool:
        for (bucket, _), sizes in zip(folders, pool.map(lambda f: storage.listing(*f), folders)):
            found.update({(bucket, k): size for k, size in sizes.items()})
    return found


def send(items):
    def one(item):
        bucket, key, path, _ = item
        storage.put(bucket, key, path.read_bytes())

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, items))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--source", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm", default="")
    a = parser.parse_args()
    from cloud.check import load_settings

    load_settings()
    with tempfile.TemporaryDirectory() as folder:
        source = copydb.read_sqlite(copydb.snapshot(a.source, folder))
    items, problems = plan(source, Path(a.source).resolve().parent)
    total = sum(i[3] for i in items)
    print(f"{len(items)} files, {total / 1048576:.1f} MB, {total / LIMIT:.0%} of 1 GB. Largest {max((i[3] for i in items), default=0) / 1048576:.2f} MB")
    for p in problems:
        print("PROBLEM", p)
    if not a.apply:
        print("Listed only. Nothing was uploaded.")
        return
    if not copydb.synthetic(source) and a.confirm != copydb.CONFIRM:
        raise copydb.CopyError(
            "These files belong to participants. Get the organisers' approval, then add --confirm " + copydb.CONFIRM
        )
    if problems:
        raise copydb.CopyError("Resolve the listed problems first. Nothing was uploaded.")
    if total > LIMIT * 0.95:
        raise copydb.CopyError("The files would exceed the free 1 GB of storage.")
    have = existing(items)
    todo = [i for i in items if have.get((i[0], i[1])) != i[3]]
    send(todo)
    have = existing(items)
    missing = [i[1] for i in items if have.get((i[0], i[1])) != i[3]]
    if missing:
        raise copydb.CopyError(f"{len(missing)} files did not arrive. Run the command again.")
    print(f"Uploaded {len(todo)}, already stored {len(items) - len(todo)}. All sizes match.")


if __name__ == "__main__":
    try:
        main()
    except (copydb.CopyError, config.ConfigError) as error:
        sys.exit(str(error))
