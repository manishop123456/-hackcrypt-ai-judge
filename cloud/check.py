"""Check the hosted connections: python -m cloud.check [--create-buckets] [--write-test]

Prints no address, password or key.
"""

import os
import secrets
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_settings():
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")


def database(label, args):
    from cloud import pg

    start = time.time()
    with pg.open_raw(args()) as raw:
        opened = time.time() - start
        version, size, latency = (
            raw.execute("SELECT current_setting('server_version')").fetchone()[0],
            raw.execute("SELECT pg_database_size(current_database())").fetchone()[0],
            time.time(),
        )
        raw.execute("SELECT 1").fetchone()
        latency = time.time() - latency
        tls = raw.pgconn.ssl_in_use
        tables = raw.execute(
            "SELECT count(*) FROM information_schema.tables WHERE table_schema=%s", (pg.schema(),)
        ).fetchone()[0]
    print(
        f"OK   {label}: PostgreSQL {version}, TLS {'on' if tls else 'OFF'}, {size / 1048576:.1f} MB of 500 MB, "
        f"{tables} portal tables, connect {opened * 1000:.0f} ms, round trip {latency * 1000:.0f} ms"
    )


def file_storage():
    from cloud import storage

    if "--create-buckets" in sys.argv:
        print("OK   buckets created:", storage.create_buckets() or "none needed")
    have = storage.buckets()
    used = 0
    for name in storage.BUCKETS:
        if name not in have:
            print(f"TODO bucket {name} does not exist. Add --create-buckets")
        elif have[name]:
            raise RuntimeError(f"Bucket {name} is public")
        else:
            used += sum(storage.listing(name).values())
    print(f"OK   storage reachable, {used / 1048576:.1f} MB of 1024 MB used by the portal")
    if "--write-test" in sys.argv:
        write_test()


def write_test():
    import requests

    from cloud import storage

    key, data = f"selftest/{secrets.token_hex(8)}.bin", secrets.token_bytes(6 * 1024 * 1024)
    try:
        storage.put(storage.DECKS, key, data)
        assert storage.get(storage.DECKS, key) == data, "download differs"
        assert requests.get(storage.link(storage.DECKS, key, "x.bin"), timeout=60).content == data, "signed link differs"
        base = storage.config.storage()[0] + "/storage/v1/object/"
        for path in ("public/", "authenticated/", ""):
            assert requests.get(base + path + storage.DECKS + "/" + key, timeout=20).status_code >= 400, "file is public"
        big = key + ".sent"
        assert requests.put(storage.upload_link(storage.DECKS, big), data=data, timeout=60).ok, "signed upload failed"
        assert storage.get(storage.DECKS, big) == data, "signed upload differs"
        assert storage.get(storage.DECKS, key + ".none") is None, "missing file not reported"
    finally:
        storage.delete(storage.DECKS, [key, key + ".sent"])
    assert not storage.listing(storage.DECKS, "selftest"), "test files remain"
    print("OK   6 MB synthetic upload, download, signed link, signed upload, anonymous refusal, removal")


def main():
    load_settings()
    from cloud import config

    failed = False
    for label, step in (
        ("DATABASE_URL (transaction pooler)", lambda: database("DATABASE_URL (transaction pooler)", config.web_database)),
        ("MIGRATION_DATABASE_URL (session pooler)", lambda: database("MIGRATION_DATABASE_URL (session pooler)", config.session_database)),
        ("Storage", file_storage),
    ):
        try:
            step()
        except config.ConfigError as error:
            failed = True
            print("FAIL", label + ":", error)
        except Exception as error:
            failed = True
            # Driver messages can name the address, so only the kind is shown.
            print("FAIL", label + ":", type(error).__name__, getattr(error, "detail", ""))
    sys.exit(failed)


if __name__ == "__main__":
    os.environ.setdefault("JUDGE_BACKEND", "postgres")
    main()
