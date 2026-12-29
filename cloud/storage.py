"""Private Supabase Storage. Only the server holds the key; browsers get short signed links."""

import mimetypes
import secrets
from urllib.parse import quote

import requests
from fastapi import HTTPException

from cloud import config

DECKS = "presentations"
PREVIEWS = "previews"
BUCKETS = {DECKS: 26 * 1024 * 1024, PREVIEWS: 50 * 1024 * 1024}
LINK_SECONDS = 120


def call(method, path, okay=(200,), **options):
    url, key = config.storage()
    headers = {"apikey": key, "Authorization": "Bearer " + key}
    headers.update(options.pop("headers", {}))
    try:
        r = requests.request(
            method,
            url + "/storage/v1" + path,
            headers=headers,
            timeout=(10, 120),
            allow_redirects=False,
            **options,
        )
    except requests.RequestException:
        raise HTTPException(502, "File storage is unreachable.") from None
    if r.status_code not in okay:
        raise HTTPException(502, f"File storage refused the request. HTTP {r.status_code}")
    return r


def location(bucket, key):
    if bucket not in BUCKETS or not key or ".." in key.split("/"):
        raise ValueError("Invalid storage key")
    return bucket + "/" + quote(key, safe="/")


def buckets():
    return {b["name"]: b["public"] for b in call("GET", "/bucket").json()}


def create_buckets():
    """Create the two private buckets. An existing public one is an error, never used."""
    have = buckets()
    created = []
    for name, limit in BUCKETS.items():
        if have.get(name):
            raise config.ConfigError(f"Bucket {name} is public. Make it private first.")
        if name not in have:
            call(
                "POST",
                "/bucket",
                json={"id": name, "name": name, "public": False, "file_size_limit": limit},
            )
            created.append(name)
    return created


def put(bucket, key, data):
    kind = mimetypes.guess_type(key)[0] or "application/octet-stream"
    call(
        "POST",
        "/object/" + location(bucket, key),
        data=data,
        headers={"Content-Type": kind, "x-upsert": "true"},
    )


def get(bucket, key):
    """The file, or None when it does not exist."""
    r = call("GET", "/object/authenticated/" + location(bucket, key), okay=(200, 400, 404))
    if r.status_code != 200:
        if "not" in r.text.lower() and "found" in r.text.lower():
            return None
        raise HTTPException(502, "File storage refused the request.")
    return r.content


def delete(bucket, keys):
    for n in range(0, len(keys), 500):
        call("DELETE", "/object/" + bucket, json={"prefixes": keys[n : n + 500]})


def listing(bucket, prefix=""):
    """Every object below a folder, as {key: size}."""
    found, offset = {}, 0
    while True:
        page = call(
            "POST",
            "/object/list/" + bucket,
            json={"prefix": prefix, "limit": 1000, "offset": offset, "sortBy": {"column": "name", "order": "asc"}},
        ).json()
        for item in page:
            key = (prefix + "/" if prefix else "") + item["name"]
            if item.get("id") is None:
                found.update(listing(bucket, key))
            else:
                found[key] = int((item.get("metadata") or {}).get("size", -1))
        if len(page) < 1000:
            return found
        offset += 1000


def link(bucket, key, filename=None):
    """A private file for one browser, for two minutes."""
    r = call(
        "POST",
        "/object/sign/" + location(bucket, key),
        okay=(200, 400, 404),
        json={"expiresIn": LINK_SECONDS},
    )
    if r.status_code != 200:
        raise HTTPException(404, "File missing")
    url = config.storage()[0] + "/storage/v1" + r.json()["signedURL"]
    return url + ("&download=" + quote(filename) if filename else "")


def upload_link(bucket, key):
    """Let the browser send one large file straight to private storage."""
    r = call("POST", "/object/upload/sign/" + location(bucket, key), json={})
    return config.storage()[0] + "/storage/v1" + r.json()["url"]


def incoming(i, kind):
    """A name only this server can have issued."""
    from core import sign

    nonce = secrets.token_hex(12)
    return f"incoming/{i}-{kind}-{nonce}-{sign('incoming:%s:%s:%s' % (i, kind, nonce))[:24]}"


def issued(i, kind, key):
    from core import safe_compare, sign

    parts = str(key).split("-")
    return (
        len(parts) == 4
        and parts[0] == f"incoming/{i}"
        and parts[1] == kind
        and safe_compare(parts[3], sign("incoming:%s:%s:%s" % (i, kind, parts[2]))[:24])
    )


# Names include the file hash, so a new upload never overwrites evidence under review.
def folder(t):
    return f"{t['id']}-v{t['version']}/{t['file_hash'][:16]}"


def original_key(t):
    return folder(t) + "/original." + t["kind"]


def page_key(t, page):
    return folder(t) + (f"/{page}.png" if page else "/preview.pdf")


def publish(t, work, original=True):
    """Store one converted deck. The database row that points to it is saved afterwards."""
    if original:
        put(DECKS, original_key(t), (work / "input").read_bytes())
    for path in sorted(work.glob("*.png")):
        put(PREVIEWS, page_key(t, int(path.stem)), path.read_bytes())
    put(PREVIEWS, page_key(t, 0), (work / "preview.pdf").read_bytes())
