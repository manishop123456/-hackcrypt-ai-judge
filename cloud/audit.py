"""Look for private data before a push: python -m cloud.audit

Checks every file Git tracks and every version in its history against the values
in .env, participant details in the local database, and common key formats.
Findings name the file and the kind of problem, never the value.
"""

import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "Supabase secret key": r"sb_secret_[A-Za-z0-9_-]{16,}",
    "JSON web token": r"eyJ[A-Za-z0-9_-]{20,}\.eyJ[A-Za-z0-9_-]{20,}",
    "Google API key": r"AIza[0-9A-Za-z_-]{35}",
    "Private key": r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----",
    "Database password": r"postgres(?:ql)?://[^\s:/@]+:(?!<|hidden-pw|p%40ss|synthetic)[^\s@]+@(?!127\.)",
    "Email address": r"[\w.+-]+@(?!example\.)[A-Za-z0-9-]+\.(?:com|in|org|net|edu|co)\b",
    "Phone number": r"(?<![\w.])\+?91[ -]?[6-9]\d{4}[ -]?\d{5}(?!\d)",
    "Google file or sheet link": r"(?:drive|docs)\.google\.com/\S*?(?:/d/|id=)(?!synthetic)[A-Za-z0-9_-]{25,}",
}
BLOCKED = re.compile(
    r"(^|/)(data|private|\.venv|\.vercel|node_modules)/|(^|/)\.env(?!\.example$)|\.(sqlite3?|db|pptx?|pdf|xlsx?|csv|zip|pem|p12|key|log|png|jpe?g)$",
    re.I,
)
# Invented values used by the redaction tests.
ALLOWED = {"noreply@anthropic.com", "a@b.org", "+91 99999 12345"}


def words(text):
    return re.findall(r"\w+", text.casefold())


def material():
    """Every run of six words in the private prompts and samples."""
    path = ROOT / "private" / "evaluation.json"
    runs = set()
    if path.is_file():

        def walk(node):
            for item in node.values() if isinstance(node, dict) else node:
                if isinstance(item, str):
                    w = words(item)
                    runs.update(tuple(w[n : n + 6]) for n in range(len(w) - 5))
                elif isinstance(item, (dict, list)):
                    walk(item)

        walk(json.loads(path.read_text(encoding="utf8")))
    return runs


def private_values():
    """Values that must not appear anywhere, with a label that is safe to print."""
    from dotenv import dotenv_values

    values = {}
    for key, value in dotenv_values(ROOT / ".env").items():
        if key == "ACCOUNTS_JSON" and value:
            values.update({f"password of {u}": p for u, p in json.loads(value).items()})
        elif key == "GEMINI_MODEL":
            continue  # A public model name.
        elif value and len(value) >= 12 and not value.startswith(("http://127", "Form Responses")):
            values["setting " + key] = value
    path = ROOT / "data" / "judge.sqlite3"
    if path.is_file():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            for i, name, source, repo in db.execute("SELECT id,name,source_id,repo FROM teams"):
                if name and len(name) > 5 and not re.fullmatch(r"[a-z]+", name):
                    values[f"team name of record {i}"] = name
                values[f"Drive file of record {i}"] = source
                if repo:
                    values[f"repository of record {i}"] = repo
    return values


MATERIAL = set()


def problems(name, text, values):
    found = {
        (name, kind)
        for kind, pattern in PATTERNS.items()
        if any(m not in ALLOWED for m in re.findall(pattern, text))
    }
    for label, value in values.items():
        if value in text:
            found.add((name, label))
    if MATERIAL:
        w = words(text)
        if any(tuple(w[n : n + 6]) in MATERIAL for n in range(len(w) - 5)):
            found.add((name, "private evaluation material"))
    return found


def scan(root, names, values):
    found = set()
    for name in names:
        if BLOCKED.search(name):
            found.add((name, "private file type or folder"))
        elif (root / name).is_file():
            found |= problems(name, (root / name).read_text(encoding="utf8", errors="replace"), values)
    return sorted(found)


def git(*args):
    return subprocess.run(
        ["git", *args], cwd=ROOT, check=True, capture_output=True
    ).stdout.decode("utf8", "replace")


def history(values):
    found = set()
    for line in git("rev-list", "--all", "--objects").splitlines():
        sha, _, name = line.partition(" ")
        if name and BLOCKED.search(name):
            found.add((name, "private file in history"))
        elif name and git("cat-file", "-t", sha).strip() == "blob":
            found |= {(n + " in history", k) for n, k in problems(name, git("cat-file", "-p", sha), values)}
    return sorted(found)


def main():
    MATERIAL.update(material())
    values = private_values()
    names = git("ls-files", "--cached").splitlines()
    found = scan(ROOT, names, values) + history(values)
    for name, kind in found:
        print("FOUND", name, "/", kind)
    print(f"{len(names)} tracked files and all history checked against {len(values)} private values {len(MATERIAL)} private phrases and {len(PATTERNS)} patterns: {len(found)} problems")
    sys.exit(bool(found))


if __name__ == "__main__":
    main()
